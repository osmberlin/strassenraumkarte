/**
 * Tile archive: label tables, source id and zoom range.
 *
 * Everything the QGIS style draws besides labels is derived from the compiled style
 * (`src/qgis/compile.ts` → `scripts/export.ts`); only the label tables are listed by hand.
 */

export type LabelLayerDef = {
  /** Source-layer id */
  id: string
  /** PostGIS table */
  table: string
  /** Optional SQL WHERE (no leading WHERE) */
  filter?: string
  /** SELECT columns besides geom (quoted as needed) */
  columns: string[]
  /** Areas get one label, at the centroid; `inside`: moved into the area if needed. */
  area?: 'centroid' | 'inside'
  /** Lines get one label, in the middle of the whole line; lowest zoom it is shown at. */
  line?: (row: Record<string, unknown>) => number
}

export const LABEL_LAYERS: LabelLayerDef[] = [
  {
    // Point labels only — QGIS `housenumber` layer (addr:housenumber).
    id: 'housenumber',
    table: 'housenumber',
    columns: ['osm_id', '"addr:housenumber"'],
  },
  {
    id: 'label_highway',
    table: 'label_highway',
    columns: ['name', 'class', 'zoom'],
    line: (row) => (row.zoom === 'high' ? 16 : 15),
  },
  {
    id: 'label_waterway',
    table: 'label_waterway',
    // `waterway` drives QGIS colour / buffer swap (stream vs river).
    columns: ['name', 'waterway'],
    line: () => 15,
  },
  {
    // Named water polygons — separate from wetland / dissolved fill layers.
    id: 'label_water_body',
    area: 'inside',
    table: 'water_body',
    filter: "name IS NOT NULL AND name <> ''",
    columns: ['osm_id', 'name', '"natural"', 'water', 'ST_Area(geom) AS area'],
  },
  {
    id: 'place_node',
    table: 'place_node',
    filter: "name IS NOT NULL AND name <> ''",
    columns: ['osm_id', 'place', 'name'],
  },
  {
    id: 'place_polygon',
    area: 'centroid',
    table: 'place_polygon',
    filter: "name IS NOT NULL AND name <> ''",
    columns: ['osm_id', 'place', 'name', 'ST_Area(geom) AS area'],
  },
  {
    id: 'label_landuse',
    area: 'inside',
    table: 'landuse',
    filter: "name IS NOT NULL AND name <> ''",
    columns: ['osm_id', 'class', 'name', 'ST_Area(geom) AS area'],
  },
  // Street furniture: capacity, hydrant size, reference numbers.
  {
    id: 'label_feature_node',
    table: 'feature_node',
    filter: "capacity IS NOT NULL OR ref IS NOT NULL OR diameter IS NOT NULL",
    columns: ['class', 'access', 'capacity', 'ref', 'diameter'],
  },
  {
    id: 'label_feature_polygon',
    area: 'centroid',
    table: 'feature_polygon',
    filter: "capacity IS NOT NULL OR ref IS NOT NULL",
    columns: ['class', 'access', 'capacity', 'ref'],
  },
  { id: 'label_tree', table: 'tree', filter: 'ref IS NOT NULL', columns: ['ref'] },
]

export const SOURCE_ID = 'strassenraumkarte'

/** Zoom range of the archive; MapLibre overzooms z18 tiles up to `MAP_MAX_ZOOM`. */
export const SOURCE_MINZOOM = 15
export const SOURCE_MAXZOOM = 18

export const MAP_MIN_ZOOM = SOURCE_MINZOOM
export const MAP_MAX_ZOOM = 20
