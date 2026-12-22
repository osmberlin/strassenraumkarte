-- Shared merge pipeline: temp _markings_raw → temp _markings_merged
-- Caller must populate temp table _markings_raw first.
-- Requires: processing/sql/params/params.sql loaded by caller.

\i 'processing/sql/helper/geos_safe.sql'

----------------------------------------------------------------------
-- Merge connected marking lines for continuous rendering
--
-- After endpoint snapping, dissolve + line-merge connected segments into
-- longer continuous lines (per style attributes).
----------------------------------------------------------------------

SELECT metres(:'road_markings_dissolve_snap_tolerance'::numeric) AS _rm_snap_tol \gset

-- Assign a stable per-segment id for neighborhood queries.
DROP TABLE IF EXISTS _markings_raw_seg;
CREATE TEMP TABLE _markings_raw_seg AS
SELECT
    row_number() OVER ()::bigint AS seg_id,
    *
FROM _markings_raw;

CREATE INDEX _markings_raw_seg_style_idx
    ON _markings_raw_seg (road_marking, type, side, stroke, width, arrow, colour, layer, preset_dasharray);
ANALYZE _markings_raw_seg;

-- Materialize all segment endpoints and index them for fast local neighbor lookups.
DROP TABLE IF EXISTS _markings_endpoints;
CREATE TEMP TABLE _markings_endpoints AS
SELECT
    road_marking,
    seg_id,
    lane_width,
    layer,
    ST_StartPoint(geom)::geometry(Point) AS pt
FROM _markings_raw_seg
UNION ALL
SELECT
    road_marking,
    seg_id,
    lane_width,
    layer,
    ST_EndPoint(geom)::geometry(Point) AS pt
FROM _markings_raw_seg;

CREATE INDEX _markings_endpoints_road_marking_idx
    ON _markings_endpoints (road_marking);
CREATE INDEX _markings_endpoints_pt_idx
    ON _markings_endpoints USING GIST (pt);
ANALYZE _markings_endpoints;

-- Snapped segments are materialized with a GiST index so the osm_id
-- attribution below can look up overlapping segments per merged component.
DROP TABLE IF EXISTS _markings_snapped;
CREATE TEMP TABLE _markings_snapped AS
SELECT
    snapped.*,
    dense_rank() OVER (
        ORDER BY road_marking, type, side, stroke, width, arrow, colour, layer, preset_dasharray
    ) AS style_id
FROM (
    SELECT
        s.seg_id,
        s.osm_id,
        s.road_marking,
        s.type,
        s.side,
        s.stroke,
        s.width,
        s.arrow,
        s.colour,
        s.layer,
        s.preset_dasharray,
        CASE
            WHEN t.targets IS NULL OR ST_IsEmpty(t.targets) THEN s.geom
            ELSE ST_Snap(s.geom, t.targets, :'_rm_snap_tol'::double precision)
        END AS geom
    FROM _markings_raw_seg s
    LEFT JOIN LATERAL (
        SELECT
            ST_UnaryUnion(ST_Collect(pt)) AS targets
        FROM (
            -- Neighbors around the segment start point.
            SELECT e.pt
            FROM _markings_endpoints e
            WHERE e.road_marking = s.road_marking
              AND e.layer IS NOT DISTINCT FROM s.layer
              AND (
                (s.lane_width IS NOT NULL AND e.lane_width IS NOT NULL AND s.lane_width < e.lane_width)
                OR (
                  (s.lane_width IS NULL OR e.lane_width IS NULL OR s.lane_width = e.lane_width)
                  AND e.seg_id < s.seg_id
                )
              )
              AND ST_DWithin(e.pt, ST_StartPoint(s.geom), :'_rm_snap_tol'::double precision)
              AND NOT ST_Equals(e.pt, ST_StartPoint(s.geom))

            UNION ALL

            -- Neighbors around the segment end point.
            SELECT e.pt
            FROM _markings_endpoints e
            WHERE e.road_marking = s.road_marking
              AND e.layer IS NOT DISTINCT FROM s.layer
              AND (
                (s.lane_width IS NOT NULL AND e.lane_width IS NOT NULL AND s.lane_width < e.lane_width)
                OR (
                  (s.lane_width IS NULL OR e.lane_width IS NULL OR s.lane_width = e.lane_width)
                  AND e.seg_id < s.seg_id
                )
              )
              AND ST_DWithin(e.pt, ST_EndPoint(s.geom), :'_rm_snap_tol'::double precision)
              AND NOT ST_Equals(e.pt, ST_EndPoint(s.geom))
        ) q
    ) t ON true
) snapped;

