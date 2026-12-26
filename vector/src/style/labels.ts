/**
 * Labels by hand: QGIS places labels with a collision engine of its own, so only text,
 * size, colour, buffer and scale range are taken from the project (paper units → px).
 */
import type { ExpressionSpecification, FilterSpecification, LayerSpecification, SymbolLayerSpecification } from '@maplibre/maplibre-gl-style-spec'

import { SOURCE_ID } from '../../layers'
import { MERCATOR_SCALE, pxPerMapUnit } from '../qgis/compile'
import { scaleToZoom } from './metres'

/** Families of `src/fonts.css`. */
const CONDENSED = ['DejaVu Sans Condensed']
const PLAIN = ['DejaVu Sans']
const BOLD = ['DejaVu Sans Bold']
const pt = (points: number) => Number(((points * 96) / 72).toFixed(2))

const e = (...x: unknown[]) => x as unknown as ExpressionSpecification
const name = e('coalesce', e('get', 'name'), '')
const oneOf = (field: string, values: string[]) => e('in', e('get', field), e('literal', values))

type Label = {
  id: string
  from: string
  filter: unknown
  text?: unknown
  /** Visible between these scale denominators (small → large). */
  scale: [number, number]
  sizePt?: unknown
  colour: unknown
  /** QGIS buffer size in px: the width of a pen along the glyph edge, so half of it shows. */
  buffer: unknown
  halo: unknown
  opacity?: unknown
  layout?: SymbolLayerSpecification['layout']
  /** Only where the area is wide enough for the text, wrapped after this many characters. */
  fits?: number
}

/** Halves a number or the outputs of a step / zoom curve. */
const half = (x: unknown): unknown =>
  typeof x === 'number' ? x / 2 : (x as unknown[]).map((y, i) => (typeof y === 'number' && (x as unknown[])[0] === 'step' ? (i % 2 === 0 ? y / 2 : y) : typeof y === 'number' && i >= 4 && i % 2 === 0 ? y / 2 : y))

/** Width of a condensed character in em. */
const CHAR = 0.55
const wraps = (characters: number) => ({ 'text-max-width': characters * CHAR })

function label(l: Label): LayerSpecification {
  const fits = l.fits && e('>=', e('*', e('coalesce', e('get', 'room'), 0), e('^', 2, e('zoom')), pxPerMapUnit(0)), e('*', e('min', e('length', name), l.fits), CHAR * pt(10)))
  const [near, far] = l.scale
  return {
    id: `label-${l.id}`,
    type: 'symbol',
    source: SOURCE_ID,
    'source-layer': l.from,
    minzoom: Math.max(0, scaleToZoom(far)),
    ...(near > 0 ? { maxzoom: scaleToZoom(near) } : {}),
    filter: (fits ? e('all', l.filter, fits) : l.filter) as FilterSpecification,
    layout: {
      'text-field': (l.text ?? name) as ExpressionSpecification,
      'text-font': CONDENSED,
      'text-size': (l.sizePt ?? pt(10)) as number,
      'text-optional': true,
      'text-padding': 1,
      ...l.layout,
    },
    paint: {
      'text-color': l.colour as string,
      'text-halo-color': l.halo as string,
      'text-halo-width': half(l.buffer) as number,
      ...(l.opacity === undefined ? {} : { 'text-opacity': l.opacity as number }),
    },
  }
}

const HAS_NAME = e('!=', e('coalesce', e('get', 'name'), ''), '')
/** One label per line, see `labelPiece`. */
const ON_LINE = { 'symbol-placement': 'line-center', 'text-max-angle': 25, 'text-keep-upright': true } as const
/** Half transparent below 1:2000. */
const FADE_NEAR = e('step', e('zoom'), 1, scaleToZoom(2000), 0.5)

/** Labels of street furniture: beside the symbol, `offset` map units to the right. */
const beside = (offset: number) => {
  const em = (z: number) => e('literal', [(offset * pxPerMapUnit(z)) / pt(7.5), 0])
  return { 'text-font': PLAIN, 'text-anchor': 'left', 'text-offset': e('interpolate', e('exponential', 2), e('zoom'), 18, em(18), 21, em(21)) } as SymbolLayerSpecification['layout']
}

/** Ground metres → px. */
const groundPx = (m: number) => e('interpolate', e('exponential', 2), e('zoom'), 15, m * MERCATOR_SCALE * pxPerMapUnit(15), 21, m * MERCATOR_SCALE * pxPerMapUnit(21))

const GREY_HALO = 'rgba(237,237,237,0.75)'

