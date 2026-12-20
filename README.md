# Straßenraumkarte (Street Space Map)

The *Straßenraumkarte* is a map style with a particular focus on the spatial organisation of urban and street space — especially carriageways and objects in the public realm, as well as urban land use. It was developed as a basemap for OpenStreetMap projects in Berlin-Neukölln, but can now be generated for other places as well.

The appeal of the style, which is aesthetically inspired by architectural plans, lies in its detailed depiction of urban environments. It emphasises carriageway surfaces, street furniture, buildings, land-use detail, and parked cars in the street space. Where these features are to be shown for a place, they often first need to be mapped in OpenStreetMap — which can be a labour-intensive process.

Technically, the style combines a QGIS project (with the layer styling) and an involved data pipeline based on osm2pgsql and SQL post-processing that prepares geometries and attributes for rendering.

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
| **PostGIS**                         | Spatial types/functions used by import and SQL processing                      |
| **osm2pgsql**                       | OSM import into PostGIS                                                        |
| **osmium-tool** (`osmium`)          | Optional bbox extracts from a PBF                                              |
| **QGIS** (PyQGIS / Python bindings) | Render XYZ tiles from `style/strassenraumkarte.qgz` via a custom metatile loop |
| **curl**                            | Downloads (Geofabrik extracts, TILDA parking data)                             |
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
3. **Create the database and enable PostGIS** (if missing):
   ```bash
   ./run.sh --setup-db
   ```
4. **Verify** tools and database:
   ```bash
   ./run.sh --check
   ```
5. **QGIS project:** `style/strassenraumkarte.qgz` must point at the same host/port/database and use EPSG:3857 (same as `CRS` / `--crs`, unless you intentionally diverge — see [Rendering + CRS](#rendering--crs)). Its datasources connect as user `postgres` without a stored password; the password comes from `~/.pgpass`. With the `.pgpass` line above, QGIS opens the project without asking for credentials. Rendering uses `DB_USER` from `data/db_config.sh` instead of the project's user.

## Tile rendering

`run.sh` renders the map as XYZ tiles directly from the QGIS project, by default as WebP for zoom levels 15–20.

- **Parallel and memory-aware:** Several metatiles are rendered at the same time. By default (`--jobs dynamic`), the number of parallel workers follows the free RAM, so a render does not freeze the machine. To limit the load yourself, set a fixed number, e.g. `--jobs 2`.
- **Interrupt and continue:** A render can be stopped at any time (Ctrl+C or **Stop** in the [preview](#interactive-preview)). The log then ends with a ready-to-use command to continue it; `--resume` skips tiles that already exist.
- **Seamless tiles:** Tiles are rendered in blocks (metatiles) with a margin, so labels and symbols continue across tile edges.

How long a render takes depends on the extent and the zoom range. Measured on a machine with 32 GB RAM and an Intel i7-7700HQ (8 threads):

| Extent                                                     | Zoom  | Duration                                   |
| ---------------------------------------------------------- | ----- | ------------------------------------------ |
| A few streets or a neighbourhood                           | 15–20 | a few minutes                              |
| A metropolitan district or a medium-sized city (ca. 20 km²) | 15–20 | ca. 30 minutes                             |
| A major city (e.g. Berlin city area, ca. 400 km²)          | 13–20 | ca. 6 hours, plus ~45 min data preparation |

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
| `--setup-db`        | Create the database and enable PostGIS if missing                             |
| `--check`           | Only check tools and database connection                                      |
| `--refresh`         | Drop and recreate the database schema before the import                       |
| `--skip-processing` | Import only, without SQL processing                                           |
| `--parking`         | TILDA region slug: download street parking from TILDA first (see [Street parking](#street-parking-optional)) |
| `--parking-table`   | TILDA export table for `--parking` (default: `parkings`)                      |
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

1. **TILDA Parkraum** — the dataset `parkings` ([docs](https://tilda-geo.de/docs/parkings?r=parkraum-berlin-euvm)) from [TILDA Parkraum Berlin](https://tilda-geo.de/regionen/parkraum-berlin-euvm), as `data/parking/street_parking.gpkg`. The export is access protected, so only people with access to the region can get it. Currently available for Berlin only. Two ways:
   - **Automatic:** pass `--parking parkraum-berlin-euvm` to `run.sh` (or `data/data_preparation.sh`). The export is then downloaded before the import, limited to `--bbox` if set, and replaces `data/parking/street_parking.gpkg`. If the download fails, the run aborts. This needs a TILDA API key:
     ```bash
     cp data/.env.example data/.env && chmod 600 data/.env   # then fill in TILDA_API_KEY
     ```
     `data/.env` is git-ignored; alternatively set `TILDA_API_KEY` in the environment. The key is passed to curl via stdin, so it does not show up in the process list or in the logs. For update areas, set `"parking": "<region slug>"` in `update/areas.json`.
   - **Manual:** export the dataset as GeoPackage on the TILDA region page and save it as `data/parking/street_parking.gpkg`.
2. [street_parking.py](https://github.com/SupaplexOSM/street_parking.py) — the predecessor script that generates parking lines from OSM; place the line output as `data/parking/street_parking_lines.geojson` or `data/parking/street_parking.geojson`.

Processing looks for these files in that order (GPKG first). If none exist, street-parking tables are dropped and the map is built without parked cars. Do **not** use the point export (`street_parking_points.geojson`); vehicle points are generated in SQL.

When present, these lines are snapped generically to carriageway edges during processing and turned into individual vehicles for rendering. Depending on mapping quality and possible processing errors, the result does not always match the real parking layout at a given place.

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
- **Tile updates:** Define update areas (bounding box, data source, zoom range) and start an update for them. Only tiles whose pixels changed are rendered again and uploaded to the tile server; the run history shows the updated tiles on the map (see [Incremental tile updates](#incremental-tile-updates)).

To only view tiles without the run controls, a plain web server is enough: `cd render && python3 -m http.server 8000`, then open http://127.0.0.1:8000/preview.html.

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

