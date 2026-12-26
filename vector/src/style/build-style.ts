/**
 * Style builder — emits a MapLibre StyleSpecification for the vector channel.
 */
import type {
  LayerSpecification,
  StyleSpecification,
} from '@maplibre/maplibre-gl-style-spec'

import { MAP_MAX_ZOOM, MAP_MIN_ZOOM } from '../../layers'
import { qgisLayerSpecs } from './qgis'
import { SOURCE_ID, vectorSourceSpec, type SourceUrlOptions } from './source'

export type BuildStyleOptions = SourceUrlOptions & {
  name?: string
  backgroundColor?: string
}

const BACKGROUND = '#ededed'

/** Full style document (sources + layers) for validation and non-React use. */
export function buildStyle(options: BuildStyleOptions): StyleSpecification {
  const {
    url,
    name = 'Straßenraumkarte vector',
    backgroundColor = BACKGROUND,
  } = options

  const layers: LayerSpecification[] = [
    {
      id: 'background',
      type: 'background',
      paint: { 'background-color': backgroundColor },
    },
    ...qgisLayerSpecs(),
  ]

  return {
    version: 8,
    name,
    metadata: {
      'strassenraumkarte:map-minzoom': MAP_MIN_ZOOM,
      'strassenraumkarte:map-maxzoom': MAP_MAX_ZOOM,
    },
    sources: {
      [SOURCE_ID]: vectorSourceSpec({ url }),
    },
    layers,
  }
}

export function emptyBaseStyle(
  options: Pick<BuildStyleOptions, 'name' | 'backgroundColor'> = {},
): StyleSpecification {
  const {
    name = 'Straßenraumkarte vector',
    backgroundColor = BACKGROUND,
  } = options

  return {
    version: 8,
    name,
    sources: {},
    layers: [
      {
        id: 'background',
        type: 'background',
        paint: { 'background-color': backgroundColor },
      },
    ],
  }
}
