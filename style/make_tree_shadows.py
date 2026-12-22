#!/usr/bin/env python3
"""Pre-render soft drop shadows for the tree and shrub crown symbols.

The "tree crown" layers used to draw a drop shadow effect per tree at render
time: QGIS painted every crown into its own offscreen image, blurred it and
composited it again, which cost ~36 % of the z19/z20 render time. Instead,
each crown PNG in symbols/trees/ gets a pre-blurred black silhouette in
symbols/trees_shadow/ (same file name), drawn as an extra raster marker
below the crown (offset towards NE like the building shadows).

The shadow image is padded around the crown so the blur has room. In the
project the shadow marker therefore uses the crown size times FACTOR:

    trees:  FACTOR = 1 + 3 * TREE_BLUR_M  / TREE_CROWN_M   (= 1.857)
    shrubs: FACTOR = 1 + 3 * SHRUB_BLUR_M / SHRUB_CROWN_M  (= 1.667)

Blur radii follow QGIS' drop shadow (gaussian sigma = radius / 2) and are
related to a typical crown width (the middle of the random crown size
range), so the blur scales with the crown instead of being fixed in metres.

Usage (from the repository root, after changing symbols/trees/):
  python3 style/make_tree_shadows.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageFilter

STYLE_DIR = Path(__file__).resolve().parent
SRC_DIR = STYLE_DIR / "symbols" / "trees"
OUT_DIR = STYLE_DIR / "symbols" / "trees_shadow"

TREE_BLUR_M = 2.0  # blur radius in metres for a typical tree
TREE_CROWN_M = 7.0  # typical tree crown width (randf(5, 9))
SHRUB_BLUR_M = 1.0
SHRUB_CROWN_M = 4.5  # typical shrub crown width (randf(3, 6))
OUT_SIZE = 256  # the shadow is blurry; a small image is enough


def factor(blur_m: float, crown_m: float) -> float:
    return 1 + 3 * blur_m / crown_m


def make_shadow(src: Path, blur_m: float, crown_m: float) -> Image.Image:
    crown = Image.open(src).convert("RGBA")
    width = crown.width
    sigma = (blur_m / 2.0) * width / crown_m  # QGIS: sigma = blur radius / 2
    pad = int(3 * sigma)
    canvas = Image.new("L", (width + 2 * pad, width + 2 * pad), 0)
    canvas.paste(crown.getchannel("A"), (pad, pad))
    shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    shadow.putalpha(canvas.filter(ImageFilter.GaussianBlur(sigma)))
    return shadow.resize((OUT_SIZE, OUT_SIZE), Image.LANCZOS)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    count = 0
    for src in sorted(SRC_DIR.glob("*.png")):
        shrub = src.name.startswith("shrub")
        blur_m, crown_m = (SHRUB_BLUR_M, SHRUB_CROWN_M) if shrub else (TREE_BLUR_M, TREE_CROWN_M)
        make_shadow(src, blur_m, crown_m).save(OUT_DIR / src.name)
        count += 1
    print(f"Wrote {count} shadows to {OUT_DIR}")
    print(f"Size factor trees:  {factor(TREE_BLUR_M, TREE_CROWN_M):.4f}")
    print(f"Size factor shrubs: {factor(SHRUB_BLUR_M, SHRUB_CROWN_M):.4f}")


if __name__ == "__main__":
    main()
