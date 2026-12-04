-- kerb_height.sql — copy kerb=lowered/flush from a barrier node onto the
-- untagged barrier=kerb line it touches.
--
-- Same reach as tactile_paving.sql: buffer the node by half the crossing
-- width (else 5 m) and keep the part of the line inside that circle. A node
-- that already touches a barrier=kerb line with kerb set is skipped. Where
-- no kerb line exists, nothing is generated.
--
-- Overlapping buffers on one line are split at the midpoint; each piece
-- keeps the nearer node's value.
--
-- In-place on barrier_way. A second run does nothing: the node then
-- intersects the piece that carries kerb. A changed buffer width needs
-- a fresh import.
--
-- Depends on: barrier_node, barrier_way (import), highway (highway_preparation.sql),
--             metres() (crs_scale.sql).
-- Run after scripts that cover/clip against kerbs, before
-- barrier_kerb_open_rings.sql.

\i 'processing/sql/helper/metres.sql'

BEGIN;

-- Line inside [lo, hi] (fractions of `line`; lo may be < 0 and hi > 1 on a
-- closed ring), clipped to the node buffer. Pieces shorter than 0.2 m are
-- dropped.
CREATE OR REPLACE FUNCTION pg_temp.kerb_height_pieces(
    line geometry,
    lo double precision,
    hi double precision,
    is_closed boolean,
    buf geometry
) RETURNS SETOF geometry
LANGUAGE plpgsql
STABLE
AS $$
DECLARE
    piece geometry;
    dumped record;
    min_len double precision := metres(0.2);
BEGIN
    IF line IS NULL OR buf IS NULL OR lo IS NULL OR hi IS NULL OR lo >= hi THEN
        RETURN;
    END IF;

    IF is_closed AND (hi - lo) >= 1.0 THEN
        piece := ST_Intersection(line, buf);
    ELSIF is_closed AND lo < 0 THEN
        piece := ST_Collect(
            CASE
                WHEN lo + 1.0 < 1.0
                THEN ST_Intersection(ST_LineSubstring(line, lo + 1.0, 1.0), buf)
                ELSE NULL
            END,
            CASE
                WHEN LEAST(hi, 1.0) > 0
                THEN ST_Intersection(ST_LineSubstring(line, 0.0, LEAST(hi, 1.0)), buf)
                ELSE NULL
            END
        );
    ELSIF is_closed AND hi > 1.0 THEN
        piece := ST_Collect(
            CASE
                WHEN GREATEST(lo, 0.0) < 1.0
                THEN ST_Intersection(ST_LineSubstring(line, GREATEST(lo, 0.0), 1.0), buf)
                ELSE NULL
            END,
            CASE
                WHEN hi - 1.0 > 0
                THEN ST_Intersection(ST_LineSubstring(line, 0.0, hi - 1.0), buf)
                ELSE NULL
            END
        );
    ELSE
        IF LEAST(hi, 1.0) <= GREATEST(lo, 0.0) THEN
            RETURN;
        END IF;
        piece := ST_Intersection(
            ST_LineSubstring(line, GREATEST(lo, 0.0), LEAST(hi, 1.0)),
            buf
        );
    END IF;

    IF piece IS NULL OR ST_IsEmpty(piece) THEN
        RETURN;
    END IF;

    FOR dumped IN
        SELECT d.geom
        FROM ST_Dump(ST_CollectionExtract(piece, 2)) AS d
    LOOP
        IF dumped.geom IS NOT NULL
           AND NOT ST_IsEmpty(dumped.geom)
           AND ST_NPoints(dumped.geom) >= 2
           AND ST_Length(dumped.geom) >= min_len THEN
            RETURN NEXT dumped.geom;
        END IF;
    END LOOP;
END;
$$;

-- 1) lowered/flush nodes on an untagged kerb line, and not on a line that
--    already carries kerb. Width from an intersecting crossing, else 5 m.
DROP TABLE IF EXISTS _kerb_height_node;
CREATE TEMP TABLE _kerb_height_node AS
SELECT
    row_number() OVER () AS node_id,
    s.kerb,
    s.width,
    s.geom,
    ST_Buffer(s.geom, metres(s.width) / 2.0) AS buf
FROM (
    SELECT DISTINCT ON (bn.geom)
        bn.kerb,
        bn.geom,
        COALESCE(
            (
                SELECT MAX(h.width)::double precision
                FROM highway h
                WHERE h.class = 'crossing'
                  AND h.geom && bn.geom
                  AND ST_Intersects(h.geom, bn.geom)
            ),
            5
        ) AS width
    FROM barrier_node bn
    WHERE bn.barrier = 'kerb'
      AND bn.kerb IN ('lowered', 'flush')
      AND bn.geom IS NOT NULL
      AND NOT ST_IsEmpty(bn.geom)
      AND EXISTS (
          SELECT 1
          FROM barrier_way bw
          WHERE bw.barrier = 'kerb'
            AND bw.kerb IS NULL
            AND bw.geom && bn.geom
            AND ST_Intersects(bw.geom, bn.geom)
      )
      AND NOT EXISTS (
          SELECT 1
          FROM barrier_way bw
          WHERE bw.barrier = 'kerb'
            AND bw.kerb IS NOT NULL
            AND bw.geom && bn.geom
            AND ST_Intersects(bw.geom, bn.geom)
      )
    ORDER BY bn.geom, bn.osm_id
) s
WHERE s.width > 0;

