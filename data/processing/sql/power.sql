-- Direction and size of power supports (feature_node, class power_pole / power_tower / power_portal /
-- power_catenary_mast).
--
--   * tower, pole, portal: lie in a line -> direction = azimuth of the overhead line (feature_way, class
--     power_line / power_minor_line) at the support. A symbol drawn with this angle has its cross arms across
--     the line. The voltage of the line is copied onto the support if the support has none.
--   * catenary_mast: stands next to a railway or tram track (or street) -> direction = azimuth from the mast
--     to the closest track (railway_way) or road (highway), so the arm of the symbol points to the track.
--   * portal (end of lines): direction = mean azimuth of the lines leaving it, else azimuth of the closest track.
--
-- width = size of the symbol in m (cross arm span for towers); set if the support has no width tag:
--   tower: from voltage (>= 220 kV: 10, >= 110 kV: 7, >= 20 kV: 4.5), without voltage from the design
--   pole: 1.2, catenary_mast: 0.6, portal: distance of its closest track pair is unknown -> 8
--
-- Existing direction values from OSM are kept.
--
-- Dependency: feature_node, feature_way from import; railway_way, highway from import; metres() from crs_scale.sql

\i 'processing/sql/helper/metres.sql'

BEGIN;

-- Voltage of a line as number in V (OSM: "110000;380000" -> 380000, "110" is read as kV)
CREATE OR REPLACE FUNCTION pg_temp.voltage_v(voltage text) RETURNS integer
LANGUAGE sql IMMUTABLE AS $$
    SELECT max(CASE WHEN v < 1000 THEN v * 1000 ELSE v END)::integer
    FROM (SELECT m[1]::bigint AS v FROM regexp_matches(voltage, '(\d+)', 'g') AS m) s
$$;

-- Step 1: supports in a line take direction and voltage from the line
CREATE TEMP TABLE temp_power_line_support ON COMMIT DROP AS
SELECT DISTINCT ON (n.osm_id)
    n.osm_id,
    l.voltage,
    ST_Azimuth(
        ST_LineInterpolatePoint(l.geom, GREATEST(0.0, ST_LineLocatePoint(l.geom, n.geom) - d.delta)),
        ST_LineInterpolatePoint(l.geom, LEAST(1.0, ST_LineLocatePoint(l.geom, n.geom) + d.delta))
    ) AS azimuth
FROM feature_node n
JOIN feature_way l
    ON l.class IN ('power_line', 'power_minor_line')
   AND ST_DWithin(l.geom, n.geom, metres(1.5))
CROSS JOIN LATERAL (
    SELECT metres(3.0) / NULLIF(ST_Length(l.geom), 0) AS delta
) d
WHERE n.class IN ('power_pole', 'power_tower')
  AND d.delta IS NOT NULL
ORDER BY n.osm_id, ST_Distance(l.geom, n.geom), l.class, l.osm_id;

UPDATE feature_node n
SET direction = COALESCE(n.direction, ROUND(DEGREES(s.azimuth))::real),
    voltage = COALESCE(n.voltage, s.voltage)
FROM temp_power_line_support s
WHERE n.osm_id = s.osm_id
  AND n.class IN ('power_pole', 'power_tower');

-- Step 2: catenary masts look to the closest track, otherwise to the closest road
CREATE TEMP TABLE temp_power_mast_target ON COMMIT DROP AS
SELECT DISTINCT ON (osm_id) osm_id, azimuth
FROM (
    SELECT
        n.osm_id,
        ST_Distance(n.geom, t.geom) AS dist,
        ST_Azimuth(n.geom, ST_ClosestPoint(t.geom, n.geom)) AS azimuth
    FROM feature_node n
    JOIN railway_way t
        ON t.railway IN ('rail', 'light_rail', 'tram', 'subway', 'narrow_gauge')
       AND ST_DWithin(n.geom, t.geom, metres(25))
    WHERE n.class = 'power_catenary_mast'
      AND n.direction IS NULL
    UNION ALL
    SELECT
        n.osm_id,
        -- roads count 10 m farther than tracks: a mast at a tram line in the street looks to the track
        ST_Distance(n.geom, h.geom) + metres(10),
        ST_Azimuth(n.geom, ST_ClosestPoint(h.geom, n.geom))
    FROM feature_node n
    JOIN highway h
        ON ST_DWithin(n.geom, h.geom, metres(20))
    WHERE n.class = 'power_catenary_mast'
      AND n.direction IS NULL
      AND h.highway IN ('motorway', 'motorway_link', 'trunk', 'trunk_link', 'primary', 'primary_link', 'secondary', 'secondary_link',
                        'tertiary', 'tertiary_link', 'unclassified', 'residential', 'living_street', 'pedestrian', 'road', 'service')
) c
WHERE azimuth IS NOT NULL
ORDER BY osm_id, dist;

