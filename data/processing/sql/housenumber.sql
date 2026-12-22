-- Move house numbers uniformly a little into the building area

-- Union per connected cluster of building parts instead of one city-wide
-- ST_Union: same dumped polygons (clusters never touch each other), but the
-- union cost no longer grows superlinearly with the extract size.
WITH clustered AS (
    SELECT
        geom,
        ST_ClusterDBSCAN(geom, 0, 1) OVER () AS cluster_id
    FROM building_parts
),
inner_boundary AS (
    SELECT
        ST_Boundary(ST_Buffer((ST_Dump(ST_Union(geom))).geom, metres(-2))) AS inner_edge
    FROM clustered
    GROUP BY cluster_id
),
-- a house number within reach of several blocks moves to the nearest edge
-- (UPDATE ... FROM would otherwise pick an arbitrary match)
housenumbers_to_move AS (
    SELECT DISTINCT ON (housenumber.osm_id)
        housenumber.osm_id AS housenumber_id,
        inner_boundary.inner_edge,
        ST_ClosestPoint(inner_boundary.inner_edge, housenumber.geom) AS new_point
    FROM housenumber
    JOIN inner_boundary
        ON ST_DWithin(inner_boundary.inner_edge, housenumber.geom, metres(3.5))
    ORDER BY
        housenumber.osm_id,
        ST_Distance(inner_boundary.inner_edge, housenumber.geom),
        ST_AsEWKB(ST_ClosestPoint(inner_boundary.inner_edge, housenumber.geom))
)
UPDATE housenumber
SET geom = move_hn.new_point
FROM housenumbers_to_move move_hn
WHERE housenumber.osm_id = move_hn.housenumber_id;

-- building_parts (building.sql): this is its last consumer.
DROP TABLE IF EXISTS building_parts;
