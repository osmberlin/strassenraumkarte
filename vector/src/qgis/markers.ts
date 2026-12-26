/**
 * QGIS marker symbols → one icon per feature.
 *
 * A QGIS marker symbol is a stack of marker layers whose size, rotation, offset, colours and
 * image can each depend on the feature. Rebuilding that from MapLibre layers would need one
 * symbol layer per marker layer and lose QGIS' drawing order (feature by feature). Instead the
 * tile export evaluates the whole stack for each feature and reduces it to
 *
 *   recipe (what the icon looks like, size- and rotation-free) + size + rotation.
 *
 * The recipe becomes a sprite image (`icon-svg.ts`), size and rotation become attributes.
 * Runs in the export only (Node/Bun), not in the browser.
 */
import { asNumber, asText, evaluate, isTrue, type Env, type Value } from './evaluate'
import { cssColour, alphaOf } from './colour'
import { parseExpression } from './parse'
import type { QgisSymbol, QgisSymbolLayer } from './style-data'

/** Lengths are in units of the icon radius, angles in degrees clockwise. */
export type Op = {
  kind: 'shape' | 'svg' | 'image' | 'text'
  /** Shape name, file below `style/`, or the character. */
  ref: string
  x: number
  y: number
  /** Width; `h` only when it differs from the natural aspect ratio. */
  w: number
  h?: number
  angle: number
  fill?: string
  stroke?: string
  /** 0 = hairline (one device pixel). */
  strokeWidth?: number
  cap?: string
  join?: string
  bold?: boolean
  opacity?: number
}

export type Marker = {
  ops: Op[]
  /** Icon radius in map units (Web-Mercator metres). */
  radius: number
  /** Degrees clockwise. */
  rotate: number
  /** Exact width of the first layer (map units). */
  width: number
  /** Offset taken out of the recipe (map units, y down), see `detach`. */
  shift?: [number, number]
}

const DEG = Math.PI / 180
const rotateBy = (x: number, y: number, deg: number): [number, number] => {
  const c = Math.cos(deg * DEG)
  const s = Math.sin(deg * DEG)
  return [x * c - y * s, x * s + y * c]
}

/** Paper units at the reference resolution (96 dpi) only matter for a handful of leftovers. */
export function unitToMapUnits(unit: string | undefined, env: Env): number {
  const px = Number(env.vars['@map_scale']) * (0.0254 / 96)
  switch (unit) {
    case undefined:
    case 'MapUnit': return 1
    // Map units of EPSG:3857 are "metres", so QGIS converts nothing here.
    case 'RenderMetersInMapUnits': return 1
    case 'MM': return (px * 96) / 25.4
    case 'Point': return (px * 96) / 72
    case 'Pixel': return px
  }
  throw new Error(`QGIS unit ${unit}`)
}

const dd = (l: { dd?: Record<string, string> }, key: string, env: Env): Value =>
  l.dd?.[key] ? evaluate(parseExpression(l.dd[key]!), env) : null

const pair = (v: Value): [number, number] => {
  const a = Array.isArray(v) ? v : asText(v).split(',')
  return [asNumber(a[0] ?? null) ?? 0, asNumber(a[1] ?? null) ?? 0]
}

