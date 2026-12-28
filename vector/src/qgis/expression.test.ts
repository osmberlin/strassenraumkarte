/** QGIS expressions: evaluated in the export, translated for the style. */
import { describe, expect, test } from 'bun:test'
import { createExpression } from '@maplibre/maplibre-gl-style-spec'

import { evaluate, type Env } from './evaluate'
import { fieldsOf, parseExpression } from './parse'
import { value } from './translate'

const env = (attrs: Record<string, unknown>, vars: Record<string, unknown> = {}) => ({ props: attrs, vars }) as unknown as Env
const run = (src: string, attrs = {}) => evaluate(parseExpression(src), env(attrs))

describe('evaluate', () => {
  test('precedence, functions and concatenation', () => {
    expect(run('1 + 2 * 3')).toBe(7)
    expect(run(`'a' || lpad(to_string(7), 2, '0')`)).toBe('a07')
    expect(run('clamp(0, 120, 67)')).toBe(67)
  })

  test('NULL as in QGIS', () => {
    expect(run('"a" + 1', { a: null })).toBeNull()
    expect(run('"a" IS NULL', { a: null })).toBe(true)
    expect(run('coalesce("a", 5)', { a: null })).toBe(5)
  })

  test('rand with a seed is stable', () => {
    const picks = [1, 2, 3, 4].map((id) => run('rand(1, 19, "osm_id" + 1)', { osm_id: id }) as number)
    expect(picks).toEqual([1, 2, 3, 4].map((id) => run('rand(1, 19, "osm_id" + 1)', { osm_id: id }) as number))
    for (const p of picks) expect(p >= 1 && p <= 19).toBe(true)
  })

  test('fieldsOf lists the columns to export', () => {
    expect([...fieldsOf(parseExpression(`if("a" = 'x', "b", $area)`))].sort()).toEqual(['$area', 'a', 'b'])
  })
})

describe('translate', () => {
  test('gives the same result in MapLibre', () => {
    const src = `if("class" = 'primary', "width" * 2, coalesce("width", 3))`
    const compiled = createExpression(value(parseExpression(src), 'number', {}), 'test')
    if (compiled.result !== 'success') throw new Error(JSON.stringify(compiled.value))
    for (const attrs of [{ class: 'primary', width: 4 }, { class: 'other', width: 4 }, { class: 'other' }]) {
      const got = compiled.value.evaluate({ zoom: 17 }, { type: 2, properties: attrs } as never)
      expect(got).toBe(run(src, { width: null, ...attrs }) as number)
    }
  })
})
