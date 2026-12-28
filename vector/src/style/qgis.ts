/** All map layers: the compiled QGIS style plus the hand-written labels on top. */
import type { LayerSpecification } from '@maplibre/maplibre-gl-style-spec'

import { compileQgisStyle, DATA_FACTS } from '../qgis/compile'
import { labelLayers } from './labels'

export function qgisLayerSpecs(): LayerSpecification[] {
  return [...compileQgisStyle().layers, ...labelLayers().filter((l) => !('source-layer' in l) || !DATA_FACTS.empty?.includes(l['source-layer']!))]
}
