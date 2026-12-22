-- roof_shape.sql — one roof surface per building area of the same height and
-- roof class, plus generic ridge / edge / parapet lines.
--
-- Depends on: building (outlines and parts, height filled) from building.sql;
--             roof_lines (mapped edge and ridge, source = osm_feature) from import;
--             metres() from crs_scale.sql.
-- Parameters: processing/sql/params/params.sql
-- Output:     roof_parts (flat, gabled, hipped and dome surfaces; direction
--             and shade for gabled and hipped facets);
--             generic rows appended to roof_lines.
--
-- Steps:
--   1. Outlines and building:part polygons, canopies (building=roof,
--      building:part=roof) included, keep their exact geometry.
--   2. roof:shape → class:
--        flat|skillion → flat (skillion needs roof:direction, not imported);
--        gabled|gabled_height_moved|bellcast_gable|saltbox|double_saltbox|
--          quadruple_saltbox|gambrel|round → gabled;
--        hipped|half-hipped|side_hipped|side_half-hipped|hipped-and-gabled|
--          pyramidal|mansard → hipped;
--        cone|dome|onion → dome;
--        anything else (unknown, multi-valued such as 'hipped;flat' or 'many')
--          → no explicit class.
--      Untagged outlines use the default rule, untagged canopies are flat,
--      untagged parts inherit the class of the outline they lie in. The
--      default never emits dome.
--   3. All boundaries are polygonized into faces, as in building.sql. A face
--      takes height and class from the highest part on it, or from the
--      outline where no part covers it. Outline remnants under
--      roof_sliver_attach_m2 in an outline that has parts join the adjacent
--      part with the longest shared edge. Parts are never moved, however small.
--   4. A building or part that contains the midpoint of a mapped roof:edge or
--      roof:ridge (the smallest one) is its own mass and is split along those
--      lines only. It gets no generic lines.
--   5. Other faces of the same height and class that touch (roof_touch_eps_m)
--      form one mass. Above roof_mass_max_area_m2 or roof_mass_max_buildings
--      a cluster falls back to one mass per outline.
--   6. flat and dome masses are output exactly; flat masses from
--      roof_parapet_min_area_m2 get a parapet inset from the exact edge.
--      Gabled and hipped facets are computed on a closed and simplified copy
--      (roof_facet_close_m, roof_facet_simplify_m), then clipped to the exact
--      mass; the remainder joins the facet with the longest shared edge.
--      Where the copy leaves no facet, the exact mass is hipped instead.
--      A gabled copy that fills less than roof_gable_fill_min of its
--      oriented envelope becomes hipped.
--   7. Facets of one mass that share an edge give a ridge when their aspects
--      differ by roof_ridge_min_angle_deg or more, otherwise an edge.
--
-- Distances and areas in params are ground metres; metres() converts them
-- to map units. roof_long_axis returns long_m / short_m in CRS units: only
-- their ratio is used, and the gable centreline offset stays in CRS units
-- on purpose. Do not wrap those lengths in metres().

\i 'processing/sql/helper/metres.sql'
\i 'processing/sql/helper/geos_safe.sql'
\i 'processing/sql/params/params.sql'

SET work_mem = '256MB';

SELECT Find_SRID('public', 'building', 'geom') AS building_srid \gset

BEGIN;

DROP TABLE IF EXISTS roof_shape_line;
DROP TABLE IF EXISTS roof_facet;
DROP TABLE IF EXISTS roof_mass;
DROP TABLE IF EXISTS roof_parts;

-- ---------------------------------------------------------------------------
-- Helpers
-- ---------------------------------------------------------------------------

-- Long and short side of the oriented envelope, plus the unit vector of the
-- long side. Lengths are CRS units (see file header).
CREATE OR REPLACE FUNCTION pg_temp.roof_long_axis(g geometry)
RETURNS TABLE(long_m double precision, short_m double precision, ux double precision, uy double precision)
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    WITH r AS (
        SELECT ST_ExteriorRing(ST_OrientedEnvelope(g)) AS ring
    ), p AS (
        SELECT ST_PointN(ring, 1) AS p0, ST_PointN(ring, 2) AS p1, ST_PointN(ring, 3) AS p2 FROM r
    ), d AS (
        SELECT ST_Distance(p0, p1) AS a, ST_Distance(p1, p2) AS b, p0, p1, p2 FROM p
    )
    SELECT
        GREATEST(a, b),
        LEAST(a, b),
        CASE WHEN a >= b THEN (ST_X(p1) - ST_X(p0)) / NULLIF(a, 0) ELSE (ST_X(p2) - ST_X(p1)) / NULLIF(b, 0) END,
        CASE WHEN a >= b THEN (ST_Y(p1) - ST_Y(p0)) / NULLIF(a, 0) ELSE (ST_Y(p2) - ST_Y(p1)) / NULLIF(b, 0) END
    FROM d
$$;

-- Compass bearing of a vector (0 = north, clockwise), in [0, 360).
CREATE OR REPLACE FUNCTION pg_temp.roof_bearing(vx double precision, vy double precision)
RETURNS double precision
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT ((degrees(atan2(vx, vy)) + 360.0)::numeric % 360)::double precision
$$;

-- Explicit roof:shape, or NULL when the default rule (outlines) or the
-- containing outline (parts) has to decide.
CREATE OR REPLACE FUNCTION pg_temp.roof_tag_kind(shape_raw text)
RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE
        WHEN shape_raw IN ('flat', 'skillion') THEN 'flat'
        WHEN shape_raw IN (
            'gabled', 'gabled_height_moved', 'bellcast_gable',
            'saltbox', 'double_saltbox', 'quadruple_saltbox', 'gambrel', 'round'
        ) THEN 'gabled'
        WHEN shape_raw IN (
            'hipped', 'half-hipped', 'side_hipped', 'side_half-hipped', 'hipped-and-gabled',
            'pyramidal', 'mansard'
        ) THEN 'hipped'
        WHEN shape_raw IN ('cone', 'dome', 'onion') THEN 'dome'
        ELSE NULL
    END
