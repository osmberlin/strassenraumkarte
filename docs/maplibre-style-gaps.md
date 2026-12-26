# MapLibre style gaps

What the QGIS map needs and MapLibre GL JS 6 does not offer, and how the vector channel solves it.
Numbers and pictures: [step 15](./maplibre-progress/15-compiled-from-qgis/README.md).

| Gap | Solution |
|---|---|
| Drop shadow, inner shadow, glow | [Patch](./maplibre-patches.md#shadow-glow-blur) |
| Multiply and screen, opacity of a whole layer | [Patch](./maplibre-patches.md#compositing-draw-a-layer-into-an-image-first-then-onto-the-map) |
| Textures in ground size, rotated, starting at the feature | [Patch](./maplibre-patches.md#textures) |
| Lines below 1 px, lines that fade sideways | [Patch](./maplibre-patches.md#lines-and-symbols) |
| Hatches and point patterns | Images in the sprite, used as textures |
| Gradients (roofs, water), hashed lines, dashes | Geometries in the tiles |
| Marker lines | Points in the tiles |

Still open:

- Pattern start of areas that a QGIS tile cuts; a few street names (QGIS moves a name away from other labels, we keep it in the middle of the street).
- The minified MapLibre build is not patched, so the bundle is larger than necessary.
- All patches are local. `*-layer-blend` has an upstream proposal, the others do not.
