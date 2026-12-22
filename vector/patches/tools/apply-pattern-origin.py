#!/usr/bin/env python3
"""`fill-pattern-origin-x` / `fill-pattern-origin-y` (data-driven): where a fill pattern starts.

QGIS starts (and rotates) a texture at the top left corner of the feature. The origin is given
as the position inside its zoom-14 tile (0..1, x to the right, y down); -1 = off. Relative to
such a block float32 is exact enough, and features up to ~700 m need no other information.
A rotated pattern gets its pivot there too, which removes its seams at tile edges.

Usage, from vector/: bun patch maplibre-gl@6.0.0 && bun patch @maplibre/maplibre-gl-style-spec@26.2.1
  && python3 patches/tools/apply-pattern-origin.py
  && bun patch --commit node_modules/maplibre-gl && bun patch --commit node_modules/@maplibre/maplibre-gl-style-spec
"""
import re
from pathlib import Path

GL = Path("node_modules/maplibre-gl/dist")
SPEC = Path("node_modules/@maplibre/maplibre-gl-style-spec/dist")
NOTE = "[strassenraumkarte patch]"


def edit(path: Path, *pairs):
    text = path.read_text()
    for old, new, count in pairs:
        assert text.count(old) == count, (path.name, old[:70], text.count(old))
        text = text.replace(old, new)
    path.write_text(text)


T = "\t\t"
entry = "".join(
    f'{T}"fill-pattern-origin-{a}": {{\n{T}\t"type": "number",\n{T}\t"default": -1,\n'
    f'{T}\t"expression": {{\n{T}\t\t"interpolated": true,\n{T}\t\t"parameters": ["zoom", "feature"]\n{T}\t}},\n{T}\t"property-type": "data-driven"\n{T}}},\n'
    for a in "xy")
anchor = f'{T}"fill-pattern-rotate": {{\n'
for p in [GL / "maplibre-gl-shared-dev.mjs", SPEC / "index.mjs", SPEC / "index.cjs"]:
    edit(p, (anchor, entry + anchor, 1))
row = '\t"fill-pattern-rotate": new DataDrivenProperty('
edit(GL / "maplibre-gl-shared-dev.mjs", (row, "".join(
    f'\t"fill-pattern-origin-{a}": new DataDrivenProperty(latest["paint_fill"]["fill-pattern-origin-{a}"], "fill-pattern-origin-{a}"),\n' for a in "xy") + row, 1))
edit(GL / "maplibre-gl.d.ts",
     ('  "fill-pattern-rotate": DataDrivenProperty<number>;\n', "".join(f'  "fill-pattern-{k}": DataDrivenProperty<number>;\n' for k in ["origin-x", "origin-y", "rotate"]), 1),
     ('  "fill-pattern-rotate": PossiblyEvaluatedPropertyValue<number>;\n', "".join(f'  "fill-pattern-{k}": PossiblyEvaluatedPropertyValue<number>;\n' for k in ["origin-x", "origin-y", "rotate"]), 1))
t = (SPEC / "index.d.ts").read_text()
t, n = re.subn(r'^( +)"fill-pattern-rotate"\?:.*$', lambda m: "".join(
    f'{m[1]}/** {NOTE} Start of the pattern inside its zoom-14 tile, 0..1; -1 = off. */\n{m[1]}"fill-pattern-origin-{a}"?: DataDrivenPropertyValueSpecification<number>;\n' for a in "xy") + m[0], t, flags=re.M)
assert n == 2, n
(SPEC / "index.d.ts").write_text(t)

dev = GL / "maplibre-gl-dev.mjs"
text = dev.read_text()
names = ["pattern_origin_x", "pattern_origin_y"]
define = "#pragma maplibre: define mediump float pattern_rotate\\n"
init = "#pragma maplibre: initialize mediump float pattern_rotate\\n"
assert text.count(define) == text.count(init) == 2
text = text.replace(define, define + "".join(f"#pragma maplibre: define highp float {n}\\n" for n in names))
text = text.replace(init, init + "".join(f"#pragma maplibre: initialize highp float {n}\\n" for n in names))
old = "if (u_pattern_ground > 0.0) {vec2 ground_size="
new = ("if (pattern_origin_x >= 0.0) {"
       # The nearest block is chosen for the tile centre, so a tile never tears.
       "highp vec2 origin_b=u_pattern_block.xy-vec2(pattern_origin_x,pattern_origin_y);"
       "highp vec2 origin_c=origin_b+4096.0*u_pattern_block.z;"
       "highp vec2 origin_p=(origin_b-floor(origin_c+0.5)+u_pattern_block.z*a_pos)*u_pattern_block.w;"
       "float origin_r=radians(pattern_rotate);float origin_cos=cos(origin_r);float origin_sin=sin(origin_r);"
       "origin_p=vec2(origin_cos*origin_p.x+origin_sin*origin_p.y,-origin_sin*origin_p.x+origin_cos*origin_p.y);"
       "v_pos_a=origin_p/((u_pattern_ground > 0.0 ? u_pattern_ground : fromScale)*display_size_a);"
       "v_pos_b=u_pattern_ground > 0.0 ? v_pos_a : origin_p/(toScale*display_size_b);"
       "} else " + old)
assert text.count(old) == 2
text = text.replace(old, new)
old = "uniform float u_pattern_ground;"
assert text.count(old) == 2
text = text.replace(old, old + "uniform highp vec4 u_pattern_block;")
old = '	"u_pattern_ground": new Uniform1f(context, locations.u_pattern_ground),\n'
assert text.count(old) == 2
text = text.replace(old, old + '	"u_pattern_block": new Uniform4f(context, locations.u_pattern_block),\n')
old = '	"u_pattern_ground": patternGroundScale(painter, layer)\n'
assert text.count(old) == 1
text = text.replace(old, '	"u_pattern_ground": patternGroundScale(painter, layer),\n	"u_pattern_block": patternBlock(painter, tile)\n')
old = "const fillPatternUniformValues = "
assert text.count(old) == 1
text = text.replace(old, f"""/**
* {NOTE} `fill-pattern-origin-*`: the tile inside its zoom-14 tile (x, y), tile units → blocks,
* blocks → px at the integer zoom.
*/
const patternBlock = (painter, tile) => {{
	const {{ x, y, z }} = tile.tileID.canonical;
	const size = Math.pow(2, 14 - z);
	return [(x * size) % 1, (y * size) % 1, size / 8192, 512 * Math.pow(2, painter.transform.tileZoom - 14)];
}};
""" + old)
dev.write_text(text)
print("ok")
