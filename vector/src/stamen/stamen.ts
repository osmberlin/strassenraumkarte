/**
 * Compromises of Stamen's vector styles (docs/stamen-styles.md). The data comes from
 * `scripts/stamen-data.py`, colours and sizes from the open source code of the old raster styles
 * (github.com/stamen/terrain-classic, toner-carto, watercolor; ISC licence).
 */
import type { LayerSpecification, StyleSpecification } from 'maplibre-gl'

import type { AddImage, Card } from '../features/cards'

const DATA = {
  harz: new URL('./data/harz.json', import.meta.url).href,
  coarse: new URL('./data/harz-coarse.json', import.meta.url).href,
  city: new URL('./data/city.json', import.meta.url).href,
}
/** A little inside the data, so that its end never shows. */
const HARZ: [number, number, number, number] = [10.37, 51.665, 10.97, 51.915]
const CITY: [number, number, number, number] = [13.4125, 52.4873, 13.4445, 52.5017]
/** Small extracts next to the page (`public/stamen/README.md`): original raster tiles of Stamen, and elevation. */
const BASE = typeof location === 'undefined' ? '/' : new URL('.', location.href).href
const tiles = (folder: string, type: 'png' | 'jpg', zooms: [number, number], bounds: [number, number, number, number]) => ({
  tiles: [`${BASE}stamen/${folder}/{z}/{x}/{y}.${type}`], tileSize: 256, minzoom: zooms[0], maxzoom: zooms[1], bounds,
})
const OSM: [string, string] = ['Data © OpenStreetMap contributors (ODbL)', 'https://www.openstreetmap.org/copyright']
const TERRAIN_POST: [string, string] = ['Stamen: Terrain behind the scenes', 'https://stamen.com/stamen-x-stadia-series-terrain-behind-the-scenes/']
const VECTOR_POST: [string, string] = ['Stamen: harnessing modern vector cartography', 'https://stamen.com/stamen-x-stadia-harnessing-modern-vector-cartography/']

/** The new properties are unknown to the types of the released version. */
const style = (background: string, layers: object[]): StyleSpecification => ({
  version: 8,
  sources: {
    ...Object.fromEntries(Object.entries(DATA).filter(([id]) => JSON.stringify(layers).includes(`"${id}"`)).map(([id, data]) => [id, { type: 'geojson' as const, data }])),
    ...(JSON.stringify(layers).includes('"dem"') ? { dem: { type: 'raster-dem' as const, encoding: 'terrarium' as const, ...tiles('dem', 'png', [10, 10], HARZ) } } : {}),
  },
  layers: [{ id: 'background', type: 'background', paint: { 'background-color': background } }, ...layers.map((l, i) => ({ id: `layer-${i}`, ...l }))] as LayerSpecification[],
})
/** The original map, as its server delivered it. A tile of zoom 14 has its natural size at zoom 13 of MapLibre. */
const raster = (folder: 'terrain' | 'toner' | 'watercolor', zooms: [number, number], bounds: [number, number, number, number], paint = {}): StyleSpecification => ({
  version: 8,
  sources: { raster: { type: 'raster', ...tiles(folder, folder === 'watercolor' ? 'jpg' : 'png', zooms, bounds) } },
  layers: [
    { id: 'background', type: 'background', paint: { 'background-color': '#fff' } },
    { id: 'raster', type: 'raster', source: 'raster', paint: { 'raster-fade-duration': 0, ...paint } },
  ],
})
const is = (...classes: string[]) => ['in', ['get', 'class'], ['literal', classes]]
/** Doubles with each zoom level, like everything on the ground. */
const ground = (px: number, zoom: number) => ['interpolate', ['exponential', 2], ['zoom'], zoom - 4, px / 16, zoom + 4, px * 16]
/** For blur and glow: `px` at `zoom`, `factor` times more per level. With one width for all levels small shapes dissolve when zoomed out, and the effect gets lost when zoomed in. */
const grow = (px: number, zoom: number, factor: number) => ['interpolate', ['exponential', factor], ['zoom'], zoom - 4, px / factor ** 4, zoom + 4, px * factor ** 4]
const soft = (px: number) => grow(px, 9.3, 1.5)
const brush = (px: number) => grow(px, 14.9, 1.5)
const byZoom = (...stops: number[]) => ['interpolate', ['linear'], ['zoom'], ...stops]

