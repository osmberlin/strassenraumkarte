/** Types of `style-compiler/qgis-style.json` (written by `extract_qgis_style.py`). */
import data from '../../style-compiler/qgis-style.json'

export type Bucket = 'lm2' | 'lm1' | 'l0' | 'l1' | 'l2' | 'l3p'
export type Dd = Record<string, string>
export type QgisEffect = { type: string } & Record<string, string>
export type QgisSymbolLayer = {
  class: string
  pass: number
  props: Record<string, string>
  dd?: Dd
  effects?: QgisEffect[]
  symbol?: QgisSymbol
}
export type QgisSymbol = {
  type: 'fill' | 'line' | 'marker'
  alpha: number
  dd?: Dd
  layers: QgisSymbolLayer[]
}
export type QgisRule = {
  label: string
  /** Rule-based renderer. */
  filter?: string
  else?: boolean
  /** Categorised renderer: value of `renderer.attr` ('' = all other values). */
  value?: string
  minDetailScale?: number
  maxDetailScale?: number
  symbol: QgisSymbol
}
export type QgisTemplate = {
  name: string
  table: string
  filter: string
  minDetailScale?: number
  maxDetailScale?: number
  opacity: number
  blend: number
  buckets: Bucket[]
  renderer?: {
    symbolLevels: boolean
    attr?: string
    orderBy: { expr: string; asc: boolean; nullsFirst: boolean }[]
    effects?: QgisEffect[]
    rules: QgisRule[]
  }
  labels?: unknown[]
}
export type QgisStyle = { templates: QgisTemplate[]; order: [string, Bucket | null][] }

export const QGIS_STYLE = data as unknown as QgisStyle
export const templateByName = new Map(QGIS_STYLE.templates.map((t) => [t.name, t]))

/** `street parking (> z17)` → `street-parking-gt-z17` */
export const slug = (name: string) =>
  name.replace(/<=/g, 'le').replace(/>/g, 'gt').replace(/[^\w]+/g, '-').replace(/^-|-$/g, '').toLowerCase()
