/**
 * One small example per MapLibre change that we would like to propose. Each style is complete
 * (data inside, no tiles), so it can be copied into a MapLibre render test.
 */
import type { LayerSpecification, StyleSpecification } from 'maplibre-gl'

export type Feature = {
  id: string
  title: string
  /** What is the problem, what does the change do. */
  text: string
  /** Next step upstream. */
  upstream: string
  /** Issues, proposals and discussions about it. */
  links: [label: string, url: string][]
  zoom: number
  released: StyleSpecification
  patched: StyleSpecification
  /** Shows the pixels, this many times larger. */
  magnify?: number
  /** Also measures the frame rate of a movement. */
  moving?: boolean
}

type Position = [number, number]
/** Around 0,0 in units of 100 px at zoom 16, y down. */
const at = (x: number, y: number): Position => [(x * 100 * 360) / (512 * 2 ** 16), (-y * 100 * 360) / (512 * 2 ** 16)]
const polygon = (points: Position[], properties = {}) => ({
  type: 'Feature' as const,
  properties,
  geometry: { type: 'Polygon' as const, coordinates: [[...points, points[0]!].map(([x, y]) => at(x, y))] },
})
const line = (points: Position[], properties = {}) => ({
  type: 'Feature' as const,
  properties,
  geometry: { type: 'LineString' as const, coordinates: points.map(([x, y]) => at(x, y)) },
})
const point = (x: number, y: number, properties = {}) => ({
  type: 'Feature' as const,
  properties,
  geometry: { type: 'Point' as const, coordinates: at(x, y) },
})
const box = (x: number, y: number, w: number, h: number, angle = 0): Position[] => {
  const [s, c] = [Math.sin((angle * Math.PI) / 180), Math.cos((angle * Math.PI) / 180)]
  return ([[-w / 2, -h / 2], [w / 2, -h / 2], [w / 2, h / 2], [-w / 2, h / 2]] as Position[]).map(([a, b]) => [x + a * c - b * s, y + a * s + b * c])
}

const style = (features: object[], layers: object[], background = '#f4f3ef'): StyleSpecification => ({
  version: 8,
  sources: { data: { type: 'geojson', data: { type: 'FeatureCollection', features: features as never } } },
  layers: [
    { id: 'background', type: 'background', paint: { 'background-color': background } },
    ...layers.map((l, i) => ({ id: `layer-${i}`, source: 'data', ...l })),
  ] as LayerSpecification[],
})
/** The new properties are unknown to the types of the released version. */
const pair = (features: object[], released: object[], patched: object[] = released, background?: string) => ({
  released: style(features, released, background),
  patched: style(features, patched, background),
})
const polygons = ['==', ['geometry-type'], 'Polygon']

/** Parallel lines that rise by 4 degrees: every line crosses a row of pixels again and again. */
const hatch = Array.from({ length: 50 }, (_, i) => {
  const [y, rise] = [(i - 25) * 0.08, 3 * Math.tan((4 * Math.PI) / 180)]
  return line([[-3, y + rise], [3, y - rise]])
})
const trees = [[-0.9, -0.3], [-0.45, 0.1], [0, -0.35], [0.4, 0.15], [0.85, -0.2], [-0.2, 0.45], [0.6, 0.6], [-0.75, 0.6]].map(([x, y]) => point(x!, y!))
/** Position of a point inside its tile of zoom 14, as `fill-pattern-origin-*` expects it. */
const inTile = ([lng, lat]: Position) => {
  const x = ((lng + 180) / 360) * 2 ** 14
  const y = ((1 - Math.asinh(Math.tan((lat * Math.PI) / 180)) / Math.PI) / 2) * 2 ** 14
  return { ox: x - Math.floor(x), oy: y - Math.floor(y) }
}
/** Tiles meet at 0,0: all fields cross a border. They do not overlap, else the outline of the lower one shows on top (maplibre-gl-js #9017). */
const fields = [[-1.74, 0, 20], [-0.04, 0, 70], [1.7, 0, -35]].map(([x, y, angle]) => {
  const corners = box(x!, y!, 1.4, 1.1, angle!)
  return polygon(corners, { angle, ...inTile(at(...corners[0]!)) })
})
const coast = line(Array.from({ length: 60 }, (_, i): Position => [i / 10 - 3, 0.6 * Math.sin(i / 7) + 0.2 * Math.sin(i / 3)]))
/** Two houses, and a wing that sticks out of the right one: in the corner between them, two shadows overlap on the ground. */
const roof = [polygon(box(-0.95, -0.1, 1.3, 1.5, 12)), polygon(box(0.6, -0.2, 1.3, 1.2, -10)), polygon(box(0.45, 0.52, 0.62, 1.15, 8))]
const road = line([[-2.5, 0.5], [-0.8, 0.2], [0.8, -0.3], [2.5, -0.4]])
const signs = [[-1.1, -0.5], [0.15, -0.45], [1.1, 0.55]].map(([x, y]) => {
  const corner: Position = [x! - 0.48, y! - 0.4]
  return polygon(box(x!, y!, 0.96, 0.8), inTile(at(...corner)))
})
const many = Array.from({ length: 1600 }, (_, i) => polygon(box(((i * 37) % 140) / 10 - 7, ((i * 53) % 90) / 10 - 4.5, 0.5, 0.35, i * 17), { layer: i % 160, hue: (i * 47) % 360 }))

