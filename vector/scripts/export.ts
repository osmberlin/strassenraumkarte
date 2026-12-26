/**
 * PostGIS → GeoJSONSeq (EPSG:4326) for tippecanoe, driven by the compiled QGIS style.
 *
 * Besides the tables themselves (only the attributes the style reads) it writes
 *   - one point layer per QGIS marker symbol: every feature with its icon id, size and
 *     rotation, resolved like QGIS does (`src/qgis/markers.ts`),
 *   - thin bands for gradients (`ShapeburstFill`, `GradientFill`) and the strokes of hashed lines,
 *   - `out/icons.json` (icon recipes for `bun run sprite`), `out/layers.json`,
 *   - `src/qgis/generated/data-facts.json` (which rules occur; prunes the style).
 *
 * Connection defaults match data/db_config.sh (DB_* env vars, PGPASSWORD).
 */
import { mkdir, readdir, rm } from 'node:fs/promises'
import path from 'node:path'

import { SQL } from 'bun'

import { LABEL_LAYERS, type LabelLayerDef } from '../layers'
import { alphaOf, cssColour } from '../src/qgis/colour'
import {
  compileWith, FLATTENED, HAIRLINED, shownLayer, STACKED, ICON_LODS, isBurstLayer, isMarkerLayer, markerSourceId, MERCATOR_SCALE, scaleAtZoom, overLayer, spreadingRules, topLayer, type DataFacts, type OriginColumn,
} from '../src/qgis/compile'
import { asNumber, asText, evaluate, isTrue, type Env, type Value } from '../src/qgis/evaluate'
import { aspectOf } from '../src/qgis/icon-svg'
import { resolveMarker, unitToMapUnits, type Op } from '../src/qgis/markers'
import { parseExpression } from '../src/qgis/parse'
import { labelPiece, textLength } from '../src/style/line-label'
import { templateByName, type QgisRule, type QgisSymbol, type QgisSymbolLayer, type QgisTemplate } from '../src/qgis/style-data'

const ROOT = path.resolve(import.meta.dir, '..')
const OUT_DIR = path.join(ROOT, 'out')
const FACTS = path.join(ROOT, 'src', 'qgis', 'generated', 'data-facts.json')

type Pt = [number, number]
type Geometry = { type: string; coordinates: unknown }
type Row = { props: Record<string, unknown>; geom: Geometry }

const sql = new SQL({
  hostname: process.env.DB_HOST ?? 'localhost',
  port: Number(process.env.DB_PORT ?? 5433),
  database: process.env.DB_NAME ?? 'strassenraumkarte',
  username: process.env.DB_USER ?? 'postgres',
  password: process.env.PGPASSWORD ?? process.env.DB_PASSWORD,
  max: 2,
})

const R = 6378137
const toLonLat = ([x, y]: Pt): Pt => [
  Number(((x / R) * (180 / Math.PI)).toFixed(8)),
  Number(((2 * Math.atan(Math.exp(y / R)) - Math.PI / 2) * (180 / Math.PI)).toFixed(8)),
]
const project = (c: unknown): unknown => (typeof (c as Pt)[0] === 'number' ? toLonLat(c as Pt) : (c as unknown[]).map(project))

/** Lines, rings or points of a geometry, flattened to coordinate lists. */
function paths(g: Geometry): Pt[][] {
  switch (g.type) {
    case 'Point': return [[g.coordinates as Pt]]
    case 'MultiPoint': return (g.coordinates as Pt[]).map((p) => [p])
    case 'LineString': return [g.coordinates as Pt[]]
    case 'MultiLineString':
    case 'Polygon': return g.coordinates as Pt[][]
    case 'MultiPolygon': return (g.coordinates as Pt[][][]).flat()
  }
  return []
}
const polygons = (g: Geometry): Pt[][][] =>
  g.type === 'Polygon' ? [g.coordinates as Pt[][]] : g.type === 'MultiPolygon' ? (g.coordinates as Pt[][][]) : []

const ringArea = (r: Pt[]) => {
  let a = 0
  for (let i = 0; i + 1 < r.length; i++) a += r[i]![0] * r[i + 1]![1] - r[i + 1]![0] * r[i]![1]
  return a / 2
}
/** Ground m² / m, like QGIS `$area` / `$length` with the project ellipsoid (good to ~0.3 %). */
const area = (g: Geometry) => polygons(g).reduce((s, p) => s + Math.abs(ringArea(p[0]!)) - p.slice(1).reduce((h, r) => h + Math.abs(ringArea(r)), 0), 0) / MERCATOR_SCALE ** 2
const length = (g: Geometry) =>
  g.type.includes('Line') ? paths(g).reduce((s, l) => s + l.reduce((t, p, i) => (i ? t + Math.hypot(p[0] - l[i - 1]![0], p[1] - l[i - 1]![1]) : 0), 0), 0) / MERCATOR_SCALE : 0

function centroid(rings: Pt[][]): Pt {
  const [ox, oy] = rings[0]![0]!
  let a = 0
  let cx = 0
  let cy = 0
  for (const r of rings) {
    const sign = r === rings[0] ? Math.sign(ringArea(r)) : -Math.sign(ringArea(r)) * -1 * -1
    for (let i = 0; i + 1 < r.length; i++) {
      const [x0, y0] = [r[i]![0] - ox, r[i]![1] - oy]
      const [x1, y1] = [r[i + 1]![0] - ox, r[i + 1]![1] - oy]
      const f = (x0 * y1 - x1 * y0) * (r === rings[0] ? sign : sign)
      a += f
      cx += (x0 + x1) * f
      cy += (y0 + y1) * f
    }
  }
  return a === 0 ? [ox, oy] : [ox + cx / (3 * a), oy + cy / (3 * a)]
}

