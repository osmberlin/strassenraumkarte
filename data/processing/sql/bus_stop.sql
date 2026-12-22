-- Bus stop signs (H symbol) for rendering
--
-- Input: bus_stop_node, bus_stop_way, bus_stop_polygon (import; see
--        is_bus_platform / is_bus_stop_node in lua/osm_import.lua)
-- Output:
--   bus_stop_sign — one point per bus stop sign:
--     * highway=bus_stop / bus platform nodes beside the road stay where
--       they are mapped
--     * highway=bus_stop on a stop_position node (on the carriageway) is
--       moved to the closest point of its platform (way or area; same name
--       preferred) within bus_stop_platform_max_dist_m. It is dropped if that
--       platform already has a sign node within bus_stop_sign_dedup_dist_m,
--       and only one moved sign is kept per platform. Without a platform it
--       stays on the node. On platform areas the sign is set into the area
--       (middle of narrow areas, just behind the edge of wide ones; see 2).
--     * layer: the node's own layer, else the layer of the platform it is
--       on / moved to (bus stops on bridges), else 0
--
-- Parameters: processing/sql/params/params.sql (10) BUS STOPS)

\i 'processing/sql/params/params.sql'
\i 'processing/sql/helper/metres.sql'

SELECT Find_SRID('public', 'bus_stop_node', 'geom') AS bus_stop_srid \gset

-- distances in map units, computed once (metres() per row is slow)
SELECT
    metres(:'bus_stop_platform_snap_dist_m'::double precision) AS bus_stop_snap_dist,
    metres(:'bus_stop_platform_max_dist_m'::double precision) AS bus_stop_max_dist,
    metres(:'bus_stop_sign_dedup_dist_m'::double precision) AS bus_stop_dedup_dist
\gset


-- 1) Bus platforms (lines and areas)
DROP TABLE IF EXISTS temp_bus_platform;

CREATE TEMP TABLE temp_bus_platform AS
SELECT osm_type, osm_id, name, layer, geom FROM bus_stop_way
UNION ALL
SELECT osm_type, osm_id, name, layer, geom FROM bus_stop_polygon;

CREATE INDEX temp_bus_platform_geom_idx ON temp_bus_platform USING GIST (geom);
ANALYZE temp_bus_platform;


-- 2) Inset of a moved sign into a platform area.
--    edge_pt is the closest boundary point to the stop_position (often a
--    corner, if the stop_position lies beyond the platform end). The local
--    area is the platform within bus_stop_sign_local_radius_m of edge_pt;
--    its width is the diameter of its maximum inscribed circle.
--      * width <= sign size * bus_stop_sign_wide_factor: sign on the
--        middle line of the area, at the point closest to edge_pt (closest
--        point of the area shrunk almost to its middle line)
--      * wider: sign just behind the edge, half sign size + margin from the
--        boundary (closest point of the area shrunk by that distance)
--    Platform lines keep edge_pt.
CREATE OR REPLACE FUNCTION pg_temp.bus_stop_sign_inset(
    poly geometry,
    edge_pt geometry,
    size_m double precision,
    wide_factor double precision,
    margin_m double precision,
    local_radius_m double precision
)
RETURNS geometry
LANGUAGE plpgsql
STABLE
AS $$
DECLARE
    local_area geometry;
    radius double precision;
    center geometry;
    inset double precision;
    inner_area geometry;
BEGIN
    IF GeometryType(poly) NOT IN ('POLYGON', 'MULTIPOLYGON') THEN
        RETURN edge_pt;
    END IF;

    -- connected part of the platform around edge_pt
    SELECT d.geom INTO local_area
    FROM ST_Dump(ST_CollectionExtract(ST_Intersection(
        poly, ST_Buffer(edge_pt, metres(local_radius_m), 16)
    ), 3)) d
    ORDER BY ST_Distance(d.geom, edge_pt), ST_Area(d.geom) DESC
    LIMIT 1;
    IF local_area IS NULL OR ST_IsEmpty(local_area) THEN
        RETURN edge_pt;
    END IF;

    SELECT m.center, m.radius INTO center, radius
    FROM ST_MaximumInscribedCircle(local_area) m;
    IF radius IS NULL OR radius <= 0 THEN
        RETURN edge_pt;
    END IF;

    IF 2 * radius <= metres(size_m * wide_factor) THEN
        -- narrow: shrink to (nearly) the middle line; 0.8 keeps the line
        -- continuous where the width varies a little
        inset := 0.8 * radius;
    ELSE
        inset := metres(size_m / 2 + margin_m);
    END IF;

    inner_area := ST_Buffer(local_area, -inset);
    IF inner_area IS NULL OR ST_IsEmpty(inner_area) THEN
        RETURN center;
    END IF;
    RETURN ST_ClosestPoint(inner_area, edge_pt);
