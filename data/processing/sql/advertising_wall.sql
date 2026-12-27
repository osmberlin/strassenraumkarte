-- Wall-mounted advertising (feature_node: advertising_billboard, _board, _poster_box, _totem)
--
-- Advertising on a building facade or on a wall/fence is drawn parallel to the wall and hangs in front of it:
--   * direction = outward normal of the wall (the side the advertisement faces), so the symbol, whose long side runs
--     across the direction, is parallel to the wall
--   * the point is moved onto the wall line (the OSM node often lies up to a metre in front of or behind the wall)
--   * subclass = 'wall_mounted': the style shifts the symbol by its half depth towards the front, so that its back
--     touches the wall instead of sitting in the middle of it
--
-- Wall-like objects: building outlines and barrier ways wall, retaining_wall, city_wall, fence, noise_barrier.
-- A feature counts as wall-mounted if it lies within wall_max_dist_m of such a line (support=wall / wall_mounted:
-- wall_support_max_dist_m). Free-standing supports (pole, ground, trunk, ...) are never wall-mounted.
-- Facing side: at buildings away from the building; at other walls towards the closest road (else the left side of
-- the way direction). An explicit OSM direction is kept (the symbol is only shifted).
--
-- Must run before feature_direction.sql (which orients the remaining features to roads).
--
-- Dependency: feature_node, building, barrier_way, highway from import; metres() from crs_scale.sql

\i 'processing/sql/helper/metres.sql'

BEGIN;

CREATE TEMP TABLE temp_adv_wall_cand ON COMMIT DROP AS
SELECT
    n.osm_id,
    n.geom,
    COALESCE(n.support IN ('wall', 'wall_mounted'), false) AS wall_support,
    n.direction
FROM feature_node n
WHERE n.class IN ('advertising_billboard', 'advertising_board', 'advertising_poster_box', 'advertising_totem')
  AND COALESCE(n.support, '') NOT IN ('pole', 'ground', 'trunk', 'lamp_post', 'billboard', 'column', 'tree', 'bus_shelter');

-- closest wall-like line per feature (index lookups per feature, not a join over all buildings)
CREATE TEMP TABLE temp_adv_wall_line ON COMMIT DROP AS
SELECT DISTINCT ON (c.osm_id)
    c.osm_id,
    -- snapped onto the wall line: the symbol is then shifted from the wall line by its half depth and touches the wall
    ST_ClosestPoint(w.line, c.geom) AS pt,
    w.kind,
    w.line,
    ST_Distance(c.geom, w.line) AS dist
FROM temp_adv_wall_cand c
CROSS JOIN LATERAL (
    SELECT 'building'::text AS kind, (ST_Dump(ST_Boundary(b.geom))).geom AS line
    FROM building b
    WHERE b.geom && ST_Expand(c.geom, CASE WHEN c.wall_support THEN metres(3.0) ELSE metres(1.2) END)
    UNION ALL
    SELECT 'wall', bw.geom
    FROM barrier_way bw
    WHERE bw.barrier IN ('wall', 'retaining_wall', 'city_wall', 'fence', 'noise_barrier')
      AND bw.geom && ST_Expand(c.geom, CASE WHEN c.wall_support THEN metres(3.0) ELSE metres(1.2) END)
) w
WHERE GeometryType(w.line) = 'LINESTRING'
  AND ST_DWithin(c.geom, w.line, CASE WHEN c.wall_support THEN metres(3.0) ELSE metres(1.2) END)
ORDER BY c.osm_id, ST_Distance(c.geom, w.line), w.kind;

-- tangent azimuth of the wall at the closest point (radians, clockwise from north)
CREATE TEMP TABLE temp_adv_wall_tangent ON COMMIT DROP AS
SELECT
    l.*,
    ST_Azimuth(
        ST_LineInterpolatePoint(l.line, GREATEST(f.frac - f.eps, 0)),
        ST_LineInterpolatePoint(l.line, LEAST(f.frac + f.eps, 1))
    ) AS tangent
FROM temp_adv_wall_line l
CROSS JOIN LATERAL (
    SELECT
        ST_LineLocatePoint(l.line, l.pt) AS frac,
        LEAST(metres(0.6) / NULLIF(ST_Length(l.line), 0), 0.5) AS eps
) f
WHERE ST_Length(l.line) > 0;

-- facing side
CREATE TEMP TABLE temp_adv_wall_normal ON COMMIT DROP AS
SELECT
    t.osm_id,
    -- candidate normals: left (+90) and right (-90) of the way direction
    t.tangent + pi() / 2 AS left_az,
    t.tangent - pi() / 2 AS right_az,
    t.kind,
    t.pt
FROM temp_adv_wall_tangent t
WHERE t.tangent IS NOT NULL;

-- Point offset along an azimuth in the layer CRS: x + d * sin(az), y + d * cos(az)
CREATE OR REPLACE FUNCTION pg_temp.offset_pt(pt geometry, az double precision, d double precision) RETURNS geometry
LANGUAGE sql IMMUTABLE AS $$
    SELECT ST_SetSRID(ST_MakePoint(ST_X(pt) + d * sin(az), ST_Y(pt) + d * cos(az)), ST_SRID(pt))
$$;

CREATE TEMP TABLE temp_adv_wall_final ON COMMIT DROP AS
SELECT
    d.osm_id,
    CASE
        WHEN d.kind = 'building' THEN
            -- face away from the building
            CASE WHEN EXISTS (
                    SELECT 1 FROM building b
                    WHERE b.geom && pg_temp.offset_pt(d.pt, d.left_az, metres(1.0))
                      AND ST_Intersects(b.geom, pg_temp.offset_pt(d.pt, d.left_az, metres(1.0)))
                ) THEN d.right_az ELSE d.left_az END
        ELSE
            -- face the closest road (road within 20 m), else the left side
            COALESCE((
                SELECT CASE WHEN ST_Distance(pg_temp.offset_pt(d.pt, d.right_az, metres(3.0)), r.geom)
                             < ST_Distance(pg_temp.offset_pt(d.pt, d.left_az, metres(3.0)), r.geom)
                            THEN d.right_az ELSE d.left_az END
                FROM highway r
                WHERE ST_DWithin(d.pt, r.geom, metres(20))
                  AND r.highway IN ('motorway', 'motorway_link', 'trunk', 'trunk_link', 'primary', 'primary_link', 'secondary',
                                    'secondary_link', 'tertiary', 'tertiary_link', 'unclassified', 'residential',
                                    'living_street', 'pedestrian', 'road', 'service')
                ORDER BY ST_Distance(d.pt, r.geom), r.osm_id
                LIMIT 1
            ), d.left_az)
    END AS facing,
    d.pt
FROM temp_adv_wall_normal d;

UPDATE feature_node n
SET direction = COALESCE(n.direction, MOD(ROUND(DEGREES(f.facing))::numeric + 360, 360)::real),
    subclass = 'wall_mounted',
    geom = f.pt
FROM temp_adv_wall_final f
WHERE n.osm_id = f.osm_id
  AND n.class IN ('advertising_billboard', 'advertising_board', 'advertising_poster_box', 'advertising_totem');

COMMIT;
