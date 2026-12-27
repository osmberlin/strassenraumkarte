-- highway_area_fringe.sql — soft edges on informal paths and soft tracks.
-- Depends on: highway_area (after every script that snaps to a sharp carriageway
-- edge), highway (centerlines for the grass median). Run before render_prepare.
--
-- Every fringed area that touches another fringed area of the same layer joins
-- one group, whatever its category. The group is merged, its outline is inset
-- and waved as one ring, and the result is cut back into the original pieces.
-- A join between two pieces therefore has no edge of its own: no knob, no gap,
-- no overlap. The pieces keep their own rows and attributes.
-- Inset: normally 0.375 m per side of the 0.75 m reduction, less on a narrow
-- way. Peak and inset come from the nearest piece and are smoothed along the
-- ring over fringe_taper_m, so a grade3 edge runs smoothly into grade4.
-- Where the outline lies on an area that is not fringed (e.g. a paved road),
-- it stays on that boundary; near it the wave fades over fringe_taper_m.
-- The peak does not scale with width, except a cap of fringe_clamp_of_width
-- × width so a very narrow way stays readable.
--   highway=track tracktype=grade2    fringe_peak_grade2_m
--   informal                          fringe_peak_informal_m
--   highway=track tracktype=grade3    fringe_peak_grade3_m
--   highway=track without tracktype   same peak and grass as grade3; class stays empty
--   highway=track tracktype=grade4    fringe_peak_grade4_m
--   highway=track tracktype=grade5    fringe_peak_grade5_m
--   surface ground/dirt/earth         fringe_peak_ground_m
--     (only when the way has no category peak above)
-- Grass median (surface=grass), punched out of the carriageway:
--   grade3            fringe_grass_grade3_m
--   surface=concrete:lanes (any class, unless a grade4 track)
--                     fringe_grass_concrete_lanes_m
--   grade4            fringe_grass_grade4_m
-- Touching pieces with the same grass strip share one strip along the merged
-- centerline; it is trimmed only where the line really ends.
-- grade2 and grade5 wave the outer edge only. concrete:lanes that is not a
-- grade2–grade5 track keeps a sharp outer edge.
-- The wave is the approved calm form: a sine whose height and spacing drift,
-- plus a weaker shorter sine. The phase comes from the OSM id.
-- Not safe to run twice on the same import: it would wave an already waved edge.

\i 'processing/sql/helper/metres.sql'
\i 'processing/sql/params/params.sql'

DROP FUNCTION IF EXISTS pg_temp.fringe_unit(integer, integer);
DROP FUNCTION IF EXISTS pg_temp.fringe_noise(double precision, double precision, integer);
DROP FUNCTION IF EXISTS pg_temp.fringe_wave(double precision, integer);
DROP FUNCTION IF EXISTS pg_temp.fringe_noise_integral(double precision, double precision, integer);
DROP FUNCTION IF EXISTS pg_temp.fringe_wave_ring(geometry, double precision, double precision, boolean, integer, double precision, double precision, double precision, double precision);
DROP FUNCTION IF EXISTS pg_temp.fringe_wave_group(geometry, double precision, double precision, boolean, integer, double precision, double precision, double precision, double precision);
DROP FUNCTION IF EXISTS pg_temp.fringe_ribbon(geometry, double precision, double precision, integer, double precision, double precision);
DROP FUNCTION IF EXISTS pg_temp.fringe_run(double precision, double precision, double precision, double precision, double precision, double precision, double precision, double precision, double precision, double precision, double precision, double precision, double precision, double precision, double precision, double precision, double precision, double precision);


-- Value noise in [-1, 1]. Same construction as the preview sketch.
CREATE FUNCTION pg_temp.fringe_unit(i integer, salt integer)
RETURNS double precision
LANGUAGE sql
IMMUTABLE
AS $$
    SELECT (
        (
            sin(i::double precision * 12.9898 + salt::double precision * 78.233 + 4.2)
            * 43758.5453
        )
        - floor(
            sin(i::double precision * 12.9898 + salt::double precision * 78.233 + 4.2)
            * 43758.5453
        )
    ) * 2.0 - 1.0;
$$;

CREATE FUNCTION pg_temp.fringe_noise(
    s double precision,
    period double precision,
    salt integer
)
RETURNS double precision
LANGUAGE sql
IMMUTABLE
AS $$
    -- One expression without FROM, so the planner inlines it into the caller.
    -- With a subquery every call runs through the SQL function executor
    -- (~20 µs; two calls per ring edge, millions of edges on a city).
    SELECT
        pg_temp.fringe_unit(floor(s / period)::integer, salt)
            * (1.0 - (s / period - floor(s / period)) * (s / period - floor(s / period))
                     * (3.0 - 2.0 * (s / period - floor(s / period))))
        + pg_temp.fringe_unit(floor(s / period)::integer + 1, salt)
            * ((s / period - floor(s / period)) * (s / period - floor(s / period))
               * (3.0 - 2.0 * (s / period - floor(s / period))));
$$;

-- Integral of fringe_noise from 0 to s. Smoothstep value noise, so each bin
-- integrates in closed form. Used to accumulate a drifting wave frequency.
CREATE FUNCTION pg_temp.fringe_noise_integral(
    s double precision,
    period double precision,
    salt integer
)
RETURNS double precision
LANGUAGE plpgsql
IMMUTABLE
AS $$
DECLARE
    nbin integer;
    i integer;
    f double precision;
    a double precision;
    b double precision;
    acc double precision := 0;
    sm double precision;
BEGIN
    IF s <= 0 OR period <= 0 THEN
        RETURN 0;
    END IF;
    nbin := floor(s / period)::integer;
    f := s / period - nbin;
    FOR i IN 0..nbin - 1 LOOP
        a := pg_temp.fringe_unit(i, salt);
        b := pg_temp.fringe_unit(i + 1, salt);
        acc := acc + period * (a + b) / 2.0;
    END LOOP;
    a := pg_temp.fringe_unit(nbin, salt);
    b := pg_temp.fringe_unit(nbin + 1, salt);
    -- ∫ smoothstep = ∫ (3x^2 - 2x^3) dx = x^3 - 0.5 x^4
    sm := f * f * f - 0.5 * f * f * f * f;
    acc := acc + period * (a * f + (b - a) * sm);
    RETURN acc;
END;
$$;

-- About −1…1. Divide by the preview's observed peak so ±1 is the category peak.
-- The carrier frequency drifts slowly: local wavelength about 2.5…8 m.
CREATE FUNCTION pg_temp.fringe_wave(s_m double precision, seed integer)
RETURNS double precision
LANGUAGE sql
IMMUTABLE
AS $$
    SELECT (
        (0.55 + 0.45 * (0.5 + 0.5 * pg_temp.fringe_noise(s_m, 8.0, seed + 1)))
        * sin(
            (2.0 * pi() / 8.0 + 2.0 * pi() / 2.5) / 2.0 * s_m
            + (2.0 * pi() / 2.5 - 2.0 * pi() / 8.0) / 2.0
                * pg_temp.fringe_noise_integral(s_m, 16.0, seed + 3)
        )
        + 0.16 * sin(s_m * 3.1 + 0.6 + seed::double precision * 0.01)
    ) / 1.105;