function furniture(): LayerSpecification[] {
  const bikes = ['bicycle_parking', 'bicycle_rental', 'small_electric_vehicle_parking']
  const limited = oneOf('access', ['private', 'customers', 'no'])
  // MapLibre places the last layer first: a bicycle count wins over the text of a hydrant.
  const out: LayerSpecification[] = []
  const counts: LayerSpecification[] = []
  for (const from of ['label_feature_polygon', 'label_feature_node']) {
    counts.push(
      label({
        id: `${from}-capacity`, from, scale: [0, 750], text: e('concat', e('get', 'capacity'), 'x'), sizePt: pt(8),
        filter: e('all', oneOf('class', bikes), e('has', 'capacity')),
        colour: e('case', limited, '#606060', '#000000'), opacity: e('case', limited, 0.5, 1),
        halo: 'rgba(191,190,207,0.75)', buffer: groundPx(0.3), layout: { 'text-font': BOLD, 'text-anchor': 'top' },
      }),
    )
    out.push(
      label({
        id: `${from}-ref`, from, scale: [0, 750], text: e('get', 'ref'), sizePt: pt(7.5),
        filter: e('all', oneOf('class', ['street_cabinet', 'street_lamp', 'water_well']), e('has', 'ref')),
        colour: 'rgb(128,128,128)', halo: GREY_HALO, buffer: pt(2.5), layout: beside(0.5 * MERCATOR_SCALE),
      }),
    )
  }
  out.push(
    label({
      id: 'hydrant', from: 'label_feature_node', scale: [0, 750], sizePt: pt(7.5),
      text: e('concat', '⌀ ', e('get', 'diameter'), '\n', e('coalesce', e('get', 'ref'), '')),
      filter: e('all', e('==', e('get', 'class'), 'fire_hydrant'), e('has', 'diameter')),
      colour: '#ff0000', halo: GREY_HALO, buffer: pt(2.5), layout: { ...beside(0.5 * MERCATOR_SCALE), 'text-justify': 'left' },
    }),
    label({
      id: 'tree-ref', from: 'label_tree', scale: [0, 750], text: e('get', 'ref'), sizePt: pt(7), filter: e('has', 'ref'),
      colour: 'rgb(80,45,22)', opacity: 0.75, halo: 'rgba(189,219,189,0.75)', buffer: pt(1.75), layout: beside(0.5),
    }),
  )
  return [...out, ...counts]
}

function places(from: 'place_node' | 'place_polygon'): LayerSpecification[] {
  const far = from === 'place_node' ? 4000 : 8000
  // Areas need a minimum size at the current scale: `$area / @map_scale > 0.75`.
  const big = from === 'place_node' ? true : e('>', e('get', 'area'), e('*', 0.75 * MERCATOR_SCALE ** 2, e('/', 591_657_528 / 2, e('^', 2, e('zoom')))))
  const halo = 'rgba(168,168,167,0.75)'
  return [
    label({
      id: `${from}-square`, from, scale: [1000, far], filter: e('all', HAS_NAME, e('==', e('get', 'place'), 'square'), big),
      colour: 'rgb(221,221,221)', halo, buffer: pt(2), opacity: FADE_NEAR,
    }),
    label({
      id: `${from}-block`, from, scale: [1000, far], sizePt: pt(10.8), buffer: pt(2.5), halo, colour: 'rgb(238,238,238)',
      filter: e('all', HAS_NAME, oneOf('place', ['city_block', 'farm', 'isolated_dwelling']), big),
    }),
    label({
      id: `${from}-quarter`, from, scale: [6000, 24000], sizePt: pt(10.8), buffer: pt(2.5), halo, colour: 'rgb(238,238,238)',
      filter: e('all', HAS_NAME, oneOf('place', ['allotments', 'hamlet', 'islet', 'neighbourhood', 'quarter'])),
    }),
  ]
}

export function labelLayers(): LayerSpecification[] {
  const small = oneOf('waterway', ['stream', 'ditch', 'drain'])
  const landuse = { from: 'label_landuse', colour: 'rgb(168,168,167)', halo: 'rgba(225,227,189,0.75)', buffer: pt(2), layout: wraps(20), fits: 20 }
  const primary = oneOf('class', ['forest', 'park', 'recreation_ground', 'wood'])
  const water = { from: 'label_water_body', colour: 'rgb(171,165,216)', halo: 'rgba(205,203,234,0.75)', buffer: pt(2), layout: wraps(15), fits: 15 }
  const street = { from: 'label_highway', colour: 'rgb(221,221,221)', halo: 'rgba(168,168,167,0.75)', buffer: pt(2), layout: ON_LINE }
  const nearNumber = scaleToZoom(1000)
  return [
    ...furniture(),
    label({
      id: 'housenumber', from: 'housenumber', scale: [0, 2000], filter: true, text: e('coalesce', e('get', 'addr:housenumber'), ''),
      sizePt: e('step', e('zoom'), pt(5), nearNumber, pt(7.5)), colour: 'rgb(183,183,183)', halo: 'rgba(255,251,251,0.75)',
      buffer: e('step', e('zoom'), pt(2), nearNumber, pt(2.5)), layout: { 'text-font': PLAIN },
    }),
    // Below 1:6000 only areas that are large at that scale: `$area / @map_scale < 25` hides.
    label({ ...landuse, id: 'landuse-far', scale: [6000, 64000], filter: e('all', primary, e('>', e('get', 'area'), 150_000 * MERCATOR_SCALE ** 2)) }),
    label({ ...landuse, id: 'landuse-near', scale: [2000, 6000], filter: primary }),
    label({ ...landuse, id: 'landuse-small', scale: [2000, 4000], filter: oneOf('class', ['cemetery', 'dog_park', 'farmland', 'garden', 'playground']), opacity: 0.67 }),
    label({ ...water, id: 'water-body', scale: [2000, 60000], filter: HAS_NAME }),
    label({
      id: 'waterway', from: 'label_waterway', scale: [2000, 32000], filter: HAS_NAME, buffer: pt(2), layout: ON_LINE,
      colour: e('case', small, '#aba5d8', '#cdcbea'), halo: e('case', small, 'rgba(205,203,234,0.75)', 'rgba(171,165,216,0.75)'),
    }),
    label({ ...street, id: 'highway-high', scale: [1000, 4000], filter: e('==', e('get', 'zoom'), 'high'), opacity: FADE_NEAR }),
    label({ ...street, id: 'highway-low', scale: [4000, 16000], filter: e('==', e('get', 'zoom'), 'low') }),
    ...places('place_node'),
    ...places('place_polygon'),
  ]
}
