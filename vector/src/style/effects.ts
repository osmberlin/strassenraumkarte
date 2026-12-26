/** Zoom curves for QGIS effect sizes and offsets. Effects themselves: docs/maplibre-patches.md. */
import type { ExpressionSpecification } from '@maplibre/maplibre-gl-style-spec'

import { DEFAULT_LAT, metresToPixelsAtZoom } from './metres'

/** Exact base-2 metre→px interpolate with an optional linear scale on the stops. */
export function metresInterpolate(
  metres: number,
  scale = 1,
  lat: number = DEFAULT_LAT,
): ExpressionSpecification {
  return [
    'interpolate',
    ['exponential', 2],
    ['zoom'],
    15,
    metresToPixelsAtZoom(metres, 15, lat) * scale,
    20,
    metresToPixelsAtZoom(metres, 20, lat) * scale,
  ] as ExpressionSpecification
}

/**
 * Zoom-interpolated [x,y] translate; stop values wrapped in `literal`.
 * QGIS effect angle: 0 = north, clockwise (135 = lower right, the QGIS default);
 * screen Y grows south → (sin, −cos).
 */
export function metreOffsetTranslate(
  offsetM: number,
  angleDeg: number,
  lat: number = DEFAULT_LAT,
): ExpressionSpecification {
  const rad = (angleDeg * Math.PI) / 180
  const ux = Math.sin(rad)
  const uy = -Math.cos(rad)
  const at = (z: number): ExpressionSpecification => {
    const d = metresToPixelsAtZoom(offsetM, z, lat)
    return ['literal', [d * ux, d * uy]] as ExpressionSpecification
  }
  return [
    'interpolate',
    ['exponential', 2],
    ['zoom'],
    15,
    at(15),
    20,
    at(20),
  ] as unknown as ExpressionSpecification
}
