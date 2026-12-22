/**
 * QGIS expression → MapLibre expression.
 *
 * QGIS follows SQL's three-valued logic: a comparison with NULL is neither true nor false.
 * MapLibre has no such value, so conditions are translated twice — "is it true" and "is it
 * false" — and values come with a separate "is it non-NULL" test.
 */
import type { ExpressionSpecification } from '@maplibre/maplibre-gl-style-spec'

import { evaluate, type Value } from './evaluate'
import { fieldsOf, type Ast } from './parse'
import { cssColour } from './colour'

export type Expr = ExpressionSpecification | string | number | boolean
export type Vars = Record<string, Value>

const e = (...x: unknown[]) => x as unknown as ExpressionSpecification

export const all = (parts: Expr[]): Expr => {
  const flat = parts.flatMap((p) => (Array.isArray(p) && p[0] === 'all' ? (p.slice(1) as Expr[]) : [p])).filter((p) => p !== true)
  if (flat.includes(false)) return false
  const uniq = [...new Map(flat.map((p) => [JSON.stringify(p), p])).values()]
  return uniq.length === 0 ? true : uniq.length === 1 ? uniq[0]! : e('all', ...uniq)
}
export const any = (parts: Expr[]): Expr => {
  const flat = parts.flatMap((p) => (Array.isArray(p) && p[0] === 'any' ? (p.slice(1) as Expr[]) : [p])).filter((p) => p !== false)
  if (flat.includes(true)) return true
  const uniq = [...new Map(flat.map((p) => [JSON.stringify(p), p])).values()]
  return uniq.length === 0 ? false : uniq.length === 1 ? uniq[0]! : e('any', ...uniq)
}
export const not = (x: Expr): Expr => (typeof x === 'boolean' ? !x : e('!', x))

/** Tile attribute that carries a QGIS geometry variable. */
export const GEOMETRY_ATTRIBUTES: Record<string, string> = { $area: '_area', $length: '_length' }

const hasVars = (a: Ast, vars: Vars) => {
  let ok = true
  const walk = (x: Ast): void => {
    if (x.k === 'var' && !(x.name in vars)) ok = false
    else if (x.k === 'un') walk(x.a)
    else if (x.k === 'bin') { walk(x.a); walk(x.b) }
    else if (x.k === 'in') { walk(x.a); x.list.forEach(walk) }
    else if (x.k === 'case') { x.whens.forEach(([c, v]) => { walk(c); walk(v) }); if (x.else) walk(x.else) }
    else if (x.k === 'fn' && x.name !== 'array_foreach' && x.name !== 'with_variable') x.args.forEach(walk)
  }
  walk(a)
  return ok
}

/** Constant value when the expression reads no attribute, else undefined. */
export function constant(a: Ast, vars: Vars): Value | undefined {
  if (fieldsOf(a).size > 0 || !hasVars(a, vars)) return undefined
  return evaluate(a, { props: {}, vars })
}

const attribute = (a: Ast): string | null =>
  a.k === 'field' ? a.name : a.k === 'var' ? (GEOMETRY_ATTRIBUTES[a.name] ?? null) : null

export function nonNull(a: Ast, vars: Vars): Expr {
  const c = constant(a, vars)
  if (c !== undefined) return c !== null
  const attr = attribute(a)
  if (attr) return e('has', attr)
  switch (a.k) {
    case 'un': return nonNull(a.a, vars)
    case 'bin':
      if (a.op === 'IS' || a.op === 'IS NOT') return true
      return all([nonNull(a.a, vars), nonNull(a.b, vars)])
    case 'in': return nonNull(a.a, vars)
    case 'case': {
      const values = [...a.whens.map(([, v]) => nonNull(v, vars)), a.else ? nonNull(a.else, vars) : false]
      if (values.every((v) => v === true)) return true
      return caseOf(a.whens.map(([w], i) => [isTrue(w, vars), values[i]!]), values.at(-1)!)
    }
    case 'fn':
      if (a.name === 'if') return caseOf([[isTrue(a.args[0]!, vars), nonNull(a.args[1]!, vars)]], nonNull(a.args[2]!, vars))
      if (a.name === 'coalesce' || a.name === 'max' || a.name === 'min') return any(a.args.map((x) => nonNull(x, vars)))
      if (a.name === 'concat') return true
      return all(a.args.map((x) => nonNull(x, vars)))
  }
  return true
}

const caseOf = (whens: [Expr, Expr][], other: Expr): Expr => {
  const kept: [Expr, Expr][] = []
  let rest = other
  for (const [c, v] of whens) {
    if (c === false) continue
    if (c === true) { rest = v; break }
    kept.push([c, v])
  }
  const same = JSON.stringify(rest)
  while (kept.length && JSON.stringify(kept.at(-1)![1]) === same) kept.pop()
  return kept.length ? e('case', ...kept.flat(), rest) : rest
}
export { caseOf }