CREATE INDEX _kerb_height_node_geom_idx ON _kerb_height_node USING GIST (geom);
ANALYZE _kerb_height_node;

-- 2) Untagged kerb lines those nodes sit on, dumped to linestrings.
DROP TABLE IF EXISTS _kerb_height_src;
CREATE TEMP TABLE _kerb_height_src AS
SELECT
    bw.ctid AS src_ctid,
    bw.osm_type,
    bw.osm_id,
    bw.barrier,
    bw.height,
    bw.foot,
    bw.bicycle,
    bw.motor_vehicle,
    bw.tactile_paving,
    bw.cycle_barrier,
    bw."maxwidth:physical",
    bw.spacing,
    bw.opening,
    bw.overlap,
    bw.direction,
    bw.width,
    bw.layer,
    bw.geom
FROM barrier_way bw
WHERE bw.barrier = 'kerb'
  AND bw.kerb IS NULL
  AND bw.geom IS NOT NULL
  AND NOT ST_IsEmpty(bw.geom)
  AND EXISTS (
      SELECT 1
      FROM _kerb_height_node n
      WHERE bw.geom && n.geom
        AND ST_Intersects(bw.geom, n.geom)
  );

DROP TABLE IF EXISTS _kerb_height_part;
CREATE TEMP TABLE _kerb_height_part AS
SELECT
    row_number() OVER () AS part_id,
    s.src_ctid,
    s.osm_type,
    s.osm_id,
    s.barrier,
    s.height,
    s.foot,
    s.bicycle,
    s.motor_vehicle,
    s.tactile_paving,
    s.cycle_barrier,
    s."maxwidth:physical",
    s.spacing,
    s.opening,
    s.overlap,
    s.direction,
    s.width,
    s.layer,
    dumped.geom,
    ST_IsClosed(dumped.geom) AS is_closed
FROM _kerb_height_src s
CROSS JOIN LATERAL ST_Dump(s.geom) AS dumped
WHERE ST_GeometryType(dumped.geom) = 'ST_LineString'
  AND ST_NPoints(dumped.geom) >= 2
  AND ST_Length(dumped.geom) > 0;

CREATE INDEX _kerb_height_part_geom_idx ON _kerb_height_part USING GIST (geom);
CREATE INDEX _kerb_height_part_id_idx ON _kerb_height_part (part_id);
ANALYZE _kerb_height_part;

-- 3) Along-line reach of each node, clipped to the midpoint of its neighbours.
DROP TABLE IF EXISTS _kerb_height_span;
CREATE TEMP TABLE _kerb_height_span AS
SELECT
    h.part_id,
    h.kerb,
    h.buf,
    GREATEST(
        h.loc - h.radius_frac,
        CASE
            WHEN h.prev_loc IS NOT NULL THEN (h.prev_loc + h.loc) / 2.0
            WHEN h.is_closed AND h.n_nodes > 1 THEN (h.max_loc - 1.0 + h.loc) / 2.0
            ELSE h.loc - h.radius_frac
        END
    ) AS lo,
    LEAST(
        h.loc + h.radius_frac,
        CASE
            WHEN h.next_loc IS NOT NULL THEN (h.next_loc + h.loc) / 2.0
            WHEN h.is_closed AND h.n_nodes > 1 THEN (h.min_loc + 1.0 + h.loc) / 2.0
            ELSE h.loc + h.radius_frac
        END
    ) AS hi
FROM (
    SELECT
        loc.part_id,
        loc.kerb,
        loc.buf,
        loc.is_closed,
        loc.loc,
        loc.radius_frac,
        COUNT(*) OVER (PARTITION BY loc.part_id) AS n_nodes,
        LAG(loc.loc) OVER (
            PARTITION BY loc.part_id
            ORDER BY loc.loc, loc.node_id
        ) AS prev_loc,
        LEAD(loc.loc) OVER (
            PARTITION BY loc.part_id
            ORDER BY loc.loc, loc.node_id
        ) AS next_loc,
        MIN(loc.loc) OVER (PARTITION BY loc.part_id) AS min_loc,
        MAX(loc.loc) OVER (PARTITION BY loc.part_id) AS max_loc
    FROM (
        SELECT
            p.part_id,
            n.node_id,
            n.kerb,
            n.buf,
            p.is_closed,
            ST_LineLocatePoint(p.geom, n.geom) AS loc,
            (metres(n.width) / 2.0) / ST_Length(p.geom) AS radius_frac
        FROM _kerb_height_part p
        JOIN _kerb_height_node n
          ON p.geom && n.geom
         AND ST_Intersects(p.geom, n.geom)
    ) loc
    WHERE loc.loc IS NOT NULL
) h;

