/** Units, style validity and what the compiler must keep from the QGIS project. Run: `bun run test` */
import { describe, expect, test } from 'bun:test'
import { validateStyleMin } from '@maplibre/maplibre-gl-style-spec'

import { DATA_FACTS, compileQgisStyle } from '../qgis/compile'
import { QGIS_STYLE } from '../qgis/style-data'
import { buildStyle } from './build-style'
import { legendEntries } from './legend'
import { metresToPixels, metresToPixelsAtZoom, mmToPixels } from './metres'
import { osmLayerFilter } from './order'

const style = buildStyle({ url: 'pmtiles://http://127.0.0.1:5177/tiles/strassenraumkarte.pmtiles' })
const compiled = compileQgisStyle()

/** MapLibre layers of one QGIS layer. */
const layersOf = (name: string) => {
  const ids = new Set(compiled.byTemplate.get(name) ?? [])
  return compiled.layers.filter((l) => ids.has(l.id))
}
const position = (name: string) => compiled.layers.indexOf(layersOf(name)[0]!)

describe('units', () => {
  test('metres double in pixels per zoom', () => {
    const curve = metresToPixels(2)
    expect(curve[1]).toEqual(['exponential', 2])
    expect(curve[4]).toBeCloseTo(metresToPixelsAtZoom(2, 15), 10)
    expect(curve[6]).toBeCloseTo(metresToPixelsAtZoom(2, 20), 10)
  })

  test('millimetres use 96 DPI', () => {
    expect(mmToPixels(25.4)).toBeCloseTo(96)
  })

  test('a missing OSM layer counts as ground level', () => {
    expect(osmLayerFilter('l0')).toEqual(['==', ['coalesce', ['get', 'layer'], 0], 0])
    expect(osmLayerFilter('lm2')).toEqual(['<=', ['coalesce', ['get', 'layer'], 0], -2])
    expect(osmLayerFilter('l3p')).toEqual(['>=', ['coalesce', ['get', 'layer'], 0], 3])
  })
})

describe('compiled style', () => {
  test('is a valid MapLibre style with unique layer ids', () => {
    expect(validateStyleMin(style)).toEqual([])
    expect(new Set(style.layers.map((l) => l.id)).size).toBe(style.layers.length)
  })

  test('covers every QGIS layer that has data', () => {
    const missing = QGIS_STYLE.templates
      .filter((t) => t.renderer && (DATA_FACTS.rules[t.name]?.length ?? 0) > 0)
      .filter((t) => layersOf(t.name).length === 0)
      .map((t) => t.name)
    expect(missing).toEqual([])
  })

  test('keeps the drawing order of the project', () => {
    expect(position('landuse')).toBeLessThan(position('highway_area colour'))
    expect(position('highway_area colour')).toBeLessThan(position('building_parts_dissolved_height'))
    expect(position('building_parts_dissolved_height')).toBeLessThan(position('tree crown (> z16)'))
  })

  test('draws a layer that is transparent as a whole into one image', () => {
    for (const l of layersOf('tree crown (> z16)')) expect(l.paint).toHaveProperty('symbol-layer-opacity')
    for (const l of layersOf('street parking (> z17)')) {
      const { paint, metadata } = l as { paint?: object; metadata?: object }
      expect(Object.keys({ ...paint, ...metadata }).some((k) => /layer-opacity|layer-group/.test(k))).toBe(true)
    }
  })

  test('scrub: shadow and glow are blurred groups below the area', () => {
    const groups = layersOf('scrub (> z16)').map((l) => ((l.metadata as Record<string, { id: string; blur?: number }>) ?? {})['layer-group'])
    const cast = groups.findIndex((g) => g?.id.includes('-cast:'))
    const glow = groups.findIndex((g) => g?.id.includes('-glow:'))
    const area = groups.findIndex((g) => !g)
    expect(cast).toBeGreaterThanOrEqual(0)
    expect(glow).toBeGreaterThan(cast)
    expect(area).toBeGreaterThan(glow)
    expect(groups[glow]!.blur).toBeGreaterThan(0)
  })

  test('the legend knows every layer', () => {
    const known = new Set(legendEntries().flatMap((x) => x.layerIds))
    expect(style.layers.filter((l) => l.type !== 'background' && !known.has(l.id)).map((l) => l.id)).toEqual([])
  })
})