$$;


-- Inset and wave one ring of a merged group. The area lies left of the ring
-- (CCW shell, CW hole), so the outward normal is (dy, −dx) on both.
-- Peak and inset are u_peak / u_inset when the whole group shares them;
-- otherwise (NULL) they come from the nearest piece in _fringe_memb.
-- Areas that are not fringed are read from _fringe_others when has_others.
-- Returns NULL when the ring is too short to wave.
CREATE FUNCTION pg_temp.fringe_wave_ring(
    ring geometry,
    u_peak double precision,
    u_inset double precision,
    has_others boolean,
    seed integer,
    sample_m double precision,
    touch_m double precision,
    taper_m double precision,
    scale double precision
)
RETURNS geometry
LANGUAGE plpgsql
AS $$
DECLARE
    shell geometry;
    npts integer;
    i integer;
    j integer;
    steps integer;
    prev_i integer;
    next_i integer;
    dx double precision;
    dy double precision;
    seglen double precision;
    ox double precision;
    oy double precision;
    mx double precision;
    my double precision;
    nx double precision;
    ny double precision;
    dix double precision;
    diy double precision;
    dox double precision;
    doy double precision;
    crossv double precision;
    tparam double precision;
    hx double precision;
    hy double precision;
    dist_m double precision;
    mask double precision;
    fade double precision;
    off_m double precision;
    len_m double precision;
    blend_m double precision;
    t double precision;
    u double precision;
    u_prev double precision;
    phase double precision;
    val double precision;
    w double precision;
    wsum double precision;
    acc_p double precision;
    acc_i double precision;
    gap double precision;
    pt geometry;
    k_mid double precision := (2.0 * pi() / 8.0 + 2.0 * pi() / 2.5) / 2.0;
    k_half double precision := (2.0 * pi() / 2.5 - 2.0 * pi() / 8.0) / 2.0;
    xs double precision[];
    ys double precision[];
    ss double precision[];
    raw_p double precision[];
    raw_i double precision[];
    pk double precision[];
    ins double precision[];
    edge_d double precision[];
    edge_nx double precision[];
    edge_ny double precision[];
    moved geometry[];
    near_d double precision[];
    hit_i bigint[];
    hit_d double precision[];
    hit_p double precision;
    hit_n double precision;
    -- Every ring vertex lies within touch_m of a piece (the ring is their
    -- union with hairline gaps closed); the bbox lookup searches this far.
    reach_m double precision := touch_m + 0.5;
    v_srid integer;
