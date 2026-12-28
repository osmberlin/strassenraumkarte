# Parity after the new area model on `main` (December 2026)

`main` brought path areas, roof shapes, platforms, the order by OSM `layer` and a new QGIS
project. Both renderers follow it now. Difference to QGIS 4.4 (pixelmatch, threshold 0.1):

| Renderer | Before | Now | Measured on |
|---|--:|--:|---|
| Rust `full-approx` | 2.42 % | 0.28 % | 10 tiles of the suite, z15–20, with labels |
| MapLibre | 5.2 % | 0.22 % | 8 compare locations, z17–20, with labels |

The two numbers are not comparable with each other: tiles and share of labels differ. Rust had
0.11 % while it painted the label halo like QGIS 4.4 (see below); the rest is the letters on top.

## Rust: what is left

- Start of hatches and textures in areas that a QGIS tile cuts.
- Paw prints in large dog parks sit elsewhere: QGIS starts the grid at the corner of the part inside the
  tile, Rust at the corner of the whole dog park, so its tiles join.
- Which of two colliding labels stays.

![Intersection](./2026-12-23/rust-intersection.jpg)
![Dense housing](./2026-12-23/rust-dense-housing.jpg)
![Park](./2026-12-23/rust-park.jpg)
![Residential street](./2026-12-23/rust-residential-street.jpg)

## MapLibre: what is left

See [step 15](../maplibre-progress/15-compiled-from-qgis/README.md).

## Found on the way

- QGIS 4.4 paints the label halo over the letters. The published map has the letters on top; both
  renderers follow the published map.
- `render/xyz_tiles.py` crashed with QGIS 4.4 while reading the label mask settings; fixed in a1d7bba.
- With GEOS 3.11 the roof processing stopped at a few overlay errors ("side location conflict");
  those pairs are skipped since 66b20f8.

## Dog parks and depth of water in Rust

Ported after the table above was measured; both are too faint to change its numbers. QGIS · before · now:

![Water and dog park](2026-12-23/rust-water-dog-park.jpg)
