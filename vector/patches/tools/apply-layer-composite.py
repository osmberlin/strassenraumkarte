#!/usr/bin/env python3
"""Offscreen images of composited layers: smooth edges, and only as fine as needed.

MapLibre draws a layer with `{fill,line,raster}-layer-opacity` or `-layer-blend` into one image
of the size of the canvas and puts it on the map inside the box of its tiles. This keeps that
image and that box, and adds:

- multisampling: with `canvasContextAttributes: {antialias: true}` the canvas is multisampled, but
  the image was not. Fills need it for exact edges with `fill-antialias: false` (the outline that
  MapLibre draws instead makes every area half a pixel larger). It doubles the time per layer, so
  all other layers, which bring their own smooth edges, go without;
- a coarser scale: one pixel per CSS px in the lower left part of the same image, for images that
  end up blurred (`blur`, unless `fine`) and for all of them while the map moves;
- nothing is drawn if no tile has data for the layer;
- `blur` / `shift` (px): how far the result reaches beyond the layer, for the effects that follow
  (`layer-blur`, `fill-shadow`, `layer-group`).
"""
from patchlib import MAIN, NOTE, edit, edit_shader

edit_shader(
    "layerComposite",
    ("uniform sampler2D u_image;uniform float u_opacity;",
     "uniform sampler2D u_image;uniform float u_opacity;\\n#ifdef LAYER_SCALED\\n"
     # Lower left corner of the image on the target and px of the image per px of the target; box of the image inside its texture.
     "uniform highp vec4 u_image_place;uniform highp vec4 u_image_bounds;\\n#endif\\n"),
    ("\\n#else\\nvec4 src=texelFetch(u_image,texel,0)*u_opacity;",
     "\\n#else\\n#ifdef LAYER_SCALED\\n"
     "highp vec2 place=clamp((gl_FragCoord.xy-u_image_place.xy)*u_image_place.zw,u_image_bounds.xy+0.5,u_image_bounds.xy+u_image_bounds.zw-0.5);"
     "vec4 src=texture(u_image,place/vec2(textureSize(u_image,0)))*u_opacity;"
     "\\n#else\\nvec4 src=texelFetch(u_image,texel,0)*u_opacity;\\n#endif\\n"),
)

PREPARE_OLD = """function prepareDrawLayerComposite(painter, tileManager, layer, coords, frameRenderContext) {
	const context = frameRenderContext.context;
	const compositeTarget = context.bindFramebuffer.get();
	const compositeViewport = context.viewport.get();
	const [, , width, height] = compositeViewport;
	painter.layerCompositeFbo = context.bindOffscreenTarget(painter.layerCompositeFbo, {
		width,
		height,
		sampledThisFrame: frameRenderContext.layerCompositeSampled
	});
	context.viewport.set([
		0,
		0,
		width,
		height
	]);
"""
PREPARE_NEW = """function prepareDrawLayerComposite(painter, tileManager, layer, coords, frameRenderContext, { layers = [layer], blur = 0, shift = 0, fine = false } = {}) {
	const context = frameRenderContext.context;
	const drawnCoords = coords.filter((coord) => layers.some((member) => tileManager.getTile(coord)?.getBucket(member)));
	if (!drawnCoords.length && !isRasterStyleLayer(layer)) return null;
	const compositeTarget = context.bindFramebuffer.get();
	const compositeViewport = [...context.viewport.get()];
	const [, , fullWidth, fullHeight] = compositeViewport;
	const { isRenderingToTexture, targetPixelRatio } = frameRenderContext;
	const coarse = !isRenderingToTexture && !isRasterStyleLayer(layer) && (blur > 0 && !fine || frameRenderContext.data.moving);
	const scale = coarse ? Math.min(1, 1 / targetPixelRatio) : 1;
	const width = Math.round(fullWidth * scale);
	const height = Math.round(fullHeight * scale);
	// The members of a layer group can be coarser than the canvas: keep the size of the image then.
	const current = frameRenderContext.layerGroup && painter.layerCompositeFbo;
	painter.layerCompositeFbo = context.bindOffscreenTarget(painter.layerCompositeFbo, {
		width: Math.max(fullWidth, current?.width ?? 0),
		height: Math.max(fullHeight, current?.height ?? 0),
		sampledThisFrame: frameRenderContext.layerCompositeSampled
	});
	// Only fills without outline have no smooth edges of their own.
	const bareEdges = (member) => isFillStyleLayer(member) && !member.paint.get("fill-antialias");
	const samples = !isRenderingToTexture && layers.some(bareEdges) ? canvasSamples(context) : 0;
	if (samples) bindMultisampledTwin(context, painter.layerCompositeFbo, samples);
	context.viewport.set([
		0,
		0,
		width,
		height
	]);
	if (scale !== 1) setFrameUniformTarget(frameRenderContext, width, height, targetPixelRatio * scale);
"""

