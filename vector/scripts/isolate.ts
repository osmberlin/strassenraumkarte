/**
 * One QGIS layer (or several) next to its MapLibre counterpart, for debugging.
 *
 * Usage: bun run scripts/isolate.ts <location> "<QGIS layer>[,<QGIS layer>…]" [scale] [x,y,w,h]
 * Renders the QGIS side with audit/tile-regression/scripts/qgis_tiles.py (a few tiles, cached
 * in compare-output/isolate/) and writes compare-output/isolate/<location>-<layer>.png: QGIS | MapLibre.
 */
import { existsSync } from 'node:fs'
import path from 'node:path'

import { chromium } from 'playwright'
import sharp from 'sharp'

import { COMPARE_LOCATIONS } from '../locations'
import { compileQgisStyle } from '../src/qgis/compile'
import { labelLayers } from '../src/style/labels'

const [id, names, scale = '3', crop = '200,200,220,220'] = process.argv.slice(2)
const loc = COMPARE_LOCATIONS.find((l) => l.id === id)
if (!loc || !names) throw new Error('usage: isolate.ts <location> "<layers>" [scale] [x,y,w,h]')
const ROOT = path.resolve(import.meta.dir, '..')
const OUT = path.join(ROOT, 'compare-output', 'isolate')
const wanted = names.split(',')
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
const dir = path.join(OUT, 'qgis', wanted.map((n) => n.replace(/\W+/g, '-')).join('+'))
const missing = tiles.filter((t) => !existsSync(path.join(dir, `${z}/${t.x}/${t.y}.png`)))
if (missing.length > 0) {
  const cmd = `source render/qgis_env.sh; "$PYTHON" audit/tile-regression/scripts/qgis_tiles.py --project style/strassenraumkarte.qgz --tiles ${missing.map((t) => `${z}/${t.x}/${t.y}`).join(',')} --layers "$LAYERS" --out "$OUT"`
  const p = Bun.spawnSync(['bash', '-c', cmd], { cwd: path.dirname(ROOT), env: { ...process.env, LAYERS: names, OUT: dir }, stderr: 'pipe' })
  if (p.exitCode !== 0) throw new Error(p.stderr.toString().split('\n').slice(-5).join('\n'))
}
const qgis = await sharp({ create: { width: cw, height: ch, channels: 3, background: '#ededed' } })
  .composite(await Promise.all(tiles.map(async (t) => {
    // Tile position in the crop; cut what hangs over the border.
    const [ox, oy] = [t.x * 256 - left - cx, t.y * 256 - top - cy]
    const [sx, sy] = [Math.max(0, -ox), Math.max(0, -oy)]
    const width = Math.min(256 - sx, cw - Math.max(0, ox))
    const height = Math.min(256 - sy, ch - Math.max(0, oy))
    return { input: await sharp(path.join(dir, `${z}/${t.x}/${t.y}.png`)).extract({ left: sx, top: sy, width, height }).png().toBuffer(), left: Math.max(0, ox), top: Math.max(0, oy) }
  }))).png().toBuffer()

const { byTemplate } = compileQgisStyle()
// Label layers are written by hand; they share the table name of the QGIS layer.
const ids = wanted.flatMap((n) => [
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
await page.waitForFunction(() => (globalThis as unknown as { __compareIdle?: number }).__compareIdle! >= 1)
await page.evaluate((keep) => {
  const map = (globalThis as unknown as { __mainMap: { getStyle(): { layers: { id: string }[] }; setLayoutProperty(id: string, k: string, v: string): void } }).__mainMap
  for (const l of map.getStyle().layers) if (l.id !== 'background' && !keep.includes(l.id)) map.setLayoutProperty(l.id, 'visibility', 'none')
}, ids)
await page.waitForTimeout(700)
const shot = await pane.screenshot()
await browser.close()
const vector = await sharp(shot).extract({ left: cx, top: cy, width: cw, height: ch }).png().toBuffer()

const file = path.join(OUT, `${id}-${wanted[0]!.replace(/\W+/g, '-')}.png`)
const k = Number(scale)
const big = (b: Buffer) => sharp(b).resize(cw * k, ch * k, { kernel: 'nearest' }).png().toBuffer()
await sharp({ create: { width: 2 * cw * k + 8, height: ch * k, channels: 3, background: '#ff00ff' } })
  .composite([{ input: await big(qgis), left: 0, top: 0 }, { input: await big(vector), left: cw * k + 8, top: 0 }])
  .png().toFile(file)
const stats = async (b: Buffer) => (await sharp(b).removeAlpha().stats()).channels.map((c) => `${c.mean.toFixed(1)}±${c.stdev.toFixed(1)}`).join(' ')
// Mean absolute difference per channel, and the share of clearly different pixels.
const raw = (b: Buffer) => sharp(b).removeAlpha().raw().toBuffer()
const [qa, va] = [await raw(qgis), await raw(vector)]
let sum = 0
let far = 0
for (let i = 0; i < qa.length; i += 3) {
  const d = [0, 1, 2].map((c) => Math.abs(qa[i + c]! - va[i + c]!))
  sum += d[0]! + d[1]! + d[2]!
  if (Math.max(...d) > 24) far++
}
console.log(`DIFF ${(sum / qa.length).toFixed(3)} far ${((far / qa.length) * 300).toFixed(2)}% ${id} ${names}`)
console.log(`QGIS     ${await stats(qgis)}\nMapLibre ${await stats(vector)}\n${ids.length} layers: ${ids.join(' ')}`)
