#!/usr/bin/env python3
"""Map option `progressiveMovement`: while the map moves, it shows a picture of the map and draws the
next picture over several frames.

Drawing this style takes 40 to 230 ms on a Retina display. A frame that waits for all of it makes the
map jerk. With the option, a movement goes like this:

- the last finished picture is drawn in every frame, shifted and scaled to the current view. The first
  one is a copy of the canvas from the moment the map came to rest;
- the next picture is drawn a few layers per frame, a bit larger than the screen and centred on the place
  that the map will have reached when it is shown (`begin`). The number of layers per frame follows the
  GPU: a fence tells when the last step is done (`ready`);
- where the shown picture does not reach (it moved in from the edge), the plain areas are drawn directly
  in every frame (`draft`), without lines, icons and effects;
- when the map comes to rest, it is drawn completely again, as without the option.

Rotated maps are fine, a map that is being rotated or is tilted uses the normal way, as do 3D layers,
custom layers, terrain and blend modes that MapLibre evaluates in the shader.

Needs `layer-composite`, `layer-group` and `composite-order`.
"""
from patchlib import MAIN, NOTE, TYPES, edit

CLASS = r"""/**
* %(NOTE)s Map option `progressiveMovement`: pictures of the map that are drawn over several frames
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
		this.free = [];
		this.step = 40;
		this.fence = null;
	}
	reset() {
		for (const picture of [this.shown, this.next]) if (picture) this.free.push(picture.fbo);
		this.shown = this.next = null;
	}
	destroy() {
		this.reset();
		for (const fbo of this.free.splice(0)) fbo.destroy();
	}
	/** An offscreen image, bound for drawing. */
	target(width, height, samples) {
		const { context } = this.painter;
		const fbo = context.bindOffscreenTarget(this.free.pop() ?? null, { width, height });
		if (samples) bindMultisampledTwin(context, fbo, samples);
		return fbo;
	}
	usable(style, { data, projectedCamera, terrain }) {
		return data.progressive && data.moving && !data.rotating && projectedCamera.pitch === 0 && !terrain && !data.isRenderingGlobe && !data.showTileBoundaries && !data.showOverdrawInspector && !data.showPadding && !style._order.some((id) => {
			const layer = style._layers[id];
			// A blend mode in the shader copies its backdrop, which is not possible from a multisampled picture.
			const copiesBackdrop = layerBlendsInShader(layer) || isShaderBlend(layer.metadata?.["layer-group"]?.blend);
			return layer.is3D() || layer.type === "custom" || layer.hasOffscreenPass() || copiesBackdrop;
		});
	}
	/** Draws the frame, or returns false if the normal way has to do it. */
	render(style, frameRenderContext) {
		if (!this.usable(style, frameRenderContext)) {
			this.reset();
			return false;
		}
		const { context } = this.painter;
		const { data } = frameRenderContext;
		this.style = style;
		this.frame = frameRenderContext;
		this.camera = frameRenderContext.projectedCamera;
		const { camera } = this;
		if (data.changed) this.changed = true;
		if (this.next && !this.alive(this.next)) {
			this.free.push(this.next.fbo);
			this.next = null;
		}
		const at = (picture) => picture && picture.center.lng === camera.center.lng && picture.center.lat === camera.center.lat && picture.zoom === camera.zoom;
		if (!this.next && (this.changed || !at(this.shown))) this.next = this.begin();
		if (!this.shown) while (this.next) this.advance(Infinity);
		else if (this.next && this.ready()) this.advance(this.step);
		this.show();
		context.setDefault();
		if (this.next) style.map.triggerRepaint();
		return true;
	}
	/** The map rests: keep a copy of the canvas, so that a movement can start at once. */
	keep({ data, projectedCamera: camera, terrain }) {
		const { width, height, context } = this.painter;
		if (!data.progressive || data.moving || data.isRenderingGlobe || terrain || camera.pitch !== 0) return;
		const { gl } = context;
		const fbo = this.target(width, height, 0);
		gl.bindFramebuffer(gl.READ_FRAMEBUFFER, null);
		gl.blitFramebuffer(0, 0, width, height, 0, 0, width, height, gl.COLOR_BUFFER_BIT, gl.NEAREST);
		context.bindFramebuffer.dirty = true;
		this.shown = { fbo, size: [width, height], covered: [new Point(0, 0), new Point(camera.width, camera.height)], camera, center: camera.center, zoom: camera.zoom };
	}
	/** Screen position (CSS px) of a place and back. */
	project(camera, lngLat) {
		return getCameraMath(camera).locationToScreenPoint(camera, this.frame.worldCoordinateHelper, lngLat);
	}
	unproject(camera, x, y) {
		return getCameraMath(camera).screenPointToLocation(camera, this.frame.worldCoordinateHelper, new Point(x, y));
	}
	begin() {
		const { painter, camera, style } = this;
		const { context } = painter;
		const { gl } = context;
		const { center, zoom } = camera;
		const last = this.lastBegin;
		this.lastBegin = { center, zoom };
		this.changed = false;
		const { renderedState, context: cameraContext } = style.map._camera;
		const wider = 1 + 2 * MovingImage.MARGIN;
		let view = resize(renderedState, cameraContext, Math.round(camera.width * wider), Math.round(camera.height * wider), false);
		if (last && this.shown) {
			// It is shown from one drawing time ahead to two.
			const from = this.project(camera, last.center);
			const ahead = (size, v) => size / 2 + clamp$2((size / 2 - v) * 1.5, -size * MovingImage.AHEAD, size * MovingImage.AHEAD);
			view = setCenter(view, cameraContext, this.unproject(camera, ahead(camera.width, from.x), ahead(camera.height, from.y)));
		}
		const own = projectCamera(view, cameraContext);
		const density = Math.min(this.frame.data.pixelRatio, MovingImage.DENSITY);
		const size = [own.width, own.height].map((v) => Math.floor(v * density));
		const coords = {};
		for (const id in style.tileManagers) {
			const tileManager = style.tileManagers[id];
			const ascending = tileManager.getVisibleCoordinates(false);
			coords[id] = { ascending, descending: ascending.slice().reverse(), symbol: tileManager.getVisibleCoordinates(true).reverse() };
		}
		const order = style._order.slice();
		// A display with two px per CSS px needs fewer samples for the same smoothness.
		const samples = Math.min(density >= 2 ? 2 : 4, canvasSamples(context));
		const fbo = this.target(...size, samples);
		const frame = new FrameRenderContext({ ...this.frame, projectedCamera: own, currentPass: "translucent" });
		frame.opaquePassCutoff = 0;
		frame.setDepthRangeFor3D(order.length);
		return { fbo, samples, frame, camera: own, center, zoom, density, size, coords, covered: this.covered(own, coords), order, looks: this.looks(order), layer: 0 };
	}
	looks(order) {
		return order.map((id) => ({ paint: this.style._layers[id].paint, layout: this.style._layers[id].layout }));
	}
	/** Can the picture be finished? A tile that is gone: start again once, after that do without it. */
	alive({ coords, order }) {
		const { style } = this;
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
	/** The part of a picture (in CSS px) for which tiles were loaded. */
	covered(camera, coords) {
		const { width, height } = camera;
		const corners = Object.values(coords).flatMap(({ ascending }) => ascending.map((coord) => this.corners(coord, camera)));
		if (!corners.length) return [new Point(0, 0), new Point(width, height)];
		const from = new Point(Math.max(0, Math.min(...corners.map(([a]) => a.x))), Math.max(0, Math.min(...corners.map(([a]) => a.y))));
		return [from, new Point(Math.max(from.x, Math.min(width, Math.max(...corners.map(([, b]) => b.x)))), Math.max(from.y, Math.min(height, Math.max(...corners.map(([, b]) => b.y)))))];
	}
	corners({ canonical: { x, y, z }, wrap }, camera) {
		return [0, 1].map((d) => this.project(camera, new MercatorCoordinate((x + d) / 2 ** z + wrap, (y + d) / 2 ** z).toLngLat()));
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
		this.step = clamp$2(this.waited > (this.gap ? 2 : 1) ? this.step / 1.5 : this.step * 1.2, 20, this.gap ? 200 : 100);
		return true;
	}
	/** What the shaders know about the frame: that of a picture, or that of the screen. */
	setUniforms({ projectedCamera, data, context }, [width, height]) {
		releaseProjectionUniformBuffers(context);
		updateFrameUniformBuffer(context.frameUniformBuffer, projectedCamera, data);
		setFrameUniformWorldSize(context.frameUniformBuffer, width, height);
	}
	advance(budget) {
		const { painter, next, style } = this;
		const { context } = painter;
		const { gl } = context;
		const { frame } = next;
		frame.data = { ...this.frame.data, pixelRatio: next.density };
		this.setUniforms(frame, next.size);
		const group = frame.layerGroup;
		// The image of the group that the last step left open, or the picture.
		if (group) painter.withLayerGroupFbo(() => {
			context.bindFramebuffer.set((group.image.multisampled ? painter.layerCompositeFbo.twin : painter.layerCompositeFbo).framebuffer);
			context.viewport.set([0, 0, ...group.image.size]);
		});
		else {
			context.bindFramebuffer.set((next.samples ? next.fbo.twin : next.fbo).framebuffer);
			context.viewport.set([0, 0, ...next.size]);
		}
		if (next.layer === 0) context.clear({ color: Color.transparent, depth: 1, stencil: 0 });
		frame.invalidateTileClippingMasks();
		const start = performance.now();
		// The style of the moment in which the picture began, all layers at the same zoom.
		const looks = this.looks(next.order);
		next.order.forEach((id, i) => Object.assign(style._layers[id], next.looks[i]));
		try {
			for (; next.layer < next.order.length && (frame.layerGroup || budget > 0 && (budget === Infinity || performance.now() - start < (this.gap ? 8 : 6))); next.layer++) {
				frame.currentLayer = next.layer;
				const layer = style._layers[next.order[next.layer]];
				const { ascending, descending, symbol } = next.coords[layer.source] ?? {};
				const coords = layer.type === "symbol" ? symbol : descending;
				painter.updateLayerGroup(layer, style, coords, frame);
				if (layer.isHidden(next.zoom)) continue;
				frame.renderTileClippingMasks(layer, ascending);
				painter.renderLayer(painter, style.tileManagers[layer.source], layer, coords, frame);
				budget -= isComposited(layer, next.zoom) ? 8 : 1;
			}
			if (next.layer === next.order.length) {
				painter.updateLayerGroup(null, style, null, frame);
				if (next.samples) resolveMultisampledTwin(context, next.fbo, [0, 0, ...next.size]);
				if (this.shown) this.free.push(this.shown.fbo);
				this.shown = next;
				this.next = null;
				this.restarted = false;
			}
		} finally {
			next.order.forEach((id, i) => Object.assign(style._layers[id], looks[i]));
			this.setUniforms(this.frame, [painter.width, painter.height]);
		}
		if (this.fence) gl.deleteSync(this.fence);
		this.fence = gl.fenceSync(gl.SYNC_GPU_COMMANDS_COMPLETE, 0);
		this.waited = 0;
	}
	/** Where the shown picture does not reach yet: the plain areas only, drawn in each frame. */
	draft(from, to) {
		const { painter, style, camera, frame } = this;
		const { zoom, width, height } = camera;
		const inPicture = (coord) => {
			const [a, b] = this.corners(coord, camera);
			return Math.max(a.x, 0) >= from.x && Math.max(a.y, 0) >= from.y && Math.min(b.x, width) <= to.x && Math.min(b.y, height) <= to.y;
		};
		const coords = {};
		for (const id in style.tileManagers) coords[id] = style.tileManagers[id].getVisibleCoordinates(false).filter((coord) => !inPicture(coord)).reverse();
		frame.invalidateTileClippingMasks();
		frame.isDraft = true;
		frame.opaquePassCutoff = 0;
		frame.currentPass = "translucent";
		for (const [i, id] of style._order.entries()) {
			const layer = style._layers[id];
			const group = layer.metadata?.["layer-group"];
			const plain = isBackgroundStyleLayer(layer) || isFillStyleLayer(layer) && layer.paint.get("fill-layer-opacity") > .5 && layer.paint.get("fill-layer-blend") === "normal" && !layer.paint.get("fill-layer-blur");
			if (!plain || layer.isHidden(zoom) || group && ((group.opacity ?? 1) < .5 || (group.blend ?? "normal") !== "normal" || group.blur)) continue;
			if (layer.source && !coords[layer.source].length) continue;
			frame.currentLayer = i;
			frame.renderTileClippingMasks(layer, coords[layer.source] ?? []);
			painter.renderLayer(painter, style.tileManagers[layer.source], layer, coords[layer.source], frame);
		}
	}
	show() {
		const { painter, shown, camera, frame } = this;
		const { context, width, height } = painter;
		const { gl } = context;
		const ratio = frame.data.pixelRatio;
		context.bindFramebuffer.set(null);
		context.viewport.set([0, 0, width, height]);
		context.clear({ color: Color.transparent, depth: 1, stencil: 0 });
		const corner = (x, y) => this.project(camera, this.unproject(shown.camera, x, y)).mult(ratio);
		const [from, to] = [corner(0, 0), corner(shown.camera.width, shown.camera.height)];
		const [first, last] = shown.covered.map((p) => corner(p.x, p.y));
		const empty = Math.max(first.x / width, first.y / height, 1 - last.x / width, 1 - last.y / height);
		this.gap = empty > .1;
		if (empty > .001) this.draft(first.div(ratio), last.div(ratio));
		// The size of the screen: a scissor box far larger than that is possible after a zoom.
		const box = widenBounds([first.x, height - last.y, last.x - first.x, last.y - first.y].map(Math.round), 0, [0, 0, width, height]);
		if (box[2] === 0 || box[3] === 0) return;
		context.setScissor(box);
		context.activeTexture.set(gl.TEXTURE0);
		shown.fbo.bindColorTexture();
		const place = [from.x, height - to.y, shown.size[0] / (to.x - from.x), shown.size[1] / (to.y - from.y)];
		// At the natural size: whole px, so that the picture stays sharp.
		if (Math.abs(place[2] - 1) < 1e-4) place.splice(0, 2, Math.round(place[0]), Math.round(place[1]));
		frame.useProgram("layerComposite", null, true, ["#define LAYER_SCALED;"]).draw(context, gl.TRIANGLES, DepthMode.disabled, StencilMode.disabled, ColorMode.unblended, CullFaceMode.disabled, layerCompositeUniformValues(1, 0, 1, [0, 0], place, [0, 0, ...shown.size]), null, null, "$moving", painter.viewportBuffer, painter.quadTriangleIndexBuffer, painter.viewportSegments);
		context.setScissor(null);
	}
};
""" % {"NOTE": NOTE}

