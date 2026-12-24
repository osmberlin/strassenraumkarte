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
- The minified production bundles are **not** patched. A production build therefore ships the
  larger dev bundle until a patch is upstreamed or moved to a fork build.

## Changing a patch

```bash
cd vector
bun patch maplibre-gl@6.0.0          # makes node_modules/maplibre-gl editable
# edit node_modules/maplibre-gl/dist/maplibre-gl-dev.mjs (renderer)
#      node_modules/maplibre-gl/dist/maplibre-gl-shared-dev.mjs (spec JSON, paint properties, worker code)
#      node_modules/maplibre-gl/dist/maplibre-gl.d.ts (types)
bun patch --commit node_modules/maplibre-gl
rm -rf node_modules/.vite            # Vite caches the pre-bundled dependency
bun run dev
```

The bundles keep `//#region src/…` markers, so the upstream source file of any function is easy
to find (`node_modules/maplibre-gl/src` has the TypeScript for reference).

When bumping `maplibre-gl`, the patch has to be re-applied by hand against the new version.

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

Every patch has a script in `vector/patches/tools/` that made the edit. Its docstring says how the
patch works; the scripts stop with an error if MapLibre's code changed. The style compiler
([maplibre-qgis-compiler.md](./maplibre-qgis-compiler.md)) sets the properties, nobody writes them
by hand.

### Compositing: draw a layer into an image first, then onto the map

| Property | What it does | Script |
|---|---|---|
| `{fill,line}-layer-blend` | `multiply`, `screen`, `plus` for the whole layer. Names follow [style-spec#1661](https://github.com/maplibre/maplibre-style-spec/issues/1661) | (first patch, by hand) |
| `symbol-layer-opacity` | Opacity of the finished layer: overlapping tree crowns do not add up | `apply-symbol-layer-opacity.py` |
| `metadata: {"layer-group": {id, opacity, blend, blur}}` | Consecutive layers with the same `id` become one image. A car hides its own shadow first, then both turn transparent | `apply-layer-group.py`, `apply-group-blur.py` |
| – | Order: nothing opaque is drawn ahead of these images, else they would cover areas above them | `apply-composite-order.py` |
| – | Multisampled images, so area edges are exact without the extra outline | `apply-msaa-and-qgis-blur.py` |
| – | Speed: these images are only as large as their content. Blurred ones, and all while the map moves, have one pixel per CSS px on Retina displays | `apply-scratch-images.py` |

### Shadow, glow, blur

| Property | What it does | Script |
|---|---|---|
| `{fill,line}-layer-blur` | Blur radius in px, with the kernel of QGIS ("stack blur" up to 16 px, Gauss above) | `apply-layer-blur.py`, `apply-msaa-and-qgis-blur.py` |
| `{fill,line}-layer-blur-mode` | `normal`; `inner-edge` = inner shadow; `inside` = blurred, but only within the area | `apply-layer-blur-mode.py`, `apply-group-blur.py` |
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
| – | The map stops redrawing when a symbol layer is outside its zoom range | `apply-placement-rest.py` |

### Movement

| Map option | What it does | Script |
|---|---|---|
| `progressiveMovement` | While the map moves, it shows the last finished picture, shifted and scaled, and draws the next one over several frames. Where that picture does not reach yet, only the plain areas are drawn. At rest nothing changes | `apply-moving-image.py` |

Examples of the patches next to the released MapLibre, and what we could propose upstream, are in the pull request that builds on this branch.

## Good to know about QGIS effects

- Sizes in map units are Web Mercator metres, not ground metres.
- Angles run clockwise from north (135 = lower right).
- Effects build on each other: the shadow is cast by the glow, not by the area.
- An effect on a symbol layer works per feature, one on the renderer works per QGIS layer.
