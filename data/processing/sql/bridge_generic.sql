-- bridge_generic.sql — generic man_made=bridge polygons from highway/railway
-- lines tagged bridge=* (not no/none) that do not intersect an explicit
-- bridge area anywhere along their course.
--
-- Depends on: highway_transformed (lanes_spread_dual_carriageway.sql /
--             lanes_spread_y_junctions.sql), railway_way + bridge
--             (osm_import.lua).
-- Parameters: processing/sql/params/params.sql
-- Output: INSERT into bridge (source = generic). Run before bridge.sql
--         so generated decks get shade like imported areas.

\i 'processing/sql/helper/metres.sql'
\i 'processing/sql/params/params.sql'

BEGIN;

CREATE INDEX IF NOT EXISTS bridge_geom_idx ON bridge USING GIST (geom);

-- Drop previous generic decks first so a re-run does not treat them as
-- explicit coverage (that skipped every candidate, then inserted nothing).
DELETE FROM bridge WHERE source = 'generic';


----------------------------------------------------------------------
-- 1) Candidate lines: highway_transformed + railway_way with a real
--    bridge tag. Width/placement from the road; railway uses the
--    generic-deck default.
----------------------------------------------------------------------

CREATE TEMP TABLE _generic_bridge_candidates ON COMMIT DROP AS
SELECT
    ht.osm_type,
    ht.osm_id,
    ht.layer,
    COALESCE(ht.layer, 0) AS layer_norm,
    ht."bridge:name" AS bridge_name,
    COALESCE(
        NULLIF(ht.width, 0),
        CASE WHEN ht.type = 'path' THEN 2.0 ELSE 3.0 END
    ) AS width,
    COALESCE(ht.placement_offset, 0) AS placement_offset,
    ht.geom
FROM highway_transformed ht
WHERE ht.bridge IS NOT NULL
  AND ht.bridge NOT IN ('no', 'none')
  AND ht.geom IS NOT NULL
  AND NOT ST_IsEmpty(ht.geom)
  AND ST_NPoints(ht.geom) >= 2

UNION ALL

SELECT
    rw.osm_type,
    rw.osm_id,
    rw.layer,
    COALESCE(rw.layer, 0) AS layer_norm,
    rw."bridge:name" AS bridge_name,
    :'generic_bridge_railway_width_m'::double precision AS width,
    0::double precision AS placement_offset,
    rw.geom
FROM railway_way rw
WHERE rw.bridge IS NOT NULL
  AND rw.bridge NOT IN ('no', 'none')
  AND rw.geom IS NOT NULL
  AND NOT ST_IsEmpty(rw.geom)
  AND ST_NPoints(rw.geom) >= 2;

ANALYZE _generic_bridge_candidates;


----------------------------------------------------------------------
-- 2) Merge split segments of the same OSM way + layer, then drop any
--    line that intersects an explicit (imported) bridge area.
----------------------------------------------------------------------

CREATE TEMP TABLE _generic_bridge_merged ON COMMIT DROP AS
SELECT
    (array_agg(c.osm_type ORDER BY ST_Length(c.geom) DESC))[1] AS osm_type,
    c.osm_id,
    (array_agg(c.layer ORDER BY ST_Length(c.geom) DESC))[1] AS layer,
    c.layer_norm,
    (
        array_agg(c.bridge_name ORDER BY ST_Length(c.geom) DESC)
            FILTER (WHERE c.bridge_name IS NOT NULL)
    )[1] AS bridge_name,
    (array_agg(c.width ORDER BY ST_Length(c.geom) DESC))[1] AS width,
    (array_agg(c.placement_offset ORDER BY ST_Length(c.geom) DESC))[1]
        AS placement_offset,
    SUM(ST_Length(c.geom)) AS line_len,
    ST_LineMerge(ST_CollectionExtract(ST_Collect(c.geom), 2)) AS geom
FROM _generic_bridge_candidates c
GROUP BY c.osm_id, c.layer_norm;

CREATE INDEX _generic_bridge_merged_geom_idx
    ON _generic_bridge_merged USING GIST (geom);
ANALYZE _generic_bridge_merged;

