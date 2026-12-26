#!/usr/bin/env python3
"""`line-cross-fade`: clean corners. Copies the `line` shader, so it runs after all scripts that change it.

Before, the pieces of a line overlapped on the inner side of a corner and their opacity added up, and the
fan on the outer side had no true distance to the line: a dark spot with spikes, best seen zoomed out.

- Geometry (only for buckets with this property): every piece is a plain rectangle, and the outer side of
  a corner is a sector around the point of the corner. The lowest bit of `a_data.z`, which MapLibre leaves
  free, marks the vertices of a sector.
- Shader `lineCrossFade`: the fade follows the true distance to the line.
- Overlaps: the nearest piece wins. The layer is drawn twice: first only the distance into the depth
  buffer, then the colour where the distance is the smallest. The depths fill the gap between this layer
  and the next one (3/65536 = 768 steps of a 24 bit buffer), so other layers are not affected. The colour
  pass writes one step less than the first pass: of two pieces with the same distance only one is drawn.
  This needs no offscreen image. Frame times on our map: no difference to a plain line.
"""
import re

from patchlib import MAIN, NOTE, WORKER, edit

# --- Geometry: made in the worker
edit(
    WORKER,
    # Layers with and without the property have different geometry: never the same bucket.
    ("	for (const k of refProperties) key += `/${stringify$1(layer[k])}`;\n	return key;",
     "	for (const k of refProperties) key += `/${stringify$1(layer[k])}`;\n"
     "	if (layer.type === \"line\" && hasCrossFade((name) => layer.paint?.[name])) key += \"/cross-fade\";\n	return key;"),
    ("		const segment = this.bucket.segments.prepareSegment(len * 10, this.bucket.layoutVertexArray, this.bucket.indexArray);\n		let currentVertex;\n		let prevVertex;",
     "		const crossFade = this.bucket.layers[0].hasCrossFade();\n"
     "		const segment = this.bucket.segments.prepareSegment(len * (crossFade ? 24 : 10), this.bucket.layoutVertexArray, this.bucket.indexArray);\n		let currentVertex;\n		let prevVertex;"),
    ("			const lineTurnsLeft = prevNormal.x * nextNormal.y - prevNormal.y * nextNormal.x > 0;\n",
     "			const lineTurnsLeft = prevNormal.x * nextNormal.y - prevNormal.y * nextNormal.x > 0;\n"
     "			if (crossFade && prevVertex && nextVertex) {\n"
     "				this.updateDistance(prevVertex, currentVertex);\n"
     "				if (i > first) this.addCurrentVertex(currentVertex, prevNormal, 0, 0, segment);\n"
     "				this.addSector(currentVertex, prevNormal, nextNormal, lineTurnsLeft, segment);\n"
     "				this.e1 = this.e2 = -1;\n"
     "				this.addCurrentVertex(currentVertex, nextNormal, 0, 0, segment);\n"
     "				continue;\n"
     "			}\n"),
    ("	/**\n	* Add two vertices to the buffers.\n	*\n	* @param p - the line vertex to add buffer vertices for\n",
     f"	/** {NOTE} Outer side of a corner for `line-cross-fade`: triangles around the point of the corner. */\n"
     "	addSector(p, from, to, up, segment) {\n"
     "		const angle = Math.atan2(from.x * to.y - from.y * to.x, from.x * to.x + from.y * to.y);\n"
     "		const steps = Math.ceil(Math.abs(angle) * 180 / Math.PI / 12);\n"
     "		if (!steps) return;\n"
     "		const centre = segment.vertexLength;\n"
     "		const side = up ? -1 : 1;\n"
     "		this.e1 = this.e2 = -1;\n"
     "		this.addHalfVertex(p, 0, 0, 0, 0, true, up, segment, true);\n"
     "		for (let i = 0; i <= steps; i++) {\n"
     "			const cos = Math.cos(angle * i / steps) * side, sin = Math.sin(angle * i / steps) * side;\n"
     "			const x = from.x * cos - from.y * sin, y = from.x * sin + from.y * cos;\n"
     "			this.addHalfVertex(p, x, y, x, y, true, up, segment, true);\n"
     "			if (!i) continue;\n"
     "			this.bucket.indexArray.emplaceBack(centre, centre + i, centre + i + 1);\n"
     "			segment.primitiveLength++;\n"
     "		}\n"
     "	}\n"
     "	/**\n	* Add two vertices to the buffers.\n	*\n	* @param p - the line vertex to add buffer vertices for\n"),
    ("	addHalfVertex({ x, y }, extrudeX, extrudeY, offsetX, offsetY, round, up, segment) {\n",
     "	addHalfVertex({ x, y }, extrudeX, extrudeY, offsetX, offsetY, round, up, segment, sector = false) {\n"),
    ("Math.round(EXTRUDE_SCALE * extrudeY) + 128, (linesofarScaled & 63) << 2,",
     "Math.round(EXTRUDE_SCALE * extrudeY) + 128, ((linesofarScaled & 63) << 2) + (sector ? 1 : 0),"),
)

