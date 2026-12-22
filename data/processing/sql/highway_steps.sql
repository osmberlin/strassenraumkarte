-- highway_steps.sql — step tread lines clipped to the resulting steps areas.
-- Depends on: highway_transformed; highway_area after highway_area_path_centerline.sql;
--             highway_steps_tags from osm_import.lua (empty stand-in if the import
--             predates the table).
--
-- The centerline is shifted like the path area, then cut to highway_area polygons
-- with area:highway = steps on the same layer. A gap (foreign junction, road,
-- building) splits the line. step_count is shared across those pieces by largest
-- remainder so the integers sum to the original count. interval is the drawn
-- tread spacing in ground metres (params steps_interval_min_m / _default_m).

\i 'processing/sql/helper/metres.sql'
\i 'processing/sql/params/params.sql'
\i 'processing/sql/helper/geos_safe.sql'

DROP FUNCTION IF EXISTS _steps_shift(geometry, double precision);
DROP FUNCTION IF EXISTS _steps_clip(geometry, geometry);
DROP FUNCTION IF EXISTS _steps_side(text, text, text, text, text);
DROP FUNCTION IF EXISTS _steps_side(text, text, text, text, text, boolean);


-- Parallel shift (positive = left). Same rules as _path_shift in
-- highway_area_path_centerline.sql, which has already dropped that function.
-- PARALLEL UNSAFE: the EXCEPTION handler starts a subtransaction.
CREATE FUNCTION _steps_shift(line geometry, dist double precision)
RETURNS geometry
LANGUAGE plpgsql
IMMUTABLE
STRICT
PARALLEL UNSAFE
AS $$
DECLARE
    o geometry;
BEGIN
    IF dist = 0 THEN
        RETURN line;
    END IF;
    BEGIN
        o := ST_OffsetCurve(line, dist, 'join=mitre mitre_limit=2');
    EXCEPTION WHEN OTHERS THEN
        RETURN line;
    END;
    IF o IS NULL OR ST_IsEmpty(o) OR ST_GeometryType(o) <> 'ST_LineString' THEN
        RETURN line;
    END IF;
    IF ST_Distance(ST_StartPoint(o), ST_StartPoint(line))
       > ST_Distance(ST_StartPoint(o), ST_EndPoint(line)) THEN
        o := ST_Reverse(o);
    END IF;
    RETURN o;
END;
$$;


-- Line parts of line ∩ area, joined where they only meet at a polygon edge.
-- PARALLEL UNSAFE: the EXCEPTION handlers start subtransactions.
CREATE FUNCTION _steps_clip(line geometry, area geometry)
RETURNS geometry
LANGUAGE plpgsql
IMMUTABLE
PARALLEL UNSAFE
AS $$
DECLARE
    clipped geometry;
BEGIN
    IF line IS NULL OR area IS NULL OR ST_IsEmpty(line) OR ST_IsEmpty(area) THEN
        RETURN NULL;
    END IF;
    BEGIN
        clipped := ST_Intersection(line, area);
    EXCEPTION WHEN OTHERS THEN
        BEGIN
            clipped := ST_Intersection(ST_MakeValid(line), ST_MakeValid(area));
        EXCEPTION WHEN OTHERS THEN
            RETURN NULL;
        END;
    END;
    clipped := ST_LineMerge(ST_CollectionExtract(clipped, 2));
    IF clipped IS NULL OR ST_IsEmpty(clipped) THEN
        RETURN NULL;
    END IF;
    RETURN clipped;
END;
$$;


-- One handrail/ramp key. left/right and :left/:right fill that side, both and
-- :both fill both sides, :center fills the center. yes_is_both: handrail=yes
-- fills both sides; ramp=yes (and ramp:wheelchair=yes etc.) fills only the right.
-- Anything else, including no, stays empty.
CREATE FUNCTION _steps_side(
    val text,
    both_val text,
    left_val text,
    right_val text,
    center_val text,
    yes_is_both boolean
)
RETURNS TABLE (side_left text, side_right text, side_center text)
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
AS $$
    SELECT
        CASE
            WHEN (yes_is_both AND val = 'yes')
                 OR val = 'both' OR both_val = 'yes' OR val = 'left' OR left_val = 'yes'
                THEN 'yes'
        END,
        CASE
            WHEN val = 'yes'
                 OR val = 'both' OR both_val = 'yes' OR val = 'right' OR right_val = 'yes'
                THEN 'yes'
        END,
        CASE WHEN center_val = 'yes' THEN 'yes' END;
$$;


