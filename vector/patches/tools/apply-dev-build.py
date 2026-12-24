#!/usr/bin/env python3
"""The package export points at the unminified build, the one that the other scripts change.

`vector/src/maplibre-setup.ts` loads the matching `maplibre-gl-worker-dev.mjs`.
"""
from patchlib import GL, edit

edit(GL / "package.json", ('"import": "./dist/maplibre-gl.mjs"', '"import": "./dist/maplibre-gl-dev.mjs"'))