$$;

-- Default class for an untagged outline. Thresholds are arguments because
-- psql variables are not expanded inside a function body.
CREATE OR REPLACE FUNCTION pg_temp.roof_default_kind(
    building text,
    area_m2 double precision,
    levels integer,
    n_attached integer,
    long_m double precision,
    short_m double precision,
    shed_max double precision,
    large_area double precision,
    large_levels integer,
    default_levels integer,
    hip_min integer,
    hip_max integer,
    elongation double precision
) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE
        WHEN building IN ('garage', 'garages', 'shed', 'carport', 'service', 'greenhouse', 'storage_tank', 'hut', 'kiosk')
            THEN 'flat'
        WHEN area_m2 < shed_max THEN 'flat'
        -- Gründerzeit rows and perimeter blocks: hipped, ridge along the street
        WHEN n_attached > 1
             AND COALESCE(levels, default_levels) BETWEEN hip_min AND hip_max
            THEN 'hipped'
        WHEN n_attached > 1 THEN 'flat'
        WHEN area_m2 >= large_area OR COALESCE(levels, default_levels) >= large_levels
            THEN 'flat'
        WHEN long_m / NULLIF(short_m, 0) >= elongation THEN 'gabled'
        ELSE 'hipped'
    END
$$;

-- Ridge axis of a rectangular-ish mass: a line through the envelope centre
-- along its long side. The offset uses CRS lengths from roof_long_axis.
CREATE OR REPLACE FUNCTION pg_temp.roof_gable_centreline(mass geometry)
RETURNS geometry
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT ST_SetSRID(ST_MakeLine(
        ST_Translate(ST_Centroid(ST_OrientedEnvelope(mass)), -ax.ux * ax.long_m, -ax.uy * ax.long_m),
        ST_Translate(ST_Centroid(ST_OrientedEnvelope(mass)),  ax.ux * ax.long_m,  ax.uy * ax.long_m)),
        ST_SRID(mass))
    FROM pg_temp.roof_long_axis(mass) AS ax
    WHERE ax.ux IS NOT NULL
$$;

-- Hipped roof: straight skeleton. One facet per boundary edge; aspect = bearing
-- from the facet's interior point to the nearest boundary point (= the edge it
-- drains to). Courtyard holes drain inwards. SFCGAL often returns SRID 0;
-- every predicate below uses the mass SRID. min_area is in map units.
CREATE OR REPLACE FUNCTION pg_temp.roof_hip_faces(mass geometry, min_area double precision)
RETURNS TABLE(facet geometry, aspect_deg double precision)
LANGUAGE plpgsql AS $$
DECLARE
    srid integer := ST_SRID(mass);
    ring geometry := ST_SetSRID(ST_Boundary(mass), srid);
    sk   geometry;
    f    geometry;
    p    geometry;
    cp   geometry;
BEGIN
    sk := ST_SetSRID(CG_StraightSkeleton(ST_ForcePolygonCCW(ST_Normalize(mass))), srid);
    -- ST_Polygonize is an aggregate: it must sit in a subquery, not in the FROM list of a function call
    FOR f IN
        SELECT ST_SetSRID(d.geom, srid)
        FROM (SELECT ST_Polygonize(ST_Union(ring, sk)) AS faces) AS s
        CROSS JOIN LATERAL ST_Dump(s.faces) AS d
        WHERE ST_GeometryType(d.geom) = 'ST_Polygon'
    LOOP
        -- polygonize also returns the courtyard hole as a face: keep faces inside the mass only
        p := ST_PointOnSurface(f);
        IF NOT ST_Covers(mass, p) OR ST_Area(f) < min_area THEN
            CONTINUE;
        END IF;
        cp := ST_ClosestPoint(ring, p);
        facet := f;
        aspect_deg := pg_temp.roof_bearing(ST_X(cp) - ST_X(p), ST_Y(cp) - ST_Y(p));
        RETURN NEXT;
    END LOOP;
END $$;

-- Gabled roof: the mass is split by its centreline into two planes, each draining to its side.
CREATE OR REPLACE FUNCTION pg_temp.roof_gable_faces(mass geometry)
RETURNS TABLE(facet geometry, aspect_deg double precision)
LANGUAGE plpgsql AS $$
DECLARE
    cl   geometry := pg_temp.roof_gable_centreline(mass);
    ax   record;
    c    geometry;
    p    geometry;
    pt   geometry;
    s    double precision;
    vx   double precision;
    vy   double precision;
BEGIN
    IF cl IS NULL THEN
        RETURN;
    END IF;
    SELECT * INTO ax FROM pg_temp.roof_long_axis(mass);
    c := ST_Centroid(ST_OrientedEnvelope(mass));
    FOR p IN
        SELECT d.geom
        FROM ST_Dump(ST_Split(mass, cl)) AS d
        WHERE ST_GeometryType(d.geom) = 'ST_Polygon'
    LOOP
        pt := ST_PointOnSurface(p);
        s := (ST_X(pt) - ST_X(c)) * -ax.uy + (ST_Y(pt) - ST_Y(c)) * ax.ux;
        IF s >= 0 THEN
            vx := -ax.uy; vy := ax.ux;
        ELSE
            vx := ax.uy; vy := -ax.ux;
        END IF;
        facet := ST_SetSRID(p, ST_SRID(mass));
        aspect_deg := pg_temp.roof_bearing(vx, vy);
        RETURN NEXT;
    END LOOP;
END $$;

