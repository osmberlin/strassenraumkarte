-- highway_area_path_centerline.sql — create highway_area polygons from path/service/track
-- centerlines (footway, cycleway, path, steps, service, track, …).
-- Depends on: highway_transformed, highway_area (after highway_area_merge.sql).
--
-- Roads/motorways keep the existing centerline + junction pipeline. This script
-- handles type IN ('path','service','track'):
--   1) clip against explicit OSM area:highway; a cycleway (or segregated way)
--      is not clipped by a footway/pedestrian/path area: its area overlaps
--      the mapped one and is drawn on top (hierarchy)
--   2) split into runs: at every vertex shared with another path line, and where a
--      segment azimuth deviates more than area_bend_split_deg from the run start
--   2c) segregated=yes path/footway/cycleway/bridleway: two offset axes (cycleway
--      on the left in right-hand traffic, footway on the right). Each axis is
--      shifted by its own half width, so the areas meet on the OSM line. A way
--      that joins from one side is snapped onto that half only. A single-mode
--      continuation is docked onto its half; any other way that continues in
--      line is trimmed against both halves. subclass = segregated.
--   2d) a docked continuation and its half share one endpoint, so they meet as
--      any other degree-2 pair: round caps overlap and are cut back to the
--      straight edge between the two outline intersections. No fork polygon.
--   3) nodes = run ends grouped by exact coordinate (layer-independent), degree.
--      A free end is not extended on an entrance or barrier node, nor where the
--      only other ways are tunnels (building_passage does not count as a tunnel).
--   4) arm polygon per run: flat buffer, free ends extended (except entrances,
--      barriers and tunnel mouths), connected ends get a circle
--   5) corners per node from outline intersections of neighbouring arms
--   6) arms are cut at the straight edge between their two corners
--   7) degree >= 3: junction polygon from the corners, role=junction.
--      An informal=yes way joining non-informal ways does not create a junction
--      and does not cut them; it is trimmed at their outline instead.
--   8) output polygons with attributes
--   9) difference against existing highway_area of the same layer (cycleway
--      pieces not against footway/pedestrian/path areas) and against
--      building outlines (not building=roof, not building parts), then insert;
--      building_passage is not clipped against buildings; other paths are not
--      clipped against outlines that already host a building_passage (so a
--      diagonal exit keeps its remnant under that building for the overlay),
--      nor against outlines that the source centreline properly intersects and
--      shares at least one vertex with (way through a building)
--
-- Topology is resolved by grouping on coordinates and joining on node ids; spatial
-- joins (GiST) are only used for the area clip, free-end test, road difference
-- and the building clip.

\i 'processing/sql/helper/metres.sql'
\i 'processing/sql/params/params.sql'
\i 'processing/sql/helper/geos_safe.sql'

DROP FUNCTION IF EXISTS _path_area_trim_cap(geometry, geometry, geometry, double precision);
DROP FUNCTION IF EXISTS _path_area_trim_cap(geometry, geometry, geometry);
DROP FUNCTION IF EXISTS _path_mean_azimuth(geometry);
DROP FUNCTION IF EXISTS _path_keep_line_side(geometry, geometry, geometry);
DROP FUNCTION IF EXISTS _path_corner_ok(geometry, geometry, double precision, geometry, double precision, geometry, double precision, geometry[], integer, integer, double precision);
DROP FUNCTION IF EXISTS _path_runs(geometry, integer[], double precision);
DROP FUNCTION IF EXISTS _path_shift(geometry, double precision);
DROP FUNCTION IF EXISTS _path_corner_ok(geometry, geometry, double precision, geometry, double precision, geometry, double precision, geometry[], double precision[], geometry[], integer, integer, double precision);
DROP FUNCTION IF EXISTS _path_node_corners(geometry, double precision[], double precision[], geometry[], geometry[], double precision[], double precision, double precision, double precision);
DROP FUNCTION IF EXISTS _path_cutter(geometry, double precision, double precision, geometry, geometry);
DROP FUNCTION IF EXISTS _path_safe_difference(geometry, geometry);
DROP FUNCTION IF EXISTS _path_on_line(geometry, geometry);
DROP FUNCTION IF EXISTS _path_set_end(geometry, text, geometry);
DROP FUNCTION IF EXISTS _path_lead_in(geometry, text, geometry, double precision);
DROP FUNCTION IF EXISTS _path_gore_ring(geometry, geometry);
DROP FUNCTION IF EXISTS _path_leg(geometry, text, geometry);


-- Runs of one line part. A new run starts at an anchor vertex (shared with another
-- line) or when a segment azimuth deviates more than max_dev from the run's first
-- segment. direction = middle of the azimuth span, measured relative to the first
-- segment so that the 0°/360° wrap is handled.
CREATE FUNCTION _path_runs(line geometry, anchors integer[], max_dev double precision)
RETURNS TABLE (run_no integer, geom geometry, direction double precision)
LANGUAGE plpgsql
IMMUTABLE
PARALLEL SAFE
AS $$
DECLARE
    pts geometry[];
    xs double precision[];
    ys double precision[];
    n integer;
    i integer;
    s integer := 1;
    az double precision;
    az0 double precision;
    dv double precision;
    dmin double precision := 0;
    dmax double precision := 0;
BEGIN
    SELECT
        array_agg(d.geom ORDER BY d.path[1]),
        array_agg(ST_X(d.geom) ORDER BY d.path[1]),
        array_agg(ST_Y(d.geom) ORDER BY d.path[1])
    INTO pts, xs, ys
    FROM ST_DumpPoints(line) d;

    n := cardinality(pts);
    IF n IS NULL OR n < 2 THEN
        RETURN;
    END IF;
    run_no := 0;

    FOR i IN 1 .. n - 1 LOOP
        az := DEGREES(ATAN2(xs[i + 1] - xs[i], ys[i + 1] - ys[i]));
        IF az < 0 THEN
            az := az + 360.0;
        END IF;

        IF i = s THEN
            az0 := az;
            dmin := 0;
            dmax := 0;
        ELSE
            dv := az - az0 + 540.0;
            dv := dv - 360.0 * FLOOR(dv / 360.0) - 180.0;
            IF i = ANY(anchors) OR ABS(dv) > max_dev THEN
                run_no := run_no + 1;
                geom := ST_MakeLine(pts[s:i]);
                direction := az0 + (dmin + dmax) / 2.0;
                direction := direction - 360.0 * FLOOR(direction / 360.0);
                direction := ROUND(direction);
                RETURN NEXT;
                s := i;
                az0 := az;
                dmin := 0;
                dmax := 0;
            ELSE
                dmin := LEAST(dmin, dv);
                dmax := GREATEST(dmax, dv);
            END IF;
        END IF;
    END LOOP;

    run_no := run_no + 1;
    geom := ST_MakeLine(pts[s:n]);
    direction := az0 + (dmin + dmax) / 2.0;
    direction := direction - 360.0 * FLOOR(direction / 360.0);
    direction := ROUND(direction);
    RETURN NEXT;
END;
$$;

-- Parallel shift (positive = left), keeping the line direction.
-- PARALLEL UNSAFE: the EXCEPTION handler starts a subtransaction, which
-- PostgreSQL forbids while a query runs in parallel mode.
CREATE FUNCTION _path_shift(line geometry, dist double precision)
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

-- Candidate corner of the gap clockwise from arm i to arm j: must lie in the gap
-- and not inside any other arm of the node. The gap is tested against the (shifted)
-- arm axes: right of arm i and left of arm j (either of both for gaps > 180°).
-- Other arms only count in front of their node: the circle part behind it is cut
-- away anyway and must not block corners (wide arm next to narrow ones).
CREATE FUNCTION _path_corner_ok(
    cand geometry,
    node geometry,
    az_i double precision,
    c_i geometry,
    az_j double precision,
    c_j geometry,
    gap double precision,
    arms geometry[],
    azs double precision[],
    centers geometry[],
    i integer,
    j integer,
    tol double precision
)
RETURNS boolean
LANGUAGE plpgsql
IMMUTABLE
PARALLEL SAFE
AS $$
DECLARE
    right_i boolean;
    left_j boolean;
    o integer;
BEGIN
    IF cand IS NULL OR ST_IsEmpty(cand) OR ST_DWithin(cand, node, tol) THEN
        RETURN FALSE;
    END IF;
    right_i := SIN(az_i) * (ST_Y(cand) - ST_Y(c_i)) - COS(az_i) * (ST_X(cand) - ST_X(c_i)) <= tol;
    left_j := SIN(az_j) * (ST_Y(cand) - ST_Y(c_j)) - COS(az_j) * (ST_X(cand) - ST_X(c_j)) >= -tol;
    IF gap <= PI() AND NOT (right_i AND left_j) THEN
        RETURN FALSE;
    END IF;
    IF gap > PI() AND NOT (right_i OR left_j) THEN
        RETURN FALSE;
    END IF;
    FOR o IN 1 .. cardinality(arms) LOOP
        IF o <> i AND o <> j
           AND SIN(azs[o]) * (ST_X(cand) - ST_X(centers[o]))
               + COS(azs[o]) * (ST_Y(cand) - ST_Y(centers[o])) > 0
           AND ST_Contains(arms[o], cand)
           AND NOT ST_DWithin(ST_Boundary(arms[o]), cand, tol) THEN
            RETURN FALSE;
        END IF;
    END LOOP;
    RETURN TRUE;
END;
$$;

