# Proposing our MapLibre patches

State of 2026-12-24: our patches are made for MapLibre GL JS 6.23.0 and style spec 27.6.0. The newest are 6.23.1 and 27.7.0. Nothing is proposed yet.

Examples with a measurement, released version next to ours: `vector/features.html`, [online](https://strassenraumkarte-maplibre.netlify.app/features.html).
Each example contains its data and its style, so it can become a render test.
Drafts of the texts, in German: [maplibre-proposals.md](maplibre-proposals.md).

## Rules

- **A new property** starts as a design proposal in [maplibre-style-spec](https://github.com/maplibre/maplibre-style-spec#contributing). After it is accepted: a pull request for the spec (`v8.json` and a test), then one for GL JS. MapLibre Native needs an issue, not an implementation.
- **A fix without a new property** can be a pull request to [maplibre-gl-js](https://github.com/maplibre/maplibre-gl-js/blob/main/CONTRIBUTING.md), best with a test that fails first.
- **Each pull request:** one feature, unit tests, a render test (`test/integration/render/tests/<property>/<case>/`), pictures before and after, and a benchmark table (`npm run bench`, `npm run bench-e2e`) if speed is concerned.
- **AI** ([policy](https://github.com/maplibre/maplibre/blob/main/AI_POLICY.md)): issues and comments are written by a person, not generated. The person understands all code and names the tools used.

## Order

Layer blending is part of MapLibre since 6.20.0. Its images for layer opacity were faster than ours, so we use them now: the example with 160 layers takes about 50 ms per frame, patched and released.

Each change has a script in `vector/patches/tools/` ([list](./maplibre-patches.md#patches)). The scripts edit the built files, a pull request needs the change in the TypeScript sources.

| | Change | Chance | Start |
|---|---|---|---|
| 1 | `symbol-layer-opacity` | high | Accepted in [spec 1651](https://github.com/maplibre/maplibre-style-spec/issues/1651), not implemented |
| 2 | Icons do not show their neighbours in the sprite (`centroid`) | high | Pull request, small change |
| 3 | `fill-pattern-rotate`, with the origin of the pattern | good | Open proposal [spec 2079](https://github.com/maplibre/maplibre-style-spec/issues/2079); they look for a draft without seams between tiles |
| 4 | Patterns with a size on the ground | medium | [spec 2079](https://github.com/maplibre/maplibre-style-spec/issues/2079) and [spec 1881](https://github.com/maplibre/maplibre-style-spec/issues/1881) |
| 5 | Multisampled images for layer opacity and blending | medium | Issue with pictures and timings. It doubles the time per layer, so only for fills with `fill-antialias: false` |
| 6 | Exact coverage of thin lines | medium to low | Issue with pictures; changes most line render tests |
| 7 | Layer groups | medium to low, most useful for us | [Discussion 503](https://github.com/maplibre/maplibre/discussions/503) |
| 8 | `fill-layer-blur`, `line-layer-blur` | medium to low | New proposal, plain blur only |
| 9 | `progressiveMovement` | unknown | Discussion; [GL JS 7635](https://github.com/maplibre/maplibre-gl-js/pull/7635) (cached layers) was closed |
| 10 | `line-cross-fade`, `fill-shadow-*` | low | – |

Two prototypes come from the comparison with [Stamen's styles](./stamen-styles.md): `text-offset-side` (small, useful for every map with names beside streets) and the blur mode `rough` (only for painted maps). That comparison also gives `fill-layer-blur` a second use next to shadows: soft land cover.

These stay ours: the blur kernel of QGIS, `fill-pattern-nearest`, icons on whole pixels, drawing order, `multiply` as a blend function.
Not needed any more: the fix for the map that never comes to rest (does not happen with 6.23.0) and the reuse of images.