export const FEATURES: Feature[] = [
  {
    id: 'thin-lines',
    title: 'Thin lines stay continuous',
    text: 'Both sides draw the same continuous lines, 0.4 pixels wide, shown three times larger. Left, they look dashed: where a line lies between two rows of pixels, it almost disappears. Right, every pixel gets the share of the line that it really covers, so the line keeps one even grey. On a map this concerns fine lines such as contours, joints and markings.',
    upstream: 'No issue yet. Start with an issue and these pictures; it changes most line render tests.',
    links: [
      ['maplibre-gl-js #9017: outlines remain visible over fills (similar topic: antialiasing)', 'https://github.com/maplibre/maplibre-gl-js/issues/9017'],
    ],
    zoom: 16,
    magnify: 3,
    ...pair(hatch, [{ type: 'line', paint: { 'line-color': '#111', 'line-width': 0.4 } }]),
  },
  {
    id: 'symbol-layer-opacity',
    title: 'symbol-layer-opacity',
    text: 'With `icon-opacity`, overlapping icons add up. `symbol-layer-opacity` applies the opacity to the finished layer, as `fill-layer-opacity` and `line-layer-opacity` already do.',
    upstream: 'The accepted proposal names symbols, the implementation is missing: pull request for the spec, then for GL JS.',
    links: [
      ['style-spec #1651: *-layer-opacity (accepted)', 'https://github.com/maplibre/maplibre-style-spec/issues/1651'],
      ['maplibre-gl-js #7570: implementation for lines and areas', 'https://github.com/maplibre/maplibre-gl-js/issues/7570'],
    ],
    zoom: 16,
    ...pair(
      [road, ...trees],
      [
        { type: 'line', filter: ['==', ['geometry-type'], 'LineString'], paint: { 'line-color': '#8a8a8a', 'line-width': 26 } },
        { type: 'symbol', filter: ['==', ['geometry-type'], 'Point'], layout: { 'icon-image': 'tree', 'icon-allow-overlap': true }, paint: { 'icon-opacity': 0.6 } },
      ],
      [
        { type: 'line', filter: ['==', ['geometry-type'], 'LineString'], paint: { 'line-color': '#8a8a8a', 'line-width': 26 } },
        { type: 'symbol', filter: ['==', ['geometry-type'], 'Point'], layout: { 'icon-image': 'tree', 'icon-allow-overlap': true }, paint: { 'symbol-layer-opacity': 0.6 } },
      ],
    ),
  },
  {
    id: 'icon-edges',
    title: 'Icons do not show their neighbours',
    text: 'On a multisampled canvas, thin dark lines appear beside small icons: the edge pixels read the next image of the icon atlas. Below, one pixel is drawn six times larger. The varyings are now `centroid`, so they stay inside the icon.',
    upstream: 'Pull request without a spec change, two shaders.',
    links: [],
    zoom: 16,
    magnify: 6,
    ...pair(
      Array.from({ length: 60 }, (_, i) => point(((i % 12) - 5.5) * 0.31 + i * 0.0013, (Math.floor(i / 12) - 2) * 0.42 + i * 0.0017, { icon: i % 2 ? 'dark' : 'light' })),
      [{ type: 'symbol', layout: { 'icon-image': ['get', 'icon'], 'icon-size': 0.22, 'icon-allow-overlap': true } }],
    ),
  },
  {
    id: 'fill-pattern-rotate',
    title: 'fill-pattern-rotate',
    text: 'Turns the pattern per feature, for example rows of a field or parking bays along the street. It turns around the corner of the feature (`fill-pattern-origin-*`), so no seam shows where tiles meet, for features up to about 700 m. Here, four tiles meet in the middle.',
    upstream: 'Open proposal with the same name. A maintainer asks for a draft that shows how tiles join.',
    links: [
      ['style-spec #2079: fill-pattern-rotate', 'https://github.com/maplibre/maplibre-style-spec/issues/2079'],
    ],
    zoom: 16,
    ...pair(
      fields,
      [{ type: 'fill', paint: { 'fill-pattern': 'rows' } }],
      [{ type: 'fill', paint: { 'fill-pattern': 'rows', 'fill-pattern-reference-zoom': 16, 'fill-pattern-rotate': ['get', 'angle'], 'fill-pattern-origin-x': ['get', 'ox'], 'fill-pattern-origin-y': ['get', 'oy'] } }],
    ),
  },
  {
    id: 'fill-pattern-reference-zoom',
    title: 'Patterns with a size on the ground',
    text: 'A pattern keeps its size in metres: zoom in and out to compare. Today it keeps its size in pixels and jumps at each zoom level.',
    upstream: 'Belongs to two open proposals. A scale per feature together with a ground expression could replace our property.',
    links: [
      ['style-spec #2079: also names a fill-pattern-scale', 'https://github.com/maplibre/maplibre-style-spec/issues/2079'],
      ['style-spec #1881: expression for sizes on the ground', 'https://github.com/maplibre/maplibre-style-spec/issues/1881'],
    ],
    zoom: 17.2,
    ...pair(
      [polygon(box(0, 0, 1.6, 1.1, 0))],
      [{ type: 'fill', paint: { 'fill-pattern': 'bricks' } }],
      [{ type: 'fill', paint: { 'fill-pattern': 'bricks', 'fill-pattern-reference-zoom': 16 } }],
    ),
  },
  {
    id: 'fill-pattern-origin',
    title: 'Pattern starts at the feature',
    text: 'The pattern starts at the corner of the feature. Today it starts at a corner of the tile grid and cuts through the image.',
    upstream: 'Share this use case in the open proposal.',
    links: [
      ['style-spec #1990: fill-pattern-fit, -anchor and -bounds', 'https://github.com/maplibre/maplibre-style-spec/issues/1990'],
    ],
    zoom: 16,
    ...pair(
      signs,
      [{ type: 'fill', paint: { 'fill-pattern': 'bricks' } }],
      [{ type: 'fill', paint: { 'fill-pattern': 'bricks', 'fill-pattern-reference-zoom': 16, 'fill-pattern-origin-x': ['get', 'ox'], 'fill-pattern-origin-y': ['get', 'oy'] } }],
    ),
  },
  {
    id: 'layer-group',
    title: 'Layer groups',
    text: 'Several layers share one opacity: shadow, outline and roof are drawn as one picture first, then all of it becomes transparent. Look at the wing below the right house. Left, every layer is transparent by itself: the two shadows add up in the corner, and shadow and outline shine through the roof. Right, house and wing have one common shadow and one common outline.',
    upstream: 'New proposal. A maintainer asked for a separate design, so start with a discussion.',
    links: [
      ['discussion #503: opacity of overlapping lines', 'https://github.com/maplibre/maplibre/discussions/503'],
      ['style-spec #1651: groups were raised here', 'https://github.com/maplibre/maplibre-style-spec/issues/1651'],
    ],
    zoom: 16,
    ...pair(
      [road, ...roof],
      groupLayers(0.6),
      groupLayers(1).map((l, i) => (i ? { ...l, metadata: { 'layer-group': { id: 'roof', opacity: 0.6 } } } : l)),
    ),
  },
  {
    id: 'fill-shadow',
    title: 'Blur and shadow for areas',
    text: 'A soft shadow below an area. Today this needs an image per building or a stack of transparent layers. Look at the corner between the right house and its wing: left, the two shadows add up to a darker patch, right, they merge into one.',
    upstream: 'New proposal, start with plain `fill-layer-blur`. MapLibre works on shadows from the light source, so the shadow itself is less likely.',
    links: [
      ['maplibre-gl-js #1326: shadows for symbols and circles', 'https://github.com/maplibre/maplibre-gl-js/issues/1326'],
      ['style-spec #1797: shadows for extrusions', 'https://github.com/maplibre/maplibre-style-spec/issues/1797'],
      ['discussion #555: 3D map views', 'https://github.com/maplibre/maplibre/discussions/555'],
    ],
    zoom: 16,
    ...pair(
      roof,
      [
        { type: 'fill', paint: { 'fill-color': '#000', 'fill-opacity': 0.35, 'fill-translate': [14, 14] } },
        { type: 'fill', paint: { 'fill-color': '#eadfdc' } },
      ],
      [{ type: 'fill', paint: { 'fill-color': '#eadfdc', 'fill-shadow-color': '#000', 'fill-shadow-opacity': 0.5, 'fill-shadow-blur': 7, 'fill-shadow-translate': [14, 14] } }],
    ),
  },
  {
    id: 'line-cross-fade',
    title: 'line-cross-fade',
    text: 'The opacity of a line falls from one side to the other, for example the shade along a kerb or a coast. In corners, only the nearest part of the line is drawn, so nothing adds up.',
    upstream: 'New proposal, low chance: show first why `line-gradient` and `line-blur` cannot do it.',
    links: [
      ['style-spec #1554: line stroke', 'https://github.com/maplibre/maplibre-style-spec/issues/1554'],
      ['style-spec #1360: line-trim', 'https://github.com/maplibre/maplibre-style-spec/issues/1360'],
    ],
    zoom: 16,
    ...pair(
      [coast],
      [{ type: 'line', paint: { 'line-color': '#2f6f8f', 'line-width': 26, 'line-offset': 13 } }],
      [{ type: 'line', paint: { 'line-color': '#2f6f8f', 'line-width': 26, 'line-offset': 13, 'line-cross-fade': -1 } }],
    ),
  },
  {
    id: 'progressive-movement',
    title: 'Smooth movement for heavy styles',
    text: 'Map option `progressiveMovement`: while the map moves, it shows the last finished picture and draws the next one over several frames. The example has 160 layers with a layer opacity.',
    upstream: 'Discussion first. A pull request for cached layers was closed.',
    links: [
      ['maplibre-gl-js #7635: cached layers (closed)', 'https://github.com/maplibre/maplibre-gl-js/issues/7635'],
      ['maplibre-gl-js #7640: graphics modernization', 'https://github.com/maplibre/maplibre-gl-js/issues/7640'],
    ],
    zoom: 16,
    moving: true,
    ...pair(
      many,
      Array.from({ length: 160 }, (_, i) => ({
        type: 'fill',
        filter: ['==', ['get', 'layer'], i],
        paint: { 'fill-color': ['concat', 'hsl(', ['to-string', ['get', 'hue']], ', 45%, 60%)'], 'fill-layer-opacity': 0.7 },
      })),
    ),
  },
]

