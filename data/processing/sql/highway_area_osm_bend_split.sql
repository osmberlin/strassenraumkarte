-- highway_area_osm_bend_split.sql — split OSM area:highway polygons where their
-- centerline bends, so every piece gets its own surface texture direction.
-- Depends on: highway_area (osm_feature rows, after highway_area_merge.sql and every
--             script that needs the whole OSM polygon), highway (highway_preparation.sql).
-- Runs right before highway_area_direction.sql.
--
-- Candidates: source = osm_feature, area:highway set, no direction yet (an OSM
-- direction tag is kept), not role junction/crossing, not parking.
--
--   1) centerline = highway lines with highway = area:highway on the same layer,
--      clipped to the polygon, noded and merged into strokes (ST_LineMerge stops
--      at nodes where 3+ lines meet)
--   2) per stroke: sample every area_bend_step_m; the direction at a station is the
--      chord over area_bend_window_m centred on it, so short kinks and jogs vanish.
--      A run starts with the direction half a window after its start and ends when
--      the smoothed direction leaves ±area_bend_split_deg of it (gradual curves add
--      up). The cut moves onto the sharpest raw vertex within half a window of
--      that point when that vertex turns by at least half the threshold. No run
--      is shorter than one window, so stroke ends and junctions get no cut.
--   3) cut line across the smoothed direction (the bisector at a corner), kept
--      only from the centerline to the first polygon outline on each side. It is
--      dropped when it does not reach the outline within area_bend_cut_max_m on
--      both sides, crosses another centerline or crosses an accepted cut.
--   4) polygon split by all accepted cuts; each piece goes to the run whose
--      centerline lies in it the longest (pieces without centerline: nearest run);
--      pieces of one run are merged. direction = chord azimuth of the run.
--   5) the original row is replaced by its pieces (all attributes copied); polygons
--      without a valid cut stay as they are (direction from highway_area_direction).

\i 'processing/sql/helper/metres.sql'
\i 'processing/sql/params/params.sql'

-- signed difference of two angles in degrees, wrapped to [-180, 180)
CREATE OR REPLACE FUNCTION _abs_wrap(d double precision)
RETURNS double precision
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
AS $$
    SELECT (d + 540.0) - 360.0 * FLOOR((d + 540.0) / 360.0) - 180.0;
$$;


-- Cut positions along one stroke: s = distance from the start (map units),
-- az = smoothed azimuth (degrees) at the cut. win and step in map units.
CREATE OR REPLACE FUNCTION _abs_bend_cuts(
    line geometry,
    win double precision,
    max_dev double precision,
    step double precision
)
RETURNS TABLE (s double precision, az double precision)
LANGUAGE plpgsql
IMMUTABLE
PARALLEL SAFE
AS $$
DECLARE
    len double precision := ST_Length(line);
    n integer;
    h integer;
    ds double precision;
    pts geometry[];
    th double precision[];
    vs double precision[];
    vt double precision[];
    a integer;
    i integer;
    k integer;
    ic integer;
    ref double precision;
    sx double precision;
    sc double precision;
    best double precision;