-- Corners of one node. Arms are passed sorted by azimuth (radians, pointing away
-- from the node). Gap i lies clockwise between arm i and arm i+1.
-- Returns per arm the corner on its counter-clockwise side (p_prev) and on its
-- clockwise side (p_next); for degree >= 3 the first row carries the junction polygon.
-- PARALLEL UNSAFE: the EXCEPTION handlers start subtransactions.
CREATE FUNCTION _path_node_corners(
    node geometry,
    azs double precision[],
    rs double precision[],
    centers geometry[],
    arms geometry[],
    lens double precision[],
    straight_rad double precision,
    max_dist_factor double precision,
    tol double precision
)
RETURNS TABLE (arm_idx integer, p_prev geometry, p_next geometry, junction geometry)
LANGUAGE plpgsql
IMMUTABLE
PARALLEL UNSAFE
AS $$
DECLARE
    n integer := cardinality(azs);
    srid integer := ST_SRID(node);
    nx double precision := ST_X(node);
    ny double precision := ST_Y(node);
    gap_c geometry[];
    prv geometry[];
    nxt geometry[];
    ring geometry[] := '{}';
    poly geometry;
    inter geometry;
    cand geometry;
    best geometry;
    g double precision;
    a double precision;
    rr double precision;
    i integer;
    j integer;
    k integer;
    uix double precision;
    uiy double precision;
    ujx double precision;
    ujy double precision;
    bix double precision;
    biy double precision;
    bjx double precision;
    bjy double precision;
    cr double precision;
    t double precision;
    s double precision;
    lim double precision;
    vx double precision;
    vy double precision;
    pr double precision;
    max_dist double precision;
BEGIN
    IF n IS NULL OR n < 2 THEN
        RETURN;
    END IF;
    gap_c := array_fill(NULL::geometry, ARRAY[n]);
    prv := array_fill(NULL::geometry, ARRAY[n]);
    nxt := array_fill(NULL::geometry, ARRAY[n]);

    FOR i IN 1 .. n LOOP
        j := i % n + 1;
        g := azs[j] - azs[i];
        IF j = 1 THEN
            g := g + 2.0 * PI();
        END IF;
        -- nearly straight gap at a junction: the arms on both sides keep their own
        -- (mirrored) corners, so a T becomes a rectangle instead of a triangle
        IF n >= 3 AND g >= PI() - straight_rad THEN
            CONTINUE;
        END IF;

        best := NULL;
        BEGIN
            inter := ST_Intersection(ST_Boundary(arms[i]), ST_Boundary(arms[j]));
        EXCEPTION WHEN OTHERS THEN
            inter := NULL;
        END;
        IF inter IS NOT NULL AND NOT ST_IsEmpty(inter) THEN
            -- shared outline pieces (common arc of equal circles) win over single
            -- points; their end points are just as far from the node
            FOR cand IN
                SELECT c.geom
                FROM (
                    SELECT ST_LineInterpolatePoint(dl.geom, 0.5) AS geom, 0 AS prio
                    FROM ST_Dump(ST_LineMerge(ST_CollectionExtract(inter, 2))) dl
                    WHERE ST_GeometryType(dl.geom) = 'ST_LineString'
                    UNION ALL
                    SELECT dp.geom, 1
                    FROM ST_Dump(ST_CollectionExtract(inter, 1)) dp
                ) c
                ORDER BY c.prio, ST_Distance(c.geom, node), ST_X(c.geom), ST_Y(c.geom)
            LOOP
                IF _path_corner_ok(cand, node, azs[i], centers[i], azs[j], centers[j], g, arms, azs, centers, i, j, tol) THEN
                    best := cand;
                    EXIT;
                END IF;
            END LOOP;
        END IF;

        -- gap >= 180° without outline intersection: smaller circle lies inside the
        -- larger one → point on the larger circle on the gap bisector
        IF best IS NULL AND g >= PI() - 1e-9 THEN
            a := azs[i] + g / 2.0;
            rr := GREATEST(rs[i], rs[j]);
            best := ST_SetSRID(ST_MakePoint(nx + rr * SIN(a), ny + rr * COS(a)), srid);
        END IF;

        -- corner beyond the end of a run (very acute angle): intersect the extended
        -- side lines (clockwise edge of arm i, counter-clockwise edge of arm j)
        IF best IS NULL AND g < PI() THEN
            uix := SIN(azs[i]);
            uiy := COS(azs[i]);
            ujx := SIN(azs[j]);
            ujy := COS(azs[j]);
            bix := ST_X(centers[i]) + rs[i] * uiy;
            biy := ST_Y(centers[i]) - rs[i] * uix;
            bjx := ST_X(centers[j]) - rs[j] * ujy;
            bjy := ST_Y(centers[j]) + rs[j] * ujx;
            cr := uix * ujy - uiy * ujx;
            IF ABS(cr) > 1e-9 THEN
                t := ((bjx - bix) * ujy - (bjy - biy) * ujx) / cr;
                s := ((bjx - bix) * uiy - (bjy - biy) * uix) / cr;
                lim := GREATEST(lens[i], lens[j]) + 2.0 * GREATEST(rs[i], rs[j]);
                IF t > 0 AND s > 0 AND t <= lim AND s <= lim THEN
                    cand := ST_SetSRID(ST_MakePoint(bix + t * uix, biy + t * uiy), srid);
                    IF _path_corner_ok(cand, node, azs[i], centers[i], azs[j], centers[j], g, arms, azs, centers, i, j, tol) THEN
                        best := cand;
                    END IF;
                END IF;
            END IF;
        END IF;

        gap_c[i] := best;
    END LOOP;

    FOR k IN 1 .. n LOOP
        prv[k] := gap_c[CASE WHEN k = 1 THEN n ELSE k - 1 END];
        nxt[k] := gap_c[k];
    END LOOP;

    IF n >= 3 THEN
        -- acute gaps: a corner farther than max_dist from the node is replaced by
        -- one edge point per arm at max_dist along its axis; beyond, the arms overlap
        SELECT max_dist_factor * 2.0 * MAX(x) INTO max_dist FROM unnest(rs) x;
        FOR i IN 1 .. n LOOP
            j := i % n + 1;
            IF gap_c[i] IS NOT NULL AND ST_Distance(gap_c[i], node) > max_dist THEN
                uix := SIN(azs[i]);
                uiy := COS(azs[i]);
                ujx := SIN(azs[j]);
                ujy := COS(azs[j]);
                nxt[i] := ST_SetSRID(
                    ST_MakePoint(
                        ST_X(centers[i]) + max_dist * uix + rs[i] * uiy,
                        ST_Y(centers[i]) + max_dist * uiy - rs[i] * uix
                    ),
                    srid
                );
                prv[j] := ST_SetSRID(
                    ST_MakePoint(
                        ST_X(centers[j]) + max_dist * ujx - rs[j] * ujy,
                        ST_Y(centers[j]) + max_dist * ujy + rs[j] * ujx
                    ),
                    srid
                );
                gap_c[i] := NULL;
            END IF;
        END LOOP;

        -- mirror the existing corner of an arm across its axis onto the missing side
        FOR k IN 1 .. n LOOP
            IF (prv[k] IS NULL) <> (nxt[k] IS NULL) THEN
                cand := COALESCE(prv[k], nxt[k]);
                uix := SIN(azs[k]);
                uiy := COS(azs[k]);
                vx := ST_X(cand) - ST_X(centers[k]);
                vy := ST_Y(cand) - ST_Y(centers[k]);
                pr := vx * uix + vy * uiy;
                cand := ST_SetSRID(
                    ST_MakePoint(
                        ST_X(centers[k]) + 2.0 * pr * uix - vx,
                        ST_Y(centers[k]) + 2.0 * pr * uiy - vy
                    ),
                    srid
                );
                IF prv[k] IS NULL THEN
                    prv[k] := cand;
                ELSE
                    nxt[k] := cand;
                END IF;
            ELSIF prv[k] IS NULL THEN
                -- no corner on either side (both gaps nearly straight): the arm's
                -- flat end at the node, so the junction still reaches the node
                uix := SIN(azs[k]);
                uiy := COS(azs[k]);
                prv[k] := ST_SetSRID(
                    ST_MakePoint(ST_X(centers[k]) - rs[k] * uiy, ST_Y(centers[k]) + rs[k] * uix),
                    srid
                );
                nxt[k] := ST_SetSRID(
                    ST_MakePoint(ST_X(centers[k]) + rs[k] * uiy, ST_Y(centers[k]) - rs[k] * uix),
                    srid
                );
            END IF;
        END LOOP;

        -- junction ring in gap order: shared corner, or the two arm corners ordered
        -- clockwise around the node (where the arms still overlap, e.g. capped acute
        -- gaps, the corner of arm j lies on the side of arm i and vice versa)
        FOR i IN 1 .. n LOOP
            j := i % n + 1;
            g := azs[j] - azs[i];
            IF j = 1 THEN
                g := g + 2.0 * PI();
            END IF;
            a := azs[i] + g / 2.0;
            FOR cand IN
                SELECT x.p
                FROM (VALUES
                    (gap_c[i]),
                    (CASE WHEN gap_c[i] IS NULL THEN nxt[i] END),
                    (CASE WHEN gap_c[i] IS NULL THEN prv[j] END)
                ) AS x(p)
                CROSS JOIN LATERAL (
                    SELECT ST_Azimuth(node, x.p) - a AS d
                ) y
                WHERE x.p IS NOT NULL
                ORDER BY y.d - 2.0 * PI() * ROUND(y.d / (2.0 * PI()))
            LOOP
                IF cardinality(ring) = 0
                   OR NOT ST_DWithin(ring[cardinality(ring)], cand, tol) THEN
                    ring := ring || cand;
                END IF;
            END LOOP;
        END LOOP;
        IF cardinality(ring) >= 2 AND ST_DWithin(ring[cardinality(ring)], ring[1], tol) THEN
            ring := ring[1:cardinality(ring) - 1];
        END IF;

        IF cardinality(ring) >= 3 THEN
            BEGIN
                poly := ST_MakePolygon(ST_MakeLine(ring || ring[1]));
                IF NOT ST_IsValid(poly) OR NOT ST_Intersects(poly, node) THEN
                    poly := ST_ConvexHull(ST_Collect(ring));
                END IF;
            EXCEPTION WHEN OTHERS THEN
                poly := ST_ConvexHull(ST_Collect(ring));
            END;
            IF poly IS NOT NULL AND ST_GeometryType(poly) <> 'ST_Polygon' THEN
                poly := NULL;
            END IF;
        END IF;
    END IF;

    FOR k IN 1 .. n LOOP
        arm_idx := k;
        p_prev := prv[k];
        p_next := nxt[k];
        junction := CASE WHEN k = 1 THEN poly END;
        RETURN NEXT;
    END LOOP;
