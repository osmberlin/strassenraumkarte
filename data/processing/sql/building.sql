-- Create geometries for all building parts with information on height and floating building parts as well as lines to represent the edges of buildings

-- Parameters: processing/sql/params/params.sql

\i 'processing/sql/params/params.sql'
\i 'processing/sql/helper/metres.sql'
\i 'processing/sql/helper/polygon_extrude.sql'

SET work_mem = '256MB';

SELECT Find_SRID('public', 'building', 'geom') AS building_srid \gset


-- 1) Preparation: Distinguish building parts by height and floating building areas

-- Step A: For buildings: derive height from building:levels or use default building heights
UPDATE building
SET height = 
    CASE 
        -- derive height from building:levels...
        WHEN "building:levels" IS NOT NULL THEN "building:levels" * 3
        -- ...or use default building heights: 3m for roofs and service buildings, 5m otherwise
        WHEN building IN ('roof', 'service') THEN 3
        ELSE 5
    END
WHERE
    height IS NULL
    AND "building:part" IS NULL
    AND building IS NOT NULL;
    
-- Step B: For building:parts: adopt heigth from their building outlines, if not explicitly specified
-- A part inside several outlines (e.g. station within train_station) takes the
-- smallest one; UPDATE ... FROM would otherwise pick an arbitrary match.
UPDATE building AS part
SET height =
    CASE
        WHEN part."building:levels" IS NOT NULL THEN
            CASE
                -- derive height from building if it has the same building:levels number, but a height attribute
                WHEN part."building:levels" = outline."building:levels" AND outline.height IS NOT NULL THEN outline.height
                -- else derive height from building:part building:levels...
                ELSE part."building:levels" * 3
            END
        -- ...or adopt from building outline
        ELSE outline.height
    END
FROM (
    SELECT DISTINCT ON (p.ctid)
        p.ctid AS part_ctid,
        o."building:levels",
        o.height
    FROM building AS p
    JOIN building AS o
        ON o."building" IS NOT NULL
       AND ST_Contains(o.geom, p.geom)
    WHERE p.height IS NULL
      AND p."building:part" IS NOT NULL
    ORDER BY p.ctid, ST_Area(o.geom), o.osm_type, o.osm_id
) AS outline
WHERE part.ctid = outline.part_ctid;

-- Step C: Workaround for flawed building:parts that aren't fully contained in building outlines and therefore still have no height (indicator for mapping errors)
WITH overlap_areas AS (
    SELECT
        part.osm_type AS part_type,
        part.osm_id AS part_id,
        outline.osm_type AS outline_type,
        outline.osm_id AS outline_id,
        outline.building AS outline_building,
        outline."building:levels" AS outline_building_levels,
        outline.height AS outline_height,
        ST_Area(ST_Intersection(part.geom, outline.geom)) AS intersection_area
    FROM 
        building AS part
    JOIN 
        building AS outline
    ON 
        ST_Intersects(part.geom, outline.geom)
    WHERE 
        part.height IS NULL 
        AND part."building:part" IS NOT NULL
        AND outline."building" IS NOT NULL
),
best_matches AS (
    SELECT
        part_type,
        part_id,
        outline_id,
        outline_building,
        outline_building_levels,
        outline_height,
        ROW_NUMBER() OVER (PARTITION BY part_type, part_id ORDER BY intersection_area DESC, outline_type, outline_id) AS rank
    FROM 
        overlap_areas
)
UPDATE building AS part
SET height = 
    CASE
        WHEN best_matches.outline_height IS NOT NULL THEN best_matches.outline_height
        WHEN best_matches.outline_building_levels IS NOT NULL THEN best_matches.outline_building_levels * 3
        WHEN best_matches.outline_building IN ('roof', 'service') THEN 3
        ELSE 5
    END
FROM best_matches
WHERE part.osm_type = best_matches.part_type AND part.osm_id = best_matches.part_id AND best_matches.rank = 1;

-- Step D: There can still be some parts without height attribute, namely building:parts that don't intersect building outlines at all (also an indicator for mapping errors)
UPDATE building
SET height =
    CASE
        WHEN "building:levels" IS NOT NULL THEN "building:levels" * 3
        WHEN building IN ('roof', 'service') OR "building:part" IN ('roof', 'service') THEN 3
        ELSE 5
    END
