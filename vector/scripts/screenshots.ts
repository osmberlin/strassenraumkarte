/**
 * Capture raster vs vector at each compare location, pixelmatch, write gallery.
 *
 * Prerequisites: `bun run dev` and preferably `./render/preview_server.py` for raster.
 *
 * Usage: `bun run screenshots` (other places: see `shot-locations.ts`)
 */
import { mkdir, writeFile } from 'node:fs/promises'
import path from 'node:path'

import { chromium, type Page } from 'playwright'
import pixelmatch from 'pixelmatch'
import { PNG } from 'pngjs'

import type { CompareLocation } from '../locations'
import { shotLocations } from './shot-locations'

const ROOT = path.resolve(import.meta.dir, '..')
// SHOT_OUT lets before/after runs live side by side (e.g. compare-output/before).
const OUT = path.resolve(ROOT, process.env.SHOT_OUT ?? 'compare-output')
const BASE = process.env.PREVIEW_URL ?? 'http://127.0.0.1:5177'
const VIEWPORT = { width: 1280, height: 800 }

async function readPng(file: string): Promise<PNG> {
  const buf = Buffer.from(await Bun.file(file).arrayBuffer())
  return PNG.sync.read(buf)
}

function cropRgba(img: PNG, width: number, height: number): Buffer {
  if (img.width === width && img.height === height) return img.data
  const out = Buffer.alloc(width * height * 4)
  for (let y = 0; y < height; y++) {
    img.data.copy(out, y * width * 4, y * img.width * 4, (y * img.width + width) * 4)
  }
  return out
}

/**
 * Centre of `loc`, moved by less than a pixel so that the 256 px raster tiles land on whole
 * screen pixels. Otherwise the reference is resampled (blurred) before it is compared.
 */
function alignedCentre(loc: CompareLocation, pane: { width: number; height: number }) {
  const world = 512 * 2 ** loc.zoom
  const sin = Math.sin((loc.latitude * Math.PI) / 180)
  const x = ((loc.longitude + 180) / 360) * world
  const y = (0.5 - Math.log((1 + sin) / (1 - sin)) / (4 * Math.PI)) * world
  const snap = (v: number, size: number) => Math.round(v - size / 2) + size / 2
  const [ax, ay] = [snap(x, pane.width), snap(y, pane.height)]
  return {
    lng: (ax / world) * 360 - 180,
    lat: (Math.atan(Math.sinh(Math.PI * (1 - (2 * ay) / world))) * 180) / Math.PI,
  }
}

async function shoot(page: Page, loc: CompareLocation) {
  // Explicit panes: the default also shows the Rust raster pane, which would be nth(1).
  const open = async (map: string) => {
    await page.goto(`${BASE}/?compare=1&mode=side-by-side&panes=qgis,vector&location=intersection&map=${map}`, { timeout: 60_000 })
    await page.locator('.compare-pane').nth(1).waitFor()
  }
  const at = (c: { lng: number; lat: number }) => `${loc.zoom}/${c.lat.toFixed(9)}/${c.lng.toFixed(9)}`
  await open(at({ lng: loc.longitude, lat: loc.latitude }))
  const panes = page.locator('.compare-pane')
  const box = (await panes.nth(1).boundingBox())!
  await open(at(alignedCentre(loc, box)))
  // Both maps idle, with layers added (`window.__compareIdle`, set by the compare page).
  await page.waitForFunction(() => (window as unknown as { __compareIdle?: number }).__compareIdle! >= 2, undefined, { timeout: 60_000 })
  // Only the maps count, not the pane titles and buttons above them.
  await page.addStyleTag({ content: '.compare-pane > :not(.maplibregl-map, :has(.maplibregl-map)), .maplibregl-control-container { visibility: hidden !important }' })
  await page.waitForTimeout(300)

  const rasterPath = path.join(OUT, `${loc.id}-raster.png`)
  const vectorPath = path.join(OUT, `${loc.id}-vector.png`)
  const diffPath = path.join(OUT, `${loc.id}-diff.png`)
  await panes.nth(0).screenshot({ path: rasterPath })
  await panes.nth(1).screenshot({ path: vectorPath })

  // Panes can differ by a pixel (flex rounding) — compare the common top-left area.
  const imgA = await readPng(rasterPath)
  const imgB = await readPng(vectorPath)
  const width = Math.min(imgA.width, imgB.width)
  const height = Math.min(imgA.height, imgB.height)
  const [a, b] = [cropRgba(imgA, width, height), cropRgba(imgB, width, height)]
  const diff = new PNG({ width, height })
  const mismatched = pixelmatch(a, b, diff.data, width, height, { threshold: 0.1 })
  await writeFile(diffPath, PNG.sync.write(diff))
  // Mean absolute colour difference per channel (0–255): also sees differences below the threshold.
  let sum = 0
  for (let i = 0; i < a.length; i++) if (i % 4 !== 3) sum += Math.abs(a[i]! - b[i]!)
  const score = mismatched / (width * height)
  const mean = sum / (width * height * 3)
  console.log(`[shot] ${loc.id.padEnd(20)} diff ${(score * 100).toFixed(2).padStart(5)} %   mean colour error ${mean.toFixed(2)}`)
  return { id: loc.id, label: loc.label, diff: score, mean, raster: path.basename(rasterPath), vector: path.basename(vectorPath), diffPng: path.basename(diffPath) }
}

