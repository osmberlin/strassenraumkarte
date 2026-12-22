#!/usr/bin/env python3
"""
Render a map extent as one image file for print, straight from the QGIS
project and the database.

Print model: the image has a pixel size (--size) and a print resolution
(--dpi). QGIS renders at that DPI, so sizes in mm / pt (labels, most line
widths) come out at their physical size on paper, and map-unit sizes follow
the extent. The result looks like the preview map at the same map scale, only
with dpi/96 times as many pixels. The log states the scale and the matching
web-map zoom level.

The project has a few raster-texture fills sized in screen pixels (width 0 =
"original image size"). Pixels do not scale with DPI in QGIS, so these are
converted to mm at 96 dpi for the export (in memory only; the .qgz file is not
changed) and keep their on-screen size relative to the map.

Large images are rendered in parts (--chunk px) with an overlap margin that is
cropped again, like the gutter of tile metatiles, so labels and symbols at
part borders are placed as in one piece. Parts render in parallel (--jobs).

The bbox is widened around its centre to the aspect ratio of --size if needed.

Usage (from repository root; normally started by run.sh --image):
  ./render/export_image.py --bbox 13.42,52.47,13.45,52.49 --size 7016x4961 --dpi 300
"""

from __future__ import annotations

import argparse
import math
import multiprocessing as mp
import os
import re
import sys
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PROJECT = REPO_ROOT / "style" / "strassenraumkarte.qgz"
DEFAULT_OUT = REPO_ROOT / "render" / "exports"

ORIGIN_SHIFT = 20037508.342789244
TILE_PX = 256
SCREEN_DPI = 96.0
# Same overlap as one tile of metatile gutter at 96 dpi, scaled to the print DPI.
MARGIN_SCREEN_PX = 256

# --format value -> (PIL format, file suffix, max width/height or None)
IMAGE_FORMATS = {
    "png": ("PNG", ".png", None),
    "jpg": ("JPEG", ".jpg", 65500),
    "jpeg": ("JPEG", ".jpg", 65500),
    "tif": ("TIFF", ".tif", None),
    "tiff": ("TIFF", ".tif", None),
    "webp": ("WEBP", ".webp", 16383),
}
NAME_RE = re.compile(r"^[A-Za-z0-9ÄÖÜäöüß_.+-][A-Za-z0-9ÄÖÜäöüß _.+-]*$")


def log(level: str, msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  [{level}] {msg}", flush=True)


def format_duration(secs: float) -> str:
    secs = int(round(max(0.0, secs)))
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m}m {s:02d}s"
    if m:
        return f"{m}m {s:02d}s"
    return f"{s}s"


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


def parse_bbox(value: str) -> tuple[float, float, float, float]:
    parts = [float(p) for p in value.split(",")]
    if len(parts) != 4:
        raise ValueError("bbox needs xmin,ymin,xmax,ymax")
    xmin, ymin, xmax, ymax = parts
    if not (xmin < xmax and ymin < ymax):
        raise ValueError("bbox is empty or unordered")
    return xmin, ymin, xmax, ymax


def parse_size(value: str) -> tuple[int, int]:
    m = re.fullmatch(r"\s*(\d+)\s*[xX×]\s*(\d+)\s*", value)
    if not m:
        raise ValueError("size must be WIDTHxHEIGHT in pixels, e.g. 7016x4961")
    w, h = int(m.group(1)), int(m.group(2))
    if w < 1 or h < 1:
        raise ValueError("size must be at least 1x1")
    return w, h


def fit_extent(bbox, width: int, height: int):
    """3857 extent of the bbox, widened around its centre to width:height."""
    xmin, ymin, xmax, ymax = bbox
    x0, y0 = lonlat_to_3857(xmin, ymin)
    x1, y1 = lonlat_to_3857(xmax, ymax)
    ew, eh = x1 - x0, y1 - y0
    target = width / height
    if ew / eh > target:
        eh = ew / target
    else:
        ew = eh * target
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    return cx - ew / 2, cy - eh / 2, cx + ew / 2, cy + eh / 2


def plan_chunks(width: int, height: int, chunk: int) -> list[tuple[int, int, int, int]]:
    """(x, y, w, h) image-pixel rectangles covering the image, row by row."""
    out = []
    for y in range(0, height, chunk):
        for x in range(0, width, chunk):
            out.append((x, y, min(chunk, width - x), min(chunk, height - y)))
    return out


# --- worker -----------------------------------------------------------------

_w: dict = {}


def _symbol_layers(symbol):
    if symbol is None:
        return
    for i in range(symbol.symbolLayerCount()):
        sl = symbol.symbolLayer(i)
        if sl is None:
            continue
        yield sl
        sub = sl.subSymbol()
        if sub is not None:
            yield from _symbol_layers(sub)