WHERE
    height IS NULL;

-- Step E: Merge "building:min_level" > 0 and "min_height" > 0 and roofs to a simple "floating" true/false attribute
ALTER TABLE building ADD COLUMN IF NOT EXISTS floating BOOLEAN;

UPDATE building
SET floating = 
    CASE 
        WHEN "building:min_level" > 0 OR "min_height" > 0 OR "building" = 'roof' OR "building:part" = 'roof' THEN TRUE
        ELSE FALSE
    END;

ANALYZE building;


-- 2) Create a table that contains exactly one area for each location within building areas, according to the different height and floating attributes of all parts

BEGIN; -- Using BEGIN-END-transaction for autodeleting temporary tables at the end

-- Step A: Extract all building and building part boundaries ("blade")
CREATE TEMP TABLE temp_edges AS
SELECT ST_Union(ST_Boundary(geom)) AS geom
FROM building;

-- Step B: Use these "blade" to split the total building area to create exactly one polygon ("face") for each part of the building
-- The faces form a noded polygonal coverage, which allows ST_CoverageUnion for all dissolve steps below
CREATE TEMP TABLE temp_parts_raw AS
SELECT
    ROW_NUMBER() OVER () AS face_id,
    geom,
    ST_PointOnSurface(geom) AS pt
FROM (
    SELECT (ST_Dump(ST_Polygonize(geom))).geom AS geom
    FROM temp_edges
) faces;

ANALYZE temp_parts_raw;

-- Step C: Fetch height and floating attributes from building parts or building outlines (if there are no parts)
-- Faces never cross a building boundary, so a face lies within a building exactly if an interior point of the face does
-- (faces outside all buildings, e.g. enclosed courtyards, find no building and are dropped)
CREATE TEMP TABLE temp_parts_single AS
WITH building_overlap AS (
    SELECT
        face.face_id,
        building.height,
        building.floating,
        building.layer,
        (building.building IS NULL) AS is_part
    FROM temp_parts_raw face
    JOIN building ON ST_Intersects(building.geom, face.pt)
),
face_attributes AS (
    SELECT
        face_id,
        -- from all parts at this location, pick the maximum height value (from building parts, or from builing outlines, if there are no parts)
        COALESCE(
            MAX(height) FILTER (WHERE is_part),
            MAX(height)
        ) AS height,
        -- layer as mapped in OSM, picked like height: from building parts, or from the outline if there are no parts;
        -- no layer tag at all = layer 0
        COALESCE(
            MAX(layer) FILTER (WHERE is_part),
            MAX(layer),
            0
        ) AS layer,
        -- from all parts at this location, pick a fitting floating value...
        CASE
            WHEN BOOL_OR(floating = false) FILTER (WHERE is_part) THEN FALSE -- floating=false, if there is a non-floating building part at this location,
            WHEN COUNT(*) FILTER (WHERE is_part) > 0 THEN TRUE  -- or floating=true otherwise (if there are building parts existing)
            WHEN BOOL_OR(floating = false) THEN FALSE  -- or floating=false, if there are no building parts, but a non-floating building outline
            ELSE TRUE  -- or floating=true, if the whole building is floating (e.g. roofs)
        END AS floating
    FROM building_overlap
    GROUP BY face_id
)
SELECT
    face.geom,
    face_attributes.height,
    face_attributes.floating,
    face_attributes.layer,
    -- id of the group of touching faces: dissolving per cluster keeps every union small
    ST_ClusterDBSCAN(face.geom, 0, 1) OVER () AS cluster_id
FROM face_attributes
JOIN temp_parts_raw face USING (face_id);

CREATE INDEX temp_parts_single_geom_idx ON temp_parts_single USING GIST (geom);
ANALYZE temp_parts_single;

-- Step D: Create a persistent table with polygons for rendering different building/height levels (merge building parts by height and floating)
-- ST_CoverageUnion drops the SRID and can return self-touching rings, so SRID and validity have to be restored
DROP TABLE IF EXISTS building_parts;

CREATE TABLE building_parts AS
-- ST_Normalize: the ring start of the union follows the input row order
SELECT height, floating, layer, ST_Normalize((ST_Dump(ST_SetSRID(ST_CollectionExtract(ST_MakeValid(ST_CoverageUnion(geom)), 3), :building_srid))).geom) AS geom
FROM temp_parts_single
GROUP BY cluster_id, height, floating, layer;

