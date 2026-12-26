#!/usr/bin/env python3
"""`{fill,line}-layer-blur` (px) and `{fill,line}-layer-blur-mode`: blur a layer as a whole.

The kernel is the one of QGIS. Its "stack blur" (radius up to 16 px) is a recursive filter, i.e. a
two-sided exponential with a sharp core and long tails; above that QGIS uses a Gaussian with
sigma = radius / 3. A horizontal pass, then a vertical one straight onto the map. Images with one
pixel per CSS px are blurred completely first and then enlarged.

Modes, with the blurred alpha `b` relative to the alpha of the layer `S`, so that the opacity of
single features does not shade their interior:
- `inner-edge`: S * (1 - b), strongest at the edge of the shape, gone about a radius inside;
- `inside`: the blurred image where the layer has colour (shapeburst).
"""
from patchlib import MAIN, NOTE, add_property, edit

for kind in ["fill", "line"]:
    add_property(f"{kind}-layer-blur", f"{kind}-layer-blend", "Blur radius (px) of the layer as a whole, 0 = off.", minimum=0, units="pixels")
    add_property(f"{kind}-layer-blur-mode", f"{kind}-layer-blend", "What is drawn of the blurred layer: all of it, a rim along the inner edge, or the part inside the layer.",
                 type="enum", default="normal", values=["normal", "inner-edge", "inside"], ts='"normal" | "inner-edge" | "inside"')

VERTEX = "layout(location=0) in vec2 a_pos;void main() {gl_Position=vec4(a_pos.x*2.0-1.0,1.0-a_pos.y*2.0,0.0,1.0);}"
FRAGMENT = (
    "uniform sampler2D u_image;uniform sampler2D u_source;uniform float u_opacity;uniform float u_mode;"
    # Everything in px of the image: distance of the taps, shift of the result, box of the image inside its texture.
    # Outside the box the texture can hold the image of another layer.
    "uniform highp vec2 u_step;uniform highp vec2 u_offset;uniform highp vec4 u_bounds;uniform vec4 u_tint;uniform float u_decay;"
    "const int TAPS=16;highp vec2 texel;"
    "vec4 at(highp vec2 p) {return texture(u_image,clamp(p,u_bounds.xy+0.5,u_bounds.xy+u_bounds.zw-0.5)*texel);}"
    "void main() {texel=1.0/vec2(textureSize(u_image,0));highp vec2 p=gl_FragCoord.xy-u_offset;vec4 sum=at(p);float total=1.0;"
    # One fetch between two pixels reads both with the right weights.
    "if (u_decay > 0.0) {float w1=u_decay;for (int i=0;i<48;i++) {float w2=w1*u_decay;"
    "highp vec2 o=u_step*(float(2*i+1)+w2/(w1+w2));sum+=(at(p+o)+at(p-o))*(w1+w2);total+=2.0*(w1+w2);w1=w2*u_decay;if (w1<0.003) break;}} "
    "else for (int i=1;i<=TAPS;i++) {float x=3.0*float(i)/float(TAPS);float w=exp(-0.5*x*x);highp vec2 o=u_step*float(i);sum+=(at(p+o)+at(p-o))*w;total+=2.0*w;}"
    "vec4 blurred=sum/total;"
    "if (u_mode > 2.5) {blurred=u_tint*blurred.a;} "
    "else if (u_mode > 0.5) {vec4 source=texelFetch(u_source,ivec2(gl_FragCoord.xy),0);float b=clamp(blurred.a/max(source.a,0.001),0.0,1.0);"
    "blurred=u_mode > 1.5 ? blurred*min(1.0,source.a*64.0) : source*(1.0-b);}"
    "fragColor=blurred*u_opacity;\\n#ifdef OVERDRAW_INSPECTOR\\nfragColor=vec4(0.0);\\n#endif\\n}")

