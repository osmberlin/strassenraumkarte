-- highway_area_merge.sql — merge centerline highway_areas into highway_area (OSM polygons).
-- Depends on: highway_areas (highway_area_centerline_junctions.sql).
-- OSM highway_area rows already have source = osm_feature from import (osm_import.lua).
--
-- After the merge, traffic islands are punched out of road/motorway polygons on
-- the same layer and then deleted. Path/service areas are built afterwards and
-- therefore no longer clip their centerlines against the islands.

INSERT INTO highway_area (
    osm_type,
    osm_id,
    source,
    "area:highway",
    surface,
    "sett:length",
    type,
    class,
    role,
    subclass,
    construction,
    street_class,
    markings,
    direction,
    temporary,
    symbol,
    tunnel,
    hierarchy,
    layer,
    geom
)
SELECT
    ha.osm_type,
    ha.osm_id,
    'centerline'::text AS source,
    ha.highway,
    ha.surface,
    ha."sett:length",
    ha.type,
    ha.class,
    ha.role,
    NULL::text AS subclass,
    ha.construction,
    NULL::text AS street_class,
    NULL::text AS markings,
    NULL::real AS direction,
    NULL::text AS temporary,
    NULL::text AS symbol,
    ha.tunnel,
    ha.hierarchy,
    ha.layer,
    dumped.geom
FROM highway_areas ha
CROSS JOIN LATERAL ST_Dump(ha.geom) AS dumped(path, geom)
WHERE dumped.geom IS NOT NULL
  AND NOT ST_IsEmpty(dumped.geom)
  AND ST_GeometryType(dumped.geom) = 'ST_Polygon';

DROP TABLE IF EXISTS highway_areas;

-- Punch traffic islands out of road/motorway, then drop the island rows.
-- A mere touch (intersection area 0) stays unchanged. Empty parts and
-- fragments under 0.1 (same ST_Area unit as the centerline filters) are dropped.
DROP TABLE IF EXISTS _traffic_island;
CREATE TEMP TABLE _traffic_island AS
SELECT
    layer,
    ST_UnaryUnion(ST_Collect(geom ORDER BY ST_AsEWKB(geom))) AS geom
FROM highway_area
WHERE "area:highway" = 'traffic_island'
  AND geom IS NOT NULL
  AND NOT ST_IsEmpty(geom)
GROUP BY layer;

CREATE INDEX _traffic_island_geom_idx ON _traffic_island USING GIST (geom);
ANALYZE _traffic_island;

DROP TABLE IF EXISTS _island_punch;
CREATE TEMP TABLE _island_punch AS
SELECT
    ha.osm_type,
    ha.osm_id,
    ha.source,
    ha."area:highway",
    ha.surface,
    ha."surface:colour",
    ha."sett:length",
    ha.type,
    ha.class,
    ha.role,
    ha.subclass,
    ha.construction,
    ha.street_class,
    ha.markings,
    ha.direction,
    ha.temporary,
    ha.symbol,
    ha.tunnel,
    ha.hierarchy,
    ha.layer,
    ha.informal,
    dumped.geom
FROM highway_area ha
INNER JOIN _traffic_island i
    ON i.layer IS NOT DISTINCT FROM ha.layer
   AND ha.geom && i.geom
   AND ST_Intersects(ha.geom, i.geom)
   AND ST_Area(ST_Intersection(ha.geom, i.geom)) > 0
CROSS JOIN LATERAL ST_Dump(
    ST_CollectionExtract(
        ST_MakeValid(
            ST_Difference(ST_MakeValid(ha.geom), i.geom)
        ),
        3
    )
) AS dumped(path, geom)
WHERE ha.type IN ('road', 'motorway')
  AND dumped.geom IS NOT NULL
  AND NOT ST_IsEmpty(dumped.geom)
  AND ST_GeometryType(dumped.geom) = 'ST_Polygon'
  AND ST_Area(dumped.geom) >= 0.1;

BEGIN;

DELETE FROM highway_area ha
USING _traffic_island i
WHERE ha.type IN ('road', 'motorway')
  AND i.layer IS NOT DISTINCT FROM ha.layer
  AND ha.geom && i.geom
  AND ST_Intersects(ha.geom, i.geom)
  AND ST_Area(ST_Intersection(ha.geom, i.geom)) > 0;

INSERT INTO highway_area (
    osm_type,
    osm_id,
    source,
    "area:highway",
    surface,
    "surface:colour",
    "sett:length",
    type,
    class,
    role,
    subclass,
    construction,
    street_class,
    markings,
    direction,
    temporary,
    symbol,
    tunnel,
    hierarchy,
    layer,
    informal,
    geom
)
SELECT
    osm_type,
    osm_id,
    source,
    "area:highway",
    surface,
    "surface:colour",
    "sett:length",
    type,
    class,
    role,
    subclass,
    construction,
    street_class,
    markings,
    direction,
    temporary,
    symbol,
    tunnel,
    hierarchy,
    layer,
    informal,
    geom
FROM _island_punch;

DELETE FROM highway_area
WHERE "area:highway" = 'traffic_island';

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM _island_punch p
        WHERE NOT EXISTS (
            SELECT 1
            FROM highway_area ha
            WHERE ha.osm_id = p.osm_id
              AND ha.osm_type = p.osm_type
              AND ha."area:highway" IS NOT DISTINCT FROM p."area:highway"
        )
    ) THEN
        RAISE EXCEPTION 'punched highway_area rows disappeared while deleting traffic islands';
    END IF;
END $$;

COMMIT;

DROP INDEX IF EXISTS highway_area_geom_idx;
CREATE INDEX highway_area_geom_idx ON highway_area USING GIST (geom);
ANALYZE highway_area;