/** Values of `attr` whose areas hide what lies below; a hatch or a class without a symbol does not. */
function opaqueValues(table: string): string {
  const values = new Set<string>()
  for (const t of templateByName.values()) {
    if (t.table !== table) continue
    for (const r of t.renderer?.rules ?? []) {
      const l = r.symbol.layers[0]
      if (r.value && l?.class === 'SimpleFill' && l.props.style === 'solid' && r.symbol.alpha === 1 && alphaOf(l.props.color!) === 1) values.add(r.value)
    }
  }
  return [...values].map((v) => `'${v.replaceAll("'", "''")}'`).join(',')
}

/** Every area minus the areas drawn after it (largest first, see `FLATTENED`). */
const uncovered = (table: string) => `(
  SELECT a.*, ST_CollectionExtract(ST_Difference(a.geom, coalesce(u.g, ST_GeomFromText('POLYGON EMPTY', 3857))), 3) AS rest
  FROM "${table}" a LEFT JOIN LATERAL (
    SELECT ST_Union(b.geom) AS g FROM "${table}" b
    WHERE b.class IN (${opaqueValues(table)}) AND b.geom && a.geom AND ST_Relate(a.geom, b.geom, 'T********') AND (ST_Area(b.geom), -b.tid) < (ST_Area(a.geom), -a.tid)
  ) u ON true)`

/** See `HAIRLINED`; areas on different `layer`s are drawn in separate steps. Only `painted` areas (by `tid`) cover others. */
const shown = (table: string, order: string, painted: Set<unknown>) => {
  const by = (t: string) => `(${order.replaceAll('#', t)})`
  const valid = (t: string) => `CASE WHEN ST_IsValid(${t}.geom) THEN ${t}.geom ELSE ST_CollectionExtract(ST_MakeValid(${t}.geom), 3) END`
  return `(
  SELECT a.*, CASE WHEN u.g IS NULL THEN a.geom ELSE ST_CollectionExtract(ST_Difference(${valid('a')}, u.g), 3) END AS rest
  FROM "${table}" a LEFT JOIN LATERAL (
    SELECT ST_Union(${valid('b')}) AS g FROM "${table}" b
    WHERE b.tid = ANY('{${[...painted].join(',')}}'::bigint[]) AND b.geom && a.geom AND coalesce(b.layer::text, '0') = coalesce(a.layer::text, '0') AND ${by('b')} < ${by('a')}
  ) u ON true)`
}

/** How far shadows and glows reach at most (map units). */
const REACH = 4

/** See `overLayer`: the visible part of each area next to a spreading area below it, but not next to one above it. */
const covering = (table: string, attr: string, values: string[]) => {
  const spreads = `b.${attr} IN (${values.map((v) => `'${v.replaceAll("'", "''")}'`).join(',')})`
  const near = (order: string) => `SELECT ST_Union(ST_Buffer(b.geom, ${REACH}, 4)) AS g FROM "${table}" b
    WHERE ${spreads} AND ST_DWithin(a.geom, b.geom, ${REACH}) AND (ST_Area(b.geom), -b.tid) ${order} (ST_Area(a.geom), -a.tid)`
  return `(
  SELECT a.*, ST_CollectionExtract(ST_Intersection(a.rest, CASE WHEN above.g IS NULL THEN below.g ELSE ST_Difference(below.g, above.g) END), 3) AS part
  FROM ${uncovered(table)} a, LATERAL (${near('>')}) below, LATERAL (${near('<')}) above WHERE below.g IS NOT NULL)`
}

async function load(table: string, from = `"${table}"`, geom = 'geom'): Promise<Row[]> {
  const rows = (await sql.unsafe(
    `SELECT to_jsonb(t) - 'geom' - 'rest' - 'part' AS props, ST_AsGeoJSON(t.${geom}, CASE WHEN ST_Dimension(t.${geom}) = 0 THEN 9 ELSE 3 END)::jsonb AS geom FROM ${from} t WHERE t.${geom} IS NOT NULL AND NOT ST_IsEmpty(t.${geom})`,
  )) as Row[]
  const parsed = rows.map((r) => ({
    props: typeof r.props === 'string' ? JSON.parse(r.props) : r.props,
    geom: typeof r.geom === 'string' ? JSON.parse(r.geom) : r.geom,
  })) as Row[]
  // `tid` is the project-wide stable drawing order.
  if (parsed[0] && 'tid' in parsed[0].props) parsed.sort((a, b) => Number(a.props.tid) - Number(b.props.tid))
  return parsed
}

function envOf(row: Row, zoom = 18): Env {
  const vars: Record<string, Value> = {
    '@mercator_scale': MERCATOR_SCALE, '@project_folder': '', '@map_scale': scaleAtZoom(zoom),
  }
  const lazy = <T extends Value>(key: string, f: () => T) => Object.defineProperty(vars, key, { get: f, enumerable: true })
  lazy('$area', () => area(row.geom))
  lazy('$length', () => length(row.geom))
  if (row.geom.type === 'Point') {
    vars.$x = (row.geom.coordinates as Pt)[0]
    vars.$y = (row.geom.coordinates as Pt)[1]
  }
  return { props: row.props, vars }
}

const bucketOf = (layer: unknown) => {
  const n = Number(layer ?? 0) || 0
  return n >= 3 ? 'l3p' : n <= -2 ? 'lm2' : n < 0 ? 'lm1' : `l${Math.trunc(n)}`
}