-- Tags survive a SQL-only rerun as an empty table when the import predates
-- highway_steps_tags. osm2pgsql creates the real table.
CREATE TABLE IF NOT EXISTS highway_steps_tags (
    osm_type text,
    osm_id bigint,
    step_count integer
);
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS step_count integer;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS handrail text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "handrail:both" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "handrail:left" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "handrail:right" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "handrail:center" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS ramp text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:both" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:left" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:right" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:center" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:wheelchair" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:wheelchair:both" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:wheelchair:left" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:wheelchair:right" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:wheelchair:center" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:stroller" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:stroller:both" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:stroller:left" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:stroller:right" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:stroller:center" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:bicycle" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:bicycle:both" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:bicycle:left" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:bicycle:right" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:bicycle:center" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:luggage" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:luggage:both" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:luggage:left" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:luggage:right" text;
ALTER TABLE highway_steps_tags ADD COLUMN IF NOT EXISTS "ramp:luggage:center" text;

CREATE INDEX IF NOT EXISTS highway_steps_tags_osm_idx
    ON highway_steps_tags (osm_type, osm_id);


DROP TABLE IF EXISTS _steps_k;
CREATE TABLE _steps_k AS
SELECT
    metres(1.0) AS mf,
    metres(0.05) AS min_len;


-- Steps centerlines on the same axis as their area. Tunnels are skipped;
-- building_passage stays, matching highway_area_path_centerline.sql.
DROP TABLE IF EXISTS _steps_axis;
CREATE TABLE _steps_axis AS
SELECT
    row_number() OVER () AS axis_id,
    ht.osm_type,
    ht.osm_id,
    ht.layer,
    ht.width,
    CASE
        WHEN COALESCE(ht.placement_offset, 0) = 0 THEN ht.geom
        ELSE _steps_shift(ht.geom, -ht.placement_offset * k.mf)
    END AS geom
FROM highway_transformed ht
CROSS JOIN _steps_k k
WHERE (
        ht.highway = 'steps'
        OR (ht.highway = 'construction' AND ht.construction = 'steps')
    )
  AND (ht.tunnel IS NULL OR ht.tunnel IN ('no', 'none', 'building_passage'))
  AND ht.geom IS NOT NULL
  AND NOT ST_IsEmpty(ht.geom);

DELETE FROM _steps_axis
WHERE geom IS NULL
   OR ST_IsEmpty(geom)
   OR ST_GeometryType(geom) <> 'ST_LineString'
   OR ST_NPoints(geom) < 2;

ALTER TABLE _steps_axis ADD PRIMARY KEY (axis_id);
CREATE INDEX _steps_axis_geom_idx ON _steps_axis USING GIST (geom);
ANALYZE _steps_axis;


-- Clip each axis to the steps areas of the same layer. LineMerge keeps a
-- single line where polygons only touch; a real gap becomes several parts.
DROP TABLE IF EXISTS _steps_part;
CREATE TABLE _steps_part AS
SELECT
    row_number() OVER () AS part_id,
    a.osm_type,
    a.osm_id,
    a.layer,
    a.width,
    d.geom,
    ST_Length(d.geom) AS len
FROM _steps_axis a
CROSS JOIN _steps_k k
JOIN LATERAL (
    SELECT ST_Union(ha.geom) AS geom
    FROM highway_area ha
    WHERE ha."area:highway" = 'steps'
      AND ha.layer IS NOT DISTINCT FROM a.layer
      AND ha.geom && a.geom
      AND geos_safe_pred('intersects', ha.geom, a.geom)
) areas ON areas.geom IS NOT NULL AND NOT ST_IsEmpty(areas.geom)
CROSS JOIN LATERAL (
    SELECT _steps_clip(a.geom, areas.geom) AS geom
) clipped
CROSS JOIN LATERAL ST_Dump(clipped.geom) d
WHERE clipped.geom IS NOT NULL
  AND ST_GeometryType(d.geom) = 'ST_LineString'
  AND ST_NPoints(d.geom) >= 2
  AND ST_Length(d.geom) >= k.min_len;

ALTER TABLE _steps_part ADD PRIMARY KEY (part_id);
ANALYZE _steps_part;