END;
$$;

-- Area of an arm on the node side of the edge a–b: strip between the edge ends,
-- reaching back past the node circle. az points from the node into the arm.
CREATE FUNCTION _path_cutter(
    center geometry,
    az double precision,
    r double precision,
    a geometry,
    b geometry
)
RETURNS geometry
LANGUAGE plpgsql
IMMUTABLE
PARALLEL SAFE
AS $$
DECLARE
    srid integer := ST_SRID(center);
    ux double precision := SIN(az);
    uy double precision := COS(az);
    cx double precision := ST_X(center);
    cy double precision := ST_Y(center);
    wx double precision;
    wy double precision;
    wl double precision;
    ax double precision;
    ay double precision;
    qx double precision;
    qy double precision;
    l double precision;
BEGIN
    IF a IS NULL OR b IS NULL THEN
        RETURN NULL;
    END IF;
    wx := ST_X(b) - ST_X(a);
    wy := ST_Y(b) - ST_Y(a);
    wl := SQRT(wx * wx + wy * wy);
    IF wl < 1e-9 THEN
        RETURN NULL;
    END IF;
    wx := wx / wl;
    wy := wy / wl;
    -- edge almost parallel to the arm: no usable cut
    IF ABS(wx * uy - wy * ux) < 0.05 THEN
        RETURN NULL;
    END IF;
    ax := ST_X(a) - r * wx;
    ay := ST_Y(a) - r * wy;
    qx := ST_X(b) + r * wx;
    qy := ST_Y(b) + r * wy;
    l := GREATEST(
        (ST_X(a) - cx) * ux + (ST_Y(a) - cy) * uy,
        (ST_X(b) - cx) * ux + (ST_Y(b) - cy) * uy,
        0
    ) + 3.0 * r;
    RETURN ST_MakePolygon(
        ST_MakeLine(ARRAY[
            ST_SetSRID(ST_MakePoint(ax, ay), srid),
            ST_SetSRID(ST_MakePoint(qx, qy), srid),
            ST_SetSRID(ST_MakePoint(qx - l * ux, qy - l * uy), srid),
            ST_SetSRID(ST_MakePoint(ax - l * ux, ay - l * uy), srid),
            ST_SetSRID(ST_MakePoint(ax, ay), srid)
        ])
    );
END;
$$;

-- Difference that keeps the input on GEOS errors.
-- PARALLEL UNSAFE: the EXCEPTION handlers start subtransactions.
CREATE FUNCTION _path_safe_difference(a geometry, b geometry)
RETURNS geometry
LANGUAGE plpgsql
IMMUTABLE
PARALLEL UNSAFE
AS $$
BEGIN
    IF a IS NULL OR b IS NULL OR ST_IsEmpty(b) THEN
        RETURN a;
    END IF;
    RETURN ST_Difference(a, b);
EXCEPTION WHEN OTHERS THEN
    BEGIN
        RETURN ST_Difference(ST_MakeValid(a), ST_MakeValid(b));
    EXCEPTION WHEN OTHERS THEN
        RETURN a;
    END;
END;
$$;

-- TRUE if polygon a and line b share a 1-dimensional part. Difference output can
-- contain near-degenerate line parts (nm-length segments) on which GEOS relate
-- fails with a TopologyException; then retry snapped to a 1 mm grid.
-- PARALLEL UNSAFE: the EXCEPTION handlers start subtransactions.
CREATE FUNCTION _path_on_line(a geometry, b geometry)
RETURNS boolean
LANGUAGE plpgsql
IMMUTABLE
PARALLEL UNSAFE
AS $$
BEGIN
    IF a IS NULL OR b IS NULL OR ST_IsEmpty(a) OR ST_IsEmpty(b) THEN
        RETURN FALSE;
    END IF;
    RETURN ST_Relate(a, b, '1********');
EXCEPTION WHEN OTHERS THEN
    BEGIN
        RETURN ST_Relate(ST_ReducePrecision(a, 0.001), ST_ReducePrecision(b, 0.001), '1********');
    EXCEPTION WHEN OTHERS THEN
        RETURN FALSE;
    END;
END;
$$;


-- Set one endpoint of a linestring. which 's' = start, anything else = end.
-- pt NULL leaves the line unchanged.
CREATE FUNCTION _path_set_end(line geometry, which text, pt geometry)
RETURNS geometry
LANGUAGE plpgsql
IMMUTABLE
PARALLEL SAFE
AS $$
BEGIN
    IF line IS NULL OR pt IS NULL OR ST_IsEmpty(line) OR ST_NPoints(line) < 2 THEN
        RETURN line;
    END IF;
    IF which = 's' THEN
        RETURN ST_SetPoint(line, 0, pt);
    END IF;
    RETURN ST_SetPoint(line, ST_NPoints(line) - 1, pt);
END;
$$;


-- Move one endpoint onto pt, but keep the line from `dist` onward, so the
-- offset is absorbed by a new short segment instead of the whole first one.
-- Shorter lines fall back to _path_set_end. pt NULL leaves the line unchanged.
CREATE FUNCTION _path_lead_in(line geometry, which text, pt geometry, dist double precision)
RETURNS geometry
LANGUAGE plpgsql
IMMUTABLE
PARALLEL SAFE
AS $$
DECLARE
    len double precision;
    frac double precision;
    kept geometry;
    outg geometry;
BEGIN
    IF line IS NULL OR pt IS NULL OR ST_IsEmpty(line) OR ST_NPoints(line) < 2
       OR dist IS NULL OR dist <= 0 THEN
        RETURN _path_set_end(line, which, pt);
    END IF;
    len := ST_Length(line);
    IF len IS NULL OR len <= dist THEN
        RETURN _path_set_end(line, which, pt);
    END IF;
    frac := dist / len;
    IF which = 's' THEN
        kept := ST_LineSubstring(line, frac, 1.0);
        outg := ST_AddPoint(kept, pt, 0);
    ELSE
        kept := ST_LineSubstring(line, 0.0, 1.0 - frac);
        outg := ST_AddPoint(kept, pt);
    END IF;
    IF outg IS NULL OR ST_IsEmpty(outg) OR ST_NPoints(outg) < 2
       OR ST_GeometryType(outg) <> 'ST_LineString' THEN
        RETURN _path_set_end(line, which, pt);
    END IF;
    RETURN outg;
END;
$$;


-- metres() once instead of per row. cycle_sign +1: cycleway on the left
-- (right-hand traffic); -1 swaps the sides.
DROP TABLE IF EXISTS _path_k;
CREATE TABLE _path_k AS
SELECT
    metres(1.0) AS mf,
    metres(0.01) AS tol,
    metres(0.5) AS min_len,
    CASE WHEN d.driving_side = 'left' THEN -1.0 ELSE 1.0 END AS cycle_sign
FROM (
    SELECT driving_side
    FROM public._processing_crs
    UNION ALL
    SELECT 'right'::text
    WHERE NOT EXISTS (SELECT 1 FROM public._processing_crs)
) d
LIMIT 1;

-- Side tags survive a SQL-only rerun as an empty table when the import
-- predates highway_path_tags. osm2pgsql creates the real table.
CREATE TABLE IF NOT EXISTS highway_path_tags (
    osm_type text,
    osm_id bigint,
    segregated text,
    foot text,
    bicycle text,
    footway text,
    "cycleway:width" real,
    "footway:width" real,
    "cycleway:surface" text,
    "footway:surface" text
);
CREATE INDEX IF NOT EXISTS highway_path_tags_osm_idx
    ON highway_path_tags (osm_type, osm_id);


-- 1) clip path/service centerlines where explicit OSM area:highway exists
DROP TABLE IF EXISTS _path_raw;
CREATE TABLE _path_raw AS
SELECT
    -- stable ids: run, arm and junction tie-breaks below rely on them
    row_number() OVER (ORDER BY c.osm_type, c.osm_id, ST_AsEWKB(c.geom)) AS raw_id,
    c.*