BEGIN
    IF ring IS NULL OR ST_IsEmpty(ring) THEN
        RETURN NULL;
    END IF;
    v_srid := ST_SRID(ring);
    shell := ST_Segmentize(ring, sample_m * scale);
    -- One pass over the points: ST_PointN re-reads the whole ring per call,
    -- which grows with the square of a long group outline.
    SELECT array_agg(ST_X(d.geom) ORDER BY d.path), array_agg(ST_Y(d.geom) ORDER BY d.path)
    INTO xs, ys
    FROM ST_DumpPoints(shell) AS d;
    npts := coalesce(array_length(xs, 1), 0);
    IF npts >= 2 AND xs[1] = xs[npts] AND ys[1] = ys[npts] THEN
        npts := npts - 1;
        xs := xs[1:npts];
        ys := ys[1:npts];
    END IF;
    IF npts < 4 THEN
        RETURN NULL;
    END IF;

    ss := ARRAY[]::double precision[];
    ss[1] := 0;
    FOR i IN 1..npts LOOP
        IF i > 1 THEN
            ss[i] := ss[i - 1] + sqrt(
                (xs[i] - xs[i - 1]) * (xs[i] - xs[i - 1])
                + (ys[i] - ys[i - 1]) * (ys[i] - ys[i - 1])
            ) / scale;
        END IF;
    END LOOP;
    len_m := ss[npts] + sqrt(
        (xs[1] - xs[npts]) * (xs[1] - xs[npts])
        + (ys[1] - ys[npts]) * (ys[1] - ys[npts])
    ) / scale;
    IF len_m <= 0 THEN
        RETURN NULL;
    END IF;

    -- Peak and inset per vertex from the nearest piece, smoothed along the
    -- ring so a change of category or width does not step the edge.
    IF u_peak IS NOT NULL THEN
        pk := array_fill(u_peak, ARRAY[npts]);
        ins := array_fill(u_inset, ARRAY[npts]);
    ELSE
        -- Nearest piece per vertex. Ring vertices often touch several pieces
        -- at distance 0: break the tie by geometry among the pieces at that
        -- distance only. One bbox join for the whole ring instead of a KNN
        -- scan per vertex (~100 µs each, millions of vertices on a city).
        raw_p := array_fill(NULL::double precision, ARRAY[npts]);
        raw_i := array_fill(NULL::double precision, ARRAY[npts]);
        FOR j, hit_p, hit_n IN
            SELECT DISTINCT ON (c.qi) c.qi, c.peak, c.inset
            FROM (
                SELECT q.qi, m.peak, m.inset, m.geom, dd.d,
                       min(dd.d) OVER (PARTITION BY q.qi) AS d0
                FROM unnest(xs, ys) WITH ORDINALITY AS q(qx, qy, qi)
                CROSS JOIN LATERAL (
                    SELECT ST_SetSRID(ST_MakePoint(q.qx, q.qy), v_srid) AS pt
                ) p
                JOIN _fringe_memb m
                  ON m.geom && ST_Expand(p.pt, reach_m * scale)
                CROSS JOIN LATERAL (SELECT ST_Distance(m.geom, p.pt) AS d) dd
            ) c
            -- the tie band must lie inside the searched reach, else fall back
            WHERE c.d <= c.d0 + 1e-6
              AND c.d0 + 1e-6 <= reach_m * scale
            ORDER BY c.qi, c.d, ST_AsEWKB(c.geom)
        LOOP
            raw_p[j] := hit_p;
            raw_i[j] := hit_n;
        END LOOP;
        -- Fallback (not expected): no piece within reach_m.
        FOR i IN 1..npts LOOP
            CONTINUE WHEN raw_p[i] IS NOT NULL OR raw_i[i] IS NOT NULL;
            pt := ST_SetSRID(ST_MakePoint(xs[i], ys[i]), v_srid);
            -- KNN via the GiST index. A second ORDER BY key would turn this
            -- into a full scan + sort per vertex (~500x slower).
            SELECT m.geom <-> pt INTO dist_m
            FROM _fringe_memb m
            ORDER BY m.geom <-> pt
            LIMIT 1;
            SELECT m.peak, m.inset INTO hit_p, hit_n
            FROM _fringe_memb m
            WHERE ST_DWithin(m.geom, pt, dist_m + 1e-6)
            ORDER BY m.geom <-> pt, ST_AsEWKB(m.geom)
            LIMIT 1;
            raw_p[i] := hit_p;
            raw_i[i] := hit_n;
        END LOOP;

        pk := ARRAY[]::double precision[];
        ins := ARRAY[]::double precision[];
        FOR i IN 1..npts LOOP
            wsum := 1.0;
            acc_p := raw_p[i];
            acc_i := raw_i[i];
            j := i;
            steps := 0;
            LOOP
                j := CASE WHEN j = npts THEN 1 ELSE j + 1 END;
                steps := steps + 1;
                EXIT WHEN steps > npts / 2;
                gap := ss[j] - ss[i];
                IF gap < 0 THEN
                    gap := gap + len_m;
                END IF;
                EXIT WHEN gap > taper_m;
                w := 1.0 - gap / taper_m;
                acc_p := acc_p + w * raw_p[j];
                acc_i := acc_i + w * raw_i[j];
                wsum := wsum + w;
            END LOOP;
            j := i;
            steps := 0;
            LOOP
                j := CASE WHEN j = 1 THEN npts ELSE j - 1 END;
                steps := steps + 1;
                EXIT WHEN steps > npts / 2;
                gap := ss[i] - ss[j];
                IF gap < 0 THEN
                    gap := gap + len_m;
                END IF;
                EXIT WHEN gap > taper_m;
                w := 1.0 - gap / taper_m;
                acc_p := acc_p + w * raw_p[j];
                acc_i := acc_i + w * raw_i[j];
                wsum := wsum + w;
            END LOOP;
            pk[i] := acc_p / wsum;
            ins[i] := acc_i / wsum;
        END LOOP;
    END IF;

    -- Offset per edge. The phase is integrated along the ring (stations are
    -- shifted by blend_m), and the last blend_m fade into the start value so
    -- the ring closes without a step.
    -- Distance (m) from each edge midpoint to the nearest area that is not
    -- fringed; NULL when none lies within touch_m + taper_m. One query for
    -- the whole ring instead of one per edge (statement overhead ~100 µs).
    IF has_others THEN
        near_d := array_fill(NULL::double precision, ARRAY[npts]);
        SELECT array_agg(h.qi ORDER BY h.qi), array_agg(h.dist ORDER BY h.qi)
        INTO hit_i, hit_d
        FROM (
            SELECT q.qi, min(ST_Distance(o.geom, q.pt)) / scale AS dist
            FROM (
                SELECT e.qi,
                       ST_SetSRID(ST_MakePoint(
                           (xs[e.qi] + xs[CASE WHEN e.qi = npts THEN 1 ELSE e.qi + 1 END]) / 2.0,
                           (ys[e.qi] + ys[CASE WHEN e.qi = npts THEN 1 ELSE e.qi + 1 END]) / 2.0
                       ), v_srid) AS pt
                FROM generate_series(1, npts) AS e(qi)
            ) q
            JOIN _fringe_others o
              ON o.geom && ST_Expand(q.pt, (touch_m + taper_m) * scale)
            GROUP BY q.qi
        ) h;
        FOR j IN 1..coalesce(array_length(hit_i, 1), 0) LOOP
            near_d[hit_i[j]] := hit_d[j];
        END LOOP;
    END IF;

    blend_m := least(3.0, len_m / 3.0);
    phase := NULL;
    edge_d := ARRAY[]::double precision[];
    edge_nx := ARRAY[]::double precision[];
    edge_ny := ARRAY[]::double precision[];
    FOR i IN 1..npts LOOP
        next_i := CASE WHEN i = npts THEN 1 ELSE i + 1 END;
        dx := xs[next_i] - xs[i];
        dy := ys[next_i] - ys[i];
        seglen := sqrt(dx * dx + dy * dy);
        IF seglen < 1e-9 THEN
            edge_nx[i] := 0;
            edge_ny[i] := 0;
            edge_d[i] := 0;
            CONTINUE;
        END IF;
        nx := dy / seglen;
        ny := -dx / seglen;
        edge_nx[i] := nx;
        edge_ny[i] := ny;

        IF i = npts THEN
            off_m := ss[npts] + seglen / scale / 2.0;
        ELSE
            off_m := (ss[i] + ss[next_i]) / 2.0;
        END IF;
        u := off_m + blend_m;
        IF phase IS NULL THEN
            phase := k_mid * u + k_half * pg_temp.fringe_noise_integral(u, 16.0, seed + 3);
        ELSE
            phase := phase
                + (k_mid + k_half * pg_temp.fringe_noise((u + u_prev) / 2.0, 16.0, seed + 3))
                  * (u - u_prev);
        END IF;
        u_prev := u;
        val := (
            (0.55 + 0.45 * (0.5 + 0.5 * pg_temp.fringe_noise(u, 8.0, seed + 1))) * sin(phase)
            + 0.16 * sin(u * 3.1 + 0.6 + seed::double precision * 0.01)
        ) / 1.105;
        IF off_m > len_m - blend_m THEN
            t := (off_m - (len_m - blend_m)) / blend_m;
            t := t * t * (3.0 - 2.0 * t);
            val := (1.0 - t) * val + t * pg_temp.fringe_wave(off_m - len_m + blend_m, seed);
        END IF;

        mx := (xs[i] + xs[next_i]) / 2.0;
        my := (ys[i] + ys[next_i]) / 2.0;
        mask := 1.0;
        IF has_others THEN
            dist_m := near_d[i];
            IF dist_m IS NULL THEN
                mask := 1.0;
            ELSIF dist_m <= touch_m THEN
                -- Lying on an area that is not fringed: stay on that boundary.
                pt := ST_SetSRID(ST_MakePoint(
                    mx + nx * 0.05 * scale, my + ny * 0.05 * scale
                ), v_srid);
                IF EXISTS (
                    SELECT 1 FROM _fringe_others o
                    WHERE o.geom && pt AND ST_Intersects(o.geom, pt)
                ) THEN
                    edge_d[i] := 0;
                    CONTINUE;
                END IF;
                mask := 0;
            ELSIF dist_m < touch_m + taper_m THEN
                fade := (dist_m - touch_m) / taper_m;
                mask := fade * fade * (3.0 - 2.0 * fade);
            END IF;
        END IF;
        edge_d[i] := -(ins[i] + ins[next_i]) / 2.0
                     + mask * (pk[i] + pk[next_i]) / 2.0 * val;
    END LOOP;

    -- Corners are the meeting point of the two offset edges. A very sharp
    -- turn falls back to the bisector so it cannot throw a spike.
    moved := ARRAY[]::geometry[];
    FOR i IN 1..npts LOOP
        prev_i := CASE WHEN i = 1 THEN npts ELSE i - 1 END;
        next_i := CASE WHEN i = npts THEN 1 ELSE i + 1 END;
        dix := xs[i] - xs[prev_i];
        diy := ys[i] - ys[prev_i];
        dox := xs[next_i] - xs[i];
        doy := ys[next_i] - ys[i];
        crossv := dix * doy - diy * dox;
        hx := NULL;
        IF abs(crossv) > 1e-8 * greatest(sqrt(dix * dix + diy * diy), 1e-9)
                         * greatest(sqrt(dox * dox + doy * doy), 1e-9) THEN
            tparam := (
                (edge_nx[i] * edge_d[i] - edge_nx[prev_i] * edge_d[prev_i]) * doy
                - (edge_ny[i] * edge_d[i] - edge_ny[prev_i] * edge_d[prev_i]) * dox
            ) * scale / crossv;
            hx := xs[i] + edge_nx[prev_i] * edge_d[prev_i] * scale + tparam * dix;
            hy := ys[i] + edge_ny[prev_i] * edge_d[prev_i] * scale + tparam * diy;
            IF sqrt((hx - xs[i]) * (hx - xs[i]) + (hy - ys[i]) * (hy - ys[i])) / scale
               > 3.0 * greatest(abs(edge_d[prev_i]), abs(edge_d[i]), 0.02)
            THEN
                hx := NULL;
            END IF;
        END IF;
        IF hx IS NULL THEN
            ox := edge_nx[prev_i] + edge_nx[i];
            oy := edge_ny[prev_i] + edge_ny[i];
            seglen := sqrt(ox * ox + oy * oy);
            IF seglen < 1e-9 THEN
                ox := edge_nx[i];
                oy := edge_ny[i];
            ELSE
                ox := ox / seglen;
                oy := oy / seglen;
            END IF;
            off_m := (edge_d[prev_i] + edge_d[i]) / 2.0;
            hx := xs[i] + ox * off_m * scale;
            hy := ys[i] + oy * off_m * scale;
        END IF;
        moved[i] := ST_SetSRID(ST_MakePoint(hx, hy), v_srid);
    END LOOP;

    RETURN ST_AddPoint(ST_MakeLine(moved), moved[1]);