function matchingRules(t: QgisTemplate, env: Env): number[] {
  const { rules, attr } = t.renderer!
  if (attr !== undefined) {
    const v = evaluate(parseExpression(attr), env)
    const hit = rules.findIndex((r) => r.value !== '' && v !== null && asText(v) === r.value)
    const other = rules.findIndex((r) => r.value === '')
    return hit >= 0 ? [hit] : other >= 0 ? [other] : []
  }
  const hit = rules.flatMap((r, i) => (!r.else && (!r.filter || isTrue(evaluate(parseExpression(r.filter), env))) ? [i] : []))
  return hit.length > 0 ? hit : rules.flatMap((r, i) => (r.else && (!r.filter || isTrue(evaluate(parseExpression(r.filter), env))) ? [i] : []))
}

const writers = new Map<string, string[]>()
function write(id: string, properties: Record<string, unknown>, geometry: Geometry) {
  let w = writers.get(id)
  if (!w) writers.set(id, (w = []))
  w.push(JSON.stringify({ type: 'Feature', properties, geometry: { type: geometry.type, coordinates: project(geometry.coordinates) } }))
}

// ---------------------------------------------------------------- icons

/** id → recipe; `lods` holds one op stack per tile zoom when the symbol depends on the scale. */
type Icon = { radius: number; ops?: Op[]; lods?: Record<number, Op[]>; zooms: [number, number]; shadow?: { blurMU: number; colour: string } }
const icons = new Map<string, Icon>()

function iconFor(symbol: QgisSymbol, row: Row, lineAngle: number, alpha: number, t: QgisTemplate, rule: QgisRule, detach = false) {
  let base = resolveMarker(symbol, envOf(row, 18), aspectOf, lineAngle, alpha, detach)
  const perZoom = JSON.stringify([symbol, rule.symbol.dd ?? {}]).includes('@map_scale')
  const min = Math.min(t.minDetailScale ?? Infinity, rule.minDetailScale ?? Infinity)
  const max = Math.max(t.maxDetailScale ?? 0, rule.maxDetailScale ?? 0)
  const zoomOf = (s: number) => Math.log2(591_657_528 / s) - 1
  const lo = Number.isFinite(min) ? Math.max(ICON_LODS[0]!, Math.floor(zoomOf(min))) : ICON_LODS[0]!
  const hi = max > 0 ? Math.max(lo, Math.ceil(zoomOf(max)) - 1) : ICON_LODS.at(-1)!
  // QGIS draws a single upright SVG as an image of whole pixels, on whole pixels (`q`, see `iconSize`).
  const upright = !perZoom && base?.rotate === 0 && base.ops.length === 1 && base.ops[0]!.kind === 'svg' && base.ops[0]!.angle === 0 && !t.renderer!.effects?.length
  if (upright && !detach) base = resolveMarker(symbol, envOf(row, 18), aspectOf, lineAngle, alpha, true)
  let marker = base
  let lods: Record<number, Op[]> | undefined
  if (perZoom) {
    const at = ICON_LODS.map((z) => [z, resolveMarker(symbol, envOf(row, z), aspectOf, lineAngle, alpha, detach)] as const).filter(([, m]) => m)
    if (at.length === 0) return null
    marker = at.reduce((a, b) => (b[1]!.radius > a[1]!.radius ? b : a))[1]!
    lods = {}
    for (const [z, m] of at) {
      const k = m!.radius / marker.radius
      lods[z] = m!.ops.map((o) => ({
        ...o, x: +(o.x * k).toFixed(3), y: +(o.y * k).toFixed(3), w: +(o.w * k).toFixed(3),
        ...(o.h !== undefined ? { h: +(o.h * k).toFixed(3) } : {}), ...(o.strokeWidth ? { strokeWidth: +(o.strokeWidth * k).toFixed(3) } : {}),
      }))
    }
  }
  if (!marker) return null
  const effect = t.renderer!.effects?.find((x) => x.type === 'dropShadow')
  const shadow = effect ? { blurMU: Number(effect.blur_level), colour: effect.color! } : undefined
  // A photo gets one image per size class, so small trees are not shrunk from the largest one.
  const photo = marker.ops.length === 1 && marker.ops[0]!.kind === 'image' ? marker.ops[0]! : null
  const sizeClass = photo && !lods ? Math.round(Math.log2(marker.radius) * 2) : 0
  const width = upright ? +marker.width.toFixed(3) : undefined
  const key = JSON.stringify([lods ?? marker.ops, shadow, sizeClass, width])
  const id = Bun.hash(key).toString(36).slice(0, 7)
  const icon = icons.get(id)
  if (icon) {
    icon.radius = Math.max(icon.radius, marker.radius)
    icon.zooms = [Math.min(icon.zooms[0], lo), Math.max(icon.zooms[1], hi)]
  } else icons.set(id, { radius: marker.radius, zooms: [lo, hi], ...(lods ? { lods } : { ops: marker.ops }), ...(shadow ? { shadow } : {}), ...(width ? { width } : {}) })
  return { shift: marker.shift, attrs: { i: id, s: +marker.radius.toFixed(3), r: +marker.rotate.toFixed(1), ...(photo ? { t: +(photo.w * marker.radius).toFixed(3) } : {}), ...(width ? { q: width } : {}) } }
}

