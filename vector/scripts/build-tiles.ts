/**
 * out/*.geojsonl → public/tiles/strassenraumkarte.pmtiles.
 * Source-layers without features do not exist; the style does not reference them
 * (`src/qgis/generated/data-facts.json`).
 */
import { mkdir, stat } from 'node:fs/promises'
import path from 'node:path'

import { LABEL_LAYERS, SOURCE_MAXZOOM, SOURCE_MINZOOM } from '../layers'

const ROOT = path.resolve(import.meta.dir, '..')
const OUT_DIR = path.join(ROOT, 'out')
const FINAL = path.join(ROOT, 'public', 'tiles', 'strassenraumkarte.pmtiles')

await mkdir(path.dirname(FINAL), { recursive: true })
const layers = Object.keys((await Bun.file(path.join(OUT_DIR, 'layers.json')).json()) as Record<string, number>)

async function run(...cmd: string[]) {
  // Relative paths: the archive stores this command, and it goes online with the preview.
  const code = await Bun.spawn(cmd, { cwd: OUT_DIR, stdout: 'inherit', stderr: 'inherit' }).exited
  if (code !== 0) throw new Error(`${cmd[0]} failed (exit ${code})`)
}
const about = ['-n', 'Straßenraumkarte', '-N', 'Berlin-Neukölln', '-A', '© OpenStreetMap contributors']
const tippecanoe = (out: string, ids: string[], ...options: string[]) =>
  run(
    'tippecanoe', '-f', '-q', '-o', out, ...about,
    '-Z', String(SOURCE_MINZOOM), '-z', String(SOURCE_MAXZOOM),
    // Keep every feature, in QGIS' drawing order.
    '-r1', '--no-tiny-polygon-reduction', '--preserve-input-order', '--no-feature-limit', '--no-tile-size-limit',
    ...options,
    ...ids.map((id) => `-L${id}:${id}.geojsonl`),
  )

// Lines that carry one label must arrive whole, or their middle would differ from tile to tile.
const whole = LABEL_LAYERS.filter((l) => l.line && layers.includes(l.id)).map((l) => l.id)
await Promise.all([
  tippecanoe('areas.pmtiles', layers.filter((id) => !whole.includes(id)), '--simplification=2'),
  whole.length > 0 && tippecanoe('labels.pmtiles', whole, '--no-clipping', '--no-line-simplification'),
])
await run('tile-join', '-f', '-q', '-pk', '-o', path.relative(OUT_DIR, FINAL), ...about, 'areas.pmtiles', ...(whole.length ? ['labels.pmtiles'] : []))
console.log(`[tiles] ${FINAL}: ${((await stat(FINAL)).size / 1024 / 1024).toFixed(1)} MiB, ${layers.length} layers`)
