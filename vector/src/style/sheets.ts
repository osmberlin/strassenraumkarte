/** Names of the image sheets, shared by the build (`scripts/build-sprite.ts`) and the app (`src/lib/images-on-demand.ts`). */

/** Prefix of the marker icons in the style (`symbols:<id>/<zoom>`). */
export const SYMBOL_PREFIX = 'symbols:'

/** Sheet of an image id: `symbols-17`, `patterns-17`, `patterns-all` (images without a zoom). */
export function sheetOf(id: string): string {
  return `${id.startsWith(SYMBOL_PREFIX) ? 'symbols' : 'patterns'}-${/\/(\d+)$/.exec(id)?.[1] ?? 'all'}`
}

export type SheetEntry = { x: number; y: number; width: number; height: number; pixelRatio: number; content?: [number, number, number, number] }
