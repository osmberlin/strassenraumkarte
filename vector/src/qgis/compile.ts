/**
 * QGIS project → MapLibre layers (browser-safe, no file access).
 *
 * Every QGIS layer of `qgis-style.json` becomes a few MapLibre layers, in the same order and
 * once per OSM `layer` bucket. The rules of a layer are merged into data-driven properties
 * where they only differ in colours and sizes, so features keep QGIS' drawing order and the
 * layer count stays manageable. `docs/maplibre-qgis-compiler.md` describes the mapping.
 */
import type { FilterSpecification, LayerSpecification } from '@maplibre/maplibre-gl-style-spec'

import { metresInterpolate, metreOffsetTranslate } from '../style/effects'
import { osmLayerFilter } from '../style/order'
import { SYMBOL_PREFIX } from '../style/sheets'
import { DEFAULT_LAT, mmToPixels, scaleToZoom } from '../style/metres'
import { SOURCE_ID } from '../../layers'
import { alphaOf } from './colour'
import { asNumber, type Value } from './evaluate'
import dataFacts from './generated/data-facts.json'
import { fieldsOf, parseExpression, usesVar, type Ast } from './parse'
import {
  QGIS_STYLE, slug, templateByName,
  type Bucket, type QgisEffect, type QgisRule, type QgisSymbolLayer, type QgisTemplate,
} from './style-data'
import { all, any, caseOf, constant, GEOMETRY_ATTRIBUTES, isTrue, nonNull, not, times, value, type Expr, type Vars } from './translate'

/** What the export found in the data; keeps unused layers out of the style. Without: everything stays in. */
export type DataFacts = {
  /** template → bucket ('' = not stacked) → indexes of the rules with features. */
  rules: Record<string, Record<string, number[]>>
  /** template → pairs of rules that match the same feature. */
  overlaps: Record<string, [number, number][]>
  /** template → bucket → highest `_level` (see `STACKED`). */
  levels: Record<string, Record<string, number>>
  /** ordered template → rule → mean place in the drawing order, 0..1. */
  places: Record<string, Record<string, number>>
  /** Source layers without a single feature; tippecanoe leaves them out of the archive. */
  empty?: string[]
}
export const DATA_FACTS = dataFacts as unknown as DataFacts

export const MERCATOR_SCALE = 1 / Math.cos((DEFAULT_LAT * Math.PI) / 180)

/** Map units (Web-Mercator metres) → CSS px at a MapLibre zoom. */
export const pxPerMapUnit = (zoom: number) => 2 ** zoom / 78271.51696402048
/** Scale denominator QGIS renders at for a MapLibre zoom (see `scaleToZoom`). */
export const scaleAtZoom = (zoom: number) => 591_657_528 / 2 ** (zoom + 1)

/** Icons are stored per tile zoom at the size they are drawn (hand-made mipmaps). */
export const ICON_LODS = [15, 16, 17, 18, 19]
/** Logical px of an icon's radius on every sprite. */
export const ICON_RADIUS_PX = 4
export const PATTERN_LODS = [15, 16, 17, 18, 19, 20]

const e = (...x: unknown[]) => x as unknown as Expr
const varsAt = (zoom: number): Vars => ({ '@mercator_scale': MERCATOR_SCALE, '@project_folder': '', '@map_scale': scaleAtZoom(zoom) })
const VARS: Vars = { '@mercator_scale': MERCATOR_SCALE, '@project_folder': '' }

/** Patterns the texture sprite has to contain (id without the `/zoom` suffix). */
export type PatternRecipe =
  | { kind: 'raster'; file: string; widthMU: number }
  | { kind: 'pixel'; file: string }
  | { kind: 'hatch'; distanceMU: number; strokeMU: number; colour: string }
  | { kind: 'points'; dx: number; dy: number; shift: [number, number]; offset: [number, number]; symbol: QgisSymbolLayer['symbol'] }
  | { kind: 'diagonal-cross'; colour: string }

/** Extra source-layers and attributes the export has to produce. */
export type MarkerSource = { template: string; slot: number; rules: number[] }
/** Lines of `table` cut into dashes: `dash` is a QGIS expression for `length;gap;…` in map units. */
export type DashSource = { table: string; source: string; dash: string }
/**
 * Where a pattern starts on each feature: attributes `_ox<n>`, `_oy<n>` for `fill-pattern-origin-*`.
 * Textures start at the top left of the bounding box; hatches and point grids at the top left of
 * the box in the rotated frame, `shift` map units further down.
 */
export type OriginColumn = { table: string; id: string; rotated: boolean; angle: string; shift: number }
export type BurstSource = { template: string; slot: number }

export type Compiled = {
  layers: LayerSpecification[]
  patterns: Map<string, PatternRecipe>
  /** table → attributes read by fills and lines. */
  columns: Map<string, Set<string>>
  markers: MarkerSource[]
  dashes: Map<string, DashSource>
  origins: Map<string, OriginColumn>
  bursts: BurstSource[]
  /** QGIS layer name → MapLibre layer ids, for docs and the legend. */
  byTemplate: Map<string, string[]>
}

/** Symbol layers that become icons at export time. */
export const isMarkerLayer = (l: QgisSymbolLayer) =>
  l.class === 'SvgMarker' || l.class === 'SimpleMarker' || l.class === 'RasterMarker' || l.class === 'FontMarker' ||
  l.class === 'MarkerLine' || l.class === 'CentroidFill'

/** Shapes the export draws: gradients as thin bands, hashes as single strokes. */
export const isBurstLayer = (l: QgisSymbolLayer) => l.class === 'HashLine' || l.class === 'ShapeburstFill' || l.class === 'GradientFill' || l.class === 'GeometryGenerator'

/**
 * QGIS finishes one feature (colour, shadow, texture) before it starts the next. MapLibre
 * paints a whole layer at a time, so the texture of a park would show through the wood on top
 * of it. For these tables the export adds `<table>_top`: every area without the parts that
 * later (smaller) areas cover. All paint after the plain colours uses it.
 */
export const FLATTENED = new Set(['landuse'])
export const topLayer = (table: string) => `${table}_top`
/** Source layer with the parts of areas that cover the shadow or glow of an area drawn before them. */
export const overLayer = (table: string) => `${table}_over`
/**
 * MapLibre draws the hairlines of a layer after all its fills, so the outline of a covered area
 * would show on top of the area that hides it. Areas with hairlines come from `<table>_shown`:
 * every area without the parts that later painted areas cover (`order` = drawing order, first drawn is largest).
 */