END;
$$;


-- Wave one polygon of a merged group: shell and every hole (a hole is a real
-- outer edge, e.g. a meadow enclosed by paths). Returns NULL when the result
-- is implausible; the caller then keeps that part as it was.
CREATE FUNCTION pg_temp.fringe_wave_group(
    part geometry,
    u_peak double precision,
    u_inset double precision,
    has_others boolean,
    seed integer,
    sample_m double precision,
    touch_m double precision,
    taper_m double precision,
    scale double precision
)
RETURNS geometry
LANGUAGE plpgsql
AS $$
DECLARE
    base geometry;
    shell geometry;
    ring geometry;
    holes geometry[] := ARRAY[]::geometry[];
    k integer;
    poly geometry;
    biggest double precision;
    area_old double precision;
    area_new double precision;
BEGIN
    IF part IS NULL OR ST_IsEmpty(part) OR ST_GeometryType(part) <> 'ST_Polygon' THEN
        RETURN NULL;
    END IF;
    base := ST_ForcePolygonCCW(part);
    shell := pg_temp.fringe_wave_ring(
        ST_ExteriorRing(base), u_peak, u_inset, has_others, seed,
        sample_m, touch_m, taper_m, scale
    );
    IF shell IS NULL THEN
        RETURN NULL;
    END IF;
    FOR k IN 1..ST_NumInteriorRings(base) LOOP
        ring := pg_temp.fringe_wave_ring(
            ST_InteriorRingN(base, k), u_peak, u_inset, has_others, seed + 31 * k,
            sample_m, touch_m, taper_m, scale
        );
        holes := array_append(holes, coalesce(ring, ST_InteriorRingN(base, k)));
    END LOOP;

    BEGIN
        IF coalesce(array_length(holes, 1), 0) = 0 THEN
            poly := ST_MakePolygon(shell);
        ELSE
            poly := ST_MakePolygon(shell, holes);
        END IF;
        poly := ST_CollectionExtract(ST_MakeValid(poly), 3);
    EXCEPTION WHEN OTHERS THEN
        RETURN NULL;
    END;
    IF poly IS NULL OR ST_IsEmpty(poly) THEN
        RETURN NULL;
    END IF;

    -- A tight corner can loop the waved ring; MakeValid turns the loop into a
    -- speck or a pinhole. A narrow neck that the inset cuts through leaves
    -- two real parts; both stay. Real holes are much larger than 0.5 m².
    SELECT max(ST_Area(d.geom)) INTO biggest FROM ST_Dump(poly) AS d;
    SELECT ST_Multi(ST_Collect(kept.geom))
    INTO poly
    FROM ST_Dump(poly) AS d
    CROSS JOIN LATERAL (
        SELECT CASE
            WHEN ST_NumInteriorRings(d.geom) = 0 THEN d.geom
            WHEN NOT EXISTS (
                SELECT 1
                FROM generate_series(1, ST_NumInteriorRings(d.geom)) AS h
                WHERE ST_Area(ST_MakePolygon(ST_InteriorRingN(d.geom, h)))
                      >= 0.5 * scale * scale
            ) THEN ST_MakePolygon(ST_ExteriorRing(d.geom))
            ELSE ST_MakePolygon(
                ST_ExteriorRing(d.geom),
                ARRAY(
                    SELECT ST_InteriorRingN(d.geom, h)
                    FROM generate_series(1, ST_NumInteriorRings(d.geom)) AS h
                    WHERE ST_Area(ST_MakePolygon(ST_InteriorRingN(d.geom, h)))
                          >= 0.5 * scale * scale
                )
            )
        END AS geom
    ) kept
    WHERE ST_Area(d.geom) >= greatest(0.05 * scale * scale, 0.01 * biggest);

    area_old := ST_Area(base);
    area_new := ST_Area(poly);
    IF poly IS NULL OR area_old <= 0
       OR area_new < area_old * 0.12
       OR area_new > area_old * 1.35
    THEN
        RETURN NULL;
    END IF;
    RETURN ST_SetSRID(poly, ST_SRID(part));
END;
$$;


-- Straight-capped strip around a centerline. Each side has its own phase.
CREATE FUNCTION pg_temp.fringe_ribbon(
    line geometry,
    half_m double precision,
    peak_m double precision,
    seed integer,
    sample_m double precision,
    scale double precision
)
RETURNS geometry
LANGUAGE plpgsql
AS $$
DECLARE
    seg geometry;
    npts integer;
    i integer;
    prev_i integer;
    next_i integer;
    dx double precision;
    dy double precision;
    seglen double precision;
    lx double precision;
    ly double precision;
    s_m double precision;
    side_l double precision;
    side_r double precision;
    xs double precision[];
    ys double precision[];
    ss double precision[];
    lefts geometry[];
    rights geometry[];
    ring geometry[];
    poly geometry;
    v_srid integer;
