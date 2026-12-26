#!/usr/bin/env python3
"""Ground-sized, rotatable fill patterns.

`fill-pattern-reference-zoom` (number, -1 = off): the pattern image keeps the ground size it
has at that zoom, i.e. its pixel size is multiplied by 2^(tileZoom - reference) and the
integer-zoom crossfade is bypassed. Still anchored to the global pixel grid, so it is
seamless across tiles and zoom levels.

`fill-pattern-rotate` (degrees clockwise, data-driven): rotates the pattern per feature.
Only in ground mode. The pivot is the tile origin: a rotated pattern lattice cannot be
reduced modulo the pattern size per axis, and float32 cannot carry the global pixel
coordinate through a rotation, so a rotated feature shows a phase seam at tile edges
(`fill-pattern-origin-*` removes it).
"""
from patchlib import MAIN, NOTE, add_property, edit, edit_shader

add_property("fill-pattern-rotate", "fill-layer-opacity", "Rotate `fill-pattern` clockwise, degrees; needs `fill-pattern-reference-zoom`.", data_driven=True, units="degrees")
add_property("fill-pattern-reference-zoom", "fill-layer-opacity", "Keep `fill-pattern` at the ground size it has at this zoom (-1 = pixel-sized).", default=-1)

RATIO = {"fillPattern": "tileZoomRatio", "fillOutlinePattern": "tileRatio"}
for program, ratio in RATIO.items():
    position = (f"v_pos_a=get_pattern_pos(u_pixel_coord_upper,u_pixel_coord_lower,fromScale*display_size_a,{ratio},a_pos);"
                f"v_pos_b=get_pattern_pos(u_pixel_coord_upper,u_pixel_coord_lower,toScale*display_size_b,{ratio},a_pos);")
    edit_shader(
        program,
        (position, position +
         # MapLibre cross-fades from the image of the neighbouring zoom ("from"). A pattern in ground
         # size has one image per zoom, so only the current one ("to", b) counts.
         "if (u_pattern_ground > 0.0) {vec2 ground_size=u_pattern_ground*display_size_b;"
         "if (pattern_rotate != 0.0) {float ground_r=radians(pattern_rotate);float ground_c=cos(ground_r);float ground_s=sin(ground_r);"
         f"vec2 ground_p={ratio}*a_pos;v_pos_a=vec2(ground_c*ground_p.x+ground_s*ground_p.y,-ground_s*ground_p.x+ground_c*ground_p.y)/ground_size;}} "
         f"else {{v_pos_a=get_pattern_pos(u_pixel_coord_upper,u_pixel_coord_lower,ground_size,{ratio},a_pos);}}v_pos_b=v_pos_a;}}"),
        ("uniform vec3 u_scale;uniform vec2 u_fill_translate;", "uniform vec3 u_scale;uniform float u_pattern_ground;uniform vec2 u_fill_translate;"),
        # Vertex shader only: the fragment shader has no `pixel_ratio_to`.
        ("#pragma maplibre: define lowp float pixel_ratio_to\\n", "#pragma maplibre: define lowp float pixel_ratio_to\\n#pragma maplibre: define mediump float pattern_rotate\\n"),
        ("#pragma maplibre: initialize lowp float pixel_ratio_to\\n", "#pragma maplibre: initialize lowp float pixel_ratio_to\\n#pragma maplibre: initialize mediump float pattern_rotate\\n"),
    )

edit(
    MAIN,
    ('	"u_sdf_pattern": new Uniform1i(context, locations.u_sdf_pattern),\n',
     '	"u_sdf_pattern": new Uniform1i(context, locations.u_sdf_pattern),\n	"u_pattern_ground": new Uniform1f(context, locations.u_pattern_ground),\n', 2),
    ("const fillPatternUniformValues = (projectedCamera, crossfade, tile, translate, isSdfPattern) => ({\n",
     f"""/**
* {NOTE} `fill-pattern-reference-zoom`: factor that keeps the pattern at the ground size it has
* at the reference zoom (0 = standard pixel-sized pattern).
*/
const patternGroundScale = (projectedCamera, layer) => {{
	const referenceZoom = layer.paint.get("fill-pattern-reference-zoom");
	return referenceZoom >= 0 ? Math.pow(2, projectedCamera.tileZoom - referenceZoom) : 0;
}};
const fillPatternUniformValues = (projectedCamera, crossfade, tile, translate, isSdfPattern, layer) => ({{
"""),
    ('	"u_sdf_pattern": isSdfPattern ? 1 : 0\n',
     '	"u_sdf_pattern": isSdfPattern ? 1 : 0,\n	"u_pattern_ground": patternGroundScale(projectedCamera, layer),\n	"u_fade": patternGroundScale(projectedCamera, layer) > 0 ? 1 : crossfade.t\n'),
    ("const fillOutlinePatternUniformValues = (projectedCamera, crossfade, tile, translate, isSdfPattern) => fillPatternUniformValues(projectedCamera, crossfade, tile, translate, isSdfPattern);",
     "const fillOutlinePatternUniformValues = (projectedCamera, crossfade, tile, translate, isSdfPattern, layer) => fillPatternUniformValues(projectedCamera, crossfade, tile, translate, isSdfPattern, layer);"),
    ("PatternUniformValues(projectedCamera, crossfade, tile, translateForUniforms, isSdfPattern)", "PatternUniformValues(projectedCamera, crossfade, tile, translateForUniforms, isSdfPattern, layer)", 2),
)
