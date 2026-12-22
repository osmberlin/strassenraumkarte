#!/usr/bin/env python3
"""`fill-pattern-nearest` (0 or 1): draw a pattern at its natural size without interpolation.

QGIS paints textures as a Qt brush: the image is resized to whole pixels once and then sampled
without smoothing, also when it is rotated. At other scales (between two integer zooms, tilted
map) the shader goes back to the usual smooth sampling.

Usage, from vector/: bun patch both packages, run this, `bun patch --commit` both
(see apply-pattern-origin.py, which has to be applied before).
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
entry = (f'{T}"fill-pattern-nearest": {{\n{T}\t"type": "number",\n{T}\t"default": 0,\n{T}\t"minimum": 0,\n{T}\t"maximum": 1,\n'
         f'{T}\t"expression": {{\n{T}\t\t"interpolated": true,\n{T}\t\t"parameters": ["zoom"]\n{T}\t}},\n{T}\t"property-type": "data-constant"\n{T}}},\n')
anchor = f'{T}"fill-pattern-rotate": {{\n'
for p in [GL / "maplibre-gl-shared-dev.mjs", SPEC / "index.mjs", SPEC / "index.cjs"]:
    edit(p, (anchor, entry + anchor, 1))
row = '\t"fill-pattern-rotate": new DataDrivenProperty('
edit(GL / "maplibre-gl-shared-dev.mjs", (row, '\t"fill-pattern-nearest": new DataConstantProperty(latest["paint_fill"]["fill-pattern-nearest"], "fill-pattern-nearest"),\n' + row, 1))
row = '  "fill-pattern-rotate": DataDrivenProperty<number>;\n'
row2 = '  "fill-pattern-rotate": PossiblyEvaluatedPropertyValue<number>;\n'
edit(GL / "maplibre-gl.d.ts", (row, '  "fill-pattern-nearest": DataConstantProperty<number>;\n' + row, 1), (row2, '  "fill-pattern-nearest": number;\n' + row2, 1))
t = (SPEC / "index.d.ts").read_text()
t, n = re.subn(r'^( +)"fill-pattern-rotate"\?:.*$', lambda m: f'{m[1]}/** {NOTE} 1 = no interpolation while the pattern has its natural size. */\n{m[1]}"fill-pattern-nearest"?: PropertyValueSpecification<number>;\n' + m[0], t, flags=re.M)
assert n == 2, n
(SPEC / "index.d.ts").write_text(t)

dev = GL / "maplibre-gl-dev.mjs"
text = dev.read_text()
start = text.index('\tfillPattern: prepare("')
end = text.index("\n", start)
line = text[start:end]
for old, new in [
    ("uniform float u_fade;", "uniform float u_fade;uniform float u_pattern_nearest;"),
    ("vec2 imagecoord_b=mod(v_pos_b,1.0);",
     "vec2 imagecoord_b=mod(v_pos_b,1.0);"
     "if (u_pattern_nearest > 0.0) {vec2 near_size=pattern_br_b-pattern_tl_b;"
     # Image pixels per screen pixel: 1 at the natural size.
     "float near_step=length(dFdx(v_pos_b*near_size));"
     "float near_k=u_pattern_nearest*smoothstep(0.7,0.95,near_step)*(1.0-smoothstep(1.05,1.3,near_step));"
     "imagecoord_b=mix(imagecoord_b,(floor(imagecoord_b*near_size)+0.5)/near_size,near_k);}"),
]:
    assert line.count(old) == 1, (old, line.count(old))
    line = line.replace(old, new)
text = text[:start] + line + text[end:]
old = '	"u_pattern_block": new Uniform4f(context, locations.u_pattern_block),\n'
assert text.count(old) == 2
text = text.replace(old, old + '	"u_pattern_nearest": new Uniform1f(context, locations.u_pattern_nearest),\n')
old = '	"u_pattern_block": patternBlock(painter, tile)\n'
assert text.count(old) == 1
text = text.replace(old, '	"u_pattern_block": patternBlock(painter, tile),\n	"u_pattern_nearest": layer ? layer.paint.get("fill-pattern-nearest") : 0\n')
# MapLibre cross-fades from the image of the neighbouring zoom ("from"). A pattern in ground size
# has one image per zoom, so only the current one ("to") counts.
for old, new in [
    ("vec2 ground_size=u_pattern_ground*display_size_a;", "vec2 ground_size=u_pattern_ground*display_size_b;"),
    ("v_pos_a=origin_p/((u_pattern_ground > 0.0 ? u_pattern_ground : fromScale)*display_size_a);",
     "v_pos_a=origin_p/(u_pattern_ground > 0.0 ? u_pattern_ground*display_size_b : fromScale*display_size_a);"),
]:
    assert text.count(old) == 2, (old, text.count(old))
    text = text.replace(old, new)
old = '	"u_pattern_nearest": layer ?'
text = text.replace(old, '	"u_fade": patternGroundScale(painter, layer) > 0 ? 1 : crossfade.t,\n' + old)
dev.write_text(text)
print("ok")
