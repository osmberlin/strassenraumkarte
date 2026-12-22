#!/usr/bin/env python3
"""Two additions for effects that QGIS draws in several steps:

- `metadata["layer-group"].blur`: the finished group image is blurred before it is composited.
  Number of CSS px at zoom 20, halved per zoom level below (a length on the ground). Used for
  the outer glow: solid area + linear ramp around it, then the blur.
- `{fill,line}-layer-blur-mode: "inside"`: the blurred image, only where the layer itself has
  colour. Used for shapeburst fills. Replaces the unused mode "inner-core".

Usage, from vector/: bun patch both packages && python3 patches/tools/apply-group-blur.py
  && bun patch --commit both
"""
from pathlib import Path

GL = Path("node_modules/maplibre-gl/dist")
SPEC = Path("node_modules/@maplibre/maplibre-gl-style-spec/dist")


def sub(path, old, new, count=None):
    t = path.read_text()
    n = t.count(old)
    assert n == count if count else n > 0, (str(path), n, old[:90])
    path.write_text(t.replace(old, new))


dev = GL / "maplibre-gl-dev.mjs"
sub(dev, 'open.blend ?? "normal", 0, "normal")',
    'open.blend ?? "normal", (open.blur ?? 0) * Math.pow(2, this.transform.zoom - 20), "normal")', 1)
sub(dev, "float b=clamp(blurred.a/max(source.a,0.001),0.0,1.0);blurred=source*(u_mode>1.5 ? clamp(2.0*b-1.0,0.0,1.0) : 1.0-b);",
    "float b=clamp(blurred.a/max(source.a,0.001),0.0,1.0);blurred=u_mode>1.5 ? blurred*min(1.0,source.a*64.0) : source*(1.0-b);", 1)
sub(dev, "*   inner-core: S·(2b − 1)  — zero at the edge, full ~radius inside (shapeburst-like)",
    "*   inside: the blurred image where S has colour (shapeburst)", 1)
sub(dev, '"inner-core": 2', '"inside": 2', 1)
for f in [GL / "maplibre-gl-shared-dev.mjs", *(p for p in SPEC.iterdir() if p.suffix in (".mjs", ".cjs", ".ts"))]:
    if "inner-core" in f.read_text():
        sub(f, "inner-core", "inside")
print("ok")
