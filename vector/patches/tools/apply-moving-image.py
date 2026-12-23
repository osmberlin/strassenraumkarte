#!/usr/bin/env python3
"""Map option `progressiveMovement`: the map stays fluid while it moves, however much there is to draw.

Before, every frame of a movement drew the whole style. Now a movement shows the last finished picture,
shifted and scaled to the current view, and draws the next one meanwhile, a few layers per frame:

- the next picture is larger than the screen (`MARGIN` on each side) and centred where the map will be
  when it is done, so that no gap shows at the edge;
- its camera is frozen (own copy of the transform). `step` = work per frame, adjusted so that the GPU
  finishes a step within one frame (fence);
- a part of the screen that has no picture yet shows the plain areas only, and the steps are larger;
- it starts again (once) if a tile it uses is gone, and pauses if nothing changes (finger down, map still);
- the frame after the movement is drawn directly, as before, and kept as the first picture of the next one.

Only for the flat map without rotation, terrain, globe and 3D or custom layers; others are drawn as before.

Usage, from vector/: bun patch maplibre-gl@6.0.0 && python3 patches/tools/apply-moving-image.py
  && bun patch --commit node_modules/maplibre-gl
"""
from pathlib import Path

dist = Path("node_modules/maplibre-gl/dist")


def edit(name, subs):
    path = dist / name
    t = path.read_text()
    for old, new in subs:
        assert t.count(old) == 1, (t.count(old), old[:90])
        t = t.replace(old, new)
    path.write_text(t)


