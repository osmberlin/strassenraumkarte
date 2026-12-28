# Local MapLibre patches

We test our own renderer features by patching the installed `maplibre-gl` with
[`bun patch`](https://bun.sh/docs/install/patch). The patches live in `vector/patches/` and are
applied on every `bun install` (`patchedDependencies` in `vector/package.json`).

Why patch instead of fork: the edits are small, reviewable as a diff next to the style that
uses them, and need no separate build. If a patch grows past a few hundred lines, or we want to
propose it upstream, move it to a fork and write it against the TypeScript sources.

## How it is wired

- `maplibre-gl` ships unminified `dist/*-dev.mjs` bundles. The patch points the package's
  `exports` at `maplibre-gl-dev.mjs`, so every import gets the patched, readable build.
  `src/maplibre-setup.ts` loads the matching `maplibre-gl-worker-dev.mjs`.
- `src/maplibre-setup.ts` exports `mapLib`; every react-map-gl `<Map>` must receive
  `mapLib={mapLib}`. Otherwise react-map-gl lazily imports a second copy of MapLibre that never
  saw `addProtocol('pmtiles')`.
- New style properties also have to exist in `@maplibre/maplibre-gl-style-spec` (types and the
  reference JSON in both `index.mjs` and `index.cjs` — Bun loads the CJS build), or
  `bun run validate-style` and `tsc` reject them. That is the second patch file.
- The minified bundles (`dist/maplibre-gl.mjs`, `dist/maplibre-gl-worker.mjs`) are **not** patched.
  A production build therefore ships the larger dev bundle until a patch is upstreamed or moved to
  a fork build. `features.html` uses the minified files as the released version for comparison.

## Changing a patch

The scripts in `vector/patches/tools/` are the source of the patches. Do not edit the `.patch` files
or `node_modules` by hand. `apply-all.py` runs the scripts on the released packages in a fixed order,
because some build on others.

1. Change or add a script (a new one also goes into `ORDER` in `apply-all.py`).
2. Remove the two lines in `patchedDependencies` (`vector/package.json`) and run `bun install`, to get
   the released files back.
3. Make the patches again:

```bash
cd vector
bun patch maplibre-gl@6.23.0
bun patch @maplibre/maplibre-gl-style-spec@27.6.0
python3 patches/tools/apply-all.py
bun patch --commit node_modules/maplibre-gl
bun patch --commit node_modules/@maplibre/maplibre-gl-style-spec
rm -rf node_modules/.vite            # Vite caches the pre-bundled dependency
```

`patchlib.py` has the helpers. Since 6.23 the code that the main thread and the worker share is in both
`maplibre-gl-dev.mjs` and `maplibre-gl-worker-dev.mjs`, so most edits go into both.
The bundles keep `//#region src/…` markers, so the upstream source file of any function is easy
to find (`node_modules/maplibre-gl/src` has the TypeScript for reference).

**New MapLibre version:** change the versions, run the scripts and port each one that stops with an
error. Then check the result:

| Check | Must stay at |
|---|---|
| `bun run check`, `bun run e2e` | pass |
| `bun run screenshots` | 0.23 % mean difference to QGIS |
| `bun run scripts/measure-movement.ts` (nothing else running) | about 60 fps while moving |
| `/features.html` | right side as described, no console errors |
| Other places, also between two zoom levels, next to the [online version](https://strassenraumkarte-preview.netlify.app) | no hard edges in shadows |

The last one matters: the eight places of `screenshots` have whole zoom levels and missed a shadow with a
hard edge. Outside the box of a layer (`bounds`) an offscreen image still holds the previous layer, so a
shader must never read there.

## Pitfalls we hit (read before debugging a blank map)

- **Blank vector map, console says `URL scheme "pmtiles" is not supported`.** Two copies of
  MapLibre are loaded: ours (where `addProtocol` ran) and one that react-map-gl imported
  lazily. Vite pre-bundles them separately. Fix: `mapLib={mapLib}` on every `<Map>`. A request
  for `…/.vite/deps/maplibre-gl-worker.mjs` in the network tab is the same symptom (the second
  copy never got `setWorkerUrl`).
- **Do not alias `maplibre-gl` in `vite.config.ts`** to reach the dev bundle. It produced the
  duplicate above in a harder-to-see form. Redirecting `exports` inside the patch is what works.
- **`validate-style` says `unknown property`** although the spec patch is applied: Bun resolves
  `@maplibre/maplibre-gl-style-spec` to `dist/index.cjs`, Vite to `dist/index.mjs`. Patch both.
- **A patch edit has no effect in the browser:** `rm -rf node_modules/.vite` and restart
  `bun run dev`. Vite does not notice changes inside `node_modules`.
- **Check the console first.** `bun run e2e` fails on any console error at the compare
  locations; a thrown error in the style builder looks the same as a broken renderer (grey map).
- **Look at the pictures, not only at the score.** Use `bun run scripts/isolate.ts` for one QGIS
  layer at a time; in the full map small errors hide each other.
- **Compare locations must lie inside the tile extent** (`bun run scripts/inspect-pmtiles.ts`
  prints the bounds). Outside it both panes are blank and the diff looks perfect.
- **QGIS scale → MapLibre zoom is `log2(591657528 / scale) − 1`.** QGIS tiles are 256 px,
  MapLibre zooms count 512 px tiles. Use `scaleToZoom()` from `src/style/metres.ts`; without the
  −1 every scale-gated layer shows up one zoom level late.
- **`*-layer-*` properties cost an extra image per layer, up to the size of the screen.** Merge features into one layer
  with `case` expressions instead of one layer per class.

## Patches

Each script's docstring says how its patch works; the scripts stop with an error if MapLibre's code
changed. The style compiler ([maplibre-qgis-compiler.md](./maplibre-qgis-compiler.md)) sets the
properties, nobody writes them by hand.

### Compositing: draw a layer into an image first, then onto the map

| Property | What it does | Script |
|---|---|---|
| `{fill,line}-layer-blend` | Part of MapLibre since 6.20. We only draw `multiply` with a blend function of the GPU: MapLibre's shader needs a copy of the map for each layer and cannot read from multisampled images | `apply-multiply-fixed-function.py` |
| `symbol-layer-opacity` | Opacity of the finished layer: overlapping tree crowns do not add up | `apply-symbol-layer-opacity.py` |
| `metadata: {"layer-group": {id, opacity, blend, blur}}` | Consecutive layers with the same `id` become one image. A car hides its own shadow first, then both turn transparent | `apply-layer-group.py` |
| – | Order: nothing opaque is drawn ahead of these images, else they would cover areas above them | `apply-composite-order.py` |
| – | Multisampled images for areas without outline, so their edges are exact. Blurred images, and all while the map moves, have one pixel per CSS px on Retina displays | `apply-layer-composite.py` |

### Shadow, glow, blur

| Property | What it does | Script |
|---|---|---|
| `{fill,line}-layer-blur` | Blur radius in px, with the kernel of QGIS ("stack blur" up to 16 px, Gauss above) | `apply-layer-blur.py` |
| `{fill,line}-layer-blur-mode` | `normal`; `inner-edge` = inner shadow; `inside` = blurred, but only within the area | `apply-layer-blur.py` |
| `fill-shadow-color`, `-opacity`, `-blur`, `-translate` | The layer casts its shadow itself | `apply-fill-shadow.py` |

### Textures

| Property | What it does | Script |
|---|---|---|
| `fill-pattern-reference-zoom` | The image keeps the ground size it has at that zoom | `apply-pattern-ground.py` |
| `fill-pattern-rotate` | Rotation per feature | `apply-pattern-ground.py` |
| `fill-pattern-origin-x`, `-y` | The pattern starts at the corner of the feature, not of the tile | `apply-pattern-origin.py` |
| `fill-pattern-nearest` | No smoothing at the natural size, as QGIS does | `apply-pattern-nearest.py` |

### Lines and symbols

| Property | What it does | Script |
|---|---|---|
| – | A line covers exactly the share of each pixel that it should, also below 1 px | `apply-exact-line-coverage.py` |
| `line-cross-fade` | Opacity falls from one side of the line to the other (QGIS "Lineburst", kerb shade). Where parts of the line overlap in a corner, only the nearest one is drawn, through the depth buffer. Sharp corners of lines with an offset still stick out | `apply-line-cross-fade.py`, `apply-line-cross-fade-corners.py` |
| – | Icons do not show their neighbours in the sprite at their edges | `apply-symbol-centroid.py` |
| `content` box in the sprite JSON | Upright icons start on a whole pixel while the map rests | `apply-icon-snap.py` |

### Prototypes, not used by our map

Made to find out how far the styles of Stamen can go in MapLibre ([stamen-styles.md](./stamen-styles.md)).

| Property | What it does | Script |
|---|---|---|
| `{fill,line}-layer-blur-mode: rough`, `-layer-roughness`, `-layer-edge-shade` | Blur, mix with noise, cut: wobbly outline and dark edge, as painted with watercolour | `apply-layer-rough-edge.py` |
| `text-offset-side` | `reading` = names along lines stand all on the same side; `line` = side depends on the direction of the line (released) | `apply-text-offset-side.py` |

### Movement

| Map option | What it does | Script |
|---|---|---|
| `progressiveMovement` | While the map moves, it shows the last finished picture, shifted and scaled, and draws the next one over several frames. Where that picture does not reach yet, only the plain areas are drawn. At rest nothing changes | `apply-progressive-movement.py` |

Examples of the patches next to the released MapLibre: [online](https://strassenraumkarte-maplibre.netlify.app), or `bun run dev`, then `/features.html` and `/stamen.html`. What we could propose upstream: [maplibre-upstream.md](./maplibre-upstream.md).

## Speed

Playwright Chromium on a Mac, 1440 × 900 at device pixel ratio 2. "Full frame" is a complete picture at rest.

| Location | Full frame, 6.0.0 | Full frame, 6.23.0 | Moving | Moving without `progressiveMovement` |
|---|---|---|---|---|
| Intersection | 84 ms | 58 ms | 60 fps | 20 fps |
| Dense housing | 231 ms | 129 ms | 60 fps | 9 fps |
| Playground | 156 ms | 95 ms | 60 fps | 13 fps |

- Multisampling doubles the time of a composited layer. Only areas with `fill-antialias: false` get it.
- `invalidateFramebuffer` after resolving a multisampled image made frames 10 to 20 % slower (Metal), so we leave it out.

## Good to know about QGIS effects

- Sizes in map units are Web Mercator metres, not ground metres.
- Angles run clockwise from north (135 = lower right).
- Effects build on each other: the shadow is cast by the glow, not by the area.
- An effect on a symbol layer works per feature, one on the renderer works per QGIS layer.