END;
$$;


-- 3) Signs
DROP TABLE IF EXISTS bus_stop_sign;

CREATE TABLE bus_stop_sign AS
WITH sign_node AS (
    -- nodes beside the road (not on the carriageway)
    SELECT
        n.osm_type,
        n.osm_id,
        n.name,
        n.shelter,
        COALESCE(n.layer, p.layer, 0) AS layer,
        false AS moved,
        n.geom
    FROM bus_stop_node n
    LEFT JOIN LATERAL (
        SELECT p.layer
        FROM temp_bus_platform p
        WHERE ST_DWithin(p.geom, n.geom, :bus_stop_snap_dist)
        ORDER BY ST_Distance(p.geom, n.geom), p.osm_type, p.osm_id
        LIMIT 1
    ) p ON true
    WHERE n.public_transport IS DISTINCT FROM 'stop_position'
),
stop_position AS (
    SELECT n.*, p.osm_type AS p_type, p.osm_id AS p_id, p.layer AS p_layer, p.geom AS p_geom,
           ST_Distance(p.geom, n.geom) AS dist
    FROM bus_stop_node n
    LEFT JOIN LATERAL (
        SELECT p.*
        FROM temp_bus_platform p
        WHERE ST_DWithin(p.geom, n.geom, :bus_stop_max_dist)
        ORDER BY p.name IS DISTINCT FROM n.name, ST_Distance(p.geom, n.geom), p.osm_type, p.osm_id
        LIMIT 1
    ) p ON true
    WHERE n.public_transport = 'stop_position'
),
moved_edge AS (
    -- one sign per platform, unless the platform already has a sign node
    SELECT DISTINCT ON (s.p_type, s.p_id)
        s.osm_type,
        s.osm_id,
        s.name,
        s.shelter,
        COALESCE(s.layer, s.p_layer, 0) AS layer,
        s.p_geom,
        ST_ClosestPoint(s.p_geom, s.geom) AS edge_geom
    FROM stop_position s
    WHERE s.p_id IS NOT NULL
      AND NOT EXISTS (
        SELECT 1 FROM sign_node sn
        WHERE ST_DWithin(sn.geom, s.p_geom, :bus_stop_dedup_dist)
      )
    ORDER BY s.p_type, s.p_id, s.dist, s.osm_type, s.osm_id
),
moved AS (
    SELECT
        osm_type,
        osm_id,
        name,
        shelter,
        layer,
        true AS moved,
        pg_temp.bus_stop_sign_inset(
            p_geom,
            edge_geom,
            :'bus_stop_sign_size_m'::double precision,
            :'bus_stop_sign_wide_factor'::double precision,
            :'bus_stop_sign_edge_margin_m'::double precision,
            :'bus_stop_sign_local_radius_m'::double precision
        ) AS geom
    FROM moved_edge
),
unmatched AS (
    SELECT osm_type, osm_id, name, shelter, COALESCE(layer, 0) AS layer, false AS moved, geom
    FROM stop_position
    WHERE p_id IS NULL
)
SELECT
    osm_type,
    osm_id,
    name,
    shelter,
    layer,
    moved,
    ST_SetSRID(geom, :bus_stop_srid)::geometry(Point, :bus_stop_srid) AS geom
FROM (
    SELECT * FROM sign_node
    UNION ALL
    SELECT * FROM moved
    UNION ALL
    SELECT * FROM unmatched
) s
ORDER BY osm_type, osm_id;

CREATE INDEX bus_stop_sign_geom_idx ON bus_stop_sign USING GIST (geom);
