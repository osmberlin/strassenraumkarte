/**
 * Evaluates a parsed QGIS expression for one feature — used by the tile export (marker
 * symbols are resolved per feature) and by tests as the reference for the MapLibre translation.
 */
import type { Ast } from './parse'

export type Value = string | number | boolean | null | Value[]
export type Env = {
  /** Attributes; a missing key is NULL. */
  props: Record<string, unknown>
  /** `@name` and `$name` variables. */
  vars: Record<string, Value>
}

const num = (v: Value): number | null => {
  if (v === null || Array.isArray(v)) return null
  if (typeof v === 'boolean') return v ? 1 : 0
  if (typeof v === 'number') return v
  const s = v.trim()
  return s !== '' && Number.isFinite(Number(s)) ? Number(s) : null
}
const text = (v: Value): string => (v === null ? '' : typeof v === 'boolean' ? (v ? '1' : '0') : String(v))
/** QGIS truth value: numbers ≠ 0, non-empty strings (numeric strings by value). */
const truth = (v: Value): boolean | null => {
  if (v === null) return null
  if (typeof v === 'boolean') return v
  if (Array.isArray(v)) return v.length > 0
  const n = num(v)
  return n !== null ? n !== 0 : v !== ''
}

const equal = (a: Value, b: Value): boolean => {
  if (typeof a === 'string' && typeof b === 'string') return a === b
  const x = num(a)
  const y = num(b)
  return x !== null && y !== null ? x === y : text(a) === text(b)
}

const less = (a: Value, b: Value): boolean => {
  const x = num(a)
  const y = num(b)
  return x !== null && y !== null ? x < y : text(a) < text(b)
}

const likeRe = (p: string, flags: string) =>
  new RegExp(`^${p.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/%/g, '[^]*').replace(/_/g, '[^]')}$`, flags)

/** Half away from zero, like C++ `std::round`. */
const roundHalfAway = (x: number) => Math.sign(x) * Math.round(Math.abs(x))

/** First output of `std::mt19937_64` seeded with the low 32 bits of `seed` (what QGIS uses). */
function mt19937(seed: number): bigint {
  const M = (1n << 64n) - 1n
  const s0 = BigInt.asUintN(32, BigInt(Math.trunc(seed)))
  let prev = s0
  let s1 = 0n
  let s156 = 0n
  for (let i = 1n; i <= 156n; i++) {
    prev = (6364136223846793005n * (prev ^ (prev >> 62n)) + i) & M
    if (i === 1n) s1 = prev
    if (i === 156n) s156 = prev
  }
  const x = (s0 & 0xffffffff80000000n) | (s1 & 0x7fffffffn)
  let y = s156 ^ (x >> 1n) ^ (x & 1n ? 0xb5026f5aa96619e9n : 0n)
  y ^= (y >> 29n) & 0x5555555555555555n
  y ^= (y << 17n) & 0x71d67fffeda60000n & M
  y ^= (y << 37n) & 0xfff7eee000000000n & M
  y ^= y >> 43n
  return y & M
}

export function evaluate(ast: Ast, env: Env): Value {
  const ev = (a: Ast) => evaluate(a, env)
  switch (ast.k) {
    case 'lit': return ast.v
    case 'field': return (env.props[ast.name] ?? null) as Value
    case 'var': {
      if (!(ast.name in env.vars)) throw new Error(`QGIS expression: unknown variable ${ast.name}`)
      return env.vars[ast.name]!
    }
    case 'un': {
      const v = ev(ast.a)
      if (ast.op === 'NOT') {
        const t = truth(v)
        return t === null ? null : !t
      }
      const n = num(v)
      return n === null ? null : -n
    }
    case 'case':
      for (const [c, v] of ast.whens) if (truth(ev(c))) return ev(v)
      return ast.else ? ev(ast.else) : null
    case 'in': {
      const a = ev(ast.a)
      if (a === null) return null
      const hit = ast.list.some((x) => equal(a, ev(x)))
      return ast.not ? !hit : hit
    }
    case 'bin': return binary(ast.op, ev(ast.a), () => ev(ast.b))
    case 'fn': return call(ast.name, ast.args, env)
  }
}