export const HAIRLINED: Record<string, { order: string }> = {
  highway_area: { order: 'coalesce(#.hierarchy, 1e9), -#.tid' },
}
export const shownLayer = (table: string) => `${table}_shown`
/** Rules of a flattened table that paint outside their area. */
export const spreadingRules = (t: QgisTemplate) =>
  t.renderer!.rules.filter((r) => r.symbol.layers.some((l) => l.effects?.some((x) => x.type === 'dropShadow' || x.type === 'outerGlow')))

/**
 * Drop shadows that fall on features drawn before: the export numbers the features of these QGIS layers
 * (`_level`) so that everything a feature can shade is on a lower level, one layer per level.
 * `by` and `only` are SQL (drawing order, features), `reach` is how far the shadow is visible in map units.
 */
export const STACKED: Record<string, { by: string; only?: string; reach: number; max: number }> = {
  building_parts_dissolved_height: { by: 'height', reach: 2, max: 7 },
  'scrub (> z16)': { by: '-ST_Area(geom)', only: "class = 'scrub'", reach: 2, max: 2 },
}

/** Names in tiles and style must agree, whatever rules have data: they come from the content. */
const shortHash = (s: string) => {
  let h = 0x811c9dc5
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 0x01000193)
  return (h >>> 0).toString(36)
}

export const markerSourceId = (template: string, slot: number) => `q-${slug(template)}-${slot}`

/** One drawable piece of a rule: everything data-driven is an expression, the rest is `sig`. */
type Piece = {
  rule: number
  type: 'fill' | 'line'
  /** Condition besides the rule (enabled, outline style). */
  when: Expr
  /** Must be equal for pieces to share a MapLibre layer. */
  fixed: { layout?: Record<string, unknown>; paint?: Record<string, unknown>; suffix: string; source?: string }
  /** Data-driven paint. */
  paint: Record<string, Expr>
}

class Compiler {
  constructor(private readonly facts: DataFacts) {}

  out: Compiled = {
    layers: [], patterns: new Map(), columns: new Map(), markers: [], dashes: new Map(), origins: new Map(), bursts: [], byTemplate: new Map(),
  }

  use(table: string, ast: Ast) {
    let set = this.out.columns.get(table)
    if (!set) this.out.columns.set(table, (set = new Set(['layer'])))
    for (const f of fieldsOf(ast)) set.add(GEOMETRY_ATTRIBUTES[f] ?? f)
  }

  parse(table: string, src: string): Ast {
    const ast = parseExpression(src)
    this.use(table, ast)
    return ast
  }

  /** Length property → px; `@map_scale` is sampled per zoom, map units grow with 2^zoom. */
  length(table: string, l: QgisSymbolLayer, key: string, prop: string, factor = 1, plusMU = 0): Expr {
    const src = l.dd?.[key]
    const fallback = Number(l.props[prop] ?? 0)
    const unit = l.props[`${prop}_unit`] ?? 'MM'
    const mu = unit === 'MapUnit' || unit === 'RenderMetersInMapUnits' ? 1 : null
    const ast = src ? this.parse(table, src) : null
    const at = (zoom: number): Expr => {
      if (!ast) return fallback
      const vars = varsAt(zoom)
      const v = value(ast, 'number', vars)
      const ok = nonNull(ast, vars)
      return ok === true ? v : caseOf([[ok, v]], fallback)
    }
    if (mu === null) return times(at(18), (unit === 'Pixel' ? 1 : mmToPixels(1)) * factor)
    return this.mapUnits((z) => {
      const v = times(at(z), mu * factor)
      return plusMU ? (typeof v === 'number' ? v + plusMU : e('+', v, plusMU)) : v
    }, ast ? usesVar(ast, '@map_scale') : false)
  }

  mapUnits(at: (zoom: number) => Expr, perZoom = false): Expr {
    const stops = perZoom ? [14, 15, 16, 17, 18, 19, 20, 21] : [13, 21]
    return e('interpolate', e('exponential', 2), e('zoom'), ...stops.flatMap((z) => [z, times(at(z), pxPerMapUnit(z))]))
  }

  colour(table: string, l: QgisSymbolLayer, key: string, prop: string): Expr {
    const fallback = l.props[prop] ?? 'rgba(0,0,0,0)'
    if (!l.dd?.[key]) return fallback
    const ast = this.parse(table, l.dd[key]!)
    const ok = nonNull(ast, VARS)
    const v = value(ast, 'colour', VARS)
    return ok === true ? v : caseOf([[ok, v]], fallback)
  }

  opacity(table: string, rule: QgisRule): Expr {
    const s = rule.symbol
    if (!s.dd?.alpha) return s.alpha
    const ast = this.parse(table, s.dd.alpha)
    const at = (z: number) => {
      const v = times(value(ast, 'number', varsAt(z)), 0.01)
      const ok = nonNull(ast, varsAt(z))
      return ok === true ? v : caseOf([[ok, v]], s.alpha)
    }
    return usesVar(ast, '@map_scale') ? e('interpolate', e('linear'), e('zoom'), ...[14, 15, 16, 17, 18, 19, 20, 21].flatMap((z) => [z, at(z)])) : at(18)
  }

  styleIsOn(table: string, l: QgisSymbolLayer, key: string, prop: string): Expr {
    if (l.dd?.[key]) {
      const ast = this.parse(table, l.dd[key]!)
      return not(isTrue({ k: 'bin', op: '=', a: ast, b: { k: 'lit', v: 'no' } }, VARS))
    }
    return (l.props[prop] ?? 'solid') !== 'no'
  }

