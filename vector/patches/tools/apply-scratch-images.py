#!/usr/bin/env python3
"""Offscreen images only as large and as fine as needed.

Before, every composited layer (opacity, blend, blur, shadow, group) went through a multisampled
image of the whole screen: 30 to 50 of them per frame, 4 fps on a Retina display. Now:

- an image covers the content of its layers on screen (`bounds` of the buckets, filled in the worker);
  nothing is drawn if the content is off screen;
- images that end up blurred have one pixel per CSS px, whatever the display, and all others too while
  the map moves (the frame after the movement is drawn sharp again);
- layers with symbols only are not multisampled, their images bring smooth edges;
- a fill with `fill-shadow-*` uses the image for its shadow only, the fill itself is drawn directly;
- images come from a pool (`ScratchImages`) and are freed least recently used first.

With one device pixel per CSS px the picture stays the same.

Usage, from vector/: bun patch maplibre-gl@6.0.0 && python3 patches/tools/apply-scratch-images.py
  && bun patch --commit node_modules/maplibre-gl
"""
from pathlib import Path

dist = Path("node_modules/maplibre-gl/dist")


def edit(name, subs):
    path = dist / name
    t = path.read_text()
    for old, new, *n in subs:
        n = n[0] if n else 1
        assert t.count(old) == n, (t.count(old), old[:90])
        t = t.replace(old, new)
    path.write_text(t)


# --- worker: extent of the geometry in tile units
BOUNDS = """		// [strassenraumkarte patch] extent of the geometry, see ScratchImages
		for (const ring of geometry) for (const p of ring) {
			this.bounds[0] = Math.min(this.bounds[0], p.x);
			this.bounds[1] = Math.min(this.bounds[1], p.y);
			this.bounds[2] = Math.max(this.bounds[2], p.x);
			this.bounds[3] = Math.max(this.bounds[3], p.y);
		}
"""
edit("maplibre-gl-shared-dev.mjs", [
    ("var FillBucket = class {\n	constructor(options) {\n", "var FillBucket = class {\n	constructor(options) {\n		this.bounds = [Infinity, Infinity, -Infinity, -Infinity];\n"),
    ("var LineBucket = class {\n	constructor(options) {\n", "var LineBucket = class {\n	constructor(options) {\n		this.bounds = [Infinity, Infinity, -Infinity, -Infinity];\n"),
    ("	addFeature(feature, geometry, index, canonical, imagePositions, subdivisionGranularity) {\n		for (const polygon of classifyRings$1(geometry, EARCUT_MAX_RINGS$1)) {\n",
     "	addFeature(feature, geometry, index, canonical, imagePositions, subdivisionGranularity) {\n" + BOUNDS + "		for (const polygon of classifyRings$1(geometry, EARCUT_MAX_RINGS$1)) {\n"),
    ("	addFeature(feature, geometry, index, canonical, imagePositions, dashPositions, subdivisionGranularity) {\n",
     "	addFeature(feature, geometry, index, canonical, imagePositions, dashPositions, subdivisionGranularity) {\n" + BOUNDS),
])