edit(
    MAIN,
    ("// src/render/painter.ts\n", CLASS + "// src/render/painter.ts\n"),
    ("		this.layerGroupFbo = null;\n		this.layerBlurFbos = [];\n", "		this.layerGroupFbo = null;\n		this.layerBlurFbos = [];\n		this.movingImage = new MovingImage(this);\n"),
    ("		this.layerCompositeFbo?.destroy();\n", "		this.movingImage.destroy();\n		this.layerCompositeFbo?.destroy();\n"),
    ("		frameRenderContext.opaquePassCutoff = 1e400;\n		for (let i = 0;", "		if (this.movingImage.render(style, frameRenderContext)) return;\n		frameRenderContext.opaquePassCutoff = 1e400;\n		for (let i = 0;"),
    ("		if (this.renderToTexture && !data.moving) this.clearRTTPool();\n", "		if (this.renderToTexture && !data.moving) this.clearRTTPool();\n		this.movingImage.keep(frameRenderContext);\n"),
    ("	const layerBlend = layer.paint.get(\"fill-layer-blend\");\n",
     "	if (frameRenderContext.isDraft) return drawFillAndOutline(tileManager, layer, coords, frameRenderContext);\n	const layerBlend = layer.paint.get(\"fill-layer-blend\");\n"),
    ("		this._renderTaskQueue.run(paintStartTimeStamp);\n		if (this._removed) return;\n",
     "		this._renderTaskQueue.run(paintStartTimeStamp);\n		if (this._removed) return;\n		const changed = this._sourcesDirty || this._placementDirty || this._styleDirty;\n"),
    ("			moving: this.isMoving(),\n			fadeDuration,\n", "			moving: this.isMoving(),\n			progressive: this._progressiveMovement,\n			changed,\n			fadeDuration,\n"),
    ("		this.setAnisotropicFilterPitch(resolvedOptions.anisotropicFilterPitch);\n",
     "		this.setAnisotropicFilterPitch(resolvedOptions.anisotropicFilterPitch);\n		this._progressiveMovement = resolvedOptions.progressiveMovement === true;\n"),
)
edit(TYPES, ("  anisotropicFilterPitch?: number | null;\n",
             "  anisotropicFilterPitch?: number | null;\n"
             f"  /** {NOTE} While the map moves, show the last finished picture and draw the next one over several frames. */\n"
             "  progressiveMovement?: boolean;\n"))