FROM (
    SELECT
        ht.osm_type,
        ht.osm_id,
        CASE
            WHEN ht.highway = 'construction'
                 AND ht.construction IS NOT NULL
                 AND ht.construction <> ''
                THEN ht.construction
            ELSE ht.highway
        END AS highway,
        ht.type,
        CASE
            WHEN ht.class IS NOT NULL AND ht.class <> '' THEN ht.class
            WHEN ht.is_sidepath = 'yes' THEN 'sidewalk'
            ELSE NULL
        END AS class,
        CASE
            WHEN ht.highway = 'construction'
                 AND ht.construction IS NOT NULL
                 AND ht.construction <> ''
                THEN ht.construction
            ELSE NULL
        END AS construction,
        ht.surface,
        ht.tunnel,
        ht.hierarchy,
        ht.layer,
        ht."sett:length",
        ht.informal,
        tg.foot,
        tg.bicycle,
        tg.footway,
        CASE
            WHEN seg.is_seg THEN w.cycle_width + w.foot_width
            ELSE COALESCE(ht.width, 2.0)
        END AS width,
        COALESCE(ht.placement_offset, 0.0) AS placement_offset,
        ST_RemoveRepeatedPoints((ST_Dump(
            CASE
                WHEN intersecting_areas.geom IS NULL THEN ht.geom
                ELSE ST_Difference(ht.geom, intersecting_areas.geom)
            END
        )).geom) AS geom,
        seg.is_seg AS segregated,
        w.cycle_width,
        w.foot_width,
        CASE
            WHEN NOT seg.is_seg THEN NULL
            WHEN ht.class = 'crossing' THEN 'crossing'
            ELSE NULL
        END AS cycle_class,
        CASE
            WHEN NOT seg.is_seg THEN NULL
            WHEN tg.footway = 'sidewalk'
                 OR ht.is_sidepath = 'yes'
                 OR ht.class = 'sidewalk' THEN 'sidewalk'
            WHEN ht.class IN ('crossing', 'link') THEN ht.class
            ELSE NULL
        END AS foot_class,
        CASE
            WHEN seg.is_seg THEN COALESCE(tg."cycleway:surface", ht.surface)
            ELSE NULL
        END AS cycle_surface,
        CASE
            WHEN seg.is_seg THEN COALESCE(tg."footway:surface", ht.surface)
            ELSE NULL
        END AS foot_surface,
        NULL::text AS subclass
    FROM highway_transformed ht
    LEFT JOIN highway_path_tags tg
        ON tg.osm_type = ht.osm_type
       AND tg.osm_id = ht.osm_id
    LEFT JOIN highway hw
        ON hw.segment_id = ht.segment_id
    CROSS JOIN LATERAL (
        SELECT CASE
            WHEN ht.highway = 'construction'
                 AND ht.construction IS NOT NULL
                 AND ht.construction <> ''
                THEN ht.construction
            ELSE ht.highway
        END AS highway
    ) eff
    CROSS JOIN LATERAL (
        SELECT COALESCE(
            tg.segregated = 'yes'
            AND eff.highway IN ('path', 'footway', 'cycleway', 'bridleway')
            AND tg.foot IS DISTINCT FROM 'no'
            AND tg.bicycle IS DISTINCT FROM 'no'
            AND tg.bicycle IS DISTINCT FROM 'dismount',
            FALSE
        ) AS is_seg
    ) seg
    CROSS JOIN LATERAL (
        SELECT
            CASE
                WHEN NOT seg.is_seg THEN NULL
                WHEN tg."cycleway:width" > 0 AND tg."footway:width" > 0
                    THEN tg."cycleway:width"
                WHEN tg."cycleway:width" > 0
                     AND hw.width_mapped > tg."cycleway:width"
                    THEN tg."cycleway:width"
                WHEN tg."footway:width" > 0
                     AND hw.width_mapped > tg."footway:width"
                    THEN hw.width_mapped - tg."footway:width"
                WHEN tg."cycleway:width" > 0
                    THEN tg."cycleway:width"
                WHEN tg."footway:width" > 0
                    THEN :'path_area_segregated_cycle_width_default'::double precision
                WHEN hw.width_mapped > 0
                    THEN hw.width_mapped * :'path_area_segregated_cycle_share'::double precision
                ELSE :'path_area_segregated_width_default'::double precision
                     * :'path_area_segregated_cycle_share'::double precision
            END AS cycle_width,
            CASE
                WHEN NOT seg.is_seg THEN NULL
                WHEN tg."cycleway:width" > 0 AND tg."footway:width" > 0
                    THEN tg."footway:width"
                WHEN tg."cycleway:width" > 0
                     AND hw.width_mapped > tg."cycleway:width"
                    THEN hw.width_mapped - tg."cycleway:width"
                WHEN tg."footway:width" > 0
                     AND hw.width_mapped > tg."footway:width"
                    THEN tg."footway:width"
                WHEN tg."cycleway:width" > 0
                    THEN :'path_area_segregated_foot_width_default'::double precision
                WHEN tg."footway:width" > 0
                    THEN tg."footway:width"
                WHEN hw.width_mapped > 0
                    THEN hw.width_mapped * :'path_area_segregated_foot_share'::double precision
                ELSE :'path_area_segregated_width_default'::double precision
                     * :'path_area_segregated_foot_share'::double precision
            END AS foot_width
    ) w
    LEFT JOIN LATERAL (
        SELECT ST_Union(ha.geom ORDER BY ST_AsEWKB(ha.geom)) AS geom
        FROM highway_area ha
        WHERE ha.source = 'osm_feature'
          AND ha.geom && ht.geom
          AND ST_Intersects(ht.geom, ha.geom)
          AND ht.layer IS NOT DISTINCT FROM ha.layer
          -- a cycleway (or a segregated way with a cycle half) is not swallowed
          -- by a footway area: it is drawn on top of it (see step 9)
          AND NOT (
              (eff.highway = 'cycleway' OR seg.is_seg)
              AND ha."area:highway" IN ('footway', 'pedestrian', 'path')
          )
    ) intersecting_areas ON TRUE
    WHERE ht.type IN ('path', 'service', 'track')
      AND (ht.tunnel IS NULL OR ht.tunnel IN ('no', 'none', 'building_passage'))
      AND ht.geom IS NOT NULL
      AND NOT ST_IsEmpty(ht.geom)
) c;

DELETE FROM _path_raw r
USING _path_k k
WHERE r.geom IS NULL
   OR ST_IsEmpty(r.geom)
   OR ST_GeometryType(r.geom) <> 'ST_LineString'
   OR ST_NPoints(r.geom) < 2
   OR ST_Length(r.geom) < k.min_len
   OR r.width <= 0;

ALTER TABLE _path_raw ADD PRIMARY KEY (raw_id);
ANALYZE _path_raw;


-- 2a) anchor vertices: shared by more than one line part, or visited twice by the
--     same part. Exact coordinate grouping, layer-independent, no spatial join.
DROP TABLE IF EXISTS _path_vtx;
CREATE TABLE _path_vtx AS
SELECT
    r.raw_id,
    d.path[1] AS idx,
    ST_NPoints(r.geom) AS n,
    ST_X(d.geom) AS x,
    ST_Y(d.geom) AS y
FROM _path_raw r
CROSS JOIN LATERAL ST_DumpPoints(r.geom) d;

DROP TABLE IF EXISTS _path_anchor;
CREATE TABLE _path_anchor AS
WITH shared AS (
    SELECT x, y
    FROM _path_vtx
    GROUP BY x, y
    HAVING COUNT(DISTINCT raw_id) > 1
        OR COUNT(*) > COUNT(DISTINCT raw_id)
)
SELECT
    v.raw_id,
    array_agg(v.idx ORDER BY v.idx) AS idxs
FROM _path_vtx v
INNER JOIN shared s
    ON s.x = v.x AND s.y = v.y
WHERE v.idx > 1
  AND v.idx < v.n
GROUP BY v.raw_id;

ALTER TABLE _path_anchor ADD PRIMARY KEY (raw_id);
DROP TABLE IF EXISTS _path_vtx;


-- 2b) runs between anchors, split where the azimuth leaves ±area_bend_split_deg
DROP TABLE IF EXISTS _path_run;
CREATE TABLE _path_run AS
SELECT
    row_number() OVER (ORDER BY r.raw_id, f.run_no) AS run_id,
    r.raw_id,
    r.layer,
    r.width,
    r.placement_offset,
    f.direction,
    ST_Length(f.geom) AS len,
    f.geom
FROM _path_raw r
LEFT JOIN _path_anchor a
    ON a.raw_id = r.raw_id
CROSS JOIN LATERAL _path_runs(
    r.geom,
    COALESCE(a.idxs, '{}'::integer[]),
    :'area_bend_split_deg'::double precision
) f;

ALTER TABLE _path_run ADD PRIMARY KEY (run_id);
ANALYZE _path_run;


-- 2c) segregated ways become two axes before nodes are grouped.
-- Right-hand traffic (cycle_sign +1): each axis moves outward by its own half
-- width (cycleway left by cycle_width/2, footway right by foot_width/2), so the
-- areas meet on the original centerline. Endpoints of a through way share one
-- point per side and the halves do not meet each other. A way arriving from the
-- left or right is moved onto that side's point. A single-mode continuation is
-- docked onto its half even within path_area_junction_straight_deg; anything
-- else that continues in line stays put and is trimmed later.
DROP TABLE IF EXISTS _path_orig_end;
CREATE TABLE _path_orig_end AS
SELECT
    ru.run_id,
    ru.raw_id,
    's'::text AS which,
    ST_StartPoint(ru.geom) AS pt,
    ST_Azimuth(ST_StartPoint(ru.geom), ST_PointN(ru.geom, 2)) AS away,
    ST_Azimuth(ST_StartPoint(ru.geom), ST_PointN(ru.geom, 2)) AS travel
FROM _path_run ru
WHERE ST_NPoints(ru.geom) >= 2
UNION ALL
SELECT
    ru.run_id,
    ru.raw_id,
    'e'::text,
    ST_EndPoint(ru.geom),
    ST_Azimuth(ST_EndPoint(ru.geom), ST_PointN(ru.geom, ST_NPoints(ru.geom) - 1)),
    ST_Azimuth(ST_PointN(ru.geom, ST_NPoints(ru.geom) - 1), ST_EndPoint(ru.geom))
FROM _path_run ru
WHERE ST_NPoints(ru.geom) >= 2;

DROP TABLE IF EXISTS _path_seg_ref;
CREATE TABLE _path_seg_ref AS
WITH seg_end AS (
    SELECT
        e.run_id,
        e.raw_id,
        e.which,
        e.pt,
        e.travel,
        r.hierarchy,
        r.cycle_width,
        r.foot_width,
        ru.len,
        COUNT(*) OVER (
            PARTITION BY ST_X(e.pt), ST_Y(e.pt), e.raw_id
        ) AS raw_n
    FROM _path_orig_end e
    INNER JOIN _path_raw r
        ON r.raw_id = e.raw_id
       AND r.segregated
       AND r.cycle_width > 0
       AND r.foot_width > 0
    INNER JOIN _path_run ru
        ON ru.run_id = e.run_id
    WHERE e.travel IS NOT NULL
)
SELECT DISTINCT ON (ST_X(s.pt), ST_Y(s.pt))
    ST_X(s.pt) AS x,
    ST_Y(s.pt) AS y,
    s.pt,
    s.raw_id,
    s.travel,
    s.cycle_width,
    s.foot_width
FROM seg_end s
ORDER BY
    ST_X(s.pt),
    ST_Y(s.pt),
    (s.raw_n >= 2) DESC,
    s.hierarchy ASC NULLS LAST,
    s.len DESC,
    (s.which = 'e') DESC,
    s.raw_id;

DROP TABLE IF EXISTS _path_seg_pt;
CREATE TABLE _path_seg_pt AS
SELECT
    ref.x,
    ref.y,
    ref.raw_id,
    ref.travel,
    ST_SetSRID(ST_MakePoint(
        ref.x + (-cos(ref.travel)) * metres(k.cycle_sign * ref.cycle_width / 2.0),
        ref.y + sin(ref.travel) * metres(k.cycle_sign * ref.cycle_width / 2.0)
    ), ST_SRID(ref.pt)) AS cycle_pt,
    ST_SetSRID(ST_MakePoint(
        ref.x + (-cos(ref.travel)) * metres(-k.cycle_sign * ref.foot_width / 2.0),
        ref.y + sin(ref.travel) * metres(-k.cycle_sign * ref.foot_width / 2.0)
    ), ST_SRID(ref.pt)) AS foot_pt
