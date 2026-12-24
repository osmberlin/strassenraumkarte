#!/usr/bin/env python3
"""`fill-shadow-*`: a drop shadow cast by a fill layer.

With `fill-shadow-opacity` > 0 the layer is drawn into its offscreen image; the alpha of the image
is blurred (`fill-shadow-blur`), tinted with `fill-shadow-color`, shifted by `fill-shadow-translate`
(map-anchored CSS px) and multiplied onto the map. Then the layer itself is drawn as usual. One
style layer instead of a shadow layer plus a source layer.
"""
from patchlib import MAIN, NOTE, add_property, edit

BEFORE = "fill-layer-blur"
add_property("fill-shadow-color", BEFORE, "Drop shadow cast by the layer, multiplied onto the map: colour.", type="color", default="#000000", ts="ColorSpecification", evaluated="Color")
add_property("fill-shadow-opacity", BEFORE, "Drop shadow: opacity, 0 = off.", minimum=0, maximum=1)
add_property("fill-shadow-blur", BEFORE, "Drop shadow: blur radius in px.", minimum=0, units="pixels")
add_property("fill-shadow-translate", BEFORE, "Drop shadow: map-anchored offset in px.", type="array", default=[0, 0], ts="[number, number]", value="number", length=2, units="pixels")

edit(
    MAIN,
    ('	const layerBlurMode = layer.paint.get("fill-layer-blur-mode");\n',
     '	const layerBlurMode = layer.paint.get("fill-layer-blur-mode");\n'
     '	if (layer.paint.get("fill-shadow-opacity") > 0 && frameRenderContext.currentPass === "translucent") drawFillShadow(painter, tileManager, layer, coords, frameRenderContext);\n'),
    ("function drawFill(painter, tileManager, layer, coords, frameRenderContext) {\n", f"""/** {NOTE} The drop shadow of `fill-shadow-*`. */
function drawFillShadow(painter, tileManager, layer, coords, frameRenderContext) {{
	const blur = layer.paint.get("fill-shadow-blur");
	const translate = layer.paint.get("fill-shadow-translate");
	const image = prepareDrawLayerComposite(painter, tileManager, layer, coords, frameRenderContext, {{ blur, shift: Math.hypot(...translate) }});
	if (!image) return;
	drawFillAndOutline(tileManager, layer, coords, frameRenderContext);
	const angle = -frameRenderContext.projectedCamera.bearingInRadians;
	const sinA = Math.sin(angle);
	const cosA = Math.cos(angle);
	const offset = [translate[0] * cosA - translate[1] * sinA, -(translate[0] * sinA + translate[1] * cosA)];
	const {{ r, g, b, a }} = layer.paint.get("fill-shadow-color");
	drawLayerBlur(painter, layer.paint.get("fill-shadow-opacity"), "multiply", blur, "shadow", image, layer, frameRenderContext, offset, [r, g, b, a]);
	frameRenderContext.renderTileClippingMasks(layer, coords);
}}
function drawFill(painter, tileManager, layer, coords, frameRenderContext) {{
"""),
)