-- Step E: Merge building parts by height (and layer) only (dissolved into individual polygons, not multipolygons)
DROP TABLE IF EXISTS building_parts_dissolved_height;

CREATE TABLE building_parts_dissolved_height AS
SELECT height, layer, ST_Normalize((ST_Dump(ST_SetSRID(ST_CollectionExtract(ST_MakeValid(ST_CoverageUnion(geom)), 3), :building_srid))).geom) AS geom
FROM temp_parts_single
GROUP BY cluster_id, height, layer;

-- Step F: Extrude building areas into shade polygons (NE direction; length asymptotic in height)
-- The sweep itself lives in helper/polygon_extrude.sql (shared with platform.sql).
DROP TABLE IF EXISTS building_shade;

CREATE TABLE building_shade AS
WITH src AS (
    SELECT
        ROW_NUMBER() OVER (ORDER BY height, layer, ST_AsEWKB(ST_Normalize(geom))) AS id,
        height,
        layer,
        -- normalised ring start: the extrusion depends on the start vertex,
        -- which otherwise follows the coverage union's input order
        ST_ForcePolygonCCW(ST_Normalize(ST_MakeValid(geom))) AS geom,
        :'building_shade_base_m'::double precision
            + (:'building_shade_max_m'::double precision
               - :'building_shade_base_m'::double precision)
              * (1.0 - exp(
                    -GREATEST(
                        COALESCE(height, 0) - :'building_shade_height_offset_m'::double precision,
                        0
                    )
                      / :'building_shade_height_scale_m'::double precision
                ))
            AS shade_len_m
    FROM building_parts_dissolved_height
    WHERE geom IS NOT NULL AND NOT ST_IsEmpty(geom)
)
SELECT
    height,
    layer,
    polygon_extrude(
        geom,
        metres(shade_len_m) * cos(radians(:'building_shade_angle_deg'::double precision)),
        metres(shade_len_m) * sin(radians(:'building_shade_angle_deg'::double precision))
    ) AS geom
FROM src
ORDER BY id;

CREATE INDEX building_shade_geom_idx ON building_shade USING GIST (geom);


-- 3) Create building footprint outlines (the outlines of building areas that are connected to the ground) and derive whether they are covered by floating building parts or not

-- Step A: Create building footprints (per layer)
CREATE TEMP TABLE temp_building_footprints AS
SELECT layer, (ST_Dump(ST_SetSRID(ST_CollectionExtract(ST_MakeValid(ST_CoverageUnion(geom)), 3), :building_srid))).geom AS geom
FROM temp_parts_single
WHERE floating IS false
GROUP BY cluster_id, layer;

CREATE INDEX temp_building_footprints_geom_idx ON temp_building_footprints USING GIST (geom);
ANALYZE temp_building_footprints;

-- Step B: Prepare building "footlines" (outlines of the footprints)
CREATE TEMP TABLE temp_building_footlines AS
SELECT ROW_NUMBER() OVER () AS id, layer, geom
FROM (
    SELECT layer, (ST_DumpSegments(geom)).geom AS geom
    FROM temp_building_footprints
) segments;

ALTER TABLE temp_building_footlines ADD COLUMN covered BOOLEAN DEFAULT false;

CREATE INDEX temp_building_footlines_geom_idx ON temp_building_footlines USING GIST (geom);
ANALYZE temp_building_footlines;

-- Step C: Spatial query to distinguish covered from uncovered lines
CREATE TEMP TABLE temp_building_dissolved AS
SELECT geom, ST_Boundary(geom) AS boundary
FROM (
    SELECT (ST_Dump(ST_SetSRID(ST_CollectionExtract(ST_MakeValid(ST_CoverageUnion(geom)), 3), :building_srid))).geom AS geom
    FROM temp_parts_single
    GROUP BY cluster_id
) dissolved;

ANALYZE temp_building_dissolved;