const filePath = (name: string) => name.replace(/^\//, '')

/** Height / width of images; filled by the caller (needs the files). */
export type AspectOf = (file: string) => number

type Placed = Op & { rawAngle: boolean }

function placeLayer(l: QgisSymbolLayer, env: Env, lineAngle: number, alpha: number, aspectOf: AspectOf): Placed | null {
  const p = l.props
  const enabled = dd(l, 'enabled', env)
  if (l.dd?.enabled && !isTrue(enabled)) return null

  const sizeUnit = unitToMapUnits(p.size_unit, env)
  const num = (key: string, fallback: string | undefined, unit: number) =>
    (asNumber(dd(l, key, env)) ?? Number(fallback ?? 0)) * unit
  let w = num('size', p.size, sizeUnit)
  if (l.dd?.width) w = num('width', p.size, sizeUnit)
  if (!(w > 0)) return null

  const kind = l.class === 'SvgMarker' ? 'svg' : l.class === 'RasterMarker' ? 'image' : l.class === 'FontMarker' ? 'text' : 'shape'
  let ref = kind === 'shape' ? p.name! : kind === 'text' ? p.chr! : ''
  let h = w
  let natural = true
  if (kind === 'svg' || kind === 'image') {
    const name = dd(l, 'name', env)
    if (name === null || /\/\.svg$/.test(asText(name))) return null
    ref = filePath(asText(name))
    h = w * aspectOf(ref)
    const height = l.dd?.height ? num('height', undefined, sizeUnit) : Number(p.fixedAspectRatio ?? 0) > 0 && kind === 'image' ? 0 : 0
    if (height > 0) {
      h = height
      natural = false
    }
  }

  const ownAngle = asNumber(dd(l, 'angle', env)) ?? Number(p.angle ?? 0)
  const angle = ownAngle + lineAngle
  const offsetUnit = unitToMapUnits(p.offset_unit, env)
  let [ox, oy] = pair(l.dd?.offset ? (dd(l, 'offset', env) ?? p.offset ?? '0,0') : (p.offset ?? '0,0'))
  ox *= offsetUnit
  oy *= offsetUnit
  // Anchor points move the marker by half its size (0 = left/top, 1 = centre, 2 = right/bottom).
  ox += (1 - Number(p.horizontal_anchor_point ?? 1)) * (w / 2)
  oy += (1 - Number(p.vertical_anchor_point ?? 1)) * (h / 2)
  const [x, y] = rotateBy(ox, oy, angle)

  // A colour from OSM that is none falls back to the one of the symbol, as in QGIS.
  const colour = (key: string, own: string | undefined) => cssColour(asText(dd(l, key, env))) ?? cssColour(own || '#000') ?? undefined
  const fill = colour('fillColor', p.color)
  const stroke = colour('outlineColor', p.outline_color)
  const strokeWidth = num('outlineWidth', p.outline_width, unitToMapUnits(p.outline_width_unit, env))
  const line = kind === 'shape' && ['line', 'cross2', 'cross', 'arrowhead'].includes(ref)
  const op: Placed = { kind, ref, x, y, w, angle, rawAngle: !l.dd?.angle && lineAngle === 0 }
  if (!natural) op.h = h
  if (kind === 'image') {
    const a = asNumber(dd(l, 'alpha', env))
    const own = a === null ? Number(p.alpha ?? 1) : a / 100
    if (own * alpha <= 0.004) return null
    if (own * alpha < 1) op.opacity = own * alpha
    return op
  }
  if (alpha < 1) op.opacity = alpha
  if (kind === 'text') op.bold = /bold/i.test(p.font_style ?? '')
  if (!line && fill) op.fill = fill
  const strokeOn = kind === 'svg' || (kind === 'shape' && p.outline_style !== 'no') || (kind === 'text' && strokeWidth > 0)
  if (strokeOn && stroke && alphaOf(stroke) > 0) {
    op.stroke = stroke
    op.strokeWidth = strokeWidth
    if (kind === 'shape') {
      op.cap = p.cap_style
      op.join = p.joinstyle
    }
  }
  return op
}

/** Half extents of an op's rotated bounding box, measured from the icon centre. */
function reach(op: Op, aspectOf: AspectOf): number {
  const sw = (op.strokeWidth ?? 0) / 2
  const h = op.h ?? (op.kind === 'svg' || op.kind === 'image' ? op.w * aspectOf(op.ref) : op.w)
  if (op.kind === 'shape' && op.ref === 'circle') return Math.max(Math.abs(op.x), Math.abs(op.y)) + op.w / 2 + sw
  const hw = op.kind === 'shape' && op.ref === 'line' ? sw : op.w / 2 + sw
  const hh = h / 2 + sw
  let r = 0
  for (const [cx, cy] of [[hw, hh], [-hw, hh]] as const) {
    const [x, y] = rotateBy(cx, cy, op.angle)
    r = Math.max(r, Math.abs(op.x) + Math.abs(x), Math.abs(op.y) + Math.abs(y))
  }
  return r
}

const SYMMETRIC = new Set(['circle', 'cross2', 'square'])
const mod360 = (d: number) => ((d % 360) + 360) % 360

/**
 * Evaluates a marker symbol for one feature. `lineAngle`: direction of the carrying line.
 * `detach`: return the offset of a single-layer symbol as `shift` instead of drawing it into
 * the icon, so features with different offsets share one image.
 */
export function resolveMarker(symbol: QgisSymbol, env: Env, aspectOf: AspectOf, lineAngle = 0, parentAlpha = 1, detach = false): Marker | null {
  const ddAlpha = asNumber(dd(symbol, 'alpha', env))
  const alpha = parentAlpha * (ddAlpha === null ? symbol.alpha : ddAlpha / 100)
  const placed = symbol.layers
    .map((l) => placeLayer(l, env, lineAngle, alpha, aspectOf))
    .filter((o): o is Placed => o !== null)
  if (placed.length === 0) return null
  const shift: [number, number] | undefined = detach ? [placed[0]!.x, placed[0]!.y] : undefined
  if (detach) placed[0]!.x = placed[0]!.y = 0

  // The icon rotates with the first layer whose angle depends on the feature.
  const turning = placed.find((o) => !o.rawAngle)
  const rotate = turning ? turning.angle : 0
  const radius = Math.max(...placed.map((o) => reach({ ...o, ...turned(o, rotate) }, aspectOf)))
  const q = (v: number, step: number) => Math.round(v / step) * step
  const len = (v: number) => Number(q(v / radius, 1 / 64).toFixed(3))
  const ops = placed.map(({ rawAngle, ...o }): Op => {
    const t = turned(o, rotate)
    const angle = o.kind === 'shape' && SYMMETRIC.has(o.ref) && (rawAngle || o.ref === 'circle') ? 0 : mod360(q(t.angle, 1))
    const out: Op = { ...o, x: len(t.x), y: len(t.y), w: Number((o.w / radius).toFixed(2)), angle }
    if (o.h !== undefined) out.h = len(o.h)
    if (o.strokeWidth !== undefined) out.strokeWidth = o.strokeWidth === 0 ? 0 : Math.max(0.003, Number((o.strokeWidth / radius).toFixed(2)))
    if (o.opacity !== undefined) out.opacity = Number(o.opacity.toFixed(2))
    return out
  })
  return { ops, radius, width: placed[0]!.w, rotate: mod360(rotate), ...(shift ? { shift } : {}) }
}

function turned(o: Op, rotate: number) {
  const [x, y] = rotateBy(o.x, o.y, -rotate)
  return { x, y, angle: o.angle - rotate }
}
