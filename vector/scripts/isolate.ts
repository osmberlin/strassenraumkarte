/**
 * One QGIS layer (or several) next to its MapLibre counterpart, for debugging.
 *
 * Usage: bun run scripts/isolate.ts <location> "<QGIS layer>[,<QGIS layer>…]" [scale] [x,y,w,h]
 * Renders the QGIS side with audit/tile-regression/scripts/qgis_tiles.py (a few tiles, cached
 * in compare-output/isolate/) and writes compare-output/isolate/<location>-<layer>.png: QGIS | MapLibre.
 * Layer `*`: all layers, one by one, worst first (default: the whole pane, scale 1).
 */
import { existsSync } from 'node:fs'
import path from 'node:path'

import { chromium } from 'playwright'
import sharp from 'sharp'

import { COMPARE_LOCATIONS } from '../locations'
import { compileQgisStyle } from '../src/qgis/compile'
import { labelLayers } from '../src/style/labels'

const [id, names, scale = process.argv[3] === '*' ? '1' : '3', crop = process.argv[3] === '*' ? '0,0,640,740' : '200,200,220,220'] = process.argv.slice(2)
const loc = COMPARE_LOCATIONS.find((l) => l.id === id)
if (!loc || !names) throw new Error('usage: isolate.ts <location> "<layers>" [scale] [x,y,w,h]')
const ROOT = path.resolve(import.meta.dir, '..')
const OUT = path.join(ROOT, 'compare-output', 'isolate')
const [cx, cy, cw, ch] = crop.split(',').map(Number) as [number, number, number, number]
const PANE = { width: 640, height: 744 }

// The same pixel grid as `screenshots.ts`: 256 px tiles on whole pixels.
const world = 512 * 2 ** loc.zoom
const sin = Math.sin((loc.latitude * Math.PI) / 180)
const left = Math.round(((loc.longitude + 180) / 360) * world - PANE.width / 2)
const top = Math.round((0.5 - Math.log((1 + sin) / (1 - sin)) / (4 * Math.PI)) * world - PANE.height / 2)

const z = loc.zoom + 1
const tiles: { x: number; y: number }[] = []
for (let x = Math.floor((left + cx) / 256); x <= Math.floor((left + cx + cw - 1) / 256); x++) {
  for (let y = Math.floor((top + cy) / 256); y <= Math.floor((top + cy + ch - 1) / 256); y++) tiles.push({ x, y })
}
const { byTemplate } = compileQgisStyle()
const runs = names === '*' ? [...byTemplate.keys(), 'label_highway', 'housenumber'].map((n) => [n]) : [names.split(',')]
/** As in qgis_tiles.py --each-layer. */
const slug = (wanted: string[]) => wanted.map((n) => n.replace('<', 'lt').replace('>', 'gt').replace(/\W+/g, '-')).join('+')
const has = (d: string) => tiles.every((t) => existsSync(path.join(d, `${z}/${t.x}/${t.y}.png`)))
const missing = runs.filter((w) => !has(path.join(OUT, 'qgis', slug(w))))
if (missing.length > 0) {
  const all = names === '*'
  const layers = `${all ? '--each-layer ' : ''}--layers "$LAYERS"`
  const cmd = `source render/qgis_env.sh; "$PYTHON" audit/tile-regression/scripts/qgis_tiles.py --project style/strassenraumkarte.qgz --tiles ${tiles.map((t) => `${z}/${t.x}/${t.y}`).join(',')} ${layers} --out "$OUT"`
  const p = Bun.spawnSync(['bash', '-c', cmd], { cwd: path.dirname(ROOT), env: { ...process.env, LAYERS: missing.flat().join(','), OUT: all ? path.join(OUT, 'qgis') : path.join(OUT, 'qgis', slug(runs[0]!)) }, stderr: 'pipe' })
  if (p.exitCode !== 0) throw new Error(p.stderr.toString().split('\n').slice(-5).join('\n'))
}
async function qgisImage(wanted: string[]): Promise<Buffer> {
  const dir = path.join(OUT, 'qgis', slug(wanted))
  return sharp({ create: { width: cw, height: ch, channels: 3, background: '#ededed' } })
    .composite(await Promise.all(tiles.map(async (t) => {
      // Tile position in the crop; cut what hangs over the border.
      const [ox, oy] = [t.x * 256 - left - cx, t.y * 256 - top - cy]
      const [sx, sy] = [Math.max(0, -ox), Math.max(0, -oy)]
      const width = Math.min(256 - sx, cw - Math.max(0, ox))
      const height = Math.min(256 - sy, ch - Math.max(0, oy))
      return { input: await sharp(path.join(dir, `${z}/${t.x}/${t.y}.png`)).extract({ left: sx, top: sy, width, height }).png().toBuffer(), left: Math.max(0, ox), top: Math.max(0, oy) }
    }))).png().toBuffer()
}