CREATE TEMP TABLE _generic_bridge_lines ON COMMIT DROP AS
SELECT m.*
FROM _generic_bridge_merged m
WHERE m.geom IS NOT NULL
  AND NOT ST_IsEmpty(m.geom)
  AND NOT EXISTS (
      SELECT 1
      FROM bridge b
      WHERE b.source IS DISTINCT FROM 'generic'
        AND b.geom && m.geom
        AND ST_Intersects(b.geom, m.geom)
  );

ANALYZE _generic_bridge_lines;


----------------------------------------------------------------------
-- 3) Symmetric buffer around the (possibly offset) centerline.
--    A left+right ST_Union of side= buffers often collapsed to one
--    lobe (bowtie / shared centerline) — Yorckbrücke ways 19741712
--    and 36395401 stored exactly the left half. One ST_Buffer cannot
--    drop a side. Radius includes |placement_offset| so dual-carriageway
--    centerlines still cover the full deck. Flat caps for shade cuts.
----------------------------------------------------------------------

CREATE TEMP TABLE _generic_bridge_buffers ON COMMIT DROP AS
SELECT
    l.osm_type,
    l.osm_id,
    l.layer,
    l.layer_norm,
    l.bridge_name,
    l.line_len,
    ST_CollectionExtract(
        ST_MakeValid(
            ST_Buffer(
                l.geom,
                metres(
                    GREATEST(
                        (l.width / 2.0)
                            + ABS(l.placement_offset)
                            + :'generic_bridge_overhang_m'::double precision,
                        0.05
                    )
                ),
                'endcap=flat join=mitre'
            )
        ),
        3
    ) AS geom
FROM _generic_bridge_lines l;

CREATE INDEX _generic_bridge_buffers_geom_idx
    ON _generic_bridge_buffers USING GIST (geom);
ANALYZE _generic_bridge_buffers;


----------------------------------------------------------------------
-- 4) Cluster nearby same-layer leftovers (road + sidewalk + track)
--    and union. osm_id / osm_type from the longest line; name from
--    the longest line that has bridge:name.
----------------------------------------------------------------------

CREATE TEMP TABLE _generic_bridge_clustered ON COMMIT DROP AS
SELECT
    b.*,
    ST_ClusterDBSCAN(
        b.geom,
        metres(:'generic_bridge_cluster_eps_m'::double precision),
        1
    ) OVER (PARTITION BY b.layer_norm) AS cid
FROM _generic_bridge_buffers b
WHERE b.geom IS NOT NULL
  AND NOT ST_IsEmpty(b.geom);

CREATE TEMP TABLE _generic_bridge_dissolved ON COMMIT DROP AS
SELECT
    (array_agg(c.osm_type ORDER BY c.line_len DESC))[1] AS osm_type,
    (array_agg(c.osm_id ORDER BY c.line_len DESC))[1] AS osm_id,
    (array_agg(c.layer ORDER BY c.line_len DESC))[1] AS layer,
    (
        array_agg(c.bridge_name ORDER BY c.line_len DESC)
            FILTER (WHERE c.bridge_name IS NOT NULL)
    )[1] AS name,
    ST_UnaryUnion(ST_Collect(c.geom)) AS geom
FROM _generic_bridge_clustered c
GROUP BY c.layer_norm, c.cid;


----------------------------------------------------------------------
-- 5) Insert valid polygons above the min-area filter.
----------------------------------------------------------------------

INSERT INTO bridge (
    osm_type,
    osm_id,
    man_made,
    name,
    layer,
    source,
    geom
)
SELECT
    d.osm_type,
    d.osm_id,
    'bridge'::text,
    d.name,
    d.layer,
    'generic'::text,
    dumped.geom
FROM _generic_bridge_dissolved d
CROSS JOIN LATERAL ST_Dump(
    ST_CollectionExtract(ST_MakeValid(d.geom), 3)
) AS dumped(path, geom)
WHERE dumped.geom IS NOT NULL
  AND NOT ST_IsEmpty(dumped.geom)
  AND ST_GeometryType(dumped.geom) = 'ST_Polygon'
  AND ST_Area(dumped.geom) / (metres(1) * metres(1))
      >= :'generic_bridge_min_area_m2'::double precision;

COMMIT;
