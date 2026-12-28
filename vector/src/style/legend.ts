/** Layer switcher of the preview: one row per QGIS layer, bottom to top as in the project. */
import { SOURCE_MINZOOM } from '../../layers'
import { compileQgisStyle } from '../qgis/compile'
import { labelLayers } from './labels'

export type LegendEntry = {
  id: string
  label: string
  group: string
  kind: 'fill' | 'line' | 'circle'
  color: string
  minzoom: number
  /** MapLibre layer ids behind this row. */
  layerIds: string[]
}

const GROUPS: Record<string, string> = { tiles: 'Source layers', labels: 'Labels', map: 'QGIS layers (top first)' }

const isColour = (c: unknown): c is string => typeof c === 'string'

export function legendEntries(): LegendEntry[] {
  const { layers, byTemplate } = compileQgisStyle()
  const byId = new Map(layers.map((l) => [l.id, l]))
  const map = [...byTemplate].filter(([, ids]) => ids.length > 0).map(([name, layerIds]): LegendEntry => {
    const own = layerIds.map((id) => byId.get(id)!)
    const paints = own.flatMap((l) => Object.entries(l.paint ?? {}))
    return {
      id: name,
      label: name,
      group: 'map',
      kind: own.some((l) => l.type === 'fill') ? 'fill' : own.some((l) => l.type === 'line') ? 'line' : 'circle',
      color: paints.map(([k, v]) => (k.endsWith('-color') ? v : null)).find(isColour) ?? '#a8a8a7',
      minzoom: Math.max(SOURCE_MINZOOM, Math.min(...own.map((l) => l.minzoom ?? 0))),
      layerIds,
    }
  })
  const labels = labelLayers().map((l): LegendEntry => ({
    id: l.id, label: l.id, group: 'labels', kind: 'circle', color: '#a8a8a7', minzoom: l.minzoom ?? SOURCE_MINZOOM, layerIds: [l.id],
  }))
  return [...labels, ...map.reverse()]
}

export function legendGroups(entries: LegendEntry[] = legendEntries()) {
  return Object.entries(GROUPS)
    .map(([id, label]) => ({ id, label, entries: entries.filter((e) => e.group === id) }))
    .filter((g) => g.entries.length > 0)
}

export const layerMatchesLegend = (layerId: string, entry: LegendEntry) => entry.layerIds.includes(layerId)
