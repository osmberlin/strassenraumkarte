/** Icon recipe → SVG document (export/sprite side, needs the files below `style/`). */
import { readFileSync } from 'node:fs'
import path from 'node:path'

import { alphaOf } from './colour'
import type { Op } from './markers'

const STYLE = path.resolve(import.meta.dir, '..', '..', '..', 'style')

const V = 1 / (1 + Math.SQRT2)
const S = Math.sqrt(3) / 2
const star = [288, 216, 144, 72, 0].map((d) => [Math.sin((d * Math.PI) / 180), -Math.cos((d * Math.PI) / 180)])
const poly = (pts: number[][]) => `M${pts.map((p) => p.map((v) => +v.toFixed(4)).join(' ')).join('L')}Z`

/** QGIS simple marker shapes, half size 1 (qgsmarkersymbollayer.cpp). */
const SHAPES: Record<string, string> = {
  circle: 'M-1 0A1 1 0 1 1 1 0A1 1 0 1 1 -1 0Z',
  square: poly([[-1, -1], [1, -1], [1, 1], [-1, 1]]),
  half_square: poly([[-1, -1], [0, -1], [0, 1], [-1, 1]]),
  triangle: poly([[-1, 1], [1, 1], [0, -1]]),
  equilateral_triangle: poly([[-S, 0.5], [S, 0.5], [0, -1]]),
  semi_circle: 'M-1 0A1 1 0 0 1 1 0Z',
  hexagon: poly([[-S, -0.5], [-S, 0.5], [0, 1], [S, 0.5], [S, -0.5], [0, -1]]),
  pentagon: poly(star),
  octagon: poly([[-V, 1], [V, 1], [1, V], [1, -V], [V, -1], [-V, -1], [-1, -V], [-1, V]]),
  trapezoid: poly([[0.5, -0.5], [1, 0.5], [-1, 0.5], [-0.5, -0.5]]),
  arrow: poly([[0, -1], [0.5, -0.5], [0.25, -0.5], [0.25, 1], [-0.25, 1], [-0.25, -0.5], [-0.5, -0.5]]),
  filled_arrowhead: poly([[0, 0], [-1, 1], [-1, -1]]),
  arrowhead: 'M-1 -1L0 0L-1 1',
  line: 'M0 -1L0 1',
  cross: 'M-1 0L1 0M0 -1L0 1',
  cross2: 'M-1 -1L1 1M1 -1L-1 1',
}

const CAP: Record<string, string> = { flat: 'butt', square: 'square', round: 'round' }

const files = new Map<string, Buffer | null>()
export function readStyleFile(file: string): Buffer | null {
  let buf = files.get(file)
  if (buf === undefined) {
    try {
      buf = readFileSync(path.join(STYLE, file))
    } catch {
      buf = null
    }
    files.set(file, buf)
  }
  return buf
}

