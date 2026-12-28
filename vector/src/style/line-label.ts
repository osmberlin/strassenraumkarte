type Pt = [number, number]

const lengths = (line: Pt[]) => line.reduce<number[]>((s, p, i) => (i ? [...s, s[i - 1]! + Math.hypot(p[0] - line[i - 1]![0], p[1] - line[i - 1]![1])] : [0]), [])

function cut(line: Pt[], at: number[], from: number, to: number): Pt[] {
  const point = (d: number): Pt => {
    const i = Math.max(1, at.findIndex((x) => x >= d))
    const [a, b] = [line[i - 1]!, line[i]!]
    const t = (d - at[i - 1]!) / (at[i]! - at[i - 1]! || 1)
    return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]
  }
  return [point(from), ...line.filter((_, i) => at[i]! > from + 1e-6 && at[i]! < to - 1e-6), point(to)]
}

/** Sharpest bend (degrees) that the text would meet within `window`. */
function bend(line: Pt[], window: number): number {
  const at = lengths(line)
  const turns = line.slice(1, -1).map((p, i) => {
    const [a, b] = [line[i]!, line[i + 2]!]
    const d = Math.atan2(b[1] - p[1], b[0] - p[0]) - Math.atan2(p[1] - a[1], p[0] - a[0])
    return { at: at[i + 1]!, by: Math.abs(Math.atan2(Math.sin(d), Math.cos(d))) }
  })
  return Math.max(0, ...turns.map((t) => turns.reduce((s, u) => (u.at >= t.at && u.at - t.at <= window ? s + u.by : s), 0))) * (180 / Math.PI)
}

/**
 * QGIS draws a line label once, in the middle of the whole line. MapLibre only sees the piece of the
 * line in one tile, so the tiles get just the piece that carries the text (`need` long): its middle
 * is the anchor in every tile (`symbol-placement: line-center`). If the middle is too bent for the
 * text (more than `maxBend` degrees within `window`, about one letter), the piece
 * moves along the line to the nearest place that is not.
 */
export function labelPiece(points: Pt[], need: number, window: number, maxBend = 25): Pt[] {
  // a segment without length has no direction
  const line = points.filter((p, i) => !i || p[0] !== points[i - 1]![0] || p[1] !== points[i - 1]![1])
  const at = lengths(line)
  const total = at.at(-1)!
  if (total <= need) return line
  const middle = cut(line, at, (total - need) / 2, (total + need) / 2)
  for (let shift = 0; shift <= (total - need) / 2; shift += need / 20) {
    for (const s of shift ? [shift, -shift] : [0]) {
      const from = (total - need) / 2 + s
      const piece = cut(line, at, Math.max(0, from), Math.min(total, from + need))
      if (bend(piece, window) <= maxBend) return piece
    }
  }
  return middle
}

/** Length of a text in map units at a MapLibre zoom, a little generous. */
export const textLength = (text: string, fontPx: number, zoom: number) => text.length * 0.65 * fontPx * (78271.51696 / 2 ** zoom)
