# Straßenraumkarte · vector output

PostGIS → GeoJSONSeq → tippecanoe → `.pmtiles`, with a MapLibre style compiled from the QGIS project
([how](../docs/maplibre-qgis-compiler.md)), plus a raster/vector compare harness.

## Prerequisites

- Running PostGIS with processed Straßenraumkarte tables (defaults: `localhost:5433` / `strassenraumkarte` / `postgres` — same as `data/db_config.sh`)
- `tippecanoe`, `bun`
- `PGPASSWORD` (or `~/.pgpass`) for the DB user
- Optional for compare: QGIS tiles under `render/tiles/` (Vite serves them at `/raster/…`; `./render/preview_server.py` on `:8000` is only needed for the standalone QGIS preview UI)
- Optional for 3-pane compare: Rust **full-approx** tiles from `./audit/tile-regression/scripts/render-suite-full.sh` (Vite serves newest `runs/full-approx-*/rust` or `runs/latest-rust` at `/raster-rust/…`, or set `RUST_TILES_ROOT=… bun run dev`)

## Workflow

```bash
cd vector
bun install
PGPASSWORD=… bun run pipeline   # export + tiles + sprite
bun run validate-style          # validateStyleMin
bun run dev                     # http://127.0.0.1:5177
```

Preview: http://127.0.0.1:5177/#16/52.4768/13.4222  
Debug tile contents (blue fills / purple lines / red points): http://127.0.0.1:5177/?style=debug — or tick **Debug tile style** in the header.  
Compare (QGIS · Rust · Vector): http://127.0.0.1:5177/?compare=1&location=intersection&mode=side-by-side&panes=qgis,rust,vector  

Side-by-side lays panes in one horizontal row. Toggle QGIS / Rust / Vector in the header (synced to `?panes=`). Swipe/blend overlay one raster vs vector.

```bash
bun run screenshots   # needs dev → compare-output/index.html (QGIS vs vector; SHOT_OUT=… for a named run)
bun run scripts/montage.ts <out-dir> qgis=<run>/raster before=<run>/vector after=<run>/vector
bun run e2e           # console-clean Playwright across compare locations
bun run check         # type-check + validate-style + unit tests
```

## Online preview

<https://strassenraumkarte-preview.netlify.app>, a static copy without a server or database.

```bash
scripts/render-preview-tiles.sh   # raster tiles: QGIS and the Rust styles, about 10 minutes
bun run preview:build             # → dist/, about 210 MB; stops if a local path is in it
netlify deploy --prod --no-build --dir dist --site strassenraumkarte-preview
```

The site belongs to the Netlify team `tordans`. The URL stays the same after each deploy. A push does
not update it: run the commands above after a change that people should see.
Check it as a visitor with a slow line would see it (Chrome: Network → 3G): something must appear
within seconds. The first version waited for 19 MB of icons and stayed empty.

## Online examples

<https://strassenraumkarte-maplibre.netlify.app>: the example pages of our MapLibre patches (`features.html`)
and of Stamen's styles (`stamen.html`), for the discussion with the MapLibre community. A site of its
own, so the map and the examples can be updated separately.

| Site | Branch | Shows |
| --- | --- | --- |
| [strassenraumkarte-preview](https://strassenraumkarte-preview.netlify.app) | `experiment-rust-pixel-port-vector-map` | Map, comparison with QGIS and Rust |
| [strassenraumkarte-maplibre](https://strassenraumkarte-maplibre.netlify.app) | `maplibre-proposals`, on top of it | Examples |

A push updates neither of them. To update the examples, in `vector/` on the branch `maplibre-proposals`:

```bash
bun install                       # applies the patches of this branch
bun run dev                       # look at /features.html and /stamen.html
bun run e2e example-pages         # both pages without errors, needs dev
bun run examples:build            # → dist-examples/; needs no map tiles, stops if a local path is in it
netlify deploy --no-build --dir dist-examples --site strassenraumkarte-maplibre          # draft with its own URL
netlify deploy --prod --no-build --dir dist-examples --site strassenraumkarte-maplibre   # online
```

- The site belongs to the Netlify team `tordans`. `netlify login` once, `netlify status` shows the account.
- A change of the patches belongs on the lower branch. Rebase `maplibre-proposals` onto it, run
  `bun run features:pictures`, then update **both** sites.
- Afterwards open both pages online and press "Measure" once.

## Zoom

The archive holds z15–18 (`SOURCE_MAXZOOM` in `layers.ts`), the camera goes to z20 and enlarges z18
tiles. Do not set `source.maxzoom` to 20: MapLibre would request tiles that do not exist.

## Where things are

| Path | Role |
| --- | --- |
| `style-compiler/` | Reads the `.qgz` into `qgis-style.json` |
| `src/qgis/` | Compiles that JSON into MapLibre layers |
| `src/style/` | Labels, legend, source, units |
| `layers.ts` | Label tables, zoom range |
| `scripts/export.ts`, `build-tiles.ts`, `build-sprite.ts` | The three steps of `pipeline` |
| `scripts/isolate.ts` | One QGIS layer next to its MapLibre counterpart |
| `scripts/measure-movement.ts` | Frames per second while the map moves, time of a full frame (needs dev) |
| `patches/` | MapLibre patches, applied by `bun install` ([docs](../docs/maplibre-patches.md)) |
| `locations.ts`, `src/compare/` | Compare viewpoints and page |
| `features.html`, `src/features/` | One example per MapLibre patch next to the released version, with a measurement |
| `stamen.html`, `src/stamen/` | Compromises of Stamen's vector styles, rebuilt ([docs](../docs/stamen-styles.md)) |
| `scripts/stamen-data.py` | Makes the small OSM extracts for that page |
| `scripts/feature-pictures.ts` | Pictures of both pages, render tests of the first (`bun run features:pictures`) |

More: [gaps](../docs/maplibre-style-gaps.md), [before/after pictures](../docs/maplibre-progress/README.md).

## MapLibre 6 + Vite

Worker: `import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url'` then `setWorkerUrl(workerUrl)`.  
PMTiles: `addProtocol('pmtiles', …)`.  
react-map-gl **≥ 8.1.2** for MapLibre 6 camera API.