edit(
    MAIN,
    ("	layerComposite: prepare(", f'	layerBlur: prepare("{FRAGMENT}", "{VERTEX}"),\n	layerComposite: prepare('),
    ("	layerComposite: layerCompositeUniforms,\n", "	layerBlur: layerBlurUniforms,\n	layerComposite: layerCompositeUniforms,\n"),
    ("// src/webgl/program/layer_composite_program.ts\n", f"""// {NOTE} one direction of the blur of a layer
const layerBlurUniforms = (context, locations) => ({{
	"u_image": new Uniform1i(context, locations.u_image),
	"u_source": new Uniform1i(context, locations.u_source),
	"u_opacity": new Uniform1f(context, locations.u_opacity),
	"u_mode": new Uniform1f(context, locations.u_mode),
	"u_step": new Uniform2f(context, locations.u_step),
	"u_offset": new Uniform2f(context, locations.u_offset),
	"u_bounds": new Uniform4f(context, locations.u_bounds),
	"u_tint": new Uniform4f(context, locations.u_tint),
	"u_decay": new Uniform1f(context, locations.u_decay)
}});
const layerBlurModes = {{
	"normal": 0,
	"inner-edge": 1,
	"inside": 2,
	"shadow": 3
}};
const layerBlurUniformValues = (opacity, mode, step, offset, bounds, tint, decay) => ({{
	"u_image": 0,
	"u_source": 1,
	"u_opacity": opacity,
	"u_mode": mode,
	"u_step": step,
	"u_offset": offset,
	"u_bounds": bounds,
	"u_tint": tint,
	"u_decay": decay
}});
// src/webgl/program/layer_composite_program.ts
"""),
    ("function drawLayerComposite(painter, opacity, blend, prepareResult, layer, frameRenderContext) {\n", f"""/** {NOTE} QGIS blur of `radius` CSS px; `reach`: how far it spreads in px of the image. */
function layerBlurKernel(radius, pixelRatio) {{
	// QgsImageOperation::gaussianBlur: sigma = radius / 3, 16 taps up to 3 sigma.
	if (radius > 16.5) return {{ tapSpacing: radius * pixelRatio / 16, decay: 0, reach: radius * pixelRatio }};
	// QgsImageOperation::stackBlur: share of the new pixel per radius, in sixteenths.
	const table = [16, 14, 10, 8, 6, 5, 5, 4, 3, 3, 3, 3, 2, 2, 2, 2, 2, 2];
	const low = Math.floor(radius);
	const share = (table[low] + (table[low + 1] - table[low]) * (radius - low)) / 16;
	const decay = Math.max(1e-4, Math.pow(1 - share, 1 / pixelRatio));
	return {{ tapSpacing: 1, decay, reach: Math.min(97, Math.log(0.003) / Math.log(decay) + 2) }};
}}
/** {NOTE} Like `drawLayerComposite`, but blurred. `offset` in CSS px (up is positive), `tint` for the mode "shadow". */
function drawLayerBlur(painter, opacity, blend, blur, mode, prepareResult, layer, frameRenderContext, offset = [0, 0], tint = [0, 0, 0, 0]) {{
	const {{ context, data }} = frameRenderContext;
	const {{ gl }} = context;
	const {{ size, bounds, scale, pixelRatio }} = prepareResult;
	if (!finishLayerImage(painter, prepareResult, frameRenderContext)) return bindCompositeTarget(prepareResult, frameRenderContext);
	const {{ tapSpacing, decay }} = layerBlurKernel(blur, pixelRatio);
	const pass = (from, step, passOpacity, passMode, passOffset, colorMode) => {{
		context.activeTexture.set(gl.TEXTURE1);
		painter.layerCompositeFbo.bindColorTexture();
		context.activeTexture.set(gl.TEXTURE0);
		from.bindColorTexture();
		context.setScissor(bounds);
		frameRenderContext.useProgram("layerBlur", null, true).draw(context, gl.TRIANGLES, DepthMode.disabled, StencilMode.disabled, colorMode, CullFaceMode.disabled, layerBlurUniformValues(passOpacity, passMode, step, passOffset, bounds, tint, decay), null, null, layer.id, painter.viewportBuffer, painter.quadTriangleIndexBuffer, painter.viewportSegments, layer.paint, frameRenderContext.projectedCamera.zoom);
		context.setScissor(null);
	}};
	bindBlurTarget(painter, 0, size, context);
	pass(painter.layerCompositeFbo, [tapSpacing, 0], 1, 0, [0, 0], ColorMode.unblended);
	const last = [painter.layerBlurFbos[0], [0, tapSpacing]];
	const lastOffset = offset.map((v) => v * pixelRatio);
	if (scale === 1 && !isShaderBlend(blend)) {{
		bindCompositeTarget(prepareResult, frameRenderContext);
		const colorMode = data.showOverdrawInspector || blend === "normal" ? frameRenderContext.colorModeForRenderPass() : fixedFunctionBlends[blend];
		pass(...last, opacity, layerBlurModes[mode], lastOffset, colorMode);
	}} else {{
		bindBlurTarget(painter, 1, size, context);
		pass(...last, 1, layerBlurModes[mode], lastOffset, ColorMode.unblended);
		compositeImage(painter, painter.layerBlurFbos[1], opacity, blend, prepareResult, layer, frameRenderContext);
	}}
	frameRenderContext.layerCompositeSampled = true;
}}
/** {NOTE} An image for one step of the blur, without depth and stencil. */
function bindBlurTarget(painter, index, [width, height], context) {{
	let fbo = painter.layerBlurFbos[index];
	if (!fbo || fbo.width < width || fbo.height < height) {{
		fbo?.destroy();
		fbo = painter.layerBlurFbos[index] = context.createFramebuffer(width, height, false, false);
		fbo.createColorAttachment("rgba8unorm", "linear");
	}}
	context.bindFramebuffer.set(fbo.framebuffer);
	context.viewport.set([0, 0, width, height]);
	context.clear({{ color: Color.transparent }});
}}
function drawLayerComposite(painter, opacity, blend, prepareResult, layer, frameRenderContext) {{
"""),
    ("		this.layerCompositeFbo = null;\n		this._tileTextures = {};\n", "		this.layerCompositeFbo = null;\n		this.layerBlurFbos = [];\n		this._tileTextures = {};\n"),
    ("		this.layerCompositeFbo?.destroy();\n", "		this.layerCompositeFbo?.destroy();\n		for (const fbo of this.layerBlurFbos.splice(0)) fbo.destroy();\n"),
)

