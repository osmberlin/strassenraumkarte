-- Outdoor railway / tram platform areas for rendering, plus their shade
--
-- Input: platform (import; railway=platform, rail-mode public_transport=platform /
--        highway=platform; indoor, underground and tunnel platforms already skipped),
--        railway_way (import)
-- Output:
--   platform_area  — platforms dissolved per layer and class (rail / tram), so
--                    connected parts render as one area without inner edges
--   platform_shade — platforms swept along the building light direction by a
--                    height-dependent length, minus all platforms of the same
--                    layer (connected platforms never shade each other)
--   platform_edge  — markings along the platform edges that face a track:
--                    type 'tactile' (tactile paving strip, if any platform part
--                    there has tactile_paving) or 'safety_line' (white line,
--                    rail platforms only), already offset into the platform
--
-- Parameters: processing/sql/params/params.sql (9) PLATFORMS)

\i 'processing/sql/params/params.sql'
\i 'processing/sql/helper/metres.sql'
\i 'processing/sql/helper/polygon_extrude.sql'
\i 'processing/sql/helper/line_offset.sql'

SELECT Find_SRID('public', 'platform', 'geom') AS platform_srid \gset


-- 1) Tracks next to platforms, flagged outdoor / tunnel.
--    Underground platforms often lack tunnel/location tags, but their own
--    track (the nearest one) is a tunnel. Construction / disused tracks count,
--    their platforms are still physically there.
DROP TABLE IF EXISTS temp_platform_track;

CREATE TEMP TABLE temp_platform_track AS
SELECT
    railway,
    tunnel IS NULL OR tunnel IN ('no', 'building_passage') AS outdoor,
    COALESCE(layer, 0) AS layer,
    geom
FROM railway_way
WHERE railway IN ('rail', 'light_rail', 'subway', 'tram', 'narrow_gauge', 'monorail', 'funicular', 'miniature',
                  'construction', 'disused', 'preserved');

CREATE INDEX temp_platform_track_geom_idx ON temp_platform_track USING GIST (geom);
ANALYZE temp_platform_track;


-- 2) Keep platforms that run along outdoor tracks rather than tunnel tracks:
--    within platform_track_max_dist_m, the outdoor track length must reach
--    the tunnel track length (a tunnel portal next to a platform in a cutting
--    still counts as outdoor). Tunnel tracks below the platform's layer are
--    ignored (e.g. a subway tunnel under a tram stop or an elevated station).
--    Rail-mode tags win for the class; without them the nearest outdoor track
--    decides.
DROP TABLE IF EXISTS temp_platform;

CREATE TEMP TABLE temp_platform AS
WITH track_near AS (
    SELECT
        p.osm_type,
        p.osm_id,
        SUM(ST_Length(ST_Intersection(t.geom, zone.geom))) FILTER (WHERE t.outdoor) AS outdoor_len,
        COALESCE(SUM(ST_Length(ST_Intersection(t.geom, zone.geom))) FILTER (WHERE NOT t.outdoor), 0) AS tunnel_len
    FROM platform p
    CROSS JOIN LATERAL (
        SELECT ST_Buffer(p.geom, metres(:'platform_track_max_dist_m'::double precision)) AS geom
    ) zone
    JOIN temp_platform_track t
      ON ST_DWithin(t.geom, p.geom, metres(:'platform_track_max_dist_m'::double precision))
     AND (t.outdoor OR t.layer >= COALESCE(p.layer, 0))
    GROUP BY p.osm_type, p.osm_id
),
classified AS (
    SELECT
        p.osm_type,
        p.osm_id,
        COALESCE(p.layer, 0) AS layer,
        CASE
            WHEN 'yes' IN (p.train, p.light_rail, p.subway, p.monorail, p.funicular) THEN 'rail'
            WHEN p.tram = 'yes' THEN 'tram'
            WHEN track.railway = 'tram' THEN 'tram'
            ELSE 'rail'
        END AS class,
        p.height AS height_mapped,
        p.surface,
        COALESCE(p.tactile_paving, 'no') NOT IN ('no', 'none') AS tactile_paving,
        p.geom
    FROM platform p
    JOIN track_near n
      ON n.osm_type = p.osm_type AND n.osm_id = p.osm_id
     AND n.outdoor_len > 0 AND n.outdoor_len >= n.tunnel_len
    CROSS JOIN LATERAL (
        SELECT t.railway
        FROM temp_platform_track t
        WHERE t.outdoor
          AND ST_DWithin(t.geom, p.geom, metres(:'platform_track_max_dist_m'::double precision))
        ORDER BY ST_Distance(t.geom, p.geom), t.railway
        LIMIT 1
    ) track
)
SELECT
    osm_type,
    osm_id,
    layer,
    class,
    CASE
        WHEN height_mapped > 0 AND height_mapped <= :'platform_height_max_m'::double precision THEN height_mapped
        WHEN class = 'tram' THEN :'platform_height_tram_m'::double precision
        ELSE :'platform_height_rail_m'::double precision
    END AS height,
    surface,
    tactile_paving,
    dumped.geom
