/**
 * Sprites for the compiled QGIS style, one image per tile zoom ("LOD") at the size it is
 * drawn, so nothing is minified by the GPU:
 *
 *   public/sprites/patterns-<zoom>[@2x]  fill patterns (`src/qgis/compile.ts` patterns)
 *   public/sprites/symbols-<zoom>        marker icons (`out/icons.json` from the export)
 *
 * Ids end in `/<zoom>`; the app loads a sheet when a tile needs it (`src/lib/images-on-demand.ts`). Run after `bun run export`: `bun run sprite`.
 */
import { mkdir, writeFile } from 'node:fs/promises'
import path from 'node:path'

import sharp, { type OverlayOptions, type WebpOptions } from 'sharp'

import { alphaOf } from '../src/qgis/colour'
import { compileQgisStyle, ICON_LODS, ICON_RADIUS_PX, MERCATOR_SCALE, PATTERN_LODS, pxPerMapUnit, scaleAtZoom, type PatternRecipe } from '../src/qgis/compile'
import { aspectOf, iconSvg, opSvg, readStyleFile } from '../src/qgis/icon-svg'
import { resolveMarker, type Op } from '../src/qgis/markers'
import { sheetOf, SYMBOL_PREFIX, type SheetEntry } from '../src/style/sheets'

const ROOT = path.resolve(import.meta.dir, '..')
const OUT = path.join(ROOT, 'public', 'sprites')
/** Icons are stored at twice their size at the lower end of the tile zoom. */
const ICON_OVERSAMPLE = 2
/** Width of a sheet. */
const ROW_PX = 2048
const MAX_ICON_RADIUS_PX = 256

sharp.concurrency(2)

/** `content`: the image starts on a whole pixel (see `apply-icon-snap.py`). */
type Image = { id: string; png: Buffer; width: number; height: number; pixelRatio: number; content?: SheetEntry['content'] }
type Icon = { radius: number; ops?: Op[]; lods?: Record<string, Op[]>; zooms: [number, number]; shadow?: { blurMU: number; colour: string }; width?: number }

/** Runs `f` over `items`, four at a time. */
async function pool<T, R>(items: T[], f: (item: T) => Promise<R>): Promise<R[]> {
  const out: R[] = new Array(items.length)
  let next = 0
  await Promise.all(Array.from({ length: 4 }, async () => {
    while (next < items.length) {
      const i = next++
      out[i] = await f(items[i]!)
    }
  }))
  return out
}

// ---------------------------------------------------------------- icons

/** A single picture: averaged over the source pixels, as Qt does; soft shadows need little resolution. */
async function photoImage(id: string, op: Op, radiusPx: number): Promise<Image> {
  const src = await rawImage(readStyleFile(op.ref)!)
  const oversample = op.ref.includes('_shadow/') ? 0.5 : ICON_OVERSAMPLE
  const r = Math.min(MAX_ICON_RADIUS_PX, Math.max(2, radiusPx * oversample))
  const width = Math.min(src.width, Math.max(1, Math.ceil(op.w * r)))
  const height = Math.max(1, Math.round((op.h ? op.h / op.w : src.height / src.width) * width))
  const image = sharp(await areaAverage(src, width, height)).ensureAlpha()
  const png = await (op.opacity === undefined ? image : sharp(await image.png().toBuffer()).composite([{ input: Buffer.from([255, 255, 255, Math.round(op.opacity * 255)]), raw: { width: 1, height: 1, channels: 4 }, tile: true, blend: 'dest-in' }]))
    .extend({ top: 1, bottom: 1, left: 1, right: 1, background: '#0000' }).png().toBuffer()
  return { id, png, width: width + 2, height: height + 2, pixelRatio: width / (op.w * ICON_RADIUS_PX) }
}

/** An upright SVG as in QGIS: a square one fills the whole pixels, others keep their size and are cut. */
async function uprightImage(id: string, op: Op, icon: Icon, z: number): Promise<Image> {
  const aspect = op.h ? op.h / op.w : aspectOf(op.ref)
  const exact = [icon.width! * pxPerMapUnit(z), icon.width! * aspect * pxPerMapUnit(z)] as const
  const [pxW, pxH] = [Math.max(1, Math.floor(exact[0])), Math.max(1, Math.floor(exact[1]))]
  const [w, h] = Math.abs(aspect - 1) < 1e-4 ? [2, 2] : [(2 * exact[0]) / pxW, (2 * exact[1]) / pxH]
  const [width, height] = [pxW * ICON_OVERSAMPLE, pxH * ICON_OVERSAMPLE]
  const png = await sharp(Buffer.from(iconSvg([{ ...op, x: 0, y: 0, w, h, strokeWidth: ((op.strokeWidth ?? 0) * w) / op.w }], width, height)), { density: 72 }).ensureAlpha().png().toBuffer()
  return { id, png, width, height, pixelRatio: width / ((icon.width! / icon.radius) * ICON_RADIUS_PX), content: [0, 0, width, height] }
}

