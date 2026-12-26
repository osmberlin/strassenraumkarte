/**
 * Static site for the online preview → dist/: the app, the vector tiles and the raster tiles
 * of `scripts/render-preview-tiles.sh`.
 */
import { cp, readdir, rm } from 'node:fs/promises'
import path from 'node:path'

import { $ } from 'bun'
import { PMTiles } from 'pmtiles'

import { RUST_STYLES } from '../locations'

const ROOT = path.resolve(import.meta.dir, '..')
const TILES = path.resolve(ROOT, '../tmp/preview-tiles')
const DIST = path.join(ROOT, 'dist')

const have = new Set(await readdir(TILES).catch(() => []))
const missing = ['qgis', ...RUST_STYLES.map((s) => s.id)].filter((id) => !have.has(id))
if (missing.length) throw new Error(`run scripts/render-preview-tiles.sh ${missing.join(' ')}`)

await $`bunx vite build`.cwd(ROOT).env({ ...process.env, VITE_RASTER_MAX_ZOOM: '19' }).quiet()
await cp(path.join(TILES, 'qgis'), path.join(DIST, 'raster'), { recursive: true })
for (const { id } of RUST_STYLES) {
  await cp(path.join(TILES, id), path.join(DIST, 'raster-rust', id), { recursive: true })
}
for (const f of ['.gitkeep', 'tiles/.gitkeep', 'sprites/.gitkeep']) await rm(path.join(DIST, f), { force: true })

await Bun.write(
  path.join(DIST, '_headers'),
  `/*
  X-Robots-Tag: noindex
/assets/*
  Cache-Control: public, max-age=31536000, immutable
`,
)

// The site is public: no local paths in it.
const HOME = process.env.HOME ?? '/Users/'
const grep = await $`grep -rlaF ${HOME} ${DIST}`.nothrow().quiet()
if (grep.exitCode !== 1) throw new Error(`local paths in:\n${grep.stdout}${grep.stderr}`)
// compressed in the archive, grep does not see it
const file = Bun.file(path.join(DIST, 'tiles/strassenraumkarte.pmtiles'))
const archive = new PMTiles({ getKey: () => 'archive', getBytes: async (from, length) => ({ data: await file.slice(from, from + length).arrayBuffer() }) })
if (JSON.stringify(await archive.getMetadata()).includes(HOME)) throw new Error('local paths in the metadata of the vector tiles')
console.log((await $`du -sh ${DIST}`.text()).trim())
