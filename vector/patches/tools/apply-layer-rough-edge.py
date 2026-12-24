#!/usr/bin/env python3
"""`{fill,line}-layer-blur-mode: "rough"`: a hand-drawn, wobbly outline. Prototype for watercolour maps.

The steps of Stamen's Watercolor (https://stamen.com/watercolor-process-3dd5135861fe/) in the last pass of
the blur: mix the blurred layer with noise, cut the result at one half, so that a new sharp outline appears.

- `{fill,line}-layer-roughness` (0 to 0.45): share of the noise. From 0.5 on it would cut holes into an area.
- `{fill,line}-layer-edge-shade` (0 to 1): pigment that gathers at the edge. The distance to the cut
  replaces Stamen's second blur.

The noise repeats every 1024 px at whole zoom levels and is fixed to the ground. Between two zoom levels
the noise of both is mixed. Turning works, tilting does not.
The features must be opaque, because the cut is at half of the full opacity. `*-layer-opacity` works.
Needs `layer-blur` and `fill-shadow` (which calls the same function).
"""
import re

from patchlib import MAIN, NOTE, SPEC_JSON, SPEC_TYPES, TYPES, WORKER, add_property, edit, edit_shader

for kind in ["fill", "line"]:
    add_property(f"{kind}-layer-roughness", f"{kind}-layer-blend", 'Share of the noise in the outline of `"rough"`.', default=0.3, minimum=0, maximum=0.45)
    add_property(f"{kind}-layer-edge-shade", f"{kind}-layer-blend", 'How much darker the edge of `"rough"` gets.', minimum=0, maximum=1)

# One more value for the mode, everywhere it is listed.
for path in [MAIN, WORKER, *SPEC_JSON]:
    text, n = re.subn(r'(\n(\t+)"inside": \{\s*\})(?=\n)', r'\1,\n\2"rough": {}', path.read_text())
    assert n == 2, (path.name, n)
    path.write_text(text)
for path in [TYPES, SPEC_TYPES]:
    text = path.read_text()
    assert text.count('"inner-edge" | "inside"') >= 2, path.name
    path.write_text(text.replace('"inner-edge" | "inside"', '"inner-edge" | "inside" | "rough"'))