BEGIN
    IF line IS NULL OR ST_IsEmpty(line) OR ST_GeometryType(line) <> 'ST_LineString' THEN
        RETURN NULL;
    END IF;
    v_srid := ST_SRID(line);
    seg := ST_Segmentize(line, sample_m * scale);
    npts := ST_NPoints(seg);
    IF npts < 2 THEN
        RETURN NULL;
    END IF;

    xs := ARRAY[]::double precision[];
    ys := ARRAY[]::double precision[];
    ss := ARRAY[]::double precision[];
    ss[1] := 0;
    FOR i IN 1..npts LOOP
        xs[i] := ST_X(ST_PointN(seg, i));
        ys[i] := ST_Y(ST_PointN(seg, i));
        IF i > 1 THEN
            ss[i] := ss[i - 1] + ST_Distance(
                ST_MakePoint(xs[i], ys[i]),
                ST_MakePoint(xs[i - 1], ys[i - 1])
            ) / scale;
        END IF;
    END LOOP;

    lefts := ARRAY[]::geometry[];
    rights := ARRAY[]::geometry[];
    FOR i IN 1..npts LOOP
        IF i = 1 THEN
            prev_i := 1;
            next_i := 2;
        ELSIF i = npts THEN
            prev_i := npts - 1;
            next_i := npts;
        ELSE
            prev_i := i - 1;
            next_i := i + 1;
        END IF;
        dx := xs[next_i] - xs[prev_i];
        dy := ys[next_i] - ys[prev_i];
        seglen := sqrt(dx * dx + dy * dy);
        IF seglen < 1e-9 THEN
            CONTINUE;
        END IF;
        dx := dx / seglen;
        dy := dy / seglen;
        s_m := ss[i];
        side_l := half_m + peak_m * pg_temp.fringe_wave(s_m, seed);
        side_r := half_m + peak_m * pg_temp.fringe_wave(s_m, seed + 17);
        side_l := greatest(side_l, half_m * 0.35);
        side_r := greatest(side_r, half_m * 0.35);
        -- Left of the direction of travel.
        lx := -dy;
        ly := dx;
        lefts := array_append(lefts, ST_SetSRID(ST_MakePoint(
            xs[i] + lx * side_l * scale,
            ys[i] + ly * side_l * scale
        ), v_srid));
        rights := array_append(rights, ST_SetSRID(ST_MakePoint(
            xs[i] - lx * side_r * scale,
            ys[i] - ly * side_r * scale
        ), v_srid));
    END LOOP;

    IF coalesce(array_length(lefts, 1), 0) < 2 THEN
        RETURN NULL;
    END IF;

    ring := lefts;
    FOR i IN REVERSE coalesce(array_length(rights, 1), 0)..1 LOOP
        ring := array_append(ring, rights[i]);
    END LOOP;
    ring := array_append(ring, lefts[1]);

    BEGIN
        poly := ST_MakePolygon(ST_MakeLine(ring));
        poly := ST_SetSRID(ST_MakeValid(poly), v_srid);
    EXCEPTION WHEN OTHERS THEN
        RETURN NULL;
    END;
    IF poly IS NULL OR ST_GeometryType(poly) <> 'ST_Polygon' OR ST_IsEmpty(poly) THEN
        RETURN NULL;
    END IF;
    RETURN poly;
END;
$$;


-- One row per fringe candidate. final is the new geometry (any polygonal
-- type); NULL means unchanged.
DROP TABLE IF EXISTS _fringe_cand;
CREATE TEMP TABLE _fringe_cand (
    ha_ctid tid PRIMARY KEY,
    layer integer,
    role text,
    area_highway text,
    seed integer,
    geom geometry NOT NULL,
    width double precision,
    peak_raw double precision,
    grass_w double precision,
    grass_peak_raw double precision,
    draw double precision,
    inset double precision,
    peak double precision,
    grass_peak double precision,
    has_grass boolean,
    wave_cid integer,
    grass_cid integer,
    final geometry
);

DROP TABLE IF EXISTS _fringe_upd;
CREATE TEMP TABLE _fringe_upd (
    ha_ctid tid PRIMARY KEY,
    geom geometry(Polygon, 3857) NOT NULL
);

-- Extra rows copied from ha_ctid: grass pieces (surface = 'grass') and further
-- parts of a piece the grass or the inset split in two (surface NULL = keep).
DROP TABLE IF EXISTS _fringe_ins;
CREATE TEMP TABLE _fringe_ins (
    ha_ctid tid NOT NULL,
    surface text,
    geom geometry(Polygon, 3857) NOT NULL
);

-- Pieces that lie entirely outside the narrowed outline.
DROP TABLE IF EXISTS _fringe_del;
CREATE TEMP TABLE _fringe_del (
    ha_ctid tid PRIMARY KEY
);

-- Working sets for the group being processed, refilled per group. Indexed so
-- a large group (a whole track network) stays local per lookup:
--   _fringe_memb    its pieces, for the nearest peak and inset
--   _fringe_others  nearby areas that are not fringed, subdivided
DROP TABLE IF EXISTS _fringe_memb;
CREATE TEMP TABLE _fringe_memb (
    geom geometry NOT NULL,
    peak double precision,
    inset double precision
);
CREATE INDEX ON _fringe_memb USING gist (geom);

DROP TABLE IF EXISTS _fringe_others;
CREATE TEMP TABLE _fringe_others (
    geom geometry NOT NULL
);
CREATE INDEX ON _fringe_others USING gist (geom);

-- A large group outline (merged, then waved) cut into small parts, so each
-- lookup against it only touches the parts nearby. Against the whole outline
-- every distance test and every cut costs time in its full vertex count,
-- which made a large track network quadratic.
DROP TABLE IF EXISTS _fringe_sub;
CREATE TEMP TABLE _fringe_sub (
    geom geometry NOT NULL
);
CREATE INDEX ON _fringe_sub USING gist (geom);


CREATE FUNCTION pg_temp.fringe_run(
    p_sample double precision,
    p_touch double precision,
    p_taper double precision,
    p_clamp double precision,
    p_trim double precision,
    p_min_line double precision,
    p_peak_informal double precision,
    p_peak_grade2 double precision,
    p_peak_grade3 double precision,
    p_peak_grade4 double precision,
    p_peak_grade5 double precision,
    p_peak_concrete double precision,
    p_peak_ground double precision,
    p_inset double precision,
    p_min_width double precision,
    p_grass_grade3 double precision,
    p_grass_concrete double precision,
    p_grass_grade4 double precision
)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    v_scale double precision := metres(1.0);
    v_reach double precision := p_touch + p_taper + 0.4;
    grp record;
    part record;
    mem record;
    v_merged geometry;
    v_close geometry;
    v_waved geometry;
    v_part geometry;
    v_parts geometry[];
    v_rest geometry;
    v_target tid;
    v_u_peak double precision;
    v_u_inset double precision;
    v_has_others boolean;
    v_lines geometry;
    v_line geometry;
    v_len double precision;
    v_cut double precision;
    v_ribbon geometry;
    v_ribbons geometry[];
    v_grass geometry;
    v_inner geometry;
    v_own geometry;
    v_diff geometry;
    n_groups integer := 0;
    n_kept integer := 0;
    n_grass integer := 0;
    -- Groups with more outline vertices than this use _fringe_sub.
    v_sub_min_pts integer := 2000;
    v_sub_max_pts integer := 256;
    v_large boolean;
