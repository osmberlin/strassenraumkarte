/**
 * Parser for the QGIS expression language, as far as `style/strassenraumkarte.qgz` uses it
 * (data-defined properties, rule filters, and the SQL subset filters of its layers).
 */

export type Ast =
  | { k: 'lit'; v: string | number | boolean | null }
  | { k: 'field'; name: string }
  | { k: 'var'; name: string }
  | { k: 'un'; op: 'NOT' | '-'; a: Ast }
  | { k: 'bin'; op: BinOp; a: Ast; b: Ast }
  | { k: 'in'; not: boolean; a: Ast; list: Ast[] }
  | { k: 'case'; whens: [Ast, Ast][]; else: Ast | null }
  | { k: 'fn'; name: string; args: Ast[] }

export type BinOp =
  | 'OR' | 'AND' | '=' | '!=' | '<' | '>' | '<=' | '>=' | '~' | 'LIKE' | 'ILIKE'
  | 'IS' | 'IS NOT' | '+' | '-' | '*' | '/' | '%' | '^' | '||'

type Token = { t: 'num' | 'str' | 'field' | 'var' | 'id' | 'op'; v: string }

const TOKEN =
  /\s+|--[^\n]*(?:\n|$)|(\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+)|'((?:[^'\\]|''|\\.)*)'|"((?:[^"]|"")*)"|(@\w+|\$\w+)|([A-Za-z_]\w*)|(<>|!=|<=|>=|\|\||[-+*/%^=<>~(),])/gy

function tokenize(src: string): Token[] {
  const out: Token[] = []
  TOKEN.lastIndex = 0
  while (TOKEN.lastIndex < src.length) {
    const at = TOKEN.lastIndex
    const m = TOKEN.exec(src)
    if (!m) throw new Error(`QGIS expression: unexpected "${src.slice(at, at + 20)}" in ${src}`)
    if (m[1] !== undefined) out.push({ t: 'num', v: m[1] })
    else if (m[2] !== undefined)
      out.push({ t: 'str', v: m[2].replace(/''/g, "'").replace(/\\(.)/g, (_, c: string) => (c === 'n' ? '\n' : c)) })
    else if (m[3] !== undefined) out.push({ t: 'field', v: m[3].replace(/""/g, '"') })
    else if (m[4] !== undefined) out.push({ t: 'var', v: m[4] })
    else if (m[5] !== undefined) out.push({ t: 'id', v: m[5] })
    else if (m[6] !== undefined) out.push({ t: 'op', v: m[6] })
  }
  return out
}

/** Binary operators by precedence, loosest first (QGIS grammar). */
const LEVELS: string[][] = [
  ['OR'],
  ['AND'],
  ['=', '!=', '<>', '<', '>', '<=', '>=', '~', 'LIKE', 'ILIKE', 'IS', 'IN', 'NOT'],
  ['+', '-', '||'],
  ['*', '/', '%'],
  ['^'],
]

const cache = new Map<string, Ast>()

