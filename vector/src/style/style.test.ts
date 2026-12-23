/** Units, style validity and what the compiler must keep from the QGIS project. Run: `bun run test` */
import { describe, expect, test } from 'bun:test'
import { validateStyleMin } from '@maplibre/maplibre-gl-style-spec'

import { compileQgisStyle, compileWith, DATA_FACTS } from '../qgis/compile'
import { QGIS_STYLE, slug } from '../qgis/style-data'
import { buildStyle } from './build-style'
import { legendEntries } from './legend'
import { metresToPixelsAtZoom, mmToPixels } from './metres'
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
    expect(metresToPixelsAtZoom(2, 16)).toBeCloseTo(2 * metresToPixelsAtZoom(2, 15), 10)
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
      .filter((t) => t.renderer && Object.keys(DATA_FACTS.rules[t.name] ?? {}).length > 0)
      .filter((t) => layersOf(t.name).length === 0)
      // Matching features, but nothing to draw for them.
      .filter((t) => !DATA_FACTS.empty?.some((id) => id.startsWith(`q-${slug(t.name)}-`)))
      .map((t) => t.name)
    expect(missing).toEqual([])
  })

  test('names the same attributes and dash sources whatever rules have data', () => {
    const full = compileWith({ rules: {}, overlaps: {}, levels: {}, places: {} })
    for (const key of compiled.origins.keys()) expect(full.origins.get(key)).toEqual(compiled.origins.get(key))
    for (const key of compiled.dashes.keys()) expect(full.dashes.get(key)).toEqual(compiled.dashes.get(key))
  })

  test('leaves out layers whose source layer is empty', () => {
    const without = compileWith({ ...DATA_FACTS, empty: ['highway_area'] })
    expect(without.layers.some((l) => 'source-layer' in l && l['source-layer'] === 'highway_area')).toBe(false)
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
