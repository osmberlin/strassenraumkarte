-- Flow direction of weirs, dams and waterfalls (feature_node, feature_way: class weir, dam, waterfall).
--
-- direction = azimuth (degrees, clockwise from north) in which the water flows at the object: the direction of
-- the closest waterway line (river, stream, canal, ditch, drain; OSM draws these in flow direction) at the
-- closest point to the middle of the object. Without a waterway line within max_dist the direction stays NULL
-- (symbol without upstream/downstream marking). An explicit OSM direction is kept.
--
-- Also sets subclass (in_area / on_line) for the style, see the end of the script.
--
-- Dependency: feature_node, feature_way, waterway, water_body from import; metres() from crs_scale.sql

\i 'processing/sql/helper/metres.sql'

BEGIN;

CREATE TEMP TABLE temp_water_feature ON COMMIT DROP AS
SELECT 'node'::text AS src, osm_id, geom AS pt
FROM feature_node
WHERE class IN ('weir', 'dam', 'waterfall') AND direction IS NULL
UNION ALL
SELECT 'way', osm_id, ST_LineInterpolatePoint(geom, 0.5)
FROM feature_way
WHERE class IN ('weir', 'dam', 'waterfall') AND direction IS NULL AND GeometryType(geom) = 'LINESTRING';

CREATE TEMP TABLE temp_water_feature_flow ON COMMIT DROP AS
SELECT DISTINCT ON (f.src, f.osm_id)
    f.src,
    f.osm_id,
    w.waterway,
    w.width AS waterway_width,
    ST_Azimuth(
        ST_LineInterpolatePoint(w.geom, GREATEST(0.0, ST_LineLocatePoint(w.geom, f.pt) - d.delta)),
        ST_LineInterpolatePoint(w.geom, LEAST(1.0, ST_LineLocatePoint(w.geom, f.pt) + d.delta))
    ) AS azimuth
FROM temp_water_feature f
JOIN waterway w
    ON w.waterway IN ('river', 'stream', 'canal', 'ditch', 'drain')
   AND ST_DWithin(w.geom, f.pt, metres(30))
   AND GeometryType(w.geom) = 'LINESTRING'
CROSS JOIN LATERAL (
    SELECT metres(4.0) / NULLIF(ST_Length(w.geom), 0) AS delta
) d
WHERE d.delta IS NOT NULL
ORDER BY f.src, f.osm_id, ST_Distance(w.geom, f.pt), w.osm_id;

UPDATE feature_node n
SET direction = ROUND(DEGREES(t.azimuth))::real
FROM temp_water_feature_flow t
WHERE t.src = 'node'
  AND n.osm_id = t.osm_id
  AND n.class IN ('weir', 'dam', 'waterfall')
  AND n.direction IS NULL
  AND t.azimuth IS NOT NULL;

UPDATE feature_way w
SET direction = ROUND(DEGREES(t.azimuth))::real
FROM temp_water_feature_flow t
WHERE t.src = 'way'
  AND w.osm_id = t.osm_id
  AND w.class IN ('weir', 'dam', 'waterfall')
  AND w.direction IS NULL
  AND t.azimuth IS NOT NULL;

-- Width of the water at weirs, dams and waterfalls given as points (symbol length across the flow):
-- cut a line across the flow through the object with the water bodies and take the piece at the object.
-- Without a water body polygon (line waterway): width tag of the waterway, else a default by waterway type.
-- The width tag of the object itself is not used (for waterfalls it is the height of a drop or a fraction of the stream).
CREATE OR REPLACE FUNCTION pg_temp.water_width_at(pt geometry, azimuth_deg double precision) RETURNS double precision
LANGUAGE plpgsql STABLE AS $$
DECLARE
    probe geometry;
    result double precision;
BEGIN
    probe := ST_MakeLine(
        ST_Translate(pt, metres(60) * sin(radians(azimuth_deg + 90)), metres(60) * cos(radians(azimuth_deg + 90))),
        ST_Translate(pt, -metres(60) * sin(radians(azimuth_deg + 90)), -metres(60) * cos(radians(azimuth_deg + 90)))
    );
    SELECT ST_Length(piece.geom) / metres(1) INTO result
    FROM water_body wb
    CROSS JOIN LATERAL ST_Dump(ST_Intersection(wb.geom, probe)) AS piece
    WHERE wb.geom && probe
      AND ST_Dimension(piece.geom) = 1
      AND ST_DWithin(piece.geom, pt, metres(1.5))
    ORDER BY ST_Distance(piece.geom, pt), piece.path
    LIMIT 1;
    RETURN result;
EXCEPTION WHEN OTHERS THEN
    RETURN NULL;
END
$$;

UPDATE feature_node n
SET width = ROUND(GREATEST(1.0, COALESCE(
        pg_temp.water_width_at(n.geom, n.direction),
        NULLIF(t.waterway_width, 0),
        CASE t.waterway WHEN 'river' THEN 10 WHEN 'canal' THEN 8 WHEN 'stream' THEN 2 WHEN 'ditch' THEN 1.5 ELSE 1.2 END
    ))::numeric, 1)
FROM temp_water_feature_flow t
WHERE t.src = 'node'
  AND n.osm_id = t.osm_id
  AND n.class IN ('weir', 'dam', 'waterfall')
  AND n.direction IS NOT NULL;

-- subclass: in_area = lies in or at a water body polygon, on_line = only on a waterway line (drawn lighter,
-- because the waterway line is dark)
UPDATE feature_node n
SET subclass = CASE WHEN EXISTS (
        SELECT 1 FROM water_body wb
        WHERE wb.geom && ST_Expand(n.geom, metres(1)) AND ST_DWithin(wb.geom, n.geom, metres(1))
    ) THEN 'in_area' ELSE 'on_line' END
WHERE n.class IN ('weir', 'dam', 'waterfall');

UPDATE feature_way w
SET subclass = CASE WHEN EXISTS (
        SELECT 1 FROM water_body wb
        WHERE wb.geom && ST_Expand(w.geom, metres(1))
          AND ST_DWithin(wb.geom, ST_LineInterpolatePoint(w.geom, 0.5), metres(1))
    ) THEN 'in_area' ELSE 'on_line' END
WHERE w.class IN ('weir', 'dam', 'waterfall') AND GeometryType(w.geom) = 'LINESTRING';

COMMIT;