const STADIA = (name: string): [string, string] => [`Stadia: the style of today (stamen_${name}.json)`, `https://tiles.stadiamaps.com/styles/stamen_${name}.json`]
const LICENCE: [string, string] = ['Original map tiles by Stamen Design, CC BY 4.0', 'https://maps.stamen.com/stadia-partnership/']
const ORIGINAL_TONER: [string, string][] = [
  LICENCE,
  ['… tiles from the Internet Archive, 24 January 2022', 'https://web.archive.org/web/20220124202458/https://stamen-tiles-c.a.ssl.fastly.net/toner/14/8803/5375.png'],
]
const ORIGINAL_TERRAIN: [string, string][] = [
  LICENCE,
  ['… tiles from the Internet Archive, 7 July 2022', 'https://web.archive.org/web/20220707164813/https://stamen-tiles-b.a.ssl.fastly.net/terrain/10/542/339.png'],
  ['Elevation: EU-DEM, produced using Copernicus data and information funded by the European Union, tiles by Mapzen', 'https://registry.opendata.aws/terrain-tiles/'],
]

// Terrain ---------------------------------------------------------------------------------------
const LAND = '#dee0be'
const COVER = { farmland: '#e4e5b9', grass: '#ccdcae', wood: '#9cb686', urban: '#ededed' }
const cover = (colours: Record<string, string>) => ['match', ['get', 'class'], ...Object.entries(colours).flat(), LAND]
const lakes = { type: 'fill', source: 'harz', filter: is('water'), paint: { 'fill-color': '#99b3cc' } }

const AREAS = Object.keys(COVER).filter((c) => c !== 'urban')
const URBAN = (stops: number[]) => ['interpolate', ['exponential', 1.5], ['zoom'], ...stops]
const glow = (...stops: number[]) => ({
  type: 'line', source: 'harz', filter: is(...AREAS), layout: { 'line-cap': 'round', 'line-join': 'round' },
  paint: { 'line-color': cover(COVER), 'line-width': byZoom(...stops), 'line-blur': byZoom(...stops), 'line-opacity': 0.8 },
})
/** Structure and numbers of `stamen_terrain.json` at Stadia, read in December 2026; the colours are those of the raster map. */
const glowLayers = [
  { type: 'fill', source: 'harz', filter: is(...AREAS), paint: { 'fill-color': cover(COVER), 'fill-antialias': false } },
  glow(7, 5, 9, 8, 10, 12),
  glow(7, 5, 9, 10, 10, 15),
  { type: 'fill', source: 'harz', filter: is('urban'), paint: { 'fill-color': COVER.urban, 'fill-antialias': false } },
  { type: 'line', source: 'harz', filter: is('urban'), paint: { 'line-color': COVER.urban, 'line-width': URBAN([7, 1, 12, 18, 18, 30]), 'line-blur': URBAN([7, 1, 12, 6, 18, 10]) } },
]
const NONE = 'hsla(0, 0%, 0%, 0)'
const hillshade = {
  type: 'hillshade', source: 'dem',
  paint: { 'hillshade-exaggeration': 0.6, 'hillshade-illumination-direction': 300, 'hillshade-shadow-color': '#404040', 'hillshade-highlight-color': NONE, 'hillshade-accent-color': NONE },
}

const FADE = byZoom(9.5, 0, 11.5, 1)
/** `fill-opacity` of both land covers in `stamen_terrain.json`. */
const FADE_TODAY = { coarse: byZoom(0, 0.7, 11.99, 0.5, 12, 0), detailed: byZoom(7, 0.6, 12, 0.8) }
const coarse = { type: 'fill', source: 'coarse', paint: { 'fill-color': cover(COVER), 'fill-antialias': false } }
const detailed = { type: 'fill', source: 'harz', filter: ['!=', ['get', 'class'], 'water'], paint: { 'fill-color': cover(COVER), 'fill-antialias': false } }
/** The detailed dataset as one complete picture: land below, then all classes, lakes on top. */
const detailedPicture = {
  type: 'fill', source: 'harz', layout: { 'fill-sort-key': ['match', ['get', 'class'], 'land', 0, 'water', 2, 1] },
  paint: { 'fill-color': cover({ ...COVER, water: '#99b3cc' }), 'fill-antialias': false, 'fill-layer-opacity': FADE },
}
const faded = (layer: { paint: object }, opacity: unknown) => ({ ...layer, paint: { ...layer.paint, 'fill-opacity': opacity } })