/** Regular expression as substring tests: `a|b`, `^a`, plain text — all the style uses. */
function matches(subject: Expr, re: string): Expr {
  return any(
    re.split('|').map((alt) => {
      const plain = alt.replace(/^\^/, '')
      if (/[.*+?()[\]\\$^]/.test(plain)) throw new Error(`Regular expression not supported in MapLibre: ${re}`)
      return alt.startsWith('^') ? e('==', e('index-of', plain, subject), 0) : e('in', plain, subject)
    }),
  )
}

const stringOf = (a: Ast, vars: Vars): Expr => {
  const attr = attribute(a)
  // `to-string` of a missing attribute is '' — no evaluation error.
  return attr ? e('to-string', e('get', attr)) : value(a, 'string', vars)
}

function compare(op: string, a: Ast, b: Ast, vars: Vars): Expr {
  const lit = b.k === 'lit' ? b.v : constant(b, vars)
  const numeric = op !== '=' && op !== '!=' ? true : typeof lit === 'number' || (a.k !== 'field' && typeof lit !== 'string')
  const mlOp = op === '=' ? '==' : op
  return numeric
    ? e(mlOp, value(a, 'number', vars), value(b, 'number', vars))
    : e(mlOp, a.k === 'field' ? e('get', a.name) : value(a, 'string', vars), value(b, 'string', vars))
}

const FLIP: Record<string, string> = { '=': '!=', '!=': '=', '<': '>=', '>=': '<', '>': '<=', '<=': '>' }

function condition(a: Ast, want: boolean, vars: Vars): Expr {
  const c = constant(a, vars)
  if (c !== undefined) {
    const t = evaluate({ k: 'case', whens: [[a, { k: 'lit', v: true }]], else: { k: 'lit', v: false } }, { props: {}, vars })
    return want ? t === true : c !== null && t === false
  }
  const guard = (x: Expr, ...asts: Ast[]) => all([...asts.map((y) => nonNull(y, vars)), x])
  switch (a.k) {
    case 'un': if (a.op === 'NOT') return condition(a.a, !want, vars); break
    case 'in': {
      const wantIn = want !== a.not
      const lits = a.list.map((x) => constant(x, vars))
      if (lits.some((x) => x === undefined)) throw new Error('IN with a non-constant list')
      const attr = attribute(a.a)
      const numeric = lits.every((x) => typeof x === 'number')
      const subject = attr && !numeric ? e('get', attr) : value(a.a, numeric ? 'number' : 'string', vars)
      const hit = lits.length === 1 ? e('==', subject, lits[0]) : e('in', subject, e('literal', lits))
      return wantIn ? (attr && !numeric ? hit : guard(hit, a.a)) : guard(not(hit), a.a)
    }
    case 'bin':
      switch (a.op) {
        case 'AND': { const p = [condition(a.a, want, vars), condition(a.b, want, vars)]; return want ? all(p) : any(p) }
        case 'OR': { const p = [condition(a.a, want, vars), condition(a.b, want, vars)]; return want ? any(p) : all(p) }
        case 'IS':
        case 'IS NOT': {
          const yes = (a.op === 'IS') === want
          if (a.b.k === 'lit' && a.b.v === null) return yes ? not(nonNull(a.a, vars)) : nonNull(a.a, vars)
          const same = guard(compare('=', a.a, a.b, vars), a.a)
          return yes ? same : not(same)
        }
        case '~':
        case 'LIKE': {
          const pattern = String(constant(a.b, vars))
          const re = a.op === '~' ? pattern : likeAsRegex(pattern)
          const hit = matches(stringOf(a.a, vars), re)
          return want ? guard(hit, a.a) : guard(not(hit), a.a)
        }
        case '=': case '!=': case '<': case '>': case '<=': case '>=': {
          const op = want ? a.op : FLIP[a.op]!
          const test = compare(op, a.a, a.b, vars)
          // `get == literal` is already false for a missing attribute.
          return op === '=' && a.a.k === 'field' && a.b.k === 'lit' && typeof a.b.v === 'string' ? test : guard(test, a.a, a.b)
        }
      }
      break
    case 'case': return caseOf(a.whens.map(([w, v]) => [isTrue(w, vars), condition(v, want, vars)]), a.else ? condition(a.else, want, vars) : false)
    case 'fn':
      if (a.name === 'if') return caseOf([[isTrue(a.args[0]!, vars), condition(a.args[1]!, want, vars)]], condition(a.args[2]!, want, vars))
      if (a.name === 'regexp_match') {
        const hit = matches(stringOf(a.args[0]!, vars), String(constant(a.args[1]!, vars)))
        return guard(want ? hit : not(hit), a.args[0]!)
      }
  }
  // Truth value of an attribute or a number: non-NULL, not 0, not ''.
  const attr = attribute(a)
  const zero = attr
    ? any([e('==', e('to-number', e('get', attr), 1), 0), e('==', e('get', attr), '')])
    : e('==', value(a, 'number', vars), 0)
  return guard(want ? not(zero) : zero, a)
}