DROP TABLE IF EXISTS _kerb_height_kept;
CREATE TEMP TABLE _kerb_height_kept AS
SELECT
    s.part_id,
    s.kerb,
    piece.geom
FROM _kerb_height_span s
JOIN _kerb_height_part p ON p.part_id = s.part_id
CROSS JOIN LATERAL pg_temp.kerb_height_pieces(
    p.geom, s.lo, s.hi, p.is_closed, s.buf
) AS piece(geom)
WHERE s.lo < s.hi;

CREATE INDEX _kerb_height_kept_part_idx ON _kerb_height_kept (part_id);
ANALYZE _kerb_height_kept;

-- 4) Cut the kept pieces out of their source lines. Flat caps so the cut
--    meets the piece at its endpoints.
DROP TABLE IF EXISTS _kerb_height_cut;
CREATE TEMP TABLE _kerb_height_cut AS
SELECT
    part_id,
    ST_UnaryUnion(ST_Collect(geom)) AS geom
FROM _kerb_height_kept
GROUP BY part_id;

CREATE INDEX _kerb_height_cut_part_idx ON _kerb_height_cut (part_id);

DROP TABLE IF EXISTS _kerb_height_rest;
CREATE TEMP TABLE _kerb_height_rest AS
SELECT
    p.part_id,
    dumped.geom
FROM _kerb_height_part p
JOIN _kerb_height_cut c ON c.part_id = p.part_id
CROSS JOIN LATERAL ST_Dump(
    ST_CollectionExtract(
        ST_Difference(
            p.geom,
            ST_Buffer(c.geom, metres(0.01), 'endcap=flat join=mitre')
        ),
        2
    )
) AS dumped
WHERE dumped.geom IS NOT NULL
  AND NOT ST_IsEmpty(dumped.geom)
  AND ST_NPoints(dumped.geom) >= 2
  AND ST_Length(dumped.geom) >= metres(0.2);

-- 5) Replace source rows that gained a tagged piece.
DROP TABLE IF EXISTS _kerb_height_replace;
CREATE TEMP TABLE _kerb_height_replace AS
SELECT DISTINCT p.src_ctid
FROM _kerb_height_kept k
JOIN _kerb_height_part p ON p.part_id = k.part_id;

DELETE FROM barrier_way bw
USING _kerb_height_replace r
WHERE bw.ctid = r.src_ctid;

INSERT INTO barrier_way (
    osm_type,
    osm_id,
    barrier,
    height,
    foot,
    bicycle,
    motor_vehicle,
    kerb,
    tactile_paving,
    cycle_barrier,
    "maxwidth:physical",
    spacing,
    opening,
    overlap,
    direction,
    width,
    layer,
    geom
)
SELECT
    p.osm_type,
    p.osm_id,
    p.barrier,
    p.height,
    p.foot,
    p.bicycle,
    p.motor_vehicle,
    k.kerb,
    p.tactile_paving,
    p.cycle_barrier,
    p."maxwidth:physical",
    p.spacing,
    p.opening,
    p.overlap,
    p.direction,
    p.width,
    p.layer,
    k.geom
FROM _kerb_height_kept k
JOIN _kerb_height_part p ON p.part_id = k.part_id

UNION ALL

SELECT
    p.osm_type,
    p.osm_id,
    p.barrier,
    p.height,
    p.foot,
    p.bicycle,
    p.motor_vehicle,
    NULL,
    p.tactile_paving,
    p.cycle_barrier,
    p."maxwidth:physical",
    p.spacing,
    p.opening,
    p.overlap,
    p.direction,
    p.width,
    p.layer,
    r.geom
FROM _kerb_height_rest r
JOIN _kerb_height_part p ON p.part_id = r.part_id

UNION ALL

-- Parts of a replaced row that no node section covered.
SELECT
    p.osm_type,
    p.osm_id,
    p.barrier,
    p.height,
    p.foot,
    p.bicycle,
    p.motor_vehicle,
    NULL,
    p.tactile_paving,
    p.cycle_barrier,
    p."maxwidth:physical",
    p.spacing,
    p.opening,
    p.overlap,
    p.direction,
    p.width,
    p.layer,
    p.geom
FROM _kerb_height_part p
JOIN _kerb_height_replace rep ON rep.src_ctid = p.src_ctid
WHERE NOT EXISTS (
    SELECT 1 FROM _kerb_height_cut c WHERE c.part_id = p.part_id
);

DROP TABLE IF EXISTS _kerb_height_rest;
DROP TABLE IF EXISTS _kerb_height_cut;
DROP TABLE IF EXISTS _kerb_height_kept;
DROP TABLE IF EXISTS _kerb_height_span;
DROP TABLE IF EXISTS _kerb_height_part;
DROP TABLE IF EXISTS _kerb_height_src;
DROP TABLE IF EXISTS _kerb_height_node;
DROP TABLE IF EXISTS _kerb_height_replace;

COMMIT;
