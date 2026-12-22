/**
 * XYZ tiles (256 px) that cover every compare location of `bun run screenshots`,
 * as input for `audit/tile-regression/scripts/qgis_tiles.py --tiles …`.
 *
 * Usage: `bun run scripts/compare-tile-list.ts [location-id …]`
 */
import { COMPARE_LOCATIONS } from '../locations'

/** One compare pane at the 1280×800 screenshot viewport. */
const PANE = { width: 640, height: 800 }
const MAX_TILE_ZOOM = 20

const only = process.argv.slice(2)
const tiles = new Set<string>()
for (const loc of COMPARE_LOCATIONS) {
  if (only.length > 0 && !only.includes(loc.id)) continue
  // MapLibre zooms count 512 px tiles, the raster pyramid 256 px tiles.
  const z = Math.min(loc.zoom + 1, MAX_TILE_ZOOM)
  const n = 2 ** z
  const lat = (loc.latitude * Math.PI) / 180
  const cx = ((loc.longitude + 180) / 360) * n
  const cy = ((1 - Math.log(Math.tan(lat) + 1 / Math.cos(lat)) / Math.PI) / 2) * n
  const pxPerTile = 256 * 2 ** (loc.zoom + 1 - z)
  const rx = PANE.width / 2 / pxPerTile
  const ry = PANE.height / 2 / pxPerTile
  for (let x = Math.floor(cx - rx); x <= Math.floor(cx + rx); x++) {
    for (let y = Math.floor(cy - ry); y <= Math.floor(cy + ry); y++) tiles.add(`${z}/${x}/${y}`)
  }
}
console.log([...tiles].join(','))
