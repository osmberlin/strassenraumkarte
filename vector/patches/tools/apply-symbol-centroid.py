#!/usr/bin/env python3
"""Icons and glyphs do not show their neighbours in the atlas on a multisampled canvas.

At the edge of a symbol the centre of a pixel can lie outside the quad. The texture coordinate
is then extrapolated and reads the next image of the atlas, visible as a thin line beside the
symbol. Centroid interpolation keeps it inside.
"""
from patchlib import edit_shader

for program, kind, name in (("symbolIcon", "vec2", "v_tex"), ("symbolSDF", "vec2", "v_data0"), ("symbolTextAndIcon", "vec4", "v_data0")):
    edit_shader(program, *((f"{way} {kind} {name};", f"centroid {way} {kind} {name};") for way in ("in", "out")))
