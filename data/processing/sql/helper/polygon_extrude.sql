----------------------------------------------------------------------
-- helper/polygon_extrude.sql
--
-- polygon_extrude(geom, dx, dy): 2D footprint of a polygon swept along
-- the vector (dx, dy) in map units, e.g. a shade cast by an extruded
-- building or platform.
--
-- The footprint is polygon + translated polygon + the swept strips of all
-- edges facing the sweep direction (with CCW exterior / CW interior rings,
-- the outward normal of edge p1->p2 is (y2 - y1, x1 - x2)). A chain of
-- consecutive facing edges is monotone across the sweep direction, so its
-- swept strip is a simple polygon.
-- Shortcuts: no sweep for a zero vector; the sweep of a convex polygon is
-- the convex hull of both copies.
--
-- Expects a valid single polygon (callers ST_Dump / ST_MakeValid first).
-- Used by building.sql (building_shade) and platform.sql (platform_shade).
----------------------------------------------------------------------

CREATE OR REPLACE FUNCTION polygon_extrude(g geometry, dx double precision, dy double precision)
RETURNS geometry
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
AS $$
    WITH src AS (
        SELECT ST_ForcePolygonCCW(g) AS geom
    )
    SELECT CASE
        WHEN dx = 0 AND dy = 0 THEN
            (SELECT geom FROM src)
        WHEN ST_NumInteriorRings(g) = 0
            AND ST_Area(ST_ConvexHull(g)) - ST_Area(g) < 1e-6 * ST_Area(g)
        THEN
            (SELECT ST_ConvexHull(ST_Collect(geom, ST_Translate(geom, dx, dy))) FROM src)
        ELSE (
            WITH edges AS (
                SELECT
                    s.path[1] AS ring,
                    s.path[2] AS idx,
                    ST_StartPoint(s.geom) AS p1,
                    ST_EndPoint(s.geom) AS p2
                FROM src
                CROSS JOIN LATERAL ST_DumpSegments(src.geom) s
            ),
            edge_facing AS (
                SELECT
                    *,
                    (ST_Y(p2) - ST_Y(p1)) * dx + (ST_X(p1) - ST_X(p2)) * dy > 0 AS facing
                FROM edges
            ),
            edge_chains AS (
                -- number the runs of consecutive facing edges per ring
                SELECT
                    *,
                    SUM(CASE WHEN facing AND NOT COALESCE(prev_facing, false) THEN 1 ELSE 0 END)
                        OVER (PARTITION BY ring ORDER BY idx) AS chain
                FROM (
                    SELECT *, LAG(facing) OVER (PARTITION BY ring ORDER BY idx) AS prev_facing
                    FROM edge_facing
                ) e
            ),
            chain_lines AS (
                SELECT
                    ST_MakeLine(array_agg(p1 ORDER BY idx) || (array_agg(p2 ORDER BY idx DESC))[1]) AS geom
                FROM edge_chains
                WHERE facing
                GROUP BY ring, chain
            ),
            pieces AS (
                SELECT geom FROM src
                UNION ALL
                SELECT ST_Translate(geom, dx, dy) FROM src
                UNION ALL
                SELECT
                    ST_MakePolygon(ST_AddPoint(ST_MakeLine(geom, ST_Reverse(ST_Translate(geom, dx, dy))), ST_StartPoint(geom)))
                FROM chain_lines
            )
            -- the union leaves vertices nanometres apart, on which GEOS relate
            -- predicates fail (side location conflict): merge them (< 1 mm)
            SELECT ST_MakeValid(ST_RemoveRepeatedPoints(
                ST_MakeValid(ST_UnaryUnion(ST_Collect(geom))), metres(0.001)))
            FROM pieces
        )
    END
$$;
