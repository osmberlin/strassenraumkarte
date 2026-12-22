----------------------------------------------------------------------
-- lanes_split.sql
-- Split imported lane centerlines to match highway_preparation segments.
-- Run after highway_preparation.sql, before lanes_spread_dual_carriageway.sql.
--
-- Each highway row has a unique segment_id (possibly multiple per osm_id).
-- Lane rows from OSM import still carry the full way geometry; here each
-- lane is clipped to the matching highway segment so downstream steps
-- join 1:1 on segment_id.
--
-- lanes_import keeps the original OSM-import geometry (see data_preparation.sh).
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM information_schema.tables
        WHERE table_schema = 'public'
          AND table_name = 'lanes_import'
    ) THEN
        CREATE TABLE lanes_import AS SELECT * FROM lanes;
    END IF;
END $$;

DROP TABLE IF EXISTS lanes_split;

CREATE TABLE lanes_split AS
WITH lane_geoms AS (
    SELECT
        osm_id,
        lane_index,
        -- A single import piece is used as is: noding it (ST_UnaryUnion)
        -- would split self-intersecting ways (loops) into several parts.
        CASE
            WHEN COUNT(*) = 1 THEN (array_agg(geom))[1]
            ELSE ST_LineMerge(ST_UnaryUnion(ST_Collect(geom)))
        END AS merged_geom
    FROM lanes_import
    GROUP BY osm_id, lane_index
),
lane_attrs AS (
    SELECT DISTINCT ON (osm_id, lane_index)
        osm_id,
        highway,
        name,
        lane_index,
        type,
        class,
        direction,
        width,
        surface,
        turn,
        colour,
        marking_left,
        marking_right,
        separation_left,
        separation_right,
        buffer_left,
        buffer_right,
        traffic_mode_left,
        traffic_mode_right,
        hierarchy,
        layer,
        "lane_markings:junction",
        temporary,
        "offset",
        transition
    FROM lanes_import
    ORDER BY osm_id, lane_index, ST_Length(geom) DESC
),
lane_source AS (
    SELECT
        a.*,
        d.path[1] AS part_no,
        d.geom
    FROM lane_attrs a
    JOIN lane_geoms g
      ON g.osm_id = a.osm_id
     AND g.lane_index = a.lane_index
    CROSS JOIN LATERAL ST_Dump(
        CASE
            WHEN ST_GeometryType(g.merged_geom) = 'ST_MultiLineString'
            THEN g.merged_geom
            ELSE ST_Multi(g.merged_geom)
        END
    ) d
    WHERE ST_GeometryType(d.geom) = 'ST_LineString'
      AND ST_NPoints(d.geom) >= 2
),
clipped AS (
    SELECT
        h.segment_id,
        l.osm_id,
        l.highway,
        l.name,
        l.lane_index,
        l.type,
        l.class,
        l.direction,
        l.width,
        l.surface,
        l.turn,
        l.colour,
        l.marking_left,
        l.marking_right,
        l.separation_left,
        l.separation_right,
        l.buffer_left,
        l.buffer_right,
        l.traffic_mode_left,
        l.traffic_mode_right,
        l.hierarchy,
        l.layer,
        l."lane_markings:junction",
        l.temporary,
        l."offset",
        l.transition,
        ST_LineSubstring(
            l.geom,
            LEAST(loc.f_start, loc.f_end),
            GREATEST(loc.f_start, loc.f_end)
        ) AS geom,
        l.part_no,
        ST_Distance(l.geom, ST_LineInterpolatePoint(h.geom, 0.5)) AS part_dist
    FROM lane_source l
    JOIN highway h ON h.osm_id = l.osm_id
    -- Segment endpoints that coincide with a lane endpoint map to 0 / 1:
    -- on self-touching ways (loops) ST_LineLocatePoint returns the first
    -- match along the line, which would clip the lane far too short.
    CROSS JOIN LATERAL (
        SELECT
            CASE
                WHEN ST_Equals(ST_StartPoint(h.geom), ST_StartPoint(l.geom)) THEN 0.0
                WHEN ST_Equals(ST_StartPoint(h.geom), ST_EndPoint(l.geom)) THEN 1.0
                ELSE ST_LineLocatePoint(l.geom, ST_StartPoint(h.geom))
            END AS f_start,
            CASE
                WHEN ST_Equals(ST_EndPoint(h.geom), ST_EndPoint(l.geom)) THEN 1.0
                WHEN ST_Equals(ST_EndPoint(h.geom), ST_StartPoint(l.geom)) THEN 0.0
                ELSE ST_LineLocatePoint(l.geom, ST_EndPoint(h.geom))
            END AS f_end
    ) loc
    WHERE ST_NPoints(l.geom) >= 2
      AND ST_NPoints(h.geom) >= 2
),
-- One row per (segment_id, lane_index): if the merged lane geometry has
-- several parts, keep the part the highway segment lies on.
best AS (
    SELECT DISTINCT ON (segment_id, lane_index) *
    FROM clipped
    WHERE geom IS NOT NULL
      AND NOT ST_IsEmpty(geom)
      AND ST_GeometryType(geom) = 'ST_LineString'
      AND ST_Length(geom) > metres(0.01)
    ORDER BY segment_id, lane_index, part_dist, part_no
)
SELECT
    segment_id, osm_id, highway, name, lane_index, type, class, direction,
    width, surface, turn, colour, marking_left, marking_right,
    separation_left, separation_right, buffer_left, buffer_right,
    traffic_mode_left, traffic_mode_right, hierarchy, layer,
    "lane_markings:junction", temporary, "offset", transition, geom
FROM best;

DROP TABLE IF EXISTS lanes;
ALTER TABLE lanes_split RENAME TO lanes;

DROP INDEX IF EXISTS lanes_geom_idx;
DROP INDEX IF EXISTS lanes_segment_id_idx;
DROP INDEX IF EXISTS lanes_osm_id_lane_index_idx;
CREATE INDEX lanes_geom_idx ON lanes USING GIST (geom);
CREATE INDEX lanes_segment_id_idx ON lanes (segment_id);
CREATE INDEX lanes_osm_id_lane_index_idx ON lanes (osm_id, lane_index);
