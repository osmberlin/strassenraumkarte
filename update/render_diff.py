#!/usr/bin/env python3
"""
Find rendering-relevant changes between two processed database states.

The update pipeline compares the processed render tables (the tables the QGIS
project reads), not the raw OSM data. Derived features (lanes, road markings,
parked cars, shadows, labels) depend on neighbouring objects, so only the
processed output tells what the map really shows.

A snapshot copies every render table into the schema `srk_update` without any
PostGIS type (geometry as EWKB bytea, attributes as jsonb), so it survives
`data_preparation.sh --refresh` (DROP SCHEMA public CASCADE).

Each area has two snapshot slots:
  current  the database state the published tiles were rendered from
  new      the freshly processed state

`diff` compares `new` with `current`. A row counts as unchanged when its
normalised geometry (ST_Normalize + snapped to --grid) and the attributes the
QGIS style uses (rounded numbers) are identical. The processing is not fully
deterministic, so a row with the same attributes and a counterpart within
--tolerance (Hausdorff distance) also counts as unchanged. The remaining rows
only in `current` or only in `new` are changes; their bounding boxes are
written as GeoJSON (EPSG:3857).
After the changed tiles have been rendered, `promote` makes `new` the
`current` state.

Usage (from repository root):
  update/render_diff.py columns                       # style columns per render table
  update/render_diff.py snapshot --area berlin --slot new [--osm-timestamp TS]
  update/render_diff.py diff --area berlin --out changes.geojson
  update/render_diff.py promote --area berlin
  update/render_diff.py info                          # stored snapshots
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import psycopg2

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PROJECT = REPO_ROOT / "style" / "strassenraumkarte.qgz"
SCHEMA = "srk_update"

# Defaults match data/db_config.sh (override via env)
DB_NAME = os.environ.get("DB_NAME", "strassenraumkarte")
DB_USER = os.environ.get("DB_USER", "postgres")
DB_HOST = os.environ.get("DB_HOST", "localhost")
DB_PORT = os.environ.get("DB_PORT", "5433")

# Columns that never take part in the comparison: tid is a row number that
# render_prepare.sql assigns in physical row order, so it shifts whenever rows
# are added or removed elsewhere in the table.
IGNORED_COLUMNS = {"tid"}

# Sections of a QGIS layer that decide what is drawn: symbology and rules,
# labels, diagrams, virtual fields (expressionfields) and older label settings
# (customproperties). Everything else (attribute forms, aliases, split
# policies, alternative styles in map-layer-style-manager, ...) lists every
# field of the table whether the style uses it or not. The layer filter
# (datasource sql=...) is added separately.
RENDER_SECTIONS = {
    "renderer-v2",
    "labeling",
    "DiagramLayerSettings",
    "SingleCategoryDiagramRenderer",
    "expressionfields",
    "customproperties",
}

DEFAULT_GRID = 0.01  # map units (EPSG:3857 metres) for snapping geometries
DEFAULT_DECIMALS = 3  # rounding of numeric attributes
# Hausdorff tolerance in map units: 0.1 is about 0.7 px at z20 (EPSG:3857)
DEFAULT_TOLERANCE = 0.1


def log(level: str, msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  [{level}] {msg}", flush=True)


def connect():
    if "PGPASSFILE" not in os.environ and Path("~/.pgpass").expanduser().is_file():
        os.environ["PGPASSFILE"] = str(Path("~/.pgpass").expanduser())
    conn = psycopg2.connect(dbname=DB_NAME, user=DB_USER, host=DB_HOST, port=DB_PORT)
    conn.autocommit = True
    return conn


# --------------------------------------------------------------------------
# QGIS project: which tables and columns does the style use?
# --------------------------------------------------------------------------


def read_project_xml(project: Path) -> ET.Element:
    if project.suffix == ".qgz":
        with zipfile.ZipFile(project) as zf:
            name = next(n for n in zf.namelist() if n.endswith(".qgs"))
            return ET.fromstring(zf.read(name))
    return ET.parse(project).getroot()


def _style_text(elem: ET.Element, out: list[str]) -> None:
    """Attribute values and text of an element and everything below it."""
    out.extend(elem.attrib.values())
    if elem.text:
        out.append(elem.text)
    for child in elem:
        _style_text(child, out)


def style_layers(project: Path) -> dict[str, list[str]]:
    """Render table → style texts (one per QGIS layer reading that table).

    Also returns layer filters (datasource sql=...), since a filter column
    decides whether a row is drawn at all.
    """
    root = read_project_xml(project)
    layers: dict[str, list[str]] = {}
    for ml in root.iter("maplayer"):
        ds = ml.findtext("datasource") or ""
        m = re.search(r'table="public"\."(\w+)"', ds)
        if not m:
            continue
        parts: list[str] = []
        for section in ml:
            if section.tag in RENDER_SECTIONS:
                _style_text(section, parts)
        sql = re.search(r"\bsql=(.*)$", ds, re.S)
        if sql:
            parts.append(sql.group(1))
        layers.setdefault(m.group(1), []).append("\n".join(parts))
    return layers


def table_columns(cur, table: str) -> tuple[list[str], str | None]:
    """All columns of a public table and its geometry column."""
    cur.execute(
        """
        SELECT a.attname, t.typname
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
        JOIN pg_type t ON t.oid = a.atttypid
        WHERE c.relname = %s AND c.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY a.attnum
        """,
        (table,),
    )
    rows = cur.fetchall()
    cols = [r[0] for r in rows]
    geoms = [r[0] for r in rows if r[1] == "geometry"]
    geom = "geom" if "geom" in geoms else (geoms[0] if geoms else None)
    return cols, geom


def used_columns(texts: list[str], columns: list[str], geom: str | None) -> list[str]:
    """Columns that appear as an identifier anywhere in the layer styles.

    Deliberately generous: a column that is mentioned anywhere counts as used,
    so a style change never hides a real change.
    """
    blob = "\n".join(texts).replace("&quot;", '"')
    used = []
    for col in columns:
        if col == geom or col in IGNORED_COLUMNS:
            continue
        if re.search(r"(?<![\w.@$])" + re.escape(col) + r"(?![\w])", blob):
            used.append(col)
    return used


def style_columns(cur, project: Path) -> dict[str, dict]:
    result = {}
    for table, texts in sorted(style_layers(project).items()):
        cols, geom = table_columns(cur, table)
        if not cols:
            result[table] = {"exists": False, "geom": None, "columns": []}
            continue
        result[table] = {
            "exists": True,
            "geom": geom,
            "columns": used_columns(texts, cols, geom),
            "all_columns": cols,
        }
    return result


# --------------------------------------------------------------------------
# Snapshot storage (schema srk_update, no PostGIS types)
# --------------------------------------------------------------------------

SCHEMA_SQL = f"""
CREATE SCHEMA IF NOT EXISTS {SCHEMA};
CREATE TABLE IF NOT EXISTS {SCHEMA}.snapshot (
    area  text   NOT NULL,
    slot  text   NOT NULL CHECK (slot IN ('current', 'new')),
    tbl   text   NOT NULL,
    geom  bytea,                 -- EWKB, project CRS
    minx  float8, miny float8, maxx float8, maxy float8,
    attrs jsonb  NOT NULL        -- every column except geometry and tid
);
CREATE INDEX IF NOT EXISTS snapshot_area_slot_tbl ON {SCHEMA}.snapshot (area, slot, tbl);
CREATE TABLE IF NOT EXISTS {SCHEMA}.snapshot_meta (
    area          text NOT NULL,
    slot          text NOT NULL,
    created       timestamptz NOT NULL DEFAULT now(),
    osm_timestamp text,
    git_commit    text,
    tables        jsonb NOT NULL,   -- table → row count
    PRIMARY KEY (area, slot)
);