FROM _path_seg_ref ref
CROSS JOIN _path_k k
WHERE ref.travel IS NOT NULL;

CREATE INDEX _path_seg_pt_xy_idx ON _path_seg_pt (x, y);
ANALYZE _path_seg_pt;

DROP TABLE IF EXISTS _path_end_role;
CREATE TABLE _path_end_role AS
SELECT
    e.run_id,
    e.which,
    CASE
        -- same source line, or another segregated way digitized the same way:
        -- each half meets the matching half
        WHEN e.raw_id = p.raw_id THEN 'self'
        WHEN o.segregated
             AND abs(atan2(sin(e.travel - p.travel), cos(e.travel - p.travel)))
                 <= radians(:'path_area_junction_straight_deg'::double precision)
            THEN 'self'
        -- segregated way digitized the other way: its left is this way's right
        WHEN o.segregated
             AND abs(atan2(sin(e.travel - p.travel), cos(e.travel - p.travel)))
                 >= pi() - radians(:'path_area_junction_straight_deg'::double precision)
            THEN 'swap'
        -- straight on: a pure cycleway or footway docks to its own half.
        -- Crossings and ways that carry both modes stay on the node and are trimmed.
        WHEN abs(atan2(sin(e.away - p.travel), cos(e.away - p.travel)))
             <= radians(:'path_area_junction_straight_deg'::double precision)
          OR abs(atan2(sin(e.away - p.travel), cos(e.away - p.travel)))
             >= pi() - radians(:'path_area_junction_straight_deg'::double precision)
            THEN CASE
                WHEN o.class IS DISTINCT FROM 'crossing'
                     AND (
                         o.highway = 'cycleway'
                         OR (
                             o.bicycle IS NOT NULL
                             AND o.bicycle NOT IN ('no', 'dismount')
                             AND o.foot = 'no'
                         )
                     )
                    THEN 'cycle'
                WHEN o.class IS DISTINCT FROM 'crossing'
                     AND (
                         o.highway = 'footway'
                         OR o.class = 'sidewalk'
                         OR o.footway = 'sidewalk'
                         OR (
                             o.bicycle = 'no'
                             AND o.foot IS NOT NULL
                             AND o.foot <> 'no'
                         )
                     )
                    THEN 'foot'
                ELSE 'trim'
            END
        WHEN sin(p.travel - e.away) > 0 THEN
            CASE WHEN k.cycle_sign > 0 THEN 'cycle' ELSE 'foot' END
        ELSE
            CASE WHEN k.cycle_sign > 0 THEN 'foot' ELSE 'cycle' END
    END AS role,
    p.raw_id AS ref_raw_id
FROM _path_orig_end e
INNER JOIN _path_raw o
    ON o.raw_id = e.raw_id
INNER JOIN _path_seg_pt p
    ON p.x = ST_X(e.pt)
   AND p.y = ST_Y(e.pt)
CROSS JOIN _path_k k
WHERE e.away IS NOT NULL
  AND e.travel IS NOT NULL;

CREATE INDEX _path_end_role_run_idx ON _path_end_role (run_id, which);
ANALYZE _path_end_role;

-- One raw row per side, attributes of that half. Geom is the full offset line.
DROP TABLE IF EXISTS _path_side_raw;
CREATE TABLE _path_side_raw AS
SELECT
    r.raw_id AS src_raw_id,
    sd.side,
    (SELECT COALESCE(MAX(raw_id), 0) FROM _path_raw)
        + row_number() OVER (ORDER BY r.raw_id, sd.side) AS raw_id
FROM _path_raw r
CROSS JOIN (VALUES ('cycle'::text), ('foot'::text)) AS sd(side)
WHERE r.segregated
  AND r.cycle_width > 0
  AND r.foot_width > 0;

INSERT INTO _path_raw (
    raw_id, osm_type, osm_id, highway, type, class, construction, surface,
    tunnel, hierarchy, layer, "sett:length", informal, width, placement_offset,
    geom, segregated, cycle_width, foot_width, cycle_class, foot_class,
    cycle_surface, foot_surface, subclass
)
SELECT
    sr.raw_id,
    r.osm_type,
    r.osm_id,
    CASE sr.side WHEN 'cycle' THEN 'cycleway' ELSE 'footway' END,
    r.type,
    CASE sr.side WHEN 'cycle' THEN r.cycle_class ELSE r.foot_class END,
    r.construction,
    CASE sr.side WHEN 'cycle' THEN r.cycle_surface ELSE r.foot_surface END,
    r.tunnel,
    r.hierarchy,
    r.layer,
    r."sett:length",
    r.informal,
    CASE sr.side WHEN 'cycle' THEN r.cycle_width ELSE r.foot_width END,
    0.0,
    g.geom,
    TRUE,
    r.cycle_width,
    r.foot_width,
    r.cycle_class,
    r.foot_class,
    r.cycle_surface,
    r.foot_surface,
    'segregated'
FROM _path_side_raw sr
INNER JOIN _path_raw r
    ON r.raw_id = sr.src_raw_id
CROSS JOIN _path_k k
CROSS JOIN LATERAL (
    SELECT CASE
        WHEN r.placement_offset = 0 THEN r.geom
        ELSE _path_shift(r.geom, -r.placement_offset * k.mf)
    END AS placed
) pl
CROSS JOIN LATERAL (
    SELECT _path_shift(
        pl.placed,
        k.mf * CASE sr.side
            WHEN 'cycle' THEN k.cycle_sign * r.cycle_width / 2.0
            ELSE -k.cycle_sign * r.foot_width / 2.0
        END
    ) AS shifted
) sh
CROSS JOIN LATERAL (
    SELECT CASE
        WHEN sh.shifted IS NOT NULL
             AND ST_GeometryType(sh.shifted) = 'ST_LineString'
            THEN sh.shifted
        ELSE r.geom
    END AS geom
) g;

ANALYZE _path_raw;

DROP TABLE IF EXISTS _path_run_new;
CREATE TABLE _path_run_new AS
SELECT
    row_number() OVER (ORDER BY ru.run_id, sd.side NULLS FIRST) AS run_id,
    CASE WHEN sd.side IS NULL THEN ru.raw_id ELSE sr.raw_id END AS raw_id,
    ru.raw_id AS src_raw_id,
    sd.side,
    ru.layer,
    CASE sd.side
        WHEN 'cycle' THEN r.cycle_width
        WHEN 'foot' THEN r.foot_width
        ELSE ru.width
    END AS width,
    CASE WHEN sd.side IS NULL THEN ru.placement_offset ELSE 0.0 END AS placement_offset,
    ru.direction,
    ST_Length(g.geom) AS len,
    g.geom,
    ST_X(ST_StartPoint(ru.geom)) AS ox_s,
    ST_Y(ST_StartPoint(ru.geom)) AS oy_s,
    ST_X(ST_EndPoint(ru.geom)) AS ox_e,
    ST_Y(ST_EndPoint(ru.geom)) AS oy_e,
    COALESCE(rs.role = 'trim', FALSE) AS trim_s,
    COALESCE(re.role = 'trim', FALSE) AS trim_e,
    CASE WHEN rs.role = 'trim' THEN rs.ref_raw_id END AS trim_ref_s,
    CASE WHEN re.role = 'trim' THEN re.ref_raw_id END AS trim_ref_e
FROM _path_run ru
INNER JOIN _path_raw r
    ON r.raw_id = ru.raw_id
CROSS JOIN _path_k k
CROSS JOIN LATERAL (
    SELECT side
    FROM (
        SELECT 'cycle'::text AS side
        WHERE r.segregated AND r.cycle_width > 0 AND r.foot_width > 0
        UNION ALL
        SELECT 'foot'::text
        WHERE r.segregated AND r.cycle_width > 0 AND r.foot_width > 0
        UNION ALL
        SELECT NULL::text
        WHERE NOT (r.segregated AND r.cycle_width > 0 AND r.foot_width > 0)
    ) s
) sd
LEFT JOIN _path_side_raw sr
    ON sr.src_raw_id = ru.raw_id
   AND sr.side = sd.side
LEFT JOIN _path_end_role rs
    ON rs.run_id = ru.run_id AND rs.which = 's'
LEFT JOIN _path_end_role re
    ON re.run_id = ru.run_id AND re.which = 'e'
LEFT JOIN _path_seg_pt ps
    ON ps.x = ST_X(ST_StartPoint(ru.geom))
   AND ps.y = ST_Y(ST_StartPoint(ru.geom))
LEFT JOIN _path_seg_pt pe
    ON pe.x = ST_X(ST_EndPoint(ru.geom))
   AND pe.y = ST_Y(ST_EndPoint(ru.geom))
