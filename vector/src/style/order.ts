/**
 * OSM `layer` buckets: QGIS draws nearly every layer once per bucket, bottom to top
 * (`<= -2`, `-1`, `0`, `1`, `2`, `>= 3`).
 */
import type { ExpressionSpecification, FilterSpecification } from '@maplibre/maplibre-gl-style-spec'

export type OsmLayerBucketId = 'lm2' | 'lm1' | 'l0' | 'l1' | 'l2' | 'l3p'

export type OsmLayerBucket = {
  /** Stable id suffix, e.g. `l3p`, `l0`, `lm2`. */
  id: OsmLayerBucketId
  /** QGIS group label. */
  label: string
  /**
   * Draw rank among buckets: lower paints first (under).
   * Matches QGIS tree: `<= -2` at the bottom of the layered group, `>= 3` on top.
   */
  rank: number
}

/**
 * Bottom → top among OSM layer buckets (QGIS `highway (layered)` tree order reversed).
 * `layer = 0 OR IS NULL` is the ground-level default.
 */
export const OSM_LAYER_BUCKETS: readonly OsmLayerBucket[] = [
  { id: 'lm2', label: 'layer <= -2', rank: 0 },
  { id: 'lm1', label: 'layer = -1', rank: 1 },
  { id: 'l0', label: 'layer = 0', rank: 2 },
  { id: 'l1', label: 'layer = 1', rank: 3 },
  { id: 'l2', label: 'layer = 2', rank: 4 },
  { id: 'l3p', label: 'layer >= 3', rank: 5 },
] as const

/**
 * OSM `layer` as a number. Missing / null → 0 (QGIS: `"layer" = 0 OR "layer" IS NULL`).
 * Always coalesce before numeric compares — MapLibre warns and falls back to false on null.
 */
export function osmLayerValue(): ExpressionSpecification {
  return ['coalesce', ['get', 'layer'], 0] as ExpressionSpecification
}

/** MapLibre filter for one OSM bucket (feature property `layer`). */
export function osmLayerFilter(bucketId: OsmLayerBucketId): FilterSpecification {
  const layer = osmLayerValue()
  switch (bucketId) {
    case 'lm2':
      return ['<=', layer, -2]
    case 'lm1':
      return ['==', layer, -1]
    case 'l0':
      return ['==', layer, 0]
    case 'l1':
      return ['==', layer, 1]
    case 'l2':
      return ['==', layer, 2]
    case 'l3p':
      return ['>=', layer, 3]
    default: {
      const _exhaustive: never = bucketId
      return _exhaustive
    }
  }
}