CLASS = r'''/**
* [strassenraumkarte patch] Map option `progressiveMovement`: pictures of the map that are drawn over several frames
* while the last finished one is shown.
*/
var MovingImage = class MovingImage {
	static MARGIN = .125;
	static AHEAD = .3;
	static DENSITY = 2;
	constructor(painter) {
		this.painter = painter;
		this.shown = null;
		this.next = null;
		this.step = 40;
		this.fence = null;
	}
	reset() {
		for (const picture of [this.shown, this.next]) if (picture) this.painter.scratchImages.release(picture.image);
		this.shown = this.next = null;
	}
	usable(style, options) {
		const { transform } = this.painter;
		return options.progressive && options.moving && !options.rotating && transform.pitch === 0 && !style.map.terrain && !(style.projection?.transitionState > 0) && !options.showTileBoundaries && !options.showOverdrawInspector && !options.showPadding && !style._order.some((id) => {
			const layer = style._layers[id];
			return layer.is3D() || layer.type === "custom" || layer.hasOffscreenPass();
		});
	}
	/** Draws the frame, or returns false if the normal way has to do it. */
	render(style, options) {
		if (!this.usable(style, options)) {
			this.reset();
			return false;
		}
		const { painter } = this;
		const { context, transform } = painter;
		painter.style = style;
		painter.options = options;
		painter.lineAtlas = style.lineAtlas;
		painter.imageManager = style.imageManager;
		painter.glyphManager = style.glyphManager;
		painter.symbolFadeChange = style.placement.symbolFadeChange(now());
		painter.imageManager.beginFrame();
		for (const id in style.tileManagers) if (style.tileManagers[id].used) style.tileManagers[id].prepare(context);
		if (options.changed) this.changed = true;
		if (this.next && !this.alive(this.next)) {
			painter.scratchImages.release(this.next.image);
			this.next = null;
		}
		if (this.shown && Math.max(...this.shown.size) * 2 ** (transform.zoom - this.shown.zoom) > context.gl.getParameter(context.gl.MAX_VIEWPORT_DIMS)[0]) {
			painter.scratchImages.release(this.shown.image);
			this.shown = null;
		}
		const at = (picture) => picture && picture.center.lng === transform.center.lng && picture.center.lat === transform.center.lat && picture.zoom === transform.zoom;
		if (!this.next && (this.changed || !at(this.shown))) this.next = this.begin();
		if (!this.shown) while (this.next) this.advance(Infinity);
		else if (this.next && this.ready()) this.advance(this.step);
		this.show();
		context.setDefault();
		if (this.next) style.map.triggerRepaint();
		return true;
	}
	/** The map rests: keep a copy of the canvas, so that a movement can start at once. */
	keep(options) {
		const { painter } = this;
		const { context, transform, width, height } = painter;
		if (!options.progressive || options.moving || transform.pitch !== 0) return;
		const { gl } = context;
		const image = painter.scratchImages.acquire(width, height, 0, false);
		gl.bindFramebuffer(gl.READ_FRAMEBUFFER, null);
		gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, image.textureFramebuffer);
		gl.blitFramebuffer(0, 0, width, height, 0, 0, width, height, gl.COLOR_BUFFER_BIT, gl.NEAREST);
		context.bindFramebuffer.dirty = true;
		this.shown = { image, size: [width, height], covered: [new Point(0, 0), new Point(transform.width, transform.height)], transform: transform.clone(), center: transform.center, zoom: transform.zoom };
	}
	begin() {
		const { painter } = this;
		const { scratchImages, context } = painter;
		const { gl } = context;
		const camera = painter.transform;
		const { center, zoom } = camera;
		const last = this.lastBegin;
		this.lastBegin = { center, zoom };
		this.changed = false;
		const margin = MovingImage.MARGIN;
		const transform = camera.clone();
		transform.resize(Math.round(camera.width * (1 + 2 * margin)), Math.round(camera.height * (1 + 2 * margin)), false);
		if (last && this.shown) {
			// It is shown from one drawing time ahead to two.
			const from = camera.locationToScreenPoint(last.center);
			const ahead = (size, v) => size / 2 + clamp((size / 2 - v) * 1.5, -size * MovingImage.AHEAD, size * MovingImage.AHEAD);
			transform.setCenter(camera.screenPointToLocation(new Point(ahead(camera.width, from.x), ahead(camera.height, from.y))));
		}
		const density = Math.min(painter.pixelRatio, MovingImage.DENSITY);
		const size = [transform.width, transform.height].map((v) => Math.floor(v * density));
		const antialias = gl.getContextAttributes()?.antialias;
		const samples = !antialias ? 0 : Math.min(density >= 2 ? 2 : 4, gl.getParameter(gl.MAX_SAMPLES));
		const coords = {};
		for (const id in painter.style.tileManagers) {
			const tileManager = painter.style.tileManagers[id];
			const ascending = tileManager.getVisibleCoordinates(false);
			coords[id] = { ascending, descending: ascending.slice().reverse(), symbol: tileManager.getVisibleCoordinates(true).reverse() };
		}
		const order = painter.style._order.slice();
		return { transform, center, zoom, density, size, coords, covered: this.covered(transform, coords), order, looks: order.map((id) => ({ paint: painter.style._layers[id].paint, layout: painter.style._layers[id].layout })), stencil: 1, layer: 0, image: scratchImages.acquire(...size, samples, true) };
	}
	/** Can the picture be finished? A tile that is gone: start again once, after that do without it. */
	alive({ coords, order }) {
		const { style } = this.painter;
		if (order.length !== style._order.length || order.some((id, i) => id !== style._order[i] || !style._layers[id])) return false;
		for (const id in coords) {
			if (!style.tileManagers[id]) return false;
			const there = (coord) => style.tileManagers[id].getTile(coord);
			if (coords[id].ascending.every(there) && coords[id].symbol.every(there)) continue;
			if (!this.restarted) {
				this.restarted = true;
				return false;
			}
			for (const list in coords[id]) coords[id][list] = coords[id][list].filter(there);
		}
		return true;
	}
	/** The part of a picture (in its px) for which tiles were loaded. */
	covered(transform, coords) {
		const { width, height } = transform;
		const corners = Object.values(coords).flatMap(({ ascending }) => ascending.map((coord) => this.corners(coord, transform)));
		if (!corners.length) return [new Point(0, 0), new Point(width, height)];
		const from = new Point(Math.max(0, Math.min(...corners.map(([a]) => a.x))), Math.max(0, Math.min(...corners.map(([a]) => a.y))));
		return [from, new Point(Math.max(from.x, Math.min(width, Math.max(...corners.map(([, b]) => b.x)))), Math.max(from.y, Math.min(height, Math.max(...corners.map(([, b]) => b.y)))))];
	}
	corners({ canonical: { x, y, z }, wrap }, transform) {
		return [0, 1].map((d) => transform.locationToScreenPoint(new MercatorCoordinate((x + d) / 2 ** z + wrap, (y + d) / 2 ** z).toLngLat()));
	}
	/** Has the GPU finished the last step? */
	ready() {
		if (!this.fence) return true;
		const { gl } = this.painter.context;
		this.waited++;
		if (gl.clientWaitSync(this.fence, 0, 0) === gl.TIMEOUT_EXPIRED) return false;
		gl.deleteSync(this.fence);
		this.fence = null;
		// Smooth, unless the shown picture leaves a part of the screen empty: then finish the next one sooner.
		this.step = clamp(this.waited > (this.gap ? 2 : 1) ? this.step / 1.5 : this.step * 1.2, 20, this.gap ? 200 : 100);
		return true;
	}
	advance(budget) {
		const { painter, next } = this;
		const { context, style } = painter;
		const { gl } = context;
		const before = { transform: painter.transform, width: painter.width, height: painter.height, pixelRatio: painter.pixelRatio, nextStencilID: painter.nextStencilID };
		painter.nextStencilID = next.stencil;
		painter.transform = next.transform;
		[painter.width, painter.height] = next.size;
		painter.pixelRatio = next.density;
		context.bindFramebuffer.set(next.image.framebuffer);
		context.viewport.set([0, 0, ...next.size]);
		if (next.layer === 0) context.clear({ color: Color.transparent, depth: 1, stencil: 0 });
		painter.currentStencilSource = void 0;
		painter._showOverdrawInspector = false;
		painter.opaquePassCutoff = 0;
		painter.depthRangeFor3D = [0, 1 - (next.order.length + 2) * painter.numSublayers * painter.depthEpsilon];
		painter.renderPass = "translucent";
		const renderOptions = { isRenderingToTexture: false, isRenderingGlobe: false };
		const start = performance.now();
		// The style of the moment in which the picture began, all layers at the same zoom.
		const looks = next.order.map((id) => ({ paint: style._layers[id].paint, layout: style._layers[id].layout }));
		next.order.forEach((id, i) => Object.assign(style._layers[id], next.looks[i]));
		try {
			for (; next.layer < next.order.length && (painter.layerGroup || budget > 0 && (budget === Infinity || performance.now() - start < (this.gap ? 8 : 6))); next.layer++) {
				painter.currentLayer = next.layer;
				const layer = style._layers[next.order[next.layer]];
				const { ascending, descending, symbol } = next.coords[layer.source] ?? {};
				const coords = layer.type === "symbol" ? symbol : descending;
				painter.updateLayerGroup(layer, style.tileManagers, coords);
				if (layer.isHidden(next.zoom)) continue;
				painter.renderTileClippingMasks(layer, ascending, false);
				painter.renderLayer(painter, style.tileManagers[layer.source], layer, coords, renderOptions);
				budget -= isComposited(layer, next.zoom) ? 8 : 1;
			}
			const done = next.layer === next.order.length;
			if (done) {
				painter.updateLayerGroup(null, style.tileManagers, null);
				painter.scratchImages.resolve(next.image);
				if (this.shown) painter.scratchImages.release(this.shown.image);
				this.shown = next;
				this.next = null;
				this.restarted = false;
			}
		} finally {
			next.stencil = painter.nextStencilID;
			next.order.forEach((id, i) => Object.assign(style._layers[id], looks[i]));
			Object.assign(painter, before);
			painter.currentStencilSource = void 0;
		}
		if (this.fence) gl.deleteSync(this.fence);
		this.fence = gl.fenceSync(gl.SYNC_GPU_COMMANDS_COMPLETE, 0);
		this.waited = 0;
	}
	/** Where the shown picture does not reach yet: the plain areas only, drawn in each frame. */
	draft(from, to) {
		const { painter } = this;
		const { style, transform, context } = painter;
		const { zoom, width, height } = transform;
		const inPicture = (coord) => {
			const [a, b] = this.corners(coord, transform);
			return Math.max(a.x, 0) >= from.x && Math.max(a.y, 0) >= from.y && Math.min(b.x, width) <= to.x && Math.min(b.y, height) <= to.y;
		};
		const coords = {};
		for (const id in style.tileManagers) coords[id] = style.tileManagers[id].getVisibleCoordinates(false).filter((coord) => !inPicture(coord)).reverse();
		painter.currentStencilSource = void 0;
		painter.nextStencilID = 1;
		painter.isDraft = true;
		painter._showOverdrawInspector = false;
		painter.opaquePassCutoff = 0;
		painter.renderPass = "translucent";
		for (const [i, id] of style._order.entries()) {
			const layer = style._layers[id];
			const group = layer.metadata?.["layer-group"];
			const plain = layer.type === "background" || layer.type === "fill" && layer.paint.get("fill-layer-opacity") > .5 && layer.paint.get("fill-layer-blend") === "normal" && !layer.paint.get("fill-layer-blur");
			if (!plain || layer.isHidden(zoom) || group && ((group.opacity ?? 1) < .5 || (group.blend ?? "normal") !== "normal" || group.blur)) continue;
			if (layer.source && !coords[layer.source].length) continue;
			painter.currentLayer = i;
			painter.renderTileClippingMasks(layer, coords[layer.source] ?? [], false);
			painter.renderLayer(painter, style.tileManagers[layer.source], layer, coords[layer.source], { isRenderingToTexture: false, isRenderingGlobe: false });
		}
		painter.isDraft = false;
		painter.currentStencilSource = void 0;
		context.bindFramebuffer.set(null);
	}
	show() {
		const { painter, shown } = this;
		const { context, transform, pixelRatio, width, height } = painter;
		const { gl } = context;
		context.bindFramebuffer.set(null);
		context.viewport.set([0, 0, width, height]);
		context.clear({ color: Color.transparent, depth: 1, stencil: 0 });
		const corner = (x, y) => transform.locationToScreenPoint(shown.transform.screenPointToLocation(new Point(x, y))).mult(pixelRatio);
		const [from, to] = [corner(0, 0), corner(shown.transform.width, shown.transform.height)];
		const [first, last] = shown.covered.map((p) => corner(p.x, p.y));
		const empty = Math.max(first.x / width, first.y / height, 1 - last.x / width, 1 - last.y / height);
		this.gap = empty > .1;
		if (empty > .001) this.draft(first.div(pixelRatio), last.div(pixelRatio));
		gl.enable(gl.SCISSOR_TEST);
		gl.scissor(Math.round(first.x), Math.round(height - last.y), Math.max(0, Math.round(last.x - first.x)), Math.max(0, Math.round(last.y - first.y)));
		context.viewport.set([Math.round(from.x), Math.round(height - to.y), Math.round(to.x - from.x), Math.round(to.y - from.y)]);
		context.activeTexture.set(gl.TEXTURE0);
		gl.bindTexture(gl.TEXTURE_2D, shown.image.texture);
		painter.useProgram("layerOpacity").draw(context, gl.TRIANGLES, DepthMode.disabled, StencilMode.disabled, ColorMode.unblended, CullFaceMode.disabled, layerOpacityUniformValues(1, 0), null, null, "$moving", painter.viewportBuffer, painter.quadTriangleIndexBuffer, painter.viewportSegments);
		gl.disable(gl.SCISSOR_TEST);
		context.viewport.set([0, 0, width, height]);
	}
};
'''