  /** The pieces of one symbol layer, bottom to top. */
  pieces(t: QgisTemplate, ri: number, l: QgisSymbolLayer): Piece[] {
    const rule = t.renderer!.rules[ri]!
    const table = t.table
    const alpha = this.opacity(table, rule)
    const enabled: Expr = l.dd?.enabled ? isTrue(this.parse(table, l.dd.enabled), varsAt(18)) : true
    const out: Piece[] = []
    const layout = (cap?: string, join?: string) => ({
      'line-cap': cap === 'square' ? 'square' : cap === 'round' ? 'round' : 'butt',
      'line-join': join === 'round' ? 'round' : join === 'miter' ? 'miter' : 'bevel',
    })
    const fx = l.effects ?? []
    const effect = (type: string) => fx.find((x) => x.type === type)
    const drawsSource = fx.length === 0 || fx.some((x) => x.type === 'drawSource' || x.type === 'blur')

    switch (l.class) {
      case 'SimpleFill': {
        const colour = this.colour(table, l, 'fillColor', 'color')
        const fillOn = all([enabled, this.styleIsOn(table, l, 'fillStyle', 'style')])
        const lineOn = all([enabled, this.styleIsOn(table, l, 'outlineStyle', 'outline_style')])
        const lineColour = this.colour(table, l, 'outlineColor', 'outline_color')
        const lineVisible = lineOn !== false && !(typeof lineColour === 'string' && alphaOf(lineColour) === 0)
        const hairline = !l.dd?.outlineWidth && Number(l.props.outline_width ?? 0) === 0
        const shadow = effect('dropShadow')
        const glow = effect('outerGlow')
        if (glow && fillOn !== false) {
          // QGIS: full inside, linear to zero at `spread` (whole px, counted from pixel to pixel), then
          // blurred (`layer-group` with the blur).
          const spread = (px: (spread: number) => number) =>
            e('interpolate', e('exponential', 2), e('zoom'), ...[14, 15, 16, 17, 18, 19, 20, 21].flatMap((z) => [z, px(Math.round(Number(glow.spread) * pxPerMapUnit(z)))]))
          const shape = (suffix: string, colour: string, opacity: Expr, move: (type: 'fill' | 'line') => object = () => ({})) => {
            out.push({ rule: ri, type: 'fill', when: fillOn, fixed: { suffix, paint: { 'fill-antialias': false, ...move('fill') } }, paint: { 'fill-color': colour, 'fill-opacity': opacity } })
            out.push({
              rule: ri, type: 'line', when: fillOn,
              fixed: { suffix, layout: layout('round', 'round'), paint: { 'line-blur': spread((px) => px), ...move('line') } },
              paint: { 'line-color': colour, 'line-width': spread((px) => 2 * Math.max(0, px - 0.5)), 'line-opacity': opacity },
            })
          }
          // Effects build on each other: the shadow is cast by the glow, so it is blurred twice.
          if (shadow) {
            const blur = Math.hypot(Number(glow.blur_level), Number(shadow.blur_level)).toFixed(3)
            const translate = metreOffsetTranslate(Number(shadow.offset_distance), Number(shadow.offset_angle), 0)
            shape(`cast:${blur}:${shadow.opacity}`, shadow.color!, alpha, (type) => ({ [`${type}-translate`]: translate, [`${type}-translate-anchor`]: 'map' }))
          }
          shape(`glow:${glow.blur_level}`, glow.single_color!, times(alpha, Number(glow.opacity)))
        }
        if (fillOn !== false && (drawsSource || shadow) && !(typeof colour === 'string' && alphaOf(colour) === 0)) {
          const blur = effect('blur')
          // The canvas is multisampled; the outline pass is only for hairlines.
          const paint: Record<string, unknown> = { 'fill-antialias': lineVisible && hairline && !blur }
          if (shadow && !glow) Object.assign(paint, shadowPaint(shadow, rule.symbol.dd?.alpha ? 1 : rule.symbol.alpha))
          if (blur) paint['fill-layer-blur'] = metresInterpolate(Number(blur.blur_level), 1, 0)
          if (l.props.style === 'diagonal_x') {
            const ids = leaves(colour, (c) => {
              const id = `diagonal-cross:${String(c).replace(/[^\d.]+/g, '-')}`
              this.out.patterns.set(id, { kind: 'diagonal-cross', colour: String(c) })
              return id
            })
            out.push({ rule: ri, type: 'fill', when: fillOn, fixed: { suffix: 'cross', paint: {} }, paint: { 'fill-pattern': ids, 'fill-opacity': alpha } })
          } else {
            const p: Record<string, Expr> = { 'fill-color': colour, 'fill-opacity': alpha }
            if (lineVisible && hairline && !blur) p['fill-outline-color'] = lineColour
            out.push({ rule: ri, type: 'fill', when: fillOn, fixed: { suffix: glow ? 'cover' : 'fill', paint }, paint: p })
          }
        }
        for (const x of fx) {
          if (x.type !== 'innerShadow' && x.type !== 'innerGlow') continue
          out.push({
            rule: ri, type: 'fill', when: fillOn,
            fixed: {
              suffix: 'inner',
              paint: {
                'fill-antialias': false,
                'fill-layer-blur': metresInterpolate(Number(x.blur_level) + Number(x.spread ?? 0), 1, 0),
                'fill-layer-blur-mode': 'inner-edge',
                'fill-layer-blend': Number(x.blend_mode) === 13 ? 'multiply' : 'normal',
              },
            },
            paint: { 'fill-color': x.color ?? x.single_color!, 'fill-opacity': times(alpha, Number(x.opacity)) },
          })
        }
        if (lineVisible && drawsSource && !hairline) {
          out.push({
            rule: ri, type: 'line', when: lineOn, fixed: { suffix: 'outline', layout: layout('butt', l.props.joinstyle) },
            paint: { 'line-color': lineColour, 'line-width': this.length(table, l, 'outlineWidth', 'outline_width'), 'line-opacity': alpha },
          })
        }
        return out
      }
      case 'SimpleLine':
      case 'Lineburst': {
        const on = all([enabled, this.styleIsOn(table, l, 'outlineStyle', 'line_style')])
        const burst = l.class === 'Lineburst'
        const colour = this.colour(table, l, 'outlineColor', burst ? 'color' : 'line_color')
        if (on === false || (typeof colour === 'string' && alphaOf(colour) === 0)) return out
        const paint: Record<string, Expr> = {
          'line-color': colour,
          'line-width': this.length(table, l, 'outlineWidth', 'line_width'),
          'line-opacity': alpha,
        }
        if (l.dd?.offset || Number(l.props.offset ?? 0) !== 0) {
          // Rings run the other way round in vector tiles (RFC 7946 vs. MVT winding).
          paint['line-offset'] = this.length(table, l, 'offset', 'offset', t.renderer!.rules[ri]!.symbol.type === 'fill' ? RING_OFFSET_SIGN : 1)
        }
        const fixed: Piece['fixed'] = { suffix: burst ? 'burst' : 'line', layout: layout(l.props.capstyle, l.props.joinstyle), paint: {} }
        if (burst) fixed.paint!['line-cross-fade'] = 1
        const dash = this.dash(t, l)
        if (dash) {
          if (typeof dash === 'object' && 'dashSource' in dash) fixed.source = dash.dashSource
          else paint['line-dasharray'] = dash
          fixed.suffix = 'dash'
        }
        out.push({ rule: ri, type: 'line', when: on, fixed, paint })
        return out
      }
      case 'RasterFill': {
        const file = value(this.parse(table, l.dd?.file ?? `'${l.props.imageFile}'`), 'string', VARS)
        if (typeof file !== 'string') throw new Error(`${t.name}: data-defined texture file`)
        const mapUnit = l.props.width_unit === 'MapUnit'
        const paint: Record<string, Expr> = { 'fill-opacity': times(alpha, Number(l.props.alpha ?? 1)), ...this.origin(table, l) }
        // QGIS paints a brush: no smoothing, no line along the edge.
        const brush = { 'fill-pattern-nearest': 1, 'fill-antialias': false }
        paint['fill-pattern-rotate'] = l.dd?.angle ? value(this.parse(table, l.dd.angle), 'number', VARS) : Number(l.props.angle ?? 0)
        if (!mapUnit) {
          this.out.patterns.set(`pixel:${file}`, { kind: 'pixel', file })
          paint['fill-pattern'] = `pixel:${file}`
          out.push({ rule: ri, type: 'fill', when: enabled, fixed: { suffix: 'texture-px', paint: brush }, paint })
          return out
        }
        const widths = l.dd?.width ? this.parse(table, l.dd.width) : ({ k: 'lit', v: Number(l.props.width) } as Ast)
        paint['fill-pattern'] = leaves(value(widths, 'number', VARS), (w) => {
          const id = `raster:${file}:${Number(Number(w).toFixed(2))}`
          this.out.patterns.set(id, { kind: 'raster', file, widthMU: Number(w) })
          return id
        })
        out.push({ rule: ri, type: 'fill', when: enabled, fixed: { suffix: 'texture', paint: { ...brush, 'fill-pattern-reference-zoom': LOD_ZOOM } }, paint })
        return out
      }
      case 'LinePatternFill': {
        const line = l.symbol!.layers[0]!
        const mu = (src: string | undefined, prop: string | undefined) => Number(src ? constant(parseExpression(src), VARS) : prop)
        const distance = mu(l.dd?.lineDistance, l.props.distance)
        const stroke = mu(line.dd?.outlineWidth, line.props.line_width)
        const colour = String(this.colour(table, line, 'outlineColor', 'line_color'))
        const id = `hatch:${distance.toFixed(3)}:${stroke.toFixed(3)}:${colour}`
        this.out.patterns.set(id, { kind: 'hatch', distanceMU: distance, strokeMU: stroke, colour })
        // QGIS counts line angles counter-clockwise from east.
        const angle = l.dd?.lineAngle ? value(this.parse(table, l.dd.lineAngle), 'number', VARS) : Number(l.props.angle ?? 0)
        out.push({
          rule: ri, type: 'fill', when: enabled, fixed: { suffix: 'texture', paint: { 'fill-pattern-reference-zoom': LOD_ZOOM } },
          paint: {
            'fill-pattern': id, 'fill-pattern-rotate': times(angle, -1), 'fill-opacity': times(alpha, l.symbol!.alpha),
            ...this.origin(table, l, true, `-1 * (${l.dd?.lineAngle ?? Number(l.props.angle ?? 0)})`, HATCH_SHIFT * distance),
          },
        })
        return out
      }
      case 'PointPatternFill': {
        const n = (key: string, prop: string) => Number(l.dd?.[key] ? constant(parseExpression(l.dd[key]!), VARS) : (l.props[prop] ?? 0))
        const recipe: PatternRecipe = {
          kind: 'points', dx: n('distanceX', 'distance_x'), dy: n('distanceY', 'distance_y'),
          shift: [n('displacementX', 'displacement_x'), n('displacementY', 'displacement_y')],
          offset: [n('offsetX', 'offset_x'), n('offsetY', 'offset_y')], symbol: l.symbol,
        }
        const id = `points:${slug(t.name)}:${ri}:${t.renderer!.rules[ri]!.symbol.layers.indexOf(l)}`
        this.out.patterns.set(id, recipe)
        const angle = l.dd?.angle ? value(this.parse(table, l.dd.angle), 'number', VARS) : 0
        out.push({
          rule: ri, type: 'fill', when: enabled, fixed: { suffix: 'texture', paint: { 'fill-pattern-reference-zoom': LOD_ZOOM } },
          paint: { 'fill-pattern': id, 'fill-pattern-rotate': angle, 'fill-opacity': alpha, ...this.origin(table, l, true, l.dd?.angle ?? '0') },
        })
        return out
      }
    }
    throw new Error(`${t.name}: symbol layer ${l.class}`)
  }