DROP TABLE IF EXISTS highway_steps;
CREATE TABLE highway_steps AS
WITH tagged AS (
    SELECT
        p.*,
        tg.step_count AS step_count_src,
        tg.handrail,
        tg."handrail:both",
        tg."handrail:left",
        tg."handrail:right",
        tg."handrail:center",
        tg.ramp,
        tg."ramp:both",
        tg."ramp:left",
        tg."ramp:right",
        tg."ramp:center",
        tg."ramp:wheelchair",
        tg."ramp:wheelchair:both",
        tg."ramp:wheelchair:left",
        tg."ramp:wheelchair:right",
        tg."ramp:wheelchair:center",
        tg."ramp:stroller",
        tg."ramp:stroller:both",
        tg."ramp:stroller:left",
        tg."ramp:stroller:right",
        tg."ramp:stroller:center",
        tg."ramp:bicycle",
        tg."ramp:bicycle:both",
        tg."ramp:bicycle:left",
        tg."ramp:bicycle:right",
        tg."ramp:bicycle:center",
        tg."ramp:luggage",
        tg."ramp:luggage:both",
        tg."ramp:luggage:left",
        tg."ramp:luggage:right",
        tg."ramp:luggage:center"
    FROM _steps_part p
    LEFT JOIN LATERAL (
        SELECT tg.*
        FROM highway_steps_tags tg
        WHERE tg.osm_type = p.osm_type
          AND tg.osm_id = p.osm_id
        LIMIT 1
    ) tg ON TRUE
),
shared AS (
    SELECT
        t.*,
        CASE
            WHEN t.step_count_src IS NULL OR t.step_count_src <= 0 THEN NULL
            ELSE t.step_count_src::numeric * t.len::numeric
                 / SUM(t.len::numeric) OVER (PARTITION BY t.osm_type, t.osm_id)
        END AS raw
    FROM tagged t
),
ranked AS (
    SELECT
        s.*,
        FLOOR(s.raw)::integer AS base_count,
        s.raw - FLOOR(s.raw) AS frac,
        ROUND(GREATEST(
            s.step_count_src::numeric - SUM(FLOOR(s.raw)) OVER (
                PARTITION BY s.osm_type, s.osm_id
            ),
            0
        ))::integer AS extra,
        ROW_NUMBER() OVER (
            PARTITION BY s.osm_type, s.osm_id
            ORDER BY (s.raw - FLOOR(s.raw)) DESC NULLS LAST, s.len DESC, s.part_id
        ) AS frac_rank
    FROM shared s
),
counts AS (
    SELECT
        r.*,
        CASE
            WHEN r.step_count_src IS NULL OR r.step_count_src <= 0 THEN NULL
            ELSE r.base_count + CASE WHEN r.frac_rank <= r.extra THEN 1 ELSE 0 END
        END AS step_count
    FROM ranked r
)
SELECT
    c.osm_type,
    c.osm_id,
    c.step_count,
    CASE
        WHEN c.step_count > 0 THEN GREATEST(
            :'steps_interval_min_m'::double precision,
            (c.len / k.mf) / c.step_count
        )
        ELSE :'steps_interval_default_m'::double precision
    END::real AS interval,
    c.width::real AS width,
    c.layer,
    hr.side_left AS "handrail:left",
    hr.side_right AS "handrail:right",
    hr.side_center AS "handrail:center",
    rm."ramp:left",
    rm."ramp:right",
    rm."ramp:center",
    c.geom
FROM counts c
CROSS JOIN _steps_k k
LEFT JOIN LATERAL _steps_side(
    c.handrail, c."handrail:both", c."handrail:left", c."handrail:right", c."handrail:center",
    TRUE
) hr ON TRUE
LEFT JOIN LATERAL (
    SELECT
        CASE WHEN bool_or(f.side_left = 'yes') THEN 'yes' END AS "ramp:left",
        CASE WHEN bool_or(f.side_right = 'yes') THEN 'yes' END AS "ramp:right",
        CASE WHEN bool_or(f.side_center = 'yes') THEN 'yes' END AS "ramp:center"
    FROM (
        SELECT * FROM _steps_side(
            c.ramp, c."ramp:both", c."ramp:left", c."ramp:right", c."ramp:center",
            FALSE
        )
        UNION ALL
        SELECT * FROM _steps_side(
            c."ramp:wheelchair", c."ramp:wheelchair:both",
            c."ramp:wheelchair:left", c."ramp:wheelchair:right", c."ramp:wheelchair:center",
            FALSE
        )
        UNION ALL
        SELECT * FROM _steps_side(
            c."ramp:stroller", c."ramp:stroller:both",
            c."ramp:stroller:left", c."ramp:stroller:right", c."ramp:stroller:center",
            FALSE
        )
        UNION ALL
        SELECT * FROM _steps_side(
            c."ramp:bicycle", c."ramp:bicycle:both",
            c."ramp:bicycle:left", c."ramp:bicycle:right", c."ramp:bicycle:center",
            FALSE
        )
        UNION ALL
        SELECT * FROM _steps_side(
            c."ramp:luggage", c."ramp:luggage:both",
            c."ramp:luggage:left", c."ramp:luggage:right", c."ramp:luggage:center",
            FALSE
        )
    ) f
) rm ON TRUE;

CREATE INDEX highway_steps_geom_idx ON highway_steps USING GIST (geom);
ANALYZE highway_steps;


DROP TABLE IF EXISTS _steps_k;
DROP TABLE IF EXISTS _steps_axis;
DROP TABLE IF EXISTS _steps_part;

DROP FUNCTION IF EXISTS _steps_shift(geometry, double precision);
DROP FUNCTION IF EXISTS _steps_clip(geometry, geometry);
DROP FUNCTION IF EXISTS _steps_side(text, text, text, text, text);
DROP FUNCTION IF EXISTS _steps_side(text, text, text, text, text, boolean);
