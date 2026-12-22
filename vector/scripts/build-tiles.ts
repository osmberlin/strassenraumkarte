/**
 * out/*.geojsonl → public/tiles/strassenraumkarte.pmtiles (one tippecanoe run).
 * Source-layers without features do not exist; the style does not reference them
 * (`src/qgis/generated/data-facts.json`).
 */
import { mkdir, stat } from 'node:fs/promises'
import path from 'node:path'

import { SOURCE_MAXZOOM, SOURCE_MINZOOM } from '../layers'

const ROOT = path.resolve(import.meta.dir, '..')
const OUT_DIR = path.join(ROOT, 'out')
const FINAL = path.join(ROOT, 'public', 'tiles', 'strassenraumkarte.pmtiles')

await mkdir(path.dirname(FINAL), { recursive: true })
const layers = Object.keys((await Bun.file(path.join(OUT_DIR, 'layers.json')).json()) as Record<string, number>)

const proc = Bun.spawn(
  [
    'tippecanoe', '-f', '-q', '-o', FINAL,
    '-Z', String(SOURCE_MINZOOM), '-z', String(SOURCE_MAXZOOM),
    // Keep every feature, in QGIS' drawing order.
    '-r1', '--no-tiny-polygon-reduction', '--preserve-input-order', '--no-feature-limit', '--no-tile-size-limit',
    '--simplification=2',
    ...layers.map((id) => `-L${id}:${path.join(OUT_DIR, `${id}.geojsonl`)}`),
  ],
  { stdout: 'inherit', stderr: 'inherit' },
)
const code = await proc.exited
if (code !== 0) throw new Error(`tippecanoe failed (exit ${code})`)
console.log(`[tiles] ${FINAL}: ${((await stat(FINAL)).size / 1024 / 1024).toFixed(1)} MiB, ${layers.length} layers`)