  /** `angle`: pattern rotation as a QGIS expression, clockwise. */
  origin(table: string, l: QgisSymbolLayer, rotated = false, angle = '0', shift = 0): Record<string, Expr> {
    // Relative to the viewport there is no fixed start.
    if (l.props.coordinate_mode === '1' || l.props.coordinate_reference === 'viewport') return {}
    const key = JSON.stringify([table, rotated, angle, shift])
    let o = this.out.origins.get(key)
    if (!o) {
      this.out.origins.set(key, (o = { table, id: shortHash(key), rotated, angle, shift }))
    }
    const at = (a: string) => e('coalesce', e('get', `_o${a}_${o.id}`), -1)
    return { 'fill-pattern-origin-x': at('x'), 'fill-pattern-origin-y': at('y') }
  }

  dash(t: QgisTemplate, l: QgisSymbolLayer): Expr | { dashSource: string } | null {
    const width = l.dd?.outlineWidth ?? String(Number(l.props.line_width))
    if (l.dd?.customDash) return this.dashSource(t, l.dd.customDash, width)
    if (l.props.use_custom_dash === '1') return this.dashSource(t, `'${l.props.customdash}'`, width)
    // Qt pen styles, in pen widths.
    if (l.props.line_style === 'dash') return e('literal', [4, 2])
    if (l.props.line_style === 'dot') return e('literal', [1, 2])
    return null
  }

  /**
   * MapLibre starts a dash array anew at every tile edge. The export cuts these lines into their
   * dashes instead: source layer `<table>_dash_<id>`, same attributes as the table.
   */
  dashSource(t: QgisTemplate, dash: string, width: string): { dashSource: string } {
    const key = `${t.table}|${dash}|${width}`
    let col = this.out.dashes.get(key)
    if (!col) {
      this.out.dashes.set(key, (col = { table: t.table, source: `${t.table}_dash_${shortHash(key)}`, dash }))
    }
    return { dashSource: col.source }
  }

