#!/usr/bin/env python3
"""Adds `line-cross-fade` (data-constant number, -1..1): the opacity of a line falls linearly
across its width, from full at one side to 0 at the other. QGIS calls this "Lineburst".
+1 = opaque on the right of the line direction, -1 = opaque on the left, 0 = off.
Plain lines only (no dashes, patterns, gradients).

Usage, from vector/:
  bun patch maplibre-gl@6.0.0 && bun patch @maplibre/maplibre-gl-style-spec@26.2.1
  python3 patches/tools/apply-line-cross-fade.py
  bun patch --commit node_modules/maplibre-gl
  bun patch --commit node_modules/@maplibre/maplibre-gl-style-spec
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


def spec_entry(indent: str) -> str:
    rows = ['"line-cross-fade": {', '\t"type": "number",', '\t"default": 0,', '\t"minimum": -1,', '\t"maximum": 1,',
            '\t"expression": {', '\t\t"interpolated": true,', '\t\t"parameters": ["zoom"]', "\t},", '\t"property-type": "data-constant"', "},"]
    return "".join(f"{indent}{r}\n" for r in rows)


# Shader + uniform.
dev = GL / "maplibre-gl-dev.mjs"
text = dev.read_text()
line = re.search(r'\tline: prepare\("(.*?)", "', text).group(0)
new = line.replace("uniform lowp float u_device_pixel_ratio;", "uniform lowp float u_device_pixel_ratio;uniform lowp float u_cross_fade;", 1)
new = new.replace("fragColor=color*(alpha*opacity);", "if (u_cross_fade != 0.0) {alpha*=clamp(0.5+0.5*u_cross_fade*v_normal.y,0.0,1.0);}fragColor=color*(alpha*opacity);", 1)
assert new != line and "alpha*=clamp" in new
text = text.replace(line, new, 1)
head = 'const lineUniforms = (context, locations) => ({\n'
assert text.count(head) == 1
text = text.replace(head, head + '\t"u_cross_fade": new Uniform1f(context, locations.u_cross_fade),\n')
values = 'const lineUniformValues = (painter, tile, layer, ratioScale) => {\n\tconst transform = painter.transform;\n\treturn {\n'
assert text.count(values) == 1
text = text.replace(values, values + f'\t\t// {NOTE} opacity ramp across the line\n\t\t"u_cross_fade": layer.paint.get("line-cross-fade"),\n')
dev.write_text(text)

# Style spec (bundled copy, package) and types.
for path in (GL / "maplibre-gl-shared-dev.mjs", SPEC / "index.mjs", SPEC / "index.cjs"):
    t = path.read_text()
    m = re.search(r'^(\t+)"line-layer-blend": \{\n', t, re.M)
    t = t[: m.start()] + spec_entry(m.group(1)) + t[m.start():]
    path.write_text(t)
edit(GL / "maplibre-gl-shared-dev.mjs", (
    '\t"line-layer-blend": new DataConstantProperty(',
    '\t"line-cross-fade": new DataConstantProperty(latest["paint_line"]["line-cross-fade"], "line-cross-fade"),\n\t"line-layer-blend": new DataConstantProperty(', 1))
edit(GL / "maplibre-gl.d.ts",
     ('  "line-layer-blend": DataConstantProperty<', '  "line-cross-fade": DataConstantProperty<number>;\n  "line-layer-blend": DataConstantProperty<', 1),
     ('  "line-layer-blend": "normal"', '  "line-cross-fade": number;\n  "line-layer-blend": "normal"', 1))
t = (SPEC / "index.d.ts").read_text()
t, n = re.subn(r'^( +)"line-layer-blend"\?:', rf'\1/** {NOTE} Opacity ramp across the line, -1..1. */\n\1"line-cross-fade"?: PropertyValueSpecification<number>;\n\1"line-layer-blend"?:', t, flags=re.M)
assert n >= 1
(SPEC / "index.d.ts").write_text(t)
print("ok")