-- Attributes in comparable form: only the given keys, numbers rounded.
-- jsonb prints keys in a fixed order, so equal attributes give equal text.
-- A negative osm_id is a synthetic row number from the processing (generated
-- forest trees, generic roof lines, ...), not an OSM object: it shifts between
-- runs and is left out.
CREATE OR REPLACE FUNCTION {SCHEMA}.norm_attrs(attrs jsonb, cols text[], decimals int)
RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT coalesce(jsonb_object_agg(
           e.key,
           CASE WHEN jsonb_typeof(e.value) = 'number'
                THEN to_jsonb(round((e.value #>> '{{}}')::numeric, decimals))
                ELSE e.value END)::text, '')
  FROM jsonb_each(attrs) e
  WHERE e.key = ANY (cols)
    AND NOT (e.key = 'osm_id' AND jsonb_typeof(e.value) = 'number' AND (e.value #>> '{{}}')::numeric < 0)
$$;
"""


def ensure_schema(cur) -> None:
    cur.execute(SCHEMA_SQL)


def git_commit() -> str | None:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(REPO_ROOT), "describe", "--always", "--dirty"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
        return out.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def osm_timestamp_from_db(cur) -> str | None:
    """Replication timestamp of the imported file, as stored by osm2pgsql."""
    try:
        cur.execute(
            "SELECT value FROM public.osm2pgsql_properties "
            "WHERE property IN ('replication_timestamp', 'current_timestamp') "
            "ORDER BY property DESC LIMIT 1"
        )
        row = cur.fetchone()
        return row[0] if row else None
    except psycopg2.Error:
        return None


def cmd_snapshot(args) -> int:
    conn = connect()
    cur = conn.cursor()
    ensure_schema(cur)
    tables = style_columns(cur, args.project)
    ts = args.osm_timestamp or osm_timestamp_from_db(cur)

    cur.execute("BEGIN")
    cur.execute(f"DELETE FROM {SCHEMA}.snapshot WHERE area = %s AND slot = %s", (args.area, args.slot))
    counts = {}
    for table, info in tables.items():
        if not info["exists"]:
            log("WARN", f"{table}: table missing, stored as empty")
            counts[table] = 0
            continue
        geom = info["geom"]
        t0 = time.time()
        geom_sql = (
            f"ST_AsEWKB(t.{geom}), ST_XMin(t.{geom}), ST_YMin(t.{geom}), ST_XMax(t.{geom}), ST_YMax(t.{geom})"
            if geom
            else "NULL, NULL, NULL, NULL, NULL"
        )
        # attrs from a row without the dropped columns, not to_jsonb(t) - geom:
        # PostGIS casts geometry to jsonb via ST_AsGeoJSON, which would be
        # computed for every row only to be thrown away.
        drop = {c for c in (geom, *IGNORED_COLUMNS) if c}
        keep_sql = ", ".join(
            't."' + c.replace('"', '""') + '"' for c in info["all_columns"] if c not in drop
        )
        # The lateral alias must not collide with a column name of the table
        # (e.g. water_body_depth has a column "a"), or to_jsonb() is ambiguous.
        alias = "snap_row"
        while alias in info["all_columns"]:
            alias = "_" + alias
        cur.execute(
            f"""
            INSERT INTO {SCHEMA}.snapshot (area, slot, tbl, geom, minx, miny, maxx, maxy, attrs)
            SELECT %s, %s, %s, {geom_sql}, to_jsonb({alias})
            FROM public.{table} t
            CROSS JOIN LATERAL (SELECT {keep_sql}) {alias}
            """,
            (args.area, args.slot, table),
        )
        counts[table] = cur.rowcount
        log("INFO", f"{table}: {cur.rowcount} rows ({time.time() - t0:.1f} s)")
    cur.execute(
        f"""
        INSERT INTO {SCHEMA}.snapshot_meta (area, slot, osm_timestamp, git_commit, tables)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (area, slot) DO UPDATE
        SET created = now(), osm_timestamp = EXCLUDED.osm_timestamp,
            git_commit = EXCLUDED.git_commit, tables = EXCLUDED.tables
        """,
        (args.area, args.slot, ts, git_commit(), json.dumps(counts)),
    )
    cur.execute("COMMIT")
    cur.execute(f"ANALYZE {SCHEMA}.snapshot")
    log("INFO", f"Snapshot {args.area}/{args.slot}: {sum(counts.values())} rows, OSM timestamp {ts}")
    return 0


def cmd_promote(args) -> int:
    conn = connect()
    cur = conn.cursor()
    ensure_schema(cur)
    cur.execute(f"SELECT 1 FROM {SCHEMA}.snapshot_meta WHERE area = %s AND slot = 'new'", (args.area,))
    if not cur.fetchone():
        log("ERROR", f"No 'new' snapshot for area {args.area}")
        return 1
    cur.execute("BEGIN")
    cur.execute(f"DELETE FROM {SCHEMA}.snapshot WHERE area = %s AND slot = 'current'", (args.area,))
    cur.execute(f"DELETE FROM {SCHEMA}.snapshot_meta WHERE area = %s AND slot = 'current'", (args.area,))
    cur.execute(f"UPDATE {SCHEMA}.snapshot SET slot = 'current' WHERE area = %s AND slot = 'new'", (args.area,))
    cur.execute(f"UPDATE {SCHEMA}.snapshot_meta SET slot = 'current' WHERE area = %s AND slot = 'new'", (args.area,))
    cur.execute("COMMIT")
    cur.execute(f"VACUUM ANALYZE {SCHEMA}.snapshot")
    log("INFO", f"Area {args.area}: 'new' is now 'current'")
    return 0


def cmd_info(args) -> int:
    conn = connect()
    cur = conn.cursor()
    ensure_schema(cur)
    cur.execute(
        f"SELECT area, slot, created, osm_timestamp, git_commit, tables FROM {SCHEMA}.snapshot_meta ORDER BY area, slot"
    )
    for area, slot, created, ts, commit, tables in cur.fetchall():
        print(f"{area:12} {slot:8} created {created:%Y-%m-%d %H:%M}  OSM {ts}  code {commit}  rows {sum(tables.values())}")
    cur.execute(f"SELECT pg_size_pretty(pg_total_relation_size('{SCHEMA}.snapshot'))")
    print(f"storage: {cur.fetchone()[0]}")
    return 0


def cmd_columns(args) -> int:
    conn = connect()
    cur = conn.cursor()
    for table, info in style_columns(cur, args.project).items():
        if not info["exists"]:
            print(f"{table}: (missing in database)")
            continue
        _, _ = table_columns(cur, table)
        print(f"{table} [{info['geom']}]: {', '.join(info['columns'])}")
    return 0


# --------------------------------------------------------------------------
# Diff
# --------------------------------------------------------------------------


def cmd_diff(args) -> int:
    conn = connect()
    cur = conn.cursor()
    ensure_schema(cur)
    for slot in ("current", "new"):
        cur.execute(f"SELECT 1 FROM {SCHEMA}.snapshot_meta WHERE area = %s AND slot = %s", (args.area, slot))
        if not cur.fetchone():
            log("ERROR", f"No '{slot}' snapshot for area {args.area}")
            return 1

    # Columns come from the current style. A column the style uses that one
    # snapshot lacks (new column in the pipeline) simply compares as missing.
    tables = style_columns(cur, args.project)
    cur.execute(
        f"SELECT DISTINCT tbl FROM {SCHEMA}.snapshot WHERE area = %s",
        (args.area,),
    )
    stored = {r[0] for r in cur.fetchall()}

    features = []
    if args.keep_rows:
        cur.execute(
            f"CREATE TABLE IF NOT EXISTS {SCHEMA}.diff_rows (area text, tbl text, slot text, attrs jsonb, geom bytea)"
        )
        cur.execute(f"DELETE FROM {SCHEMA}.diff_rows WHERE area = %s", (args.area,))
    summary = {}
    t_all = time.time()
    # Region of a geometry-only change: what the old and new shape do not share.
    cur.execute(
        """
        CREATE OR REPLACE FUNCTION pg_temp.rd_changed(a geometry, b geometry)
        RETURNS geometry LANGUAGE plpgsql AS $$
        BEGIN
            RETURN ST_SymDifference(a, b);
        EXCEPTION WHEN OTHERS THEN
            BEGIN
                RETURN ST_SymDifference(ST_MakeValid(a), ST_MakeValid(b));
            EXCEPTION WHEN OTHERS THEN
                RETURN ST_Collect(a, b);
            END;
        END $$
        """
    )
    for table in sorted(stored | {t for t, i in tables.items() if i["exists"]}):
        cols = tables.get(table, {}).get("columns")
        if cols is None:
            # Table no longer in the style: changes there are invisible.
            continue
        t0 = time.time()
        params = {"grid": args.grid, "cols": cols, "dec": args.decimals, "area": args.area, "tbl": table, "tol": args.tolerance}
        # 1) Exact match: rows are matched as multisets by their hash; identical
        #    duplicates pair up by rank, the rest stays unmatched.
        cur.execute("DROP TABLE IF EXISTS _rd_unmatched")
        cur.execute(
            f"""
            CREATE TEMP TABLE _rd_unmatched AS
            WITH h AS (
                SELECT slot, geom, attrs, minx, miny, maxx, maxy,
                       md5({SCHEMA}.norm_attrs(attrs, %(cols)s, %(dec)s)) AS ahash,
                       md5(coalesce(encode(ST_AsEWKB(ST_Normalize(ST_SnapToGrid(ST_GeomFromEWKB(geom), %(grid)s))), 'hex'), '')
                           || '|' || {SCHEMA}.norm_attrs(attrs, %(cols)s, %(dec)s)) AS hash
                FROM {SCHEMA}.snapshot
                WHERE area = %(area)s AND tbl = %(tbl)s
            ),
            r AS (
                SELECT *, row_number() OVER (PARTITION BY slot, hash ORDER BY minx, miny, maxx, maxy) AS rn
                FROM h
            )
            SELECT row_number() OVER () AS id, a.slot, a.ahash, a.attrs,
                   ST_GeomFromEWKB(a.geom) AS geom, a.minx, a.miny, a.maxx, a.maxy
            FROM r a
            WHERE NOT EXISTS (
                SELECT 1 FROM r b
                WHERE b.slot <> a.slot AND b.hash = a.hash AND b.rn = a.rn
            )
            """,
            params,
        )
        # 2) Tolerant match: the processing is not fully deterministic (a few
        #    hundred areas/markings per run differ by centimetres). An unmatched
        #    row with the same attributes and a counterpart within --tolerance
        #    (Hausdorff distance, map units) counts as unchanged. Pairs are
        #    matched one to one, closest first.
        if args.tolerance > 0:
            cur.execute(
                """
                WITH pairs AS (
                    SELECT c.id AS cid, n.id AS nid, ST_HausdorffDistance(c.geom, n.geom) AS d
                    FROM _rd_unmatched c
                    JOIN _rd_unmatched n
                      ON n.slot = 'new' AND c.slot = 'current' AND n.ahash = c.ahash
                     AND n.minx <= c.maxx + %(tol)s AND n.maxx >= c.minx - %(tol)s
                     AND n.miny <= c.maxy + %(tol)s AND n.maxy >= c.miny - %(tol)s
                     AND c.geom IS NOT NULL AND n.geom IS NOT NULL
                ),
                best_c AS (
                    SELECT DISTINCT ON (cid) cid, nid, d FROM pairs WHERE d <= %(tol)s ORDER BY cid, d, nid
                ),
                best AS (
                    SELECT DISTINCT ON (nid) cid, nid FROM best_c ORDER BY nid, d, cid
                )
                DELETE FROM _rd_unmatched u
                USING best b
                WHERE u.id = b.cid OR u.id = b.nid
                """,
                params,
            )
        if args.keep_rows:
            cur.execute(
                f"""
                INSERT INTO {SCHEMA}.diff_rows (area, tbl, slot, attrs, geom)
                SELECT %(area)s, %(tbl)s, slot, attrs, ST_AsEWKB(geom) FROM _rd_unmatched
                """,
                params,
            )
        cur.execute("SELECT slot, count(*) FROM _rd_unmatched GROUP BY slot")
        counts = dict(cur.fetchall())
        removed, added = counts.get("current", 0), counts.get("new", 0)
        summary[table] = {"removed": removed, "added": added}
        if removed or added:
            log("INFO", f"{table}: {removed} removed, {added} added ({time.time() - t0:.1f} s)")
        # 3) Where exactly did it change? A row whose attributes stayed and whose
        #    shape overlaps its old shape only changed where the two shapes
        #    differ (a small edit of the dissolved water body must not mark all
        #    of Berlin). Everything else counts with its whole geometry. The
        #    regions are cut into pieces of at most 32 vertices, so a long or
        #    large region gives many small boxes instead of one huge box.
        cur.execute(
            """
            WITH cand AS (
                SELECT c.id AS cid, n.id AS nid,
                       (LEAST(c.maxx, n.maxx) - GREATEST(c.minx, n.minx))
                       * (LEAST(c.maxy, n.maxy) - GREATEST(c.miny, n.miny)) AS overlap
                FROM _rd_unmatched c
                JOIN _rd_unmatched n
                  ON c.slot = 'current' AND n.slot = 'new' AND c.ahash = n.ahash
                 AND n.minx <= c.maxx AND n.maxx >= c.minx AND n.miny <= c.maxy AND n.maxy >= c.miny
                 AND c.geom IS NOT NULL AND n.geom IS NOT NULL
            ),
            best_c AS (SELECT DISTINCT ON (cid) cid, nid, overlap FROM cand ORDER BY cid, overlap DESC, nid),
            pairs AS (SELECT DISTINCT ON (nid) cid, nid FROM best_c ORDER BY nid, overlap DESC, cid),
            regions AS (
                SELECT 'changed'::text AS change, pg_temp.rd_changed(c.geom, n.geom) AS geom
                FROM pairs p
                JOIN _rd_unmatched c ON c.id = p.cid
                JOIN _rd_unmatched n ON n.id = p.nid
                UNION ALL
                SELECT CASE u.slot WHEN 'current' THEN 'removed' ELSE 'added' END, u.geom
                FROM _rd_unmatched u
                WHERE u.geom IS NOT NULL
                  AND NOT EXISTS (SELECT 1 FROM pairs p WHERE p.cid = u.id OR p.nid = u.id)
            ),
            parts AS (
                SELECT r.change, d.geom
                FROM regions r
                CROSS JOIN LATERAL ST_Dump(r.geom) AS d
                WHERE r.geom IS NOT NULL AND NOT ST_IsEmpty(r.geom)
            )
            SELECT p.change, ST_XMin(s.geom), ST_YMin(s.geom), ST_XMax(s.geom), ST_YMax(s.geom)
            FROM parts p
            CROSS JOIN LATERAL ST_Subdivide(p.geom, 32) AS s(geom)
            """
        )
        for change, minx, miny, maxx, maxy in cur.fetchall():
            features.append(
                {
                    "type": "Feature",
                    "properties": {"table": table, "change": change},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[[minx, miny], [maxx, miny], [maxx, maxy], [minx, maxy], [minx, miny]]],
                    },
                }
            )

    total = sum(v["removed"] + v["added"] for v in summary.values())
    log("INFO", f"Diff {args.area}: {total} changed rows in {sum(1 for v in summary.values() if v['removed'] or v['added'])} tables ({time.time() - t_all:.0f} s)")
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        cur.execute(
            f"SELECT slot, osm_timestamp FROM {SCHEMA}.snapshot_meta WHERE area = %s",
            (args.area,),
        )
        stamps = dict(cur.fetchall())
        out.write_text(
            json.dumps(
                {
                    "type": "FeatureCollection",
                    "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::3857"}},
                    "properties": {
                        "area": args.area,
                        "osm_timestamp_current": stamps.get("current"),
                        "osm_timestamp_new": stamps.get("new"),
                        "grid": args.grid,
                        "decimals": args.decimals,
                        "tolerance": args.tolerance,
                        "summary": summary,
                    },
                    "features": features,
                }
            )
        )
        log("INFO", f"Wrote {len(features)} change boxes to {out}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--project", type=Path, default=DEFAULT_PROJECT, help="QGIS project (default: style/strassenraumkarte.qgz)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("columns", help="Show the style columns per render table")
    sub.add_parser("info", help="Show stored snapshots")

    s = sub.add_parser("snapshot", help="Copy the render tables into a snapshot slot")
    s.add_argument("--area", required=True)
    s.add_argument("--slot", choices=["current", "new"], default="new")
    s.add_argument("--osm-timestamp", help="Data timestamp (default: from osm2pgsql_properties)")

    d = sub.add_parser("diff", help="Compare snapshot 'new' with 'current'")
    d.add_argument("--area", required=True)
    d.add_argument("--out", help="GeoJSON with the bounding boxes of changed rows")
    d.add_argument("--keep-rows", action="store_true", help=f"Store the changed rows in {SCHEMA}.diff_rows (for inspection)")
    d.add_argument("--grid", type=float, default=DEFAULT_GRID, help=f"Geometry snap grid in map units (default: {DEFAULT_GRID})")
    d.add_argument("--decimals", type=int, default=DEFAULT_DECIMALS, help=f"Rounding of numeric attributes (default: {DEFAULT_DECIMALS})")
    d.add_argument(
        "--tolerance",
        type=float,
        default=DEFAULT_TOLERANCE,
        help=f"Max. Hausdorff distance (map units) for an unmatched row to still count as unchanged; 0 = exact only (default: {DEFAULT_TOLERANCE})",
    )

    pr = sub.add_parser("promote", help="Make snapshot 'new' the 'current' one")
    pr.add_argument("--area", required=True)

    args = p.parse_args(argv)
    return {
        "columns": cmd_columns,
        "info": cmd_info,
        "snapshot": cmd_snapshot,
        "diff": cmd_diff,
        "promote": cmd_promote,
    }[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
