-- Final render-table pass, idempotent.
-- * GIST index on the geometry column when none exists
-- * tid bigint: rank in a fixed spatial/content order (see below), as primary
--   key when the table has none, otherwise as a unique column (QGIS
--   datasource key='tid'; last drawing-order key of every layer)
-- * VACUUM ANALYZE so the planner sees the real row counts

CREATE TEMP TABLE render_prepare_tables (table_name text PRIMARY KEY);
INSERT INTO render_prepare_tables (table_name) VALUES
    ('highway_area'),
    ('feature_polygon'),
    ('feature_way'),
    ('highway'),
    ('railway_way'),
    ('feature_node'),
    ('landuse'),
    ('playground_polygon'),
    ('barrier_node'),
    ('barrier_polygon'),
    ('barrier_way'),
    ('bridge'),
    ('bridge_shade'),
    ('platform_area'),
    ('platform_shade'),
    ('platform_edge'),
    ('bus_stop_polygon'),
    ('bus_stop_way'),
    ('bus_stop_sign'),
    ('highway_steps'),
    ('highway_oneway'),
    ('street_parking'),
    ('street_parking_point'),
    ('playground_node'),
    ('playground_way'),
    ('railway_node'),
    ('road_marking_node'),
    ('road_marking_polygon'),
    ('road_marking_way'),
    ('separation'),
    ('tactile_paving'),
    ('tunnel_entrance'),
    ('tree'),
    ('water_body_dissolved'),
    ('pitch'),
    ('water_body'),
    ('building_lines'),
    ('building_parts_dissolved_height'),
    ('building_shade'),
    ('roof_parts'),
    ('roof_lines'),
    ('housenumber'),
    ('label_highway'),
    ('label_waterway'),
    ('landscape_node'),
    ('landscape_way'),
    ('pitch_markings'),
    ('place_node'),
    ('place_polygon'),
    ('building'),
    ('waterway_clipped'),
    ('highway_area_building_passage');

DO $$
DECLARE
    r record;
    geomcol text;
    idxname text;
    rel regclass;
    has_gist boolean;
    has_tid boolean;
    has_pk boolean;
BEGIN
    FOR r IN
        SELECT t.table_name
        FROM render_prepare_tables t
        JOIN pg_class c ON c.relname = t.table_name
        JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
        WHERE c.relkind = 'r'
        ORDER BY t.table_name
    LOOP
        rel := format('public.%I', r.table_name)::regclass;

        BEGIN
            SELECT a.attname INTO geomcol
            FROM pg_attribute a
            JOIN pg_type ty ON ty.oid = a.atttypid
            WHERE a.attrelid = rel
              AND a.attnum > 0
              AND NOT a.attisdropped
              AND ty.typname = 'geometry'
            ORDER BY (a.attname = 'geom') DESC, a.attnum
            LIMIT 1;

            IF geomcol IS NOT NULL THEN
                SELECT EXISTS (
                    SELECT 1
                    FROM pg_index i
                    JOIN pg_class ic ON ic.oid = i.indexrelid
                    JOIN pg_am am ON am.oid = ic.relam AND am.amname = 'gist'
                    JOIN pg_attribute a
                      ON a.attrelid = i.indrelid AND a.attnum = ANY (i.indkey)
                    WHERE i.indrelid = rel
                      AND a.attname = geomcol
                ) INTO has_gist;

                IF NOT has_gist THEN
                    idxname := r.table_name || '_' || geomcol || '_idx';
                    RAISE NOTICE 'CREATE INDEX % ON % (%)', idxname, r.table_name, geomcol;
                    EXECUTE format(
                        'CREATE INDEX %I ON public.%I USING GIST (%I)',
                        idxname, r.table_name, geomcol
                    );
                END IF;
            ELSE
                RAISE NOTICE 'skip GIST for % (no geometry column)', r.table_name;
            END IF;

            -- tid: rank in a fixed order (north to south, west to east, then
            -- geometry and row content), not in physical row order. QGIS draws
            -- overlapping features of a layer in tid order (as last "order by"
            -- key), so unchanged features keep their drawing order when other
            -- rows are added or removed; otherwise tiles far from any data change
            -- look different after an update (incremental tile updates).
            SELECT EXISTS (
                SELECT 1
                FROM pg_attribute a
                WHERE a.attrelid = rel
                  AND a.attname = 'tid'
                  AND a.attnum > 0
                  AND NOT a.attisdropped
            ) INTO has_tid;
            IF has_tid THEN
                EXECUTE format('ALTER TABLE public.%I DROP COLUMN tid CASCADE', r.table_name);
            END IF;
            EXECUTE format('ALTER TABLE public.%I ADD COLUMN tid bigint', r.table_name);
            IF geomcol IS NOT NULL THEN
                EXECUTE format(
                    'UPDATE public.%1$I t SET tid = s.rn
                     FROM (
                         SELECT x.ctid AS c,
                                row_number() OVER (
                                    ORDER BY ST_YMax(x.%2$I) DESC NULLS LAST, ST_XMin(x.%2$I),
                                             ST_AsEWKB(x.%2$I), to_jsonb(x)::text
                                ) AS rn
                         FROM public.%1$I x
                     ) s
                     WHERE t.ctid = s.c',
                    r.table_name, geomcol
                );
            ELSE
                EXECUTE format(
                    'UPDATE public.%1$I t SET tid = s.rn
                     FROM (SELECT x.ctid AS c, row_number() OVER (ORDER BY to_jsonb(x)::text) AS rn FROM public.%1$I x) s
                     WHERE t.ctid = s.c',
                    r.table_name
                );
            END IF;
            EXECUTE format('ALTER TABLE public.%I ALTER COLUMN tid SET NOT NULL', r.table_name);

            SELECT EXISTS (
                SELECT 1 FROM pg_index i WHERE i.indrelid = rel AND i.indisprimary
            ) INTO has_pk;
            IF NOT has_pk THEN
                EXECUTE format('ALTER TABLE public.%I ADD PRIMARY KEY (tid)', r.table_name);
            ELSE
                EXECUTE format(
                    'CREATE UNIQUE INDEX %I ON public.%I (tid)',
                    r.table_name || '_tid_key', r.table_name
                );
            END IF;

            -- Store rows physically in tid order. QGIS registers labels in
            -- fetch (= physical) order and resolves label collisions with
            -- that order as tie-break, so without this the same data in
            -- another row order places labels differently.
            EXECUTE format(
                'CLUSTER public.%I USING %s',
                r.table_name,
                (SELECT i.indexrelid::regclass::text
                   FROM pg_index i
                   JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0]
                  WHERE i.indrelid = rel AND i.indisunique AND i.indnatts = 1
                    AND a.attname = 'tid'
                  LIMIT 1)
            );
        EXCEPTION WHEN OTHERS THEN
            RAISE WARNING 'render_prepare failed for %: %', r.table_name, SQLERRM;
        END;
    END LOOP;
END $$;

-- VACUUM cannot run inside the DO block.
SELECT format('VACUUM ANALYZE public.%I;', c.relname)
FROM render_prepare_tables t
JOIN pg_class c ON c.relname = t.table_name
JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
WHERE c.relkind = 'r'
ORDER BY c.relname
\gexec