-- Mapped roof:edge and roof:ridge lines split the mass. Aspect is the bearing
-- from the face's interior point to the nearest point on the outer eave, not
-- to a cut line and not to a hole. A hole is the area of a higher or other
-- part on top of this building; it is a ring of the boundary and becomes a
-- cut edge once a line end is pulled onto it.
--
-- ST_Snap only moves vertices onto existing vertices of the reference, so an
-- end that falls mid-edge (or a few millimetres short of one) never nodes.
-- Ends within tol of a ring are moved to the interpolated point on that ring,
-- and the ring is cut there with ST_LineSubstring so both share the coordinate.
-- Only the endpoints move; snapping the whole line onto a densified ring drags
-- intermediate vertices onto the wall. Lines whose midpoint lies outside the
-- mass are left out: they would close faces outside. min_area is in map units.
CREATE OR REPLACE FUNCTION pg_temp.roof_mapped_faces(
    mass geometry, lines geometry, tol double precision, min_area double precision
)
RETURNS TABLE(facet geometry, aspect_deg double precision)
LANGUAGE plpgsql AS $$
DECLARE
    srid integer := ST_SRID(mass);
    eave geometry := ST_SetSRID(ST_ExteriorRing(mass), srid);
    f geometry;
    p geometry;
    cp geometry;
BEGIN
    IF lines IS NULL OR ST_IsEmpty(lines) OR mass IS NULL OR ST_IsEmpty(mass) THEN
        RETURN;
    END IF;
    FOR f IN
        WITH rings AS (
            -- ST_Dump of a single linestring leaves path empty, so a ring
            -- number from path would be null and every later join on it would
            -- miss. A polygon without a hole is exactly that case.
            SELECT
                row_number() OVER () AS ring_no,
                ST_SetSRID(d.geom, srid) AS ring
            FROM ST_Dump(ST_Boundary(mass)) AS d
            WHERE ST_GeometryType(d.geom) = 'ST_LineString'
              AND NOT ST_IsEmpty(d.geom)
        ), raw AS (
            SELECT
                row_number() OVER () AS line_no,
                ST_SetSRID(d.geom, srid) AS geom
            FROM ST_Dump(lines) AS d
            WHERE ST_GeometryType(d.geom) = 'ST_LineString'
              AND NOT ST_IsEmpty(d.geom)
              AND ST_NPoints(d.geom) >= 2
              AND ST_Covers(mass, ST_LineInterpolatePoint(d.geom, 0.5))
        ), ends AS (
            SELECT r.line_no, 0 AS end_i, ST_StartPoint(r.geom) AS pt, r.geom
            FROM raw AS r
            UNION ALL
            SELECT r.line_no, ST_NPoints(r.geom) - 1, ST_EndPoint(r.geom), r.geom
            FROM raw AS r
        ), placed AS (
            SELECT
                e.line_no, e.end_i, e.geom, near_ring.ring_no,
                CASE WHEN near_ring.dist <= tol
                     THEN ST_LineLocatePoint(near_ring.ring, e.pt) END AS frac
            FROM ends AS e
            JOIN LATERAL (
                SELECT rg.ring_no, rg.ring, ST_Distance(e.pt, rg.ring) AS dist
                FROM rings AS rg
                ORDER BY ST_Distance(e.pt, rg.ring)
                LIMIT 1
            ) AS near_ring ON true
        ), adjusted AS (
            SELECT ST_SetPoint(
                ST_SetPoint(base.geom, 0, COALESCE(
                    (SELECT ST_LineInterpolatePoint(rg.ring, p0.frac)
                     FROM rings AS rg
                     WHERE rg.ring_no = p0.ring_no AND p0.frac IS NOT NULL),
                    ST_StartPoint(base.geom)
                )),
                ST_NPoints(base.geom) - 1,
                COALESCE(
                    (SELECT ST_LineInterpolatePoint(rg.ring, p1.frac)
                     FROM rings AS rg
                     WHERE rg.ring_no = p1.ring_no AND p1.frac IS NOT NULL),
                    ST_EndPoint(base.geom)
                )
            ) AS geom
            FROM (SELECT DISTINCT line_no, geom FROM placed) AS base
            JOIN placed AS p0 ON p0.line_no = base.line_no AND p0.end_i = 0
            JOIN placed AS p1 ON p1.line_no = base.line_no AND p1.end_i = ST_NPoints(base.geom) - 1
        ), fracs AS (
            SELECT DISTINCT ring_no, frac
            FROM placed
            WHERE frac IS NOT NULL AND frac > 0 AND frac < 1
        ), ordered AS (
            SELECT
                ring_no, frac,
                lag(frac) OVER (PARTITION BY ring_no ORDER BY frac) AS prev
            FROM fracs
        ), pieces AS (
            SELECT ST_LineSubstring(rg.ring, COALESCE(o.prev, 0), o.frac) AS geom
            FROM ordered AS o
            JOIN rings AS rg USING (ring_no)
            UNION ALL
            SELECT ST_LineSubstring(rg.ring, o.frac, 1)
            FROM ordered AS o
            JOIN rings AS rg USING (ring_no)
            WHERE o.frac = (SELECT max(fc.frac) FROM fracs AS fc WHERE fc.ring_no = o.ring_no)
            UNION ALL
            SELECT rg.ring
            FROM rings AS rg
            WHERE NOT EXISTS (SELECT 1 FROM fracs AS fc WHERE fc.ring_no = rg.ring_no)
            UNION ALL
            SELECT geom FROM adjusted
        ), bundle AS (
            SELECT ST_Collect(geom) AS geom
            FROM pieces
            WHERE geom IS NOT NULL AND NOT ST_IsEmpty(geom) AND ST_Length(geom) > 0
        )
        SELECT ST_SetSRID(d.geom, srid)
        FROM (
            SELECT ST_Polygonize(ST_UnaryUnion(geom)) AS faces
            FROM bundle
            GROUP BY geom
        ) AS built
        CROSS JOIN LATERAL ST_Dump(built.faces) AS d
        WHERE ST_GeometryType(d.geom) = 'ST_Polygon'
    LOOP
        p := ST_PointOnSurface(f);
        IF NOT ST_Covers(mass, p) OR ST_Area(f) < min_area THEN
            CONTINUE;
        END IF;
        cp := ST_ClosestPoint(eave, p);
        facet := f;
        aspect_deg := pg_temp.roof_bearing(ST_X(cp) - ST_X(p), ST_Y(cp) - ST_Y(p));
        RETURN NEXT;
    END LOOP;
