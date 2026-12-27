-- Keep only elevators that are located outdoors.
-- Elevators tagged indoor=* / location=indoor|underground|underwater and elevators that only
-- serve levels below ground are already skipped during import (osm_import.lua).
-- Here, elevators inside building outlines are removed, since many indoor elevators
-- (stations, shopping centres) lack indoor tags.
-- Open structures (roofs, carports, bridges) and elevator towers themselves
-- (building=elevator, or the elevator area itself tagged building=*) do not count as indoor.
-- Elevator nodes with entrance markers (subclass e.g. 'subway;s-train', see osm_import.lua)
-- are not removed but turned into plain entrances, so the marker stays visible.

-- Parameters: processing/sql/params/params.sql

\i 'processing/sql/params/params.sql'


BEGIN;

-- Step A: elevator nodes inside a building
CREATE TEMP TABLE temp_elevator_indoor ON COMMIT DROP AS
SELECT DISTINCT feature.osm_type, feature.osm_id
FROM feature_node feature
JOIN building
    ON ST_Intersects(building.geom, feature.geom)
WHERE feature.class = 'elevator'
    AND building.building IS NOT NULL
    AND building."building:part" IS NULL
    AND building.building NOT IN ('roof', 'carport', 'bridge', 'elevator');

-- Step A1: with entrance markers -> keep as entrance (marker only, no elevator symbol)
UPDATE feature_node feature
SET class = 'entrance'
FROM temp_elevator_indoor indoor
WHERE feature.osm_type = indoor.osm_type
    AND feature.osm_id = indoor.osm_id
    AND feature.subclass IS NOT NULL
    AND feature.subclass <> 'is_building';

-- Step A2: all other indoor elevators -> remove
DELETE FROM feature_node feature
USING temp_elevator_indoor indoor
WHERE feature.osm_type = indoor.osm_type
    AND feature.osm_id = indoor.osm_id
    AND feature.class = 'elevator';

-- Step B: elevator areas whose interior point lies inside another building
DELETE FROM feature_polygon feature
USING building
WHERE feature.class = 'elevator'
    AND NOT (building.osm_type = feature.osm_type AND building.osm_id = feature.osm_id)
    AND building.building IS NOT NULL
    AND building."building:part" IS NULL
    AND building.building NOT IN ('roof', 'carport', 'bridge', 'elevator')
    AND ST_Intersects(building.geom, ST_PointOnSurface(feature.geom))
    -- elevator mapped as its own building, overlapping a neighbouring outline slightly: keep
    AND ST_Area(ST_Intersection(building.geom, feature.geom)) > 0.5 * ST_Area(feature.geom);

COMMIT;