// Toner -----------------------------------------------------------------------------------------
const roadWidth = (major: number, minor: number) => ['match', ['get', 'class'], 'major', major, minor]
const tonerRoads = (extra: number) => ({
  type: 'line', source: 'city', filter: is('major', 'minor'), layout: { 'line-cap': 'round', 'line-join': 'round', 'line-sort-key': roadWidth(1, 0) },
  paint: {
    'line-color': extra ? '#fff' : ['match', ['get', 'class'], 'major', '#000', '#999'],
    'line-width': byZoomExpression([14, roadWidth(3 + extra, 1 + extra)], [16, roadWidth(9 + extra, 3 + extra)], [18, roadWidth(26 + extra, 12 + extra)]),
  },
})
function byZoomExpression(...stops: [number, unknown][]) {
  return ['interpolate', ['exponential', 1.6], ['zoom'], ...stops.flat()]
}
const tonerWater = { type: 'fill', source: 'city', filter: is('water'), paint: { 'fill-color': '#000' } }
const tonerLabels = (layout: object) => ({
  type: 'symbol', source: 'city', filter: ['all', is('major', 'minor'), ['!=', ['get', 'name'], '']],
  layout: {
    'symbol-placement': 'line', 'symbol-spacing': 200, 'symbol-sort-key': roadWidth(0, 1), 'text-field': ['get', 'name'], 'text-font': ['DejaVu Sans Bold'],
    'text-size': byZoomExpression([14, 9], [16, 12], [18, 17]), 'text-max-angle': 30, ...layout,
  },
  paint: { 'text-color': '#000', 'text-halo-color': '#fff', 'text-halo-width': 2 },
})
/** `text-offset` of the street names in `stamen_toner.json` from zoom 15 to 17. */
const ABOVE = [0, -0.8]
const tonerStreets = [tonerWater, tonerRoads(3), tonerRoads(0)]
const tonerPatterns = (paint: object) => [
  { type: 'fill', source: 'city', filter: is('green'), paint: { 'fill-pattern': 'halftone', 'fill-antialias': false, ...paint } },
  tonerWater,
  { type: 'fill', source: 'city', filter: is('building'), paint: { 'fill-pattern': 'stripe', ...paint } },
  { type: 'line', source: 'city', filter: is('building'), paint: { 'line-color': '#777', 'line-width': 0.5 } },
  tonerRoads(3),
  tonerRoads(0),
]

// Watercolor ------------------------------------------------------------------------------------
/** Colours of the raster map, a little lighter: the paper on top makes them darker. */
const PAINT = { ground: '#efcbb3', green: '#8fe0a4', building: '#c9aab0', water: '#3fc0cb', minor: '#ffffff', major: '#ffc62e' }
const cityRoad = (name: 'major' | 'minor', px: number, paint: object) => ({
  type: 'line', source: 'city', filter: is(name), layout: { 'line-cap': 'round', 'line-join': 'round' },
  paint: { 'line-color': PAINT[name], 'line-width': ground(px, 15.5), ...paint },
})
const cityArea = (name: 'green' | 'building' | 'water', paint: object) => ({ type: 'fill', source: 'city', filter: is(name), paint: { 'fill-color': PAINT[name], 'fill-antialias': false, ...paint } })
/** Free paper around an area. */
const seam = (name: 'green' | 'water', paint: object) => ({ type: 'line', source: 'city', filter: is(name), layout: { 'line-join': 'round' }, paint: { 'line-color': '#fff', 'line-width': ground(9, 15.5), ...paint } })
const paper = { type: 'fill', source: 'sheet', paint: { 'fill-pattern': 'paper', 'fill-layer-blend': 'multiply' } }
const withPaper = (s: StyleSpecification): StyleSpecification => ({
  ...s,
  sources: { ...s.sources, sheet: { type: 'geojson', data: { type: 'Polygon', coordinates: [[[13.3, 52.4], [13.6, 52.4], [13.6, 52.6], [13.3, 52.6], [13.3, 52.4]]] } } },
})
/** Darker edges with what exists: a blurred line on the outline. */
const darkEdge = (name: 'green' | 'building' | 'water', colour: string) => ({ type: 'line', source: 'city', filter: is(name), paint: { 'line-color': colour, 'line-width': brush(4), 'line-blur': brush(4), 'line-opacity': 0.7 } })
const rough = (kind: 'fill' | 'line', blur: number, roughness: number, shade: number) => ({
  [`${kind}-layer-blur`]: brush(blur), [`${kind}-layer-blur-mode`]: 'rough', [`${kind}-layer-roughness`]: roughness, [`${kind}-layer-edge-shade`]: shade,
})