BEGIN
    -- concrete:lanes on anything but a grade2–grade5 track keeps a sharp
    -- kerb, even when the way is also informal=yes. Only the median waves.
    -- A track with no tracktype renders as grade3, but class stays empty.
    -- Track grades and informal keep their own peak; other ground/dirt/earth
    -- ways use the ground peak. The width is estimated before any grass hole.
    INSERT INTO _fringe_cand (
        ha_ctid, layer, role, area_highway, seed, geom, width,
        peak_raw, grass_w, grass_peak_raw
    )
    SELECT
        ha.ctid,
        ha.layer,
        ha.role,
        ha."area:highway",
        ((hashtext(coalesce(ha.osm_type, '') || ':' || ha.osm_id::text)::bigint % 9973) + 9973) % 9973,
        ha.geom,
        2.0 * ST_Area(ha.geom) / ST_Perimeter(ha.geom) / v_scale,
        CASE
            WHEN ha."area:highway" = 'track' AND ha.class = 'grade5' THEN p_peak_grade5
            WHEN ha."area:highway" = 'track' AND ha.class = 'grade4' THEN p_peak_grade4
            WHEN ha."area:highway" = 'track' AND (ha.class = 'grade3' OR ha.class IS NULL OR ha.class = '') THEN p_peak_grade3
            WHEN ha."area:highway" = 'track' AND ha.class = 'grade2' THEN p_peak_grade2
            WHEN ha.surface = 'concrete:lanes' THEN NULL
            WHEN ha.informal = 'yes' THEN p_peak_informal
            WHEN ha.surface IN ('ground', 'dirt', 'earth') THEN p_peak_ground
        END,
        -- Strip width follows the surface when it is concrete:lanes,
        -- otherwise the track grade.
        CASE
            WHEN ha.surface = 'concrete:lanes' THEN p_grass_concrete
            WHEN ha."area:highway" = 'track' AND ha.class = 'grade4' THEN p_grass_grade4
            WHEN ha."area:highway" = 'track' AND (ha.class = 'grade3' OR ha.class IS NULL OR ha.class = '') THEN p_grass_grade3
        END,
        CASE
            WHEN ha."area:highway" = 'track' AND ha.class = 'grade4' THEN p_peak_grade4
            WHEN ha."area:highway" = 'track' AND (ha.class = 'grade3' OR ha.class IS NULL OR ha.class = '') THEN p_peak_grade3
            WHEN ha.surface = 'concrete:lanes' THEN p_peak_concrete
        END
    FROM highway_area ha
    WHERE ha.geom IS NOT NULL
      AND NOT ST_IsEmpty(ha.geom)
      AND ST_GeometryType(ha.geom) = 'ST_Polygon'
      AND ST_Perimeter(ha.geom) > 0
      AND (
            ha.informal = 'yes'
            OR (ha."area:highway" = 'track' AND (
                    ha.class IN ('grade2', 'grade3', 'grade4', 'grade5')
                    OR ha.class IS NULL OR ha.class = ''))
            OR ha.surface = 'concrete:lanes'
            OR ha.surface IN ('ground', 'dirt', 'earth')
      );

    UPDATE _fringe_cand
    SET draw = CASE
        WHEN peak_raw IS NOT NULL AND width > p_min_width
            THEN GREATEST(width - p_inset, p_min_width)
        ELSE width
    END;
    UPDATE _fringe_cand
    SET inset = (width - draw) / 2.0,
        peak = LEAST(peak_raw, p_clamp * draw),
        grass_peak = LEAST(grass_peak_raw, p_clamp * grass_w),
        has_grass = (
            role IS DISTINCT FROM 'junction'
            AND grass_w IS NOT NULL
            AND grass_peak_raw IS NOT NULL
            AND draw >= grass_w + 0.35
        );

    -- Groups of touching fringed areas, all categories together.
    UPDATE _fringe_cand c
    SET wave_cid = k.cid
    FROM (
        SELECT ha_ctid,
               ST_ClusterDBSCAN(geom, p_touch * v_scale, 1) OVER (PARTITION BY layer) AS cid
        FROM _fringe_cand
        WHERE peak > 0
    ) k
    WHERE c.ha_ctid = k.ha_ctid;

    FOR grp IN
        SELECT
            layer,
            wave_cid,
            array_agg(ha_ctid) AS ctids,
            min(seed) AS seed,
            -- fixed input order: the union's ring start (and so the noise phase) must not
            -- depend on the physical row order
            ST_CollectionExtract(ST_MakeValid(ST_UnaryUnion(ST_Collect(geom ORDER BY ST_AsEWKB(geom)))), 3) AS merged
        FROM _fringe_cand
        WHERE wave_cid IS NOT NULL
        GROUP BY layer, wave_cid
    LOOP
        BEGIN
            -- Pieces that only nearly touch: close the hairline gap, so the
            -- group has one outline there instead of two facing edges.
            v_merged := grp.merged;
            IF ST_NumGeometries(v_merged) > 1 THEN
                v_close := ST_Buffer(
                    ST_Buffer(v_merged, p_touch * v_scale, 'join=mitre mitre_limit=2'),
                    -p_touch * v_scale,
                    'join=mitre mitre_limit=2'
                );
                -- GEOS 3.12 can return an invalid closing at a very acute
                -- tip: a stray hole that lies partly outside its shell. The
                -- union then fails ("unable to assign free hole to a shell").
                -- 'structure' keeps the shells and drops such holes. Valid
                -- output (nearly every group) is used as is.
                IF NOT ST_IsValid(v_close, 0) THEN
                    v_close := ST_CollectionExtract(ST_MakeValid(v_close, 'method=structure'), 3);
                END IF;
                v_merged := ST_CollectionExtract(ST_MakeValid(ST_UnaryUnion(ST_Collect(
                    v_merged, v_close
                ))), 3);
            END IF;

            TRUNCATE _fringe_memb;
            INSERT INTO _fringe_memb (geom, peak, inset)
            SELECT c.geom, c.peak, c.inset
            FROM _fringe_cand c
            WHERE c.ha_ctid = ANY (grp.ctids);

            -- Same peak and inset everywhere: skip the per-vertex lookup.
            SELECT
                CASE WHEN min(peak) IS NOT DISTINCT FROM max(peak) THEN min(peak) END,
                CASE WHEN min(inset) IS NOT DISTINCT FROM max(inset) THEN min(inset) END
            INTO v_u_peak, v_u_inset
            FROM _fringe_memb;

            v_large := ST_NPoints(v_merged) > v_sub_min_pts;
            TRUNCATE _fringe_others;
            IF v_large THEN
                TRUNCATE _fringe_sub;
                INSERT INTO _fringe_sub (geom)
                SELECT ST_Subdivide(v_merged, v_sub_max_pts);
                ANALYZE _fringe_sub;
                INSERT INTO _fringe_others (geom)
                SELECT ST_Subdivide(ha.geom, 64)
                FROM highway_area ha
                WHERE ha.layer IS NOT DISTINCT FROM grp.layer
                  AND NOT (ha.ctid = ANY (grp.ctids))
                  AND ha.geom && ST_Expand(v_merged, v_reach * v_scale)
                  AND EXISTS (
                      SELECT 1
                      FROM _fringe_sub s
                      WHERE s.geom && ST_Expand(ha.geom, v_reach * v_scale)
                        AND ST_DWithin(ha.geom, s.geom, v_reach * v_scale)
                  );
            ELSE
                INSERT INTO _fringe_others (geom)
                SELECT ST_Subdivide(ha.geom, 64)
                FROM highway_area ha
                WHERE ha.layer IS NOT DISTINCT FROM grp.layer
                  AND NOT (ha.ctid = ANY (grp.ctids))
                  AND ha.geom && ST_Expand(v_merged, v_reach * v_scale)
                  AND ST_DWithin(ha.geom, v_merged, v_reach * v_scale);
            END IF;
            v_has_others := EXISTS (SELECT 1 FROM _fringe_others LIMIT 1);

            v_parts := ARRAY[]::geometry[];
            FOR part IN SELECT d.geom FROM ST_Dump(v_merged) AS d LOOP
                v_part := pg_temp.fringe_wave_group(
                    part.geom, v_u_peak, v_u_inset, v_has_others, grp.seed,
                    p_sample, p_touch, p_taper, v_scale
                );
                IF v_part IS NULL THEN
                    v_part := part.geom;
                    n_kept := n_kept + 1;
                END IF;
                v_parts := array_append(v_parts, v_part);
            END LOOP;
            v_waved := ST_CollectionExtract(ST_MakeValid(ST_Collect(v_parts)), 3);

            -- Cut back into the pieces. All are cut from the same outline, so
            -- they meet exactly. A large group is cut from the union of the
            -- waved parts near each piece only (same outline, the subdivision
            -- seams dissolve in the union).
            IF v_large THEN
                TRUNCATE _fringe_sub;
                INSERT INTO _fringe_sub (geom)
                SELECT ST_Subdivide(v_waved, v_sub_max_pts);
                ANALYZE _fringe_sub;
                UPDATE _fringe_cand c
                SET final = ST_CollectionExtract(ST_MakeValid(ST_Intersection(
                    (
                        SELECT ST_UnaryUnion(ST_Collect(s.geom))
                        FROM _fringe_sub s
                        WHERE s.geom && c.geom
                    ),
                    c.geom
                )), 3)
                WHERE c.ha_ctid = ANY (grp.ctids);
            ELSE
                UPDATE _fringe_cand c
                SET final = ST_CollectionExtract(ST_MakeValid(ST_Intersection(v_waved, c.geom)), 3)
                WHERE c.ha_ctid = ANY (grp.ctids);
            END IF;

            -- Wave beyond every original piece (narrow way, closed hairline
            -- gap) goes to the piece it borders most.
            v_rest := ST_CollectionExtract(ST_MakeValid(ST_Difference(v_waved, grp.merged)), 3);
            IF v_rest IS NOT NULL AND NOT ST_IsEmpty(v_rest) THEN
                FOR part IN SELECT d.geom FROM ST_Dump(v_rest) AS d WHERE ST_Area(d.geom) > 0 LOOP
                    SELECT c.ha_ctid
                    INTO v_target
                    FROM _fringe_cand c
                    WHERE c.ha_ctid = ANY (grp.ctids)
                    ORDER BY
                        ST_Area(ST_Intersection(ST_Buffer(part.geom, 0.1 * v_scale), c.geom)) DESC,
                        ST_Distance(part.geom, c.geom),
                        ST_AsEWKB(c.geom)
                    LIMIT 1;
                    UPDATE _fringe_cand c
                    SET final = CASE
                        WHEN c.final IS NULL OR ST_IsEmpty(c.final) THEN part.geom
                        ELSE ST_CollectionExtract(ST_MakeValid(ST_UnaryUnion(ST_Collect(c.final, part.geom))), 3)
                    END
                    WHERE c.ha_ctid = v_target;
                END LOOP;
            END IF;
            n_groups := n_groups + 1;
        EXCEPTION WHEN OTHERS THEN
            RAISE WARNING 'fringe group skipped (% pieces): %', array_length(grp.ctids, 1), SQLERRM;
            n_kept := n_kept + 1;
        END;
    END LOOP;

    -- Grass: touching pieces with the same strip share one ribbon along the
    -- merged centerline. It is cut at the inner edge of the drawn group and
    -- then split between the pieces, so it runs through every join.
    UPDATE _fringe_cand c
    SET grass_cid = k.cid
    FROM (
        SELECT ha_ctid,
               ST_ClusterDBSCAN(geom, p_touch * v_scale, 1)
                   OVER (PARTITION BY layer, grass_w, grass_peak) AS cid
        FROM _fringe_cand
        WHERE has_grass
    ) k
    WHERE c.ha_ctid = k.ha_ctid;

    FOR grp IN
        SELECT
            layer,
            grass_w,
            grass_peak,
            grass_cid,
            array_agg(ha_ctid) AS ctids,
            array_agg(DISTINCT area_highway) AS kinds,
            min(seed) AS seed,
            ST_UnaryUnion(ST_Collect(geom ORDER BY ST_AsEWKB(geom))) AS merged,
            ST_UnaryUnion(ST_Collect(coalesce(final, geom) ORDER BY ST_AsEWKB(geom))) AS drawn
        FROM _fringe_cand
        WHERE grass_cid IS NOT NULL
        GROUP BY layer, grass_w, grass_peak, grass_cid
    LOOP
        BEGIN
            SELECT ST_LineMerge(ST_CollectionExtract(ST_Collect(
                ST_CollectionExtract(ST_Intersection(h.geom, grp.merged), 2)
                ORDER BY h.segment_id
            ), 2))
            INTO v_lines
            FROM highway h
            WHERE h.highway = ANY (grp.kinds)
              AND h.layer IS NOT DISTINCT FROM grp.layer
              AND h.geom && grp.merged
              AND ST_Intersects(h.geom, grp.merged);

            -- LineMerge joins centerlines through piece joins, so a trim at
            -- the ends of each merged line only hits real termini.
            v_ribbons := ARRAY[]::geometry[];
            IF v_lines IS NOT NULL AND NOT ST_IsEmpty(v_lines) THEN
                FOR part IN SELECT d.geom FROM ST_Dump(v_lines) AS d LOOP
                    CONTINUE WHEN ST_GeometryType(part.geom) <> 'ST_LineString';
                    v_len := ST_Length(part.geom);
                    v_cut := LEAST(p_trim * v_scale, v_len * 0.30);
                    CONTINUE WHEN v_len - 2.0 * v_cut < p_min_line * v_scale;
                    v_line := ST_LineSubstring(part.geom, v_cut / v_len, 1.0 - v_cut / v_len);
                    v_ribbon := pg_temp.fringe_ribbon(
                        v_line, grp.grass_w / 2.0, grp.grass_peak, grp.seed, p_sample, v_scale
                    );
                    IF v_ribbon IS NOT NULL THEN
                        v_ribbons := array_append(v_ribbons, v_ribbon);
                    END IF;
                END LOOP;
            END IF;
            CONTINUE WHEN coalesce(array_length(v_ribbons, 1), 0) = 0;

            v_inner := ST_Buffer(grp.drawn, -0.08 * v_scale, 'join=mitre mitre_limit=2');
            CONTINUE WHEN v_inner IS NULL OR ST_IsEmpty(v_inner);
            v_grass := ST_CollectionExtract(ST_MakeValid(ST_Intersection(
                ST_UnaryUnion(ST_Collect(v_ribbons)),
                v_inner
            )), 3);
            CONTINUE WHEN v_grass IS NULL OR ST_IsEmpty(v_grass);

            FOR mem IN
                SELECT c.ha_ctid, coalesce(c.final, c.geom) AS own
                FROM _fringe_cand c
                WHERE c.ha_ctid = ANY (grp.ctids)
            LOOP
                v_own := ST_CollectionExtract(ST_MakeValid(ST_Intersection(v_grass, mem.own)), 3);
                CONTINUE WHEN v_own IS NULL OR ST_IsEmpty(v_own) OR ST_Area(v_own) <= 0;
                v_diff := ST_CollectionExtract(ST_MakeValid(ST_Difference(mem.own, v_own)), 3);
                CONTINUE WHEN v_diff IS NULL OR ST_IsEmpty(v_diff)
                    OR ST_Area(v_diff) < ST_Area(mem.own) * 0.4;
                UPDATE _fringe_cand SET final = v_diff WHERE ha_ctid = mem.ha_ctid;
                INSERT INTO _fringe_ins (ha_ctid, surface, geom)
                SELECT mem.ha_ctid, 'grass', d.geom
                FROM ST_Dump(v_own) AS d
                WHERE ST_Area(d.geom) > 0.01 * v_scale * v_scale;
                n_grass := n_grass + 1;
            END LOOP;
        EXCEPTION WHEN OTHERS THEN
            RAISE WARNING 'fringe grass skipped (% pieces): %', array_length(grp.ctids, 1), SQLERRM;
        END;
    END LOOP;

    -- The largest part replaces the row; further parts become copies of it.
    INSERT INTO _fringe_del (ha_ctid)
    SELECT ha_ctid
    FROM _fringe_cand
    WHERE final IS NOT NULL
      AND (ST_IsEmpty(final) OR ST_Area(final) <= 0.01 * v_scale * v_scale);

    WITH parts AS (
        SELECT
            c.ha_ctid,
            c.geom AS old_geom,
            d.geom,
            row_number() OVER (PARTITION BY c.ha_ctid ORDER BY ST_Area(d.geom) DESC) AS rn
        FROM _fringe_cand c
        CROSS JOIN LATERAL ST_Dump(c.final) AS d
        WHERE c.final IS NOT NULL
          AND NOT ST_IsEmpty(c.final)
          AND ST_Area(c.final) > 0.01 * v_scale * v_scale
          AND ST_Area(d.geom) > 0.01 * v_scale * v_scale
    ), upd AS (
        INSERT INTO _fringe_upd (ha_ctid, geom)
        SELECT ha_ctid, geom
        FROM parts
        -- binary compare: ST_Equals throws a TopologyException on slightly invalid input
        WHERE rn = 1 AND ST_AsEWKB(geom) IS DISTINCT FROM ST_AsEWKB(old_geom)
    )
    INSERT INTO _fringe_ins (ha_ctid, surface, geom)
    SELECT ha_ctid, NULL, geom
    FROM parts
    WHERE rn > 1;

    RAISE NOTICE 'fringe: % groups waved, % parts left unchanged, % pieces with grass',
        n_groups, n_kept, n_grass;
