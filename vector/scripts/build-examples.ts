/** Static site of the example pages → dist-examples/. The map has its own site (`build-preview.ts`). */
import { cp } from 'node:fs/promises'
import path from 'node:path'

import { $ } from 'bun'

const ROOT = path.resolve(import.meta.dir, '..')
const DIST = path.join(ROOT, 'dist-examples')

await $`bunx vite build --config vite.examples.config.ts`.cwd(ROOT).quiet()
await cp(path.join(ROOT, 'public/stamen'), path.join(DIST, 'stamen'), { recursive: true })
await Bun.write(path.join(DIST, '_redirects'), '/  /features.html  302\n')
await Bun.write(
  path.join(DIST, '_headers'),
  `/*
  X-Robots-Tag: noindex
/assets/*
  Cache-Control: public, max-age=31536000, immutable
`,
)

// The site is public: no local paths in it.
const grep = await $`grep -rlaF ${process.env.HOME ?? '/Users/'} ${DIST}`.nothrow().quiet()
if (grep.exitCode !== 1) throw new Error(`local paths in:\n${grep.stdout}${grep.stderr}`)
console.log((await $`du -sh ${DIST}`.text()).trim())