export const EXAMPLES: Card[] = [
  {
    id: 'soft-landcover',
    title: 'Terrain: soft edges between forest and field',
    text: 'Look at the towns and the clearings in the forest. In the raster map, forest, field and town flow into each other as in a photo that is a little out of focus. In the vector style, each shape keeps its hard corners and gets a rim that makes it larger. On the right, one blur of the whole layer does the same as in the raster map.',
    notes: [
      ['Original', '`agg-stack-blur(5,5)` in Mapnik: the finished layer was blurred like a photo.'],
      ['Article and today', 'No blur of a layer in MapLibre, so two blurred lines are drawn along the edges of each area. The style that Stadia serves in December 2026 still works like this, with 5 layers for this part. The middle map uses its numbers.'],
      ['With our patch', 'One layer with `fill-layer-blur`. It can also change with the zoom, which the original could not do.'],
      ['Not shown', 'Streets, borders and names of the original are left out in the other two maps. The raster map exists for whole zoom levels only, so it gets coarse when you zoom in.'],
    ],
    links: [TERRAIN_POST, STADIA('terrain'), ...ORIGINAL_TERRAIN, OSM],
    options: { center: [10.72, 51.795], zoom: 9.3, minZoom: 9.1, maxZoom: 13, maxBounds: HARZ },
    sides: [
      { name: 'Original raster map, 2022', lib: 'released', raster: true, style: raster('terrain', [10, 10], HARZ) },
      { name: 'Vector style of today: lines along the edges', lib: 'released', style: style(LAND, [...glowLayers, hillshade, lakes]) },
      { name: 'Patched: fill-layer-blur', lib: 'patched', style: style(LAND, [
        { type: 'fill', source: 'harz', filter: is(...Object.keys(COVER)), paint: { 'fill-color': cover(COVER), 'fill-antialias': false, 'fill-layer-blur': soft(3.6) } },
        hillshade, lakes,
      ]) },
    ],
  },
  {
    id: 'crossfade',
    title: 'Terrain: fade from a coarse to a detailed dataset',
    text: 'Up to zoom 12, Terrain draws a detailed land cover over a coarse one. Left, both are transparent all the time: the forest is pale, the coarse shapes shine through, and at zoom 12 they vanish in one step. Right, the detailed map fades in as one finished picture: the forest keeps its colour, and nothing is left of the coarse shapes at the end. Zoom from 9.5 to 12.5 to see it.',
    notes: [
      ['Article and today', 'The opacity of both datasets is tuned per zoom level. The left map uses the numbers of the style that Stadia serves in December 2026.'],
      ['Now', '`fill-layer-opacity` applies one opacity to the finished layer. It is part of MapLibre since 6.0.0, no patch needed.'],
    ],
    links: [TERRAIN_POST, STADIA('terrain'), ['style-spec #1651: *-layer-opacity', 'https://github.com/maplibre/maplibre-style-spec/issues/1651'], OSM],
    options: { center: [10.72, 51.82], zoom: 10.6, minZoom: 9.5, maxZoom: 13, maxBounds: HARZ },
    sides: [
      { name: 'Vector style of today: opacity per area', lib: 'released', style: style(LAND, [faded(coarse, FADE_TODAY.coarse), faded(detailed, FADE_TODAY.detailed), lakes]) },
      { name: 'Released: fill-layer-opacity', lib: 'released', style: style(LAND, [coarse, detailedPicture, lakes]) },
    ],
  },
  {
    id: 'label-side',
    title: 'Toner: street names beside the street',
    text: 'In the raster map, names stand beside the street, so the streets stay one connected drawing. The article calls this "hard or impossible" in MapLibre. That is out of date: the vector style of today does it too. One thing is left, look at Urbanstraße: in the middle, some names stand above their street and others below. Right, every name is above its street.',
    notes: [
      ['Original', '`text-dy` in Mapnik moves the name 7 to 16 px to the side of the line.'],
      ['Today', '`text-offset` follows curves without gaps since MapLibre 3.0.0 (2023), no patch needed. The middle map uses the offset that Stadia\'s style has in December 2026 from zoom 15 on.'],
      ['Why two sides', 'MapLibre turns a name around to keep it upright, but the offset stays on the side of the line direction. That is right for the names of two countries along a border, and wrong for streets. The raster map has the same flaw: Kottbusser Damm stands below its street, Urbanstraße above.'],
      ['With our patch', 'A prototype: `text-offset-side: "reading"` turns the offset around together with the text, also on a turned map. About 20 lines. Without it, the tiles must hold all lines drawn from west to east, and the map must keep north up.'],
      ['Not shown', 'The raster tiles are from zoom 14, shown larger here. Our maps draw only streets and water, and choose other streets to name.'],
    ],
    links: [VECTOR_POST, STADIA('toner'), ['maplibre-gl-js #2260: line labels with text-offset', 'https://github.com/maplibre/maplibre-gl-js/pull/2260'], ['mapbox-gl-js #2350: why the offset follows the line', 'https://github.com/mapbox/mapbox-gl-js/issues/2350'], ...ORIGINAL_TONER, OSM],
    options: { center: [13.4245, 52.4915], zoom: 14.1, minZoom: 14, maxZoom: 15.7, maxBounds: CITY },
    sides: [
      { name: 'Original raster map, 2022', lib: 'released', raster: true, style: raster('toner', [14, 14], [13.4125, 52.4873, 13.4445, 52.4961], { 'raster-resampling': 'nearest' }) },
      { name: 'Vector style of today: text-offset', lib: 'released', style: style('#fff', [...tonerStreets, tonerLabels({ 'text-offset': ABOVE })]) },
      { name: 'Patched: prototype "reading"', lib: 'patched', style: style('#fff', [...tonerStreets, tonerLabels({ 'text-offset': ABOVE, 'text-offset-side': 'reading' })]) },
    ],
  },
  {
    id: 'halftone',
    title: 'Toner: stripes and halftone dots',
    text: 'The pixels are shown three times larger. In the raster map, each dot and each stripe is made of whole black pixels. In the middle, between two zoom levels, MapLibre enlarges the pattern and smooths it: black and white turn into grey. Right, each stripe and each dot is made of whole pixels again, at every zoom.',
    notes: [
      ['Original', 'A tile had a whole zoom level, so the pattern image was drawn as it is.'],
      ['Article and today', 'The article says that patterns are "just different" and hard to recreate exactly. The style of today still uses a plain `fill-pattern` for parks and buildings.'],
      ['With our patches', '`fill-pattern-reference-zoom`, set to the current zoom, keeps the size on the screen, `fill-pattern-nearest` keeps the pixels, and `fill-pattern-origin-*` fixes the pattern to its area.'],
      ['Not shown', 'The raster map shows only large buildings on this level, ours show all.'],
    ],
    links: [VECTOR_POST, STADIA('toner'), ['style-spec #2079: fill-pattern-rotate, also names a scale', 'https://github.com/maplibre/maplibre-style-spec/issues/2079'], ...ORIGINAL_TONER, OSM],
    magnify: 3,
    options: { center: [13.4357, 52.4972], zoom: 13.6 },
    sides: [
      { name: 'Original raster map, 2022', lib: 'released', raster: true, options: { zoom: 13 }, style: raster('toner', [14, 14], [13.4255, 52.4873, 13.4445, 52.5017], { 'raster-resampling': 'nearest' }) },
      { name: 'Vector style of today: fill-pattern', lib: 'released', style: style('#fff', tonerPatterns({})) },
      { name: 'Patched: size and pixels kept', lib: 'patched', style: style('#fff', tonerPatterns({ 'fill-pattern-reference-zoom': byZoom(0, 0, 24, 24), 'fill-pattern-nearest': 1, 'fill-pattern-origin-x': ['get', 'ox'], 'fill-pattern-origin-y': ['get', 'oy'] })) },
    ],
  },
  {
    id: 'watercolor',
    title: 'Watercolor: painted edges',
    text: 'The raster map looks painted: edges wobble like a brush, corners are round, the colour gets darker where it dries, and a little paper stays free between the colours. In the middle, the best that released MapLibre can do: soft dark edges, but every corner is drawn with a ruler. Right, our prototype.',
    notes: [
      ['Original', 'Blur the shape, mix it with noise, cut it at a threshold. Then darken the edge and put it on a scan of real watercolour.'],
      ['Article and today', 'There is no vector version, it is "much more challenging to recreate". Stadia still serves the original raster map.'],
      ['With our patch', 'A prototype: our blur gets the mode `rough`, which adds the noise and the cut, and `*-layer-edge-shade` for the dark edge. The paper is `fill-layer-blend: multiply`, released since 6.20.0.'],
      ['Still missing', 'A scan of real paint for each colour, seen only inside its shape: that gives the original its depth. And edges that know of each other, so that the free paper has the same width everywhere.'],
      ['Not shown', 'The raster map leaves out most buildings, ours show all.'],
    ],
    links: [['Stamen: Watercolor process', 'https://stamen.com/watercolor-process-3dd5135861fe/'], ['Stamen: Here comes the future of Stamen Maps', 'https://stamen.com/here-comes-the-future-of-stamen-maps/'], LICENCE, ['… tiles from Cooper Hewitt, Smithsonian Design Museum', 'https://watercolormaps.collection.cooperhewitt.org/'], OSM],
    options: { center: [13.4322, 52.4948], zoom: 14.9, minZoom: 14, maxZoom: 17, maxBounds: CITY },
    sides: [
      { name: 'Original raster map', lib: 'released', raster: true, style: raster('watercolor', [15, 16], CITY) },
      { name: 'Released: soft dark edges', lib: 'released', style: withPaper(style(PAINT.ground, [
        cityArea('building', {}), darkEdge('building', '#8f6f86'),
        seam('green', {}), cityArea('green', {}), darkEdge('green', '#3f9c63'),
        seam('water', {}), cityArea('water', {}), darkEdge('water', '#16808f'),
        cityRoad('minor', 6, {}), cityRoad('major', 16, { 'line-color': '#fff' }), cityRoad('major', 10, {}),
        paper,
      ])) },
      { name: 'Patched: prototype "rough"', lib: 'patched', style: withPaper(style(PAINT.ground, [
        cityArea('building', rough('fill', 2.5, 0.35, 0.8)),
        seam('green', rough('line', 2, 0.35, 0)), cityArea('green', rough('fill', 4, 0.42, 0.7)),
        seam('water', rough('line', 2, 0.35, 0)), cityArea('water', rough('fill', 4, 0.42, 0.8)),
        cityRoad('minor', 6, rough('line', 1.5, 0.35, 0)),
        cityRoad('major', 16, { 'line-color': '#fff', ...rough('line', 2, 0.35, 0) }),
        cityRoad('major', 10, rough('line', 2, 0.35, 0.6)),
        paper,
      ])) },
    ],
  },
]