async function iconImages(id: string, icon: Icon): Promise<Image[]> {
  const images: Image[] = []
  for (const z of ICON_LODS) {
    if (z < icon.zooms[0] || z > icon.zooms[1]) continue
    const ops = icon.lods ? icon.lods[z] : icon.ops
    if (!ops) continue
    const photo = ops.length === 1 && ops[0]!.kind === 'image' && !icon.shadow ? ops[0]! : null
    if (photo) {
      images.push(await photoImage(`${id}/${z}`, photo, icon.radius * pxPerMapUnit(z)))
      continue
    }
    if (icon.width) {
      images.push(await uprightImage(`${id}/${z}`, ops[0]!, icon, z))
      continue
    }
    const scale = pxPerMapUnit(z) * ICON_OVERSAMPLE
    // Radius in stored pixels; tiny icons keep enough pixels for their colour.
    const r = Math.min(MAX_ICON_RADIUS_PX, Math.max(2, icon.radius * scale))
    const pad = 1
    const size = 2 * (Math.ceil(r) + pad)
    const inner = Math.ceil(r)
    const pixelRatio = inner / ICON_RADIUS_PX
    const svg = iconSvg(ops, 2 * inner)
    const png = await sharp(Buffer.from(svg), { density: 72, limitInputPixels: false })
      .ensureAlpha()
      .extend({ top: pad, bottom: pad, left: pad, right: pad, background: '#0000' })
      .png()
      .toBuffer()
    images.push({ id: `${id}/${z}`, png, width: size, height: size, pixelRatio })
    if (icon.shadow) {
      const radius = Math.round(icon.shadow.blurMU * pxPerMapUnit(z))
      const perPx = (ICON_OVERSAMPLE * inner) / r
      const margin = Math.ceil(blurReach(radius) * perPx) + 1
      const alpha = await sharp(png).extend({ top: margin, bottom: margin, left: margin, right: margin, background: '#0000' }).extractChannel('alpha').toBuffer()
      const s = size + 2 * margin
      const soft = await qgisBlur(alpha, s, radius, perPx)
      const shadow = await sharp({ create: { width: s, height: s, channels: 3, background: icon.shadow.colour } }).joinChannel(soft).png().toBuffer()
      images.push({ id: `${id}~/${z}`, png: shadow, width: s, height: s, pixelRatio })
    }
  }
  return images
}

/** Share of the new pixel (sixteenths) by radius in QgsImageOperation::stackBlur; same as in the `*-layer-blur` patch. */
const BLUR_SHARE = [16, 14, 10, 8, 6, 5, 5, 4, 3, 3, 3, 3, 2, 2, 2, 2, 2]
const blurDecay = (radius: number) => 1 - BLUR_SHARE[radius]! / 16
/** Pixels until less than 2 % are left. */
const blurReach = (radius: number) => (radius === 0 ? 0 : radius > 16 ? radius : Math.log(0.02) / Math.log(blurDecay(radius)))

/** Blur of a square alpha channel. `radius` in QGIS px, `perPx` image pixels per QGIS px. */
async function qgisBlur(alpha: Buffer, size: number, radius: number, perPx: number): Promise<Buffer> {
  if (radius === 0) return alpha
  if (radius > 16) return sharp(alpha).blur((radius / 3) * perPx).toColourspace('b-w').png().toBuffer()
  const data = Float32Array.from(await sharp(alpha).toColourspace('b-w').raw().toBuffer())
  const share = 1 - blurDecay(radius) ** (1 / perPx)
  const pass = (start: number, step: number) => {
    let acc = data[start]!
    for (let k = 1, i = start + step; k < size; k++, i += step) data[i] = acc += (data[i]! - acc) * share
  }
  const end = size - 1
  for (let k = 0; k < size; k++) {
    pass(k, size)
    pass(end * size + k, -size)
  }
  for (let k = 0; k < size; k++) {
    pass(k * size, 1)
    pass(k * size + end, -1)
  }
  return sharp(Buffer.from(Uint8Array.from(data, Math.round)), { raw: { width: size, height: size, channels: 1 } }).png().toBuffer()
}

// ---------------------------------------------------------------- patterns