CROSS JOIN LATERAL (
    SELECT CASE
        WHEN sd.side IS NULL THEN ru.geom
        ELSE _path_shift(
            CASE
                WHEN ru.placement_offset = 0 THEN ru.geom
                ELSE _path_shift(ru.geom, -ru.placement_offset * k.mf)
            END,
            k.mf * CASE sd.side
                WHEN 'cycle' THEN k.cycle_sign * r.cycle_width / 2.0
                ELSE -k.cycle_sign * r.foot_width / 2.0
            END
        )
    END AS shifted
) sh
CROSS JOIN LATERAL (
    SELECT
        CASE rs.role
            WHEN 'self' THEN CASE sd.side
                WHEN 'cycle' THEN ps.cycle_pt
                WHEN 'foot' THEN ps.foot_pt
            END
            WHEN 'swap' THEN CASE sd.side
                WHEN 'cycle' THEN ps.foot_pt
                WHEN 'foot' THEN ps.cycle_pt
            END
            WHEN 'cycle' THEN ps.cycle_pt
            WHEN 'foot' THEN ps.foot_pt
        END AS pt_s,
        CASE re.role
            WHEN 'self' THEN CASE sd.side
                WHEN 'cycle' THEN pe.cycle_pt
                WHEN 'foot' THEN pe.foot_pt
            END
            WHEN 'swap' THEN CASE sd.side
                WHEN 'cycle' THEN pe.foot_pt
                WHEN 'foot' THEN pe.cycle_pt
            END
            WHEN 'cycle' THEN pe.cycle_pt
            WHEN 'foot' THEN pe.foot_pt
        END AS pt_e
) pt
CROSS JOIN LATERAL (
    -- foreign continuations absorb the offset over the transition length;
    -- the halves themselves stay exactly on the shifted axis
    SELECT CASE
        WHEN sd.side IS NULL AND rs.role IN ('cycle', 'foot')
            THEN _path_lead_in(
                sh.shifted, 's', pt.pt_s,
                k.mf * :'path_area_segregated_transition_m'::double precision
            )
        ELSE _path_set_end(sh.shifted, 's', pt.pt_s)
    END AS geom
) gs
CROSS JOIN LATERAL (
    SELECT CASE
        WHEN sd.side IS NULL AND re.role IN ('cycle', 'foot')
            THEN _path_lead_in(
                gs.geom, 'e', pt.pt_e,
                k.mf * :'path_area_segregated_transition_m'::double precision
            )
        ELSE _path_set_end(gs.geom, 'e', pt.pt_e)
    END AS geom
) g
WHERE g.geom IS NOT NULL
  AND NOT ST_IsEmpty(g.geom)
  AND ST_GeometryType(g.geom) = 'ST_LineString'
  AND ST_NPoints(g.geom) >= 2
  AND ST_Length(g.geom) >= k.min_len;

DROP TABLE _path_run;
ALTER TABLE _path_run_new RENAME TO _path_run;
ALTER TABLE _path_run ADD PRIMARY KEY (run_id);
-- lookup by source way in the _path_piece LATERAL (seq scan per arm otherwise)
CREATE INDEX _path_run_src_raw_id_idx ON _path_run (src_raw_id);
ANALYZE _path_run;

DROP TABLE IF EXISTS _path_orig_end;
DROP TABLE IF EXISTS _path_seg_ref;
DROP TABLE IF EXISTS _path_seg_pt;
DROP TABLE IF EXISTS _path_end_role;
DROP TABLE IF EXISTS _path_side_raw;


-- Entrance and barrier nodes, plus vertices where the only other ways are real
-- tunnels. A free end there keeps a flat cap instead of the square-cap extension.
-- building_passage is rendered, so it counts as a continuation and not as a tunnel.
DROP TABLE IF EXISTS _path_stop;
CREATE TABLE _path_stop AS
SELECT DISTINCT ST_X(geom) AS x, ST_Y(geom) AS y
FROM feature_node
WHERE class = 'entrance'
UNION
SELECT DISTINCT ST_X(geom), ST_Y(geom)
FROM barrier_node
WHERE barrier IS NOT NULL
  AND barrier <> 'no';

CREATE INDEX _path_stop_xy_idx ON _path_stop (x, y);
ANALYZE _path_stop;

DROP TABLE IF EXISTS _path_tunnel_vx;
CREATE TABLE _path_tunnel_vx AS
SELECT DISTINCT ST_X(d.geom) AS x, ST_Y(d.geom) AS y
FROM highway_transformed ht
CROSS JOIN LATERAL ST_DumpPoints(ht.geom) d
WHERE ht.tunnel IS NOT NULL
  AND ht.tunnel NOT IN ('no', 'none', 'building_passage')
  AND ht.geom IS NOT NULL
  AND NOT ST_IsEmpty(ht.geom);

CREATE INDEX _path_tunnel_vx_xy_idx ON _path_tunnel_vx (x, y);
ANALYZE _path_tunnel_vx;

-- rendered ways that share a tunnel vertex; the end's own way is excluded later
DROP TABLE IF EXISTS _path_tunnel_open;
CREATE TABLE _path_tunnel_open AS
SELECT DISTINCT v.x, v.y, ht.osm_type, ht.osm_id
FROM highway_transformed ht
INNER JOIN highway_transformed tn
    ON tn.geom && ht.geom
   AND tn.tunnel IS NOT NULL
   AND tn.tunnel NOT IN ('no', 'none', 'building_passage')
CROSS JOIN LATERAL ST_DumpPoints(ht.geom) d
CROSS JOIN LATERAL (
    SELECT ST_X(d.geom) AS x, ST_Y(d.geom) AS y
) v
INNER JOIN _path_tunnel_vx t
    ON t.x = v.x
   AND t.y = v.y
WHERE ht.geom IS NOT NULL
  AND NOT ST_IsEmpty(ht.geom)
  AND (ht.tunnel IS NULL OR ht.tunnel IN ('no', 'none', 'building_passage'));

CREATE INDEX _path_tunnel_open_xy_idx ON _path_tunnel_open (x, y);
ANALYZE _path_tunnel_open;


-- 3) nodes: run ends grouped by exact coordinate (layer-independent), degree.
--    Degree 1 is a free end and gets extended, also where it touches an existing
--    highway_area: the overhang is removed by the difference in step 9, which
--    closes the half gaps at oblique road edges. Ends on an entrance or barrier
--    node, or where every other way is a tunnel, are not extended (at_stop).
--    part_deg counts only the arms that form the junction: at a node where an
--    informal=yes way meets ways without informal, the informal arms are left
--    out, so the others continue as if it were not there.
DROP TABLE IF EXISTS _path_end;
CREATE TABLE _path_end AS
WITH e AS (
    SELECT
        run_id,
        layer,
        's'::text AS which,
        ST_StartPoint(geom) AS pt,
        ST_Azimuth(ST_StartPoint(geom), ST_PointN(geom, 2)) AS az
    FROM _path_run
    UNION ALL
    SELECT
        run_id,
        layer,
        'e'::text,
        ST_EndPoint(geom),
        ST_Azimuth(ST_EndPoint(geom), ST_PointN(geom, ST_NPoints(geom) - 1))
    FROM _path_run
),
g AS (
    SELECT
        e.*,
        DENSE_RANK() OVER (ORDER BY ST_X(e.pt), ST_Y(e.pt)) AS node_id,
        COUNT(*) OVER (PARTITION BY ST_X(e.pt), ST_Y(e.pt)) AS deg
    FROM e
),
tagged AS (
    SELECT
        g.*,
        g.deg = 1 AS is_free,
        COALESCE(r.informal = 'yes', FALSE) AS informal,
        st.x IS NOT NULL
            OR (tv.x IS NOT NULL AND other.hit IS NULL) AS at_stop
    FROM g
    INNER JOIN _path_run ru
        ON ru.run_id = g.run_id
    INNER JOIN _path_raw r
        ON r.raw_id = ru.raw_id
    LEFT JOIN _path_stop st
        ON st.x = ST_X(g.pt)
       AND st.y = ST_Y(g.pt)
    LEFT JOIN _path_tunnel_vx tv
        ON tv.x = ST_X(g.pt)
       AND tv.y = ST_Y(g.pt)
    LEFT JOIN LATERAL (
        SELECT 1 AS hit
        FROM _path_tunnel_open o
        WHERE tv.x IS NOT NULL
          AND o.x = tv.x
          AND o.y = tv.y
          AND (o.osm_type, o.osm_id) IS DISTINCT FROM (r.osm_type, r.osm_id)
        LIMIT 1
    ) other ON TRUE
),
counted AS (
    SELECT
        t.*,
        COUNT(*) FILTER (WHERE NOT t.informal) OVER (PARTITION BY t.node_id) AS formal_n,
        COUNT(*) FILTER (WHERE t.informal) OVER (PARTITION BY t.node_id) AS informal_n
    FROM tagged t
)
SELECT
    c.*,
    (c.formal_n > 0 AND c.informal_n > 0) AS mixed,
    CASE
        WHEN c.formal_n > 0 AND c.informal_n > 0
            THEN CASE WHEN c.informal THEN 0 ELSE c.formal_n END
        ELSE c.deg
    END AS part_deg
FROM counted c;

CREATE INDEX _path_end_run_idx ON _path_end (run_id, which);
CREATE INDEX _path_end_node_idx ON _path_end (node_id);
ANALYZE _path_end;


-- 4) arm polygons: buffer of the (shifted) run, free ends extended by
--    LEAST(cap, cap_max) unless they end on an entrance, a barrier node or
--    a tunnel mouth. part_deg ignores informal arms where they only join
--    non-informal ways, so those keep a plain through shape.
DROP TABLE IF EXISTS _path_arm;
CREATE TABLE _path_arm AS
SELECT
    ru.run_id,
    ru.len,
    s.node_id AS s_node,
    e.node_id AS e_node,
    a.r,
    a.sl,
    b.bl,
    ST_Union(ARRAY[
        ST_Buffer(b.bl, a.r, 'endcap=flat join=mitre mitre_limit=2'),
        CASE WHEN s.part_deg >= 2 THEN ST_Buffer(ST_StartPoint(a.sl), a.r, 'quad_segs=8') END,
        CASE WHEN e.part_deg >= 2 THEN ST_Buffer(ST_EndPoint(a.sl), a.r, 'quad_segs=8') END
    ]) AS geom
FROM _path_run ru
CROSS JOIN _path_k k
INNER JOIN _path_end s
    ON s.run_id = ru.run_id AND s.which = 's'
INNER JOIN _path_end e
    ON e.run_id = ru.run_id AND e.which = 'e'
CROSS JOIN LATERAL (
    SELECT
        ru.width / 2.0 * k.mf AS r,
        CASE
            WHEN ru.placement_offset = 0 THEN ru.geom
            ELSE _path_shift(ru.geom, -ru.placement_offset * k.mf)
        END AS sl,
        k.mf * LEAST(
            CASE
                WHEN :'path_area_square_cap_m'::double precision > 0
                    THEN :'path_area_square_cap_m'::double precision
                ELSE ru.width / 2.0
            END,
            :'path_area_square_cap_max_m'::double precision
        ) AS cap
) a
CROSS JOIN LATERAL (
    SELECT ST_LineExtend(
        a.sl,
        CASE WHEN e.part_deg = 1 AND NOT e.at_stop THEN a.cap ELSE 0 END,
        CASE WHEN s.part_deg = 1 AND NOT s.at_stop THEN a.cap ELSE 0 END
    ) AS bl
) b;