for path in [MAIN, WORKER]:
    edit(
        path,
        ("var LineStyleLayer = class extends StyleLayer {\n",
         f"/** {NOTE} Does a line with these paint values fade across? Not with dashes, patterns and gradients. */\n"
         "const hasCrossFade = (value) => !!value(\"line-cross-fade\") && ![\"line-dasharray\", \"line-pattern\", \"line-gradient\"].some(value);\n"
         "var LineStyleLayer = class extends StyleLayer {\n"),
        ("	_handleSpecialPaintPropertyUpdate(name) {\n		if (name === \"line-gradient\") {",
         f"	/** {NOTE} Its corners need a geometry of their own, see `LineBucketBuilder.addSector`. */\n"
         "	hasCrossFade() {\n"
         "		return hasCrossFade((name) => this._transitionablePaint._values[name].value.value);\n"
         "	}\n"
         "	_paintPropertyRequiresRelayout(name, oldValue, newValue) {\n"
         "		const fades = name === \"line-cross-fade\" || name === \"line-gradient\" && this._transitionablePaint._values[\"line-cross-fade\"].value.value;\n"
         "		return !!fades && !oldValue.value !== !newValue.value;\n"
         "	}\n"
         "	_handleSpecialPaintPropertyUpdate(name) {\n		if (name === \"line-gradient\") {"),
    )

# --- Shader
text = MAIN.read_text()
line = re.search(r'\tline: prepare\("(.*?)", "(.*?)"\),\n', text)
frag, vert = line.groups()
RAMP = "if (u_cross_fade != 0.0) {alpha*=clamp(0.5+0.5*u_cross_fade*v_normal.y,0.0,1.0);}"


def sub(s, old, new):
    assert s.count(old) == 1, (old, s.count(old))
    return s.replace(old, new)


plain = sub(sub(frag, "uniform lowp float u_cross_fade;", ""), RAMP, "")
# `cross_n`: position across the line; in a sector it comes from the distance to the point of the corner.
fade = frag.replace("v_normal", "cross_n")
fade = sub(fade, "in vec2 cross_n;", "in vec2 v_normal;in highp vec2 v_from_line;flat in highp float v_line_offset;flat in float v_sector;uniform highp float u_fade_depth;uniform highp float u_fade_pass;")
fade = sub(fade, "float dist=length(cross_n)*v_width2.s;",
           # Along a piece without the vector: its direction is rounded to 1/63, which left notches at the edge.
           "highp float from_line=v_sector==0.0 && v_normal.x==0.0 ? abs(v_normal.y*v_width2.s+v_line_offset) : length(v_from_line);"
           "vec2 cross_n=v_sector==0.0 ? v_normal : vec2(0.0,(v_sector*from_line-v_line_offset)/v_width2.s);"
           "float dist=length(cross_n)*v_width2.s;")