export function parseExpression(src: string): Ast {
  const hit = cache.get(src)
  if (hit) return hit
  const tokens = tokenize(src)
  let i = 0
  const word = (o = 0) => {
    const t = tokens[i + o]
    return t && (t.t === 'id' || t.t === 'op') ? t.v.toUpperCase() : undefined
  }
  const eat = (v: string) => {
    if (word() !== v) return false
    i++
    return true
  }
  const need = (v: string) => {
    if (!eat(v)) throw new Error(`QGIS expression: expected ${v} at token ${i} in ${src}`)
  }

  const binary = (level: number): Ast => {
    if (level === LEVELS.length) return unary()
    // NOT binds between AND and the comparisons.
    if (level === 2 && word() === 'NOT') {
      i++
      return { k: 'un', op: 'NOT', a: binary(2) }
    }
    let a = binary(level + 1)
    for (;;) {
      const op = word()
      if (!op || tokens[i]!.t === 'str' || !LEVELS[level]!.includes(op)) return a
      i++
      if (op === 'IN') a = { k: 'in', not: false, a, list: argList() }
      else if (op === 'NOT') {
        if (eat('IN')) a = { k: 'in', not: true, a, list: argList() }
        else if (eat('LIKE')) a = { k: 'un', op: 'NOT', a: { k: 'bin', op: 'LIKE', a, b: binary(level + 1) } }
        else throw new Error(`QGIS expression: NOT in ${src}`)
      } else if (op === 'IS') {
        const isNot = eat('NOT')
        a = { k: 'bin', op: isNot ? 'IS NOT' : 'IS', a, b: binary(level + 1) }
      } else a = { k: 'bin', op: (op === '<>' ? '!=' : op) as BinOp, a, b: binary(level + 1) }
    }
  }

  const argList = (): Ast[] => {
    need('(')
    const args: Ast[] = []
    if (eat(')')) return args
    do args.push(binary(0))
    while (eat(','))
    need(')')
    return args
  }

  const unary = (): Ast => {
    if (eat('-')) {
      const a = unary()
      return a.k === 'lit' && typeof a.v === 'number' ? { k: 'lit', v: -a.v } : { k: 'un', op: '-', a }
    }
    if (eat('+')) return unary()
    if (eat('(')) {
      const a = binary(0)
      need(')')
      return a
    }
    const t = tokens[i++]
    if (!t) throw new Error(`QGIS expression: unexpected end of ${src}`)
    if (t.t === 'num') return { k: 'lit', v: Number(t.v) }
    if (t.t === 'str') return { k: 'lit', v: t.v }
    if (t.t === 'field') return { k: 'field', name: t.v }
    if (t.t === 'var') return { k: 'var', name: t.v }
    const id = t.v.toUpperCase()
    if (id === 'NULL') return { k: 'lit', v: null }
    if (id === 'TRUE' || id === 'FALSE') return { k: 'lit', v: id === 'TRUE' }
    if (id === 'CASE') {
      const whens: [Ast, Ast][] = []
      let other: Ast | null = null
      while (eat('WHEN')) {
        const c = binary(0)
        need('THEN')
        whens.push([c, binary(0)])
      }
      if (eat('ELSE')) other = binary(0)
      need('END')
      return { k: 'case', whens, else: other }
    }
    if (word() === '(') return { k: 'fn', name: t.v.toLowerCase(), args: argList() }
    return { k: 'field', name: t.v }
  }

  const ast = binary(0)
  if (i < tokens.length) throw new Error(`QGIS expression: trailing "${tokens[i]!.v}" in ${src}`)
  cache.set(src, ast)
  return ast
}

/** Every attribute the expression reads (`$area`, `$length`, `$x`, `$y` included). */
export function fieldsOf(ast: Ast, out = new Set<string>()): Set<string> {
  switch (ast.k) {
    case 'field': out.add(ast.name); break
    case 'var': if (ast.name.startsWith('$')) out.add(ast.name); break
    case 'un': fieldsOf(ast.a, out); break
    case 'bin': fieldsOf(ast.a, out); fieldsOf(ast.b, out); break
    case 'in': fieldsOf(ast.a, out); for (const x of ast.list) fieldsOf(x, out); break
    case 'case':
      for (const [c, v] of ast.whens) { fieldsOf(c, out); fieldsOf(v, out) }
      if (ast.else) fieldsOf(ast.else, out)
      break
    case 'fn': for (const x of ast.args) fieldsOf(x, out); break
  }
  return out
}

export function usesVar(ast: Ast, name: string): boolean {
  switch (ast.k) {
    case 'var': return ast.name === name
    case 'un': return usesVar(ast.a, name)
    case 'bin': return usesVar(ast.a, name) || usesVar(ast.b, name)
    case 'in': return usesVar(ast.a, name) || ast.list.some((x) => usesVar(x, name))
    case 'case':
      return ast.whens.some(([c, v]) => usesVar(c, name) || usesVar(v, name)) || (ast.else ? usesVar(ast.else, name) : false)
    case 'fn': return ast.args.some((x) => usesVar(x, name))
    default: return false
  }
}
