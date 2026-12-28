#!/usr/bin/env python3
"""Icons with a `content` box start on a whole pixel while the map rests.

QGIS draws upright SVG markers as an image of whole pixels, at whole pixels. MapLibre draws at
fractions, which blurs small icons. Sprite images opt in with a `content` box centred in the
image (MapLibre itself uses it for `icon-text-fit` only). Not while the map moves, is turned or
tilted, and not for icons with `icon-rotate`.
"""
from patchlib import MAIN, NOTE, WORKER, edit, edit_shader

# The worker passes content / quad size as a negative `minFontScale` (unused by icons without stretch).
edit(
    WORKER,
    ("			minFontScaleX: fixedContentWidth * pixelScale / iconWidth,\n			minFontScaleY: fixedContentHeight * pixelScale / iconHeight,",
     "			minFontScaleX: snap ? -127 * (image.content[2] - image.content[0]) / (imageWidth + 2) : fixedContentWidth * pixelScale / iconWidth,\n"
     "			minFontScaleY: snap ? -127 * (image.content[3] - image.content[1]) / (imageHeight + 2) : fixedContentHeight * pixelScale / iconHeight,"),
    ("	const iconLeft = icon.x1;\n	const iconTop = icon.y1;\n",
     f"	// {NOTE} icons that start on a whole pixel\n"
     "	const snap = image.content && !hasIconTextFit && !iconRotate && !image.stretchX && !image.stretchY;\n"
     "	const iconLeft = icon.x1;\n	const iconTop = icon.y1;\n"),
)
edit_shader(
    "symbolIcon",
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
)
edit(
    MAIN,
    ("const symbolIconUniforms = (context, locations) => ({\n",
     'const symbolIconUniforms = (context, locations) => ({\n\t"u_snap": new Uniform2f(context, locations.u_snap),\n'),
    # Only the icon program has the uniform; the values of the others are built from these.
    ("translation, isText, texSize, pitchedScale, isOffset, heightAnchorGround) => {\n	return {\n		\"u_is_size_zoom_constant\"",
     "translation, isText, texSize, pitchedScale, isOffset, heightAnchorGround, snap = [0, 0]) => {\n	return {\n		\"u_snap\": snap,\n		\"u_is_size_zoom_constant\""),
    ("uLabelPlaneMatrix, glCoordMatrixForShader, translation, isText, texSize, pitchedTextRescaling, isOffset, heightAnchorGround);\n",
     "uLabelPlaneMatrix, glCoordMatrixForShader, translation, isText, texSize, pitchedTextRescaling, isOffset, heightAnchorGround, iconSnap(frameRenderContext));\n"),
    ("function drawLayerSymbols(",
     f"/** {NOTE} The size of the target in px if icons are to start on whole px, else 0. */\n"
     "function iconSnap({ data, projectedCamera, context }) {\n"
     "	return data.moving || projectedCamera.pitch !== 0 || projectedCamera.bearing !== 0 ? [0, 0] : context.viewport.get().slice(2);\n}\n"
     "function drawLayerSymbols("),
)