edit("maplibre-gl-dev.mjs", [
    ("var Painter = class Painter {\n", CLASS + "var Painter = class Painter {\n"),
    ("		this.scratchImages = new ScratchImages(this);\n", "		this.scratchImages = new ScratchImages(this);\n		this.movingImage = new MovingImage(this);\n"),
    ("	render(style, options) {\n		this.style = style;\n		this.options = options;\n", "	render(style, options) {\n		if (this.movingImage.render(style, options)) return;\n		this.style = style;\n		this.options = options;\n"),
    ("		this.scratchImages.destroy();\n", "		this.movingImage.reset();\n		this.scratchImages.destroy();\n"),
    ("		if (this.options.showPadding) this.drawFunctions.debugPadding(this);\n		this.context.setDefault();\n", "		if (this.options.showPadding) this.drawFunctions.debugPadding(this);\n		this.movingImage.keep(options);\n		this.context.setDefault();\n"),
    ("	if (opacity.constantOr(1) === 0 || layerOpacity === 0) return;\n	if (layerOpacity < 1", "	if (opacity.constantOr(1) === 0 || layerOpacity === 0) return;\n	if (painter.isDraft) return drawFillAndOutline(painter, tileManager, layer, coords, renderOptions);\n	if (layerOpacity < 1"),
    # the image can be larger than the canvas
    ("		scale(matrix, matrix, [\n			gl.drawingBufferWidth,\n			gl.drawingBufferHeight,\n			0\n		]);\n", "		scale(matrix, matrix, [\n			this.width,\n			this.height,\n			0\n		]);\n"),
    ("		this._renderTaskQueue.run(paintStartTimeStamp);\n		if (this._removed) return;\n", "		this._renderTaskQueue.run(paintStartTimeStamp);\n		if (this._removed) return;\n		const changed = this._sourcesDirty || this._placementDirty || this._styleDirty;\n"),
    ("			moving: this.isMoving(),\n			fadeDuration,\n", "			moving: this.isMoving(),\n			progressive: this._progressiveMovement,\n			changed,\n			fadeDuration,\n"),
    ("		this.setAnisotropicFilterPitch(resolvedOptions.anisotropicFilterPitch);\n", "		this.setAnisotropicFilterPitch(resolvedOptions.anisotropicFilterPitch);\n		this._progressiveMovement = resolvedOptions.progressiveMovement === true;\n"),
])
edit("maplibre-gl.d.ts", [
    ("  anisotropicFilterPitch?: number | null;\n", "  anisotropicFilterPitch?: number | null;\n  /** While the map moves, show the last finished picture and draw the next one over several frames (patch). */\n  progressiveMovement?: boolean;\n"),
])
