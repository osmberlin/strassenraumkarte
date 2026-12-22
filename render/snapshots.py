#!/usr/bin/env python3
"""
Render fixed map snapshots (example images) defined in a JSON file.

Each snapshot is a centre point, a zoom level and an image size in pixels.
At zoom z one image pixel is one Web Mercator tile pixel at z, so a snapshot
looks exactly like the preview map at that zoom (1:1, no resampling).

Sources:
  tiles  Stitch the image from an XYZ tile directory (default; fast). Works
         only for integer zoom levels: snapshots with a fractional zoom are
         skipped with a note and need --source qgis.
  qgis   Render straight from the QGIS project and the database. Needs no
         tiles, so style changes show up without a tile run, and works at any
         zoom. The extent is rendered with a margin (--margin) and cropped, so
         labels and symbols at the image edge are placed like in a tile render.

Usage (from repository root):
  ./render/snapshots.py                       # all snapshots from render/tiles
  ./render/snapshots.py --only example02      # one snapshot
  ./render/snapshots.py --source qgis         # QGIS render (current style, any zoom)
  ./render/snapshots.py --list                # print snapshot geometry

Config (default render/snapshots.json). "out_dir" is relative to the config
file; image file names are relative to out_dir:
  {
    "out_dir": "../docs/examples",
    "defaults": {"width": 1108, "height": 878, "quality": 90, "dpi": 300},
    "snapshots": [
      {"id": "example01", "file": "example01.jpg",
       "center": [52.4776, 13.4378], "zoom": 17, "title": "…"}
    ]
  }
A snapshot may override width, height, quality and dpi.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "render" / "snapshots.json"
DEFAULT_TILES = REPO_ROOT / "render" / "tiles"
DEFAULT_PROJECT = REPO_ROOT / "style" / "strassenraumkarte.qgz"

ORIGIN_SHIFT = 20037508.342789244
TILE_PX = 256
DEFAULTS = {"width": 1108, "height": 878, "quality": 90, "dpi": 300}
IMAGE_FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}


class SkipSnapshot(Exception):
    """This snapshot cannot be made with the chosen source; not an error."""


def log(level: str, msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  [{level}] {msg}", flush=True)


# --- geometry ---------------------------------------------------------------


def lonlat_to_3857(lon: float, lat: float) -> tuple[float, float]:
    lat = max(min(lat, 85.05112878), -85.05112878)
    x = lon * ORIGIN_SHIFT / 180.0
    y = math.log(math.tan((90.0 + lat) * math.pi / 360.0)) * ORIGIN_SHIFT / math.pi
    return x, y


def m3857_to_lonlat(x: float, y: float) -> tuple[float, float]:
    lon = x / ORIGIN_SHIFT * 180.0
    lat = math.degrees(2 * math.atan(math.exp(y / ORIGIN_SHIFT * math.pi)) - math.pi / 2)
    return lon, lat


def resolution(zoom: float) -> float:
    """Metres (EPSG:3857) per pixel at a (possibly fractional) zoom."""
    return 2 * ORIGIN_SHIFT / (TILE_PX * 2**zoom)


def load_config(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        cfg = json.load(fh)
    cfg.setdefault("defaults", {})
    cfg.setdefault("snapshots", [])
    return cfg


def resolve_snapshot(snap: dict, defaults: dict) -> dict:
    """Snapshot with defaults applied and its 3857 / WGS84 extent."""
    s = {**DEFAULTS, **defaults, **snap}
    lat, lon = (float(v) for v in s["center"])
    zoom = float(s["zoom"])
    w, h = int(s["width"]), int(s["height"])
    if w < 1 or h < 1:
        raise ValueError(f"{s.get('id')}: width/height must be >= 1")
    cx, cy = lonlat_to_3857(lon, lat)
    res = resolution(zoom)
    x0, x1 = cx - w / 2 * res, cx + w / 2 * res
    y0, y1 = cy - h / 2 * res, cy + h / 2 * res
    west, south = m3857_to_lonlat(x0, y0)
    east, north = m3857_to_lonlat(x1, y1)
    s.update(
        lat=lat,
        lon=lon,
        zoom=zoom,
        width=w,
        height=h,
        extent_3857=(x0, y0, x1, y1),
        bbox=(west, south, east, north),
    )
    return s


def output_path(s: dict, out_dir: Path) -> Path:
    name = s.get("file") or f"{s['id']}.jpg"
    path = (out_dir / name).resolve()
    if path.suffix.lower() not in IMAGE_FORMATS:
        raise ValueError(f"{s['id']}: unsupported image type {path.suffix!r}")
    return path


def save_image(img, path: Path, s: dict) -> None:
    """Save a PIL image like the existing examples (progressive JPEG, 300 dpi)."""
    fmt = IMAGE_FORMATS[path.suffix.lower()]
    path.parent.mkdir(parents=True, exist_ok=True)
    dpi = int(s.get("dpi") or DEFAULTS["dpi"])
    kwargs: dict = {"dpi": (dpi, dpi)}
    if fmt == "JPEG":
        img = img.convert("RGB")
        kwargs.update(quality=int(s["quality"]), progressive=True, optimize=True)
    elif fmt == "WEBP":
        kwargs.update(quality=int(s["quality"]))
    tmp = path.with_name(f".{path.name}.tmp{os.getpid()}")
    img.save(tmp, fmt, **kwargs)
    os.replace(tmp, path)


# --- source: tiles ----------------------------------------------------------


def detect_tile_ext(tiles: Path, z: int) -> str:
    zdir = tiles / str(z)
    if zdir.is_dir():
        for xdir in zdir.iterdir():
            if xdir.is_dir():
                for f in xdir.iterdir():
                    if f.suffix.lower() in (".webp", ".png", ".jpg"):
                        return f.suffix.lower()
    return ".webp"


def stitch_from_tiles(s: dict, tiles: Path, background: str):
    from PIL import Image  # noqa: PLC0415

    z = s["zoom"]
    if z != int(z):
        raise SkipSnapshot(
            f"zoom {z:g} is not an integer, so it cannot be made from tiles; "
            "skipped (render it with source QGIS: --source qgis)"
        )
    z = int(z)
    ext = detect_tile_ext(tiles, z)
    x0, y0, x1, y1 = s["extent_3857"]
    res = resolution(z)
    # Global pixel coordinates of the image's top-left corner at zoom z.
    px0 = (x0 + ORIGIN_SHIFT) / res
    py0 = (ORIGIN_SHIFT - y1) / res
    left, top = math.floor(px0 + 0.5), math.floor(py0 + 0.5)
    w, h = s["width"], s["height"]
    tx0, ty0 = left // TILE_PX, top // TILE_PX
    tx1, ty1 = (left + w - 1) // TILE_PX, (top + h - 1) // TILE_PX
    canvas = Image.new("RGB", ((tx1 - tx0 + 1) * TILE_PX, (ty1 - ty0 + 1) * TILE_PX), background)
    missing = 0
    for tx in range(tx0, tx1 + 1):
        for ty in range(ty0, ty1 + 1):
            f = tiles / str(z) / str(tx) / f"{ty}{ext}"
            if not f.is_file():
                missing += 1
                continue
            with Image.open(f) as tile:
                canvas.paste(tile.convert("RGB"), ((tx - tx0) * TILE_PX, (ty - ty0) * TILE_PX))
    if missing:
        log("WARN", f"{s['id']}: {missing} tile(s) missing in {tiles}/{z}")
    ox, oy = left - tx0 * TILE_PX, top - ty0 * TILE_PX
    return canvas.crop((ox, oy, ox + w, oy + h))


# --- source: qgis -----------------------------------------------------------


class QgisRenderer:
    def __init__(self, project: Path, snaps: list[dict], dpi: int, background: str, layer_group: int):
        # Same connection defaults as data/db_config.sh (used by render_tiles.sh).
        os.environ.setdefault("PGPASSFILE", os.path.expanduser("~/.pgpass"))
        os.environ.setdefault("PGUSER", os.environ.get("DB_USER", "postgres"))
        import xyz_tiles  # noqa: PLC0415 — loads PyQGIS

        self.xt = xyz_tiles
        _, bg = xyz_tiles.parse_background_color(background)
        west = min(s["bbox"][0] for s in snaps)
        south = min(s["bbox"][1] for s in snaps)
        east = max(s["bbox"][2] for s in snaps)
        north = max(s["bbox"][3] for s in snaps)
        self.ctx = xyz_tiles.init_render_context(
            str(project), west, south, east, north, dpi, bg, log_info=True
        )
        self.layer_group = layer_group

    def render(self, s: dict, margin: int):
        from PIL import Image  # noqa: PLC0415
        from qgis.core import QgsRectangle  # noqa: PLC0415
        from qgis.PyQt.QtCore import QBuffer, QByteArray, QIODevice, QSize  # noqa: PLC0415
        from qgis.PyQt.QtGui import QColor, QImage, QPainter  # noqa: PLC0415

        xt, ctx = self.xt, self.ctx
        # Ground-metre symbol sizes follow the snapshot's own latitude.
        project = xt.QgsProject.instance()
        xt.QgsExpressionContextUtils.setProjectVariable(
            project, "mercator_scale", xt.mercator_scale_from_lat(s["lat"])
        )
        ctx.base_settings.setExpressionContext(project.createExpressionContext())
        x0, y0, x1, y1 = s["extent_3857"]
        res = resolution(s["zoom"])
        pad = margin * res
        extent = QgsRectangle(x0 - pad, y0 - pad, x1 + pad, y1 + pad)
        w, h = s["width"] + 2 * margin, s["height"] + 2 * margin
        size = QSize(w, h)
        image = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
        if image.isNull():
            raise RuntimeError(f"{s['id']}: cannot allocate {w}×{h} px render buffer")
        image.fill(ctx.background)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        transparent = QColor(0, 0, 0, 0)
        try:
            passes = xt.render_passes(ctx.layers, self.layer_group, True)
            for i, (pass_layers, pass_labels, labels_only) in enumerate(passes):
                settings = xt._pass_settings(
                    ctx.base_settings,
                    pass_layers,
                    extent,
                    size,
                    ctx.crs_3857,
                    ctx.background if i == 0 else transparent,
                    draw_labels=pass_labels,
                    labels_only=labels_only,
                )
                job = xt.QgsMapRendererCustomPainterJob(settings, painter)
                job.start()
                job.waitForFinished()
                del job
        finally:
            painter.end()
        cropped = image.copy(margin, margin, s["width"], s["height"])
        opaque = QImage(cropped.size(), QImage.Format.Format_RGB888)
        opaque.fill(ctx.background.rgb())
        p = QPainter(opaque)
        p.drawImage(0, 0, cropped)
        p.end()
        data = QByteArray()
        buf = QBuffer(data)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        opaque.save(buf, "PNG")
        buf.close()
        return Image.open(io.BytesIO(bytes(data))).convert("RGB")

    def close(self) -> None:
        try:
            self.ctx.app.exitQgis()
        except Exception:  # noqa: BLE001
            pass


# --- main -------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="Snapshot definitions (JSON)")
    ap.add_argument("--only", nargs="+", metavar="ID", help="Render only these snapshot ids")
    ap.add_argument("--source", choices=("tiles", "qgis"), default="tiles")
    ap.add_argument("--tiles", type=Path, default=DEFAULT_TILES, help="XYZ tile directory (--source tiles)")
    ap.add_argument("--project", type=Path, default=DEFAULT_PROJECT, help="QGIS project (--source qgis)")
    ap.add_argument("--out", type=Path, help="Output directory (default: out_dir from the config)")
    ap.add_argument("--margin", type=int, default=256, help="Extra pixels rendered around each image, then cropped (qgis)")
    ap.add_argument("--dpi", type=int, default=96, help="QGIS render DPI (as for tiles; not the file's dpi tag)")
    ap.add_argument("--background", default="#ededed")
    ap.add_argument("--layer-group", type=int, default=20, help="Layers per QGIS render pass (as xyz_tiles.py)")
    ap.add_argument("--list", action="store_true", help="Print snapshot geometry and exit")
    args = ap.parse_args(argv)

    config = args.config.resolve()
    cfg = load_config(config)
    out_dir = (args.out or config.parent / cfg.get("out_dir", ".")).resolve()
    snaps = [resolve_snapshot(s, cfg["defaults"]) for s in cfg["snapshots"]]
    if args.only:
        wanted = set(args.only)
        unknown = wanted - {s["id"] for s in snaps}
        if unknown:
            log("ERROR", f"Unknown snapshot id(s): {', '.join(sorted(unknown))}")
            return 2
        snaps = [s for s in snaps if s["id"] in wanted]
    if not snaps:
        log("ERROR", f"No snapshots defined in {config}")
        return 2

    if args.list:
        for s in snaps:
            print(
                f"{s['id']}: z{s['zoom']:g} {s['width']}×{s['height']} "
                f"center {s['lat']:.6f},{s['lon']:.6f} "
                f"bbox {','.join(f'{v:.6f}' for v in s['bbox'])} → {output_path(s, out_dir)}"
            )
        return 0

    log("INFO", f"{len(snaps)} snapshot(s), source {args.source}, output {out_dir}")
    renderer = None
    failed = 0
    skipped = 0
    try:
        if args.source == "qgis":
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            renderer = QgisRenderer(args.project.resolve(), snaps, args.dpi, args.background, args.layer_group)
        for i, s in enumerate(snaps, 1):
            t0 = time.time()
            try:
                path = output_path(s, out_dir)
                if renderer is not None:
                    img = renderer.render(s, max(0, args.margin))
                else:
                    img = stitch_from_tiles(s, args.tiles.resolve(), args.background)
                save_image(img, path, s)
            except SkipSnapshot as exc:
                skipped += 1
                log("WARN", f"[{i}/{len(snaps)}] {s['id']}: {exc}")
                continue
            except Exception as exc:  # noqa: BLE001 — report and continue with the rest
                failed += 1
                log("ERROR", f"[{i}/{len(snaps)}] {s['id']}: {exc}")
                continue
            log(
                "INFO",
                f"[{i}/{len(snaps)}] {s['id']}: z{s['zoom']:g} {s['width']}×{s['height']} "
                f"→ {path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path} "
                f"({time.time() - t0:.1f} s)",
            )
    finally:
        if renderer is not None:
            renderer.close()
    if skipped:
        log("WARN", f"{skipped} of {len(snaps)} snapshot(s) skipped (fractional zoom; use source QGIS)")
    if failed:
        log("ERROR", f"{failed} of {len(snaps)} snapshot(s) failed")
        return 1
    log("INFO", "Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