  /** Condition for drawing a rule; without the features that a later rule covers completely. */
  ruleFilter(t: QgisTemplate, ri: number): Expr {
    const covering = (this.facts.overlaps[t.name] ?? []).filter(([a, b]) => a === ri && covers(t, a, b)).map(([, b]) => this.ownFilter(t, b))
    return covering.length ? all([this.ownFilter(t, ri), not(any(covering))]) : this.ownFilter(t, ri)
  }

  ownFilter(t: QgisTemplate, ri: number): Expr {
    const r = t.renderer!.rules[ri]!
    const attr = t.renderer!.attr
    const rules = t.renderer!.rules
    if (attr !== undefined) {
      this.use(t.table, parseExpression(attr))
      const got = e('get', parseAttr(attr))
      if (r.value !== '') return e('==', got, r.value)
      return not(e('in', got, e('literal', rules.map((x) => x.value).filter((v) => v !== ''))))
    }
    const own = r.filter ? isTrue(this.parse(t.table, r.filter), VARS) : true
    if (!r.else) return own
    const others = rules.filter((x) => !x.else && x.filter).map((x) => isTrue(this.parse(t.table, x.filter!), VARS))
    return all([own, not(any(others))])
  }

  template(t: QgisTemplate, bucket: Bucket | null) {
    const r = t.renderer!
    // Without facts (first pass of the export) everything stays in.
    const facts = this.facts.rules[t.name]
    const live = r.rules.map((_, i) => i).filter((i) => !facts || facts[bucket ?? '']?.includes(i))
    if (live.length === 0) return
    const ids: string[] = this.out.byTemplate.get(t.name) ?? []
    this.out.byTemplate.set(t.name, ids)
    const source = t.table
    const tableFilter = t.filter ? isTrue(this.parse(source, t.filter), VARS) : true
    const bucketFilter: Expr = bucket ? (osmLayerFilter(bucket) as Expr) : true
    if (bucket) this.use(source, parseExpression('"layer"'))
    const name = slug(t.name)
    let n = 0
    const first = this.out.layers.length
    const push = (layer: LayerSpecification) => {
      const id = `${name}-${n++}${bucket ? `-${bucket}` : ''}`
      ids.push(id)
      this.out.layers.push({ ...layer, id } as LayerSpecification)
    }
    const levels = STACKED[t.name] ? (this.facts.levels?.[t.name]?.[bucket ?? ''] ?? 0) : 0
    for (let level = 0; level <= levels; level++) {
      const here = levels ? all([bucketFilter, e('==', e('coalesce', e('get', '_level'), 0), level)]) : bucketFilter
      this.symbols(t, live, source, tableFilter, here, push)
    }
    this.compose(t, bucket, this.out.layers.slice(first))
  }

  /** Opacity and blend mode of the QGIS layer: one layer has properties for it, several form a group. */
  compose(t: QgisTemplate, bucket: Bucket | null, layers: LayerSpecification[]) {
    if (t.blend !== 0 && t.blend !== 6) throw new Error(`${t.name}: blend mode ${t.blend}`)
    if (t.opacity === 1 && t.blend !== 6) return
    if (layers.length === 1 && layers[0]!.type !== 'background') {
      const l = layers[0]!
      const paint = l.paint as Record<string, unknown>
      const own = paint[`${l.type}-layer-opacity`] as number | undefined
      if (paint['fill-shadow-opacity'] === undefined && (l.type !== 'symbol' || t.blend !== 6)) {
        if (t.opacity < 1) paint[`${l.type}-layer-opacity`] = Number(((own ?? 1) * t.opacity).toFixed(4))
        if (t.blend === 6) paint[`${l.type}-layer-blend`] = 'multiply'
        return
      }
    }
    const group = { id: `${slug(t.name)}${bucket ? `-${bucket}` : ''}`, opacity: t.opacity, blend: t.blend === 6 ? 'multiply' : 'normal' }
    for (const l of layers) l.metadata = { 'layer-group': group }
  }