/** Points along lines and rings, as QGIS places them (`offset_along_line`, then every `interval`). */
function alongLine(line: Pt[], interval: number, start: number, averageMU: number): { at: Pt; angle: number }[] {
  const at: { at: Pt; angle: number }[] = []
  const cum = [0]
  for (let i = 1; i < line.length; i++) cum.push(cum[i - 1]! + Math.hypot(line[i]![0] - line[i - 1]![0], line[i]![1] - line[i - 1]![1]))
  const total = cum.at(-1)!
  const pos = (d: number): Pt => {
    const x = Math.min(Math.max(d, 0), total)
    let i = 1
    while (i < cum.length - 1 && cum[i]! < x) i++
    const seg = cum[i]! - cum[i - 1]!
    const f = seg > 0 ? (x - cum[i - 1]!) / seg : 0
    return [line[i - 1]![0] + f * (line[i]![0] - line[i - 1]![0]), line[i - 1]![1] + f * (line[i]![1] - line[i - 1]![1])]
  }
  for (let d = start; d <= total + 1e-6; d += interval) {
    const a = pos(d - averageMU / 2)
    const b = pos(d + averageMU / 2)
    at.push({ at: pos(d), angle: (Math.atan2(-(b[1] - a[1]), b[0] - a[0]) * 180) / Math.PI })
  }
  return at
}

function markers(t: QgisTemplate, slot: number, ri: number, row: Row) {
  const place = t.renderer!.orderBy.length > 0 ? evaluate(parseExpression(t.renderer!.orderBy[0]!.expr), envOf(row)) : null
  const rule = t.renderer!.rules[ri]!
  const layer = (row.props.layer as number | null) ?? undefined
  const id = markerSourceId(t.name, slot)
  const env = envOf(row)
  const emit = (symbol: QgisSymbol, at: Pt, angle: number, alpha: number) => {
    // Stacked photos (tree shadow + crown) become one point each: same drawing order, and
    // the images do not multiply with every shadow offset.
    const split = symbol.layers.length > 1 && symbol.layers.every((l) => l.class === 'RasterMarker')
    for (const part of split ? symbol.layers.map((l) => ({ ...symbol, layers: [l] })) : [symbol]) {
      const icon = iconFor(part, row, angle, alpha, t, rule, split)
      if (!icon) continue
      const [dx, dy] = icon.shift ?? [0, 0]
      write(id, { ...icon.attrs, g: ri, ...(typeof place === 'number' ? { o: Math.round(place * 2) / 2 } : {}), ...(layer ? { layer: Number(layer) } : {}) }, { type: 'Point', coordinates: [at[0] + dx, at[1] - dy] })
    }
  }
  if (rule.symbol.type === 'marker') {
    for (const [p] of paths(row.geom)) emit(rule.symbol, p!, 0, 1)
    return
  }
  const l = rule.symbol.layers[slot]!
  if (l.dd?.enabled && !isTrue(evaluate(parseExpression(l.dd.enabled), env))) return
  const outer = asNumber(rule.symbol.dd?.alpha ? evaluate(parseExpression(rule.symbol.dd.alpha), env) : null)
  const alpha = outer === null ? rule.symbol.alpha : outer / 100
  if (l.class === 'CentroidFill') {
    for (const p of polygons(row.geom)) emit(l.symbol!, centroid(p), 0, alpha)
    return
  }
  const num = (key: string, prop: string) =>
    (asNumber(l.dd?.[key] ? evaluate(parseExpression(l.dd[key]!), env) : null) ?? Number(l.props[prop] ?? 0)) * unitToMapUnits(l.props[`${prop}_unit`], env)
  const side = num('offset', 'offset')
  for (const line of paths(row.geom)) {
    const places = l.props.placements === 'Interval'
      ? alongLine(line, Math.max(num('interval', 'interval'), 0.05), num('offsetAlongLine', 'offset_along_line'), unitToMapUnits('MM', env) * Number(l.props.average_angle_length ?? 0))
      : [alongLine(line, Infinity, 0, 0.1)[0]!, alongLine([...line].reverse(), Infinity, 0, 0.1)[0]!]
    for (const p of places) {
      const rad = (p.angle * Math.PI) / 180
      // Screen frame: the line runs along `angle` (clockwise); its right side is +90°.
      const at: Pt = side ? [p.at[0] - side * Math.sin(rad), p.at[1] - side * Math.cos(rad)] : p.at
      emit(l.symbol!, at, l.props.rotate === '0' ? 0 : p.angle, alpha)
    }
  }
}

/** The dashes of a line, counted from its start (`dash`, gap, dash, gap …); without a gap the line itself. */
function cutDashes(line: Pt[], dash: number[]): Pt[][] {
  if (dash.length < 2 || dash.length % 2 || !dash.every((x) => x >= 0) || !(Math.max(...dash.filter((_, i) => i % 2)) > 0)) return [line]
  const out: Pt[][] = []
  let at = 0
  let left = dash[0]!
  let part: Pt[] = [line[0]!]
  for (let i = 1; i < line.length; i++) {
    let a = line[i - 1]!
    const b = line[i]!
    for (let d = Math.hypot(b[0] - a[0], b[1] - a[1]); d > left; d = Math.hypot(b[0] - a[0], b[1] - a[1])) {
      a = [a[0] + ((b[0] - a[0]) * left) / d, a[1] + ((b[1] - a[1]) * left) / d]
      if (at % 2 === 0) out.push([...part, a])
      at = (at + 1) % dash.length
      left = dash[at]!
      part = [a]
    }
    left -= Math.hypot(b[0] - a[0], b[1] - a[1])
    if (at % 2 === 0) part.push(b)
  }
  if (at % 2 === 0 && part.length > 1) out.push(part)
  return out
}

