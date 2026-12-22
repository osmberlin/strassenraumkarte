#!/usr/bin/env python3
"""No opaque pass above the first layer that is composited from an offscreen image.

MapLibre draws opaque fills first, front to back, and relies on the depth test for everything
that lies below them. The offscreen images (blur, shadow, blend, layer opacity, groups) are
drawn without depth test, so they would cover opaque areas that belong on top of them.

Usage, from vector/: bun patch maplibre-gl@6.0.0 && python3 patches/tools/apply-composite-order.py
  && bun patch --commit node_modules/maplibre-gl
"""
from pathlib import Path

dev = Path("node_modules/maplibre-gl/dist/maplibre-gl-dev.mjs")
t = dev.read_text()


def sub(old, new):
    global t
    assert t.count(old) == 1, (t.count(old), old[:90])
    t = t.replace(old, new)


sub("			if (this.style._layers[layerId].is3D()) {\n				this.opaquePassCutoff = i;",
    "			if (this.style._layers[layerId].is3D() || isComposited(this.style._layers[layerId], this.transform.zoom)) {\n				this.opaquePassCutoff = i;")
sub("function drawLayerOpacity(painter, opacity, prepareDrawLayerOpacityResult, layer, blend, blur, blurMode) {", """/**
* [strassenraumkarte patch] Is the layer drawn through an offscreen image? Opaque areas above it
* must not be drawn before it (see opaquePassCutoff).
*/
function isComposited(layer, zoom) {
	if (layer.isHidden(zoom)) return false;
	if (layer.metadata?.["layer-group"]) return true;
	const paint = layer.type === "fill" || layer.type === "line" || layer.type === "symbol" ? layer.paint : null;
	if (!paint) return false;
	const has = (name) => name in paint._values;
	const value = (name, none) => has(`${layer.type}-${name}`) ? paint.get(`${layer.type}-${name}`) : none;
	return value("layer-opacity", 1) < 1 || value("layer-blend", "normal") !== "normal" || value("layer-blur", 0) > 0 || value("shadow-opacity", 0) > 0;
}
function drawLayerOpacity(painter, opacity, prepareDrawLayerOpacityResult, layer, blend, blur, blurMode) {""")
dev.write_text(t)
print("ok")
