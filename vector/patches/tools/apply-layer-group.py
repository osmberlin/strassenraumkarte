#!/usr/bin/env python3
"""Layer groups: consecutive layers with the same `metadata["layer-group"].id` are drawn into
one offscreen image that is then composited once, with the group's opacity and blend mode.

    metadata: { "layer-group": { "id": "cars", "opacity": 0.67, "blend": "multiply" } }

This is how QGIS applies the opacity and blend mode of a layer: a car hides its own shadow
first, then both become transparent. Effects of the members (blur, shadow, …) still work; a
"multiply" of a member is drawn as normal blending because its backdrop is transparent.

`blur`: the finished image is blurred before it is composited. Number of CSS px at zoom 20,
halved per zoom level below (a length on the ground). Used for the outer glow: solid area +
linear ramp around it, then the blur.
"""
from patchlib import MAIN, NOTE, edit

INSIDE = '	if (frameRenderContext.layerGroup) blend = "normal";\n'
edit(
    MAIN,
    ("	renderLayer(painter, tileManager, layer, coords, frameRenderContext) {\n", f"""	/** {NOTE} Closes the open layer group if `layer` is not part of it, and opens its own. */
	updateLayerGroup(layer, style, coords, frameRenderContext) {{
		const next = layer?.metadata?.["layer-group"];
		const open = frameRenderContext.layerGroup;
		if (open && open.id !== next?.id) {{
			frameRenderContext.layerGroup = null;
			this.withLayerGroupFbo(() => {{
				const {{ opacity = 1, blend = "normal", radius, image }} = open;
				if (radius > 0) drawLayerBlur(this, opacity, blend, radius, "normal", image, open.layer, frameRenderContext);
				else drawLayerComposite(this, opacity, blend, image, open.layer, frameRenderContext);
			}});
		}}
		const {{ zoom }} = frameRenderContext.projectedCamera;
		if (!next || frameRenderContext.layerGroup || layer.isHidden(zoom) || !coords?.length) return;
		const layers = [];
		for (const id of style._order.slice(frameRenderContext.currentLayer)) {{
			const member = style._layers[id];
			if (member.metadata?.["layer-group"]?.id !== next.id) break;
			if (!member.isHidden(zoom)) layers.push(member);
		}}
		const radius = (next.blur ?? 0) * Math.pow(2, zoom - 20);
		// Effects of the members reach beyond their tiles.
		const shift = layers.some(hasLayerEffect) ? Infinity : 0;
		const image = this.withLayerGroupFbo(() => prepareDrawLayerComposite(this, style.tileManagers[layer.source], layer, coords, frameRenderContext, {{ layers, blur: radius, shift }}));
		if (image) frameRenderContext.layerGroup = {{ ...next, radius, layer, image }};
	}}
	/** The image of the group stays open while its members use the one for single layers. */
	withLayerGroupFbo(draw) {{
		const own = this.layerCompositeFbo;
		this.layerCompositeFbo = this.layerGroupFbo;
		const result = draw();
		this.layerGroupFbo = this.layerCompositeFbo;
		this.layerCompositeFbo = own;
		return result;
	}}
	renderLayer(painter, tileManager, layer, coords, frameRenderContext) {{
"""),
    ("""			const coords = (layer.type === "symbol" ? coordsDescendingSymbol : coordsDescending)[layer.source];
""", """			const coords = (layer.type === "symbol" ? coordsDescendingSymbol : coordsDescending)[layer.source];
			if (!this.renderToTexture) this.updateLayerGroup(layer, style, coords, frameRenderContext);
"""),
    ("		if (fogLayerIndex >= 0 && !fogDrawn) this.drawFunctions.fog(", "		this.updateLayerGroup(null, style, null, frameRenderContext);\n		if (fogLayerIndex >= 0 && !fogDrawn) this.drawFunctions.fog("),
    ("		this.layerCompositeFbo = null;\n		this.layerBlurFbos", "		this.layerCompositeFbo = null;\n		this.layerGroupFbo = null;\n		this.layerBlurFbos"),
    ("		this.layerCompositeFbo?.destroy();\n", "		this.layerCompositeFbo?.destroy();\n		this.layerGroupFbo?.destroy();\n		this.layerGroupFbo = null;\n"),
    ("		this.targetPixelRatio = options.data.pixelRatio;\n", "		this.targetPixelRatio = options.data.pixelRatio;\n		this.layerGroup = null;\n"),
    # Inside a group the backdrop is transparent: "multiply" would lose the colour.
    ("function drawLayerComposite(painter, opacity, blend, prepareResult, layer, frameRenderContext) {\n",
     "function drawLayerComposite(painter, opacity, blend, prepareResult, layer, frameRenderContext) {\n" + INSIDE),
    ("frameRenderContext, offset = [0, 0], tint = [0, 0, 0, 0]) {\n", "frameRenderContext, offset = [0, 0], tint = [0, 0, 0, 0]) {\n" + INSIDE),
    ("/** Blend modes a fixed-function blend function reproduces exactly", f"""/** {NOTE} Is the layer, for itself, drawn through an offscreen image? */
function hasLayerEffect(layer) {{
	if (!isFillStyleLayer(layer) && !isLineStyleLayer(layer) && !isSymbolStyleLayer(layer)) return false;
	const value = (name, none) => layer.paint._values[`${{layer.type}}-${{name}}`] ?? none;
	return value("layer-opacity", 1) < 1 || value("layer-blend", "normal") !== "normal" || value("layer-blur", 0) > 0 || value("shadow-opacity", 0) > 0;
}}
/** Blend modes a fixed-function blend function reproduces exactly"""),
)