FROM classified
CROSS JOIN LATERAL ST_Dump(ST_CollectionExtract(ST_MakeValid(classified.geom), 3)) AS dumped
WHERE NOT ST_IsEmpty(dumped.geom);

CREATE INDEX temp_platform_geom_idx ON temp_platform USING GIST (geom);
ANALYZE temp_platform;


-- 3) Dissolve connected platforms per layer and class.
--    surface is kept if all parts agree; height is the highest part.
DROP TABLE IF EXISTS platform_area;

CREATE TABLE platform_area AS
WITH clustered AS (
    SELECT
        *,
        ST_ClusterDBSCAN(geom, 0, 1) OVER (PARTITION BY layer, class ORDER BY osm_type, osm_id) AS cluster_id
    FROM temp_platform
),
dissolved AS (
    SELECT
        layer,
        class,
        MAX(height) AS height,
        CASE WHEN COUNT(DISTINCT surface) = 1 AND COUNT(*) = COUNT(surface) THEN MIN(surface) END AS surface,
        ST_UnaryUnion(ST_Collect(geom ORDER BY osm_type, osm_id), metres(:'platform_union_grid_m'::double precision)) AS geom
    FROM clustered
    GROUP BY layer, class, cluster_id
)
SELECT
    layer,
    class,
    height,
    surface,
    ST_SetSRID(dumped.geom, :platform_srid)::geometry(Polygon, :platform_srid) AS geom
FROM dissolved
CROSS JOIN LATERAL ST_Dump(ST_CollectionExtract(ST_MakeValid(dissolved.geom), 3)) AS dumped
WHERE NOT ST_IsEmpty(dumped.geom)
ORDER BY layer, class, ST_XMin(dumped.geom), ST_YMin(dumped.geom);

CREATE INDEX platform_area_geom_idx ON platform_area USING GIST (geom);


-- 4) Shade: sweep each platform part along the light direction, dissolve per
--    layer and class, then cut out every platform of the same layer.
DROP TABLE IF EXISTS platform_shade;

CREATE TABLE platform_shade AS
WITH swept AS (
    SELECT
        layer,
        class,
        polygon_extrude(
            ST_ForcePolygonCCW(ST_Normalize(geom)),
            metres(len_m) * cos(radians(:'building_shade_angle_deg'::double precision)),
            metres(len_m) * sin(radians(:'building_shade_angle_deg'::double precision))
        ) AS geom
    FROM (
        SELECT
            layer,
            class,
            GREATEST(height * :'platform_shade_factor'::double precision, :'platform_shade_min_m'::double precision) AS len_m,
            geom
        FROM platform_area
    ) src
),
shade_union AS (
    SELECT
        layer,
        class,
        ST_UnaryUnion(ST_Collect(geom ORDER BY ST_XMin(geom), ST_YMin(geom))) AS geom
    FROM swept
    GROUP BY layer, class
),
platform_union AS (
    SELECT layer, ST_UnaryUnion(ST_Collect(geom ORDER BY ST_XMin(geom), ST_YMin(geom))) AS geom
    FROM platform_area
    GROUP BY layer
)
SELECT
    s.layer,
    s.class,
    ST_SetSRID(dumped.geom, :platform_srid)::geometry(Polygon, :platform_srid) AS geom
FROM shade_union s
JOIN platform_union p USING (layer)
CROSS JOIN LATERAL ST_Dump(ST_CollectionExtract(ST_MakeValid(ST_Difference(s.geom, p.geom)), 3)) AS dumped
WHERE ST_Area(dumped.geom) > metres(0.01) * metres(0.01)
ORDER BY s.layer, s.class, ST_XMin(dumped.geom), ST_YMin(dumped.geom);

CREATE INDEX platform_shade_geom_idx ON platform_shade USING GIST (geom);


-- 5) Edge markings along tracks.
--    Boundary segments of platform_area that run along the nearest outdoor
--    track within platform_edge_track_dist_m, with the track outside the
--    platform (so platform ends, bay walls and the road side of narrow kerb
--    stops do not count). With CCW exterior / CW interior rings the
--    platform is left of every segment, so a negative line_offset (right =
--    positive) moves the marking into the platform.
--    Tactile paving comes from the original platform parts at the segment.
DROP TABLE IF EXISTS platform_edge;