# --- renderer
path = dist / "maplibre-gl-dev.mjs"
t = path.read_text()
start = t.index("/**\n* Partial line-layer-opacity\n")
end = t.index("/**\n* [strassenraumkarte patch] Is the layer drawn through an offscreen image?")
t = t[:start] + r'''/**
* [strassenraumkarte patch] Offscreen images for layers that are composited as a whole. `samples` 0: not
* multisampled. The drawing goes to `framebuffer`; `resolve` copies a multisampled one into `texture`.
*/
var ScratchImages = class {
	constructor(painter) {
		this.painter = painter;
		this.free = [];
	}
	acquire(width, height, samples, stencil) {
		const found = this.free.findLastIndex((i) => i.width === width && i.height === height && i.samples === samples && i.stencil === stencil);
		const image = found < 0 ? this.create(width, height, samples, stencil) : this.free.splice(found, 1)[0];
		image.resolved = false;
		return image;
	}
	release(image) {
		this.free.push(image);
		// At most about two and a half screens of multisampled images.
		let budget = this.painter.width * this.painter.height * 90;
		for (let i = this.free.length - 1; i >= 0; i--) {
			budget -= this.free[i].bytes;
			if (budget < 0) this.delete(this.free.splice(i, 1)[0]);
		}
	}
	create(width, height, samples, stencil) {
		const { context } = this.painter;
		const { gl } = context;
		const texture = gl.createTexture();
		context.activeTexture.set(gl.TEXTURE0);
		gl.bindTexture(gl.TEXTURE_2D, texture);
		gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
		gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
		gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
		gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
		gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, width, height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
		const textureFramebuffer = gl.createFramebuffer();
		context.bindFramebuffer.set(textureFramebuffer);
		gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texture, 0);
		const renderbuffers = [];
		const attach = (attachment, format) => {
			const buffer = gl.createRenderbuffer();
			context.bindRenderbuffer.set(buffer);
			gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, format, width, height);
			gl.framebufferRenderbuffer(gl.FRAMEBUFFER, attachment, gl.RENDERBUFFER, buffer);
			context.bindRenderbuffer.set(null);
			renderbuffers.push(buffer);
		};
		let framebuffer = textureFramebuffer;
		if (samples) {
			framebuffer = gl.createFramebuffer();
			context.bindFramebuffer.set(framebuffer);
			attach(gl.COLOR_ATTACHMENT0, gl.RGBA8);
		}
		if (stencil) attach(gl.DEPTH_STENCIL_ATTACHMENT, gl.DEPTH24_STENCIL8);
		return { width, height, samples, stencil, texture, textureFramebuffer, framebuffer, renderbuffers, bytes: width * height * 4 * (1 + samples + (stencil ? Math.max(1, samples) : 0)) };
	}
	resolve(image) {
		if (!image.samples || image.resolved) return;
		const { context } = this.painter;
		const { gl } = context;
		gl.bindFramebuffer(gl.READ_FRAMEBUFFER, image.framebuffer);
		gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, image.textureFramebuffer);
		gl.blitFramebuffer(0, 0, image.width, image.height, 0, 0, image.width, image.height, gl.COLOR_BUFFER_BIT, gl.NEAREST);
		gl.invalidateFramebuffer(gl.READ_FRAMEBUFFER, [gl.COLOR_ATTACHMENT0, gl.DEPTH_STENCIL_ATTACHMENT]);
		context.bindFramebuffer.dirty = true;
		image.resolved = true;
	}
	delete(image) {
		const { gl } = this.painter.context;
		gl.deleteTexture(image.texture);
		gl.deleteFramebuffer(image.textureFramebuffer);
		if (image.framebuffer !== image.textureFramebuffer) gl.deleteFramebuffer(image.framebuffer);
		for (const buffer of image.renderbuffers) gl.deleteRenderbuffer(buffer);
	}
	destroy() {
		for (const image of this.free.splice(0)) this.delete(image);
	}
};
/**
* [strassenraumkarte patch] The part of the screen (0 to 1, from the lower left) that `layers` paint, `margin` device
* px wider. Null: nothing. Symbols, unusual projections and group members with own effects count as the whole screen.
*/
function contentBounds(painter, layers, coords, margin) {
	const { transform, width, height } = painter;
	const out = [Infinity, Infinity, -Infinity, -Infinity];
	const all = [0, 0, 1, 1];
	for (const layer of layers) {
		if (layer.source !== layers[0].source || layers.length > 1 && hasLayerEffect(layer)) return all;
		const tileManager = painter.style.tileManagers[layer.source];
		// Miter joins and square caps reach beyond half the line width.
		const spread = layer.type === "line" ? 2 : 1;
		for (const coord of coords) {
			const bucket = tileManager.getTile(coord)?.getBucket(layer);
			if (!bucket) continue;
			if (!bucket.bounds || painter.style.map.terrain || painter.style.projection?.transitionState > 0) return all;
			const [x0, y0, x1, y1] = bucket.bounds.map((v) => clamp(v, 0, EXTENT));
			const m = transform.getProjectionData({ overscaledTileID: coord, applyGlobeMatrix: true, applyTerrainMatrix: true }).mainMatrix;
			const radius = layer.queryRadius(bucket) * painter.pixelRatio * spread;
			for (const [x, y] of [[x0, y0], [x1, y0], [x0, y1], [x1, y1]]) {
				const w = m[3] * x + m[7] * y + m[15];
				if (w <= 0) return all;
				// Lines get wider towards the viewer when the map is tilted.
				const reach = radius * Math.max(1, transform.cameraToCenterDistance / w) + margin + 2;
				const px = ((m[0] * x + m[4] * y + m[12]) / w + 1) / 2;
				const py = ((m[1] * x + m[5] * y + m[13]) / w + 1) / 2;
				out[0] = Math.min(out[0], px - reach / width);
				out[1] = Math.min(out[1], py - reach / height);
				out[2] = Math.max(out[2], px + reach / width);
				out[3] = Math.max(out[3], py + reach / height);
			}
		}
	}
	const clipped = out.map((v) => clamp(v, 0, 1));
	return clipped[0] < clipped[2] && clipped[1] < clipped[3] ? clipped : null;
}
/**
* Partial line-layer-opacity
* render the whole layer to a scratch image, then composite with `layerOpacity`.
* Applies opacity uniformly to the layer instead of accumulating alpha across overlapping segments.
* [strassenraumkarte patch] `blur` (CSS px) and `shift` (device px) say how far the result reaches beyond the content;
* `fine`: keep the display's resolution although the image gets blurred. Null: nothing to draw.
*/
function prepareDrawLayerOpacity(painter, layer, coords, terrain, { layers = [layer], blur = 0, shift = 0, fine = false } = {}) {
	const context = painter.context;
	const compositeTarget = context.bindFramebuffer.get();
	const compositeViewport = [...context.viewport.get()];
	const margin = shift + (blur > 0 ? layerBlurKernel(blur, painter.pixelRatio).reach : 0);
	const bounds = contentBounds(painter, layers, coords, margin);
	if (!bounds) return null;
	const [vx, vy, vw, vh] = compositeViewport;
	// One px per CSS px if the image gets blurred, and for all images while the map moves.
	const coarse = blur > 0 && !fine || painter.options.moving && !terrain;
	const scale = coarse ? Math.min(1, painter.width / painter.pixelRatio / vw) : 1;
	const full = [Math.round(vw * scale), Math.round(vh * scale)];
	// Few different sizes, so that the pool can reuse images.
	const span = (from, to, size) => {
		const step = 4 * Math.ceil(size / 16);
		const start = Math.floor(from * size / 4) * 4;
		const length = Math.min(size, Math.ceil((Math.ceil(to * size) - start) / step) * step);
		return [Math.min(start, size - length), length];
	};
	const [x, width] = span(bounds[0], bounds[2], full[0]);
	const [y, height] = span(bounds[1], bounds[3], full[1]);
	painter.canvasSamples ??= context.gl.getContextAttributes()?.antialias ? Math.min(4, context.gl.getParameter(context.gl.MAX_SAMPLES)) : 0;
	const image = painter.scratchImages.acquire(width, height, layers.every((l) => l.type === "symbol") ? 0 : painter.canvasSamples, true);
	context.bindFramebuffer.set(image.framebuffer);
	context.viewport.set([0, 0, width, height]);
	context.clear({
		color: Color.transparent,
		depth: 1,
		stencil: 0
	});
	context.viewport.set([-x, -y, ...full]);
	painter.currentStencilSource = void 0;
	painter.renderTileClippingMasks(layer, coords, terrain);
	return {
		image,
		scale,
		pixelRatio: painter.pixelRatio * full[0] / painter.width,
		compositeTarget,
		compositeViewport,
		compositeRect: [vx + Math.round(x / scale), vy + Math.round(y / scale), Math.round(width / scale), Math.round(height / scale)]
	};
}
/** [strassenraumkarte patch] Back to the target of the composite, and the image back to the pool. */
function finishLayerOpacity(painter, { image, compositeTarget, compositeViewport }) {
	painter.context.bindFramebuffer.set(compositeTarget);
	painter.context.viewport.set(compositeViewport);
	painter.currentStencilSource = void 0;
	painter.scratchImages.release(image);
}
/** [strassenraumkarte patch] QGIS blur of `radius` CSS px; `reach`: how far it spreads in px of the image. */
function layerBlurKernel(radius, pixelRatio) {
	// QgsImageOperation::gaussianBlur: sigma = radius / 3, 16 taps up to 3 sigma.
	if (radius > 16.5) return { tapSpacing: radius * pixelRatio / 16, decay: 0, reach: radius * pixelRatio };
	// QgsImageOperation::stackBlur: share of the new pixel per radius, in sixteenths.
	const table = [16, 14, 10, 8, 6, 5, 5, 4, 3, 3, 3, 3, 2, 2, 2, 2, 2, 2];
	const low = Math.floor(radius);
	const share = (table[low] + (table[low + 1] - table[low]) * (radius - low)) / 16;
	const decay = Math.max(1e-4, Math.pow(1 - share, 1 / pixelRatio));
	return { tapSpacing: 1, decay, reach: Math.min(97, Math.log(0.003) / Math.log(decay) + 2) };
}
/**
* [strassenraumkarte patch] Composite the scratch image with the QGIS blur of `blur` CSS px: a horizontal pass, then a
* vertical one onto the composite target with opacity + blend mode. Coarser images are blurred completely first and
* then enlarged. `mode` combines the blurred alpha `b` with the unblurred layer `S` in the last pass:
* (b is taken relative to the alpha of S, so per-feature opacity does not shade the interior)
*   inner-edge: S·(1 − b)   — strongest at the shape edge, gone ~radius inside (inner shadow/glow)
*   inside: the blurred image where S has colour (shapeburst)
*/
function drawLayerBlur(painter, opacity, blur, target, layer, colorMode, mode, offset = [0, 0], tint = [0, 0, 0, 0]) {
	const context = painter.context;
	const gl = context.gl;
	const { image, pixelRatio } = target;
	const { width, height } = image;
	const pool = painter.scratchImages;
	pool.resolve(image);
	const { tapSpacing, decay } = layerBlurKernel(blur, pixelRatio);
	const shift = [offset[0] * pixelRatio / width, offset[1] * pixelRatio / height];
	const pass = (from, step, passOpacity, passColorMode, passMode, passShift) => {
		context.activeTexture.set(gl.TEXTURE1);
		gl.bindTexture(gl.TEXTURE_2D, image.texture);
		context.activeTexture.set(gl.TEXTURE0);
		gl.bindTexture(gl.TEXTURE_2D, from.texture);
		painter.useProgram("layerBlur").draw(context, gl.TRIANGLES, DepthMode.disabled, StencilMode.disabled, passColorMode, CullFaceMode.disabled, layerBlurUniformValues(passOpacity, 0, step, passMode, passShift, tint, decay), null, null, layer.id, painter.viewportBuffer, painter.quadTriangleIndexBuffer, painter.viewportSegments, layer.paint, painter.transform.zoom);
	};
	const into = (scratch) => {
		context.bindFramebuffer.set(scratch.framebuffer);
		context.viewport.set([0, 0, width, height]);
		context.clear({ color: Color.transparent });
		return scratch;
	};
	const horizontal = into(pool.acquire(width, height, 0, false));
	pass(image, [tapSpacing / width, 0], 1, ColorMode.unblended, 0, [0, 0]);
	const last = [horizontal, [0, tapSpacing / height]];
	if (target.scale === 1) {
		context.bindFramebuffer.set(target.compositeTarget);
		context.viewport.set(target.compositeRect);
		pass(...last, opacity, colorMode, layerBlurModes[mode] || 0, shift);
	} else {
		const blurred = into(pool.acquire(width, height, 0, false));
		pass(...last, 1, ColorMode.unblended, layerBlurModes[mode] || 0, shift);
		compositeImage(painter, blurred, opacity, target, layer, colorMode);
		pool.release(blurred);
	}
	pool.release(horizontal);
}
function compositeImage(painter, image, opacity, target, layer, colorMode) {
	const context = painter.context;
	const gl = context.gl;
	context.bindFramebuffer.set(target.compositeTarget);
	context.viewport.set(target.compositeRect);
	context.activeTexture.set(gl.TEXTURE0);
	gl.bindTexture(gl.TEXTURE_2D, image.texture);
	painter.useProgram("layerOpacity").draw(context, gl.TRIANGLES, DepthMode.disabled, StencilMode.disabled, colorMode, CullFaceMode.disabled, layerOpacityUniformValues(opacity, 0), null, null, layer.id, painter.viewportBuffer, painter.quadTriangleIndexBuffer, painter.viewportSegments, layer.paint, painter.transform.zoom);
}
/**
* [strassenraumkarte patch] `fill-shadow-*`: drop shadow cast by the layer. Its blurred alpha, tinted, shifted by
* `translate` (CSS px, map-anchored) and multiplied onto the composite target.
*/
function drawLayerShadow(painter, layer, coords, renderOptions, terrain) {
	const blur = layer.paint.get("fill-shadow-blur");
	const translate = layer.paint.get("fill-shadow-translate");
	const target = prepareDrawLayerOpacity(painter, layer, coords, terrain, { blur, shift: Math.hypot(...translate) * painter.pixelRatio });
	if (!target) return;
	drawFillAndOutline(painter, painter.style.tileManagers[layer.source], layer, coords, renderOptions);
	const angle = -painter.transform.bearingInRadians;
	const sinA = Math.sin(angle);
	const cosA = Math.cos(angle);
	const { r, g, b, a } = layer.paint.get("fill-shadow-color");
	const colorMode = painter._showOverdrawInspector || painter.layerGroup ? painter.colorModeForRenderPass() : ColorMode.layerBlend.multiply;
	drawLayerBlur(painter, layer.paint.get("fill-shadow-opacity"), blur, target, layer, colorMode, "shadow", [translate[0] * cosA - translate[1] * sinA, -(translate[0] * sinA + translate[1] * cosA)], [r, g, b, a]);
	finishLayerOpacity(painter, target);
	painter.renderTileClippingMasks(layer, coords, terrain);
}
''' + t[end:]
start = t.index("function drawLayerOpacity(painter, opacity, prepareDrawLayerOpacityResult,")
end = t.index("//#endregion", start)
t = t[:start] + '''function drawLayerOpacity(painter, opacity, target, layer, blend, blur, blurMode) {
	const colorMode = !painter._showOverdrawInspector && !painter.layerGroup && ColorMode.layerBlend[blend] || painter.colorModeForRenderPass();
	if (blur > 0) drawLayerBlur(painter, opacity, blur, target, layer, colorMode, blurMode);
	else {
		painter.scratchImages.resolve(target.image);
		compositeImage(painter, target.image, opacity, target, layer, colorMode);
	}
	finishLayerOpacity(painter, target);
}
''' + t[end:]
old = """	if (layer.isHidden(zoom)) return false;
	if (layer.metadata?.["layer-group"]) return true;
	const paint"""
