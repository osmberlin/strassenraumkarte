#!/usr/bin/env python3
"""Two renderer changes without new style properties.

1. Multisampled offscreen images. With `canvasContextAttributes: {antialias: true}` the canvas is
   multisampled, but the images behind layer opacity, blend, blur, shadows and groups were not.
   Now both are, so fills get exact edges with `fill-antialias: false` (the outline that MapLibre
   draws instead makes every area half a pixel larger).
2. The blur kernel of QGIS. Its "stack blur" (radius up to 16 px) is a recursive filter, i.e. a
   two-sided exponential with a sharp core and long tails; above that QGIS uses a Gaussian with
   sigma = radius / 3.

Usage, from vector/: bun patch maplibre-gl@6.0.0, run this, bun patch --commit node_modules/maplibre-gl.
"""
from pathlib import Path

dev = Path("node_modules/maplibre-gl/dist/maplibre-gl-dev.mjs")
text = dev.read_text()


def sub(old, new, count=1):
    global text
    assert text.count(old) == count, (old[:80], text.count(old))
    text = text.replace(old, new)


# --- 1. multisampling
sub("function bindLayerOpacity(painter, width, height) {\n", """/**
* [strassenraumkarte patch] Multisampled twin of the layer scratch FBO, used when the canvas itself
* is multisampled. Drawing goes to the twin; `resolveLayerOpacity` copies it into the texture.
*/
function bindLayerOpacity(painter, width, height) {
	const gl = painter.context.gl;
	bindLayerOpacityTexture(painter, width, height);
	painter.canvasSamples ??= gl.getContextAttributes()?.antialias ? Math.min(4, gl.getParameter(gl.MAX_SAMPLES)) : 0;
	if (!painter.canvasSamples) return;
	const fbo = painter.layerOpacityFbo;
	let twin = fbo.multisampled;
	if (!twin) {
		twin = fbo.multisampled = { framebuffer: gl.createFramebuffer(), color: gl.createRenderbuffer(), depth: gl.createRenderbuffer() };
		const destroy = fbo.destroy.bind(fbo);
		fbo.destroy = () => {
			gl.deleteFramebuffer(twin.framebuffer);
			gl.deleteRenderbuffer(twin.color);
			gl.deleteRenderbuffer(twin.depth);
			destroy();
		};
	}
	painter.context.bindFramebuffer.set(twin.framebuffer);
	if (twin.width !== width || twin.height !== height) {
		painter.context.bindRenderbuffer.set(twin.color);
		gl.renderbufferStorageMultisample(gl.RENDERBUFFER, painter.canvasSamples, gl.RGBA8, width, height);
		gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, twin.color);
		painter.context.bindRenderbuffer.set(twin.depth);
		gl.renderbufferStorageMultisample(gl.RENDERBUFFER, painter.canvasSamples, gl.DEPTH24_STENCIL8, width, height);
		gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_STENCIL_ATTACHMENT, gl.RENDERBUFFER, twin.depth);
		painter.context.bindRenderbuffer.set(null);
		twin.width = width;
		twin.height = height;
	}
	twin.resolved = false;
}
function resolveLayerOpacity(painter) {
	const fbo = painter.layerOpacityFbo;
	const twin = fbo.multisampled;
	if (!twin || twin.resolved) return;
	const gl = painter.context.gl;
	const { width, height } = fbo;
	gl.bindFramebuffer(gl.READ_FRAMEBUFFER, twin.framebuffer);
	gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, fbo.framebuffer);
	gl.blitFramebuffer(0, 0, width, height, 0, 0, width, height, gl.COLOR_BUFFER_BIT, gl.NEAREST);
	painter.context.bindFramebuffer.dirty = true;
	twin.resolved = true;
}
function bindLayerOpacityTexture(painter, width, height) {
""")
sub("""	const { width, height } = painter.layerOpacityFbo;
	const tapSpacing = 3 * (blur * painter.pixelRatio / 2) / 16;
""", """	const { width, height } = painter.layerOpacityFbo;
	resolveLayerOpacity(painter);
	const { tapSpacing, decay } = layerBlurKernel(blur, painter.pixelRatio);
""")
sub("""	context.bindFramebuffer.set(prepareDrawLayerOpacityResult.compositeTarget);
	context.viewport.set(prepareDrawLayerOpacityResult.compositeViewport);
""", """	resolveLayerOpacity(painter);
	context.bindFramebuffer.set(prepareDrawLayerOpacityResult.compositeTarget);
	context.viewport.set(prepareDrawLayerOpacityResult.compositeViewport);
""")

# --- 2. blur kernel
sub("* [strassenraumkarte patch] Composite the layer scratch FBO with a Gaussian blur of\n* `blur` CSS px (QGIS blur radius; σ = radius / 2, kernel cut at 3σ): horizontal pass\n",
    "* [strassenraumkarte patch] Composite the layer scratch FBO with the QGIS blur of\n* `blur` CSS px (see layerBlurKernel): horizontal pass\n")
sub("function drawLayerBlur(", """function layerBlurKernel(radius, pixelRatio) {
	// QgsImageOperation::gaussianBlur: sigma = radius / 3, 16 taps up to 3 sigma.
	if (radius > 16.5) return { tapSpacing: radius * pixelRatio / 16, decay: 0 };
	// QgsImageOperation::stackBlur: share of the new pixel per radius, in sixteenths.
	const table = [16, 14, 10, 8, 6, 5, 5, 4, 3, 3, 3, 3, 2, 2, 2, 2, 2, 2];
	const low = Math.floor(radius);
	const share = (table[low] + (table[low + 1] - table[low]) * (radius - low)) / 16;
	return { tapSpacing: 1, decay: Math.max(1e-4, Math.pow(1 - share, 1 / pixelRatio)) };
}
function drawLayerBlur(""")
sub("layerBlurUniformValues(passOpacity, 0, [stepX, stepY], passMode, passOffset, tint)", "layerBlurUniformValues(passOpacity, 0, [stepX, stepY], passMode, passOffset, tint, decay)")
sub("const layerBlurUniformValues = (opacity, textureUnit, step, mode, offset, tint) => ({", "const layerBlurUniformValues = (opacity, textureUnit, step, mode, offset, tint, decay) => ({\n	\"u_decay\": decay,")
sub("const layerBlurUniforms = (context, locations) => ({\n", "const layerBlurUniforms = (context, locations) => ({\n	\"u_decay\": new Uniform1f(context, locations.u_decay),\n")
sub("* Gaussian over the layer scratch FBO. `u_step` is the tap spacing in UV units.", "* blur over the layer scratch FBO. `u_step` is the tap spacing in UV units, `u_decay` > 0\n* selects the exponential kernel (weight per px of distance).")
sub("uniform vec4 u_tint;in vec2 v_pos;const int TAPS=16;", "uniform vec4 u_tint;uniform float u_decay;in vec2 v_pos;const int TAPS=16;")
sub("for (int i=1;i<=TAPS;i++) {float x=3.0*", "if (u_decay>0.0) {float w1=u_decay;for (int i=0;i<48;i++) {float w2=w1*u_decay;"
    # One fetch between two pixels reads both with the right weights.
    "vec2 o=u_step*(float(2*i+1)+w2/(w1+w2));sum+=(texture(u_image,p+o)+texture(u_image,p-o))*(w1+w2);total+=2.0*(w1+w2);w1=w2*u_decay;if (w1<0.003) break;}} "
    "else for (int i=1;i<=TAPS;i++) {float x=3.0*")
dev.write_text(text)
print("ok")