/** The strokes of a hashed line: `hash_length` long, across the line (plus `hash_angle`). */
function hashes(id: string, t: QgisTemplate, ri: number, l: QgisSymbolLayer, row: Row) {
  const env = envOf(row)
  const val = (src: string | undefined) => (src ? evaluate(parseExpression(src), env) : null)
  const num = (key: string, prop: string) => (asNumber(val(l.dd?.[key])) ?? Number(l.props[prop] ?? 0)) * unitToMapUnits(l.props[`${prop}_unit`], env)
  if (l.dd?.enabled && !isTrue(val(l.dd.enabled))) return
  const rule = t.renderer!.rules[ri]!
  const pen = l.symbol!.layers[0]!
  const outer = asNumber(val(rule.symbol.dd?.alpha))
  const attrs = {
    g: ri, c: asText(val(pen.dd?.outlineColor) ?? pen.props.line_color!),
    a: +((outer === null ? rule.symbol.alpha : outer / 100) * l.symbol!.alpha).toFixed(3),
    w: +((asNumber(val(pen.dd?.outlineWidth)) ?? Number(pen.props.line_width)) * unitToMapUnits(pen.props.line_width_unit, env)).toFixed(4),
    ...(row.props.layer ? { layer: Number(row.props.layer) } : {}),
  }
  const half = num('lineDistance', 'hash_length') / 2
  const [interval, start, side] = [num('interval', 'interval'), num('offsetAlongLine', 'offset_along_line'), num('offset', 'offset')]
  const average = unitToMapUnits(l.props.average_angle_unit, env) * Number(l.props.average_angle_length ?? 0)
  const strokes = paths(row.geom).flatMap((line) => alongLine(line, Math.max(interval, 0.05), start, average).map(({ at, angle }) => {
    const across = ((angle + 90 + Number(l.props.hash_angle ?? 0)) * Math.PI) / 180
    const right = ((angle + 90) * Math.PI) / 180
    // `angle` is clockwise, map y points up.
    const [cx, cy] = [at[0] + side * Math.cos(right), at[1] - side * Math.sin(right)]
    const [dx, dy] = [half * Math.cos(across), -half * Math.sin(across)]
    return [[cx - dx, cy - dy], [cx + dx, cy + dy]]
  }))
  if (strokes.length) write(id, attrs, { type: 'MultiLineString', coordinates: strokes })
}

// ---------------------------------------------------------------- gradients

const BANDS = 24

function mix(a: string, b: string, f: number) {
  const n = (c: string) => /^rgba\((.*)\)$/.exec(cssColour(c)!)![1]!.split(',').map(Number)
  const [x, y] = [n(a), n(b)]
  const alpha = x[3]! + (y[3]! - x[3]!) * f
  // Interpolate premultiplied, or a transparent end colour would tint the ramp.
  const ch = (i: number) => (alpha > 0 ? Math.round((x[i]! * x[3]! * (1 - f) + y[i]! * y[3]! * f) / alpha) : 0)
  return { c: `rgb(${ch(0)},${ch(1)},${ch(2)})`, a: +alpha.toFixed(4) }
}

async function bursts(t: QgisTemplate, slot: number) {
  const id = markerSourceId(t.name, slot)
  for (const [ri, rule] of t.renderer!.rules.entries()) {
    const l = rule.symbol.layers[slot]
    if (!l || !isBurstLayer(l)) continue
    const p = l.props
    const rows = (await load(t.table)).filter((r) => matchingRules(t, envOf(r)).includes(ri) && passesTable(t, r))
    for (const row of rows) {
      if (l.class === 'HashLine') {
        hashes(id, t, ri, l, row)
        continue
      }
      const env = envOf(row)
      const num = (key: string, fallback: string | undefined) => asNumber(l.dd?.[key] ? evaluate(parseExpression(l.dd[key]!), env) : null) ?? Number(fallback ?? 0)
      const layer = row.props.layer ? { layer: Number(row.props.layer) } : {}
      const wkt = JSON.stringify(row.geom)
      const put = (geom: Geometry | null, f: number) => {
        const { c, a } = mix(p.color!, p.gradient_color2!, f)
        if (geom && a > 0.002) write(id, { g: ri, c, a, ...layer }, geom)
      }
      if (l.class === 'GeometryGenerator') {
        // tunnel_entrance: the two side walls and the portal edge, extended by 0.15 m.
        if (!/collect_geometries/.test(p.geometryModifier ?? '')) throw new Error(`${t.name}: unknown geometry generator`)
        const r = polygons(row.geom)[0]![0]!
        const [a, b] = [r[3]!, r[4]!]
        const d = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1
        const [ux, uy] = [((b[0] - a[0]) / d) * 0.15 * MERCATOR_SCALE, ((b[1] - a[1]) / d) * 0.15 * MERCATOR_SCALE]
        write(id, { g: ri, ...layer }, { type: 'MultiLineString', coordinates: [[r[0]!, r[1]!], [r[2]!, r[3]!], [[a[0] - ux, a[1] - uy], [b[0] + ux, b[1] + uy]]] })
        continue
      }
      if (l.class === 'ShapeburstFill') {
        const whole = p.use_whole_shape === '1'
        const max = whole ? 'ST_MaximumInscribedCircle(g)' : 'NULL'
        const dist = num('shapeburstMaxDist', p.max_distance)
        const res = (await sql.unsafe(
          `WITH s AS (SELECT ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON($1), 3857)) AS g), d AS (SELECT g, ${whole ? `(${max}).radius` : dist} AS d FROM s)
           SELECT i, ST_AsGeoJSON(ST_CollectionExtract(ST_Difference(ST_Buffer(g, -d * i / ${BANDS}, 'quad_segs=4'),
             CASE WHEN i < ${BANDS - 1} THEN ST_Buffer(g, -d * (i + 1) / ${BANDS}, 'quad_segs=4') ELSE ${whole ? 'ST_GeomFromText(\'POLYGON EMPTY\', 3857)' : `ST_Buffer(g, -d, 'quad_segs=4')`} END), 3), 2) AS geom
           FROM d, generate_series(0, ${BANDS - 1}) i`, [wkt],
        )) as { i: number; geom: string }[]
        for (const b of res) {
          const g = JSON.parse(b.geom) as Geometry
          put((g.coordinates as unknown[]).length ? g : null, (b.i + 0.5) / BANDS)
        }
        if (!whole && alphaOf(cssColour(p.gradient_color2!)!) > 0) throw new Error(`${t.name}: opaque shapeburst core`)
        continue
      }
      // GradientFill: reference points in the unit square of the bounding box (y down).
      const all = paths(row.geom).flat()
      const [x0, x1] = [Math.min(...all.map((q) => q[0])), Math.max(...all.map((q) => q[0]))]
      const [y0, y1] = [Math.min(...all.map((q) => q[1])), Math.max(...all.map((q) => q[1]))]
      const [w, h] = [x1 - x0, y1 - y0]
      const [p1, p2] = [p.reference_point1!.split(',').map(Number), p.reference_point2!.split(',').map(Number)]
      const a = [num('gradientRef1X', String(p1[0])), num('gradientRef1Y', String(p1[1]))] as Pt
      const b = [num('gradientRef2X', String(p2[0])), num('gradientRef2Y', String(p2[1]))] as Pt
      const len = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1
      const shape = (from: number, to: number): string => {
        const unit = (u: number, v: number): Pt => [x0 + u * w, y1 - v * h]
        if (p.type === '1') {
          const ring = (r: number) => Array.from({ length: 49 }, (_, k) => unit(a[0] + r * len * Math.cos((k * Math.PI) / 24), a[1] + r * len * Math.sin((k * Math.PI) / 24)))
          return JSON.stringify({ type: 'Polygon', coordinates: from > 0 ? [ring(to), ring(from)] : [ring(to)] })
        }
        const d = [(b[0] - a[0]) / len, (b[1] - a[1]) / len] as Pt
        const at = (s: number, side: number) => unit(a[0] + d[0] * s * len - d[1] * side, a[1] + d[1] * s * len + d[0] * side)
        const ring = [at(from, -3), at(to, -3), at(to, 3), at(from, 3)]
        return JSON.stringify({ type: 'Polygon', coordinates: [[...ring, ring[0]]] })
      }
      for (let i = 0; i < BANDS; i++) {
        // The first and last colour continue outside the reference points.
        const from = i === 0 && p.type !== '1' ? -3 : i / BANDS
        const to = i === BANDS - 1 ? 3 : (i + 1) / BANDS
        const [res] = (await sql.unsafe(
          'SELECT ST_AsGeoJSON(ST_CollectionExtract(ST_Intersection(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON($1), 3857)), ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON($2), 3857))), 3), 3) AS geom', [wkt, shape(from, to)],
        )) as { geom: string }[]
        const g = JSON.parse(res!.geom) as Geometry
        put((g.coordinates as unknown[]).length ? g : null, (i + 0.5) / BANDS)
      }
    }
  }
}