function groupLayers(opacity: number) {
  return [
    { type: 'line', filter: ['==', ['geometry-type'], 'LineString'], paint: { 'line-color': '#8a8a8a', 'line-width': 26 } },
    { type: 'fill', filter: polygons, paint: { 'fill-color': '#000', 'fill-opacity': opacity, 'fill-translate': [16, 16] } },
    { type: 'line', filter: polygons, paint: { 'line-color': '#7a3b2e', 'line-width': 8, 'line-opacity': opacity } },
    { type: 'fill', filter: polygons, paint: { 'fill-color': '#e2a48f', 'fill-opacity': opacity } },
  ]
}

/** Images of the examples, drawn here so that the styles need no sprite. */
export function drawImages(add: (id: string, image: ImageData, pixelRatio: number) => void) {
  const draw = (id: string, size: number, paint: (c: CanvasRenderingContext2D) => void) => {
    const canvas = document.createElement('canvas')
    canvas.width = canvas.height = size * 2
    const c = canvas.getContext('2d')!
    c.scale(2, 2)
    paint(c)
    add(id, c.getImageData(0, 0, size * 2, size * 2), 2)
  }
  draw('tree', 64, (c) => {
    c.fillStyle = '#5f9a3c'
    c.beginPath()
    c.arc(32, 32, 30, 0, 7)
    c.fill()
    c.fillStyle = '#77b352'
    c.beginPath()
    c.arc(26, 26, 17, 0, 7)
    c.fill()
  })
  for (const [id, colour] of [['light', '#e8c84a'], ['dark', '#1d2b4f']] as const) {
    draw(id, 64, (c) => {
      c.fillStyle = colour
      c.fillRect(0, 0, 64, 64)
    })
  }
  draw('rows', 16, (c) => {
    c.fillStyle = '#d8c79a'
    c.fillRect(0, 0, 16, 16)
    c.fillStyle = '#7d9a4a'
    c.fillRect(0, 0, 16, 6)
  })
  draw('bricks', 48, (c) => {
    c.fillStyle = '#c98f6b'
    c.fillRect(0, 0, 48, 48)
    c.strokeStyle = '#fff'
    c.lineWidth = 3
    c.strokeRect(0, 0, 48, 48)
    c.fillStyle = '#fff'
    c.font = 'bold 26px sans-serif'
    c.textAlign = 'center'
    c.fillText('M', 24, 33)
  })
}