BEGIN
    IF len IS NULL OR len < 2.0 * win THEN
        RETURN;
    END IF;

    n := GREATEST(2, CEIL(len / step)::integer);
    ds := len / n;
    h := GREATEST(1, ROUND(win / 2.0 / ds)::integer);

    -- station g (0..n) is pts[g + 1] / th[g + 1]
    SELECT array_agg(ST_LineInterpolatePoint(line, g::double precision / n) ORDER BY g)
    INTO pts
    FROM generate_series(0, n) g;

    SELECT array_agg(
        DEGREES(ST_Azimuth(pts[GREATEST(0, g - h) + 1], pts[LEAST(n, g + h) + 1]))
        ORDER BY g
    )
    INTO th
    FROM generate_series(0, n) g;

    IF array_position(th, NULL) IS NOT NULL THEN
        RETURN;
    END IF;

    -- raw vertices: position along the line and turning angle (degrees)
    SELECT array_agg(q.sv ORDER BY q.k), array_agg(q.tv ORDER BY q.k)
    INTO vs, vt
    FROM (
        SELECT
            d.path[1] AS k,
            ST_LineLocatePoint(line, d.geom) * len AS sv,
            ABS(_abs_wrap(
                DEGREES(ST_Azimuth(d.geom, lead(d.geom) OVER w))
                - DEGREES(ST_Azimuth(lag(d.geom) OVER w, d.geom))
            )) AS tv
        FROM ST_DumpPoints(line) d
        WINDOW w AS (ORDER BY d.path[1])
    ) q
    WHERE q.tv IS NOT NULL;

    a := 0;
    i := LEAST(n, a + h);
    ref := th[i + 1];

    WHILE i < n LOOP
        i := i + 1;
        IF ABS(_abs_wrap(th[i + 1] - ref)) > max_dev THEN
            sx := i * ds;
            sc := sx;
            best := max_dev / 2.0;
            FOR k IN 1 .. COALESCE(cardinality(vs), 0) LOOP
                IF vs[k] BETWEEN sx - win / 2.0 AND sx + win / 2.0
                   AND vt[k] >= best THEN
                    best := vt[k];
                    sc := vs[k];
                END IF;
            END LOOP;

            sc := GREATEST(sc, a * ds + win);
            IF len - sc < win THEN
                EXIT;
            END IF;

            ic := LEAST(n, ROUND(sc / ds)::integer);
            s := sc;
            az := th[ic + 1];
            RETURN NEXT;

            a := ic;
            i := LEAST(n, a + h);
            ref := th[i + 1];
        END IF;
    END LOOP;
END;
$$;


-- Pieces of one polygon (uses temp table _abs_piece, created below).
-- Returns no rows when the polygon is not split.
-- PARALLEL UNSAFE: the EXCEPTION handler starts a subtransaction.
CREATE OR REPLACE FUNCTION _abs_split_polygon(
    poly geometry,
    lines geometry,
    win double precision,
    max_dev double precision,
    step double precision,
    cut_max double precision,
    eps double precision
)
RETURNS TABLE (geom geometry, direction double precision)
LANGUAGE plpgsql
VOLATILE
PARALLEL UNSAFE
AS $$
DECLARE
    out_geoms geometry[];
    out_dirs double precision[];
    st record;
    c record;
    cpt geometry;
    nx double precision;
    ny double precision;
    blade geometry;
    part geometry;
    p0 geometry;
    p1 geometry;
    plen double precision;
    outline geometry := ST_Boundary(poly);
    cuts geometry[] := '{}';
    cut_s double precision[];
    run_lines geometry[] := '{}';
    run_dirs double precision[] := '{}';
    bounds double precision[];
    j integer;
    rl geometry;
    d double precision;
    pieces geometry;
    n_out integer;