-- Most candidate segments lie exactly on the polygon boundary, where ST_Contains can't use its prepared fast path
-- and computes a full relate. A cheap (prepared) midpoint test with a minimum distance to the boundary leaves only
-- interior candidates for the exact test. The polygon must be the outer side of the lateral join to stay prepared;
-- OFFSET 0 keeps the planner from flattening the subquery.
-- The ids are collected in a separate (analyzed) table, as the planner underestimates the subquery result
-- and would otherwise pick a nested loop for the update.
CREATE TEMP TABLE temp_building_footlines_covered AS
SELECT footline.id
FROM temp_building_dissolved dissolved
CROSS JOIN LATERAL (
    SELECT temp_building_footlines.id, temp_building_footlines.geom
    FROM temp_building_footlines
    WHERE
        temp_building_footlines.geom && dissolved.geom
        AND ST_Contains(dissolved.geom, ST_LineInterpolatePoint(temp_building_footlines.geom, 0.5))
        AND NOT ST_DWithin(dissolved.boundary, ST_LineInterpolatePoint(temp_building_footlines.geom, 0.5), 1e-6)
    OFFSET 0
) footline
WHERE ST_Contains(dissolved.geom, footline.geom);

ANALYZE temp_building_footlines_covered;

UPDATE temp_building_footlines
SET covered = true
FROM temp_building_footlines_covered covered
WHERE temp_building_footlines.id = covered.id;

-- Step D: Add building separation lines ("walls" between buildings) to footlines
CREATE TEMP TABLE temp_building_outlines AS
SELECT (ST_DumpSegments(ST_Union(ST_Boundary(geom)))).geom AS geom
FROM building
WHERE building IS NOT NULL;

CREATE INDEX temp_building_outlines_geom_idx ON temp_building_outlines USING GIST (geom);
ANALYZE temp_building_outlines;

-- same two-stage containment test as in step C
INSERT INTO temp_building_footlines (layer, geom)
SELECT footprint.layer, outline.geom
FROM (
    SELECT layer, geom, ST_Boundary(geom) AS boundary
    FROM temp_building_footprints
) footprint
CROSS JOIN LATERAL (
    SELECT temp_building_outlines.geom
    FROM temp_building_outlines
    WHERE
        temp_building_outlines.geom && footprint.geom
        AND ST_Contains(footprint.geom, ST_LineInterpolatePoint(temp_building_outlines.geom, 0.5))
        AND NOT ST_DWithin(footprint.boundary, ST_LineInterpolatePoint(temp_building_outlines.geom, 0.5), 1e-6)
    OFFSET 0
) outline
WHERE ST_Contains(footprint.geom, outline.geom);

-- Step E: Dissolve footlines by covered status and layer, store in persistent table
DROP TABLE IF EXISTS building_lines;

CREATE TABLE building_lines AS
SELECT
    CASE
        WHEN covered = true THEN 'footline_covered'
        ELSE 'footline_uncovered'
    END AS class,
    layer,
    -- the segments are already free of duplicates (footprints don't share edges, separators lie inside them), so no union is needed;
    -- normalised segments in a fixed order and normalised results: direction and start of the merged lines (dash phase)
    -- would otherwise follow the input row order
    ST_Normalize((ST_Dump(ST_LineMerge(ST_Collect(ST_Normalize(geom) ORDER BY ST_AsEWKB(ST_Normalize(geom)))))).geom) AS geom
FROM temp_building_footlines
GROUP BY covered, layer;


-- 4) Add all lines to the persistent building lines layer that are interesting for building rendering:
--    - footprints (covered and non-covered) – already included (see above)
--    - building part outlines
-- Roof ridges and edges stay in roof_lines (import) and are not building lines.

-- Insert building part outlines (the noded "blade" from step 2A equals the union of all face boundaries).
-- Each noded edge borders the same one or two faces along its whole length; it gets the layer of each
-- adjacent face (an edge between faces of different layers is drawn in both layers).
INSERT INTO building_lines (class, layer, geom)
SELECT DISTINCT ON (edge.id, face.layer)
    'part_outline' AS class,
    face.layer,
    ST_Normalize(edge.geom)
FROM (
    SELECT ROW_NUMBER() OVER () AS id, d.geom
    FROM temp_edges, ST_Dump(temp_edges.geom) AS d
) edge
JOIN temp_parts_single face
  ON ST_DWithin(face.geom, ST_LineInterpolatePoint(edge.geom, 0.5), 1e-6)
ORDER BY edge.id, face.layer;

END; -- delete temporary tables

CREATE INDEX building_lines_geom_idx ON building_lines USING GIST (geom);

-- DROP TABLE IF EXISTS building;