function binary(op: string, a: Value, right: () => Value): Value {
  if (op === 'AND' || op === 'OR') {
    const x = truth(a)
    const y = truth(right())
    if (op === 'AND') return x === false || y === false ? false : x === null || y === null ? null : true
    return x || y ? true : x === null || y === null ? null : false
  }
  const b = right()
  if (op === 'IS' || op === 'IS NOT') {
    const same = a === null || b === null ? a === b : equal(a, b)
    return op === 'IS' ? same : !same
  }
  if (a === null || b === null) return null
  switch (op) {
    case '=': return equal(a, b)
    case '!=': return !equal(a, b)
    case '<': return less(a, b)
    case '>': return less(b, a)
    case '<=': return !less(b, a)
    case '>=': return !less(a, b)
    case '~': return new RegExp(text(b)).test(text(a))
    case 'LIKE': return likeRe(text(b), '').test(text(a))
    case 'ILIKE': return likeRe(text(b), 'i').test(text(a))
    case '||': return text(a) + text(b)
  }
  const x = num(a)
  const y = num(b)
  if (op === '+' && (typeof a === 'string' && typeof b === 'string' || x === null || y === null)) return text(a) + text(b)
  if (x === null || y === null) return null
  switch (op) {
    case '+': return x + y
    case '-': return x - y
    case '*': return x * y
    case '/': return y === 0 ? null : x / y
    case '%': return y === 0 ? null : x % y
    case '^': return x ** y
  }
  throw new Error(`QGIS expression: operator ${op}`)
}

function call(name: string, args: Ast[], env: Env): Value {
  const ev = (i: number) => (args[i] ? evaluate(args[i]!, env) : null)
  const list = (v: Value): Value[] => (Array.isArray(v) ? v : [])
  switch (name) {
    case 'if': return truth(ev(0)) ? ev(1) : ev(2)
    case 'coalesce':
      for (let i = 0; i < args.length; i++) {
        const v = ev(i)
        if (v !== null) return v
      }
      return null
    case 'concat': return args.map((_, i) => text(ev(i))).join('')
    case 'array': return args.map((_, i) => ev(i))
    case 'array_foreach':
      return list(ev(0)).map((el) => evaluate(args[1]!, { ...env, vars: { ...env.vars, '@element': el } }))
    case 'with_variable': return evaluate(args[2]!, { ...env, vars: { ...env.vars, [`@${text(ev(0))}`]: ev(1) } })
    case 'min':
    case 'max': {
      const ns = args.map((_, i) => num(ev(i))).filter((n) => n !== null)
      return ns.length ? Math[name](...ns) : null
    }
    case 'pi': return Math.PI
  }
  // Everything else is NULL as soon as one argument is NULL.
  const v = args.map((_, i) => ev(i))
  if (v.some((x) => x === null)) return null
  const n = (i: number) => num(v[i]!)
  const math = (f: (...x: number[]) => number) => {
    const xs = v.map(num)
    if (xs.some((x) => x === null)) return null
    const r = f(...(xs as number[]))
    return Number.isFinite(r) ? r : null
  }
  switch (name) {
    case 'to_real': return n(0)
    case 'to_int': { const x = n(0); return x === null ? null : roundHalfAway(x) }
    case 'to_string':
    case 'tostring': return text(v[0]!)
    case 'round': return math((x, d = 0) => roundHalfAway(x * 10 ** d) / 10 ** d)
    case 'sqrt': return math(Math.sqrt)
    case 'exp': return math(Math.exp)
    case 'sin': return math(Math.sin)
    case 'cos': return math(Math.cos)
    case 'abs': return math(Math.abs)
    case 'radians': return math((x) => (x * Math.PI) / 180)
    case 'log10': return math(Math.log10)
    case 'log': return math((b, x) => Math.log(x) / Math.log(b))
    case 'clamp': return math((lo, x, hi) => Math.min(Math.max(x, lo), hi))
    case 'lpad': return text(v[0]!).padStart(n(1) ?? 0, text(v[2]!)).slice(0, n(1) ?? 0)
    case 'color_rgb': return math((r) => r) === null ? null : `rgb(${[0, 1, 2].map((i) => Math.trunc(n(i) ?? 0)).join(',')})`
    case 'string_to_array': return v[0] === '' ? [] : text(v[0]!).split(v[1] === undefined ? ',' : text(v[1]!))
    case 'array_to_string': return list(v[0]!).map(text).join(v[1] === undefined ? ',' : text(v[1]!))
    case 'array_length': return list(v[0]!).length
    case 'array_get': return list(v[0]!).at(n(1) ?? 0) ?? null
    case 'array_sum': return list(v[0]!).reduce<number>((s, x) => s + (num(x) ?? 0), 0)
    case 'regexp_match': { const at = text(v[0]!).search(new RegExp(text(v[1]!))); return at + 1 }
    case 'rand': return math((lo, hi, seed = 0) => lo + Number(mt19937(seed) % BigInt(hi - lo + 1)))
    case 'randf': return math((lo, hi, seed = 0) => lo + ((hi - lo) * Number(mt19937(seed))) / 18446744073709551615)
  }
  throw new Error(`QGIS expression: function ${name}()`)
}

export const asNumber = num
export const asText = text
export const isTrue = (v: Value) => truth(v) === true
