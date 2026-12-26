#!/usr/bin/env python3
"""`fill-pattern-nearest` (0 or 1): draw a pattern at its natural size without interpolation.

QGIS paints textures as a Qt brush: the image is resized to whole pixels once and then sampled
without smoothing, also when it is rotated. At other scales (between two integer zooms, tilted
map) the shader goes back to the usual smooth sampling.
"""
from patchlib import MAIN, add_property, edit, edit_shader

add_property("fill-pattern-nearest", "fill-pattern-rotate", "1 = no interpolation while the pattern has its natural size.", minimum=0, maximum=1, parameters=["zoom"])
edit_shader(
    "fillPattern",
    ("uniform float u_fade;", "uniform float u_fade;uniform float u_pattern_nearest;"),
    ("vec2 imagecoord_b=mod(v_pos_b,1.0);",
     "vec2 imagecoord_b=mod(v_pos_b,1.0);"
     "if (u_pattern_nearest > 0.0) {vec2 near_size=pattern_br_b-pattern_tl_b;"
     # Image pixels per screen pixel: 1 at the natural size.
     "float near_step=length(dFdx(v_pos_b*near_size));"
     "float near_k=u_pattern_nearest*smoothstep(0.7,0.95,near_step)*(1.0-smoothstep(1.05,1.3,near_step));"
     "imagecoord_b=mix(imagecoord_b,(floor(imagecoord_b*near_size)+0.5)/near_size,near_k);}"),
)
uniform = '	"u_pattern_block": new Uniform4f(context, locations.u_pattern_block),\n'
value = '	"u_pattern_block": patternBlock(projectedCamera, tile),\n'
edit(
    MAIN,
    # The outline program shares the table; a uniform that its shader does not have is skipped by GL.
    (uniform, uniform + '	"u_pattern_nearest": new Uniform1f(context, locations.u_pattern_nearest),\n', 2),
    (value, value + '	"u_pattern_nearest": layer.paint.get("fill-pattern-nearest"),\n'),
)
