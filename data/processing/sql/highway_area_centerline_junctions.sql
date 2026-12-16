-- highway_area_centerline_junctions.sql — punch junction zones out of highway_areas and merge
-- stamped-out parts per clipping polygon into one junction area each.
-- Depends on: highway_areas (highway_area_centerline.sql),
--   highway_junctions_clipping_areas (road_marking_lanes_prepare.sql).
--
-- Junction fragments get role='junction'; type/class/construction stay from the
-- contributing carriageway (highway group, not the old type='junction' flag).
--
-- Rounding: the parts of one clipping polygon are merged and closed (+r/−r,
-- junction_close_r_m), which fills gaps and rounds inner corners. Free space that this
-- closing would swallow (medians, traffic islands; free_space_islands() in
-- helper/free_space_islands.sql) is punched out again afterwards, with rounded tips.
-- Islands are judged on all road areas within 2r around the clipping polygon (not only
-- the parts inside it), so a median that continues outside keeps its real width.
-- Parameters: processing/sql/params/params.sql

\i 'processing/sql/params/params.sql'
\i 'processing/sql/helper/free_space_islands.sql'

DROP TABLE IF EXISTS _highway_areas_merge;

-- Clipping polygons as an indexed table: as a CTE it had no spatial index,
-- so every road area was tested against every clipping polygon.
DROP TABLE IF EXISTS _junction_clipping;
CREATE TEMP TABLE _junction_clipping AS
SELECT
    row_number() OVER (ORDER BY layer, geom) AS clip_id,
    layer,
    geom
FROM highway_junctions_clipping_areas;

CREATE INDEX _junction_clipping_geom_idx ON _junction_clipping USING GIST (geom);
ANALYZE _junction_clipping;

