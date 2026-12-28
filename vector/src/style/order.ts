/**
 * OSM `layer` buckets: QGIS draws nearly every layer once per bucket, bottom to top
 * (`<= -2`, `-1`, `0`, `1`, `2`, `>= 3`).
 */
import type { ExpressionSpecification, FilterSpecification } from '@maplibre/maplibre-gl-style-spec'

export type OsmLayerBucketId = 'lm2' | 'lm1' | 'l0' | 'l1' | 'l2' | 'l3p'

/**
 * OSM `layer` as a number. Missing / null → 0 (QGIS: `"layer" = 0 OR "layer" IS NULL`).
 * Always coalesce before numeric compares — MapLibre warns and falls back to false on null.
 */
function osmLayerValue(): ExpressionSpecification {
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