UPDATE feature_node n
SET direction = ROUND(DEGREES(t.azimuth))::real
FROM temp_power_mast_target t
WHERE n.osm_id = t.osm_id
  AND n.class = 'power_catenary_mast'
  AND n.direction IS NULL;

-- Step 3: portals are the end of the lines leaving them: direction = mean azimuth of the lines within 3 m
-- (mean of doubled angles, so opposite line directions do not cancel out). The cross bar of the symbol
-- runs across this direction. Without lines: azimuth of the closest track.
CREATE TEMP TABLE temp_power_portal_lines ON COMMIT DROP AS
SELECT
    n.osm_id,
    DEGREES(ATAN2(SUM(SIN(2 * a.azimuth)), SUM(COS(2 * a.azimuth)))) / 2.0 AS mean_deg
FROM feature_node n
JOIN feature_way l
    ON l.class IN ('power_line', 'power_minor_line')
   AND ST_DWithin(l.geom, n.geom, metres(3))
   AND GeometryType(l.geom) = 'LINESTRING'
CROSS JOIN LATERAL (
    SELECT
        ST_LineLocatePoint(l.geom, n.geom) AS frac,
        LEAST(0.5, metres(5.0) / GREATEST(ST_Length(l.geom), metres(5.0))) AS delta
) loc
CROSS JOIN LATERAL (
    SELECT ST_Azimuth(
        ST_LineInterpolatePoint(l.geom, GREATEST(0.0, loc.frac - loc.delta)),
        ST_LineInterpolatePoint(l.geom, LEAST(1.0, loc.frac + loc.delta))
    ) AS azimuth
) a
WHERE n.class = 'power_portal'
  AND n.direction IS NULL
  AND a.azimuth IS NOT NULL
GROUP BY n.osm_id;

UPDATE feature_node n
SET direction = (ROUND(((t.mean_deg::numeric % 180) + 180) % 180))::real
FROM temp_power_portal_lines t
WHERE n.osm_id = t.osm_id
  AND n.class = 'power_portal'
  AND n.direction IS NULL;

-- Fallback: portals without lines stand across the tracks -> direction of the closest track
CREATE TEMP TABLE temp_power_portal_target ON COMMIT DROP AS
SELECT DISTINCT ON (n.osm_id)
    n.osm_id,
    ST_Azimuth(
        ST_LineInterpolatePoint(t.geom, GREATEST(0.0, ST_LineLocatePoint(t.geom, n.geom) - d.delta)),
        ST_LineInterpolatePoint(t.geom, LEAST(1.0, ST_LineLocatePoint(t.geom, n.geom) + d.delta))
    ) AS azimuth
FROM feature_node n
JOIN railway_way t
    ON t.railway IN ('rail', 'light_rail', 'tram', 'subway', 'narrow_gauge')
   AND ST_DWithin(n.geom, t.geom, metres(15))
CROSS JOIN LATERAL (
    SELECT metres(3.0) / NULLIF(ST_Length(t.geom), 0) AS delta
) d
WHERE n.class = 'power_portal'
  AND n.direction IS NULL
  AND d.delta IS NOT NULL
ORDER BY n.osm_id, ST_Distance(n.geom, t.geom), t.osm_id;

UPDATE feature_node n
SET direction = ROUND(DEGREES(t.azimuth))::real
FROM temp_power_portal_target t
WHERE n.osm_id = t.osm_id
  AND n.class = 'power_portal'
  AND n.direction IS NULL;

-- Step 4: symbol size
UPDATE feature_node
SET width = CASE class
        WHEN 'power_tower' THEN
            CASE
                WHEN pg_temp.voltage_v(voltage) >= 220000 THEN 10
                WHEN pg_temp.voltage_v(voltage) >= 110000 THEN 7
                WHEN pg_temp.voltage_v(voltage) >= 20000 THEN 4.5
                WHEN subclass ~ 'donau|two-level|barrel' THEN 7
                WHEN subclass ~ 'one-level' THEN 4.5
                ELSE 4
            END
        WHEN 'power_pole' THEN 1.2
        WHEN 'power_catenary_mast' THEN 0.6
        WHEN 'power_portal' THEN 8
    END
WHERE class IN ('power_tower', 'power_pole', 'power_catenary_mast', 'power_portal')
  AND width IS NULL;

COMMIT;