def _fix_symbol(symbol, expr_context) -> int:
    """Convert pixel-sized raster-texture fills to mm at screen DPI."""
    from qgis.core import Qgis, QgsSymbolLayer  # noqa: PLC0415
    from qgis.PyQt.QtGui import QImageReader  # noqa: PLC0415

    n = 0
    for sl in _symbol_layers(symbol):
        if sl.layerType() != "RasterFill" or sl.widthUnit() != Qgis.RenderUnit.Pixels:
            continue
        width_px = sl.width()
        if width_px <= 0:
            path = sl.imageFilePath()
            prop_key = getattr(QgsSymbolLayer, "PropertyFile", None)
            if prop_key is None:
                prop_key = QgsSymbolLayer.Property.File
            prop = sl.dataDefinedProperties().property(prop_key)
            if prop is not None and prop.isActive():
                value, ok = prop.valueAsString(expr_context, path)
                if ok and value:
                    path = value
            size = QImageReader(path).size() if path else None
            if size is None or not size.isValid() or size.width() <= 0:
                continue
            width_px = size.width()
        sl.setWidth(width_px * 25.4 / SCREEN_DPI)
        sl.setWidthUnit(Qgis.RenderUnit.Millimeters)
        n += 1
    return n


def fix_pixel_textures(layers, expr_context) -> int:
    n = 0
    for layer in layers:
        renderer = layer.renderer() if hasattr(layer, "renderer") else None
        if renderer is None:
            continue
        if hasattr(renderer, "rootRule"):
            stack = [renderer.rootRule()]
            while stack:
                rule = stack.pop()
                n += _fix_symbol(rule.symbol(), expr_context)
                stack.extend(rule.children())
        elif hasattr(renderer, "categories") and hasattr(renderer, "updateCategorySymbol"):
            for i, cat in enumerate(renderer.categories()):
                sym = cat.symbol().clone() if cat.symbol() is not None else None
                if sym is not None and _fix_symbol(sym, expr_context):
                    renderer.updateCategorySymbol(i, sym)
                    n += 1
        elif hasattr(renderer, "ranges") and hasattr(renderer, "updateRangeSymbol"):
            for i, rng in enumerate(renderer.ranges()):
                sym = rng.symbol().clone() if rng.symbol() is not None else None
                if sym is not None and _fix_symbol(sym, expr_context):
                    renderer.updateRangeSymbol(i, sym)
                    n += 1
        elif hasattr(renderer, "symbol"):
            n += _fix_symbol(renderer.symbol(), expr_context)
    return n


def _init_worker(cfg: dict) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ.setdefault("PGPASSFILE", os.path.expanduser("~/.pgpass"))
    os.environ.setdefault("PGUSER", os.environ.get("DB_USER", "postgres"))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import xyz_tiles  # noqa: PLC0415 — loads PyQGIS

    _, bg = xyz_tiles.parse_background_color(cfg["background"])
    west, south, east, north = cfg["bbox_wgs84"]
    ctx = xyz_tiles.init_render_context(
        cfg["project"], west, south, east, north, cfg["dpi"], bg, log_info=cfg["log_info"],
        clip=None if cfg.get("no_clip") else "auto",
    )
    project = xyz_tiles.QgsProject.instance()
    xyz_tiles.QgsExpressionContextUtils.setProjectVariable(
        project, "mercator_scale", xyz_tiles.mercator_scale_from_lat(cfg["center_lat"])
    )
    expr_context = project.createExpressionContext()
    fixed = fix_pixel_textures(ctx.layers, expr_context)
    ctx.base_settings.setExpressionContext(project.createExpressionContext())
    # Reported with the first part this process renders (log once in main).
    info = f"Pixel-sized texture fills scaled to print DPI: {fixed}"
    _w.update(xt=xyz_tiles, ctx=ctx, cfg=cfg, info=info)


def _render_chunk(chunk: tuple[int, int, int, int]) -> tuple[tuple, bytes, int, str | None]:
    from qgis.PyQt.QtCore import QSize  # noqa: PLC0415
    from qgis.PyQt.QtGui import QColor, QImage, QPainter  # noqa: PLC0415

    xt, ctx, cfg = _w["xt"], _w["ctx"], _w["cfg"]
    x, y, cw, ch = chunk
    margin = cfg["margin"]
    res = cfg["res"]
    ex0, _, _, ey1 = cfg["extent"]
    left = ex0 + (x - margin) * res
    top = ey1 - (y - margin) * res
    rw, rh = cw + 2 * margin, ch + 2 * margin
    extent = xt.QgsRectangle(left, top - rh * res, left + rw * res, top)
    size = QSize(rw, rh)
    image = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
    if image.isNull():
        raise RuntimeError(f"cannot allocate {rw}×{rh} px render buffer (try a smaller --chunk)")
    image.fill(ctx.background)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    transparent = QColor(0, 0, 0, 0)
    try:
        passes = xt.render_passes(ctx.layers, cfg["layer_group"], True)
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
    part = image.copy(margin, margin, cw, ch).convertToFormat(QImage.Format.Format_RGB888)
    ptr = part.constBits()
    ptr.setsize(part.sizeInBytes())
    return chunk, bytes(ptr), part.bytesPerLine(), _w.pop("info", None)


