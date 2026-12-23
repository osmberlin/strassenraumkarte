#!/usr/bin/env python3
"""The map comes to rest when a symbol layer is outside its zoom range.

Such a layer is never placed, but its symbols are noted as visible after each placement. The next
placement counts that as a change and starts another one, forever (seen with `minzoom: 18.59` on
zoom 18 after layers were toggled). Only symbols of layers in range are noted now.

Usage, from vector/: bun patch maplibre-gl@6.0.0 && python3 patches/tools/apply-placement-rest.py
  && bun patch --commit node_modules/maplibre-gl
"""
from pathlib import Path

dev = Path("node_modules/maplibre-gl/dist/maplibre-gl-dev.mjs")
t = dev.read_text()
old = "				opacityState = defaultOpacityState;\n				this.opacities[crossTileID] = opacityState;"
new = "				opacityState = defaultOpacityState;\n				if (!layer.isHidden(this.transform.zoom)) this.opacities[crossTileID] = opacityState;"
assert t.count(old) == 1
dev.write_text(t.replace(old, new))
print("ok")