ALTER TABLE _path_arm ADD PRIMARY KEY (run_id);
ANALYZE _path_arm;


-- 5) corners per node (degree >= 2) from outline intersections of neighbouring arms
DROP TABLE IF EXISTS _path_corner;
CREATE TABLE _path_corner AS
WITH na AS (
    SELECT
        e.node_id,
        e.pt,
        e.run_id,
        e.which,
        e.az,
        a.r,
        a.len,
        a.geom AS arm_geom,
        CASE WHEN e.which = 's' THEN ST_StartPoint(a.sl) ELSE ST_EndPoint(a.sl) END AS center
    FROM _path_end e
    INNER JOIN _path_arm a
        ON a.run_id = e.run_id
    WHERE e.part_deg >= 2
      AND e.az IS NOT NULL
),
n AS (
    SELECT
        node_id,
        (array_agg(pt))[1] AS pt,
        array_agg(run_id ORDER BY az, run_id, which) AS run_ids,
        array_agg(which ORDER BY az, run_id, which) AS whiches,
        array_agg(az ORDER BY az, run_id, which) AS azs,
        array_agg(r ORDER BY az, run_id, which) AS rs,
        array_agg(center ORDER BY az, run_id, which) AS centers,
        array_agg(arm_geom ORDER BY az, run_id, which) AS arms,
        array_agg(len ORDER BY az, run_id, which) AS lens
    FROM na
    GROUP BY node_id
    HAVING COUNT(*) >= 2
)
SELECT
    n.node_id,
    n.pt,
    cardinality(n.azs) AS deg,
    n.run_ids[c.arm_idx] AS run_id,
    n.whiches[c.arm_idx] AS which,
    n.azs[c.arm_idx] AS az,
    n.rs[c.arm_idx] AS r,
    n.centers[c.arm_idx] AS center,
    c.p_prev,
    c.p_next,
    c.junction
FROM n
CROSS JOIN _path_k k
CROSS JOIN LATERAL _path_node_corners(
    n.pt,
    n.azs,
    n.rs,
    n.centers,
    n.arms,
    n.lens,
    RADIANS(:'path_area_junction_straight_deg'::double precision),
    :'path_area_junction_max_dist_factor'::double precision,
    k.tol
) c;


-- 6) cut areas: per arm end the node side of the edge between its two corners
DROP TABLE IF EXISTS _path_cutter;
CREATE TABLE _path_cutter AS
SELECT
    c.run_id,
    c.node_id,
    _path_cutter(c.center, c.az, c.r, c.p_prev, c.p_next) AS geom
FROM _path_corner c
WHERE c.p_prev IS NOT NULL
  AND c.p_next IS NOT NULL;

DELETE FROM _path_cutter WHERE geom IS NULL;
CREATE INDEX _path_cutter_run_idx ON _path_cutter (run_id);
ANALYZE _path_cutter;


-- 7) junction polygons (degree >= 3). Attributes:
--    a highway class that only arrives (the way ends and no other arm of that
--    class leaves) loses to the through way, even when its hierarchy number is
--    smaller. Among the remaining arms: lowest hierarchy, then a line that
--    continues through the node (same source line on both sides, or a partner
--    within path_area_junction_straight_deg of opposite) ahead of a line that
--    only joins, then widest, then longest run.
DROP TABLE IF EXISTS _path_junction;
CREATE TABLE _path_junction AS
WITH arm AS (
    SELECT
        c.node_id,
        ru.run_id,
        ru.len,
        c.az,
        r.hierarchy,
        r.width,
        COUNT(*) OVER (PARTITION BY c.node_id, ru.raw_id) > 1 AS continues,
        COUNT(*) OVER (PARTITION BY c.node_id, r.highway) = 1 AS spur
    FROM _path_corner c
    INNER JOIN _path_run ru
        ON ru.run_id = c.run_id
    INNER JOIN _path_raw r
        ON r.raw_id = ru.raw_id
    WHERE c.deg >= 3
),
-- arms with a partner within path_area_junction_straight_deg of opposite.
-- Hash join on node_id: a correlated EXISTS against the CTE scans all arms
-- per row (quadratic, ~49 min on a city-sized extract).
opposite AS (
    SELECT DISTINCT
        a.node_id,
        a.run_id
    FROM arm a
    INNER JOIN arm b
        ON b.node_id = a.node_id
       AND b.run_id <> a.run_id
    WHERE PI() - LEAST(
              abs(b.az - a.az),
              2.0 * PI() - abs(b.az - a.az)
          ) <= RADIANS(:'path_area_junction_straight_deg'::double precision)
),
winner AS (
    SELECT DISTINCT ON (a.node_id)
        a.node_id,
        a.run_id
    FROM arm a
    LEFT JOIN opposite op
        ON op.node_id = a.node_id
       AND op.run_id = a.run_id
    ORDER BY
        a.node_id,
        a.spur ASC,
        a.hierarchy ASC NULLS LAST,
        (a.continues OR op.run_id IS NOT NULL) DESC,
        a.width DESC,
        a.len DESC,
        a.run_id
)
SELECT
    c.node_id,
    w.run_id,
    c.junction AS geom
FROM _path_corner c
INNER JOIN winner w
    ON w.node_id = c.node_id
WHERE c.junction IS NOT NULL
  AND NOT ST_IsEmpty(c.junction);

CREATE INDEX _path_junction_node_idx ON _path_junction (node_id);
ANALYZE _path_junction;


-- arms minus their cut areas and junctions; parts that still carry their own run
-- line (1-dimensional overlap) are kept, which removes artefacts sticking out.
-- Parts without line contact (rare) are kept if at least half of them lies in the
-- core of their source line and at most half is covered by line-carrying parts of
-- other runs at the same nodes (short runs swallowed by neighbouring junctions).
-- Core: buffer with flat ends of the whole (shifted) source line, shortened by
-- half its width at both ends, so artefacts at line ends stay outside.
DROP TABLE IF EXISTS _path_piece;
CREATE TABLE _path_piece AS
SELECT
    row_number() OVER (ORDER BY a.run_id, d.path) AS piece_id,
    a.run_id,
    d.geom,
    _path_on_line(d.geom, res.line) AS on_line
FROM _path_arm a
LEFT JOIN LATERAL (
    SELECT ST_Union(x.geom ORDER BY ST_AsEWKB(x.geom)) AS geom
    FROM (
        SELECT ct.geom
        FROM _path_cutter ct
        WHERE ct.run_id = a.run_id
        UNION ALL
        SELECT j.geom
        FROM _path_junction j
        WHERE j.node_id IN (a.s_node, a.e_node)
        UNION ALL
        SELECT fa.geom
        FROM _path_end ie
        INNER JOIN _path_end fe
            ON fe.node_id = ie.node_id
           AND NOT fe.informal
        INNER JOIN _path_arm fa
            ON fa.run_id = fe.run_id
        WHERE ie.run_id = a.run_id
          AND ie.mixed
          AND ie.informal
        UNION ALL
        -- longitudinal arrival at a segregated node: cut back to the halves
        -- it would otherwise cover, without pulling both halves into one junction
        SELECT fa.geom
        FROM _path_run me
        INNER JOIN _path_run ru
            ON ru.side IS NOT NULL
           AND ru.src_raw_id IS NOT NULL
           AND ru.run_id <> me.run_id
           AND (
                (me.trim_s AND ru.src_raw_id = me.trim_ref_s AND (
                    (ru.ox_s = me.ox_s AND ru.oy_s = me.oy_s)
                    OR (ru.ox_e = me.ox_s AND ru.oy_e = me.oy_s)
                ))
                OR (me.trim_e AND ru.src_raw_id = me.trim_ref_e AND (
                    (ru.ox_s = me.ox_e AND ru.oy_s = me.oy_e)
                    OR (ru.ox_e = me.ox_e AND ru.oy_e = me.oy_e)
                ))
           )
        INNER JOIN _path_arm fa
            ON fa.run_id = ru.run_id
        WHERE me.run_id = a.run_id
          AND (me.trim_s OR me.trim_e)
    ) x
) cut ON TRUE
CROSS JOIN LATERAL (
    SELECT
        CASE WHEN cut.geom IS NULL THEN a.geom
             ELSE _path_safe_difference(a.geom, cut.geom) END AS geom,
        CASE WHEN cut.geom IS NULL THEN a.bl
             ELSE _path_safe_difference(a.bl, cut.geom) END AS line
) res
CROSS JOIN LATERAL ST_Dump(res.geom) d
WHERE ST_Dimension(d.geom) = 2;

CREATE INDEX _path_piece_run_idx ON _path_piece (run_id);
ANALYZE _path_piece;