END $$;

-- ---------------------------------------------------------------------------
-- 1) Outlines, parts and canopies with their exact geometry
-- ---------------------------------------------------------------------------

CREATE TEMP TABLE roof_src ON COMMIT DROP AS
WITH base AS (
    SELECT
        b.osm_type,
        b.osm_id,
        b.building,
        (b."building:part" IS NULL) AS is_outline,
        (COALESCE(b.building, '') = 'roof' OR COALESCE(b."building:part", '') = 'roof') AS is_canopy,
        b."roof:shape" AS shape_raw,
        b.height,
        b.layer,
        COALESCE(b."building:levels", ROUND(b.height / 3.0)::int) AS levels,
        ST_CollectionExtract(ST_MakeValid(b.geom), 3) AS geom
    FROM building AS b
    WHERE b.building IS NOT NULL OR b."building:part" IS NOT NULL
)
SELECT
    -- stable id: later tie-breaks and aggregate orders rely on it
    ROW_NUMBER() OVER (ORDER BY osm_type, osm_id, ST_AsEWKB(geom))::int AS src_id,
    building, is_outline, is_canopy, shape_raw, height, layer, levels,
    ST_SetSRID(geom, :building_srid) AS geom,
    pg_temp.roof_tag_kind(shape_raw) AS tag_kind,
    ST_Area(geom) / (metres(1) * metres(1)) AS area_m2
FROM base
WHERE geom IS NOT NULL AND NOT ST_IsEmpty(geom);

CREATE INDEX roof_src_geom_idx ON roof_src USING GIST (geom);
ANALYZE roof_src;

-- ---------------------------------------------------------------------------
-- 2) Class per outline (tag, canopy or default rule) and per part (tag,
--    canopy, or the outline it lies in)
-- ---------------------------------------------------------------------------

CREATE TEMP TABLE roof_src_kind ON COMMIT DROP AS
WITH attached AS (
    SELECT
        src_id,
        ST_ClusterDBSCAN(geom, metres(:'roof_touch_eps_m'::double precision), 1) OVER () AS cid
    FROM roof_src
    WHERE is_outline AND NOT is_canopy
), counted AS (
    SELECT src_id, COUNT(*) OVER (PARTITION BY cid) AS n_attached
    FROM attached
)
SELECT
    s.src_id,
    NULL::int AS outline_id,
    CASE
        WHEN s.tag_kind IS NOT NULL THEN s.tag_kind
        WHEN s.is_canopy THEN 'flat'
        ELSE pg_temp.roof_default_kind(
            s.building, s.area_m2, s.levels, COALESCE(c.n_attached, 1)::int, ax.long_m, ax.short_m,
            :'roof_shed_max_area_m2'::double precision,
            :'roof_large_min_area_m2'::double precision,
            :'roof_large_min_levels'::int,
            :'roof_default_levels'::int,
            :'roof_attached_hip_level_min'::int,
            :'roof_attached_hip_level_max'::int,
            :'roof_elongation_min'::double precision
        )
    END AS kind
FROM roof_src AS s
LEFT JOIN counted AS c USING (src_id)
CROSS JOIN LATERAL pg_temp.roof_long_axis(s.geom) AS ax
WHERE s.is_outline;

CREATE INDEX roof_src_kind_idx ON roof_src_kind (src_id);
ANALYZE roof_src_kind;

INSERT INTO roof_src_kind (src_id, outline_id, kind)
SELECT
    p.src_id,
    parent.src_id,
    COALESCE(
        p.tag_kind,
        CASE WHEN p.is_canopy THEN 'flat' END,
        parent.kind,
        pg_temp.roof_default_kind(
            p.building, p.area_m2, p.levels, 1, ax.long_m, ax.short_m,
            :'roof_shed_max_area_m2'::double precision,
            :'roof_large_min_area_m2'::double precision,
            :'roof_large_min_levels'::int,
            :'roof_default_levels'::int,
            :'roof_attached_hip_level_min'::int,
            :'roof_attached_hip_level_max'::int,
            :'roof_elongation_min'::double precision
        )
    )
FROM roof_src AS p
CROSS JOIN LATERAL pg_temp.roof_long_axis(p.geom) AS ax
LEFT JOIN LATERAL (
    SELECT o.src_id, k.kind
    FROM roof_src AS o
    JOIN roof_src_kind AS k USING (src_id)
    WHERE o.is_outline
      AND ST_Intersects(o.geom, ST_PointOnSurface(p.geom))
    ORDER BY o.area_m2, o.src_id
    LIMIT 1
) AS parent ON true
WHERE NOT p.is_outline;

CREATE INDEX roof_src_kind_outline_idx ON roof_src_kind (outline_id);
ANALYZE roof_src_kind;

-- ---------------------------------------------------------------------------
-- 3) Faces: every boundary cuts. Height and class come from the highest part
--    on the face, or from the outline where no part covers it.
-- ---------------------------------------------------------------------------

CREATE TEMP TABLE roof_face ON COMMIT DROP AS
WITH edges AS (
    SELECT ST_Union(ST_Boundary(geom) ORDER BY src_id) AS geom FROM roof_src
), raw AS (
    SELECT (ST_Dump(ST_Polygonize(geom))).geom AS geom FROM edges
)
SELECT
    ROW_NUMBER() OVER (ORDER BY ST_AsEWKB(ST_Normalize(geom)))::int AS face_id,
    ST_SetSRID(geom, :building_srid) AS geom,
    ST_SetSRID(ST_PointOnSurface(geom), :building_srid) AS pt
FROM raw;

CREATE INDEX roof_face_pt_idx ON roof_face USING GIST (pt);
ANALYZE roof_face;