// Label layers are written by hand; they share the table name of the QGIS layer.
const idsOf = (wanted: string[]) => wanted.flatMap((n) => [
  ...(byTemplate.get(n) ?? []),
  ...labelLayers().filter((l) => 'source-layer' in l && l['source-layer'] === n.replace('label landuse', 'label_landuse').replace('label water body', 'label_water_body')).map((l) => l.id),
])
const browser = await chromium.launch({ args: ['--use-angle=metal', '--ignore-gpu-blocklist'] })
const page = await browser.newPage({ viewport: { width: PANE.width, height: 900 } })
const lng = ((left + PANE.width / 2) / world) * 360 - 180
const latAt = (h: number) => (Math.atan(Math.sinh(Math.PI * (1 - (2 * (top + h / 2)) / world))) * 180) / Math.PI
const url = (lat: number) => `${process.env.PREVIEW_URL ?? 'http://localhost:5177'}/?compare=1&mode=side-by-side&panes=vector&location=${loc.id}&map=${loc.zoom}/${lat.toFixed(9)}/${lng.toFixed(9)}`
await page.goto(url(loc.latitude))
const pane = page.locator('.compare-pane').first()
await pane.waitFor()
// The pane's height fixes the centre that puts row `top` at its upper edge.
const box = (await pane.boundingBox())!
await page.goto(url(latAt(box.height)))
await page.addStyleTag({ content: '.compare-pane > :not(.maplibregl-map, :has(.maplibregl-map)), .maplibregl-control-container { visibility: hidden !important }' })
await page.waitForFunction(() => (globalThis as unknown as { __compareIdle?: number }).__compareIdle! >= 1)
const k = Number(scale)
const big = (b: Buffer) => sharp(b).resize(cw * k, ch * k, { kernel: 'nearest' }).png().toBuffer()
const raw = (b: Buffer) => sharp(b).removeAlpha().raw().toBuffer()
const stats = async (b: Buffer) => (await sharp(b).removeAlpha().stats()).channels.map((c) => `${c.mean.toFixed(1)}±${c.stdev.toFixed(1)}`).join(' ')
const results: { diff: number; line: string }[] = []
for (const wanted of runs) {
  const ids = idsOf(wanted)
  await page.evaluate((keep) => {
    const g = globalThis as unknown as { __settled?: boolean; __mainMap: { getStyle(): { layers: { id: string }[] }; setLayoutProperty(id: string, k: string, v: string): void; once(e: string, f: () => void): void; triggerRepaint(): void } }
    const map = g.__mainMap
    g.__settled = false
    for (const l of map.getStyle().layers) if (l.id !== 'background') map.setLayoutProperty(l.id, 'visibility', keep.includes(l.id) ? 'visible' : 'none')
    map.once('idle', () => (g.__settled = true))
    map.triggerRepaint()
  }, ids)
  await page.waitForFunction(() => (globalThis as unknown as { __settled?: boolean }).__settled)
  // Symbols fade in after the idle event.
  await page.waitForTimeout(names === '*' ? 200 : 700)
  const vector = await sharp(await pane.screenshot()).extract({ left: cx, top: cy, width: cw, height: ch }).png().toBuffer()
  const qgis = await qgisImage(wanted)
  await sharp({ create: { width: 2 * cw * k + 8, height: ch * k, channels: 3, background: '#ff00ff' } })
    .composite([{ input: await big(qgis), left: 0, top: 0 }, { input: await big(vector), left: cw * k + 8, top: 0 }])
    .png().toFile(path.join(OUT, `${id}-${slug([wanted[0]!])}.png`))
  // Mean absolute difference per channel, and the share of clearly different pixels.
  const [qa, va] = [await raw(qgis), await raw(vector)]
  let sum = 0
  let far = 0
  for (let i = 0; i < qa.length; i += 3) {
    const d = [0, 1, 2].map((c) => Math.abs(qa[i + c]! - va[i + c]!))
    sum += d[0]! + d[1]! + d[2]!
    if (Math.max(...d) > 24) far++
  }
  results.push({ diff: sum / qa.length, line: `${(sum / qa.length).toFixed(3)}  far ${((far / qa.length) * 300).toFixed(2)} %  ${wanted.join(',')}  (QGIS ${await stats(qgis)} | MapLibre ${await stats(vector)}; ${ids.length} layers)` })
}
await browser.close()
for (const r of results.sort((a, b) => b.diff - a.diff)) if (names !== '*' || r.diff >= 0.02) console.log(r.line)
