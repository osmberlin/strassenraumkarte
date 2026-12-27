#!/usr/bin/env python3
"""Pre-render soft drop shadows for the parked car symbols.

The "street parking (> z17)" layer used to draw a drop shadow effect on the
whole layer at render time: QGIS painted all cars into an offscreen image,
blurred it and composited it again (~7 % of the total render time). Instead,
each car SVG in symbols/cars/ gets a pre-blurred dark silhouette in
symbols/cars_shadow/ (same name, .png), drawn as a raster marker below the
car (like the tree shadows, see make_tree_shadows.py). Symbol levels keep all
shadows below all cars, as the layer effect did.

The shadow image is padded around the car so the blur has room. In the
project the shadow marker therefore uses the car width times FACTOR
(printed by this script, 1.375 with the values below).

The blur follows the old layer effect: drop shadow with blur radius 0.8 map
units (gaussian sigma = radius / 2) on a car drawn 2.4 * @mercator_scale
metres wide (Berlin: 6.48 map units). The effect's 0.5 map unit offset and
50 % opacity are set on the marker in the project.

Needs PyQGIS (renders the SVGs like QGIS does).

Usage (from the repository root, after changing symbols/cars/):
  python3 style/make_car_shadows.py
"""

from __future__ import annotations

import math
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PIL import Image, ImageFilter
from qgis.core import QgsApplication
from qgis.PyQt.QtGui import QColor, QImage

STYLE_DIR = Path(__file__).resolve().parent
SRC_DIR = STYLE_DIR / "symbols" / "cars"
OUT_DIR = STYLE_DIR / "symbols" / "cars_shadow"

CAR_WIDTH_MU = 6.48  # car marker width in map units (2.4 * @mercator_scale metres, Berlin)
BLUR_MU = 0.8  # blur radius of the former drop shadow effect, map units
SHADOW_RGB = (35, 35, 35)
WIDTH_PX = 256  # car width in the shadow image; the shadow is blurry, this is plenty


def make_shadow(svg: Path) -> tuple[Image.Image, float]:
    img, _ = QgsApplication.svgCache().svgAsImage(
        str(svg), WIDTH_PX, QColor("black"), QColor("black"), 0.2, 1.0, 0, True
    )
    img = img.convertToFormat(QImage.Format.Format_RGBA8888)
    ptr = img.constBits()
    ptr.setsize(img.sizeInBytes())
    rgba = np.frombuffer(ptr, np.uint8).reshape(img.height(), img.bytesPerLine() // 4, 4)
    alpha = Image.fromarray(rgba[:, :WIDTH_PX, 3].copy())

    sigma = (BLUR_MU / 2.0) * WIDTH_PX / CAR_WIDTH_MU
    pad = math.ceil(3 * sigma)
    canvas = Image.new("L", (alpha.width + 2 * pad, alpha.height + 2 * pad), 0)
    canvas.paste(alpha, (pad, pad))
    shadow = Image.new("RGBA", canvas.size, SHADOW_RGB + (0,))
    shadow.putalpha(canvas.filter(ImageFilter.GaussianBlur(sigma)))
    return shadow, canvas.width / alpha.width


def main() -> None:
    app = QgsApplication([], False)
    app.initQgis()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    count = 0
    factor = None
    for svg in sorted(SRC_DIR.glob("*.svg")):
        shadow, factor = make_shadow(svg)
        shadow.save(OUT_DIR / (svg.stem + ".png"))
        count += 1
    print(f"Wrote {count} shadows to {OUT_DIR}")
    print(f"Size factor: {factor:.4f}")
    app.exitQgis()


if __name__ == "__main__":
    main()