CREATE INDEX _markings_snapped_geom_idx ON _markings_snapped USING GIST (geom);
CREATE INDEX _markings_snapped_style_idx ON _markings_snapped (style_id);
ANALYZE _markings_snapped;

DROP TABLE IF EXISTS _markings_merged;
CREATE TEMP TABLE _markings_merged AS
WITH clustered AS (
    -- Touching segments of the same style (eps = 0). Union per cluster
    -- instead of one city-wide UnaryUnion per style group.
    SELECT
        osm_id,
        road_marking,
        type,
        side,
        stroke,
        width,
        arrow,
        colour,
        layer,
        preset_dasharray,
        style_id,
        geom,
        ST_ClusterDBSCAN(geom, 0, 1) OVER (PARTITION BY style_id) AS cid
    FROM _markings_snapped
),
dissolved AS (
    SELECT
        style_id,
        cid,
        road_marking,
        type,
        side,
        stroke,
        width,
        arrow,
        colour,
        layer,
        preset_dasharray,
        CASE
            WHEN road_marking = 'turn_lane_chain'
            THEN ST_LineMerge(ST_UnaryUnion(ST_Collect(geom)), true)
            ELSE ST_LineMerge(ST_UnaryUnion(ST_Collect(geom)))
        END AS geom
    FROM clustered
    GROUP BY style_id, cid, road_marking, type, side, stroke, width, arrow, colour, layer, preset_dasharray
),
components AS (
    SELECT
        d.style_id,
        d.cid,
        d.road_marking,
        d.type,
        d.side,
        d.stroke,
        d.width,
        d.arrow,
        d.colour,
        d.layer,
        d.preset_dasharray,
        dp.path AS part_path,
        dp.geom::geometry(LineString) AS geom
    FROM dissolved d
    CROSS JOIN LATERAL ST_Dump(d.geom) AS dp
    WHERE dp.geom IS NOT NULL
      AND NOT ST_IsEmpty(dp.geom)
      AND ST_GeometryType(dp.geom) = 'ST_LineString'
),
attributed AS (
    -- Pick osm_id from the longest original segment fully contained in each component.
    SELECT
        best.osm_id,
        c.road_marking,
        c.type,
        c.side,
        c.stroke,
        c.width,
        c.arrow,
        c.colour,
        c.layer,
        c.preset_dasharray,
        c.geom
    FROM components c
    CROSS JOIN LATERAL (
        SELECT s.osm_id
        FROM _markings_snapped s
        WHERE s.style_id = c.style_id
          AND c.geom && s.geom
          -- covers implies intersects
          AND geos_safe_pred('intersects', c.geom, s.geom)
        ORDER BY
            CASE WHEN geos_safe_pred('covers', c.geom, s.geom) THEN 1 ELSE 0 END DESC,
            ST_Length(s.geom) DESC,
            s.osm_id
        LIMIT 1
    ) best
)
SELECT
    osm_id,
    road_marking,
    type,
    side,
    stroke,
    width,
    arrow,
    colour,
    layer,
    preset_dasharray,
    geom
FROM attributed
WHERE geom IS NOT NULL
  AND NOT ST_IsEmpty(geom)
  AND ST_GeometryType(geom) = 'ST_LineString';

CREATE INDEX _markings_merged_geom_idx ON _markings_merged USING GIST (geom);