/** Whole px size for `n` periods, so the drawn period is exact. */
function periods(period: number, max: number): { n: number; px: number } {
  let best = { n: 1, px: Math.max(1, Math.round(period)), error: Infinity }
  for (let n = 1; n * period <= Math.max(max, period); n++) {
    const px = Math.max(1, Math.round(n * period))
    const error = Math.abs(px / n / period - 1)
    if (error < best.error - 1e-6) best = { n, px, error }
    if (error < 0.0005) break
  }
  return best
}

const empty = (w: number, h: number) => sharp({ create: { width: w, height: h, channels: 4, background: '#0000' } }).png().toBuffer()
const svgPng = (w: number, h: number, body: string) =>
  sharp(Buffer.from(`<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="${w}" height="${h}">${body}</svg>`)).ensureAlpha().png().toBuffer()

type Raw = { data: Buffer; width: number; height: number }
const rawImage = async (file: string | Buffer): Promise<Raw> => {
  const { data, info } = await sharp(file).ensureAlpha().raw().toBuffer({ resolveWithObject: true })
  return { data, width: info.width, height: info.height }
}

/** Smaller copy, each pixel the mean of the area it covers (Qt's smooth scaling). */
async function areaAverage(src: Raw, width: number, height: number): Promise<Buffer> {
  const spans = (n: number, m: number) => Array.from({ length: m }, (_, i) => {
    const [a, b] = [(i * n) / m, ((i + 1) * n) / m]
    const out: [number, number][] = []
    for (let j = Math.floor(a); j < Math.min(n, Math.ceil(b)); j++) out.push([j, ((Math.min(b, j + 1) - Math.max(a, j)) * m) / n])
    return out
  })
  const [xs, ys] = [spans(src.width, width), spans(src.height, height)]
  const data = Buffer.alloc(width * height * 4)
  ys.forEach((ySpan, y) => xs.forEach((xSpan, x) => {
    const sum = [0, 0, 0, 0]
    for (const [j, fy] of ySpan) for (const [i, fx] of xSpan) {
      const o = (j * src.width + i) * 4
      const a = src.data[o + 3]! * fx * fy
      for (let c = 0; c < 3; c++) sum[c]! += src.data[o + c]! * a
      sum[3]! += a
    }
    const o = (y * width + x) * 4
    for (let c = 0; c < 3; c++) data[o + c] = sum[3] ? Math.round(sum[c]! / sum[3]!) : 0
    data[o + 3] = Math.round(sum[3]!)
  }))
  return sharp(data, { raw: { width, height, channels: 4 } }).png().toBuffer()
}

