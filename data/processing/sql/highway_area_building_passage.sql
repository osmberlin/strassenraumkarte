-- highway_area_building_passage.sql — highway areas clipped to building outlines
-- for drawing over buildings (passages and remnants that still lie under an
-- outline after the path-centerline building clip).
--
-- Depends on: highway_area (after highway_area_fringe.sql); building (outlines
--             and height from building.sql).
-- Output:     highway_area_building_passage — same attributes as highway_area,
--             geom = intersection with building outlines (not building=roof,
--             not building parts). tid is added later by render_prepare.sql.

DROP TABLE IF EXISTS highway_area_building_passage;

DO $$
DECLARE
    cols text;
BEGIN
    SELECT string_agg(format('ha.%I', column_name), ', ' ORDER BY ordinal_position)
    INTO cols
    FROM information_schema.columns
    WHERE table_schema = 'public'
      AND table_name = 'highway_area'
      AND column_name NOT IN ('geom', 'tid');

    EXECUTE format($f$
        CREATE TABLE highway_area_building_passage AS
        SELECT
            %s,
            ST_SetSRID(d.geom, ST_SRID(ha.geom)) AS geom
        FROM highway_area ha
        JOIN building b
          ON b.building IS NOT NULL
         AND b.building IS DISTINCT FROM 'roof'
         AND b."building:part" IS NULL
         AND b.geom && ha.geom
         AND ST_Intersects(b.geom, ha.geom)
        CROSS JOIN LATERAL ST_Dump(
            ST_CollectionExtract(
                ST_MakeValid(ST_Intersection(ha.geom, b.geom)),
                3
            )
        ) AS d
        WHERE ST_GeometryType(d.geom) = 'ST_Polygon'
          AND NOT ST_IsEmpty(d.geom)
    $f$, cols);
END
$$;

CREATE INDEX highway_area_building_passage_geom_idx
    ON highway_area_building_passage USING GIST (geom);

ANALYZE highway_area_building_passage;