BEGIN
    DELETE FROM _abs_piece;

    FOR st IN
        SELECT d.geom AS line, ST_Length(d.geom) AS len
        FROM ST_Dump(lines) d
        WHERE ST_Length(d.geom) > 0
    LOOP
        cut_s := '{}';

        FOR c IN SELECT * FROM _abs_bend_cuts(st.line, win, max_dev, step) ORDER BY 1 LOOP
            cpt := ST_LineInterpolatePoint(st.line, c.s / st.len);
            -- normal of azimuth az (0 = north, clockwise): (cos az, -sin az)
            nx := cos(radians(c.az));
            ny := -sin(radians(c.az));
            blade := ST_MakeLine(
                ST_Translate(cpt, -nx * cut_max, -ny * cut_max),
                ST_Translate(cpt, nx * cut_max, ny * cut_max)
            );

            SELECT dp.geom
            INTO part
            FROM ST_Dump(ST_CollectionExtract(ST_Intersection(blade, poly), 2)) dp
            WHERE ST_DWithin(dp.geom, cpt, eps)
            ORDER BY ST_Distance(dp.geom, cpt)
            LIMIT 1;

            CONTINUE WHEN part IS NULL;
            p0 := ST_StartPoint(part);
            p1 := ST_EndPoint(part);
            CONTINUE WHEN NOT ST_DWithin(p0, outline, eps)
                       OR NOT ST_DWithin(p1, outline, eps);
            CONTINUE WHEN ST_Intersects(part, ST_Difference(lines, ST_Buffer(cpt, 10 * eps)));
            CONTINUE WHEN cardinality(cuts) > 0
                      AND ST_Intersects(part, ST_Collect(cuts));

            -- reach slightly past the outline so ST_Split cuts cleanly
            plen := ST_Length(part);
            CONTINUE WHEN plen <= 0;
            part := ST_MakeLine(
                ST_Translate(p0, (ST_X(p0) - ST_X(p1)) / plen * eps, (ST_Y(p0) - ST_Y(p1)) / plen * eps),
                ST_Translate(p1, (ST_X(p1) - ST_X(p0)) / plen * eps, (ST_Y(p1) - ST_Y(p0)) / plen * eps)
            );

            cuts := cuts || part;
            cut_s := cut_s || c.s;
        END LOOP;

        -- runs of this stroke between accepted cuts
        bounds := ARRAY[0.0::double precision] || cut_s || st.len;
        FOR j IN 1 .. cardinality(bounds) - 1 LOOP
            rl := ST_LineSubstring(st.line, bounds[j] / st.len, bounds[j + 1] / st.len);
            d := DEGREES(ST_Azimuth(ST_StartPoint(rl), ST_EndPoint(rl)));
            run_lines := run_lines || rl;
            run_dirs := run_dirs || ROUND(d - 360.0 * FLOOR(d / 360.0));
        END LOOP;
    END LOOP;

    IF cardinality(cuts) = 0 THEN
        RETURN;
    END IF;

    BEGIN
        pieces := ST_Split(poly, ST_Collect(cuts));
    EXCEPTION WHEN OTHERS THEN
        RETURN;
    END;

    -- overlays on the split pieces (slivers possible): on a GEOS error keep
    -- the polygon unsplit; rows are returned only after the block succeeded
    BEGIN
        INSERT INTO _abs_piece (piece_id, geom)
        SELECT row_number() OVER (), dp.geom
        FROM ST_Dump(ST_CollectionExtract(pieces, 3)) dp
        WHERE ST_Area(dp.geom) > 0;

        -- run with the longest centerline inside the piece, else the nearest run
        UPDATE _abs_piece p
        SET run_id = (
            SELECT r.idx
            FROM unnest(run_lines) WITH ORDINALITY AS r(line, idx)
            ORDER BY
                ST_Length(ST_CollectionExtract(ST_Intersection(r.line, p.geom), 2)) DESC,
                ST_Distance(r.line, p.geom),
                r.idx
            LIMIT 1
        );

        SELECT count(DISTINCT run_id) INTO n_out FROM _abs_piece;
        IF n_out < 2 THEN
            RETURN;
        END IF;

        SELECT
            array_agg(dp.geom),
            array_agg(run_dirs[g.run_id])
        INTO out_geoms, out_dirs
        FROM (
            SELECT p.run_id, ST_UnaryUnion(ST_Collect(p.geom ORDER BY p.piece_id)) AS geom
            FROM _abs_piece p
            GROUP BY p.run_id
        ) g
        CROSS JOIN LATERAL ST_Dump(ST_CollectionExtract(g.geom, 3)) dp
        WHERE ST_Area(dp.geom) > 0;
    EXCEPTION WHEN internal_error THEN
        RETURN;
    END;

    RETURN QUERY
    SELECT o.geom, o.direction
    FROM unnest(out_geoms, out_dirs) WITH ORDINALITY AS o(geom, direction, ord)
    ORDER BY o.ord;