HELPERS = (
    "uniform vec2 u_rough;uniform highp vec4 u_noise_at;uniform highp vec4 u_noise_axis;uniform float u_noise_mix;"
    "highp float lattice(highp ivec2 c,int period) {uvec2 q=uvec2((c%period+period)%period);"
    "uint h=q.x*374761393u+q.y*668265263u+uint(period)*1274126177u;h=(h^(h>>13u))*1274126177u;return float((h^(h>>16u))&65535u)/65535.0;}"
    "highp float wave(highp vec2 p,int period) {highp vec2 c=floor(p);highp vec2 f=p-c;f=f*f*f*(f*(f*6.0-15.0)+10.0);ivec2 i=ivec2(c);"
    "return mix(mix(lattice(i,period),lattice(i+ivec2(1,0),period),f.x),mix(lattice(i+ivec2(0,1),period),lattice(i+ivec2(1,1),period),f.x),f.y);}"
    # Around 0.5; wave lengths 32, 16, 8 and 4 px.
    "float noise(highp vec2 p) {return 0.45*wave(p/32.0,32)+0.28*wave(p/16.0,64)+0.17*wave(p/8.0,128)+0.1*wave(p/4.0,256);}"
)
ROUGH = (
    "if (u_mode > 3.5) {highp vec2 d=gl_FragCoord.xy-u_noise_axis.zw;"
    "d=vec2(d.x*u_noise_axis.x+d.y*u_noise_axis.y,d.x*u_noise_axis.y-d.y*u_noise_axis.x);"
    "float n=mix(noise(u_noise_at.xy+d),noise(u_noise_at.zw+2.0*d),u_noise_mix);"
    "n=clamp(0.5+(n-0.5)*2.2,0.0,1.0);"
    "float level=mix(blurred.a,n,u_rough.x);float cover=clamp((level-0.5)/max(fwidth(level),0.001)+0.5,0.0,1.0);"
    "vec4 source=texelFetch(u_source,ivec2(gl_FragCoord.xy),0);"
    "vec3 paint=mix(blurred.rgb/max(blurred.a,0.001),source.rgb/max(source.a,0.001),source.a);"
    "float rim=(1.0-clamp((level-0.5)/(0.5-0.4*u_rough.x),0.0,1.0))*(1.0-smoothstep(0.85,1.0,blurred.a));"
    "paint=pow(paint,vec3(1.0+2.5*u_rough.y*rim*rim));blurred=vec4(paint,1.0)*cover;} else "
)
edit_shader(
    "layerBlur",
    ("uniform float u_decay;", "uniform float u_decay;" + HELPERS),
    ("if (u_mode > 2.5) {", ROUGH + "if (u_mode > 2.5) {"),
)
edit(
    MAIN,
    ('	"u_decay": new Uniform1f(context, locations.u_decay)\n', """	"u_decay": new Uniform1f(context, locations.u_decay),
	"u_rough": new Uniform2f(context, locations.u_rough),
	"u_noise_at": new Uniform4f(context, locations.u_noise_at),
	"u_noise_axis": new Uniform4f(context, locations.u_noise_axis),
	"u_noise_mix": new Uniform1f(context, locations.u_noise_mix)
"""),
    ('	"shadow": 3\n', '	"shadow": 3,\n	"rough": 4\n'),
    ("const layerBlurUniformValues = (opacity, mode, step, offset, bounds, tint, decay) => ({\n", f"""/** {NOTE} Fixes the noise of the mode "rough" to the ground: two zoom levels and the share of the upper one. */
const roughEdgeUniformValues = (layer, camera, height, pixelRatio) => {{
	const level = Math.floor(camera.zoom);
	const part = camera.zoom - level;
	const {{ x, y }} = MercatorCoordinate.fromLngLat(camera.center);
	const at = (zoom) => [x, y].map((v) => v * 512 * 2 ** zoom % 1024);
	const scale = 1 / (pixelRatio * 2 ** part);
	const angle = camera.bearingInRadians;
	return {{
		"u_rough": [layer.paint.get(`${{layer.type}}-layer-roughness`), layer.paint.get(`${{layer.type}}-layer-edge-shade`)],
		"u_noise_at": [...at(level), ...at(level + 1)],
		"u_noise_axis": [Math.cos(angle) * scale, Math.sin(angle) * scale, camera.centerPoint.x * pixelRatio, height - camera.centerPoint.y * pixelRatio],
		"u_noise_mix": part
	}};
}};
const noRoughEdge = {{ "u_rough": [0, 0], "u_noise_at": [0, 0, 0, 0], "u_noise_axis": [0, 0, 0, 0], "u_noise_mix": 0 }};
const layerBlurUniformValues = (opacity, mode, step, offset, bounds, tint, decay, rough = noRoughEdge) => ({{
	...rough,
"""),
    ("	const lastOffset = offset.map((v) => v * pixelRatio);\n", """	const lastOffset = offset.map((v) => v * pixelRatio);
	const rough = mode === "rough" ? roughEdgeUniformValues(layer, frameRenderContext.projectedCamera, size[1], pixelRatio) : undefined;
"""),
    ("const pass = (from, step, passOpacity, passMode, passOffset, colorMode) => {", "const pass = (from, step, passOpacity, passMode, passOffset, colorMode, rough) => {"),
    ("layerBlurUniformValues(passOpacity, passMode, step, passOffset, bounds, tint, decay)", "layerBlurUniformValues(passOpacity, passMode, step, passOffset, bounds, tint, decay, rough)"),
    ("		pass(...last, opacity, layerBlurModes[mode], lastOffset, colorMode);\n", "		pass(...last, opacity, layerBlurModes[mode], lastOffset, colorMode, rough);\n"),
    ("		pass(...last, 1, layerBlurModes[mode], lastOffset, ColorMode.unblended);\n", "		pass(...last, 1, layerBlurModes[mode], lastOffset, ColorMode.unblended, rough);\n"),
)
