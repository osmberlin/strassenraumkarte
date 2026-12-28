#!/usr/bin/env python3
"""`multiply` as a blend function of the GPU instead of a shader that reads the backdrop.

MapLibre evaluates `{fill,line}-layer-blend: "multiply"` in the shader, with a copy of what is
below. That copy resolves a multisampled canvas for every such layer and is not possible at all
from a multisampled offscreen image (`progressive-movement`). `src * dst + dst * (1 - src.a)` is
exactly "multiply" where the backdrop is opaque, and a map with a background layer always is.
"""
from patchlib import MAIN, NOTE, edit

edit(
    MAIN,
    ("const ONE_MINUS_SRC_COLOR = 769;\n", "const ONE_MINUS_SRC_COLOR = 769;\nconst DST_COLOR = 774;\n"),
    ("ColorMode.screen = new ColorMode(",
     f"// {NOTE} exact on an opaque backdrop\n"
     "ColorMode.multiply = new ColorMode([DST_COLOR, ONE_MINUS_SRC_ALPHA], Color.transparent, [\n	true,\n	true,\n	true,\n	true\n]);\n"
     "ColorMode.screen = new ColorMode("),
    ('	multiply: ["#define LAYER_BLEND;", "#define LAYER_BLEND_MULTIPLY;"],\n', ""),
    ('const fixedFunctionBlends = {\n', 'const fixedFunctionBlends = {\n	multiply: ColorMode.multiply,\n'),
)