CREATE TABLE platform_edge AS
WITH area AS (
    SELECT
        ROW_NUMBER() OVER (ORDER BY layer, class, ST_XMin(geom), ST_YMin(geom), ST_AsEWKB(ST_Normalize(geom))) AS area_id,
        layer,
        class,
        ST_ForcePolygonCCW(ST_Normalize(geom)) AS geom
    FROM platform_area
),
segment AS (
    SELECT
        a.area_id,
        a.layer,
        a.class,
        s.path[1] AS ring,
        s.path[2] AS idx,
        s.geom
    FROM area a
    CROSS JOIN LATERAL ST_DumpSegments(a.geom) s
),
edge_segment AS (
    SELECT
        s.*,
        EXISTS (
            SELECT 1
            FROM temp_platform p
            WHERE p.tactile_paving
              AND p.layer = s.layer
              AND ST_DWithin(p.geom, ST_LineInterpolatePoint(s.geom, 0.5), metres(0.05))
        ) AS tactile
    FROM segment s
    CROSS JOIN LATERAL (
        -- direction of the nearest outdoor track at the segment's middle
        SELECT
            ST_Azimuth(
                ST_LineInterpolatePoint(t.geom, GREATEST(f - e, 0)),
                ST_LineInterpolatePoint(t.geom, LEAST(f + e, 1))
            ) AS azimuth,
            ST_ClosestPoint(t.geom, ST_LineInterpolatePoint(s.geom, 0.5)) AS closest
        FROM (
            SELECT
                t.geom,
                ST_LineLocatePoint(t.geom, ST_LineInterpolatePoint(s.geom, 0.5)) AS f,
                metres(1) / NULLIF(ST_Length(t.geom), 0) AS e
            FROM temp_platform_track t
            WHERE t.outdoor
              AND ST_DWithin(t.geom, ST_LineInterpolatePoint(s.geom, 0.5), metres(:'platform_edge_track_dist_m'::double precision))
            ORDER BY ST_Distance(t.geom, ST_LineInterpolatePoint(s.geom, 0.5)), ST_Length(t.geom) DESC
            LIMIT 1
        ) t
        WHERE e IS NOT NULL
    ) track
    -- start and end near a track as well, the segment runs along the track
    -- (< 30 degrees, so the short wall of a bay next to another track is
    -- skipped) and the track lies outside the platform, i.e. right of the
    -- segment (so the road side of a narrow kerb stop is skipped)
    CROSS JOIN LATERAL (
        SELECT abs(ST_Azimuth(ST_StartPoint(s.geom), ST_EndPoint(s.geom)) - track.azimuth) AS diff
    ) angle
    WHERE (ST_X(ST_EndPoint(s.geom)) - ST_X(ST_StartPoint(s.geom))) * (ST_Y(track.closest) - ST_Y(ST_LineInterpolatePoint(s.geom, 0.5)))
        - (ST_Y(ST_EndPoint(s.geom)) - ST_Y(ST_StartPoint(s.geom))) * (ST_X(track.closest) - ST_X(ST_LineInterpolatePoint(s.geom, 0.5))) < 0
      AND LEAST(mod(angle.diff::numeric, pi()::numeric), pi()::numeric - mod(angle.diff::numeric, pi()::numeric))
          < radians(30)
      AND EXISTS (
        SELECT 1 FROM temp_platform_track t
        WHERE t.outdoor AND ST_DWithin(t.geom, ST_StartPoint(s.geom), metres(:'platform_edge_track_dist_m'::double precision))
      )
      AND EXISTS (
        SELECT 1 FROM temp_platform_track t
        WHERE t.outdoor AND ST_DWithin(t.geom, ST_EndPoint(s.geom), metres(:'platform_edge_track_dist_m'::double precision))
      )
),
edge_line AS (
    -- directed merge keeps the ring orientation (platform on the left)
    SELECT
        area_id,
        layer,
        class,
        tactile,
        (ST_Dump(ST_LineMerge(ST_Collect(geom ORDER BY idx), true))).geom AS geom
    FROM edge_segment
    GROUP BY area_id, layer, class, ring, tactile
),
marking AS (
    SELECT
        layer,
        class,
        CASE WHEN tactile THEN 'tactile' ELSE 'safety_line' END AS type,
        line_offset(
            geom,
            -CASE
                WHEN tactile AND class = 'tram' THEN :'platform_tactile_offset_tram_m'::double precision
                WHEN tactile THEN :'platform_tactile_offset_rail_m'::double precision
                ELSE :'platform_safety_line_offset_m'::double precision
            END
        ) AS geom
    FROM edge_line
    WHERE ST_Length(geom) >= metres(:'platform_edge_min_length_m'::double precision)
      AND (tactile OR class = 'rail')
)
SELECT
    layer,
    class,
    type,
    ST_SetSRID(geom, :platform_srid)::geometry(LineString, :platform_srid) AS geom
FROM marking
WHERE geom IS NOT NULL AND NOT ST_IsEmpty(geom)
ORDER BY layer, class, type, ST_XMin(geom), ST_YMin(geom);

CREATE INDEX platform_edge_geom_idx ON platform_edge USING GIST (geom);