RESULT_OLD = """	const drawnCoords = coords.filter((coord) => tileManager.getTile(coord)?.getBucket(layer));
	return {
		compositeTarget,
		compositeViewport,
		bounds: isRasterStyleLayer(layer) ? [
			0,
			0,
			width,
			height
		] : getCoordsViewportBounds(drawnCoords, frameRenderContext)
	};
}
"""
RESULT_NEW = """	const whole = [
		0,
		0,
		width,
		height
	];
	// Symbols can reach beyond their tile.
	const reach = (blur > 0 ? layerBlurKernel(blur, targetPixelRatio * scale).reach : 0) + shift * targetPixelRatio * scale;
	const bounds = isRasterStyleLayer(layer) || layers.some(isSymbolStyleLayer) ? whole : widenBounds(getCoordsViewportBounds(drawnCoords, frameRenderContext), reach, whole);
	return {
		compositeTarget,
		compositeViewport,
		bounds,
		compositeBounds: scale === 1 ? bounds : widenBounds(bounds.map((v) => v / scale), 0, compositeViewport),
		scale,
		size: [width, height],
		pixelRatio: targetPixelRatio * scale,
		targetPixelRatio,
		multisampled: samples > 0
	};
}
/** %(NOTE)s `bounds` (x, y, width, height) in whole px, `by` px wider on each side, inside `limits`. */
function widenBounds([x, y, width, height], by, limits) {
	if (width === 0 || height === 0) return [0, 0, 0, 0];
	const x1 = Math.max(limits[0], Math.floor(x - by));
	const y1 = Math.max(limits[1], Math.floor(y - by));
	return [x1, y1, Math.max(0, Math.min(limits[0] + limits[2], Math.ceil(x + width + by)) - x1), Math.max(0, Math.min(limits[1] + limits[3], Math.ceil(y + height + by)) - y1)];
}
/** %(NOTE)s Samples per pixel of the canvas, 0 without `antialias`. */
function canvasSamples(context) {
	const { gl } = context;
	return context.canvasSamples ??= gl.getContextAttributes()?.antialias ? Math.min(4, gl.getParameter(gl.MAX_SAMPLES)) : 0;
}
/**
* %(NOTE)s Binds the multisampled twin of an offscreen target. Drawing goes to the twin,
* `resolveMultisampledTwin` copies it into the texture of the target.
*/
function bindMultisampledTwin(context, fbo, samples) {
	const { gl } = context;
	const { width, height } = fbo;
	const twin = fbo.twin ??= {
		framebuffer: gl.createFramebuffer(),
		color: gl.createRenderbuffer(),
		depthStencil: gl.createRenderbuffer()
	};
	context.bindFramebuffer.set(twin.framebuffer);
	if (twin.width === width && twin.height === height && twin.samples === samples) return;
	Object.assign(twin, { width, height, samples });
	context.bindRenderbuffer.set(twin.color);
	gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, gl.RGBA8, width, height);
	gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, twin.color);
	context.bindRenderbuffer.set(twin.depthStencil);
	gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, gl.DEPTH24_STENCIL8, width, height);
	gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_STENCIL_ATTACHMENT, gl.RENDERBUFFER, twin.depthStencil);
	context.bindRenderbuffer.set(null);
}
function resolveMultisampledTwin(context, fbo, [x, y, width, height]) {
	// No `invalidateFramebuffer`: on Metal it made the frames 10 to 20 %% slower.
	const { gl } = context;
	gl.bindFramebuffer(gl.READ_FRAMEBUFFER, fbo.twin.framebuffer);
	gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, fbo.framebuffer);
	gl.blitFramebuffer(x, y, x + width, y + height, x, y, x + width, y + height, gl.COLOR_BUFFER_BIT, gl.NEAREST);
	context.bindFramebuffer.dirty = true;
}
/** %(NOTE)s Tells the shaders size and px per CSS px of the target that is drawn into. */
function setFrameUniformTarget(frameRenderContext, width, height, pixelRatio) {
	const buffer = frameRenderContext.context.frameUniformBuffer;
	buffer.pending[offsets$1.u_device_pixel_ratio] = pixelRatio;
	setFrameUniformWorldSize(buffer, width, height);
	frameRenderContext.targetPixelRatio = pixelRatio;
}
""" % {"NOTE": NOTE}

