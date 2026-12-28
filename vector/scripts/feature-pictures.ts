/**
 * Pictures of the example pages (`src/features/`, `src/stamen/`), and render tests for our proposals:
 *
 *   docs/maplibre-progress/16-proposals/<id>.png   released | patched
 *   docs/maplibre-progress/17-stamen/<id>.png      original, if there is one | vector style of today | now
 *   out/render-tests/<id>/style.json, image/*.png  for `test/integration/` of maplibre-gl-js;
 *                                                  `UPDATE=1 npm run test-render` there adds `expected.png`
 *
 * Needs `bun run dev`; another address: PREVIEW_URL.
 */
import { mkdir, writeFile } from 'node:fs/promises'
import path from 'node:path'

import { chromium, type Page } from 'playwright'
import sharp from 'sharp'

import { FEATURES } from '../src/features/features'
import { EXAMPLES } from '../src/stamen/stamen'

const ROOT = path.resolve(import.meta.dir, '..')
const PROGRESS = path.resolve(ROOT, '../docs/maplibre-progress')
const TESTS = path.join(ROOT, 'out/render-tests')
const GAP = 8

await mkdir(path.join(TESTS, 'image'), { recursive: true })

const browser = await chromium.launch({ channel: 'chrome', args: ['--use-angle=metal'] })
const context = await browser.newContext({ viewport: { width: 1100, height: 900 }, deviceScaleFactor: 2 })
const open = async (file: string) => {
  const page = await context.newPage()
  await page.goto(`${process.env.PREVIEW_URL ?? 'http://localhost:5177'}/${file}`)
  await page.addStyleTag({ content: '.maplibregl-control-container { display: none }' })
  return page
}
/** Colours with soft changes need all 24 bits. */
const FULL_COLOUR = ['line-cross-fade', 'crossfade', 'soft-landcover']
async function picture(page: Page, id: string, dir: string, wait: number) {
  await page.locator(`#${id}`).scrollIntoViewIfNeeded()
  await page.waitForTimeout(wait)
  const maps = page.locator(`#${id} .map`)
  const shots = []
  for (const map of await maps.all()) shots.push(await map.screenshot())
  const { width, height } = await sharp(shots[0]!).metadata()
  const full = FULL_COLOUR.includes(id)
  await mkdir(path.join(PROGRESS, dir), { recursive: true })
  await sharp({ create: { width: shots.length * (width! + GAP) - GAP, height: height!, channels: 3, background: '#fff' } })
    .composite(shots.map((input, i) => ({ input, left: i * (width! + GAP), top: 0 })))
    .png({ palette: !full, quality: full ? 100 : 90 }).toFile(path.join(PROGRESS, dir, `${id}.png`))
}
const page = await open('features.html')

const images = await page.evaluate(async () => {
  const module = '/src/features/features.ts'
  const { drawImages } = (await import(/* @vite-ignore */ module)) as typeof import('../src/features/features')
  const out: Record<string, string> = {}
  drawImages((id, image) => {
    const canvas = Object.assign(document.createElement('canvas'), { width: image.width, height: image.height })
    canvas.getContext('2d')!.putImageData(image, 0, 0)
    out[id] = canvas.toDataURL().split(',')[1]!
  })
  return out
})
for (const [id, data] of Object.entries(images)) await writeFile(path.join(TESTS, 'image', `${id}.png`), Buffer.from(data, 'base64'))

for (const f of FEATURES) {
  await picture(page, f.id, '16-proposals', 1200)
  if (f.moving) continue
  const json = JSON.stringify(f.patched)
  const used = Object.keys(images).filter((id) => json.includes(`"${id}"`))
  const { sources, layers, ...rest } = f.patched
  const operations = [['wait'], ...used.map((id) => ['addImage', id, `./image/${id}.png`, { pixelRatio: 2 }]), ['wait']]
  const style = { ...rest, metadata: { test: { width: 256, height: 256, operations } }, center: [0, 0], zoom: f.zoom, sources, layers }
  await mkdir(path.join(TESTS, f.id), { recursive: true })
  await writeFile(path.join(TESTS, f.id, 'style.json'), `${JSON.stringify(style, null, 2)}\n`)
}
const stamen = await open('stamen.html')
for (const card of EXAMPLES) await picture(stamen, card.id, '17-stamen', 4000)
await browser.close()
console.log(`${FEATURES.length + EXAMPLES.length} pictures → ${PROGRESS}`)
