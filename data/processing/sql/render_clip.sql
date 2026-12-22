----------------------------------------------------------------------
-- render_clip.sql
--
-- Optional: limit the map to an administrative boundary (OSM relation).
--
-- psql variables (set by data_preparation.sh):
--   :clip_relation   OSM relation id from the boundary table (import), or
--                    empty for no clip (default)
--   :clip_fade       width in ground metres of the fade to the background
--                    outside the boundary (default 250; 0 = hard edge)
--   :clip_line       'true' to draw the boundary as a line on the map
--                    (default: no line)
--
-- Always (re)creates public.render_clip. Without a relation it stays empty
-- and nothing else changes: the renderer clips and fades only when this
-- table has a row (render/clip.py).
--
-- With a relation:
-- * render_clip gets the boundary and the clip area (boundary + fade).
-- * Render tables lose every row that does not touch the clip area.
-- * Label-only tables are cut to the boundary itself, so no label is placed
--   outside it (labels are drawn above the fade): label lines and place
--   polygons are intersected, label points outside are removed.
--
-- Runs after all other processing and before render_prepare.sql (which
-- recomputes tid, indexes and statistics for the shrunken tables).
----------------------------------------------------------------------

\if :{?clip_relation}
\else
\set clip_relation ''
\endif

\if :{?clip_fade}
\else
\set clip_fade ''
\endif

\if :{?clip_line}
\else
\set clip_line ''
\endif

\i 'processing/sql/helper/metres.sql'
\i 'processing/sql/helper/geos_safe.sql'
\i 'processing/sql/helper/render_tables.sql'

DROP TABLE IF EXISTS public.render_clip;
CREATE TABLE public.render_clip (
    relation  bigint           NOT NULL,
    name      text,
    fade_m    double precision NOT NULL,
    line      boolean          NOT NULL DEFAULT false,
    boundary  geometry         NOT NULL,
    clip      geometry         NOT NULL
);

DROP FUNCTION IF EXISTS public._apply_render_clip(text, text);
DROP FUNCTION IF EXISTS public._apply_render_clip(text, text, text);
CREATE FUNCTION public._apply_render_clip(p_relation text, p_fade text, p_line text)
RETURNS void
LANGUAGE plpgsql
AS $fn$
DECLARE
    v_relation bigint;
    v_fade     double precision;
    v_line     boolean;
    v_boundary geometry;
    v_name     text;
    v_clip     geometry;
    r          record;
    geomcol    text;
    cols       text;
    n          bigint;
