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
| Dense housing, z17 | 0.37 % |
| Residential street, z19 | 0.31 % |
| Playground, z18 | 0.18 % |
| Courtyard furniture, z19 | 0.20 % |
| Sett street, z20 | 0.25 % |
| Park / water, z17 | 0.33 % |
| **Mean** | **0.23 %** |

With the hand-written style the mean was 5.2 % against the same QGIS project.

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
