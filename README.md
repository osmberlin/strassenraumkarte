# Straßenraumkarte (Street Space Map)

The *Straßenraumkarte* is a map style with a particular focus on the spatial organisation of urban and street space — especially carriageways and objects in the public realm, as well as urban land use. It was developed as a basemap for OpenStreetMap projects in Berlin-Neukölln, but can now be generated for other places as well.

The appeal of the style, which is aesthetically inspired by architectural plans, lies in its detailed depiction of urban environments. It emphasises carriageway surfaces, street furniture, buildings, land-use detail, and parked cars in the street space. Where these features are to be shown for a place, they often first need to be mapped in OpenStreetMap — which can be a labour-intensive process.

Technically, the style combines a QGIS project (with the layer styling) and an involved data pipeline based on osm2pgsql and SQL post-processing that prepares geometries and attributes for rendering.

A second **vector output channel** lives in [`vector/`](vector/): PostGIS → GeoJSONSeq → tippecanoe → PMTiles, with a MapLibre style compiled from the QGIS project and a raster/vector compare UI. See [`vector/README.md`](vector/README.md).

Note: This repository is a new, modernised version based on an osm2pgsql / SQL / QGIS workflow; the original version (Overpass / Python / QGIS) lives at [osmberlin/strassenraumkarte-neukoelln](https://github.com/osmberlin/strassenraumkarte-neukoelln).

<table>
  <tr>
    <td width="50%"><img src="docs/examples/example01.jpg" alt="Example of the Straßenraumkarte 1"></td>
    <td width="50%"><img src="docs/examples/example02.jpg" alt="Example of the Straßenraumkarte 2"></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/examples/example03.jpg" alt="Example of the Straßenraumkarte 3"></td>
    <td width="50%"><img src="docs/examples/example04.jpg" alt="Example of the Straßenraumkarte 4"></td>
  </tr>
</table>

## Requirements

The following tools are required to run the data pipeline and tile rendering (package names may vary by distribution):


| Component                           | Purpose                                                                        |
| ----------------------------------- | ------------------------------------------------------------------------------ |
| **PostgreSQL** + client (`psql`)    | Database server and CLI                                                        |
| **PostGIS ≥ 3.4** (with **GEOS ≥ 3.12**) | Spatial types/functions used by import and SQL processing |
| **PostGIS SFCGAL** (`postgis_sfcgal`) | Straight skeleton / medial axis functions used by SQL processing (labels, roof shapes) |
| **osm2pgsql**                       | OSM import into PostGIS                                                        |
| **osmium-tool** (`osmium`)          | Optional bbox extracts from a PBF                                              |
| **QGIS** (PyQGIS / Python bindings) | Render XYZ tiles from `style/strassenraumkarte.qgz` via a custom metatile loop |
| **curl**                            | Downloads (Geofabrik extracts, TILDA parking data)                             |
| **Python packages** `numpy`, GDAL bindings (e.g. `python3-gdal`) | Data pipeline (water depth) and tile rendering (shadows) |
| **Python packages** `Pillow`, `psycopg2` (optional) | Needed for image export and tile updates; `psycopg2` also speeds up rendering at z19+ |


Optional for interactive styling: open `style/strassenraumkarte.qgz` in the QGIS GUI (same database connection as below).

Default connection and project CRS (override with environment variables or CLI flags):


| Variable  | Default             | Meaning                                                        |
| --------- | ------------------- | -------------------------------------------------------------- |
| `DB_NAME` | `strassenraumkarte` | PostgreSQL database                                            |
| `DB_USER` | `postgres`          | Database user                                                  |
| `DB_HOST` | `localhost`         | Database host                                                  |
| `DB_PORT` | `5433`              | Database port                                                  |
| `CRS`     | `3857`              | Project CRS (EPSG code) for osm2pgsql import / PostGIS storage |


Credentials are normally provided via [`~/.pgpass`](https://www.postgresql.org/docs/current/libpq-pgpass.html) (file mode `600`), for example:

```text
localhost:5433:*:postgres:YOUR_PASSWORD
```

Shared defaults live in `data/db_config.sh`.

## Setup

1. **Make sure** the tools listed under Requirements are installed.
2. **Start PostgreSQL** and ensure you can connect with the defaults above (or set `DB_*` / `PGPASSFILE`).
   Not every distribution packages SFCGAL (e.g. on Arch/Manjaro it is only in the AUR). A Docker container with a recent PostGIS image ships everything needed and listens on the default port:
   ```bash
   docker run -d --name strassenraumkarte-db -p 127.0.0.1:5433:5432 \
     -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB=strassenraumkarte \
     --shm-size=2g -v strassenraumkarte-pgdata:/var/lib/postgresql \
     postgis/postgis:18-3.6
   ```
   `trust` skips passwords, so keep the port bound to `127.0.0.1`. Older images such as `postgis/postgis:17-3.5` are built against GEOS 3.9 and fail in `platform.sql`.
3. **Create the database and enable PostGIS + SFCGAL** (if missing):
   ```bash
   ./run.sh --setup-db
   ```
4. **Verify** tools and database:
   ```bash
   ./run.sh --check
   ```
5. **QGIS project:** `style/strassenraumkarte.qgz` must point at the same host/port/database and use EPSG:3857 (same as `CRS` / `--crs`, unless you intentionally diverge — see [Rendering + CRS](#rendering--crs)). Its datasources connect as user `postgres` without a stored password; the password comes from `~/.pgpass`. With the `.pgpass` line above, QGIS opens the project without asking for credentials. Rendering uses `DB_USER` from `data/db_config.sh` instead of the project's user.

## Docker (Berlin test)

For a contained PostGIS + data-prep environment (Berlin PBF via configurable symlink, host QGIS for rendering), see [`docker/README.md`](docker/README.md).

## Vector output (prep)

Experimental MapLibre / tippecanoe channel lives in [`vector/`](vector/README.md): export PostGIS → GeoJSONSeq → `.pmtiles`, then `bun run dev` for the map in the look of the QGIS project.

## Performance audits

To time every pipeline step (ingest / import / SQL / render), write gitignored raw data under `audit/runs/`, and generate a findings report (safe to run beside agent work), see [`audit/README.md`](audit/README.md).

```bash
PERF_AUDIT_LABEL=berlin-starter ./audit/run-with-audit.sh ./docker/run-berlin.sh
```

## Tile rendering

`run.sh` renders the map as XYZ tiles directly from the QGIS project, by default as WebP for zoom levels 15–20.

- **Parallel and memory-aware:** Several metatiles are rendered at the same time. By default (`--jobs dynamic`), the number of parallel workers follows the free RAM, so a render does not freeze the machine. To limit the load yourself, set a fixed number, e.g. `--jobs 2`.
- **Interrupt and continue:** A render can be stopped at any time (Ctrl+C or **Stop** in the [preview](#interactive-preview)). The log then ends with a ready-to-use command to continue it; `--resume` skips tiles that already exist.
- **Seamless tiles:** Tiles are rendered in blocks (metatiles) with a margin, so labels and symbols continue across tile edges.

How long a render takes depends on the extent and the zoom range. Measured on a machine with 32 GB RAM and an oldish Intel i7-7700HQ (8 threads):

| Extent                                                     | Zoom  | Duration                                     |
| ---------------------------------------------------------- | ----- | -------------------------------------------- |
| A few streets or a neighbourhood                           | 15–20 | a few minutes                                |
| A metropolitan district or a medium-sized city (ca. 20 km²) | 15–20 | ca. 10 minutes, plus ~5 minutes data preparation |
| A major city such as [Berlin](https://strassenraumkarte.osm-berlin.org/) (ca. 900 km², with [boundary clip](#limit-to-a-boundary-optional)) | 11–20 | ca. 5 hours, plus ~1 h 40 min data preparation |

Zoom 20 takes by far the longest. For a first try, a small extent with `--zmax 19` is enough (see the examples below).

## Usage

### Full pipeline (process + render)

From the repository root, `run.sh` imports and processes the OSM data and then renders the tiles. `--data` takes a Geofabrik URL or a local `.osm.pbf`. `--bbox` (`xmin,ymin,xmax,ymax` in WGS84) is optional; without it, the whole file is imported and rendered.

```bash
# A specific extent from fresh OSM data (example: ~4×5 km / ~20 km² in Berlin-Neukölln)
./run.sh \
  --bbox 13.3924,52.4543,13.4859,52.5009 \
  --data https://download.geofabrik.de/europe/germany/berlin-latest.osm.pbf

# An extent from a local OSM pbf file, without z20 (example: small area around Richardplatz, Berlin)
./run.sh \
  --bbox 13.439498,52.472155,13.449776,52.475932 \
  --data data/osm/berlin-latest.osm.pbf \
  --zmax 19

# A full, fresh OSM extract (example: all of Berlin)
# Note: depending on area and zoom level, this could take a very long time
./run.sh --data https://download.geofabrik.de/europe/germany/berlin-latest.osm.pbf
```

Tiles are written as XYZ files under `render/tiles/{z}/{x}/{y}.{webp|png|jpg}`.

### Database only / rendering only

Both steps can also be run separately, e.g. to look at the data in QGIS first, or to render again after changing the style:

```bash
# Only import and process the data into the database (--skip-render)
./run.sh \
  --bbox 13.439498,52.472155,13.449776,52.475932 \
  --data data/osm/berlin-latest.osm.pbf \
  --skip-render

# Only render tiles from the existing database (--render-only, no --data needed)
./run.sh --render-only --bbox 13.439498,52.472155,13.449776,52.475932 --zmax 19
```

### Options

<details>
<summary>All options of <code>run.sh</code> (also <code>./run.sh --help</code>)</summary>

| Option              | Meaning                                                                       |
| ------------------- | ----------------------------------------------------------------------------- |
| `--data`            | Geofabrik URL or local `.osm.pbf` (not needed with `--render-only`)           |
| `--bbox`            | Extent `xmin,ymin,xmax,ymax` in WGS84                                         |
| `--setup-db`        | Create the database and enable PostGIS + SFCGAL if missing                          |
| `--check`           | Only check tools and database connection                                      |
| `--refresh`         | Drop and recreate the database schema before the import                       |
| `--skip-processing` | Import only, without SQL processing                                           |
| `--parking`         | Download street parking from TILDA (see [Street parking](#street-parking-optional)) |
| `--clip-relation`   | Limit the map to an administrative boundary (OSM relation id, see [Limit to a boundary](#limit-to-a-boundary-optional)) |
| `--clip-fade`       | Fade width outside the boundary in metres (default: 250; 0 = hard edge)      |
| `--clip-line`       | Also draw the boundary as a red dash-dot line on the map                     |
| `--no-clip`         | Render without the boundary clip stored in the database                       |
| `--skip-render`     | Stop after data preparation                                                   |
| `--render-only`     | Render from the existing database, without import and processing             |
| `--zmin` / `--zmax` | Zoom range (default: 15 / 20)                                                 |
| `--resume`          | Skip tiles that already exist, e.g. to continue an interrupted render        |
| `--inside`          | Only write tiles fully inside the bbox (keeps edges of a larger render intact) |
| `--jobs`            | Parallel workers: `dynamic` (default, based on free RAM) or a fixed number    |
| `--format`          | `webp` (default), `png` or `jpg`                                              |
| `--quality`         | WebP/JPEG quality 0–100 (default: 90 for tiles, 95 for image export; 100 = lossless WebP) |
| `--background`      | Background colour `#rrggbb` (default: `#ededed`)                              |
| `--dpi`             | Render DPI (default: 96)                                                      |
| `--metatile`        | Metatile size in tiles per side (default: `8,18:16` = 8, from z18 on 16)      |
| `--gutter`          | Extra tiles around each metatile for seamless labels (default: 1)             |
| `--project`         | QGIS project (default: `style/strassenraumkarte.qgz`)                         |
| `--out`             | Output directory (default: `render/tiles`)                                    |
| `--crs`             | EPSG code (default: 3857; normally leave unchanged, see [Rendering + CRS](#rendering--crs)) |

</details>

### Street parking (optional)

Parked vehicles come from street-parking **lines** supplied separately (not from the OSM import). Two sources are supported:

1. **TILDA Parkraum** — export the dataset `parkings` ([docs](https://tilda-geo.de/docs/parkings?r=parkraum-berlin-euvm)) of a [TILDA](https://tilda-geo.de) parking region (e.g. [Berlin](https://tilda-geo.de/regionen/parkraum-berlin-euvm)) as GeoPackage and save it as `data/parking/street_parking.gpkg`. The export is access protected, so only people with access to the region can provide this file.
2. [street_parking.py](https://github.com/SupaplexOSM/street_parking.py) — the predecessor script that generates parking lines from OSM; place the line output as `data/parking/street_parking_lines.geojson` or `data/parking/street_parking.geojson`.

Processing looks for these files in that order (GPKG first). If none exist, street-parking tables are dropped and the map is built without parked cars. Do **not** use the point export (`street_parking_points.geojson`); vehicle points are generated in SQL.

When present, these lines are snapped generically to carriageway edges during processing and turned into individual vehicles for rendering. Depending on mapping quality and possible processing errors, the result does not always match the real parking layout at a given place.

### Limit to a boundary (optional)

A map of a whole city does not need the area outside its border. With `--clip-relation <OSM relation id>` (e.g. `62422` = Berlin) the pipeline:

- drops all data outside the boundary plus a fade margin, and cuts the street, waterway and place labels to the boundary,
- writes only tiles that touch the boundary plus that margin (for Berlin about half the tiles of its bounding box),
- fades the map into the background colour over `--clip-fade` metres outside the boundary (default 250; `0` = hard edge);
- with `--clip-line` also draws the boundary itself as a red dash-dot line on top of the map.

```bash
# whole Berlin, limited to the city boundary
./run.sh --data https://download.geofabrik.de/europe/germany/berlin-latest.osm.pbf \
  --clip-relation 62422 --clip-line --zmin 12 --zmax 20
```

The boundary relation must be in the data (`boundary=administrative`); with `--bbox` it is added to the extract complete. Without `--bbox` the bbox is taken from the relation: the import extract, the tile extent and an image export cover the boundary plus the fade. The clip is stored in the database (table `render_clip`), so later `--render-only` runs, image exports and tile updates use it too; `--no-clip` renders without it. Without `--clip-relation` nothing changes. Tiles outside the boundary are not written, so a web map should use the tile background colour (`#ededed`) as its own background.

### Interactive preview

The preview server shows the rendered tiles on a map and can also start new runs from there:

```bash
./render/preview_server.py
# then open http://127.0.0.1:8000/preview.html
```

In the browser you can:

- **View the map:** Browse the tiles in `render/tiles`, optionally with the regular OSM map underneath.
- **Start a run:** Draw a bounding box on the map, pick a local PBF from `data/osm` or a Geofabrik region, set the options (zoom range, `--render-only`, `--resume`, …) and start `run.sh`. The log is shown live.
- **Image export:** Render the bounding box as one image file instead of tiles (see below).
- **Presets:** Save the current bounding box, data source, zoom range and image settings as a preset.
- **Boundary clip:** `--clip-relation` / `--clip-fade` in the run form and in presets; `--clip-line` as a checkbox. The clip relation of the form (and, with *Areas* on in the tile update panel, the one of the selected update area) is shown as a dash-dot outline, taken from the local PBF of the data source or else from the OSM API.
- **Tile updates:** Define update areas (bounding box, data source, zoom range, optional boundary clip) and start an update for them. Only tiles whose pixels changed are rendered again and uploaded to the tile server; the run history shows the updated tiles on the map (see [Incremental tile updates](#incremental-tile-updates)).

To only view tiles without the run controls, a plain web server is enough: `cd render && python3 -m http.server 8000`, then open http://127.0.0.1:8000/preview.html.

### Viewers and scene comparison

There are four viewers (the QGIS preview above, the design-research viewer, the MapLibre vector app with its QGIS · Rust · Vector compare, and the static galleries). [docs/VIEWERS.md](docs/VIEWERS.md) says which one to use. To compare scenes between styles, see [Szenen vergleichen / Comparing scenes](docs/design-research/README.md#szenen-vergleichen--comparing-scenes).

### Image export (print)

Instead of tiles, a map extent can also be rendered as one image file, e.g. for printing. There are two ways:

- **Interactively in the [preview](#interactive-preview):** Set *Output* to *Image export*, pick a paper format, move the frame on the map and start the export.
- **On the command line:** `run.sh --image WxH` renders the bounding box as one image of W×H pixels:

```bash
./run.sh --render-only --bbox 13.42,52.47,13.45,52.49 --image 7016x4961 --image-dpi 300
```

Options:

- **Resolution:** `--image-dpi` (default: 300). Labels and lines come out at their size on paper; the image looks like the map at the same scale, only sharper.
- **Extent:** The bounding box is widened to the aspect ratio of the image if needed.
- **Output:** PNG in `render/exports` by default; `--format` (`png`, `tif`, `jpg`, `webp`), `--out` and `--image-name` change this.

### Incremental tile updates

`update/update.py` keeps a published tile set up to date: it processes a fresh extract and renders and uploads only the tiles that changed since the last run.

- **Areas:** `update/areas.json`, easiest to edit in the [preview](#interactive-preview).
- **Tile server:** FTP access in `update/.env` (see `update/.env.example`).
- **Rendering and upload:** Only tiles near a change are rendered, in small blocks instead of whole metatiles. Tiles that are unchanged on the server are not uploaded again; a full rebuild (`--rebuild`) uploads while it is still rendering.
- **Boundary clip:** `"clip": {"relation": 62422, "fade_m": 250, "line": true}` in an area limits it to that boundary (see [Limit to a boundary](#limit-to-a-boundary-optional)); set its `bbox` to the boundary plus the fade. `"line": true` draws the boundary as a dash-dot line (`--clip-line`). Changing the clip needs `--rebuild`.

```bash
update/update.py --area berlin
```

### Rendering + CRS

- **Keep EPSG:3857 (Web Mercator).** The whole pipeline uses it: import, database, QGIS project and tiles. If you change `--crs`, you also have to change the CRS of the QGIS project and all of its layers.
- **Scale factor:** In Web Mercator, one metre on the ground covers more map units the further you are from the equator. The pipeline corrects this automatically with the factor 1 / cos(latitude) of the extent; the QGIS project uses the same factor as the project variable `@mercator_scale`.
- **Opening the project in QGIS:** Allow Python macros when opening the project (or under *Settings → Options → General*), so that `@mercator_scale` is set from the map centre. Without macros, set the project variable `mercator_scale` by hand (e.g. Berlin ≈ 1.64).

## Further information about the map (in German)

- Beitrag in den *Kartographischen Nachrichten* / Info und Praxis 3/2022: „Die Neuköllner Straßenraumkarte – Ein detaillierter Plan des öffentlichen Raumes auf Basis freier OpenStreetMap-Geodaten“ (ab Seite 5 / A-10) — [PDF](https://static-content.springer.com/esm/art%3A10.1007%2Fs42489-022-00119-1/MediaObjects/42489_2022_119_MOESM1_ESM.pdf)
- Lightning Talk auf der FOSSGIS-Konferenz 2022 (5 Minuten): „Die Neuköllner Straßenraumkarte – ein hochaufgelöster OSM-Mikro-Mapping-Kartenstil“ — [Recording](https://media.ccc.de/v/fossgis2022-14180-die-neukllner-straenraumkarte-ein-hochaufgelster-osm-mikro-mapping-kartenstil)

