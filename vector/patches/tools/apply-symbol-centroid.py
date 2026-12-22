#!/usr/bin/env python3
"""Icons and glyphs do not show their neighbours in the atlas on a multisampled canvas.

At the edge of a symbol the centre of a pixel can lie outside the quad. The texture coordinate
is then extrapolated and reads the next image of the atlas, visible as a thin line beside the
symbol. Centroid interpolation keeps it inside.

Usage, from vector/: bun patch maplibre-gl@6.0.0 && python3 patches/tools/apply-symbol-centroid.py
  && bun patch --commit node_modules/maplibre-gl
"""
from pathlib import Path

dev = Path("node_modules/maplibre-gl/dist/maplibre-gl-dev.mjs")
t = dev.read_text()

for kind, name, after in (("vec2", "v_tex", "flat {} float v_total_opacity"), ("vec2", "v_data0", "{} vec3 v_data1;"), ("vec4", "v_data0", "{} vec3 v_data1;")):
    for way in ("in", "out"):
        old = f"{way} {kind} {name};" + after.format(way)
        assert t.count(old) == 1, (t.count(old), old)
        t = t.replace(old, "centroid " + old)
dev.write_text(t)
print("ok")