  symbols(t: QgisTemplate, live: number[], source: string, tableFilter: Expr, bucketFilter: Expr, push: (l: LayerSpecification) => void) {
    const r = t.renderer!
    const sort = this.sortKey(t)
    const rendererShadow = r.effects?.find((x) => x.type === 'dropShadow')
    const rendererSource = !r.effects?.length || r.effects.some((x) => x.type === 'drawSource')

    // Lanes: rules that can match the same feature must not be merged into one `case`.
    for (const { lane, zooms } of this.lanes(t, live)) {
      const slots = Math.max(...lane.map((i) => r.rules[i]!.symbol.layers.length))
      const pureMarkers = r.rules[lane[0]!]!.symbol.type === 'marker'
      for (let slot = 0; slot < (pureMarkers ? 1 : slots); slot++) {
        const groupId = `${slug(t.name)}-${this.out.layers.length}`
        const here = lane.filter((i) => r.rules[i]!.symbol.layers[slot])
        const markerRules = here.filter((i) => pureMarkers || isMarkerLayer(r.rules[i]!.symbol.layers[slot]!))
        const burstRules = here.filter((i) => isBurstLayer(r.rules[i]!.symbol.layers[slot]!))
        const direct = here.filter((i) => !markerRules.includes(i) && !burstRules.includes(i))

        // Same kind + same constant properties → one MapLibre layer.
        const groups = new Map<string, Piece[]>()
        for (const i of direct) {
          for (const p of this.pieces(t, i, r.rules[i]!.symbol.layers[slot]!)) {
            const key = JSON.stringify([p.type, p.fixed, Object.keys(p.paint).sort()])
            groups.set(key, [...(groups.get(key) ?? []), p])
          }
        }
        const order = ['cast', 'glow', 'cover', 'fill', 'cross', 'texture-px', 'texture', 'inner', 'burst', 'line', 'dash', 'ticks', 'outline']
        const flat = FLATTENED.has(source)
        const suffix = (g: Piece[]) => g[0]!.fixed.suffix
        const kind = (g: Piece[]) => suffix(g).split(':')[0]!
        const plain = (g: Piece[]) => g[0]!.fixed.suffix === 'fill' && Object.keys(g[0]!.fixed.paint!).length <= 1
        const rank = (g: Piece[]) => (flat && slot === 0 && plain(g) ? -1 : order.indexOf(kind(g)))
        // Rules that cannot share a layer: those drawn earlier on average go first.
        const place = (g: Piece[]) => g.reduce((sum, p) => sum + (this.facts.places?.[t.name]?.[p.rule] ?? 0), 0) / g.length
        // A flattened table starts with the colours of most rules, the others lie on top without their covered parts.
        const sorted = [...groups.values()].sort((a, b) => rank(a) - rank(b) || (rank(a) === -1 ? b.length - a.length : kind(a) === 'cast' ? suffix(a).localeCompare(suffix(b)) : place(a) - place(b)))
        const lastFill = sorted.reduce((last, g, i) => (['cast', 'glow', 'cover', 'fill'].includes(kind(g)) ? i : last), -1)
        for (const [gi, g] of sorted.entries()) {
          const spreads = ['cast', 'glow', 'cover'].includes(kind(g)) || g[0]!.fixed.paint?.['fill-shadow-color'] !== undefined
          const cut = HAIRLINED[source] && g[0]!.fixed.paint?.['fill-antialias'] === true ? shownLayer(source) : undefined
          const sourceLayer = g[0]!.fixed.source ?? cut ?? (flat && !(slot === 0 && (gi === 0 || spreads)) ? topLayer(source) : source)
          const when = g.map((p) => all([this.ruleFilter(t, p.rule), p.when]))
          // A rule that leaves a slot empty must not fall into another rule's branch.
          const filter = all([bucketFilter, tableFilter, any(when)])
          const type = g[0]!.type
          const paint: Record<string, unknown> = { ...g[0]!.fixed.paint }
          for (const key of Object.keys(g[0]!.paint)) paint[key] = merge(g.map((p) => p.paint[key]!), g.map((p) => this.ruleFilter(t, p.rule)))
          if (paint['fill-pattern'] !== undefined) paint['fill-pattern'] = g[0]!.fixed.suffix === 'texture' ? patternByZoom(paint['fill-pattern'] as Expr) : featureConst(paint['fill-pattern'] as Expr)
          dropDefaults(paint)
          // A shadow-only symbol draws its outline into the shadow only.
          if (rendererShadow && !rendererSource && type === 'line') continue
          if (rendererShadow) {
            if (type === 'line') {
              push(lineShadow({ ...zooms, source: SOURCE_ID, 'source-layer': sourceLayer, ...(filter === true ? {} : { filter }) }, g[0]!.fixed.layout, paint, rendererShadow))
            } else if (!rendererSource) {
              // Shadow only: one shadow of all shapes together.
              Object.assign(paint, {
                'fill-color': rendererShadow.color, 'fill-layer-opacity': Number(rendererShadow.opacity), 'fill-antialias': false,
                'fill-layer-blur': metresInterpolate(Number(rendererShadow.blur_level), 1, 0), 'fill-layer-blend': 'multiply',
              })
              delete paint['fill-outline-color']
              delete paint['fill-opacity']
              if (Number(rendererShadow.offset_distance) > 0) {
                paint['fill-translate'] = metreOffsetTranslate(Number(rendererShadow.offset_distance), Number(rendererShadow.offset_angle), 0)
                paint['fill-translate-anchor'] = 'map'
              }
            } else Object.assign(paint, shadowPaint(rendererShadow, 1))
          }
          const layout: Record<string, unknown> = { ...g[0]!.fixed.layout }
          if (sort) layout[`${type}-sort-key`] = sort
          push({
            type, source: SOURCE_ID, 'source-layer': sourceLayer, ...zooms,
            ...(filter === true ? {} : { filter: filter as FilterSpecification }),
            ...(Object.keys(layout).length ? { layout } : {}), paint,
            ...(['cast', 'glow'].includes(kind(g)) ? { metadata: { 'layer-group': blurGroup(groupId, g[0]!.fixed.suffix) } } : {}),
          } as unknown as LayerSpecification)
          // Not with levels: there the area itself is drawn after the shadow it covers.
          if (flat && !STACKED[t.name] && slot === 0 && gi === lastFill) {
            const fills = sorted.flat().filter((p) => p.fixed.suffix === 'fill' || p.fixed.suffix === 'cover')
            const when = any(fills.map((p) => all([this.ruleFilter(t, p.rule), p.when])))
            push({
              type: 'fill', source: SOURCE_ID, 'source-layer': overLayer(source), ...zooms,
              ...(when === true ? {} : { filter: when as FilterSpecification }),
              paint: { 'fill-antialias': false, 'fill-color': merge(fills.map((p) => p.paint['fill-color']!), fills.map((p) => this.ruleFilter(t, p.rule))) },
            } as unknown as LayerSpecification)
          }
        }

        if (burstRules.length > 0) {
          this.register(this.out.bursts, { template: t.name, slot })
          for (const l of burstLayers(markerSourceId(t.name, slot), burstRules, r.rules, slot, bucketFilter, zooms)) push(l)
        }
        if (markerRules.length > 0) {
          this.registerMarkers(t.name, slot, markerRules)
          const inLane = e('in', e('get', 'g'), e('literal', markerRules))
          const base = {
            source: SOURCE_ID, 'source-layer': markerSourceId(t.name, slot), ...zooms,
            filter: all([bucketFilter, inLane]) as FilterSpecification,
          }
          if (rendererShadow) push(iconLayer(base, Number(rendererShadow.opacity), rendererShadow))
          push(iconLayer(base, 1, undefined, r.orderBy[0]))
        }
      }
    }
  }

  register<T>(list: T[], item: T) {
    if (!list.some((x) => JSON.stringify(x) === JSON.stringify(item))) list.push(item)
  }

  registerMarkers(template: string, slot: number, rules: number[]) {
    const m = this.out.markers.find((x) => x.template === template && x.slot === slot)
    if (m) m.rules = [...new Set([...m.rules, ...rules])].sort((a, b) => a - b)
    else this.out.markers.push({ template, slot, rules: [...rules] })
  }