async function main() {
  await mkdir(OUT, { recursive: true })
  // `SHOT_GL=swiftshader` renders without a GPU (slower, same result up to antialiasing).
  const browser = await chromium.launch({
    headless: true,
    args: process.env.SHOT_GL === 'swiftshader' ? ['--use-gl=angle', '--use-angle=swiftshader-webgl'] : ['--use-angle=metal', '--ignore-gpu-blocklist'],
  })

  const rows: {
    id: string
    label: string
    diff: number
    mean: number
    raster: string
    vector: string
    diffPng: string
  }[] = []

  const only = process.env.SHOT_ONLY?.split(',')
  const queue = shotLocations().filter((l) => !only || only.includes(l.id))
  async function worker(first: boolean) {
    const page = await browser.newPage({ viewport: VIEWPORT })
    // Warm-up: the first load after a source edit triggers Vite's dependency re-optimisation
    // and a full reload, which used to leave the first location blank.
    if (first) await page.goto(`${BASE}/?compare=1&mode=side-by-side&panes=qgis,vector`, { waitUntil: 'networkidle', timeout: 60_000 })
    for (let loc = queue.shift(); loc; loc = queue.shift()) rows.push(await shoot(page, loc))
    await page.close()
  }
  await Promise.all([true, false, false].map(worker))
  await browser.close()

  rows.sort((a, b) => b.diff - a.diff)

  const html = `<!doctype html>
<html lang="en">
<meta charset="utf-8"/>
<title>Straßenraumkarte raster/vector compare</title>
<style>
  body { font-family: system-ui, sans-serif; margin: 1.5rem; background: #111; color: #eee; }
  h1 { font-size: 1.25rem; }
  .card { margin: 1.5rem 0; padding: 1rem; background: #1c1c1c; border-radius: 8px; }
  .row { display: grid; grid-template-columns: repeat(3, 1fr); gap: 0.75rem; }
  img { width: 100%; height: auto; background: #333; }
  .meta { color: #aaa; font-size: 0.85rem; margin-bottom: 0.75rem; }
</style>
<h1>Raster / vector / diff (sorted by mismatch)</h1>
<p class="meta">Generated ${new Date().toISOString()} · viewport ${VIEWPORT.width}×${VIEWPORT.height}</p>
${rows
  .map(
    (r) => `
<section class="card">
  <h2>${r.label} <span class="meta">(${r.id}) · ${(r.diff * 100).toFixed(2)}% diff</span></h2>
  <div class="row">
    <figure><figcaption>Raster</figcaption><img src="${r.raster}" alt="raster"/></figure>
    <figure><figcaption>Vector</figcaption><img src="${r.vector}" alt="vector"/></figure>
    <figure><figcaption>Diff</figcaption><img src="${r.diffPng}" alt="diff"/></figure>
  </div>
</section>`,
  )
  .join('\n')}
</html>`

  await writeFile(path.join(OUT, 'index.html'), html)
  await writeFile(path.join(OUT, 'scores.json'), JSON.stringify(rows, null, 2))
  const average = (f: (r: (typeof rows)[number]) => number) => rows.reduce((t, r) => t + f(r), 0) / rows.length
  console.log(`[shot] average              diff ${(average((r) => r.diff) * 100).toFixed(2)} %   mean colour error ${average((r) => r.mean).toFixed(2)}`)
  console.log(`[shot] gallery → ${path.join(OUT, 'index.html')}`)

}

main().catch((err) => {
  console.error(err)
  process.exit(1)
})