type SvgInfo = { viewBox: [number, number, number, number]; body: string; rootAttrs: string }
const svgs = new Map<string, SvgInfo | null>()
function svgInfo(file: string): SvgInfo | null {
  let info = svgs.get(file)
  if (info === undefined) {
    const text = readStyleFile(file)?.toString('utf8')
    const m = text && /<svg\b([^>]*)>([\s\S]*)<\/svg>/.exec(text)
    if (!m) info = null
    else {
      const attr = (name: string) => new RegExp(`(?:^|\\s)${name}\\s*=\\s*["']([^"']*)["']`).exec(m[1]!)?.[1]
      const box = attr('viewBox')?.trim().split(/[\s,]+/).map(Number)
      const w = Number.parseFloat(attr('width') ?? '')
      const h = Number.parseFloat(attr('height') ?? '')
      const viewBox = box?.length === 4 ? box : [0, 0, w, h]
      const rootAttrs = (m[1]!.match(/(?:^|\s)(?:fill|stroke|stroke-[\w-]+|style|xmlns:\w+|fill-rule|opacity)\s*=\s*(?:"[^"]*"|'[^']*')/g) ?? []).join(' ')
      info = { viewBox: viewBox as SvgInfo['viewBox'], body: m[2]!, rootAttrs }
    }
    svgs.set(file, info)
  }
  return info
}

const aspects = new Map<string, number>()
/** Height / width of an image below `style/`. */
export function aspectOf(file: string): number {
  let a = aspects.get(file)
  if (a === undefined) {
    a = 1
    if (file.endsWith('.svg')) {
      const box = svgInfo(file)?.viewBox
      if (box && box[2] > 0) a = box[3] / box[2]
    } else {
      const png = readStyleFile(file)
      if (png && png.length > 24) a = png.readUInt32BE(20) / png.readUInt32BE(16)
    }
    aspects.set(file, a)
  }
  return a
}

/** Replaces QGIS `param(name) default` placeholders. `strokeWidth` in user units of the file. */
function fillParams(svg: string, fill: string, stroke: string, strokeWidth: number): string {
  const values: Record<string, string> = {
    fill, 'fill-opacity': String(alphaOf(fill)), outline: stroke, 'outline-width': String(+strokeWidth.toFixed(4)),
    'outline-opacity': String(alphaOf(stroke)), 'stroke-width': String(+strokeWidth.toFixed(4)), 'stroke-opacity': String(alphaOf(stroke)),
  }
  return svg
    .replace(/(["':]\s*)param\(([\w-]+)\)([^"';]*)/g, (whole, lead: string, name: string) => (name in values ? lead + values[name] : whole))
}

/** Hairlines of zero-width pens: one device pixel; `px` = user units per output pixel. */
export function opSvg(op: Op, px: number): string {
  const t = `translate(${op.x} ${op.y}) rotate(${op.angle})`
  const g = (inner: string) => `<g transform="${t}"${op.opacity !== undefined ? ` opacity="${op.opacity}"` : ''}>${inner}</g>`
  const paint = (scale: number) =>
    `fill="${op.fill ?? 'none'}" ` +
    (op.stroke
      ? `stroke="${op.stroke}" stroke-width="${((op.strokeWidth || px) / scale).toFixed(5)}" stroke-linecap="${CAP[op.cap ?? 'square'] ?? 'square'}" stroke-linejoin="${op.join ?? 'bevel'}"`
      : 'stroke="none"')
  switch (op.kind) {
    case 'shape': {
      const shape = SHAPES[op.ref]
      if (!shape) throw new Error(`QGIS marker shape ${op.ref}`)
      const s = op.w / 2
      return g(`<path d="${shape}" transform="scale(${s})" ${paint(s)}/>`)
    }
    case 'svg': {
      const info = svgInfo(op.ref)
      if (!info) return ''
      const [, , vw, vh] = info.viewBox
      const h = op.h ?? (op.w * vh) / vw
      const body = fillParams(info.body, op.fill ?? '#000', op.stroke ?? 'none', ((op.strokeWidth ?? 0) * vw) / op.w)
      return g(
        `<svg x="${-op.w / 2}" y="${-h / 2}" width="${op.w}" height="${h}" viewBox="${info.viewBox.join(' ')}" preserveAspectRatio="none" ${fillParams(info.rootAttrs, op.fill ?? '#000', op.stroke ?? 'none', ((op.strokeWidth ?? 0) * vw) / op.w)}>${body}</svg>`,
      )
    }
    case 'image': {
      const png = readStyleFile(op.ref)
      if (!png) return ''
      const h = op.h ?? op.w * aspectOf(op.ref)
      return g(`<image x="${-op.w / 2}" y="${-h / 2}" width="${op.w}" height="${h}" preserveAspectRatio="none" href="data:image/png;base64,${png.toString('base64')}"/>`)
    }
    case 'text':
      // FontMarker: QGIS puts the baseline half the ascent below the point (DejaVu: 0.93 em).
      return g(`<text font-family="DejaVu Sans, Verdana, sans-serif" font-weight="${op.bold ? 700 : 400}" font-size="${op.w}" text-anchor="middle" y="${op.w * 0.464}" ${paint(1)}>${op.ref}</text>`)
  }
}

/** The icon centre is the centre, the icon radius touches the border (`heightPx`: stretched). */
export function iconSvg(ops: Op[], sizePx: number, heightPx = sizePx): string {
  const px = 2 / sizePx
  // sharp/librsvg handles tiny user units badly: scale the radius to 1000.
  return `<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="${sizePx}" height="${heightPx}" viewBox="-1000 -1000 2000 2000" preserveAspectRatio="none"><g transform="scale(1000)">${ops.map((o) => opSvg(o, px)).join('')}</g></svg>`
}
