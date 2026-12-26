/** Debug style: what is in the tiles. Areas blue, lines purple, points red. */
import type { LayerSpecification } from '@maplibre/maplibre-gl-style-spec'

import { SOURCE_ID } from '../../layers'
import type { LegendEntry } from './legend'
import { qgisLayerSpecs } from './qgis'

const COLOURS = { fill: '#2f6fed', line: '#7c3aed', circle: '#dc2626' } as const

function sourceLayers(): Map<string, keyof typeof COLOURS> {
  const out = new Map<string, keyof typeof COLOURS>()
  for (const l of qgisLayerSpecs()) {
    if (!('source-layer' in l) || !l['source-layer']) continue
    const kind = l.type === 'symbol' ? 'circle' : l.type === 'line' ? 'line' : 'fill'
    // Outlines draw polygons as lines: a fill anywhere wins.
    if (!out.has(l['source-layer']) || kind === 'fill') out.set(l['source-layer'], kind)
  }
  return out
}

export function basicLayerSpecs(): LayerSpecification[] {
  return [...sourceLayers()].map(([id, kind]) => {
    const base = { id: `debug-${id}`, source: SOURCE_ID, 'source-layer': id }
    if (kind === 'fill') return { ...base, type: 'fill', paint: { 'fill-color': COLOURS.fill, 'fill-opacity': 0.2 } }
    if (kind === 'line') return { ...base, type: 'line', paint: { 'line-color': COLOURS.line, 'line-width': 1 } }
    return { ...base, type: 'circle', paint: { 'circle-color': COLOURS.circle, 'circle-radius': 2 } }
  })
}

export function debugLegendEntries(): LegendEntry[] {
  return [...sourceLayers()].map(([id, kind]) => ({
    id, label: id, group: 'tiles', kind, color: COLOURS[kind], minzoom: 15, layerIds: [`debug-${id}`],
  }))
}