END;
$$;

SELECT pg_temp.fringe_run(
    :fringe_sample_m,
    :fringe_touch_m,
    :fringe_taper_m,
    :fringe_clamp_of_width,
    :fringe_grass_end_trim_m,
    :fringe_grass_min_m,
    :fringe_peak_informal_m,
    :fringe_peak_grade2_m,
    :fringe_peak_grade3_m,
    :fringe_peak_grade4_m,
    :fringe_peak_grade5_m,
    :fringe_peak_concrete_lanes_m,
    :fringe_peak_ground_m,
    :fringe_inset_m,
    :fringe_inset_min_width_m,
    :fringe_grass_grade3_m,
    :fringe_grass_concrete_lanes_m,
    :fringe_grass_grade4_m
);

-- Copies first: they are read by the old ctid, which the UPDATE would move.
INSERT INTO highway_area (
    osm_type, osm_id, source, "area:highway", surface, "surface:colour",
    "sett:length", type, class, role, subclass, construction, street_class,
    markings, direction, temporary, symbol, tunnel, hierarchy, layer, informal, geom
)
SELECT
    ha.osm_type, ha.osm_id, ha.source, ha."area:highway", coalesce(i.surface, ha.surface),
    ha."surface:colour", ha."sett:length", ha.type, ha.class, ha.role, ha.subclass,
    ha.construction, ha.street_class, ha.markings, ha.direction, ha.temporary,
    ha.symbol, ha.tunnel, ha.hierarchy, ha.layer, ha.informal, i.geom
FROM _fringe_ins i
JOIN highway_area ha ON ha.ctid = i.ha_ctid;

UPDATE highway_area ha
SET geom = u.geom
FROM _fringe_upd u
WHERE ha.ctid = u.ha_ctid;

DELETE FROM highway_area ha
USING _fringe_del d
WHERE ha.ctid = d.ha_ctid;

DROP TABLE IF EXISTS _fringe_cand;
DROP TABLE IF EXISTS _fringe_upd;
DROP TABLE IF EXISTS _fringe_ins;
DROP TABLE IF EXISTS _fringe_del;
DROP TABLE IF EXISTS _fringe_memb;
DROP TABLE IF EXISTS _fringe_others;
DROP TABLE IF EXISTS _fringe_sub;

ANALYZE highway_area;
