-- Orients quay lines so that the water lies on their right-hand side.
-- The quay line symbol (same as barrier=retaining_wall) draws its ticks on the
-- right of the line direction. OSM mappers draw quays in both directions, so
-- the side is derived from the data: at nine positions along each line probe
-- points are placed 3, 8 and 15 m to the left and to the right (the mapped
-- water area often stops short of the quay line); a line with
-- more probes in the water on its left than on its right is reversed. Lines
-- without water on either side keep their OSM direction.
-- Point-in-polygon probes instead of buffer/intersection areas: no overlay
-- operation, so no GEOS topology exceptions (see helper/geos_safe.sql).
--
-- Dependency: feature_way (import), water_body_dissolved from water_body.sql;
--             metres() from crs_scale.sql

WITH probes AS (
    SELECT
        quay.osm_type,
        quay.osm_id,
        d,
        ST_LineInterpolatePoint(quay.geom, f) AS p,
        -- direction of the line at the probe position
        ST_Azimuth(
            ST_LineInterpolatePoint(quay.geom, GREATEST(f - 0.02, 0)),
            ST_LineInterpolatePoint(quay.geom, LEAST(f + 0.02, 1))
        ) AS az
    FROM feature_way quay
    CROSS JOIN generate_series(0.1, 0.9, 0.1) AS f
    CROSS JOIN unnest(ARRAY[3, 8, 15]) AS d
    WHERE quay.class = 'quay'
        AND ST_Length(quay.geom) > 0
),
probe_points AS (
    SELECT
        osm_type,
        osm_id,
        -- azimuth is clockwise from north: left = az - 90°, right = az + 90°
        ST_Translate(p, metres(d) * sin(az - pi() / 2), metres(d) * cos(az - pi() / 2)) AS left_p,
        ST_Translate(p, metres(d) * sin(az + pi() / 2), metres(d) * cos(az + pi() / 2)) AS right_p
    FROM probes
    WHERE az IS NOT NULL
),
sides AS (
    SELECT
        pp.osm_type,
        pp.osm_id,
        COUNT(*) FILTER (WHERE EXISTS (
            SELECT 1 FROM water_body_dissolved water
            WHERE water.geom && pp.left_p AND ST_Intersects(water.geom, pp.left_p)
        )) AS wet_left,
        COUNT(*) FILTER (WHERE EXISTS (
            SELECT 1 FROM water_body_dissolved water
            WHERE water.geom && pp.right_p AND ST_Intersects(water.geom, pp.right_p)
        )) AS wet_right
    FROM probe_points pp
    GROUP BY pp.osm_type, pp.osm_id
)
UPDATE feature_way quay
SET geom = ST_Reverse(quay.geom)
FROM sides
WHERE quay.class = 'quay'
    AND quay.osm_type = sides.osm_type
    AND quay.osm_id = sides.osm_id
    AND sides.wet_left > sides.wet_right;
