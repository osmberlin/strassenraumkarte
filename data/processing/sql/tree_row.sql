-- Generate trees along natural=tree_row lines.
-- A tree row is a line (landscape_way, class = tree_row) without mapped single trees. Generated points are
-- inserted into the shared "tree" table (source = tree_row_generated) and drawn like any other tree crown.
--
-- Placement is deterministic (hash of osm_id + index) but irregular so rows do not look ruled:
--   * the spacing of every tree is shifted along the line by up to +-tree_row_spacing_jitter_frac of the spacing
--   * every tree is moved by a random offset (x and y, uniform in a disc of radius tree_row_offset_m)
--   * the crown diameter is random but never larger than tree_row_crown_spacing_factor * local spacing,
--     so crowns of neighbours touch or overlap slightly, but never merge into one blob
-- Positions that are less than half a spacing away from a mapped OSM tree are skipped (the row is already
-- partly mapped as single trees).
--
-- Parameters: processing/sql/params/params.sql
-- Dependency: landscape_way, tree (osm_feature) from import; metres() from crs_scale.sql

\i 'processing/sql/params/params.sql'

BEGIN;

-- Step A: rows with segment count (>= 1) and resulting local spacing
CREATE TEMP TABLE temp_tree_row ON COMMIT DROP AS
SELECT
    osm_id,
    geom,
    leaf_type,
    COALESCE(layer, 0) AS layer,
    ST_IsClosed(geom) AS is_closed,
    n,
    (len_m / n) AS spacing_m
FROM (
    SELECT
        osm_id,
        geom,
        leaf_type,
        layer,
        ST_Length(geom) / metres(1) AS len_m,
        GREATEST(1, ROUND(ST_Length(geom) / metres(1) / :'tree_row_spacing_m'::double precision))::integer AS n
    FROM landscape_way
    WHERE class = 'tree_row'
      AND geom IS NOT NULL
      AND NOT ST_IsEmpty(geom)
      AND GeometryType(geom) = 'LINESTRING'
) r
WHERE len_m > 0;

-- Step B: candidate points. random values r1..r4 in [0, 1), stable per (osm_id, index)
CREATE TEMP TABLE temp_tree_row_points ON COMMIT DROP AS
SELECT
    c.*,
    ST_Translate(
        ST_LineInterpolatePoint(c.geom, c.frac),
        metres(:'tree_row_offset_m'::double precision * sqrt(c.r3) * cos(2 * pi() * c.r2)),
        metres(:'tree_row_offset_m'::double precision * sqrt(c.r3) * sin(2 * pi() * c.r2))
    ) AS pt
FROM (
    SELECT
        r.osm_id,
        r.geom,
        r.leaf_type,
        r.layer,
        r.spacing_m,
        r.is_closed,
        i,
        -- position along the line; the ends of open rows stay on the end points
        CASE
            WHEN NOT r.is_closed AND (i = 0 OR i = r.n) THEN i::double precision / r.n
            ELSE LEAST(1.0, GREATEST(0.0,
                (i + (rnd.r1 - 0.5) * 2.0 * :'tree_row_spacing_jitter_frac'::double precision) / r.n
            ))
        END AS frac,
        rnd.r1, rnd.r2, rnd.r3, rnd.r4
    FROM temp_tree_row r
    CROSS JOIN LATERAL generate_series(0, CASE WHEN r.is_closed THEN r.n - 1 ELSE r.n END) AS i
    CROSS JOIN LATERAL (
        SELECT
            (abs(hashtextextended(r.osm_id::text || ':' || i || ':a', 0)) % 1000000) / 1000000.0 AS r1,
            (abs(hashtextextended(r.osm_id::text || ':' || i || ':b', 0)) % 1000000) / 1000000.0 AS r2,
            (abs(hashtextextended(r.osm_id::text || ':' || i || ':c', 0)) % 1000000) / 1000000.0 AS r3,
            (abs(hashtextextended(r.osm_id::text || ':' || i || ':d', 0)) % 1000000) / 1000000.0 AS r4
    ) rnd
) c;

-- Step C: insert, skipping positions next to mapped trees
INSERT INTO tree (
    osm_type, osm_id, "natural", leaf_type, ref, diameter_crown, height, circumference, genus, source, layer, geom
)
SELECT
    'F',  -- synthetic, see tree.sql
    -(1 + abs(hashtextextended(encode(ST_AsEWKB(p.pt), 'hex'), 0)) % 1000000000000000),
    'tree',
    CASE
        WHEN p.leaf_type IN ('broadleaved', 'needleleaved') THEN p.leaf_type
        WHEN p.leaf_type = 'mixed' AND p.r4 < :'tree_forest_mixed_needleleaved_frac'::double precision THEN 'needleleaved'
        ELSE 'broadleaved'
    END,
    NULL,
    d.diameter_crown,
    ROUND((d.diameter_crown / 0.6)::numeric, 1),
    ROUND((d.diameter_crown / 7.6)::numeric, 1),
    NULL,
    'tree_row_generated',
    p.layer,
    p.pt
FROM temp_tree_row_points p
CROSS JOIN LATERAL (
    SELECT ROUND(LEAST(
        :'tree_row_crown_min_m'::double precision
            + p.r4 * (:'tree_row_crown_max_m'::double precision - :'tree_row_crown_min_m'::double precision),
        :'tree_row_crown_spacing_factor'::double precision * p.spacing_m
    )::numeric, 1)::real AS diameter_crown
) d
WHERE NOT EXISTS (
    SELECT 1
    FROM tree t
    WHERE t.source = 'osm_feature'
      AND t."natural" = 'tree'
      AND ST_DWithin(t.geom, p.pt, metres(0.5 * p.spacing_m))
);

COMMIT;
