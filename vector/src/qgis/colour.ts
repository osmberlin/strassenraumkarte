import { Color } from '@maplibre/maplibre-gl-style-spec'

/** QGIS colour notations → CSS: `r,g,b,a` (0–255), `#AARRGGBB`, Qt names with spaces. Null if it is none. */
export function cssColour(c: string): string | null {
  const s = c.trim()
  if (!s) return null
  const list = /^(\d+),(\d+),(\d+)(?:,(\d+))?(?:,.*)?$/.exec(s)
  if (list) return `rgba(${list[1]},${list[2]},${list[3]},${list[4] === undefined ? 1 : round(Number(list[4]) / 255)})`
  const argb = /^#([\da-f]{2})([\da-f]{6})$/i.exec(s)
  if (argb) {
    const n = Number.parseInt(argb[2]!, 16)
    return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${round(Number.parseInt(argb[1]!, 16) / 255)})`
  }
  const css = s.replace(/\s+/g, '').toLowerCase()
  return css === 'transparent' || Color.parse(css) ? css : null
}

const round = (x: number) => Math.round(x * 1000) / 1000

/** Alpha of a CSS colour written by `cssColour` / the extractor. */
export const alphaOf = (c: string): number => {
  if (c === 'transparent') return 0
  const m = /^rgba\([^)]*,([\d.]+)\)$/.exec(c)
  return m ? Number(m[1]) : 1
}
