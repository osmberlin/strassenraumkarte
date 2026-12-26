#!/usr/bin/env python3
"""`fill-pattern-origin-x` / `fill-pattern-origin-y` (data-driven): where a fill pattern starts.

QGIS starts (and rotates) a texture at the top left corner of the feature. The origin is given
as the position inside its zoom-14 tile (0..1, x to the right, y down); -1 = off. Relative to
such a block float32 is exact enough, and features up to ~700 m need no other information.
A rotated pattern gets its pivot there too, which removes its seams at tile edges.
"""
from patchlib import MAIN, NOTE, add_property, edit, edit_shader

for axis in "xy":
    add_property(f"fill-pattern-origin-{axis}", "fill-pattern-rotate", "Start of the pattern inside its zoom-14 tile, 0..1; -1 = off.", default=-1, data_driven=True)

define = "#pragma maplibre: define mediump float pattern_rotate\\n"
init = "#pragma maplibre: initialize mediump float pattern_rotate\\n"
names = ["pattern_origin_x", "pattern_origin_y"]
ground = "if (u_pattern_ground > 0.0) {vec2 ground_size="
for program in ["fillPattern", "fillOutlinePattern"]:
    edit_shader(
        program,
        (define, define + "".join(f"#pragma maplibre: define highp float {n}\\n" for n in names)),
        (init, init + "".join(f"#pragma maplibre: initialize highp float {n}\\n" for n in names)),
        ("uniform float u_pattern_ground;", "uniform float u_pattern_ground;uniform highp vec4 u_pattern_block;"),
        (ground,
         "if (pattern_origin_x >= 0.0) {"
         # The nearest block is chosen for the tile centre, so a tile never tears.
         "highp vec2 origin_b=u_pattern_block.xy-vec2(pattern_origin_x,pattern_origin_y);"
         "highp vec2 origin_c=origin_b+4096.0*u_pattern_block.z;"
         "highp vec2 origin_p=(origin_b-floor(origin_c+0.5)+u_pattern_block.z*a_pos)*u_pattern_block.w;"
         "float origin_r=radians(pattern_rotate);float origin_cos=cos(origin_r);float origin_sin=sin(origin_r);"
         "origin_p=vec2(origin_cos*origin_p.x+origin_sin*origin_p.y,-origin_sin*origin_p.x+origin_cos*origin_p.y);"
         "v_pos_a=origin_p/(u_pattern_ground > 0.0 ? u_pattern_ground*display_size_b : fromScale*display_size_a);"
         "v_pos_b=u_pattern_ground > 0.0 ? v_pos_a : origin_p/(toScale*display_size_b);"
         "} else " + ground),
    )

uniform = '	"u_pattern_ground": new Uniform1f(context, locations.u_pattern_ground),\n'
value = '	"u_pattern_ground": patternGroundScale(projectedCamera, layer),\n'
edit(
    MAIN,
    (uniform, uniform + '	"u_pattern_block": new Uniform4f(context, locations.u_pattern_block),\n', 2),
    (value, value + '	"u_pattern_block": patternBlock(projectedCamera, tile),\n'),
    ("const fillPatternUniformValues = ", f"""/**
* {NOTE} `fill-pattern-origin-*`: the tile inside its zoom-14 tile (x, y), tile units → blocks,
* blocks → px at the integer zoom.
*/
const patternBlock = (projectedCamera, tile) => {{
	const {{ x, y, z }} = tile.tileID.canonical;
	const size = Math.pow(2, 14 - z);
	return [(x * size) % 1, (y * size) % 1, size / EXTENT, 512 * Math.pow(2, projectedCamera.tileZoom - 14)];
}};
const fillPatternUniformValues = """),
)