assert t.count(old) == 1
t = t.replace(old, """	return !layer.isHidden(zoom) && (!!layer.metadata?.["layer-group"] || hasLayerEffect(layer));
}
function hasLayerEffect(layer) {
	const paint""")
path.write_text(t)

# The outline shaders compare with gl_FragCoord: they need the viewport, not the size of the canvas.
WORLD = '	"u_world": new Uniform2f(context, locations.u_world),\n'
edit("maplibre-gl-dev.mjs", [
    ("const fillOutlineUniforms = (context, locations) => ({\n" + WORLD, "const fillOutlineUniforms = (context, locations) => ({\n" + WORLD.replace("2f", "4f")),
    ("const fillOutlinePatternUniforms = (context, locations) => ({\n" + WORLD, "const fillOutlinePatternUniforms = (context, locations) => ({\n" + WORLD.replace("2f", "4f")),
    ("}\", \"uniform vec2 u_world;uniform vec2 u_fill_translate;layout(location=0) in vec2 a_pos;out vec2 v_pos;", "}\", \"uniform vec4 u_world;uniform vec2 u_fill_translate;layout(location=0) in vec2 a_pos;out vec2 v_pos;"),
    ("}\", \"uniform vec2 u_world;uniform vec2 u_pixel_coord_upper;", "}\", \"uniform vec4 u_world;uniform vec2 u_pixel_coord_upper;"),
    ("v_pos=(gl_Position.xy/gl_Position.w+1.0)/2.0*u_world;", "v_pos=(gl_Position.xy/gl_Position.w+1.0)/2.0*u_world.zw+u_world.xy;", 2),
    ("			const drawingBufferSize = [gl.drawingBufferWidth, gl.drawingBufferHeight];\n			uniformValues = programName === \"fillOutlinePattern\"", "			const drawingBufferSize = painter.context.viewport.get();\n			uniformValues = programName === \"fillOutlinePattern\""),
    # symbols
    ("		const results = prepareDrawLayerOpacity(painter, layer, coords, !!painter.style.map.terrain);\n		drawSymbols(", "		const results = prepareDrawLayerOpacity(painter, layer, coords, !!painter.style.map.terrain);\n		if (!results) return;\n		drawSymbols("),
    # lines
    ("		const results = prepareDrawLayerOpacity(painter, layer, coords, useTerrain);\n", "		const results = prepareDrawLayerOpacity(painter, layer, coords, useTerrain, { blur: layerBlur, fine: layerBlurMode !== \"normal\" });\n		if (!results) return;\n"),
    # fills
    ("""		const results = prepareDrawLayerOpacity(painter, layer, coords, !!painter.style.map.terrain);
		drawFillAndOutline(painter, tileManager, layer, coords, renderOptions);
		if (shadowOpacity > 0) drawLayerShadow(painter, results, layer, layer.paint.get("fill-shadow-color"), shadowOpacity, layer.paint.get("fill-shadow-blur"), layer.paint.get("fill-shadow-translate"));
""", """		const terrain = !!painter.style.map.terrain;
		if (shadowOpacity > 0) drawLayerShadow(painter, layer, coords, renderOptions, terrain);
		if (layerOpacity === 1 && layerBlend === "normal" && !(layerBlur > 0)) {
			drawFillAndOutline(painter, tileManager, layer, coords, renderOptions);
			return;
		}
		const results = prepareDrawLayerOpacity(painter, layer, coords, terrain, { blur: layerBlur, fine: layerBlurMode !== "normal" });
		if (!results) return;
		drawFillAndOutline(painter, tileManager, layer, coords, renderOptions);
"""),
    # groups
    ("			this.withLayerGroupFbo(() => drawLayerOpacity(this, open.opacity ?? 1, open.target, open.layer, open.blend ?? \"normal\", (open.blur ?? 0) * Math.pow(2, this.transform.zoom - 20), \"normal\"));\n",
     "			drawLayerOpacity(this, open.opacity ?? 1, open.target, open.layer, open.blend ?? \"normal\", open.radius, \"normal\");\n"),
    ("""		if (!coords?.some((coord) => tileManager.getTile(coord).getBucket(layer))) return;
		const target = this.withLayerGroupFbo(() => prepareDrawLayerOpacity(this, layer, coords, false));
		this.layerGroup = { ...next, layer, target };
	}
	withLayerGroupFbo(draw) {
		const own = this.layerOpacityFbo;
		this.layerOpacityFbo = this.layerGroupFbo;
		try {
			return draw();
		} finally {
			this.layerGroupFbo = this.layerOpacityFbo;
			this.layerOpacityFbo = own;
		}
	}
""", """		if (!coords?.some((coord) => tileManager.getTile(coord).getBucket(layer))) return;
		const layers = [];
		for (let i = this.currentLayer; i < this.style._order.length; i++) {
			const member = this.style._layers[this.style._order[i]];
			if (member.metadata?.["layer-group"]?.id !== next.id) break;
			if (!member.isHidden(this.transform.zoom)) layers.push(member);
		}
		const radius = (next.blur ?? 0) * Math.pow(2, this.transform.zoom - 20);
		const target = prepareDrawLayerOpacity(this, layer, coords, false, { layers, blur: radius });
		this.layerGroup = target ? { ...next, radius, layer, target } : null;
	}
"""),
    ("		this.layerGroupFbo = null;\n		this.layerGroup = null;\n		this.layerOpacityFbo = null;\n		this._tileTextures", "		this.scratchImages = new ScratchImages(this);\n		this.layerGroup = null;\n		this._tileTextures"),
    ("		this.layerOpacityFbo?.destroy();\n		this.layerGroupFbo?.destroy();\n		this.layerGroupFbo = null;\n		this.layerGroupFbo = null;\n		this.layerGroup = null;\n		this.layerOpacityFbo = null;\n		this.layerBlurFbo?.destroy();\n		this.layerBlurFbo = null;\n", "		this.scratchImages.destroy();\n		this.layerGroup = null;\n"),
])
print("ok")
