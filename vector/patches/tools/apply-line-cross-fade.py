#!/usr/bin/env python3
"""`line-cross-fade` (data-constant number, -1..1): the opacity of a line falls linearly across
its width, from full at one side to 0 at the other. QGIS calls this "Lineburst".
+1 = opaque on the right of the line direction, -1 = opaque on the left, 0 = off.
Plain lines only (no dashes, patterns, gradients).
"""
from patchlib import MAIN, NOTE, add_property, edit, edit_shader

add_property("line-cross-fade", "line-layer-blend", "Opacity ramp across the line, -1..1.", minimum=-1, maximum=1, parameters=["zoom"])
edit_shader(
    "line",
    ('prepare("in vec2 v_width2;', 'prepare("uniform lowp float u_cross_fade;in vec2 v_width2;'),
    ("fragColor=color*(alpha*opacity);", "if (u_cross_fade != 0.0) {alpha*=clamp(0.5+0.5*u_cross_fade*v_normal.y,0.0,1.0);}fragColor=color*(alpha*opacity);"),
)
edit(
    MAIN,
    ("const lineUniforms = (context, locations) => ({\n",
     'const lineUniforms = (context, locations) => ({\n\t"u_cross_fade": new Uniform1f(context, locations.u_cross_fade),\n'),
    ("const lineUniformValues = (projectedCamera, tile, layer, ratioScale) => {\n\treturn {\n",
     "const lineUniformValues = (projectedCamera, tile, layer, ratioScale) => {\n\treturn {\n"
     f'\t\t// {NOTE} opacity ramp across the line\n\t\t"u_cross_fade": layer.paint.get("line-cross-fade"),\n'),
)
