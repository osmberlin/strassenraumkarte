----------------------------------------------------------------------
-- helper/line_offset.sql
--
-- Reusable line offset function based on per-vertex shifting along the
-- local normal vector (robust alternative to ST_OffsetCurve).
--
-- base_offset / transition are ground metres; metres() converts to CRS
-- map units (Web Mercator scale under EPSG:3857). Callers must pass
-- ground metres — do not wrap arguments with metres() again.
--
-- Tangent per vertex: first/last segment direction at the ends, otherwise
-- the bisector of the adjacent unit segments (falls back to the next
-- segment on a 180° turn). Zero-length segments (repeated vertices) are
-- skipped when looking for the adjacent segments; a line of total length 0
-- returns NULL. Normal = tangent rotated clockwise, so a
-- positive offset shifts to the right of the line direction.
-- The transition is applied linearly along the line: vertex position =
-- cumulative length / total length.
--
-- Implemented as one pass over coordinate arrays: the former per-vertex
-- SQL CTE with ST_LineLocatePoint cost ~10x more per call and returned
-- wrong positions on closed rings and self-touching lines.
----------------------------------------------------------------------

\i 'processing/sql/helper/metres.sql'

----------------------------------------------------------------------
-- Offset with optional pinned start and/or end vertex (offset 0), so
-- topology at junctions can be preserved.
----------------------------------------------------------------------

CREATE OR REPLACE FUNCTION line_offset_pin_ends(
    geom geometry(LineString),
    base_offset double precision,
    transition double precision DEFAULT 0.0,
    pin_start boolean DEFAULT false,
    pin_end boolean DEFAULT false
)
RETURNS geometry(LineString)
LANGUAGE plpgsql
STABLE
PARALLEL SAFE
AS $$
DECLARE
    xs double precision[];
    ys double precision[];
    cum double precision[];
    pts geometry[];
    n integer;
    i integer;
    total double precision;
    bo double precision;
    tr double precision;
    dx double precision;
    dy double precision;
    l double precision;
    u1x double precision;
    u1y double precision;
    u2x double precision;
    u2y double precision;
    tx double precision;
    ty double precision;
    d double precision;
    sx double precision[];
    sy double precision[];
    sp integer;
    sn integer;
BEGIN
    IF geom IS NULL THEN
        RETURN NULL;
    END IF;
    n := ST_NPoints(geom);
    IF n < 2 THEN
        RETURN NULL;
    END IF;

    SELECT
        array_agg(ST_X(dp.geom) ORDER BY dp.path[1]),
        array_agg(ST_Y(dp.geom) ORDER BY dp.path[1])
    INTO xs, ys
    FROM ST_DumpPoints(geom) dp;

    bo := metres(base_offset);
    tr := metres(transition);

    -- unit vector per segment; NULL for zero-length segments (repeated
    -- vertices), which take the direction of the nearest non-degenerate
    -- segment instead (a division by zero would abort the pipeline)
    cum := array_fill(0.0::double precision, ARRAY[n]);
    sx := array_fill(NULL::double precision, ARRAY[n - 1]);
    sy := array_fill(NULL::double precision, ARRAY[n - 1]);
    FOR i IN 1 .. n - 1 LOOP
        dx := xs[i + 1] - xs[i];
        dy := ys[i + 1] - ys[i];
        l := sqrt(dx * dx + dy * dy);
        cum[i + 1] := cum[i]
            + sqrt((xs[i + 1] - xs[i]) ^ 2 + (ys[i + 1] - ys[i]) ^ 2);
        IF l > 0 THEN
            sx[i] := dx / l;
            sy[i] := dy / l;
        END IF;
    END LOOP;
    total := cum[n];
    IF total = 0 THEN
        RETURN NULL;
    END IF;

    pts := array_fill(NULL::geometry, ARRAY[n]);
    FOR i IN 1 .. n LOOP
        -- previous segment (ending at vertex i) / next segment (starting at i)
        sp := i - 1;
        WHILE sp >= 1 AND sx[sp] IS NULL LOOP
            sp := sp - 1;
        END LOOP;
        sn := i;
        WHILE sn <= n - 1 AND sx[sn] IS NULL LOOP
            sn := sn + 1;
        END LOOP;
        IF sp < 1 THEN
            tx := sx[sn];
            ty := sy[sn];
        ELSIF sn > n - 1 THEN
            tx := sx[sp];
            ty := sy[sp];
        ELSE
            u1x := sx[sp];
            u1y := sy[sp];
            u2x := sx[sn];
            u2y := sy[sn];
            dx := u1x + u2x;
            dy := u1y + u2y;
            l := sqrt(dx * dx + dy * dy);
            IF l < 1e-12 THEN
                tx := u2x;
                ty := u2y;
            ELSE
                tx := dx / l;
                ty := dy / l;
            END IF;
        END IF;

        IF (pin_start AND i = 1) OR (pin_end AND i = n) THEN
            d := 0.0;
        ELSIF total > 0 THEN
            d := bo + (cum[i] / total) * tr;
        ELSE
            d := bo;
        END IF;

        -- normal = (ty, -tx)
        pts[i] := ST_MakePoint(xs[i] + d * ty, ys[i] - d * tx);
    END LOOP;

    RETURN ST_SetSRID(ST_MakeLine(pts), ST_SRID(geom))::geometry(LineString);
END;
$$;


----------------------------------------------------------------------
-- Offset of the whole line (no pinned ends).
----------------------------------------------------------------------

CREATE OR REPLACE FUNCTION line_offset(
    geom geometry(LineString),
    base_offset double precision,
    transition double precision DEFAULT 0.0
)
RETURNS geometry(LineString)
LANGUAGE sql
STABLE
PARALLEL SAFE
AS $$
    SELECT line_offset_pin_ends(geom, base_offset, transition, false, false);
$$;