function likeAsRegex(p: string): string {
  const open = p.startsWith('%') ? '' : '^'
  if (!p.endsWith('%') || /[%_]/.test(p.slice(p.startsWith('%') ? 1 : 0, -1))) throw new Error(`LIKE pattern not supported: ${p}`)
  return open + p.slice(p.startsWith('%') ? 1 : 0, -1)
}

export const isTrue = (a: Ast, vars: Vars) => condition(a, true, vars)
export const isFalse = (a: Ast, vars: Vars) => condition(a, false, vars)

const ARITHMETIC = new Set(['+', '-', '*', '/', '%', '^'])

/** Value of a non-NULL expression (guard with `nonNull`). */
export function value(a: Ast, want: 'number' | 'string' | 'colour', vars: Vars): Expr {
  const c = constant(a, vars)
  if (c !== undefined) {
    if (want === 'colour') return cssColour(String(c)) ?? 'rgba(0,0,0,0)'
    if (want === 'string') return c === null ? '' : String(c)
    const n = Number(c)
    return Number.isFinite(n) ? round(n) : 0
  }
  const attr = attribute(a)
  if (attr) {
    if (want === 'number') return e('to-number', e('get', attr), 0)
    if (want === 'colour') return e('to-color', e('get', attr), 'rgba(0,0,0,0)')
    return e('to-string', e('get', attr))
  }
  const of = (x: Ast, w = want) => value(x, w, vars)
  switch (a.k) {
    case 'un': if (a.op === '-') return e('-', of(a.a)); break
    case 'bin':
      if (a.op === '||' || (a.op === '+' && want === 'string')) return e('concat', of(a.a, 'string'), of(a.b, 'string'))
      if (ARITHMETIC.has(a.op)) return arithmetic(a.op, of(a.a, 'number'), of(a.b, 'number'))
      break
    case 'case': return caseOf(a.whens.map(([w, v]) => [isTrue(w, vars), of(v)]), a.else ? of(a.else) : want === 'number' ? 0 : want === 'colour' ? 'rgba(0,0,0,0)' : '')
    case 'fn':
      switch (a.name) {
        case 'if': return caseOf([[isTrue(a.args[0]!, vars), of(a.args[1]!)]], of(a.args[2]!))
        case 'coalesce': return caseOf(a.args.slice(0, -1).map((x) => [nonNull(x, vars), of(x)]), of(a.args.at(-1)!))
        case 'concat': return e('concat', ...a.args.map((x) => of(x, 'string')))
        case 'to_real': case 'to_int': return of(a.args[0]!, 'number')
        case 'to_string': case 'tostring': return of(a.args[0]!, 'string')
        case 'min': case 'max': return e(a.name, ...a.args.map((x) => of(x, 'number')))
        case 'sqrt': case 'abs': case 'log10': return e(a.name, of(a.args[0]!, 'number'))
        case 'clamp': return e('max', of(a.args[0]!, 'number'), e('min', of(a.args[1]!, 'number'), of(a.args[2]!, 'number')))
        case 'color_rgb': return e('rgb', ...a.args.map((x) => of(x, 'number')))
      }
  }
  throw new Error(`No MapLibre translation: ${JSON.stringify(a).slice(0, 200)}`)
}

const round = (x: number) => Number(x.toPrecision(7))

function arithmetic(op: string, a: Expr, b: Expr): Expr {
  if (typeof a === 'number' && typeof b === 'number') {
    return round(op === '+' ? a + b : op === '-' ? a - b : op === '*' ? a * b : op === '/' ? a / b : op === '%' ? a % b : a ** b)
  }
  if (op === '*' && (a === 1 || b === 1)) return a === 1 ? b : a
  return e(op, a, b)
}

export const times = (x: Expr, k: number): Expr => {
  if (typeof x === 'number') return round(x * k)
  // Constant factors go to the leaves: smaller and cheaper than a product around a `case`.
  if (Array.isArray(x) && x[0] === 'case') return e('case', ...(x.slice(1) as Expr[]).map((y, i, l) => (i % 2 === 1 || i === l.length - 1 ? times(y, k) : y)))
  if (Array.isArray(x) && x[0] === '*' && typeof x[1] === 'number') return e('*', round((x[1] as number) * k), ...(x as unknown[]).slice(2))
  return k === 1 ? x : e('*', round(k), x)
}
