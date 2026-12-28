/**
 * Marker icons and fill patterns, one sheet per kind and zoom (`scripts/build-sprite.ts`).
 * They are loaded when the first tile asks for them: all sheets together have several MB,
 * one zoom needs only a part, and as `sprite` of the style they would hold back the whole map.
 */
import type { Map as MaplibreMap, StyleImage } from 'maplibre-gl'

import { sheetOf, type SheetEntry } from '../style/sheets'

async function fetchSheet(url: string) {
  const get = async (ending: string) => {
    const response = await fetch(url + ending)
    if (!response.ok) throw new Error(`${response.status} ${url}${ending}`)
    return response
  }
  const [entries, bitmap] = await Promise.all([
    get('.json').then((r) => r.json() as Promise<Record<string, SheetEntry>>),
    get('.webp').then((r) => r.blob()).then((blob) => createImageBitmap(blob)),
  ])
  return { entries, bitmap }
}

export function loadImagesOnDemand(map: MaplibreMap) {
  const sheets = new Map<string, Promise<void>>()

  const load = async (sheet: string) => {
    const url = `/sprites/${sheet}${sheet.startsWith('patterns') && map.getPixelRatio() > 1 ? '@2x' : ''}`
    const { entries, bitmap } = await fetchSheet(url).catch(() => fetchSheet(url))
    const canvas = document.createElement('canvas')
    canvas.width = bitmap.width
    canvas.height = bitmap.height
    const context = canvas.getContext('2d', { willReadFrequently: true })!
    context.drawImage(bitmap, 0, 0)
    bitmap.close()
    // Not `map.addImage`: it lays out again every tile that is waiting for the image.
    const { imageManager } = map.style
    for (const [id, { x, y, width, height, pixelRatio, content }] of Object.entries(entries)) {
      if (imageManager.images[id]) continue
      const image = { data: null, pixelRatio, sdf: false, version: 0, content, spriteData: { width, height, x, y, context } }
      imageManager.addImage(id, image as unknown as StyleImage)
    }
  }

  map.setMissingStyleImageResolver((id) => {
    if (!id) return Promise.resolve()
    const sheet = sheetOf(id)
    let loading = sheets.get(sheet)
    if (!loading) {
      loading = load(sheet)
      sheets.set(sheet, loading)
      loading.catch(() => sheets.delete(sheet))
    }
    return loading
  })
}