const passesTable = (t: QgisTemplate, row: Row) => !t.filter || isTrue(evaluate(parseExpression(t.filter), envOf(row)))

// ---------------------------------------------------------------- main

function orderRows(t: QgisTemplate, rows: Row[]): Row[] {
  const by = t.renderer!.orderBy.filter((o) => !/distance\(/.test(o.expr))
  if (by.length === 0) return rows
  const key = new Map(rows.map((r) => [r, by.map((o) => evaluate(parseExpression(o.expr), envOf(r)))]))
  return [...rows].sort((a, b) => {
    for (const [i, o] of by.entries()) {
      const [x, y] = [key.get(a)![i]!, key.get(b)![i]!]
      if (x === y) continue
      if (x === null || y === null) return (x === null) === o.nullsFirst ? -1 : 1
      const d = typeof x === 'number' && typeof y === 'number' ? x - y : asText(x) < asText(y) ? -1 : 1
      if (d) return o.asc ? d : -d
    }
    return 0
  })
}

/** Sets `_level`: 0, or one more than the highest lower neighbour within `reach` (see `STACKED`). */
async function stack(table: string, rows: Row[], { by, only = 'true', reach, max }: (typeof STACKED)[string]) {
  const from = `(SELECT tid, layer, geom, ${by} AS place FROM "${table}" WHERE ${only})`
  const pairs = (await sql.unsafe(
    `SELECT a.tid::text AS low, b.tid::text AS high FROM ${from} a JOIN ${from} b
     ON ST_DWithin(a.geom, b.geom, ${reach}) AND coalesce(a.layer, 0) = coalesce(b.layer, 0) AND a.place < b.place ORDER BY b.place, b.tid`,
  )) as { low: string; high: string }[]
  const below = new Map<string, string[]>()
  for (const p of pairs) below.set(p.high, [...(below.get(p.high) ?? []), p.low])
  const level = new Map<string, number>()
  // In drawing order (`Map` keeps the order of the query), so the neighbours below are done first.
  for (const [id, lows] of below) level.set(id, Math.max(...lows.map((low) => level.get(low) ?? 0)) + 1)
  for (const r of rows) {
    const own = level.get(String(r.props.tid))
    if (own) r.props._level = Math.min(own, max)
  }
}

/** Web-Mercator position → its place inside the zoom-14 tile, for `fill-pattern-origin-*`. */
const inBlock = (v: number) => +((((v + Math.PI * R) / (2 * Math.PI * R)) * 2 ** 14) % 1).toFixed(8)

/** `_ox_<id>`, `_oy_<id>` of one polygon (`rings` as the feature is drawn by QGIS). */
function originAttributes(rings: Pt[][], origins: OriginColumn[], env: Env): Record<string, number> {
  const out: Record<string, number> = {}
  for (const o of origins) {
    const rad = o.rotated ? ((asNumber(evaluate(parseExpression(o.angle), env)) ?? 0) * Math.PI) / 180 : 0
    const [c, s] = [Math.cos(rad), Math.sin(rad)]
    let [left, top] = [Infinity, Infinity]
    // Frame of the pattern: y down, rotated clockwise. Relative numbers keep the precision.
    const [x0, y0] = rings[0]![0]!
    for (const [px, py] of rings[0]!) {
      const [x, y] = [px - x0, y0 - py]
      left = Math.min(left, c * x + s * y)
      top = Math.min(top, -s * x + c * y)
    }
    top += o.shift
    out[`_ox_${o.id}`] = inBlock(x0 + c * left - s * top)
    out[`_oy_${o.id}`] = inBlock(-(y0 - (s * left + c * top)))
  }
  return out
}

/** The polygon of `whole` that `part` was cut from. */
function sourcePolygon(whole: Geometry, part: Pt[][]): Pt[][] {
  const all = polygons(whole)
  const [x, y] = part[0]![0]!
  return all.length === 1 ? all[0]! : (all.find((p) => {
    const xs = p[0]!.map((q) => q[0])
    const ys = p[0]!.map((q) => q[1])
    return x >= Math.min(...xs) - 0.01 && x <= Math.max(...xs) + 0.01 && y >= Math.min(...ys) - 0.01 && y <= Math.max(...ys) + 0.01
  }) ?? part)
}

/**
 * QGIS labels an area once: at its centroid, or at a point inside if that lies outside. MapLibre
 * would label every tile the area touches. `room` = width of the area there, for "only if it fits".
 */
function labelQuery({ table, filter = 'true', columns, area }: LabelLayerDef): string {
  if (!area) return `SELECT ${[...columns, 'geom'].join(', ')} FROM ${table} WHERE ${filter}`
  const centre = area === 'inside' ? 'CASE WHEN ST_Intersects(shape, ST_Centroid(shape)) THEN ST_Centroid(shape) ELSE ST_PointOnSurface(shape) END' : 'ST_Centroid(shape)'
  return `
    SELECT ${columns.join(', ')}, centre AS geom, (
      SELECT round(ST_Length(d.geom)::numeric, 1)::float8
      FROM ST_Dump(ST_CollectionExtract(ST_Intersection(shape, ST_SetSRID(ST_MakeLine(
        ST_MakePoint(ST_XMin(shape) - 1, ST_Y(centre)), ST_MakePoint(ST_XMax(shape) + 1, ST_Y(centre))), 3857)), 2)) d
      ORDER BY d.geom <-> centre LIMIT 1) AS room
    FROM (SELECT *, ${centre} AS centre
      FROM (SELECT *, ST_CollectionExtract(ST_MakeValid(geom), 3) AS shape FROM ${table} WHERE ${filter}) a) b`
}

async function main() {
  await mkdir(OUT_DIR, { recursive: true })
  for (const f of await readdir(OUT_DIR)) if (/\.(geojsonl|json)$/.test(f)) await rm(path.join(OUT_DIR, f))

  // Compile without facts: the full style tells which attributes and icons are needed.
  const compiled = compileWith({ rules: {}, overlaps: {}, levels: {}, places: {} })
  const facts: DataFacts = { rules: {}, overlaps: {}, levels: {}, places: {} }
  const tables = [...new Set([...templateByName.values()].filter((t) => t.renderer).map((t) => t.table))].sort()

  for (const table of tables) {
    const rows = await load(table)
    const uses = [...templateByName.values()].filter((t) => t.renderer && t.table === table)
    const stacked = uses.filter((t) => STACKED[t.name])
    for (const t of stacked) await stack(table, rows, STACKED[t.name]!)
    let drawnDirectly = false
    const painted = new Set<unknown>()
    for (const t of uses) {
      const buckets: Record<string, Set<number>> = {}
      const overlaps = new Set<string>()
      const slots = compiled.markers.filter((m) => m.template === t.name)
      if (t.renderer!.rules.some((r) => r.symbol.type !== 'marker' && r.symbol.layers.some((l) => !isMarkerLayer(l)))) drawnDirectly = true
      const places = new Map<number, { sum: number; n: number }>()
      for (const [place, row] of orderRows(t, rows).entries()) {
        if (!passesTable(t, row)) continue
        const hit = matchingRules(t, envOf(row))
        const bucket = t.buckets.length ? bucketOf(row.props.layer) : ''
        if (hit.some((i) => t.renderer!.rules[i]!.symbol.layers.some((l) => l.class === 'SimpleFill'))) painted.add(row.props.tid)
        for (const i of hit) {
          (buckets[bucket] ??= new Set()).add(i)
          const p = places.get(i) ?? { sum: 0, n: 0 }
          places.set(i, { sum: p.sum + place / rows.length, n: p.n + 1 })
        }
        for (const a of hit) for (const b of hit) if (a < b) overlaps.add(`${a},${b}`)
        for (const m of slots) for (const i of hit) if (m.rules.includes(i)) markers(t, m.slot, i, row)
      }
      if (STACKED[t.name]) {
        const max: Record<string, number> = (facts.levels[t.name] = {})
        const bucket = (r: Row) => (t.buckets.length ? bucketOf(r.props.layer) : '')
        for (const r of rows) max[bucket(r)] = Math.max(max[bucket(r)] ?? 0, Number(r.props._level ?? 0))
      }
      facts.rules[t.name] = Object.fromEntries(Object.entries(buckets).map(([k, v]) => [k, [...v].sort((a, b) => a - b)]))
      if (t.renderer!.orderBy.length) facts.places[t.name] = Object.fromEntries([...places].map(([i, p]) => [i, +(p.sum / p.n).toFixed(3)]))
      if (overlaps.size) facts.overlaps[t.name] = [...overlaps].map((x) => x.split(',').map(Number) as [number, number])
    }
    if (!drawnDirectly) continue
    const columns = compiled.columns.get(table) ?? new Set<string>()
    if (stacked.length) columns.add('_level')
    const dashes = [...compiled.dashes.values()].filter((d) => d.table === table)
    const top = new Set(FLATTENED.has(table) ? await load(table, uncovered(table), 'rest') : [])
    if (FLATTENED.has(table)) {
      for (const t of uses) {
        const { attr } = t.renderer!
        const values = spreadingRules(t).map((r) => r.value ?? '').filter(Boolean)
        if (attr === undefined || values.length === 0) continue
        for (const row of await load(table, covering(table, attr, values), 'part')) {
          write(overLayer(table), Object.fromEntries([...columns].filter((c) => row.props[c] != null && !(c === 'layer' && Number(row.props[c]) === 0)).map((c) => [c, row.props[c]])), row.geom)
        }
      }
    }
    if (HAIRLINED[table]) {
      for (const row of orderRows(uses[0]!, await load(table, shown(table, HAIRLINED[table].order, painted), 'rest'))) {
        const props = Object.fromEntries([...columns].filter((c) => row.props[c] != null && !(c === 'layer' && Number(row.props[c]) === 0)).map((c) => [c, row.props[c]]))
        write(shownLayer(table), props, row.geom)
      }
    }
    const byId = new Map(rows.map((r) => [r.props.tid, r]))
    for (const r of top) if (byId.get(r.props.tid)?.props._level) r.props._level = byId.get(r.props.tid)!.props._level
    const origins = [...compiled.origins.values()].filter((o) => o.table === table)
    for (const row of [...rows, ...top]) {
      const env = envOf(row)
      const props: Record<string, unknown> = {}
      for (const c of columns) {
        const v = c === '_area' ? +area(row.geom).toFixed(1) : c === '_length' ? +length(row.geom).toFixed(2) : row.props[c]
        if (v !== null && v !== undefined && !(c === 'layer' && Number(v) === 0)) props[c] = typeof v === 'number' && !Number.isInteger(v) ? +v.toFixed(4) : v
      }
      if (props.osm_id === undefined && row.props.osm_id != null) props.osm_id = row.props.osm_id
      for (const d of dashes) {
        const dash = asText(evaluate(parseExpression(d.dash), env)).split(';').map(Number)
        const lines = paths(row.geom).flatMap((line) => cutDashes(line, dash))
        if (lines.length) write(d.source, props, { type: 'MultiLineString', coordinates: lines })
      }
      const isTop = top.has(row)
      const target = isTop ? topLayer(table) : table
      // Below the plain colours of a flattened table nothing needs an origin.
      if (origins.length === 0 || (FLATTENED.has(table) && !isTop)) {
        write(target, props, row.geom)
        continue
      }
      const whole = isTop ? byId.get(row.props.tid)!.geom : row.geom
      for (const p of polygons(row.geom)) {
        write(target, { ...props, ...originAttributes(sourcePolygon(whole, p), origins, env) }, { type: 'Polygon', coordinates: p })
      }
      if (polygons(row.geom).length === 0) write(target, props, row.geom)
    }
  }

  for (const b of compiled.bursts) await bursts(templateByName.get(b.template)!, b.slot)

  for (const l of LABEL_LAYERS) {
    const rows = (await sql.unsafe(
      `SELECT to_jsonb(t) - 'geom' AS props, ST_AsGeoJSON(t.geom, 3)::jsonb AS geom FROM (${labelQuery(l)}) t`,
    )) as Row[]
    for (const r of rows) {
      const props = typeof r.props === 'string' ? JSON.parse(r.props) : r.props
      const kept = Object.fromEntries(Object.entries(props).filter(([, v]) => v !== null))
      const geom = (typeof r.geom === 'string' ? JSON.parse(r.geom) : r.geom) as Geometry
      if (!l.line) write(l.id, kept, geom)
      else if (kept.name) {
        const need = textLength(String(kept.name), (10 * 96) / 72, l.line(kept))
        for (const line of paths(geom)) write(l.id, kept, { type: 'LineString', coordinates: labelPiece(line, need, need / String(kept.name).length) })
      }
    }
  }

  const layers: Record<string, number> = {}
  for (const [id, lines] of [...writers].sort(([a], [b]) => (a < b ? -1 : 1))) {
    await Bun.write(path.join(OUT_DIR, `${id}.geojsonl`), `${lines.join('\n')}\n`)
    layers[id] = lines.length
  }
  await Bun.write(path.join(OUT_DIR, 'layers.json'), JSON.stringify(layers, null, 1))
  await Bun.write(path.join(OUT_DIR, 'icons.json'), JSON.stringify(Object.fromEntries([...icons].sort(([a], [b]) => (a < b ? -1 : 1)))))
  const wanted = [...compiled.layers.flatMap((l) => ('source-layer' in l ? l['source-layer']! : [])), ...LABEL_LAYERS.map((l) => l.id)]
  facts.empty = [...new Set(wanted)].filter((id) => !writers.has(id)).sort()
  await Bun.write(FACTS, `${JSON.stringify(facts, null, 1)}\n`)
  console.log(`[export] ${Object.keys(layers).length} layers, ${Object.values(layers).reduce((a, b) => a + b, 0)} features, ${icons.size} icons`)
}

await main()
await sql.end()
