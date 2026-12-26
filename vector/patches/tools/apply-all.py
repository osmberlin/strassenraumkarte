#!/usr/bin/env python3
"""Turns the released packages into the patched ones: runs every script of this folder in order.

Usage, from `vector/` (see docs/maplibre-patches.md):
  bun patch maplibre-gl@6.23.0
  bun patch @maplibre/maplibre-gl-style-spec@27.6.0
  python3 patches/tools/apply-all.py
  bun patch --commit node_modules/maplibre-gl
  bun patch --commit node_modules/@maplibre/maplibre-gl-style-spec

The scripts need the unpatched files. To change a patch, change its script, then take the released
package again (remove its line in `patchedDependencies`, `bun install`) and run all of them.
"""
import runpy
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True

ORDER = [
    "dev-build",
    # Independent of each other.
    "exact-line-coverage",
    "line-cross-fade",
    # After every script that changes the `line` shader.
    "line-cross-fade-corners",
    "symbol-centroid",
    "icon-snap",
    "text-offset-side",
    "pattern-ground",
    "pattern-origin",
    "pattern-nearest",
    # Offscreen images; each step uses the ones before.
    "multiply-fixed-function",
    "layer-composite",
    "symbol-layer-opacity",
    "layer-blur",
    "fill-shadow",
    "layer-rough-edge",
    "layer-group",
    "composite-order",
    "progressive-movement",
]

for name in ORDER:
    print(name)
    runpy.run_path(str(HERE / f"apply-{name}.py"))