-- Faces outside every building (enclosed courtyards) find no source and drop.
CREATE TEMP TABLE roof_face_attr ON COMMIT DROP AS
SELECT
    f.face_id,
    f.geom,
    top.src_id AS owner_id,
    top.is_outline,
    top.is_canopy,
    top.height,
    top.layer,
    top.kind,
    outl.src_id AS outline_id
FROM roof_face AS f
JOIN LATERAL (
    SELECT s.src_id, s.is_outline, s.is_canopy, s.height, s.layer, k.kind
    FROM roof_src AS s
    JOIN roof_src_kind AS k USING (src_id)
    WHERE ST_Intersects(s.geom, f.pt)
    ORDER BY s.is_outline, s.height DESC NULLS LAST, s.area_m2, s.src_id
    LIMIT 1
) AS top ON true
LEFT JOIN LATERAL (
    SELECT s.src_id
    FROM roof_src AS s
    WHERE s.is_outline AND ST_Intersects(s.geom, f.pt)
    ORDER BY s.area_m2, s.src_id
    LIMIT 1
) AS outl ON true;

CREATE INDEX roof_face_attr_geom_idx ON roof_face_attr USING GIST (geom);
ANALYZE roof_face_attr;

-- Remnants of an outline that has parts, too small to be a roof of their own:
-- they come from parts drawn slightly inside the outline and join the part
-- they share the longest edge with.
UPDATE roof_face_attr AS s
SET owner_id = n.owner_id,
    is_outline = false,
    is_canopy = n.is_canopy,
    height = n.height,
    layer = n.layer,
    kind = n.kind
FROM (
    SELECT DISTINCT ON (r.face_id)
        r.face_id, nb.owner_id, nb.is_canopy, nb.height, nb.layer, nb.kind
    FROM roof_face_attr AS r
    JOIN roof_face_attr AS nb
      ON NOT nb.is_outline
     AND nb.face_id <> r.face_id
     AND nb.geom && r.geom
     AND geos_safe_pred('intersects', nb.geom, r.geom)
    CROSS JOIN LATERAL (
        SELECT ST_Length(ST_CollectionExtract(ST_Intersection(nb.geom, r.geom), 2)) AS shared
    ) AS e
    WHERE r.is_outline
      AND ST_Area(r.geom) / (metres(1) * metres(1)) < :'roof_sliver_attach_m2'::double precision
      AND EXISTS (SELECT 1 FROM roof_src_kind AS k WHERE k.outline_id = r.owner_id)
      AND e.shared > 0
    ORDER BY r.face_id, e.shared DESC, nb.face_id
) AS n
WHERE s.face_id = n.face_id;

-- ---------------------------------------------------------------------------
-- 4) Mapped lines belong to the smallest building or part containing their
--    midpoint. That building is its own mass.
-- ---------------------------------------------------------------------------

CREATE TEMP TABLE roof_mapped_line ON COMMIT DROP AS
SELECT l.osm_type, l.osm_id, l.class, l.geom, own.src_id AS owner_id
FROM roof_lines AS l
JOIN LATERAL (
    SELECT s.src_id
    FROM roof_src AS s
    WHERE ST_Covers(s.geom, CASE WHEN ST_GeometryType(l.geom) = 'ST_LineString'
                                 THEN ST_LineInterpolatePoint(l.geom, 0.5) END)
    ORDER BY s.area_m2, s.src_id
    LIMIT 1
) AS own ON true
WHERE l.source = 'osm_feature'
  AND l.class IN ('edge', 'ridge')
  AND l.geom IS NOT NULL
  AND NOT ST_IsEmpty(l.geom);

CREATE INDEX roof_mapped_line_owner_idx ON roof_mapped_line (owner_id);

-- ---------------------------------------------------------------------------
-- 5) Masses: same height and class, touching. Marked buildings stay alone.
-- ---------------------------------------------------------------------------

CREATE TEMP TABLE roof_cl ON COMMIT DROP AS
SELECT
    f.face_id, f.kind, f.height, f.layer, f.is_canopy, f.geom,
    COALESCE(f.outline_id, f.owner_id) AS bkey,
    ST_ClusterDBSCAN(f.geom, metres(:'roof_touch_eps_m'::double precision), 1)
        OVER (PARTITION BY f.kind, f.height, f.layer) AS cid
FROM roof_face_attr AS f
WHERE NOT EXISTS (SELECT 1 FROM roof_mapped_line AS m WHERE m.owner_id = f.owner_id);

CREATE TEMP TABLE roof_cl_size ON COMMIT DROP AS
SELECT
    kind, height, layer, cid,
    COUNT(DISTINCT bkey) AS n_buildings,
    SUM(ST_Area(geom)) / (metres(1) * metres(1)) AS area_m2
FROM roof_cl
GROUP BY kind, height, layer, cid;

CREATE TEMP TABLE roof_mass_raw ON COMMIT DROP AS
SELECT
    c.kind, c.height, c.layer, NULL::int AS marked_id, bool_and(c.is_canopy) AS canopy,
    ST_UnaryUnion(ST_Collect(c.geom ORDER BY c.face_id)) AS geom
FROM roof_cl AS c
JOIN roof_cl_size AS n
  ON n.kind = c.kind AND n.height IS NOT DISTINCT FROM c.height
 AND n.layer IS NOT DISTINCT FROM c.layer AND n.cid = c.cid
GROUP BY
    c.kind, c.height, c.layer, c.cid,
    CASE
        WHEN n.n_buildings <= :'roof_mass_max_buildings'::int
         AND n.area_m2 <= :'roof_mass_max_area_m2'::double precision
        THEN NULL
        ELSE c.bkey
    END
UNION ALL
SELECT
    f.kind, f.height, f.layer, f.owner_id, bool_and(f.is_canopy),
    ST_UnaryUnion(ST_Collect(f.geom ORDER BY f.face_id))