  sortKey(t: QgisTemplate): Expr | null {
    for (const o of t.renderer!.orderBy) {
      if (/distance\(|"class"/.test(o.expr)) continue
      const ast = this.parse(t.table, o.expr)
      return times(value(ast, 'number', VARS), o.asc ? 1 : -1)
    }
    return null
  }

  lanes(t: QgisTemplate, live: number[]): { lane: number[]; zooms: { minzoom?: number; maxzoom?: number } }[] {
    const clash = new Set((this.facts.overlaps[t.name] ?? []).filter(([a, b]) => !covers(t, a, b)).map(([a, b]) => `${a}/${b}`))
    const out: { lane: number[]; key: string; zooms: { minzoom?: number; maxzoom?: number } }[] = []
    for (const i of live) {
      const r = t.renderer!.rules[i]!
      const min = Math.min(t.minDetailScale ?? Infinity, r.minDetailScale ?? Infinity)
      const max = Math.max(t.maxDetailScale ?? 0, r.maxDetailScale ?? 0)
      const zooms = {
        ...(Number.isFinite(min) ? { minzoom: Math.max(0, scaleToZoom(min)) } : {}),
        ...(max > 0 ? { maxzoom: scaleToZoom(max) } : {}),
      }
      // In a flattened table a hatch must come after the textures of the areas it shows.
      const hatch = FLATTENED.has(t.table) && r.symbol.layers[0]!.class !== 'SimpleFill'
      const key = JSON.stringify([zooms, r.symbol.type, hatch])
      const last = [...out].reverse().find((x) => x.key === key && !x.lane.some((j) => clash.has(`${j}/${i}`)))
      if (last) last.lane.push(i)
      else out.push({ lane: [i], key, zooms })
    }
    const late = (x: { key: string }) => Number(x.key.endsWith('true]'))
    return out.sort((a, b) => late(a) - late(b))
  }
}

/** Rule `b`, drawn after `a` on the same feature, hides it: both are nothing but an opaque area. */
function covers(t: QgisTemplate, a: number, b: number): boolean {
  return [a, b].every((i) => {
    const { alpha, layers, dd } = t.renderer!.rules[i]!.symbol
    const l = layers[0]!
    return alpha === 1 && !dd?.alpha && layers.length === 1 && l.class === 'SimpleFill' && l.props.style === 'solid' && !l.effects?.length && !l.dd?.fillStyle && !l.dd?.enabled
  })
}

/** The hatch image has its stroke in the middle, QGIS draws the first one at the edge of the box. */
const HATCH_SHIFT = -0.5

/** +1/-1: how a QGIS offset on a polygon ring maps to `line-offset` on a tile ring. */
const RING_OFFSET_SIGN = 1

const parseAttr = (attr: string) => attr.replace(/^"|"$/g, '')

const LOD_ZOOM = e('step', e('zoom'), PATTERN_LODS[0], ...PATTERN_LODS.slice(1).flatMap((z) => [z, z]))

/** Image ids (string leaves) → `<id>/<zoom>`, so each tile zoom draws its own raster size. */
const patternByZoom = (ids: Expr): Expr => {
  const at = (z: number) => featureConst(leaves(ids, (id) => `${id}/${z}`))
  return e('step', e('zoom'), at(PATTERN_LODS[0]!), ...PATTERN_LODS.slice(1).flatMap((z) => [z, at(z)]))
}

/** MapLibre cross-fades constant patterns with the next zoom's image; a data-driven one is exact. */
const featureConst = (x: Expr): Expr => (typeof x === 'string' ? e('case', e('has', '_none'), '', x) : x)

/** Applies `f` to the output values of nested `case`/`match` expressions. */
function leaves(x: Expr, f: (leaf: string | number) => string): Expr {
  if (typeof x === 'string' || typeof x === 'number') return f(x)
  if (Array.isArray(x) && x[0] === '*' && typeof x[1] === 'number') return leaves(times(x[2] as Expr, x[1]), f)
  if (Array.isArray(x) && x[0] === 'case') return e('case', ...(x.slice(1) as Expr[]).map((y, i, l) => (i % 2 === 1 || i === l.length - 1 ? leaves(y, f) : y)))
  if (Array.isArray(x) && x[0] === 'match') return e('match', x[1], ...(x.slice(2) as Expr[]).map((y, i, l) => (i % 2 === 1 || i === l.length - 1 ? leaves(y, f) : y)))
  throw new Error(`Not an image choice: ${JSON.stringify(x)}`)
}

/** One value per rule → a single expression. Zoom curves are merged stop by stop. */
function merge(values: Expr[], filters: Expr[]): Expr {
  if (values.every((v) => JSON.stringify(v) === JSON.stringify(values[0]))) return values[0]!
  const isCurve = (v: Expr): v is Expr & unknown[] => Array.isArray(v) && v[0] === 'interpolate'
  if (values.some(isCurve)) {
    const curves = values.map((v) => (isCurve(v) ? (v as unknown[]) : null))
    const longest = curves.filter((c) => c !== null).sort((a, b) => b.length - a.length)[0]!
    const stops = longest.slice(3).filter((_, i) => i % 2 === 0) as number[]
    return e(
      'interpolate', longest[1], e('zoom'),
      ...stops.flatMap((z) => [z, merge(values.map((v, i) => (curves[i] ? curveAt(curves[i]!, z) : v)), filters)]),
    )
  }
  // Group rules with equal values; the most frequent one is the fallback.
  const byValue = new Map<string, { v: Expr; filters: Expr[] }>()
  values.forEach((v, i) => {
    const k = JSON.stringify(v)
    const g = byValue.get(k) ?? { v, filters: [] }
    g.filters.push(filters[i]!)
    byValue.set(k, g)
  })
  const groups = [...byValue.values()].sort((a, b) => a.filters.length - b.filters.length)
  const other = groups.pop()!
  return caseOf(groups.map((g) => [any(g.filters), g.v]), other.v)
}

function curveAt(curve: unknown[], zoom: number): Expr {
  const pts = curve.slice(3)
  for (let i = 0; i < pts.length; i += 2) if (pts[i] === zoom) return pts[i + 1] as Expr
  // Map-unit curves double per zoom: scale the first stop.
  return times(pts[1] as Expr, 2 ** (zoom - (pts[0] as number)))
}

function dropDefaults(p: Record<string, unknown>) {
  for (const k of ['fill-opacity', 'line-opacity']) if (p[k] === 1) delete p[k]
  if (p['fill-pattern-rotate'] === 0) delete p['fill-pattern-rotate']
  if (p['fill-antialias'] === true) delete p['fill-antialias']
}

/** Layer group of the pieces `glow:<blur>` and `cast:<blur>:<opacity>` (blur in map units). */
function blurGroup(id: string, suffix: string) {
  const [kind, blur, opacity] = suffix.split(':')
  return { id: `${id}-${suffix}`, blur: Number(blur) * pxPerMapUnit(20), ...(kind === 'cast' ? { opacity: Number(opacity), blend: 'multiply' } : {}) }
}

function shadowPaint(x: QgisEffect, alpha: number): Record<string, unknown> {
  const d = Number(x.offset_distance)
  return {
    'fill-shadow-color': x.color,
    'fill-shadow-opacity': Number((Number(x.opacity) * alpha).toFixed(4)),
    'fill-shadow-blur': metresInterpolate(Number(x.blur_level), 1, 0),
    ...(d > 0 ? { 'fill-shadow-translate': metreOffsetTranslate(d, Number(x.offset_angle), 0) } : {}),
  }
}

function lineShadow(base: object, layout: unknown, paint: Record<string, unknown>, x: QgisEffect): LayerSpecification {
  return {
    ...base, type: 'line', layout,
    paint: {
      'line-color': x.color, 'line-width': paint['line-width'],
      'line-layer-opacity': Number(x.opacity),
      'line-translate': metreOffsetTranslate(Number(x.offset_distance), Number(x.offset_angle), 0), 'line-translate-anchor': 'map',
      'line-layer-blur': metresInterpolate(Number(x.blur_level), 1, 0), 'line-layer-blend': 'multiply',
    },
  } as unknown as LayerSpecification
}

/** Photos (`t` = width in map units) are drawn in whole pixels, rounded down, as QGIS does. */
function iconSize(z: number): Expr {
  const px = Number(pxPerMapUnit(z).toPrecision(6))
  const size = e('*', e('get', 's'), Number((px / ICON_RADIUS_PX).toPrecision(6)))
  const width = e('*', e('get', 't'), px)
  const upright = e('*', e('get', 'q'), px)
  return e(
    'case', e('has', 't'), e('*', size, e('/', e('max', 1, e('floor', width)), width)),
    e('has', 'q'), e('*', size, e('/', e('max', 1, e('floor', upright)), upright)), size,
  )
}

function iconLayer(base: object, opacity: number, shadow?: QgisEffect, order?: { asc: boolean }): LayerSpecification {
  const suffix = shadow ? '~' : ''
  const at = (z: number) => e('concat', SYMBOL_PREFIX, e('get', 'i'), `${suffix}/${z}`)
  return {
    ...base, type: 'symbol',
    layout: {
      'icon-image': e('step', e('zoom'), at(ICON_LODS[0]!), ...ICON_LODS.slice(1).flatMap((z) => [z, at(z)])),
      'icon-size': e('interpolate', e('exponential', 2), e('zoom'), ...[13, 14, 15, 16, 17, 18, 19, 20, 21].flatMap((z) => [z, iconSize(z)])),
      'icon-rotate': e('get', 'r'),
      'icon-rotation-alignment': 'map', 'icon-pitch-alignment': 'map',
      'icon-allow-overlap': true, 'icon-ignore-placement': true, 'icon-padding': 0, 'symbol-z-order': 'source',
      // Tiles keep the order of the export; the key (`o`, in steps) also sorts across tile edges.
      ...(order ? { 'symbol-sort-key': e('*', order.asc ? 1 : -1, e('coalesce', e('get', 'o'), -1)) } : {}),
    },
    paint: {
      ...(opacity < 1 ? { 'symbol-layer-opacity': Number(opacity.toFixed(4)) } : {}),
      ...(shadow ? { 'icon-translate': metreOffsetTranslate(Number(shadow.offset_distance), Number(shadow.offset_angle), 0), 'icon-translate-anchor': 'map' } : {}),
    },
  } as unknown as LayerSpecification
}

/**
 * `blur_radius` of a shapeburst, for ramps that start transparent (others would lose colour at the
 * edge). Above 17 px QGIS' filter has a standard deviation of 22 px, here radius / 3.
 */
function burstBlur(l: QgisSymbolLayer) {
  const px = Number(l.props.blur_radius ?? 0)
  if (l.class !== 'ShapeburstFill' || px === 0 || alphaOf(l.props.color!) > 0) return {}
  return { 'fill-layer-blur': px > 17 ? 66 : px, 'fill-layer-blur-mode': 'inside' }
}

/** Bands written by the export carry their colour (`c`, `a`); generated lines their width. */
function burstLayers(
  sourceLayer: string, rules: number[], all_: QgisRule[], slot: number, bucketFilter: Expr, zooms: object,
): LayerSpecification[] {
  const out: LayerSpecification[] = []
  for (const i of rules) {
    const l = all_[i]!.symbol.layers[slot]!
    const filter = all([bucketFilter, e('==', e('get', 'g'), i)]) as FilterSpecification
    const base = { source: SOURCE_ID, 'source-layer': sourceLayer, ...zooms, filter }
    if (l.class === 'HashLine') {
      out.push({
        ...base, type: 'line', layout: { 'line-cap': l.symbol!.layers[0]!.props.capstyle === 'square' ? 'square' : 'butt' }, paint: {
          'line-color': e('get', 'c'), 'line-opacity': e('get', 'a'),
          'line-width': e('interpolate', e('exponential', 2), e('zoom'), ...[13, 21].flatMap((z) => [z, e('*', e('get', 'w'), pxPerMapUnit(z))])),
        },
      } as unknown as LayerSpecification)
    } else if (l.class === 'GeometryGenerator') {
      const line = l.symbol!.layers[0]!
      const width = asNumber(constant(parseExpression(line.dd?.outlineWidth ?? line.props.line_width!), VARS) as Value) ?? 0
      out.push({
        ...base, type: 'line', paint: {
          'line-color': line.props.line_color, 'line-width': e('interpolate', e('exponential', 2), e('zoom'), ...[13, 21].flatMap((z) => [z, width * pxPerMapUnit(z)])),
        },
      } as unknown as LayerSpecification)
    } else {
      out.push({
        ...base, type: 'fill', paint: {
          'fill-color': e('get', 'c'), 'fill-opacity': e('get', 'a'), 'fill-antialias': false, ...burstBlur(l),
        },
      } as unknown as LayerSpecification)
    }
  }
  return out
}

let cached: Compiled | null = null
/** The style for the tiles that the export wrote. Labels are not part of it — see `style/labels.ts`. */
export const compileQgisStyle = (): Compiled => (cached ??= compileWith(DATA_FACTS))

export function compileWith(facts: DataFacts): Compiled {
  const c = new Compiler(facts)
  for (const [name, bucket] of QGIS_STYLE.order) {
    const t = templateByName.get(name)!
    if (t.renderer) c.template(t, bucket)
  }
  const absent = new Set(facts.empty)
  const gone = new Set(c.out.layers.filter((l) => 'source-layer' in l && absent.has(l['source-layer']!)).map((l) => l.id))
  c.out.layers = c.out.layers.filter((l) => !gone.has(l.id))
  for (const [name, ids] of c.out.byTemplate) c.out.byTemplate.set(name, ids.filter((id) => !gone.has(id)))
  return c.out
}
