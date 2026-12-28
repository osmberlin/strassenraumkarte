#!/usr/bin/env python3
"""`text-offset-side: "reading"`: all names along lines stand on the same side of their line. Prototype.

`text-offset` counts from the direction in which the line is drawn. If `text-keep-upright` turns a name
around, it stays on that side, so a positive offset is below one street and above the next one. With
"reading" the offset turns around together with the text: positive is always below. The collision circles
follow. A layout property: layers with different values must not share a bucket. The default "line" is the released behaviour, which is right for the two sides of a border.
"""
from patchlib import MAIN, NOTE, add_property, edit

add_property("text-offset-side", "text-keep-upright", "Side of a `text-offset` along a line: from the direction of the `line`, or as you read it.",
             type="enum", default="line", values=["line", "reading"], ts='"line" | "reading"', layer="symbol", group="layout", parameters=["zoom"])
edit(
    MAIN,
    ("function updateLineLabels(", f"""/** {NOTE} Does `text-offset` turn around with the text? Only if the text does. */
const offsetFollowsText = (bucket) => {{
	const layout = bucket.layers[0].layout;
	return layout.get("text-offset-side") === "reading" && layout.get("text-keep-upright");
}};
/** {NOTE} The same line, without the points that were calculated for the other side. */
const forOtherSide = (context) => ({{ ...context, projectionCache: {{ ...context.projectionCache, offsets: {{}} }} }});
function updateLineLabels("""),
    ("""placeUnflipped.needsFlipping && placeGlyphsAlongLine({
			projectionContext,
""", """placeUnflipped.needsFlipping && placeGlyphsAlongLine({
			projectionContext: isText && offsetFollowsText(bucket) ? forOtherSide(projectionContext) : projectionContext,
			offsetSide: isText && offsetFollowsText(bucket) ? -1 : 1,
"""),
    ("	const lineOffsetY = symbol.lineOffsetY * fontScale;\n", "	const lineOffsetY = symbol.lineOffsetY * fontScale * (args.offsetSide ?? 1);\n"),
    ("circlePixelDiameter, textPixelPadding, translation, getElevation) {\n", "circlePixelDiameter, textPixelPadding, translation, getElevation, offsetFollowsText = false) {\n"),
    ("textPixelPadding, context.translationText, context.getElevation);\n", "textPixelPadding, context.translationText, context.getElevation, offsetFollowsText(context.bucket));\n"),
    ("		const firstAndLastGlyph = placeFirstAndLastGlyph(labelPlaneFontScale, glyphOffsetArray, lineOffsetX, lineOffsetY, false, symbol, false, projectionContext);\n",
     """		let firstAndLastGlyph = placeFirstAndLastGlyph(labelPlaneFontScale, glyphOffsetArray, lineOffsetX, lineOffsetY, false, symbol, false, projectionContext);
		if (offsetFollowsText && firstAndLastGlyph) {
			let ends = [firstAndLastGlyph.first.point, firstAndLastGlyph.last.point];
			if (pitchWithMap) ends = this.projectPathToScreenSpace(ends, projectionContext).map((p) => p.point);
			// The y axis of `requiresOrientationChange` points up.
			const [from, to] = ends.map((p) => new Point(p.x, -p.y));
			if (requiresOrientationChange(symbol.writingMode, from, to, 1)?.needsFlipping) firstAndLastGlyph = placeFirstAndLastGlyph(labelPlaneFontScale, glyphOffsetArray, lineOffsetX, -lineOffsetY, false, symbol, false, forOtherSide(projectionContext));
		}
"""),
)