FROM roof_face_attr AS f
WHERE EXISTS (SELECT 1 FROM roof_mapped_line AS m WHERE m.owner_id = f.owner_id)
GROUP BY f.kind, f.height, f.layer, f.owner_id;

CREATE TEMP TABLE roof_mass ON COMMIT DROP AS
SELECT
    ROW_NUMBER() OVER (
        ORDER BY r.kind, r.height, r.layer, r.marked_id, ST_AsEWKB(ST_Normalize(d.geom))
    )::int AS mass_id,
    r.kind, r.height, r.layer, r.marked_id, r.canopy,
    -- normalised ring start: the simplification below keeps the first vertex,
    -- so the start must not depend on the union's input order
    ST_SetSRID(ST_Normalize(d.geom), :building_srid) AS geom
FROM roof_mass_raw AS r
CROSS JOIN LATERAL ST_Dump(ST_CollectionExtract(ST_MakeValid(r.geom), 3)) AS d
WHERE ST_GeometryType(d.geom) = 'ST_Polygon'
  AND NOT ST_IsEmpty(d.geom);

CREATE INDEX roof_mass_geom_idx ON roof_mass USING GIST (geom);
CREATE INDEX roof_mass_id_idx ON roof_mass (mass_id);
ANALYZE roof_mass;

-- ---------------------------------------------------------------------------
-- 6) Surfaces per mass and generic lines
-- ---------------------------------------------------------------------------

CREATE TEMP TABLE roof_facet (
    facet_id   bigserial PRIMARY KEY,
    mass_id    integer NOT NULL,
    kind       text NOT NULL,
    aspect_deg double precision,
    geom       geometry NOT NULL
) ON COMMIT DROP;

CREATE TEMP TABLE roof_gen_line (
    class text NOT NULL,
    layer integer,
    geom  geometry NOT NULL
) ON COMMIT DROP;

CREATE INDEX roof_facet_mass_idx ON roof_facet (mass_id);

-- Merge facets under p_min_area (map units) into the neighbour they share the
-- longest edge with.
CREATE OR REPLACE FUNCTION pg_temp.roof_merge_slivers(p_mass integer, p_min_area double precision)
RETURNS integer
LANGUAGE plpgsql AS $$
DECLARE
    s   record;
    cur record;
    nb  record;
    n_merged integer := 0;
BEGIN
    FOR s IN
        SELECT facet_id FROM roof_facet
        WHERE mass_id = p_mass AND ST_Area(geom) < p_min_area
        ORDER BY ST_Area(geom), ST_AsEWKB(ST_Normalize(geom))
    LOOP
        SELECT facet_id, geom INTO cur FROM roof_facet WHERE facet_id = s.facet_id;
        IF NOT FOUND OR ST_Area(cur.geom) >= p_min_area THEN
            CONTINUE;
        END IF;
        SELECT f.facet_id, f.geom INTO nb
        FROM roof_facet AS f
        WHERE f.mass_id = p_mass AND f.facet_id <> cur.facet_id AND f.geom && cur.geom AND geos_safe_pred('intersects', f.geom, cur.geom)
        ORDER BY ST_Length(ST_Intersection(f.geom, cur.geom)) DESC, ST_AsEWKB(ST_Normalize(f.geom))
        LIMIT 1;
        IF NOT FOUND THEN
            CONTINUE;
        END IF;
        UPDATE roof_facet
        SET geom = (
            SELECT d.geom
            FROM ST_Dump(ST_Union(nb.geom, cur.geom)) AS d
            ORDER BY ST_Area(d.geom) DESC
            LIMIT 1
        )
        WHERE facet_id = nb.facet_id;
        DELETE FROM roof_facet WHERE facet_id = cur.facet_id;
        n_merged := n_merged + 1;
    END LOOP;
    RETURN n_merged;
END $$;

-- psql variables are not expanded inside DO. Thresholds below are map units.
CREATE TEMP TABLE _roof_const ON COMMIT DROP AS
SELECT
    metres(1) * metres(1) * :'roof_sliver_m2'::double precision AS sliver_area,
    metres(1) * metres(1) * :'roof_facet_min_m2'::double precision AS facet_min,
    metres(1) * metres(1) * :'roof_parapet_min_area_m2'::double precision AS parapet_min_area,
    metres(:'roof_parapet_inset_m'::double precision) AS parapet_inset,
    metres(:'roof_line_snap_m'::double precision) AS line_snap,
    metres(:'roof_facet_close_m'::double precision) AS facet_close,
    metres(:'roof_facet_simplify_m'::double precision) AS facet_simplify,
    metres(:'roof_skeleton_open_m'::double precision) AS skeleton_open,
    :'roof_gable_fill_min'::double precision AS gable_fill;

DO $$
DECLARE
    c record;
    m record;
    n_fail integer := 0;
    lines geometry;
    simp geometry;
    part geometry;
    k text;
