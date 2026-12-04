-- free_space_islands.sql — islands that a morphological closing would swallow.
-- Included by highway_area_centerline_junctions.sql.
--
-- A plain closing (buffer +r, then −r) of road areas equals an opening of the free
-- space between them: corners of the free space get rounded (wanted: kerb radii),
-- but every part of it narrower than 2r disappears (unwanted: medians, islands).
--
-- free_space_islands() returns those parts so the caller can punch them out of the
-- plainly closed area. The free space inside win (win minus road) is split into
-- connected parts; a part is an island when
--   w_min / 2 <= inscribed radius < r   and   area >= a_min.
-- Narrower or smaller parts stay filled (slivers between imprecise widths), wider
-- parts survive the plain closing anyway. Each island is opened (shrink, then grow)
-- with max(rho_min, alpha × inscribed radius), which rounds its tips and drops
-- spikes narrower than that.
--
-- road should contain all road areas within win, also those of neighbouring roads
-- outside the area the result is used for, so a median that continues there is
-- judged by its real width. win should reach about 2r beyond that area.
--
-- All lengths in CRS units (convert with metres()), a_min in CRS units².
-- Returns a (multi)polygon, empty when there are no islands.

DROP FUNCTION IF EXISTS free_space_islands(geometry, geometry, double precision,
    double precision, double precision, double precision, double precision, integer);

CREATE FUNCTION free_space_islands(
    road geometry,
    win geometry,
    r double precision,
    w_min double precision,
    a_min double precision,
    rho_min double precision,
    alpha double precision,
    quad_segs integer DEFAULT 16
)
RETURNS geometry
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
AS $$
    WITH free AS (
        SELECT d.geom AS part
        FROM ST_Dump(
            ST_CollectionExtract(
                ST_Difference(win, COALESCE(road, ST_GeomFromText('POLYGON EMPTY', ST_SRID(win)))),
                3
            )
        ) d
    ),
    measured AS (
        SELECT part, (ST_MaximumInscribedCircle(part)).radius AS rad
        FROM free
        WHERE ST_Area(part) >= a_min
    ),
    opened AS (
        SELECT ST_Buffer(
                   ST_Buffer(part, -GREATEST(rho_min, alpha * rad), 'quad_segs=' || quad_segs),
                   GREATEST(rho_min, alpha * rad),
                   'quad_segs=' || quad_segs
               ) AS geom
        FROM measured
        WHERE rad >= w_min / 2.0
          AND rad < r
    )
    SELECT COALESCE(
        ST_CollectionExtract(ST_UnaryUnion(ST_Collect(geom)), 3),
        ST_GeomFromText('POLYGON EMPTY', ST_SRID(win))
    )
    FROM opened
    WHERE NOT ST_IsEmpty(geom);
$$;
