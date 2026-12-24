#!/usr/bin/env python3
"""Layer order: an opaque area above a composited layer (opacity, blend, blur, shadow, group) stays above it.

MapLibre draws opaque fills first, from top to bottom, and keeps the lower layers out with the depth buffer.
Offscreen images do not know that depth when their layers are drawn, so the composite painted over areas that
lie above. Layers above the first composited one are now drawn in style order.

Needs `layer-group` (`hasLayerEffect`).
"""
from patchlib import MAIN, NOTE, edit

edit(
    MAIN,
    ("			if (layer.is3D() || layerBlendsInShader(layer)) {\n", "			if (layer.is3D() || layerBlendsInShader(layer) || isComposited(layer, projectedCamera.zoom)) {\n"),
    ("/** Blend modes a fixed-function blend function reproduces exactly", f"""/** {NOTE} Is the layer drawn through an offscreen image, its own or that of its group? */
function isComposited(layer, zoom) {{
	return !layer.isHidden(zoom) && (!!layer.metadata?.["layer-group"] || hasLayerEffect(layer));
}}
/** Blend modes a fixed-function blend function reproduces exactly"""),
)