BEGIN
    SELECT * INTO c FROM _roof_const;

    FOR m IN
        SELECT mass_id, kind, layer, marked_id, canopy, geom
        FROM roof_mass
        ORDER BY mass_id
    LOOP
        BEGIN
            IF m.kind IN ('flat', 'dome') THEN
                INSERT INTO roof_facet (mass_id, kind, aspect_deg, geom)
                VALUES (m.mass_id, m.kind, NULL, m.geom);

                IF m.kind = 'flat' AND m.marked_id IS NULL AND NOT m.canopy
                   AND ST_Area(m.geom) >= c.parapet_min_area THEN
                    INSERT INTO roof_gen_line (class, layer, geom)
                    SELECT 'parapet', m.layer, ST_SetSRID(d.geom, ST_SRID(m.geom))
                    FROM ST_Dump(ST_CollectionExtract(
                        ST_Boundary(ST_Buffer(m.geom, -c.parapet_inset, 'quad_segs=2 join=mitre')), 2
                    )) AS d
                    WHERE ST_GeometryType(d.geom) = 'ST_LineString'
                      AND NOT ST_IsEmpty(d.geom);
                END IF;

            ELSIF m.marked_id IS NOT NULL THEN
                SELECT ST_Collect(l.geom ORDER BY l.osm_type, l.osm_id, ST_AsEWKB(l.geom)) INTO lines
                FROM roof_mapped_line AS l
                WHERE l.owner_id = m.marked_id;
                INSERT INTO roof_facet (mass_id, kind, aspect_deg, geom)
                SELECT m.mass_id, m.kind, h.aspect_deg, h.facet
                FROM pg_temp.roof_mapped_faces(m.geom, lines, c.line_snap, c.facet_min) AS h;

            ELSE
                -- Facets only: close and simplify a copy. Clipping to the exact
                -- mass follows after the loop.
                simp := ST_CollectionExtract(ST_MakeValid(ST_SimplifyPreserveTopology(
                    ST_Normalize(ST_Buffer(ST_Buffer(m.geom, c.facet_close, 'quad_segs=2 join=mitre'),
                              -c.facet_close, 'quad_segs=2 join=mitre')),
                    c.facet_simplify
                )), 3);
                IF simp IS NULL OR ST_IsEmpty(simp) OR ST_Area(simp) < c.facet_min THEN
                    simp := m.geom;
                END IF;

                FOR part IN
                    SELECT ST_SetSRID(d.geom, ST_SRID(m.geom))
                    FROM ST_Dump(simp) AS d
                    WHERE ST_GeometryType(d.geom) = 'ST_Polygon'
                      AND ST_Area(d.geom) >= c.facet_min
                LOOP
                    k := m.kind;
                    IF k = 'gabled'
                       AND ST_Area(part) / NULLIF(ST_Area(ST_OrientedEnvelope(part)), 0) < c.gable_fill THEN
                        k := 'hipped';
                    END IF;
                    IF k = 'hipped' THEN
                        BEGIN
                            INSERT INTO roof_facet (mass_id, kind, aspect_deg, geom)
                            SELECT m.mass_id, 'hipped', h.aspect_deg, h.facet
                            FROM pg_temp.roof_hip_faces(part, c.facet_min) AS h;
                        EXCEPTION WHEN OTHERS THEN
                            -- SFCGAL rejects rings that touch in a point: shrink the
                            -- copy slightly so they separate (growing it back would
                            -- close the touch again); clipping restores the edge.
                            INSERT INTO roof_facet (mass_id, kind, aspect_deg, geom)
                            SELECT m.mass_id, 'hipped', h.aspect_deg, h.facet
                            FROM pg_temp.roof_hip_faces(
                                ST_CollectionExtract(ST_MakeValid(
                                    ST_Buffer(part, -c.skeleton_open, 'quad_segs=2 join=mitre')), 3),
                                c.facet_min) AS h;
                        END;
                    ELSE
                        INSERT INTO roof_facet (mass_id, kind, aspect_deg, geom)
                        SELECT m.mass_id, 'gabled', g.aspect_deg, g.facet
                        FROM pg_temp.roof_gable_faces(part) AS g;
                    END IF;
                END LOOP;

                -- A small mass whose simplified facets all fell under facet_min:
                -- hip the exact geometry and keep every facet.
                IF NOT EXISTS (SELECT 1 FROM roof_facet WHERE mass_id = m.mass_id) THEN
                    INSERT INTO roof_facet (mass_id, kind, aspect_deg, geom)
                    SELECT m.mass_id, 'hipped', h.aspect_deg, h.facet
                    FROM pg_temp.roof_hip_faces(m.geom, 0) AS h;
                END IF;

                IF EXISTS (SELECT 1 FROM roof_facet WHERE mass_id = m.mass_id AND kind = 'hipped') THEN
                    PERFORM pg_temp.roof_merge_slivers(m.mass_id, c.sliver_area);
                END IF;
            END IF;
        EXCEPTION WHEN OTHERS THEN
            n_fail := n_fail + 1;
            RAISE WARNING 'roof mass % (%) skipped: %', m.mass_id, m.kind, SQLERRM;
            DELETE FROM roof_facet WHERE mass_id = m.mass_id;
        END;
    END LOOP;
    RAISE NOTICE 'roof masses skipped: %', n_fail;
END $$;

-- Generic gabled and hipped facets were built on the simplified copy: clip
-- them to the exact mass, then give every uncovered remainder to the facet it
-- shares the longest edge with (the nearest facet if it touches none).
UPDATE roof_facet AS f
SET geom = ST_CollectionExtract(ST_MakeValid(ST_Intersection(f.geom, m.geom)), 3)
FROM roof_mass AS m
WHERE m.mass_id = f.mass_id
  AND m.marked_id IS NULL
  AND m.kind IN ('gabled', 'hipped');

DELETE FROM roof_facet WHERE geom IS NULL OR ST_IsEmpty(geom);

CREATE INDEX roof_facet_geom_idx ON roof_facet USING GIST (geom);
ANALYZE roof_facet;

CREATE TEMP TABLE roof_facet_union ON COMMIT DROP AS
SELECT f.mass_id, ST_UnaryUnion(ST_Collect(f.geom ORDER BY f.facet_id)) AS geom
FROM roof_facet AS f
JOIN roof_mass AS m
  ON m.mass_id = f.mass_id
 AND m.marked_id IS NULL
 AND m.kind IN ('gabled', 'hipped')
GROUP BY f.mass_id;

CREATE TEMP TABLE roof_rest ON COMMIT DROP AS
SELECT
    ROW_NUMBER() OVER (ORDER BY r.mass_id, ST_AsEWKB(ST_Normalize(d.geom)))::int AS rest_id,
    r.mass_id,
    ST_SetSRID(d.geom, :building_srid) AS geom