/** Images of the examples, drawn here so that the styles need no sprite. */
export function drawImages(add: AddImage) {
  const image = (id: string, size: number, ratio: number, pixel: (x: number, y: number) => [number, number, number, number]) => {
    const data = new ImageData(size, size)
    for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) data.data.set(pixel(x, y), 4 * (y * size + x))
    add(id, data, ratio)
  }
  const ink = (on: boolean): [number, number, number, number] => (on ? [0, 0, 0, 255] : [255, 255, 255, 255])
  image('stripe', 4, 1, (x, y) => ink((x + y) % 4 === 0))
  image('halftone', 6, 1, (x, y) => ink((x % 6 < 2 && y % 6 < 2) || ((x + 3) % 6 < 2 && (y + 3) % 6 < 2)))
  const SIZE = 512
  const lattice = (x: number, y: number, n: number) => {
    const h = Math.sin(((x + n) % n) * 127.1 + ((y + n) % n) * 311.7 + n * 74.7) * 43758.5453
    return h - Math.floor(h)
  }
  const wave = (x: number, y: number, n: number) => {
    const [px, py] = [(x / SIZE) * n, (y / SIZE) * n]
    const [ix, iy] = [Math.floor(px), Math.floor(py)]
    const ease = (t: number) => t * t * (3 - 2 * t)
    const [u, v] = [ease(px - ix), ease(py - iy)]
    const row = (j: number) => lattice(ix, j, n) * (1 - u) + lattice(ix + 1, j, n) * u
    return row(iy) * (1 - v) + row(iy + 1) * v
  }
  // Pigment in clouds, and the grain of the paper.
  image('paper', SIZE, 2, (x, y) => {
    const cloud = 0.55 * wave(x, y, 5) + 0.3 * wave(x, y, 11) + 0.15 * wave(x, y, 23)
    const grain = 0.5 * wave(x, y, 128) + 0.5 * wave(x, y, 256)
    const v = 1 - 0.3 * Math.max(0, cloud - 0.3) - 0.1 * grain
    return [255 * v, 255 * (v + 0.004), 255 * (v + 0.012), 255]
  })
}