# --- main -------------------------------------------------------------------


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for i in range(2, 10000):
        cand = path.with_name(f"{path.stem}-{i}{path.suffix}")
        if not cand.exists():
            return cand
    raise RuntimeError(f"no free file name for {path}")


def print_progress(done: int, total: int, started: float, jobs: int) -> None:
    pct = done * 100.0 / total if total else 100.0
    elapsed = time.time() - started
    if 0 < done < total:
        remaining = format_duration(elapsed * (total - done) / done)
    elif done >= total:
        remaining = "0s"
    else:
        remaining = "--"
    print(
        f"\r{pct:5.1f}%  image  parts {done}/{total}  jobs={jobs}  "
        f"elapsed {format_duration(elapsed)}  remaining {remaining}",
        end="" if done < total else "\n",
        flush=True,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bbox", required=True, help="WGS84 xmin,ymin,xmax,ymax")
    ap.add_argument("--size", required=True, help="Image size in pixels, WIDTHxHEIGHT")
    ap.add_argument("--dpi", type=float, default=300, help="Print resolution (default 300)")
    ap.add_argument("--format", default="png", help="png, jpg, tif or webp (default png)")
    ap.add_argument("--quality", type=int, default=95, help="JPEG/WebP quality 0-100 (default 95)")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output directory (default render/exports)")
    ap.add_argument("--name", default="", help="File name without suffix (default: export-<time>-<W>x<H>)")
    ap.add_argument("--project", type=Path, default=DEFAULT_PROJECT)
    ap.add_argument("--background", default="#ededed")
    ap.add_argument(
        "--no-clip", action="store_true",
        help="Ignore the boundary clip stored in the DB (no fade outside the boundary)",
    )
    ap.add_argument("--jobs", default="dynamic", help="Parallel render processes: N or dynamic (default)")
    ap.add_argument("--chunk", type=int, default=4096, help="Part size in pixels (default 4096)")
    ap.add_argument("--layer-group", type=int, default=20, help="Layers per QGIS render pass (as xyz_tiles.py)")
    args = ap.parse_args(argv)

    try:
        bbox = parse_bbox(args.bbox)
        width, height = parse_size(args.size)
    except ValueError as exc:
        log("ERROR", str(exc))
        return 2
    if not (10 <= args.dpi <= 2400):
        log("ERROR", "--dpi must be between 10 and 2400")
        return 2
    fmt_key = args.format.lower()
    if fmt_key not in IMAGE_FORMATS:
        log("ERROR", f"--format must be one of png, jpg, tif, webp (got {args.format})")
        return 2
    pil_fmt, suffix, max_dim = IMAGE_FORMATS[fmt_key]
    if max_dim and max(width, height) > max_dim:
        log("ERROR", f"{pil_fmt} allows at most {max_dim} px per side; use png or tif for {width}×{height}")
        return 2
    if not 0 <= args.quality <= 100:
        log("ERROR", "--quality must be 0-100")
        return 2
    name = args.name.strip() or f"export-{time.strftime('%Y%m%d-%H%M%S')}-{width}x{height}"
    if not NAME_RE.match(name) or "/" in name:
        log("ERROR", f"Invalid file name: {name!r}")
        return 2
    if not args.project.is_file():
        log("ERROR", f"QGIS project not found: {args.project}")
        return 2
    if args.chunk < 256:
        log("ERROR", "--chunk must be at least 256")
        return 2

    ex0, ey0, ex1, ey1 = fit_extent(bbox, width, height)
    west, south = m3857_to_lonlat(ex0, ey0)
    east, north = m3857_to_lonlat(ex1, ey1)
    center_lat = m3857_to_lonlat(0, (ey0 + ey1) / 2)[1]
    res = (ex1 - ex0) / width  # 3857 metres per image pixel
    scale_3857 = res / (0.0254 / args.dpi)
    ground_scale = scale_3857 * math.cos(math.radians(center_lat))
    eq_zoom = math.log2(2 * ORIGIN_SHIFT / TILE_PX / (res * args.dpi / SCREEN_DPI))
    margin = int(math.ceil(MARGIN_SCREEN_PX * args.dpi / SCREEN_DPI))
    chunks = plan_chunks(width, height, args.chunk)

    if args.jobs.lower() == "dynamic":
        jobs = max(1, min(4, (os.cpu_count() or 2) - 1, len(chunks)))
    else:
        try:
            jobs = int(args.jobs)
        except ValueError:
            log("ERROR", "--jobs must be dynamic or a number >= 1")
            return 2
        if jobs < 1:
            log("ERROR", "--jobs must be dynamic or a number >= 1")
            return 2
        jobs = min(jobs, len(chunks))

    out_dir = args.out.expanduser().resolve()
    out_path = unique_path(out_dir / f"{name}{suffix}")

    w_mm, h_mm = width / args.dpi * 25.4, height / args.dpi * 25.4
    log("INFO", "Image export (QGIS, print DPI)")
    log("INFO", f"  size={width}×{height} px ({width * height / 1e6:.1f} MP)  dpi={args.dpi:g}  "
                f"paper={w_mm:.0f}×{h_mm:.0f} mm")
    log("INFO", f"  extent={west:.6f},{south:.6f},{east:.6f},{north:.6f} [EPSG:4326]  (fitted to the image aspect)")
    log("INFO", f"  scale≈1:{ground_scale:,.0f} on the ground (1:{scale_3857:,.0f} in EPSG:3857)  "
                f"= look of web-map zoom {eq_zoom:.2f}  ({res:.3f} m/px in EPSG:3857)")
    log("INFO", f"  parts={len(chunks)} (≤{args.chunk} px, margin {margin} px)  jobs={jobs}  "
                f"format={pil_fmt}  out={out_path}")

    cfg = {
        "project": str(args.project.resolve()),
        "bbox_wgs84": (west, south, east, north),
        "center_lat": center_lat,
        "dpi": args.dpi,
        "background": args.background,
        "extent": (ex0, ey0, ex1, ey1),
        "res": res,
        "margin": margin,
        "layer_group": args.layer_group,
        "log_info": jobs == 1,
        "no_clip": args.no_clip,
    }

    from PIL import Image  # noqa: PLC0415

    Image.MAX_IMAGE_PIXELS = None
    canvas = Image.new("RGB", (width, height), args.background)

    started = time.time()
    done = 0
    info_logged = False

    def paste(result) -> None:
        nonlocal done, info_logged
        (x, y, cw, ch), data, bpl, info = result
        if info and not info_logged:
            info_logged = True
            print("\r", end="")
            log("INFO", info)
        part = Image.frombuffer("RGB", (cw, ch), data, "raw", "RGB", bpl, 1)
        canvas.paste(part, (x, y))
        done += 1
        print_progress(done, len(chunks), started, jobs)

    try:
        if jobs == 1:
            _init_worker(cfg)
            print_progress(0, len(chunks), started, jobs)
            for chunk in chunks:
                paste(_render_chunk(chunk))
        else:
            # Only the first worker logs its project setup.
            log("INFO", f"Starting {jobs} render processes (each loads the QGIS project)…")
            with ProcessPoolExecutor(max_workers=jobs, mp_context=mp.get_context("spawn"),
                                     initializer=_init_worker, initargs=(cfg,)) as pool:
                print_progress(0, len(chunks), started, jobs)
                pending = {pool.submit(_render_chunk, c) for c in chunks}
                while pending:
                    finished, pending = wait(pending, return_when=FIRST_COMPLETED)
                    for fut in finished:
                        paste(fut.result())
    except KeyboardInterrupt:
        print(flush=True)
        log("WARN", f"Export stopped after {done}/{len(chunks)} parts; no image written.")
        return 130

    log("INFO", f"Rendering finished in {format_duration(time.time() - started)}; writing {out_path.name}…")
    out_dir.mkdir(parents=True, exist_ok=True)
    kwargs: dict = {"dpi": (args.dpi, args.dpi)}
    if pil_fmt == "JPEG":
        kwargs.update(quality=args.quality, optimize=True)
    elif pil_fmt == "WEBP":
        kwargs.update(quality=args.quality, lossless=args.quality >= 100)
    elif pil_fmt == "TIFF":
        kwargs.update(compression="tiff_lzw")
    elif pil_fmt == "PNG":
        kwargs.update(compress_level=6)
    tmp = out_path.with_name(f".{out_path.name}.tmp{os.getpid()}")
    try:
        canvas.save(tmp, pil_fmt, **kwargs)
        os.replace(tmp, out_path)
    finally:
        if tmp.exists():
            tmp.unlink()
    size_mb = out_path.stat().st_size / 1e6
    log("INFO", f"Image written: {out_path} ({size_mb:.1f} MB) in {format_duration(time.time() - started)} total.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
