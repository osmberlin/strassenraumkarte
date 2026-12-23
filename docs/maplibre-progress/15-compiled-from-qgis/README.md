# 15 — The style is compiled from the QGIS project

Columns: QGIS (project of `main`, December 2026) · vector in step 14 · vector now.

Until step 14 the MapLibre style was written by hand. Now it is compiled from
`style/strassenraumkarte.qgz` ([how](../../maplibre-qgis-compiler.md)), so the new layers from
`main` (path areas, roof shapes, platforms, order by OSM `layer`) came with it.

Difference to QGIS (pixelmatch, threshold 0.1, labels included):

| Location | Now |
| --- | ---: |
| Intersection, z18 | 0.19 % |
| Dense trees, z18 | 0.01 % |
| Dense housing, z17 | 0.36 % |
| Residential street, z19 | 0.31 % |
| Playground, z18 | 0.18 % |
| Courtyard furniture, z19 | 0.20 % |
| Sett street, z20 | 0.24 % |
| Park / water, z17 | 0.21 % |
| **Mean** | **0.21 %** |

With the hand-written style the mean was 5.2 % against the same QGIS project.

Seven other places that were never used for tuning have a mean of 0.30 % (z15 0.84 %, z16 0.30 % and
0.31 %, z18 0.11 % and 0.22 %, z19 0.02 % and 0.33 %). They showed three errors that the first eight
did not: names of areas repeated in every tile, no shadow of shrubs on larger shrubs, and car parks
missing below parking spaces. At z15 nearly all of the rest is street names.

![Other places](./other-places.jpg)

In the third column the QGIS tile loses the pitch markings below a tile border; the vector map draws
them in full.

## Speed

Composited layers (shadow, glow, opacity, groups) were drawn through images as large as the screen.
They now cover only their content, and use one pixel per CSS px when they are blurred or the map
moves ([apply-scratch-images.py](../../../vector/patches/tools/apply-scratch-images.py)).
Multisampled image area per frame on a Retina display, in screens:

| Location | Before | At rest | Moving |
|---|---|---|---|
| Intersection | 33 | 7.5 | 3.4 |
| Dense housing | 55 | 15 | 6.7 |

Dense places at z17 to z18 are still not smooth on a Retina display.

## What still differs, and why

- **Labels.** QGIS 4.4 paints the halo over the letters. The published map has the letters on top,
  so we keep that. Street names sit elsewhere because QGIS places them per tile.
- **Texture phase** of areas that a QGIS tile cuts: the pattern starts at the corner of the cut
  piece, which no other tile layout can repeat.
- **±1 colour steps** where many transparent layers meet (rounding).

## Lessons

- Measure one QGIS layer at a time (`bun run scripts/isolate.ts <location> "<layer>"`). In the
  full map several small errors hide each other.
- Most remaining errors were in the order of drawing, not in colours: shadow before glow before
  area, trees by crown size, hatches after textures.
- Check places that were not used for tuning.
- QGIS works in whole pixels: photos, upright icons and glow widths are rounded. Half a pixel is
  what made small icons look blurred.

![Intersection](./intersection.jpg)
![Dense trees](./dense-trees.jpg)
![Dense housing](./dense-housing.jpg)
![Residential street](./parking-street.jpg)
![Playground](./playground.jpg)
![Courtyard furniture](./courtyard-furniture.jpg)
![Sett street](./sett-street.jpg)
![Park](./park-water.jpg)