for kind, draw in [("line", "drawLineTiles(painter, tileManager,"), ("fill", "drawFillAndOutline(tileManager,")]:
    edit(
        MAIN,
        (f'	const layerBlend = layer.paint.get("{kind}-layer-blend");\n	if (layerOpacity < 1 || layerBlend !== "normal") {{\n',
         f'	const layerBlend = layer.paint.get("{kind}-layer-blend");\n	const layerBlur = layer.paint.get("{kind}-layer-blur");\n	const layerBlurMode = layer.paint.get("{kind}-layer-blur-mode");\n'
         '	if (layerOpacity < 1 || layerBlend !== "normal" || layerBlur > 0) {\n'),
        (f"		const results = prepareDrawLayerComposite(painter, tileManager, layer, coords, frameRenderContext);\n		if (!results) return;\n		{draw} layer, coords, frameRenderContext);\n		drawLayerComposite(",
         # The modes compare the blurred image with the sharp one, so they keep the resolution of the display.
         '		const results = prepareDrawLayerComposite(painter, tileManager, layer, coords, frameRenderContext, { blur: layerBlur, fine: layerBlurMode !== "normal" });\n'
         f"		if (!results) return;\n		{draw} layer, coords, frameRenderContext);\n"
         "		if (layerBlur > 0) drawLayerBlur(painter, layerOpacity, layerBlend, layerBlur, layerBlurMode, results, layer, frameRenderContext);\n		else drawLayerComposite("),
    )