DRAW_OLD_START = """function drawLayerComposite(painter, opacity, blend, prepareResult, layer, frameRenderContext) {
	const context = frameRenderContext.context;
	const gl = context.gl;
	const [bx, by, bw, bh] = prepareResult.bounds;
	context.bindFramebuffer.set(prepareResult.compositeTarget);
	context.viewport.set(prepareResult.compositeViewport);
	frameRenderContext.invalidateTileClippingMasks();
	if (bw === 0 || bh === 0) return;
	context.setScissor(prepareResult.bounds);
"""
DRAW_NEW_START = """function drawLayerComposite(painter, opacity, blend, prepareResult, layer, frameRenderContext) {
	if (finishLayerImage(painter, prepareResult, frameRenderContext)) compositeImage(painter, painter.layerCompositeFbo, opacity, blend, prepareResult, layer, frameRenderContext);
	bindCompositeTarget(prepareResult, frameRenderContext);
}
/** %(NOTE)s The image of the layer is complete: make its texture ready. False: nothing of it is on the screen. */
function finishLayerImage(painter, { bounds, multisampled, scale, compositeViewport, targetPixelRatio }, frameRenderContext) {
	if (scale !== 1) setFrameUniformTarget(frameRenderContext, compositeViewport[2], compositeViewport[3], targetPixelRatio);
	if (bounds[2] === 0 || bounds[3] === 0) return false;
	if (multisampled) resolveMultisampledTwin(frameRenderContext.context, painter.layerCompositeFbo, bounds);
	return true;
}
function bindCompositeTarget({ compositeTarget, compositeViewport }, frameRenderContext) {
	const { context } = frameRenderContext;
	context.bindFramebuffer.set(compositeTarget);
	context.viewport.set(compositeViewport);
	frameRenderContext.invalidateTileClippingMasks();
}
/** %(NOTE)s The color texture of `fbo` onto the target of the composite, by default the image of the layer. */
function compositeImage(painter, fbo, opacity, blend, prepareResult, layer, frameRenderContext) {
	const context = frameRenderContext.context;
	const gl = context.gl;
	const [bx, by, bw, bh] = prepareResult.compositeBounds;
	bindCompositeTarget(prepareResult, frameRenderContext);
	if (bw === 0 || bh === 0) return;
	context.setScissor(prepareResult.compositeBounds);
""" % {"NOTE": NOTE}

edit(
    MAIN,
    (PREPARE_OLD, PREPARE_NEW),
    (RESULT_OLD, RESULT_NEW),
    (DRAW_OLD_START, DRAW_NEW_START),
    ("		context.bindFramebufferCopy(prepareResult.bounds);\n", "		context.bindFramebufferCopy(prepareResult.compositeBounds);\n"),
    ("	painter.layerCompositeFbo.bindColorTexture();\n", "	fbo.bindColorTexture();\n"),
    ("	const defines = shaderBlend ? shaderBlendDefines[shaderBlend] : [];\n",
     '	const { scale, bounds } = prepareResult;\n	const defines = [...shaderBlend ? shaderBlendDefines[shaderBlend] : [], ...scale === 1 ? [] : ["#define LAYER_SCALED;"]];\n'),
    ("layerCompositeUniformValues(opacity, 0, 1, [bx, by])", "layerCompositeUniformValues(opacity, 0, 1, [bx, by], [0, 0, scale, scale], bounds)"),
    ('	"u_opacity": new Uniform1f(context, locations.u_opacity)\n});\nconst layerCompositeUniformValues = (opacity, textureUnit, backdropTextureUnit, backdropOffset) => ({\n',
     '	"u_opacity": new Uniform1f(context, locations.u_opacity),\n	"u_image_place": new Uniform4f(context, locations.u_image_place),\n	"u_image_bounds": new Uniform4f(context, locations.u_image_bounds)\n});\n'
     'const layerCompositeUniformValues = (opacity, textureUnit, backdropTextureUnit, backdropOffset, place, bounds) => ({\n	"u_image_place": place,\n	"u_image_bounds": bounds,\n'),
    # `texelFetch` does not care, the scaled composite needs it.
    ('if (!colorTexture) fbo.createColorAttachment("rgba8unorm", "nearest");', 'if (!colorTexture) fbo.createColorAttachment("rgba8unorm", "linear");'),
    ("			if (renderbuffer) gl.deleteRenderbuffer(renderbuffer);\n		}\n",
     "			if (renderbuffer) gl.deleteRenderbuffer(renderbuffer);\n		}\n"
     "		if (this.twin) {\n			gl.deleteFramebuffer(this.twin.framebuffer);\n			gl.deleteRenderbuffer(this.twin.color);\n			gl.deleteRenderbuffer(this.twin.depthStencil);\n		}\n"),
    ("		this.layerCompositeSampled = false;\n", f"		this.layerCompositeSampled = false;\n		// {NOTE} px per CSS px of the target that is drawn into\n		this.targetPixelRatio = options.data.pixelRatio;\n"),
    # Nothing to composite: no tile has data.
    ("		drawLineTiles(painter, tileManager, layer, coords, frameRenderContext);\n		drawLayerComposite(", "		if (!results) return;\n		drawLineTiles(painter, tileManager, layer, coords, frameRenderContext);\n		drawLayerComposite("),
    ("		drawFillAndOutline(tileManager, layer, coords, frameRenderContext);\n		drawLayerComposite(", "		if (!results) return;\n		drawFillAndOutline(tileManager, layer, coords, frameRenderContext);\n		drawLayerComposite("),
)