fade = sub(fade, RAMP.replace("v_normal", "cross_n") + "fragColor=",
           "alpha*=clamp(0.5+0.5*u_cross_fade*cross_n.y,0.0,1.0);if (alpha<=0.0) {discard;}"
           "gl_FragDepth=u_fade_depth+(2.0*min(floor(from_line*4.0),380.0)+u_fade_pass)/16777216.0;fragColor=")
fvert = sub(vert, "out vec2 v_normal;", "out vec2 v_normal;out highp vec2 v_from_line;flat out highp float v_line_offset;flat out float v_sector;")
fvert = sub(fvert, "v_width2=vec2(outset,inset);",
            "v_width2=vec2(outset,inset);v_from_line=dist+offset2;v_line_offset=offset;"
            "v_sector=(a_data.z & 1u)==1u ? normal.y : 0.0;")
MAIN.write_text(text.replace(line.group(0), f'\tline: prepare("{plain}", "{vert}"),\n\tlineCrossFade: prepare("{fade}", "{fvert}"),\n'))

edit(
    MAIN,
    ("const lineUniforms = (context, locations) => ({\n	\"u_cross_fade\": new Uniform1f(context, locations.u_cross_fade),\n",
     "const lineCrossFadeUniforms = (context, locations) => ({\n	\"u_cross_fade\": new Uniform1f(context, locations.u_cross_fade),\n"
     "	\"u_fade_depth\": new Uniform1f(context, locations.u_fade_depth),\n	\"u_fade_pass\": new Uniform1f(context, locations.u_fade_pass),\n"
     "	...lineUniforms(context, locations)\n});\nconst lineUniforms = (context, locations) => ({\n"),
    (f"		// {NOTE} opacity ramp across the line\n		\"u_cross_fade\": layer.paint.get(\"line-cross-fade\"),\n", ""),
    ("	line: lineUniforms,\n", "	line: lineUniforms,\n	lineCrossFade: lineCrossFadeUniforms,\n"),
    # --- Drawing
    ("function drawLineTiles(painter, tileManager, layer, coords, frameRenderContext) {\n"
     "	const depthMode = frameRenderContext.getDepthModeForSublayer(0, DepthMode.ReadOnly);\n"
     "	const colorMode = frameRenderContext.colorModeForRenderPass();\n",
     "function drawLineTiles(painter, tileManager, layer, coords, frameRenderContext, fadePass) {\n"
     f"	// {NOTE} A fading line: first the distances, then the colour of the nearest piece.\n"
     "	const crossFade = layer.hasCrossFade();\n"
     "	if (crossFade && fadePass === undefined) {\n"
     "		for (const pass of [1, 0]) drawLineTiles(painter, tileManager, layer, coords, frameRenderContext, pass);\n"
     "		return;\n"
     "	}\n"
     "	const depthMode = crossFade ? new DepthMode(painter.context.gl.LESS, DepthMode.ReadWrite, [0, 1]) : frameRenderContext.getDepthModeForSublayer(0, DepthMode.ReadOnly);\n"
     "	const colorMode = fadePass ? ColorMode.disabled : frameRenderContext.colorModeForRenderPass();\n"),
    ("	else programId = \"line\";\n", "	else programId = crossFade ? \"lineCrossFade\" : \"line\";\n"),
    ("		} else uniformValues = lineUniformValues(projectedCamera, tile, layer, pixelRatio);\n",
     "		} else uniformValues = lineUniformValues(projectedCamera, tile, layer, pixelRatio);\n"
     "		if (crossFade) Object.assign(uniformValues, {\n"
     "			\"u_cross_fade\": layer.paint.get(\"line-cross-fade\"),\n"
     "			\"u_fade_depth\": 1 - ((1 + frameRenderContext.currentLayer) * NUM_SUBLAYERS + 3) * DEPTH_EPSILON,\n"
     "			\"u_fade_pass\": fadePass\n"
     "		});\n"),
)