FROM (
    SELECT
        m.mass_id,
        ST_CollectionExtract(ST_MakeValid(ST_Difference(m.geom, u.geom)), 3) AS geom
    FROM roof_facet_union AS u
    JOIN roof_mass AS m USING (mass_id)
) AS r
CROSS JOIN LATERAL ST_Dump(r.geom) AS d
WHERE ST_GeometryType(d.geom) = 'ST_Polygon'
  AND ST_Area(d.geom) > 0;

ANALYZE roof_rest;

UPDATE roof_facet AS f
SET geom = ST_CollectionExtract(ST_MakeValid(ST_UnaryUnion(ST_Collect(f.geom, a.geom))), 3)
FROM (
    SELECT COALESCE(touch.facet_id, near.facet_id) AS facet_id, ST_Collect(r.geom ORDER BY r.rest_id) AS geom
    FROM roof_rest AS r
    LEFT JOIN LATERAL (
        SELECT f2.facet_id
        FROM roof_facet AS f2
        WHERE f2.mass_id = r.mass_id
          AND f2.geom && r.geom
          AND geos_safe_pred('intersects', f2.geom, r.geom)
        ORDER BY ST_Length(ST_CollectionExtract(ST_Intersection(ST_Boundary(f2.geom), ST_Boundary(r.geom)), 2)) DESC,
                 ST_Distance(ST_Centroid(f2.geom), ST_Centroid(r.geom)), f2.facet_id
        LIMIT 1
    ) AS touch ON true
    LEFT JOIN LATERAL (
        SELECT f2.facet_id
        FROM roof_facet AS f2
        WHERE f2.mass_id = r.mass_id
          AND touch.facet_id IS NULL
        ORDER BY ST_Distance(f2.geom, r.geom), f2.facet_id
        LIMIT 1
    ) AS near ON true
    WHERE COALESCE(touch.facet_id, near.facet_id) IS NOT NULL
    GROUP BY COALESCE(touch.facet_id, near.facet_id)
) AS a
WHERE f.facet_id = a.facet_id;

-- Ridge or edge where two facets of one generic mass meet.
INSERT INTO roof_gen_line (class, layer, geom)
SELECT
    CASE
        WHEN LEAST(abs(a.aspect_deg - b.aspect_deg), 360 - abs(a.aspect_deg - b.aspect_deg))
             >= :'roof_ridge_min_angle_deg'::double precision
        THEN 'ridge'
        ELSE 'edge'
    END,
    m.layer,
    ST_SetSRID(d.geom, :building_srid)
FROM roof_facet AS a
JOIN roof_mass AS m
  ON m.mass_id = a.mass_id
 AND m.marked_id IS NULL
 AND m.kind IN ('gabled', 'hipped')
JOIN roof_facet AS b
  ON b.mass_id = a.mass_id
 AND b.facet_id > a.facet_id
 AND a.geom && b.geom
 AND geos_safe_pred('intersects', a.geom, b.geom)
CROSS JOIN LATERAL ST_Dump(
    ST_LineMerge(ST_CollectionExtract(ST_Intersection(a.geom, b.geom), 2))
) AS d
WHERE ST_GeometryType(d.geom) = 'ST_LineString'
  AND ST_Length(d.geom) > 0;

-- Mapped lines without an own layer tag take the layer of the building they belong to.
UPDATE roof_lines AS l
SET layer = s.layer
FROM roof_mapped_line AS m
JOIN roof_src AS s ON s.src_id = m.owner_id
WHERE l.layer IS NULL
  AND s.layer IS NOT NULL
  AND l.source = 'osm_feature'
  AND l.osm_type = m.osm_type
  AND l.osm_id = m.osm_id;

INSERT INTO roof_lines (osm_type, osm_id, source, class, layer, geom)
SELECT
    'W',
    -ROW_NUMBER() OVER (ORDER BY g.class, ST_X(ST_StartPoint(g.geom)), ST_Y(ST_StartPoint(g.geom)), ST_AsEWKB(g.geom)),
    'generic',
    g.class,
    g.layer,
    g.geom
FROM roof_gen_line AS g
WHERE ST_Length(g.geom) > 0;

CREATE INDEX IF NOT EXISTS roof_lines_geom_idx ON roof_lines USING GIST (geom);

-- ---------------------------------------------------------------------------
-- 7) roof_parts: every roof surface
-- ---------------------------------------------------------------------------

-- shade: 0 for a facet facing the light, 1 for one facing away; NULL for
-- flat and dome.
CREATE TABLE roof_parts AS
SELECT
    o.direction,
    round((1 - (1 + cos(radians(o.direction - :'roof_light_azimuth_deg'::double precision))) / 2)::numeric, 3)::real AS shade,
    o.class,
    o.layer,
    o.geom
FROM (
    SELECT
        m.layer,
        CASE WHEN f.kind IN ('gabled', 'hipped')
             THEN ((round(f.aspect_deg)::int % 360) + 360) % 360
        END AS direction,
        f.kind AS class,
        ST_SetSRID(d.geom, :building_srid) AS geom
    FROM roof_facet AS f
    JOIN roof_mass AS m USING (mass_id)
    -- the overlays above leave vertices nanometres apart, on which GEOS relate
    -- predicates fail (side location conflict): merge them (< 1 mm)
    CROSS JOIN LATERAL ST_Dump(ST_CollectionExtract(ST_MakeValid(
        ST_RemoveRepeatedPoints(f.geom, metres(0.001))), 3)) AS d
    WHERE ST_GeometryType(d.geom) = 'ST_Polygon'
      AND NOT ST_IsEmpty(d.geom)
) AS o;

CREATE INDEX roof_parts_geom_idx ON roof_parts USING GIST (geom);

-- no layer after inheritance = layer 0 (the import keeps NULL for building
-- and roof_lines so that the inheritance above can see a missing tag)
UPDATE roof_lines SET layer = 0 WHERE layer IS NULL;
UPDATE roof_parts SET layer = 0 WHERE layer IS NULL;

COMMIT;
