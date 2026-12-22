/**
 * Vector source + sprite URLs for the MapLibre style.
 *
 * Sprites come from `scripts/build-sprite.ts` (`bun run sprite`).
 * No glyph URL: MapLibre then draws the glyphs itself from the web fonts in `src/fonts.css`.
 */
import type {
  SpriteSpecification,
  VectorSourceSpecification,
} from '@maplibre/maplibre-gl-style-spec'

import {
  SOURCE_ID,
  SOURCE_MAXZOOM,
  SOURCE_MINZOOM,
} from '../../layers'

export { SOURCE_ID, SOURCE_MAXZOOM, SOURCE_MINZOOM }

/** Public URL path for the joined PMTiles archive (Vite `public/`). */
export const PMTILES_PATH = '/tiles/strassenraumkarte.pmtiles'

/** Sprite base path (no extension). MapLibre 6 requires an absolute URL at runtime. */
export const SPRITE_PATH = '/sprites/strassenraumkarte'

/** Prefix of the marker icons in the style (`symbols:<id>/<zoom>`). */
export const SYMBOL_SPRITE_ID = 'symbols'

/** Marker icon sheet, built from the export (`bun run sprite`). */
export const SYMBOL_SPRITE_PATH = '/sprites/strassenraumkarte-symbols'

/** Resolve sprite to an absolute URL (MapLibre 6 rejects root-relative sprite). */
export function absoluteSpriteUrl(origin = 'http://127.0.0.1:5177', spritePath = SPRITE_PATH): string {
  if (spritePath.startsWith('http://') || spritePath.startsWith('https://')) return spritePath
  return `${origin.replace(/\/$/, '')}${spritePath}`
}

/** Style `sprite`: textures/patterns (default, unprefixed ids) + marker icons (`symbols:`). */
export function spriteSources(origin?: string): SpriteSpecification {
  return [
    { id: 'default', url: absoluteSpriteUrl(origin) },
    { id: SYMBOL_SPRITE_ID, url: absoluteSpriteUrl(origin, SYMBOL_SPRITE_PATH) },
  ]
}

export type SourceUrlOptions = {
  /** Absolute `pmtiles://…` URL from `pmtilesSourceUrl()`, or a TileJSON/pmtiles href. */
  url: string
}

/** MapLibre vector source matching tippecanoe archive zooms (overzoom via map maxZoom). */
export function vectorSourceSpec({ url }: SourceUrlOptions): VectorSourceSpecification {
  return {
    type: 'vector',
    url,
    minzoom: SOURCE_MINZOOM,
    maxzoom: SOURCE_MAXZOOM,
  }
}