BEGIN
    IF NULLIF(trim(p_relation), '') IS NULL THEN
        RAISE NOTICE 'render_clip: no clip relation, map not clipped';
        RETURN;
    END IF;
    v_relation := trim(p_relation)::bigint;
    v_fade := COALESCE(NULLIF(trim(p_fade), '')::double precision, 250);
    v_line := COALESCE(NULLIF(lower(trim(p_line)), '')::boolean, false);
    IF v_fade < 0 THEN
        RAISE EXCEPTION 'render_clip: fade must be >= 0 (got %)', v_fade;
    END IF;

    SELECT ST_MakeValid(b.geom), b.name INTO v_boundary, v_name
    FROM public.boundary b
    WHERE b.osm_id = v_relation;
    IF v_boundary IS NULL OR ST_IsEmpty(v_boundary) THEN
        RAISE EXCEPTION
            'render_clip: boundary relation % not found in the imported data (is it a complete boundary=administrative relation inside the extract?)',
            v_relation;
    END IF;

    v_clip := CASE WHEN v_fade > 0 THEN ST_Buffer(v_boundary, metres(v_fade), 16) ELSE v_boundary END;
    INSERT INTO public.render_clip (relation, name, fade_m, line, boundary, clip)
    VALUES (v_relation, v_name, v_fade, v_line, v_boundary, v_clip);
    RAISE NOTICE 'render_clip: relation % (%), fade % m, boundary line %',
        v_relation, v_name, v_fade, CASE WHEN v_line THEN 'on' ELSE 'off' END;

    -- Small pieces with an index make the per-row intersects tests cheap.
    DROP TABLE IF EXISTS pg_temp._clip_parts;
    CREATE TEMP TABLE _clip_parts AS SELECT ST_Subdivide(v_clip, 256) AS geom;
    CREATE INDEX ON _clip_parts USING GIST (geom);
    ANALYZE _clip_parts;

    -- 1. Rows that do not touch the clip area are not drawn anywhere.
    FOR r IN
        SELECT t.table_name
        FROM render_prepare_tables t
        JOIN pg_class c ON c.relname = t.table_name AND c.relkind = 'r'
        JOIN pg_namespace ns ON ns.oid = c.relnamespace AND ns.nspname = 'public'
        ORDER BY t.table_name
    LOOP
        SELECT a.attname INTO geomcol
        FROM pg_attribute a
        JOIN pg_type ty ON ty.oid = a.atttypid
        WHERE a.attrelid = format('public.%I', r.table_name)::regclass
          AND a.attnum > 0 AND NOT a.attisdropped AND ty.typname = 'geometry'
        ORDER BY (a.attname = 'geom') DESC, a.attnum
        LIMIT 1;
        CONTINUE WHEN geomcol IS NULL;
        EXECUTE format(
            'DELETE FROM public.%1$I t
             WHERE t.%2$I IS NULL
                OR NOT EXISTS (
                    SELECT 1 FROM _clip_parts c
                    WHERE c.geom && t.%2$I AND ST_Intersects(c.geom, t.%2$I))',
            r.table_name, geomcol);
        GET DIAGNOSTICS n = ROW_COUNT;
        IF n > 0 THEN
            RAISE NOTICE 'render_clip: % outside rows removed from %', n, r.table_name;
        END IF;
    END LOOP;

    -- 2. Label-only tables: nothing outside the boundary itself.
    DROP TABLE IF EXISTS pg_temp._boundary_parts;
    CREATE TEMP TABLE _boundary_parts AS SELECT ST_Subdivide(v_boundary, 256) AS geom;
    CREATE INDEX ON _boundary_parts USING GIST (geom);
    ANALYZE _boundary_parts;

    -- points: remove the ones outside
    FOR r IN SELECT unnest(ARRAY['place_node', 'housenumber']) AS table_name LOOP
        CONTINUE WHEN to_regclass(format('public.%I', r.table_name)) IS NULL;
        EXECUTE format(
            'DELETE FROM public.%I t
             WHERE NOT EXISTS (
                 SELECT 1 FROM _boundary_parts c
                 WHERE c.geom && t.geom AND ST_Intersects(c.geom, t.geom))',
            r.table_name);
    END LOOP;

    -- lines and polygons: keep only their part inside (one row per piece)
    FOR r IN SELECT unnest(ARRAY['label_highway', 'label_waterway', 'place_polygon']) AS table_name LOOP
        CONTINUE WHEN to_regclass(format('public.%I', r.table_name)) IS NULL;
        SELECT string_agg(
                   CASE WHEN a.attname = 'geom' THEN 'd.geom' ELSE format('c.%I', a.attname) END,
                   ', ' ORDER BY a.attnum)
          INTO cols
        FROM pg_attribute a
        WHERE a.attrelid = format('public.%I', r.table_name)::regclass
          AND a.attnum > 0 AND NOT a.attisdropped;
        DROP TABLE IF EXISTS pg_temp._clip_cut;
        EXECUTE format(
            'CREATE TEMP TABLE _clip_cut AS
             SELECT * FROM public.%I t WHERE NOT geos_safe_pred(''coveredby'', t.geom, $1)', r.table_name)
        USING v_boundary;
        EXECUTE format('DELETE FROM public.%I t WHERE NOT geos_safe_pred(''coveredby'', t.geom, $1)', r.table_name)
        USING v_boundary;
        EXECUTE format(
            'INSERT INTO public.%I
             SELECT %s
             FROM _clip_cut c,
                  LATERAL ST_Dump(ST_CollectionExtract(ST_Intersection(c.geom, $1), ST_Dimension(c.geom) + 1)) d
             WHERE NOT ST_IsEmpty(d.geom)
             ORDER BY 1',
            r.table_name, cols)
        USING v_boundary;
    END LOOP;
END;
$fn$;

SELECT public._apply_render_clip(:'clip_relation', :'clip_fade', :'clip_line');
DROP FUNCTION public._apply_render_clip(text, text, text);