WITH cand AS (
    SELECT
        p.piece_id,
        p.run_id,
        p.geom,
        a.s_node,
        a.e_node,
        r.width / 2.0 * k.mf AS r,
        CASE
            WHEN r.placement_offset = 0 THEN r.geom
            ELSE _path_shift(r.geom, -r.placement_offset * k.mf)
        END AS sl
    FROM _path_piece p
    CROSS JOIN _path_k k
    INNER JOIN _path_arm a
        ON a.run_id = p.run_id
    INNER JOIN _path_run ru
        ON ru.run_id = p.run_id
    INNER JOIN _path_raw r
        ON r.raw_id = ru.raw_id
    WHERE NOT p.on_line
),
keep AS (
    SELECT c.piece_id
    FROM cand c
    CROSS JOIN LATERAL (
        SELECT ST_Length(c.sl) AS len
    ) l
    CROSS JOIN LATERAL (
        -- guarded here, not only in WHERE: start > end (or len = 0) raises
        SELECT CASE WHEN l.len > 2.0 * c.r THEN ST_Buffer(
            ST_LineSubstring(c.sl, c.r / l.len, 1.0 - c.r / l.len),
            c.r,
            'endcap=flat join=mitre mitre_limit=2'
        ) END AS geom
    ) core
    WHERE l.len > 2.0 * c.r
      AND ST_Area(ST_Intersection(c.geom, core.geom)) >= 0.5 * ST_Area(c.geom)
      AND COALESCE((
          SELECT ST_Area(ST_Intersection(c.geom, ST_Union(o.geom ORDER BY ST_AsEWKB(o.geom))))
          FROM _path_end e
          INNER JOIN _path_piece o
              ON o.run_id = e.run_id
          WHERE e.node_id IN (c.s_node, c.e_node)
            AND e.run_id <> c.run_id
            AND o.on_line
            AND o.geom && c.geom
            AND geos_safe_pred('intersects', o.geom, c.geom)
      ), 0) <= 0.5 * ST_Area(c.geom)
)
DELETE FROM _path_piece p
USING cand c
WHERE p.piece_id = c.piece_id
  AND c.piece_id NOT IN (SELECT piece_id FROM keep);


-- 8) all output polygons with their attributes
DROP TABLE IF EXISTS _path_out;
CREATE TABLE _path_out AS
SELECT
    r.osm_type,
    r.osm_id,
    r.highway,
    r.type,
    r.class,
    NULL::text AS role,
    r.construction,
    r.surface,
    r.tunnel,
    r.hierarchy,
    r.layer,
    r."sett:length",
    r.informal,
    r.subclass,
    ru.direction,
    p.geom
FROM _path_piece p
INNER JOIN _path_run ru
    ON ru.run_id = p.run_id
INNER JOIN _path_raw r
    ON r.raw_id = ru.raw_id
UNION ALL
SELECT
    r.osm_type,
    r.osm_id,
    r.highway,
    r.type,
    r.class,
    'junction'::text,
    r.construction,
    r.surface,
    r.tunnel,
    r.hierarchy,
    r.layer,
    r."sett:length",
    r.informal,
    r.subclass,
    ru.direction,
    j.geom
FROM _path_junction j
INNER JOIN _path_run ru
    ON ru.run_id = j.run_id
INNER JOIN _path_raw r
    ON r.raw_id = ru.raw_id;

CREATE INDEX _path_out_geom_idx ON _path_out USING GIST (geom);
ANALYZE _path_out;

-- Centreline / outline pairs: the line intersects the building interior (not
-- only touches) and shares at least one vertex with the outline. Those
-- buildings are left out of the area clip for that way.
-- Row identity is ctid: render_prepare.sql adds tid only afterwards, and
-- osm_id is not unique because osm2pgsql splits multipolygons into rows.
-- building is not updated between this snapshot and the clip below.
DROP TABLE IF EXISTS _path_through_bld;
CREATE TABLE _path_through_bld AS
SELECT DISTINCT
    r.osm_type,
    r.osm_id,
    b.ctid AS building_ctid
FROM _path_raw r
JOIN building b
  ON b.building IS NOT NULL
 AND b.building IS DISTINCT FROM 'roof'
 AND b."building:part" IS NULL
 AND r.geom && b.geom
 -- interiors intersect (= ST_Intersects AND NOT ST_Touches)
 AND geos_safe_relate(r.geom, b.geom, 'T********')
WHERE EXISTS (
    SELECT 1
    FROM ST_DumpPoints(r.geom) AS hp
    JOIN ST_DumpPoints(ST_Boundary(b.geom)) AS bp
      ON hp.geom = bp.geom
);

CREATE INDEX _path_through_bld_hwy_idx ON _path_through_bld (osm_type, osm_id);
CREATE INDEX _path_through_bld_ctid_idx ON _path_through_bld (building_ctid);
ANALYZE _path_through_bld;


-- 9) insert, minus existing highway_area of the same layer and, except for
--    building passages, outlines that host a passage, and through-buildings,
--    minus building outlines (roofs and building parts excluded: paths really
--    run underneath)
INSERT INTO highway_area (
    osm_type,
    osm_id,
    source,
    "area:highway",
    surface,
    "sett:length",
    type,
    class,
    role,
    subclass,
    construction,
    street_class,
    markings,
    direction,
    temporary,
    symbol,
    tunnel,
    hierarchy,
    layer,
    informal,
    geom
)
SELECT
    o.osm_type,
    o.osm_id,
    'centerline'::text,
    o.highway,
    o.surface,
    o."sett:length",
    o.type,
    o.class,
    o.role,
    o.subclass,
    o.construction,
    NULL::text,
    NULL::text,
    ROUND(o.direction)::real,
    NULL::text,
    NULL::text,
    o.tunnel,
    o.hierarchy,
    o.layer,
    o.informal,
    d.geom
FROM _path_out o
LEFT JOIN LATERAL (
    SELECT ST_Union(ha.geom ORDER BY ST_AsEWKB(ha.geom)) AS geom
    FROM highway_area ha
    WHERE ha.layer IS NOT DISTINCT FROM o.layer
      AND ha.geom && o.geom
      AND geos_safe_pred('intersects', ha.geom, o.geom)
      -- cycleway areas overlap footway areas; hierarchy draws them on top
      AND NOT (
          o.highway = 'cycleway'
          AND ha."area:highway" IN ('footway', 'pedestrian', 'path')
      )
) cut ON TRUE
LEFT JOIN LATERAL (
    SELECT ST_Union(b.geom ORDER BY ST_AsEWKB(b.geom)) AS geom
    FROM building b
    WHERE o.tunnel IS DISTINCT FROM 'building_passage'
      AND b.building IS NOT NULL
      AND b.building IS DISTINCT FROM 'roof'
      AND b."building:part" IS NULL
      AND b.geom && o.geom
      AND geos_safe_pred('intersects', b.geom, o.geom)
      -- keep remnants under outlines that already host a building_passage
      AND NOT EXISTS (
          SELECT 1
          FROM highway_area pass
          WHERE pass.tunnel = 'building_passage'
            AND pass.geom && b.geom
            AND geos_safe_pred('intersects', pass.geom, b.geom)
      )
      AND NOT EXISTS (
          SELECT 1
          FROM _path_out pass
          WHERE pass.tunnel = 'building_passage'
            AND pass.geom && b.geom
            AND geos_safe_pred('intersects', pass.geom, b.geom)
      )
      -- keep remnants under outlines the source centreline runs through
      AND NOT EXISTS (
          SELECT 1
          FROM _path_through_bld th
          WHERE th.osm_type = o.osm_type
            AND th.osm_id = o.osm_id
            AND th.building_ctid = b.ctid
      )
) bld ON TRUE
CROSS JOIN LATERAL ST_Dump(
    ST_CollectionExtract(
        ST_MakeValid(
            CASE
                WHEN cut.geom IS NULL AND bld.geom IS NULL THEN o.geom
                ELSE _path_safe_difference(
                    o.geom,
                    COALESCE(ST_Union(cut.geom, bld.geom), cut.geom, bld.geom)
                )
            END
        ),
        3
    )
) d
WHERE d.geom IS NOT NULL
  AND NOT ST_IsEmpty(d.geom);


DROP INDEX IF EXISTS highway_area_geom_idx;
CREATE INDEX highway_area_geom_idx ON highway_area USING GIST (geom);


DROP TABLE IF EXISTS _path_k;
DROP TABLE IF EXISTS _path_raw;
DROP TABLE IF EXISTS _path_anchor;
DROP TABLE IF EXISTS _path_run;
DROP TABLE IF EXISTS _path_stop;
DROP TABLE IF EXISTS _path_tunnel_vx;
DROP TABLE IF EXISTS _path_tunnel_open;
DROP TABLE IF EXISTS _path_end;
DROP TABLE IF EXISTS _path_arm;
DROP TABLE IF EXISTS _path_corner;
DROP TABLE IF EXISTS _path_cutter;
DROP TABLE IF EXISTS _path_junction;
DROP TABLE IF EXISTS _path_piece;
DROP TABLE IF EXISTS _path_out;
DROP TABLE IF EXISTS _path_through_bld;
DROP TABLE IF EXISTS _path_dock;
DROP TABLE IF EXISTS _path_gore;
-- tables of the previous implementation
DROP TABLE IF EXISTS _path_seg;
DROP TABLE IF EXISTS _path_ends;
DROP TABLE IF EXISTS _path_end_free;
DROP TABLE IF EXISTS _path_buffers;
DROP TABLE IF EXISTS _path_node_ends;
DROP TABLE IF EXISTS _path_nodes;
DROP TABLE IF EXISTS _path_cross_nodes;
DROP TABLE IF EXISTS _path_midcut;
DROP TABLE IF EXISTS _path_after_midcut;
DROP TABLE IF EXISTS _path_junctions;
DROP TABLE IF EXISTS _path_junction_segs;
DROP TABLE IF EXISTS _path_node_through;
DROP TABLE IF EXISTS _path_clipped_segs;

DROP FUNCTION IF EXISTS _path_runs(geometry, integer[], double precision);
DROP FUNCTION IF EXISTS _path_shift(geometry, double precision);
DROP FUNCTION IF EXISTS _path_corner_ok(geometry, geometry, double precision, geometry, double precision, geometry, double precision, geometry[], double precision[], geometry[], integer, integer, double precision);
DROP FUNCTION IF EXISTS _path_node_corners(geometry, double precision[], double precision[], geometry[], geometry[], double precision[], double precision, double precision, double precision);
DROP FUNCTION IF EXISTS _path_cutter(geometry, double precision, double precision, geometry, geometry);
DROP FUNCTION IF EXISTS _path_safe_difference(geometry, geometry);
DROP FUNCTION IF EXISTS _path_on_line(geometry, geometry);
DROP FUNCTION IF EXISTS _path_set_end(geometry, text, geometry);
DROP FUNCTION IF EXISTS _path_lead_in(geometry, text, geometry, double precision);
DROP FUNCTION IF EXISTS _path_gore_ring(geometry, geometry);
DROP FUNCTION IF EXISTS _path_leg(geometry, text, geometry);