CREATE TABLE _highway_areas_merge AS
WITH
-- intersection parts per clipping polygon (for junction merge + attribute voting)
junction_parts_raw AS (
    SELECT
        c.clip_id,
        ha.osm_type,
        ha.osm_id,
        ha.highway,
        ha.surface,
        ha."sett:length",
        ha.tunnel,
        ha.hierarchy,
        ha.layer,
        ha.type,
        ha.class,
        ha.construction,
        ST_Intersection(ha.geom, c.geom) AS isect_geom
    FROM highway_areas ha
    INNER JOIN _junction_clipping c
        ON ha.geom && c.geom
       AND ST_Intersects(ha.geom, c.geom)
       AND ha.layer IS NOT DISTINCT FROM c.layer
),
junction_parts AS (
    SELECT
        clip_id,
        osm_type,
        osm_id,
        highway,
        surface,
        "sett:length",
        tunnel,
        hierarchy,
        layer,
        type,
        class,
        construction,
        (ST_Dump(isect_geom)).geom AS geom
    FROM junction_parts_raw
    WHERE isect_geom IS NOT NULL
      AND NOT ST_IsEmpty(isect_geom)
),
junction_parts_filtered AS (
    SELECT *
    FROM junction_parts
    WHERE ST_Area(geom) >= 0.1
),
-- road areas outside junction clipping zones
-- Fast path: no bbox hit → keep original geometry.
-- Otherwise ST_Difference against union of only intersecting clips (not global union).
outside_raw AS (
    SELECT
        ha.road_segment_id,
        ha.osm_type,
        ha.osm_id,
        ha.highway,
        ha.surface,
        ha."sett:length",
        ha.tunnel,
        ha.hierarchy,
        ha.layer,
        ha.type,
        ha.class,
        ha.construction,
        ha.role,
        CASE
            WHEN local_clips.clip_geom IS NULL THEN ha.geom
            ELSE ST_Difference(ha.geom, local_clips.clip_geom)
        END AS diff_geom
    FROM highway_areas ha
    LEFT JOIN LATERAL (
        SELECT ST_UnaryUnion(ST_Collect(c.geom)) AS clip_geom
        FROM _junction_clipping c
        WHERE ha.geom && c.geom
          AND ST_Intersects(ha.geom, c.geom)
          AND ha.layer IS NOT DISTINCT FROM c.layer
    ) local_clips ON true
),
outside_parts AS (
    SELECT
        road_segment_id,
        osm_type,
        osm_id,
        highway,
        surface,
        "sett:length",
        tunnel,
        hierarchy,
        layer,
        type,
        class,
        construction,
        role,
        (ST_Dump(diff_geom)).geom AS geom
    FROM outside_raw
    WHERE diff_geom IS NOT NULL
      AND NOT ST_IsEmpty(diff_geom)
),
outside_filtered AS (
    SELECT *
    FROM outside_parts
    WHERE ST_Area(geom) >= 0.1
),
-- dominant surface (area-weighted, including NULL), then all attributes from the largest
-- fragment within that surface group
surface_weights AS (
    SELECT
        clip_id,
        surface,
        SUM(ST_Area(geom)) AS area
    FROM junction_parts_filtered
    GROUP BY clip_id, surface
),
surface_choice AS (
    SELECT DISTINCT ON (clip_id)
        clip_id,
        surface
    FROM surface_weights
    ORDER BY
        clip_id,
        area DESC,
        surface NULLS LAST
),
dominant_surface_parts AS (
    SELECT jp.*
    FROM junction_parts_filtered jp
    INNER JOIN surface_choice sc
        ON sc.clip_id = jp.clip_id
       AND jp.surface IS NOT DISTINCT FROM sc.surface
),
junction_attrs AS (
    SELECT DISTINCT ON (clip_id)
        clip_id,
        osm_type,
        osm_id,
        highway,
        surface,
        "sett:length",
        tunnel,
        hierarchy,
        layer,
        type,
        class,
        construction
    FROM dominant_surface_parts
    ORDER BY
        clip_id,
        ST_Area(geom) DESC
),
-- closed road area per clipping polygon, minus the islands the closing swallowed
-- (islands from all road areas within the clipping polygon + 2r)
-- MATERIALIZED: otherwise the planner re-runs this aggregation over all clipping polygons
-- once per clipping polygon (quadratic; hours instead of seconds on a large city).
-- The result is identical.
junction_closed AS MATERIALIZED (
    SELECT
        clip_id,
        ST_Buffer(
            ST_Buffer(
                ST_Union(geom),
                metres(:'junction_close_r_m'::double precision),
                'quad_segs=16'
            ),
            -metres(:'junction_close_r_m'::double precision),
            'quad_segs=16'
        ) AS geom
    FROM junction_parts_filtered
    GROUP BY clip_id
),
junction_merged AS (
    SELECT
        jc.clip_id,
        CASE
            WHEN isl.geom IS NULL OR ST_IsEmpty(isl.geom) THEN jc.geom
            ELSE ST_CollectionExtract(ST_Difference(jc.geom, isl.geom), 3)
        END AS geom
    FROM junction_closed jc
    INNER JOIN _junction_clipping c ON c.clip_id = jc.clip_id
    CROSS JOIN LATERAL (
        SELECT ST_Buffer(c.geom, 2.0 * metres(:'junction_close_r_m'::double precision)) AS win
    ) wb
    CROSS JOIN LATERAL (
        SELECT free_space_islands(
            ST_UnaryUnion(ST_Collect(ST_Intersection(ha.geom, wb.win))),
            wb.win,
            metres(:'junction_close_r_m'::double precision),
            metres(:'junction_island_min_width_m'::double precision),
            metres(1.0) * metres(1.0) * :'junction_island_min_area_m2'::double precision,
            metres(:'junction_island_round_min_m'::double precision),
            :'junction_island_round_alpha'::double precision,
            16
        ) AS geom
        FROM highway_areas ha
        WHERE ha.geom && wb.win
          AND ST_Intersects(ha.geom, wb.win)
          AND ha.layer IS NOT DISTINCT FROM c.layer
    ) isl
),
junction_areas AS (
    SELECT
        NULL::bigint AS road_segment_id,
        ja.osm_type,
        ja.osm_id,
        ja.highway,
        ja.surface,
        ja."sett:length",
        ja.tunnel,
        ja.hierarchy,
        ja.layer,
        ja.type,
        ja.class,
        ja.construction,
        'junction'::text AS role,
        jm.geom
    FROM junction_merged jm
    INNER JOIN junction_attrs ja ON ja.clip_id = jm.clip_id
    WHERE NOT ST_IsEmpty(jm.geom)
      AND ST_Area(jm.geom) >= 0.1
)
SELECT
    road_segment_id,
    osm_type,
    osm_id,
    highway,
    surface,
    "sett:length",
    tunnel,
    hierarchy,
    layer,
    type,
    class,
    construction,
    role,
    geom
FROM outside_filtered
UNION ALL
SELECT
    road_segment_id,
    osm_type,
    osm_id,
    highway,
    surface,
    "sett:length",
    tunnel,
    hierarchy,
    layer,
    type,
    class,
    construction,
    role,
    geom
FROM junction_areas;

DROP TABLE IF EXISTS highway_areas;
ALTER TABLE _highway_areas_merge RENAME TO highway_areas;

DROP INDEX IF EXISTS highway_areas_geom_idx;
CREATE INDEX highway_areas_geom_idx ON highway_areas USING GIST (geom);
DROP TABLE IF EXISTS _junction_clipping;
DROP FUNCTION IF EXISTS free_space_islands(geometry, geometry, double precision,
    double precision, double precision, double precision, double precision, integer);