END;
$$;


-- 1) candidates and their clipped, merged centerlines
DROP TABLE IF EXISTS _abs_cand;
CREATE TEMP TABLE _abs_cand AS
SELECT
    ha.ctid AS ha_ctid,
    ha.geom,
    l.lines
FROM highway_area ha
CROSS JOIN LATERAL (
    SELECT ST_LineMerge(ST_UnaryUnion(ST_Collect(
        ST_CollectionExtract(ST_Intersection(h.geom, ha.geom), 2)
        ORDER BY h.osm_type, h.osm_id, ST_AsEWKB(h.geom)
    ))) AS lines
    FROM highway h
    WHERE h.highway = ha."area:highway"
      AND COALESCE(h.layer, 0) = COALESCE(ha.layer, 0)
      AND h.geom && ha.geom
      AND ST_Intersects(h.geom, ha.geom)
) l
WHERE ha.source = 'osm_feature'
  AND ha."area:highway" IS NOT NULL
  AND ha.direction IS NULL
  AND ha.role IS DISTINCT FROM 'junction'
  AND ha.role IS DISTINCT FROM 'crossing'
  AND ha.type NOT IN ('parking', 'parking_space')
  AND ha.geom IS NOT NULL
  AND NOT ST_IsEmpty(ha.geom)
  AND l.lines IS NOT NULL
  AND ST_Length(l.lines) >= 2.0 * metres(:'area_bend_window_m'::double precision);


-- 2-4) pieces (_abs_piece: scratch table of _abs_split_polygon)
DROP TABLE IF EXISTS _abs_piece;
CREATE TEMP TABLE _abs_piece (
    piece_id integer,
    run_id integer,
    geom geometry
);

DROP TABLE IF EXISTS _abs_out;
CREATE TEMP TABLE _abs_out AS
SELECT
    c.ha_ctid,
    s.geom,
    s.direction
FROM _abs_cand c
CROSS JOIN LATERAL _abs_split_polygon(
    c.geom,
    c.lines,
    metres(:'area_bend_window_m'::double precision),
    :'area_bend_split_deg'::double precision,
    metres(:'area_bend_step_m'::double precision),
    metres(:'area_bend_cut_max_m'::double precision),
    metres(0.01)
) s;


-- 5) replace split polygons by their pieces (all other attributes copied)
DO $$
DECLARE
    cols text;
BEGIN
    SELECT string_agg(format('%I', column_name), ', ' ORDER BY ordinal_position)
    INTO cols
    FROM information_schema.columns
    WHERE table_schema = (
            SELECT n.nspname
            FROM pg_class t
            JOIN pg_namespace n ON n.oid = t.relnamespace
            WHERE t.oid = 'highway_area'::regclass
        )
      AND table_name = 'highway_area'
      AND column_name NOT IN ('geom', 'tid', 'direction');

    EXECUTE format($f$
        INSERT INTO highway_area (%1$s, direction, geom)
        SELECT %2$s, o.direction, o.geom
        FROM _abs_out o
        JOIN highway_area ha
          ON ha.ctid = o.ha_ctid
    $f$, cols, (
        SELECT string_agg('ha.' || x, ', ')
        FROM unnest(string_to_array(cols, ', ')) x
    ));
END;
$$;

DELETE FROM highway_area ha
USING (SELECT DISTINCT ha_ctid FROM _abs_out) o
WHERE ha.ctid = o.ha_ctid;

DROP TABLE _abs_out;
DROP TABLE _abs_piece;
DROP TABLE _abs_cand;
DROP FUNCTION _abs_split_polygon(geometry, geometry, double precision, double precision, double precision, double precision, double precision);
DROP FUNCTION _abs_bend_cuts(geometry, double precision, double precision, double precision);
DROP FUNCTION _abs_wrap(double precision);

ANALYZE highway_area;
