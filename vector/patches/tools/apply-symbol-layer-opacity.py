#!/usr/bin/env python3
"""`symbol-layer-opacity`: opacity of a symbol layer as a whole.

Icons and text are drawn opaque into the offscreen image of the layer, which is composited once,
so overlapping symbols do not add up.
"""
from patchlib import MAIN, NOTE, add_property, edit

add_property("symbol-layer-opacity", "icon-opacity", "Opacity of the layer as a whole, overlapping symbols do not add up.", default=1, minimum=0, maximum=1)
HEAD = 'function drawSymbols(painter, tileManager, layer, coords, frameRenderContext) {\n	if (frameRenderContext.currentPass !== "translucent") return;\n'
edit(MAIN, (HEAD, HEAD + f"""	// {NOTE} see `symbol-layer-opacity`
	const layerOpacity = layer.paint.get("symbol-layer-opacity");
	if (layerOpacity === 0) return;
	const results = layerOpacity < 1 ? prepareDrawLayerComposite(painter, tileManager, layer, coords, frameRenderContext) : null;
	if (layerOpacity < 1 && !results) return;
	drawSymbolsDirectly(painter, tileManager, layer, coords, frameRenderContext);
	if (results) drawLayerComposite(painter, layerOpacity, "normal", results, layer, frameRenderContext);
}}
function drawSymbolsDirectly(painter, tileManager, layer, coords, frameRenderContext) {{
"""))
