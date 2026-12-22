#!/usr/bin/env python3
"""Layer groups: consecutive layers with the same `metadata["layer-group"].id` are drawn into
one offscreen image that is then composited once, with the group's opacity and blend mode.

    metadata: { "layer-group": { "id": "cars", "opacity": 0.67, "blend": "multiply" } }

This is how QGIS applies the opacity and blend mode of a layer: a car hides its own shadow
first, then both become transparent. Effects of the members (blur, shadow, …) still work; a
"multiply" of a member is drawn as normal blending because its backdrop is transparent.

Usage, from vector/: bun patch maplibre-gl@6.0.0 && python3 patches/tools/apply-layer-group.py
  && bun patch --commit node_modules/maplibre-gl
"""
from pathlib import Path

dev = Path("node_modules/maplibre-gl/dist/maplibre-gl-dev.mjs")
t = dev.read_text()


def sub(old, new, count=1):
    global t
    assert t.count(old) == count, (t.count(old), old[:90])
    t = t.replace(old, new)


NOTE = "// [strassenraumkarte patch] layer groups"

# The painter draws a group into `layerGroupFbo`.
sub("	renderLayer(painter, tileManager, layer, coords, renderOptions) {\n", f"""	{NOTE}: open and close the shared offscreen image.
	updateLayerGroup(layer, tileManagers, coords) {{
		const next = layer && layer.metadata?.["layer-group"];
		const open = this.layerGroup;
		if (open && open.id !== next?.id) {{
			this.layerGroup = null;
			this.withLayerGroupFbo(() => drawLayerOpacity(this, open.opacity ?? 1, open.target, open.layer, open.blend ?? "normal", 0, "normal"));
		}}
		if (!next || this.layerGroup || layer.isHidden(this.transform.zoom)) return;
		const tileManager = tileManagers[layer.source];
		if (!coords?.some((coord) => tileManager.getTile(coord).getBucket(layer))) return;
		const target = this.withLayerGroupFbo(() => prepareDrawLayerOpacity(this, layer, coords, false));
		this.layerGroup = {{ ...next, layer, target }};
	}}
	withLayerGroupFbo(draw) {{
		const own = this.layerOpacityFbo;
		this.layerOpacityFbo = this.layerGroupFbo;
		try {{
			return draw();
		}} finally {{
			this.layerGroupFbo = this.layerOpacityFbo;
			this.layerOpacityFbo = own;
		}}
	}}
	renderLayer(painter, tileManager, layer, coords, renderOptions) {{
""")
sub("""			const coords = (layer.type === "symbol" ? coordsDescendingSymbol : coordsDescending)[layer.source];
""", """			const coords = (layer.type === "symbol" ? coordsDescendingSymbol : coordsDescending)[layer.source];
			if (!this.renderToTexture) this.updateLayerGroup(layer, tileManagers, coords);
""")
sub("""		if (renderOptions.isRenderingGlobe) this.drawFunctions.atmosphere(""", """		this.updateLayerGroup(null, tileManagers, null);
		if (renderOptions.isRenderingGlobe) this.drawFunctions.atmosphere(""")
sub("		this.layerOpacityFbo = null;\n		this", "		this.layerGroupFbo = null;\n		this.layerGroup = null;\n		this.layerOpacityFbo = null;\n		this", t.count("		this.layerOpacityFbo = null;\n		this"))
sub("		this.layerOpacityFbo?.destroy();\n", "		this.layerOpacityFbo?.destroy();\n		this.layerGroupFbo?.destroy();\n		this.layerGroupFbo = null;\n")

# Members never take part in the opaque pass, which draws to the screen.
sub("	const fillEligibleForOpaque = painter.opaquePassEnabledForLayer() &&", "	const fillEligibleForOpaque = !layer.metadata?.[\"layer-group\"] && painter.opaquePassEnabledForLayer() &&")
sub("""	if (painter.renderPass === "translucent") drawFillAndOutline(""", """	if (painter.renderPass === "translucent") drawFillAndOutline(""")

# Inside a group the backdrop is transparent: "multiply" would lose the colour.
sub("	const colorMode = !painter._showOverdrawInspector && ColorMode.layerBlend[blend] || painter.colorModeForRenderPass();",
    "	const colorMode = !painter._showOverdrawInspector && !painter.layerGroup && ColorMode.layerBlend[blend] || painter.colorModeForRenderPass();")
sub("	const colorMode = painter._showOverdrawInspector ? painter.colorModeForRenderPass() : ColorMode.layerBlend.multiply;",
    "	const colorMode = painter._showOverdrawInspector || painter.layerGroup ? painter.colorModeForRenderPass() : ColorMode.layerBlend.multiply;")
dev.write_text(t)
print("ok")