async function patternImages(id: string, p: PatternRecipe, ratio: number): Promise<Image[]> {
  if (p.kind === 'pixel') {
    const png = await sharp(readStyleFile(p.file.replace(/^\//, ''))!).ensureAlpha().png().toBuffer({ resolveWithObject: true })
    return [{ id, png: png.data, width: png.info.width, height: png.info.height, pixelRatio: 1 }]
  }
  if (p.kind === 'diagonal-cross') {
    // Qt::DiagCrossPattern: an 8 px tile with both diagonals, not antialiased.
    if (alphaOf(p.colour) === 0) return [{ id, png: await empty(8, 8), width: 8, height: 8, pixelRatio: 1 }]
    const dots = Array.from({ length: 8 }, (_, i) => `<rect x="${i}" y="${i}" width="1" height="1"/><rect x="${7 - i}" y="${i}" width="1" height="1"/>`).join('')
    return [{ id, png: await svgPng(8, 8, `<g fill="${p.colour}">${dots}</g>`), width: 8, height: 8, pixelRatio: 1 }]
  }
  const out: Image[] = []
  for (const z of PATTERN_LODS) {
    let pr = ratio
    const mu = pxPerMapUnit(z)
    if (p.kind === 'raster') {
      // QGIS rounds the width to whole pixels and never enlarges the image.
      const src = await rawImage(readStyleFile(p.file.replace(/^\//, ''))!)
      const natural = Math.max(1, Math.round(p.widthMU * mu))
      if (natural * pr > src.width * 1.2) pr = 1
      const width = Math.min(src.width, natural * pr)
      const height = Math.max(1, Math.round((width * src.height) / src.width))
      out.push({ id: `${id}/${z}`, png: await areaAverage(src, width, height), width, height, pixelRatio: pr })
    } else if (p.kind === 'hatch') {
      const h = periods(p.distanceMU * mu * pr, 256)
      const step = h.px / h.n
      const stroke = p.strokeMU * mu * pr
      const lines = Array.from({ length: h.n }, (_, i) => `<rect x="0" y="${(i + 0.5) * step - stroke / 2}" width="8" height="${stroke}"/>`).join('')
      out.push({ id: `${id}/${z}`, png: await svgPng(8, h.px, `<g fill="${p.colour}">${lines}</g>`), width: 8, height: h.px, pixelRatio: pr })
    } else {
      const [px, py] = [p.dx * (p.shift[1] ? 2 : 1), p.dy * (p.shift[0] ? 2 : 1)]
      const [w, h] = [periods(px * mu * pr, 512), periods(py * mu * pr, 512)]
      const marker = resolveMarker(p.symbol!, { props: {}, vars: { '@mercator_scale': MERCATOR_SCALE, '@map_scale': scaleAtZoom(z), '@project_folder': '' } }, aspectOf)
      if (!marker) throw new Error(`Empty pattern symbol ${id}`)
      const s = mu * pr
      const body: string[] = []
      for (let i = -1; i <= w.n * (p.shift[1] ? 2 : 1) + 1; i++) {
        for (let j = -1; j <= h.n * (p.shift[0] ? 2 : 1) + 1; j++) {
          const x = i * p.dx + (j & 1 ? p.shift[0] : 0) + p.offset[0]
          const y = j * p.dy + (i & 1 ? p.shift[1] : 0) + p.offset[1]
          const [kx, ky] = [w.px / (w.n * px), h.px / (h.n * py)]
          body.push(`<g transform="translate(${x * kx} ${y * ky}) rotate(${marker.rotate}) scale(${marker.radius * s})">${marker.ops.map((o) => opSvg(o, 1 / (marker.radius * s))).join('')}</g>`)
        }
      }
      out.push({ id: `${id}/${z}`, png: await svgPng(w.px, h.px, body.join('')), width: w.px, height: h.px, pixelRatio: pr })
    }
  }
  return out
}

// ---------------------------------------------------------------- sheets

/** One sheet per zoom. Images with the same pixels share their place. */
async function writeSheets(images: Image[], ending: string, webp: WebpOptions) {
  const sheets = new Map<string, Image[]>()
  for (const i of images) sheets.set(sheetOf(i.id), [...(sheets.get(sheetOf(i.id)) ?? []), i])
  for (const [sheet, members] of sheets) {
    const sorted = [...members].sort((a, b) => b.height - a.height || b.width - a.width || (a.id < b.id ? -1 : 1))
    let [x, y, rowH, width] = [0, 0, 0, 0]
    const json: Record<string, SheetEntry> = {}
    const places = new Map<string, { x: number; y: number }>()
    const at: OverlayOptions[] = []
    for (const i of sorted) {
      const key = `${i.width}×${i.height} ${Bun.hash(i.png)}`
      let place = places.get(key)
      if (!place) {
        if (x > 0 && x + i.width > ROW_PX) [x, y, rowH] = [0, y + rowH, 0]
        place = { x, y }
        places.set(key, place)
        at.push({ input: i.png, left: x, top: y })
        rowH = Math.max(rowH, i.height)
        x += i.width
        width = Math.max(width, x)
      }
      json[i.id] = { ...place, width: i.width, height: i.height, pixelRatio: i.pixelRatio, ...(i.content ? { content: i.content } : {}) }
    }
    const height = y + rowH
    const raw = await sharp({ create: { width, height, channels: 4, background: '#0000' }, limitInputPixels: false }).composite(at).raw().toBuffer()
    const file = path.join(OUT, `${sheet}${ending}`)
    const { size } = await sharp(raw, { raw: { width, height, channels: 4 }, limitInputPixels: false }).webp(webp).toFile(`${file}.webp`)
    await writeFile(`${file}.json`, JSON.stringify(json))
    console.log(`[sprite] ${sheet}${ending}: ${width}×${height}, ${members.length} images, ${(size / 1024).toFixed(0)} KiB`)
  }
}

await mkdir(OUT, { recursive: true })
const patterns = [...compileQgisStyle().patterns]
for (const ratio of [1, 2]) {
  const images = (await pool(patterns, ([id, p]) => patternImages(id, p, ratio))).flat()
  await writeSheets(images, ratio === 2 ? '@2x' : '', { nearLossless: true, quality: 40 })
}
if (process.argv.includes('--patterns')) process.exit(0)
const icons = Object.entries((await Bun.file(path.join(ROOT, 'out', 'icons.json')).json()) as Record<string, Icon>)
const iconSheets = (await pool(icons, ([id, i]) => iconImages(id, i))).flat()
await writeSheets(iconSheets.map((i) => ({ ...i, id: SYMBOL_PREFIX + i.id })), '', { quality: 90, alphaQuality: 100, smartSubsample: true })
