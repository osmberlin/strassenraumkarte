/**
 * Ground metres → MapLibre CSS pixels (512 px Web Mercator tiles).
 *
 * px = m * 2^z / (78271.51696 * cos φ)
 *
 * That is exactly base-2 exponential in zoom, so a two-stop interpolate is exact
 * (same role as QGIS `@mercator_scale` on MapUnit sizes). Default φ = Berlin.
 *
 * Paper units (MM / Point) must NOT go through this helper — use `mmToPixels`.
 */
/** Neukölln / Berlin reference latitude used by the raster pipeline. */
export const DEFAULT_LAT = 52.48

/** Metres of ground covered by one CSS pixel at zoom 0 on the equator (Web Mercator, 512). */
export const METRES_PER_PIXEL_Z0 = 78271.51696

function metresFactorAtZoom(zoom: number, lat: number): number {
  return 2 ** zoom / (METRES_PER_PIXEL_Z0 * Math.cos((lat * Math.PI) / 180))
}

/** Ground metres → px at one zoom. */
export function metresToPixelsAtZoom(m: number, zoom: number, lat: number = DEFAULT_LAT): number {
  return m * metresFactorAtZoom(zoom, lat)
}

/**
 * QGIS millimetres (paper) → CSS pixels at 96 DPI.
 * Used for the z14–z20 highway blur radii and other MM-sized effect params.
 */
export function mmToPixels(mm: number): number {
  return (mm / 25.4) * 96
}

/**
 * QGIS map scale denominator → MapLibre zoom.
 *
 * QGIS renders 256 px tiles at 96 DPI in EPSG:3857, so tile zoom t has scale
 * 591 657 528 / 2^t (no latitude term). MapLibre counts 512 px tiles: its zoom is t − 1.
 * Forgetting the −1 shows every scale-gated layer one zoom level too late.
 */
export function scaleToZoom(scaleDenominator: number): number {
  return Math.round((Math.log2(591_657_528 / scaleDenominator) - 1) * 100) / 100
}
