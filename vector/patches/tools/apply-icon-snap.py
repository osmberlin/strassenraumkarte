#!/usr/bin/env python3
"""Icons with a `content` box start on a whole pixel while the map rests.

QGIS draws upright SVG markers as an image of whole pixels, at whole pixels. MapLibre draws at
fractions, which blurs small icons. Sprite images opt in with a `content` box centred in the
image (MapLibre itself uses it for `icon-text-fit` only). Not while the map moves, is turned or
tilted, and not for icons with `icon-rotate`.

Usage, from vector/: bun patch maplibre-gl@6.0.0 && python3 patches/tools/apply-icon-snap.py
  && bun patch --commit node_modules/maplibre-gl
"""
from pathlib import Path

DIST = Path("node_modules/maplibre-gl/dist")


def edit(name, subs):
    path = DIST / name
    t = path.read_text()
    for old, new in subs:
        assert t.count(old) == 1, (name, t.count(old), old[:90])
        t = t.replace(old, new)
    path.write_text(t)


# The worker passes content / quad size as a negative `minFontScale` (unused by icons without stretch).
edit("maplibre-gl-shared-dev.mjs", [
    ("			minFontScaleX: fixedContentWidth / pixelRatio / iconWidth,\n			minFontScaleY: fixedContentHeight / pixelRatio / iconHeight,",
     "			minFontScaleX: snap ? -127 * (image.content[2] - image.content[0]) / (imageWidth + 2 * border) : fixedContentWidth / pixelRatio / iconWidth,\n"
     "			minFontScaleY: snap ? -127 * (image.content[3] - image.content[1]) / (imageHeight + 2 * border) : fixedContentHeight / pixelRatio / iconHeight,"),
    ("	const iconLeft = icon.x1;\n	const iconTop = icon.y1;\n",
     "	const snap = image.content && !hasIconTextFit && !iconRotate && !image.stretchX && !image.stretchY;\n	const iconLeft = icon.x1;\n	const iconTop = icon.y1;\n"),
])

dev = (DIST / "maplibre-gl-dev.mjs").read_text()
start = dev.index("	symbolIcon: prepare(")
end = dev.index("\n", start)
line = dev[start:end]
for old, new in (
    ("uniform bool u_is_offset;", "uniform bool u_is_offset;uniform highp vec2 u_snap;"),
    ("gl_Position=finalPos;",
     "if (u_snap.x > 0.0 && a_minFontScale.x < 0.0) {"
     "vec4 anchorPos=u_coord_matrix*vec4(projected_pos.xy/projected_pos.w,z,1.0);"
     "if(u_pitch_with_map) {anchorPos=projectTileWithElevation(anchorPos.xy,anchorPos.z);}"
     "vec2 half_view=u_snap*0.5;"
     "vec2 anchor_px=(anchorPos.xy/anchorPos.w*vec2(1.0,-1.0)+1.0)*half_view;"
     "vec2 half_px=abs(finalPos.xy/finalPos.w-anchorPos.xy/anchorPos.w)*half_view*(-a_minFontScale/127.0);"
     "vec2 corner=anchor_px-half_px;"
     "finalPos.xy+=(floor(corner+0.5)-corner)*vec2(1.0,-1.0)/half_view*finalPos.w;}"
     "gl_Position=finalPos;"),
):
    assert line.count(old) == 1, (line.count(old), old)
    line = line.replace(old, new)
dev = dev[:start] + line + dev[end:]
for old, new, near in (
    ('	"u_is_offset": new Uniform1i(context, locations.u_is_offset)\n});\nconst symbolSDFUniforms',
     '	"u_is_offset": new Uniform1i(context, locations.u_is_offset),\n	"u_snap": new Uniform2f(context, locations.u_snap)\n});\nconst symbolSDFUniforms', None),
    ('		"u_is_offset": isOffset\n	};\n};\nconst symbolSDFUniformValues',
     '		"u_is_offset": isOffset,\n		"u_snap": painter.options.moving || transform.pitch !== 0 || transform.bearing !== 0 ? [0, 0] : [painter.width, painter.height]\n	};\n};\nconst symbolSDFUniformValues', None),
):
    assert dev.count(old) == 1, (dev.count(old), old[:80])
    dev = dev.replace(old, new)
(DIST / "maplibre-gl-dev.mjs").write_text(dev)
print("ok")
