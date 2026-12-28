# From the QGIS project to the MapLibre style

`style/strassenraumkarte.qgz` is the only source of the vector style. Nobody ports layers by hand;
only the labels are written in MapLibre terms (`vector/src/style/labels.ts`).

```
strassenraumkarte.qgz
  └─ style-compiler/extract_qgis_style.py → style-compiler/qgis-style.json
       ├─ src/qgis/compile.ts   → MapLibre layers (runs in the browser)
       └─ scripts/export.ts     → tiles: only the columns and geometries the style needs
            ├─ scripts/build-tiles.ts   → public/tiles/*.pmtiles
            ├─ scripts/build-sprite.ts  → icons and patterns, one sheet per zoom, loaded when a tile needs them
            └─ src/qgis/generated/data-facts.json → which rules have data
```

## After a style change in QGIS

```bash
python3 vector/style-compiler/extract_qgis_style.py   # the git diff of the JSON shows what changed
cd vector
PGPASSWORD=… bun run pipeline                         # export, tiles, sprite
bun run check
```

An expression function or symbol type the compiler does not know stops with an error instead of
drawing something wrong.

## How things are mapped

| QGIS | MapLibre |
| --- | --- |
| Layer copies per OSM `layer` value | One layer per value that occurs in the data |
| Rules of a layer | Merged into one layer with `case` expressions, so features keep their drawing order. Split only if one feature matches several rules |
| Expressions | Translated (`translate.ts`), or evaluated in the export (`evaluate.ts`) for markers |
| Scale limits | `minzoom` / `maxzoom` |
| Layer opacity and blend mode | `*-layer-opacity`, `*-layer-blend`, or a layer group if several layers belong together |
| Shadow, glow, inner shadow, blur | [Patched](./maplibre-patches.md) properties |
| Textures and hatches | `fill-pattern` in ground size, starting at the corner of the feature |
| Markers, marker lines | Points in the tiles, one image per look and zoom level |
| Dashed lines, hashed lines, gradients | Cut into geometries in the export |
| Areas that cover each other | Where transparency would show it, the export cuts off the covered part (`*_top`, `*_shown`) |

## Finding a difference

```bash
bun run dev                                                       # in another terminal
SHOT_OUT=compare-output/<name> bun run screenshots                # whole map, 8 locations
bun run scripts/isolate.ts playground "tree crown (> z16)"        # one QGIS layer
bun run scripts/isolate.ts playground "*"                         # ranking of all layers
```

What cannot be matched is listed in [step 15](./maplibre-progress/15-compiled-from-qgis/README.md).
