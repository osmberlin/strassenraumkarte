#!/usr/bin/env python3
"""
Render XYZ map tiles from a QGIS project using a custom metatile loop.

Renders directly in EPSG:3857 (Web Mercator tile grid). Ground-metre symbol
sizes in the project are scaled via the project variable @mercator_scale
(= 1/cos(φ) under EPSG:3857).

Progress is reported after every metatile (zoom, metatile index, tiles, ETA).
Background colour defaults to #ededed (opaque); override with --background.
Independent metatiles render in parallel worker processes (--jobs).
With --jobs dynamic (default) a memory governor (render/render_control.py)
starts workers and hands out metatiles against a RAM budget: available RAM
minus what running metatiles are still expected to grow (p90 of measured
peaks per zoom and metatile size) minus a 10 % reserve. Under soft pressure
(little RAM left, memory stalls, swapping) no new metatiles start; under
hard pressure exactly one worker is stopped and its metatile re-queued, then
the governor waits for fresh measurements. Only a single remaining worker
gets smaller metatiles (down to 2x2) instead. Swap is judged as a rate, never
as a level. Workers call malloc_trim after each metatile and are recycled only
when their memory grew by 512 MiB or after 150 metatiles; the replacement
loads the project while the old worker keeps rendering. A worker lost to a
crash or the OOM killer has its metatile re-queued. Metatiles that had to be
split under memory pressure are listed in --out/.srk-reduced-metatiles.txt
and rendered again at full size by --resume.
With --tile-list only the listed tiles are written (incremental updates): the
metatiles are the same as in a full render of the bbox (same grid, same render
extent, so patterns and labels line up with the neighbouring old tiles), but
only those containing a listed tile are rendered.
If the database holds a boundary clip (data_preparation.sh --clip-relation,
table render_clip), only tiles touching boundary + fade are written and a fade
layer on top blends the map into the background outside the boundary
(render/map_clip.py), with --clip-line plus a dash-dot boundary line on
top; --no-clip ignores it.
Each metatile is rendered in passes of --layer-group layers (bottom first) and
a final labels pass, which keeps QGIS' per-layer offscreen images from piling
up for the whole layer stack (see DEFAULT_LAYER_GROUP). Layers with a
layer-level drop shadow get a pass of their own that renders the shadow at
reduced resolution (render/shadow_pass.py).
"""

from __future__ import annotations

import argparse
import dataclasses
import atexit
import ctypes
import math
import multiprocessing
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# GDAL defaults its block cache to ~5 % of RAM *per process*; with several
# workers that alone can reserve many GiB. Must be set before GDAL loads.
os.environ.setdefault("GDAL_CACHEMAX", "256")
os.environ.setdefault("QT_IMAGE_ALLOCATION_LIMIT", "512")

from qgis.core import (  # noqa: E402
    Qgis,
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsDataSourceUri,
    QgsExpressionContext,
    QgsExpressionContextUtils,
    QgsGeometryGeneratorSymbolLayer,
    QgsMapRendererCustomPainterJob,
    QgsMapSettings,
    QgsMaskMarkerSymbolLayer,
    QgsProject,
    QgsRectangle,
    QgsRenderContext,
    QgsSymbolLayer,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QSize, Qt, qInstallMessageHandler  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import map_clip  # noqa: E402
import shadow_pass  # noqa: E402
from render_control import (  # noqa: E402
    DEFAULT_METATILE_SPEC,
    REDUCED_MANIFEST,
    MetatileSizes,
    MemoryGovernor,
    PeakEstimator,
    PressureMeter,
    ReducedMetatiles,
    WorkerView,
    format_mib,
    mem_bytes,
    mem_used_fraction,
    process_pss_bytes,
    meta_key as _meta_key,
    take_sample,
)
from qgis.PyQt.QtGui import QColor, QImage, QPainter  # noqa: E402

ORIGIN_SHIFT = 20037508.342789244
TILE_SIZE_PX = 256
DEFAULT_BACKGROUND = "#ededed"

# Qt stderr spam when painting onto a null QImage (engine == 0, type 3 = Image).
# Empty map data does *not* cause this; QGIS may still emit it for failed internal
# symbol/label buffers while the main metatile image is fine. Real allocation
# failure of the metatile buffer is checked via QImage.isNull() instead.
_QPAINTER_NOISE_RE = re.compile(
    r"^QPainter::("
    r"begin: Paint device returned engine == 0"
    r"|setRenderHint: Painter must be active"
    r"|translate: Painter not active"
    r"|end: Painter not active"
    r"|.+: Painter not active"
    r")"
)

DB_NAME = os.environ.get("DB_NAME", "strassenraumkarte")
DB_USER = os.environ.get("DB_USER", "postgres")
DB_HOST = os.environ.get("DB_HOST", "localhost")
DB_PORT = os.environ.get("DB_PORT", "5433")


@dataclass(frozen=True)
class TileRange:
    x0: int
    x1: int
    y0: int
    y1: int

    @property
    def count(self) -> int:
        return max(0, (self.x1 - self.x0 + 1) * (self.y1 - self.y0 + 1))


@dataclass(frozen=True)
class MetaTile:
    """Core tiles (x0..x1, y0..y1) are written; rx*/ry* include gutter for render."""

    z: int
    x0: int
    x1: int
    y0: int
    y1: int
    rx0: int
    rx1: int
    ry0: int
    ry1: int
    # --tile-list: only these core tiles (x, y) are written; None = all
    only: Optional[FrozenSet[Tuple[int, int]]] = None

    def writes(self, tx: int, ty: int) -> bool:
        return self.only is None or (tx, ty) in self.only

    @property
    def width_tiles(self) -> int:
        return self.x1 - self.x0 + 1

    @property
    def height_tiles(self) -> int:
        return self.y1 - self.y0 + 1

    @property
    def tile_count(self) -> int:
        """Core tiles this metatile writes."""
        if self.only is not None:
            return len(self.only)
        return self.width_tiles * self.height_tiles

    @property
    def render_width_tiles(self) -> int:
        return self.rx1 - self.rx0 + 1

    @property
    def render_height_tiles(self) -> int:
        return self.ry1 - self.ry0 + 1


def log(level: str, msg: str) -> None:
    finish_progress_line()
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  [{level}] {msg}", flush=True)


def _qt_message_handler(mode, context, message: str) -> None:  # noqa: ARG001
    """Drop cascading QPainter noise; keep other Qt/QGIS messages on stderr."""
    if _QPAINTER_NOISE_RE.match(message):
        return
    sys.stderr.write(message + "\n")
    sys.stderr.flush()


def install_qt_message_filter() -> None:
    """Suppress QPainter cascade warnings that do not indicate empty tile data."""
    qInstallMessageHandler(_qt_message_handler)


def parse_background_color(value: str) -> Tuple[str, QColor]:
    """Parse '#rrggbb' / 'rrggbb' → (normalised hex, QColor)."""
    raw = value.strip()
    if raw.startswith("#"):
        raw = raw[1:]
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", raw):
        raise ValueError(f"Invalid background colour (expected #rrggbb): {value}")
    hex_str = f"#{raw.lower()}"
    r, g, b = int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
    return hex_str, QColor(r, g, b)


def format_duration(secs: float) -> str:
    secs_i = max(0, int(secs))
    h, rem = divmod(secs_i, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m}m {s}s"
    if m:
        return f"{m}m {s:02d}s"
    return f"{s}s"


def parse_extent(extent: str) -> Tuple[float, float, float, float]:
    """Parse 'xmin,ymin,xmax,ymax [EPSG:4326]' → (xmin, ymin, xmax, ymax)."""
    m = re.match(
        r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*"
        r"(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)",
        extent,
    )
    if not m:
        raise ValueError(f"Invalid extent: {extent}")
    xmin, ymin, xmax, ymax = map(float, m.groups())
    if xmin > xmax:
        xmin, xmax = xmax, xmin
    if ymin > ymax:
        ymin, ymax = ymax, ymin
    return xmin, ymin, xmax, ymax


def clamp_lat(lat: float) -> float:
    return max(min(lat, 85.05112878), -85.05112878)


def mercator_scale_from_lat(lat: float) -> float:
    """Web Mercator ground-metre → map-unit factor at geodetic latitude φ."""
    lat = clamp_lat(lat)
    # Slightly tighter than Web Mercator limit for cos stability.
    lat = max(min(lat, 85.0), -85.0)
    return 1.0 / math.cos(math.radians(lat))


def scale_factor_from_processing_crs() -> Optional[Tuple[float, float, str]]:
    """Return (scale_factor, latitude, source) from public._processing_crs if present."""
    env = os.environ.copy()
    if "PGPASSFILE" not in env and os.path.isfile(os.path.expanduser("~/.pgpass")):
        env["PGPASSFILE"] = os.path.expanduser("~/.pgpass")
    sql = (
        "SELECT scale_factor::text, COALESCE(latitude::text, ''), source "
        "FROM public._processing_crs LIMIT 1;"
    )
    try:
        raw = subprocess.check_output(
            [
                "psql",
                "-U", DB_USER,
                "-h", DB_HOST,
                "-p", DB_PORT,
                "-d", DB_NAME,
                "-At",
                "-F", "\t",
                "-c", sql,
            ],
            env=env,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    if not raw:
        return None
    parts = raw.split("\t")
    if len(parts) < 1:
        return None
    try:
        scale = float(parts[0])
    except ValueError:
        return None
    lat = float(parts[1]) if len(parts) > 1 and parts[1] else float("nan")
    source = parts[2] if len(parts) > 2 else "db"
    return scale, lat, source


def resolve_mercator_scale(
    project: QgsProject,
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
) -> Tuple[float, str]:
    """
    Resolve @mercator_scale for this render run.

    Returns (scale, description_for_log).
    """
    project_crs = project.crs()
    if not project_crs.isValid() or project_crs.authid() != "EPSG:3857":
        return 1.0, f"CRS {project_crs.authid() or 'invalid'} → scale 1"

    # 1) Mid-latitude of render extent (WGS84 bbox from --extent / --bbox)
    mid_lat = (ymin + ymax) / 2.0
    if math.isfinite(mid_lat) and abs(mid_lat) <= 90:
        scale = mercator_scale_from_lat(mid_lat)
        return scale, f"extent mid-lat {mid_lat:.5f} → scale {scale:.6f}"

    # 2) Processing table
    db = scale_factor_from_processing_crs()
    if db is not None:
        scale, lat, source = db
        lat_s = f"{lat:.5f}" if math.isfinite(lat) else "?"
        return scale, f"_processing_crs ({source}, lat {lat_s}) → scale {scale:.6f}"

    return 1.0, "fallback → scale 1"


def lon_to_tile_x(lon: float, z: int) -> int:
    n = 2**z
    x = int((lon + 180.0) / 360.0 * n)
    return min(max(x, 0), n - 1)


def lat_to_tile_y(lat: float, z: int) -> int:
    lat = clamp_lat(lat)
    lat_rad = math.radians(lat)
    n = 2**z
    y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return min(max(y, 0), n - 1)


def tile_range_for_bbox(xmin: float, ymin: float, xmax: float, ymax: float, z: int) -> TileRange:
    x0 = lon_to_tile_x(xmin, z)
    x1 = lon_to_tile_x(xmax, z)
    y0 = lat_to_tile_y(ymax, z)  # north → smaller y
    y1 = lat_to_tile_y(ymin, z)
    if x1 < x0:
        x0, x1 = x1, x0
    if y1 < y0:
        y0, y1 = y1, y0
    return TileRange(x0, x1, y0, y1)


# Keeps a bbox edge that lands on a tile boundary inside the strict range
# when float rounding nudges it a fraction past the integer.
_TILE_EDGE_EPS = 1e-9


def _tile_x_continuous(lon: float, z: int) -> float:
    return (lon + 180.0) / 360.0 * (2**z)


def _tile_y_continuous(lat: float, z: int) -> float:
    lat = clamp_lat(lat)
    lat_rad = math.radians(lat)
    return (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * (2**z)


def _empty_tile_range() -> TileRange:
    return TileRange(0, -1, 0, -1)


def tile_range_inside_bbox(xmin: float, ymin: float, xmax: float, ymax: float, z: int) -> TileRange:
    """Tiles whose full extent lies inside the bbox.

    A tile that only overlaps the bbox is left out, so its empty outer strip
    is not written over an existing tile from a larger render. An edge that
    sits exactly on a tile boundary still counts as inside.
    """
    n = 2**z
    eps = _TILE_EDGE_EPS
    x0 = math.ceil(_tile_x_continuous(xmin, z) - eps)
    x1 = math.floor(_tile_x_continuous(xmax, z) + eps) - 1
    # y grows southward: north edge of tile y is continuous y, south edge is y+1.
    y0 = math.ceil(_tile_y_continuous(ymax, z) - eps)
    y1 = math.floor(_tile_y_continuous(ymin, z) + eps) - 1
    x0 = max(0, x0)
    y0 = max(0, y0)
    x1 = min(n - 1, x1)
    y1 = min(n - 1, y1)
    if x0 > x1 or y0 > y1:
        return _empty_tile_range()
    return TileRange(x0, x1, y0, y1)


def tile_bounds_3857(x: int, y: int, z: int) -> QgsRectangle:
    n = 2**z
    tile_m = (2 * ORIGIN_SHIFT) / n
    minx = -ORIGIN_SHIFT + x * tile_m
    maxx = -ORIGIN_SHIFT + (x + 1) * tile_m
    maxy = ORIGIN_SHIFT - y * tile_m
    miny = ORIGIN_SHIFT - (y + 1) * tile_m
    return QgsRectangle(minx, miny, maxx, maxy)


def metatile_extent_3857(mt: MetaTile) -> QgsRectangle:
    """Extent of the render area (core + gutter)."""
    nw = tile_bounds_3857(mt.rx0, mt.ry0, mt.z)
    se = tile_bounds_3857(mt.rx1, mt.ry1, mt.z)
    return QgsRectangle(nw.xMinimum(), se.yMinimum(), se.xMaximum(), nw.yMaximum())


def hilbert_index(x: int, y: int, order: int) -> int:
    """Distance along a Hilbert curve. x and y must lie in 0 .. 2^order - 1."""
    d = 0
    n = 1 << order
    s = n >> 1
    while s:
        rx = 1 if (x & s) else 0
        ry = 1 if (y & s) else 0
        d += s * s * ((3 * rx) ^ ry)
        if ry == 0:
            if rx == 1:
                x = n - 1 - x
                y = n - 1 - y
            x, y = y, x
        s >>= 1
    return d


def hilbert_sort_metatiles(metas: Sequence[MetaTile]) -> List[MetaTile]:
    """Order metatiles along a Hilbert curve within each zoom.

    Nearby metatiles stay together, which keeps Postgres and symbol caches warm.
    Zoom order itself is unchanged.
    """
    by_zoom: Dict[int, List[MetaTile]] = {}
    for mt in metas:
        by_zoom.setdefault(mt.z, []).append(mt)
    ordered: List[MetaTile] = []
    for z in sorted(by_zoom):
        group = by_zoom[z]
        group.sort(key=lambda mt, z=z: hilbert_index(mt.x0, mt.y0, z))
        ordered.extend(group)
    return ordered


def iter_metatiles(tr: TileRange, z: int, metatile: int, gutter: int) -> List[MetaTile]:
    """Build metatile cores on the grid; expand each by gutter for rendering only."""
    tiles: List[MetaTile] = []
    n = 2**z
    max_xy = n - 1
    gx0 = (tr.x0 // metatile) * metatile
    gy0 = (tr.y0 // metatile) * metatile
    for gy in range(gy0, tr.y1 + 1, metatile):
        for gx in range(gx0, tr.x1 + 1, metatile):
            x0 = max(tr.x0, gx)
            x1 = min(tr.x1, gx + metatile - 1)
            y0 = max(tr.y0, gy)
            y1 = min(tr.y1, gy + metatile - 1)
            if x0 > x1 or y0 > y1:
                continue
            rx0 = max(0, x0 - gutter)
            rx1 = min(max_xy, x1 + gutter)
            ry0 = max(0, y0 - gutter)
            ry1 = min(max_xy, y1 + gutter)
            tiles.append(MetaTile(z, x0, x1, y0, y1, rx0, rx1, ry0, ry1))
    return tiles


def split_metatile(mt: MetaTile, size_cap: int, gutter: int) -> List[MetaTile]:
    """Cut a metatile core into blocks of at most size_cap tiles per side."""
    if size_cap >= max(mt.width_tiles, mt.height_tiles):
        return [mt]
    max_xy = 2**mt.z - 1
    parts: List[MetaTile] = []
    for y0 in range(mt.y0, mt.y1 + 1, size_cap):
        y1 = min(mt.y1, y0 + size_cap - 1)
        for x0 in range(mt.x0, mt.x1 + 1, size_cap):
            x1 = min(mt.x1, x0 + size_cap - 1)
            only = None
            if mt.only is not None:
                only = frozenset(
                    (tx, ty) for (tx, ty) in mt.only if x0 <= tx <= x1 and y0 <= ty <= y1
                )
                if not only:
                    continue
            parts.append(
                MetaTile(
                    mt.z,
                    x0,
                    x1,
                    y0,
                    y1,
                    max(0, x0 - gutter),
                    min(max_xy, x1 + gutter),
                    max(0, y0 - gutter),
                    min(max_xy, y1 + gutter),
                    only,
                )
            )
    return parts


def postgres_render_uri(source: str) -> Optional[str]:
    """Rewrite a Postgres provider URI for rendering.

    estimatedmetadata skips a full-table extent scan on connect.
    checkPrimaryKeyUnicity=0 skips the uniqueness scan QGIS otherwise runs
    because the project asks for key='tid'. The .qgz file is not modified.
    """
    uri = QgsDataSourceUri(source)
    if not uri.table():
        return None
    # The project file pins one database. DB_NAME (env) is the one this run
    # should read, so a second database can be profiled without editing the .qgz.
    if DB_NAME:
        uri.setDatabase(DB_NAME)
    # The project also pins user='postgres' (so the QGIS GUI finds the
    # ~/.pgpass entry); DB_USER (env) overrides it here.
    if DB_USER:
        uri.setUsername(DB_USER)
    uri.setUseEstimatedMetadata(True)
    # setParam appends a second copy; drop the project value first.
    uri.removeParam("checkPrimaryKeyUnicity")
    uri.setParam("checkPrimaryKeyUnicity", "0")
    return uri.uri(False)


# Shapeburst rasterises a polygon's bounding box. A dissolved water body can be
# tens of kilometres across, so one z18 tile was spending ~11 min and ~21 GiB
# on that image. Clipping to the map extent plus the gradient's reach keeps
# the raster tile-sized. The margin is outside the painted extent, so the
# artificial cut does not show: 150 mm of screen distance covers the widest
# shapeburst in the project (100 mm) at any zoom, plus 20 m for map-unit rims.
_SHAPEBURST_CLIP = (
    "intersection($geometry, buffer(@map_extent, 150 * @map_scale / 1000 + 20))"
)


def _symbol_has_shapeburst(symbol) -> bool:
    if symbol is None:
        return False
    for i in range(symbol.symbolLayerCount()):
        layer = symbol.symbolLayer(i)
        if layer is not None and layer.layerType() == "ShapeburstFill":
            return True
        sub = layer.subSymbol() if layer is not None else None
        if sub is not None and _symbol_has_shapeburst(sub):
            return True
    return False


def _clip_shapeburst_symbol(symbol):
    """Draw this symbol on the map extent only, so shapeburst stays local."""
    gen = QgsGeometryGeneratorSymbolLayer.create({"SymbolType": "Fill"})
    if gen is None:
        return symbol
    gen.setSymbolType(Qgis.SymbolType.Fill)
    gen.setGeometryExpression(_SHAPEBURST_CLIP)
    if not gen.setSubSymbol(symbol.clone()):
        return symbol
    wrapped = symbol.clone()
    while wrapped.symbolLayerCount():
        wrapped.deleteSymbolLayer(0)
    wrapped.appendSymbolLayer(gen)
    return wrapped


def _clip_rule_symbols(rule) -> int:
    n = 0
    symbol = rule.symbol()
    if symbol is not None and _symbol_has_shapeburst(symbol):
        rule.setSymbol(_clip_shapeburst_symbol(symbol))
        n += 1
    children = rule.children() if hasattr(rule, "children") else None
    if not children and hasattr(rule, "childrenCount") and hasattr(rule, "child"):
        children = [rule.child(i) for i in range(rule.childrenCount())]
    for child in children or []:
        n += _clip_rule_symbols(child)
    return n


def _replace_categories(renderer, categories, clip_index: set) -> int:
    renderer.deleteAllCategories()
    n = 0
    for i, cat in enumerate(categories):
        if i in clip_index and cat.symbol() is not None:
            cat.setSymbol(_clip_shapeburst_symbol(cat.symbol()))
            n += 1
        renderer.addCategory(cat)
    return n


def localize_shapeburst_layers(layers: Sequence) -> int:
    """Clip shapeburst symbols to the current map extent. Returns symbol count."""
    clipped = 0
    for layer in layers:
        renderer = layer.renderer() if hasattr(layer, "renderer") else None
        if renderer is None:
            continue
        if hasattr(renderer, "rootRule"):
            clipped += _clip_rule_symbols(renderer.rootRule())
            continue
        if hasattr(renderer, "categories") and hasattr(renderer, "deleteAllCategories"):
            categories = list(renderer.categories())
            hit = {
                i
                for i, cat in enumerate(categories)
                if _symbol_has_shapeburst(cat.symbol())
            }
            if hit:
                clipped += _replace_categories(renderer, categories, hit)
            continue
        if hasattr(renderer, "symbol") and hasattr(renderer, "setSymbol"):
            symbol = renderer.symbol()
            if _symbol_has_shapeburst(symbol):
                renderer.setSymbol(_clip_shapeburst_symbol(symbol))
                clipped += 1
    return clipped


# Symbol layers whose pattern starts at the geometry (texture origin, dash
# phase, marker interval, hatch, gradient box, centroid). QGIS clips every
# geometry to the render extent before drawing, so with clipping on these
# patterns shift whenever the metatile or block changes. Shapeburst stays
# clipped on purpose (localize_shapeburst_layers).
_PATTERN_SYMBOL_LAYERS = {
    "RasterFill",
    "LinePatternFill",
    "PointPatternFill",
    "MarkerLine",
    "HashLine",
    "GradientFill",
    "CentroidFill",
}


def _effect_enabled(obj) -> bool:
    effect = obj.paintEffect() if obj is not None and hasattr(obj, "paintEffect") else None
    return effect is not None and effect.enabled()


def _symbol_has_effect(symbol) -> bool:
    """A paint effect renders the whole geometry bounding box into an image.

    Unclipped, that is the full feature (a forest at z20: tens of thousands
    of pixels per side, >12 GB), so such symbols must stay clipped.
    """
    if symbol is None:
        return False
    for i in range(symbol.symbolLayerCount()):
        sl = symbol.symbolLayer(i)
        if sl is None:
            continue
        if _effect_enabled(sl):
            return True
        sub = sl.subSymbol()
        if sub is not None and _symbol_has_effect(sub):
            return True
    return False


def _symbol_has_pattern(symbol) -> bool:
    if symbol is None:
        return False
    for i in range(symbol.symbolLayerCount()):
        sl = symbol.symbolLayer(i)
        if sl is None:
            continue
        kind = sl.layerType()
        if kind in _PATTERN_SYMBOL_LAYERS:
            return True
        if kind == "SimpleLine":
            dd = sl.dataDefinedProperties().property(QgsSymbolLayer.PropertyCustomDash)
            if sl.useCustomDashPattern() or sl.penStyle() != Qt.SolidLine or dd.isActive():
                return True
        sub = sl.subSymbol()
        if sub is not None and _symbol_has_pattern(sub):
            return True
    return False


def unclip_pattern_symbols(layers: Sequence) -> int:
    """Turn off clip-to-extent for symbols with geometry-anchored patterns.

    The output then no longer depends on the render extent: a tile looks the
    same whether it is rendered in a 16x16 metatile or a 2x2 block, which
    is what adaptive update blocks rely on. Symbols with a paint effect
    (shadow, glow) stay clipped: the effect would be rendered over the whole
    unclipped feature. Returns (unclipped, kept clipped because of effects).
    """
    n = kept = 0
    ctx = QgsRenderContext()
    for layer in layers:
        renderer = layer.renderer() if hasattr(layer, "renderer") else None
        if renderer is None:
            continue
        renderer_effect = _effect_enabled(renderer)
        for symbol in renderer.symbols(ctx):
            if symbol is None or not symbol.clipFeaturesToExtent() or not _symbol_has_pattern(symbol):
                continue
            if renderer_effect or _symbol_has_effect(symbol):
                kept += 1
                continue
            symbol.setClipFeaturesToExtent(False)
            n += 1
    return n, kept


def tune_postgres_layer(layer) -> bool:
    """Apply postgres_render_uri to one layer. Returns True when rewritten."""
    if layer.providerType() != "postgres":
        return False
    updated = postgres_render_uri(layer.source())
    if not updated or updated == layer.source():
        return False
    layer.setDataSource(updated, layer.name(), "postgres", False)
    return True


def collect_visible_layers(project: QgsProject) -> List:
    """Return visible, valid layers for QgsMapSettings (first = topmost)."""
    root = project.layerTreeRoot()
    layers = []
    for layer in root.layerOrder():
        if layer is None or not layer.isValid():
            continue
        node = root.findLayer(layer.id())
        if node is None or not node.isVisible():
            continue
        layers.append(layer)
    return layers


_progress_line_width = 0

# Relative render cost of one core tile per zoom (z20 = 1), measured on the
# full Berlin rebuild of 2026-12-22 (job-seconds per zoom / core tiles of the
# rendered metatiles). A low-zoom tile covers far more area and features, so
# a tile-count ETA is wildly pessimistic while z11-z16 render first. Only the
# ratios matter: the ETA scales them by the speed observed in the current run.
ZOOM_COST_WEIGHTS: Dict[int, float] = {
    11: 85.0,
    12: 95.0,
    13: 51.0,
    14: 27.0,
    15: 9.7,
    16: 14.8,
    17: 3.8,
    18: 1.34,
    19: 1.10,
    20: 1.0,
}


def zoom_cost_weight(z: int) -> float:
    """Cost weight of one core tile at zoom z; extrapolated outside z11-z20."""
    lo, hi = min(ZOOM_COST_WEIGHTS), max(ZOOM_COST_WEIGHTS)
    if z < lo:
        return ZOOM_COST_WEIGHTS[lo] * 4.0 ** (lo - z)
    if z > hi:
        return ZOOM_COST_WEIGHTS[hi]
    return ZOOM_COST_WEIGHTS[z]


def _calibration_render_share(z: int) -> float:
    """Core share of the render area of the metatiles the weights came from
    (8x8 up to z17, 16x16 from z18, gutter 1)."""
    m = 8 if z <= 17 else 16
    return (m / (m + 2)) ** 2


def metatile_work(mt: "MetaTile") -> float:
    """Expected render cost of a metatile in weighted core tiles.

    Based on the rendered area including the gutter, not on tile_count: a
    metatile restricted to a few listed or clipped tiles still renders its
    whole extent, and small blocks pay relatively more for their gutter.
    """
    area = mt.render_width_tiles * mt.render_height_tiles
    return zoom_cost_weight(mt.z) * area * _calibration_render_share(mt.z)


# Job-seconds per weighted core tile (= z20 ms/tile·job / 1000), from the same
# Berlin rebuild. Backtests on earlier logs: this prior alone predicts the
# total render time within ~10 %, also for incremental updates.
ETA_PRIOR_JOB_S_PER_UNIT = 0.144
# Share of the total work after which the measured speed counts as much as
# the prior. The first completions come late (several slow low-zoom
# metatiles run at once), so the measured speed alone overshoots badly early.
ETA_PRIOR_BLEND = 0.25


class EtaEstimator:
    """Remaining render time from zoom-weighted work (metatile_work).

    Blends a prior rate with the rate measured so far; the prior dominates
    early, the measurement once a good part of the work is done.
    """

    def __init__(self, total_work: float, start: float) -> None:
        self.total_work = total_work
        self.done_work = 0.0
        self.start = start
        self.job_seconds = 0.0
        self.last_t = start
        self.last_jobs = 0

    def add(self, work: float, now: float, jobs: int) -> None:
        # The interval up to now is credited with the current job count.
        jobs = max(1, jobs)
        self.job_seconds += jobs * max(0.0, now - self.last_t)
        self.last_t, self.last_jobs = now, jobs
        self.done_work += work

    def remaining(self, now: float, jobs: int) -> Optional[float]:
        left = self.total_work - self.done_work
        if self.total_work <= 0:
            return None
        if left <= 0:
            return 0.0
        elapsed = max(0.0, now - self.start)
        job_s = self.job_seconds + self.last_jobs * max(0.0, now - self.last_t)
        avg_jobs = job_s / elapsed if job_s > 0 and elapsed > 0 else float(max(1, jobs))
        rate = ETA_PRIOR_JOB_S_PER_UNIT / max(1.0, avg_jobs)
        if self.done_work > 0 and elapsed > 0:
            k = ETA_PRIOR_BLEND * self.total_work
            measured = elapsed / self.done_work
            rate = (k * rate + self.done_work * measured) / (k + self.done_work)
        return left * rate


def print_progress(
    *,
    zoom: int,
    zmax: int,
    meta_done: int,
    meta_total: int,
    done_tiles: int,
    total_tiles: int,
    elapsed: float,
    jobs: int,
    eta_s: Optional[float] = None,
) -> None:
    """Overwrite a single progress line via carriage return.

    eta_s comes from EtaEstimator; without it the elapsed time is
    extrapolated over the plain tile count.
    """
    global _progress_line_width
    if total_tiles:
        pct = min(100.0, max(0.0, done_tiles * 100.0 / total_tiles))
    else:
        pct = 100.0
    if done_tiles > 0 and done_tiles < total_tiles and elapsed > 0:
        if eta_s is not None:
            left = eta_s
        else:
            left = elapsed * (total_tiles - done_tiles) / done_tiles
        remaining = format_duration(left)
    elif done_tiles >= total_tiles:
        remaining = "0s"
    else:
        remaining = "--"
    info = mem_bytes()
    if info is not None and info[0] > 0:
        used_gb = (info[0] - info[1]) / (1024 ** 3)
        ram_s = f"RAM={used_gb:.1f}GB"
    else:
        ram_s = "RAM=?"
    line = (
        f"{pct:5.1f}%  zoom {zoom}/{zmax}  "
        f"metatiles {meta_done}/{meta_total}  "
        f"tiles {done_tiles}/{total_tiles}  "
        f"jobs={jobs}  "
        f"{ram_s}  "
        f"elapsed {format_duration(elapsed)}  "
        f"remaining {remaining}"
    )
    pad = max(0, _progress_line_width - len(line))
    _progress_line_width = max(_progress_line_width, len(line))
    print(f"\r{line}{' ' * pad}", end="", flush=True)


def finish_progress_line() -> None:
    """End the in-place progress line before normal log output."""
    global _progress_line_width
    if _progress_line_width:
        print(flush=True)
        _progress_line_width = 0


def normalize_tile_format(fmt: str) -> str:
    """Map CLI format aliases to the on-disk extension (webp, jpg, png)."""
    fmt = fmt.lower()
    if fmt == "jpeg":
        return "jpg"
    return fmt


def save_tile_image(
    tile: QImage,
    path: str,
    fmt: str,
    quality: int,
    background: QColor,
) -> None:
    """
    Write one tile to disk.

    JPEG and lossy WebP have no useful alpha here: composite the premultiplied
    ARGB buffer onto the opaque background before encoding. Saving
    ARGB32_Premultiplied directly as JPEG/WebP drops alpha incorrectly and can
    yield flat gray tiles.
    """
    # Write to a temporary name and rename: a worker killed mid-write (RAM
    # emergency, OOM killer, stopped run) must not leave a truncated tile that
    # --resume would accept as done.
    tmp_path = f"{path}.tmp{os.getpid()}"
    if fmt in ("jpg", "webp"):
        opaque = QImage(tile.size(), QImage.Format.Format_RGB888)
        opaque.fill(background.rgb())
        painter = QPainter(opaque)
        painter.drawImage(0, 0, tile)
        painter.end()
        qt_fmt = "WEBP" if fmt == "webp" else "JPEG"
        ok = opaque.save(tmp_path, qt_fmt, quality)
    else:
        ok = tile.save(tmp_path, "PNG")
    if not ok:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        hint = ""
        if fmt == "webp":
            hint = " (Qt WebP plugin missing? install distro qt imageformats)"
        raise RuntimeError(f"Failed to save tile {path} as {fmt}{hint}")
    os.replace(tmp_path, path)


# Layers per render pass. QGIS gives every layer with opacity < 1, a blend mode
# or a paint effect its own offscreen image of the full metatile size and frees
# them only when the job ends: 25 MiB each at 8x8 + gutter 1, and the project
# has ~100 such layers → ~2.5 GiB per worker. Rendering the layer stack in
# groups (bottom first, onto the same painter) frees those images after each
# group; labels follow in a final pass over the labelled layers only. Measured
# on a dense z20 metatile: pixel-identical output, peak +281 MiB instead of
# +2660 MiB, slightly faster. 0 renders the whole stack in one job.
DEFAULT_LAYER_GROUP = 20

_mask_cache: Dict[str, bool] = {}
_mask_fallback_logged = False


def _symbol_uses_masks(symbol) -> bool:
    if symbol is None:
        return False
    for i in range(symbol.symbolLayerCount()):
        layer = symbol.symbolLayer(i)
        if layer is None:
            continue
        if isinstance(layer, QgsMaskMarkerSymbolLayer):
            return True
        masks = layer.masks() if hasattr(layer, "masks") else None
        if masks:
            return True
        if _symbol_uses_masks(layer.subSymbol()):
            return True
    return False


def layer_uses_masks(layer) -> bool:
    """True if the layer takes part in selective masking (label or symbol masks).

    Mask images span the whole layer stack, so such projects must render in
    one job. Cached per layer id.
    """
    lid = layer.id()
    cached = _mask_cache.get(lid)
    if cached is not None:
        return cached
    uses = False
    if isinstance(layer, QgsVectorLayer):
        labeling = layer.labeling() if layer.labelsEnabled() else None
        if labeling is not None:
            try:
                for provider in labeling.subProviders():
                    settings = labeling.settings(provider)
                    if settings is None:
                        continue
                    # Keep the format alive: mask() points into it, and QGIS 4.4 crashes otherwise.
                    text_format = settings.format()
                    if text_format.mask().enabled():
                        uses = True
                        break
            except Exception:  # noqa: BLE001 — be conservative on API surprises
                uses = True
        renderer = layer.renderer()
        if not uses and renderer is not None:
            try:
                uses = any(
                    _symbol_uses_masks(sym)
                    for sym in renderer.symbols(QgsRenderContext())
                )
            except Exception:  # noqa: BLE001
                uses = True
    _mask_cache[lid] = uses
    return uses


def layer_has_labels(layer) -> bool:
    """Layers that place labels or diagrams (drawn by the labeling engine)."""
    if not isinstance(layer, QgsVectorLayer):
        return False
    if layer.labelsEnabled() and layer.labeling() is not None:
        return True
    return bool(layer.diagramsEnabled())


def render_passes(
    layers: Sequence, layer_group: int, draw_labels: bool
) -> List[Tuple[list, bool, bool]]:
    """Render passes as (layers top-first, draw labels, labels only).

    Passes run in list order onto the same image: bottom group first, the
    labels pass last. Shadow layers (shadow_pass.is_shadow_layer) get a pass
    of their own; run them with run_render_pass. Falls back to a single job
    (QGIS draws the effects itself) when grouping is off or a layer uses
    selective masking.
    """
    global _mask_fallback_logged
    layers = list(layers)
    if layer_group <= 0 or len(layers) <= layer_group:
        return [(layers, draw_labels, False)]
    masked = [layer.name() for layer in layers if layer_uses_masks(layer)]
    if masked:
        if not _mask_fallback_logged:
            _mask_fallback_logged = True
            log(
                "WARN",
                "Selective masking in use ("
                + ", ".join(masked[:5])
                + ("…" if len(masked) > 5 else "")
                + "); rendering each metatile in one job (more memory).",
            )
        return [(layers, draw_labels, False)]
    passes: List[Tuple[list, bool, bool]] = []
    group: list = []  # bottom-up
    for layer in layers[::-1]:
        if shadow_pass.is_shadow_layer(layer):
            # own pass, drawn by run_render_pass via shadow_pass
            if group:
                passes.append((group[::-1], False, False))
                group = []
            passes.append(([layer], False, False))
            continue
        group.append(layer)
        if len(group) >= layer_group:
            passes.append((group[::-1], False, False))
            group = []
    if group:
        passes.append((group[::-1], False, False))
    if draw_labels:
        labelled = [layer for layer in layers if layer_has_labels(layer)]
        if labelled:
            passes.append((labelled, True, True))
    return passes


def run_render_pass(
    settings: QgsMapSettings,
    painter: QPainter,
    *,
    before_start=None,
    after_finish=None,
    wait_events: bool = False,
) -> None:
    """Render one pass of render_passes() onto painter.

    A pass holding a single shadow layer is drawn by shadow_pass (the hooks
    are not called for it, there is no render job)."""
    pass_layers = settings.layers()
    if (
        len(pass_layers) == 1
        and not settings.testFlag(Qgis.MapSettingsFlag.DrawLabeling)
        and shadow_pass.is_shadow_layer(pass_layers[0])
    ):
        shadow_pass.draw_shadow_layer(painter, settings, pass_layers[0])
        return
    job = QgsMapRendererCustomPainterJob(settings, painter)
    if before_start is not None:
        before_start(job)
    job.start()
    if wait_events:
        # Queued layerRendered signals are only delivered if the event loop runs.
        job.waitForFinishedWithEventLoop()
    else:
        job.waitForFinished()
    if after_finish is not None:
        after_finish(job)
    del job


def _pass_settings(
    settings_template: QgsMapSettings,
    layers: Sequence,
    extent_3857: QgsRectangle,
    size: QSize,
    crs_3857: QgsCoordinateReferenceSystem,
    background: QColor,
    *,
    draw_labels: bool,
    labels_only: bool,
) -> QgsMapSettings:
    settings = QgsMapSettings(settings_template)
    settings.setDestinationCrs(crs_3857)
    settings.setLayers(list(layers))
    settings.setExtent(extent_3857)
    settings.setOutputSize(size)
    settings.setBackgroundColor(background)
    settings.setFlag(Qgis.MapSettingsFlag.DrawLabeling, draw_labels)
    settings.setFlag(Qgis.MapSettingsFlag.SkipSymbolRendering, labels_only)
    # fromMapSettings copies expressionContext() as-is and does not add
    # mapSettingsScope. Without it @map_scale is NULL → label FontOpacity
    # CASE WHEN @map_scale < 2000 … always hits ELSE (full opacity).
    context = QgsExpressionContext(settings.expressionContext())
    context.appendScope(QgsExpressionContextUtils.mapSettingsScope(settings))
    settings.setExpressionContext(context)
    return settings


# Renderers that can draw where a layer has no features in the extent.
_DRAWS_WITHOUT_FEATURES = {"invertedPolygonRenderer"}
# Upper bound for the presence check. At z19/z20 it takes ~40 ms; on large
# low-zoom extents it can take seconds, then rendering every layer is cheaper.
PRESENCE_TIMEOUT_MS = 300
# Below this zoom the check rarely finishes in time and few layers are empty
# (benchmark: z17/z18 got slower, z19 −16 %, z20 −40 %), so it is skipped.
PRESENCE_MIN_ZOOM = 19


# Cell size of the presence grid (EPSG:3857 metres). A metatile is 0.7 km (z20,
# 16x16 + gutter) to 12 km (z15, 8x8 + gutter) wide, so a cell is a small part
# of it while Berlin still needs only ~10^5 cells.
PRESENCE_GRID_CELL_M = 250.0
# The grid covers the rendered metatiles plus this margin, for symbols that
# reach in from outside (renderer.modifyRequestExtent). Wider requests fall
# back to rendering the layer.
PRESENCE_GRID_MARGIN_M = 1000.0


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


GridKey = Tuple[str, str, str, str]


def presence_grid_key(source: str) -> Optional[GridKey]:
    """(schema, table, geometry column, filter) of a Postgres layer in EPSG:3857."""
    uri = QgsDataSourceUri(source)
    if not uri.table() or not uri.geometryColumn():
        return None
    try:
        srid = int(uri.srid()) if uri.srid() else 3857
    except ValueError:
        return None
    if srid != 3857:
        return None
    return (uri.schema() or "public", uri.table(), uri.geometryColumn(), uri.sql() or "")


def _project_postgres_sources(project_path: str) -> List[str]:
    """Datasource strings of all Postgres layers in a .qgs/.qgz (no QGIS needed)."""
    import xml.etree.ElementTree as ET  # noqa: PLC0415
    import zipfile  # noqa: PLC0415

    if project_path.lower().endswith(".qgz"):
        with zipfile.ZipFile(project_path) as zf:
            name = next(n for n in zf.namelist() if n.lower().endswith(".qgs"))
            root = ET.fromstring(zf.read(name))
    else:
        root = ET.parse(project_path).getroot()
    sources = []
    for layer in root.iter("maplayer"):
        if (layer.findtext("provider") or "") == "postgres":
            sources.append(layer.findtext("datasource") or "")
    return sources


def metatiles_extent_3857(metas: Sequence[MetaTile]) -> Tuple[float, float, float, float]:
    rects = [metatile_extent_3857(mt) for mt in metas]
    return (
        min(r.xMinimum() for r in rects),
        min(r.yMinimum() for r in rects),
        max(r.xMaximum() for r in rects),
        max(r.yMaximum() for r in rects),
    )


def build_presence_grid(
    project_path: str,
    extent_3857: Tuple[float, float, float, float],
    *,
    cell: float = PRESENCE_GRID_CELL_M,
    margin: float = PRESENCE_GRID_MARGIN_M,
    log_info: bool = False,
) -> Optional[dict]:
    """Which layer filters have features in which grid cell.

    One query per table: every feature marks the cells its bounding box
    touches, with one flag per layer filter on that table. QGIS fetches a
    feature when its bounding box meets the request extent, so a layer whose
    filter has no flag in any cell of the (widened) request extent draws
    nothing there and can be skipped without changing a pixel.

    Returns a picklable dict (sent to the workers) or None if the database is
    unreachable. Tables whose query fails are left out (their layers render).
    """
    try:
        import psycopg2  # noqa: PLC0415 — optional dependency

        conn = psycopg2.connect(dbname=DB_NAME, user=DB_USER, host=DB_HOST, port=DB_PORT)
        conn.autocommit = True
    except Exception as exc:  # noqa: BLE001
        if log_info:
            log("WARN", f"Presence grid disabled ({exc}).")
        return None
    start = time.time()
    keys: Dict[GridKey, int] = {}
    by_table: Dict[Tuple[str, str, str], List[GridKey]] = {}
    for source in _project_postgres_sources(project_path):
        key = presence_grid_key(source)
        if key is None or key in keys:
            continue
        keys[key] = -1
        by_table.setdefault(key[:3], []).append(key)
    xmin, ymin, xmax, ymax = extent_3857
    cx0 = math.floor((xmin - margin) / cell)
    cy0 = math.floor((ymin - margin) / cell)
    cx1 = math.floor((xmax + margin) / cell)
    cy1 = math.floor((ymax + margin) / cell)
    env = (
        f"ST_MakeEnvelope({cx0 * cell!r}, {cy0 * cell!r}, "
        f"{(cx1 + 1) * cell!r}, {(cy1 + 1) * cell!r}, 3857)"
    )
    cells: Dict[Tuple[int, int], int] = {}
    bits: Dict[GridKey, int] = {}
    failed: List[str] = []
    for (schema, table, geom_col), table_keys in by_table.items():
        geom = _quote_ident(geom_col)
        flags = ", ".join(
            f"bool_or(COALESCE(({k[3]}), false))" if k[3] else "true"
            for k in table_keys
        )
        sql = (
            f"SELECT cx, cy, {flags} FROM "
            f"(SELECT * FROM {_quote_ident(schema)}.{_quote_ident(table)} "
            f"WHERE {geom} && {env}) f "
            f"CROSS JOIN LATERAL generate_series("
            f"GREATEST(floor(ST_XMin(f.{geom}) / {cell!r})::int, {cx0}), "
            f"LEAST(floor(ST_XMax(f.{geom}) / {cell!r})::int, {cx1})) cx "
            f"CROSS JOIN LATERAL generate_series("
            f"GREATEST(floor(ST_YMin(f.{geom}) / {cell!r})::int, {cy0}), "
            f"LEAST(floor(ST_YMax(f.{geom}) / {cell!r})::int, {cy1})) cy "
            f"GROUP BY cx, cy"
        )
        try:
            with conn.cursor() as cur:
                cur.execute(sql)
                rows = cur.fetchall()
        except Exception as exc:  # noqa: BLE001
            failed.append(f"{table} ({str(exc).splitlines()[0]})")
            continue
        base = len(bits)
        for i, k in enumerate(table_keys):
            bits[k] = base + i
        for row in rows:
            mask = 0
            for i, flag in enumerate(row[2:]):
                if flag:
                    mask |= 1 << (base + i)
            if mask:
                c = (row[0], row[1])
                cells[c] = cells.get(c, 0) | mask
    conn.close()
    if log_info:
        log(
            "INFO",
            f"Presence grid: {len(bits)} layer filters on {len(by_table) - len(failed)} "
            f"tables, {len(cells)} non-empty {cell:g} m cells, "
            f"built in {time.time() - start:.1f}s.",
        )
        if failed:
            log("WARN", "Presence grid skipped tables: " + "; ".join(failed[:5]))
    return {
        "cell": cell,
        "bounds": (cx0, cy0, cx1, cy1),
        "bits": bits,
        "cells": cells,
    }


class LayerPresence:
    """Which layers have any feature in a metatile's request extent.

    Most layers are empty in a given metatile (e.g. the copies per OSM
    "layer" value), yet each still costs a query and a render job, and layers
    with opacity or effects a full-size offscreen image (measured: 87 % of
    layer renders empty, 30 % of render time at z19/z20). Two checks, both
    using each layer's request extent widened exactly like QGIS does
    (renderer.modifyRequestExtent, for symbols reaching in from outside), so
    skipping a layer never drops a pixel QGIS would have drawn:

    - the presence grid (build_presence_grid, built once per run): at every
      zoom, no database round trip;
    - from PRESENCE_MIN_ZOOM on, one batched EXISTS query per metatile for
      the layers the grid kept (exact extent instead of grid cells).

    Any problem (no psycopg2, no connection, timeout, unsupported layer)
    falls back to rendering the layer.
    """

    def __init__(
        self, layers: Sequence, *, log_info: bool = False, grid: Optional[dict] = None
    ) -> None:
        self.conn = None
        self.checks: Dict[str, Tuple[str, str, int]] = {}
        self.grid = grid
        self.grid_bits: Dict[str, int] = {}
        if grid is not None:
            for layer in layers:
                if layer.providerType() != "postgres" or not isinstance(layer, QgsVectorLayer):
                    continue
                renderer = layer.renderer()
                if renderer is None or renderer.type() in _DRAWS_WITHOUT_FEATURES:
                    continue
                key = presence_grid_key(layer.source())
                bit = grid["bits"].get(key) if key is not None else None
                if bit is not None:
                    self.grid_bits[layer.id()] = bit
            if log_info:
                log(
                    "INFO",
                    f"Presence grid covers {len(self.grid_bits)} of {len(layers)} layers.",
                )
        try:
            import psycopg2  # noqa: PLC0415 — optional dependency

            self._query_canceled = psycopg2.errors.QueryCanceled
            self.conn = psycopg2.connect(
                dbname=DB_NAME, user=DB_USER, host=DB_HOST, port=DB_PORT
            )
            self.conn.autocommit = True
            with self.conn.cursor() as cur:
                cur.execute(f"SET statement_timeout = {int(PRESENCE_TIMEOUT_MS)}")
        except Exception as exc:  # noqa: BLE001
            self.conn = None
            if log_info:
                log("WARN", f"Empty-layer check disabled ({exc}); rendering all layers.")
            return
        for layer in layers:
            if layer.providerType() != "postgres" or not isinstance(layer, QgsVectorLayer):
                continue
            renderer = layer.renderer()
            if renderer is None or renderer.type() in _DRAWS_WITHOUT_FEATURES:
                continue
            uri = QgsDataSourceUri(layer.source())
            if not uri.table() or not uri.geometryColumn():
                continue
            table = f"{_quote_ident(uri.schema() or 'public')}.{_quote_ident(uri.table())}"
            try:
                srid = int(uri.srid()) if uri.srid() else 3857
            except ValueError:
                srid = 3857
            where = f" AND ({uri.sql()})" if uri.sql() else ""
            self.checks[layer.id()] = (
                f"SELECT 1 FROM {table} WHERE {_quote_ident(uri.geometryColumn())} && ",
                where,
                srid,
            )

    @property
    def enabled(self) -> bool:
        return (self.conn is not None and bool(self.checks)) or bool(self.grid_bits)

    @property
    def has_grid(self) -> bool:
        return bool(self.grid_bits)

    def _grid_mask(self, rect: QgsRectangle, cache: dict) -> Optional[int]:
        """OR of all cell masks the rectangle touches; None if outside the grid."""
        cell = self.grid["cell"]
        bx0, by0, bx1, by1 = self.grid["bounds"]
        cx0 = math.floor(rect.xMinimum() / cell)
        cy0 = math.floor(rect.yMinimum() / cell)
        cx1 = math.floor(rect.xMaximum() / cell)
        cy1 = math.floor(rect.yMaximum() / cell)
        if cx0 < bx0 or cy0 < by0 or cx1 > bx1 or cy1 > by1:
            return None
        span = (cx0, cy0, cx1, cy1)
        mask = cache.get(span)
        if mask is None:
            cells = self.grid["cells"]
            mask = 0
            for cx in range(cx0, cx1 + 1):
                for cy in range(cy0, cy1 + 1):
                    mask |= cells.get((cx, cy), 0)
            cache[span] = mask
        return mask

    def filter(
        self, layers: Sequence, settings: QgsMapSettings, *, query_db: bool = True
    ) -> Optional[list]:
        """Layers with features (plus all unchecked ones), or None to render all."""
        if not self.enabled:
            return None
        context = QgsRenderContext.fromMapSettings(settings)
        extent = settings.extent()
        layers = list(layers)
        if self.grid_bits:
            cache: dict = {}
            kept = []
            for layer in layers:
                bit = self.grid_bits.get(layer.id())
                if bit is not None:
                    rect = QgsRectangle(extent)
                    layer.renderer().modifyRequestExtent(rect, context)
                    mask = self._grid_mask(rect, cache)
                    if mask is not None and not (mask >> bit) & 1:
                        continue
                kept.append(layer)
            layers = kept
        if not query_db or self.conn is None or not self.checks:
            return layers
        exprs: List[str] = []
        index: Dict[str, int] = {}
        slots: List[Optional[int]] = []
        for layer in layers:
            check = self.checks.get(layer.id())
            if check is None:
                slots.append(None)
                continue
            rect = QgsRectangle(extent)
            layer.renderer().modifyRequestExtent(rect, context)
            envelope = (
                f"ST_MakeEnvelope({rect.xMinimum()!r}, {rect.yMinimum()!r}, "
                f"{rect.xMaximum()!r}, {rect.yMaximum()!r}, 3857)"
            )
            if check[2] != 3857:
                envelope = f"ST_Transform({envelope}, {check[2]})"
            expr = f"EXISTS ({check[0]}{envelope}{check[1]})"
            if expr not in index:
                index[expr] = len(exprs)
                exprs.append(expr)
            slots.append(index[expr])
        if not exprs:
            return layers
        try:
            with self.conn.cursor() as cur:
                cur.execute("SELECT " + ", ".join(exprs))
                row = cur.fetchone()
        except self._query_canceled:
            return layers
        except Exception:  # noqa: BLE001 — e.g. lost connection: render everything
            try:
                self.conn.close()
            except Exception:  # noqa: BLE001
                pass
            self.conn = None
            return layers
        return [layer for layer, slot in zip(layers, slots) if slot is None or row[slot]]


def render_metatile_image(
    settings_template: QgsMapSettings,
    layers: Sequence,
    mt: MetaTile,
    crs_3857: QgsCoordinateReferenceSystem,
    background: QColor,
    *,
    layer_group: int = DEFAULT_LAYER_GROUP,
    presence: Optional[LayerPresence] = None,
    before_start=None,
    after_finish=None,
    wait_events: bool = False,
) -> QImage:
    """Render the metatile including gutter. Hooks run once per render pass."""
    extent_3857 = metatile_extent_3857(mt)
    width_px = mt.render_width_tiles * TILE_SIZE_PX
    height_px = mt.render_height_tiles * TILE_SIZE_PX
    size = QSize(width_px, height_px)

    image = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
    if image.isNull():
        raise RuntimeError(
            f"Failed to allocate render buffer {width_px}×{height_px} px for "
            f"z{mt.z} x{mt.rx0}-{mt.rx1} y{mt.ry0}-{mt.ry1} "
            f"(out of memory?). Try a smaller --metatile."
        )
    image.fill(background)
    painter = QPainter()
    if not painter.begin(image):
        raise RuntimeError(
            f"QPainter.begin failed for {width_px}×{height_px} px "
            f"(z{mt.z} x{mt.rx0}-{mt.rx1} y{mt.ry0}-{mt.ry1})."
        )
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    draw_labels = settings_template.testFlag(Qgis.MapSettingsFlag.DrawLabeling)
    transparent = QColor(0, 0, 0, 0)
    query_db = mt.z >= PRESENCE_MIN_ZOOM
    if presence is not None and (query_db or presence.has_grid):
        probe = _pass_settings(
            settings_template,
            layers,
            extent_3857,
            size,
            crs_3857,
            background,
            draw_labels=draw_labels,
            labels_only=False,
        )
        present = presence.filter(layers, probe, query_db=query_db)
        if present is not None:
            layers = present
    try:
        for i, (pass_layers, pass_labels, labels_only) in enumerate(
            render_passes(layers, layer_group, draw_labels)
        ):
            # The job paints its background colour first; later passes must
            # not cover what earlier passes drew.
            settings = _pass_settings(
                settings_template,
                pass_layers,
                extent_3857,
                size,
                crs_3857,
                background if i == 0 else transparent,
                draw_labels=pass_labels,
                labels_only=labels_only,
            )
            run_render_pass(
                settings,
                painter,
                before_start=before_start,
                after_finish=after_finish,
                wait_events=wait_events,
            )
    finally:
        painter.end()
    return image


def write_metatile_tiles(
    image: QImage,
    mt: MetaTile,
    out_dir: str,
    fmt: str,
    quality: int,
    background: QColor,
) -> int:
    """Write the core tiles of a rendered metatile; the gutter is discarded."""
    written = 0
    for ty in range(mt.y0, mt.y1 + 1):
        for tx in range(mt.x0, mt.x1 + 1):
            if not mt.writes(tx, ty):
                continue
            px = (tx - mt.rx0) * TILE_SIZE_PX
            py = (ty - mt.ry0) * TILE_SIZE_PX
            tile = image.copy(px, py, TILE_SIZE_PX, TILE_SIZE_PX)
            tile_dir = os.path.join(out_dir, str(mt.z), str(tx))
            os.makedirs(tile_dir, exist_ok=True)
            path = os.path.join(tile_dir, f"{ty}.{fmt}")
            save_tile_image(tile, path, fmt, quality, background)
            written += 1
    return written


def render_metatile(
    settings_template: QgsMapSettings,
    layers: Sequence,
    mt: MetaTile,
    out_dir: str,
    fmt: str,
    quality: int,
    crs_3857: QgsCoordinateReferenceSystem,
    background: QColor,
    *,
    layer_group: int = DEFAULT_LAYER_GROUP,
    presence: Optional[LayerPresence] = None,
    before_start=None,
    after_finish=None,
    wait_events: bool = False,
) -> int:
    image = render_metatile_image(
        settings_template,
        layers,
        mt,
        crs_3857,
        background,
        layer_group=layer_group,
        presence=presence,
        before_start=before_start,
        after_finish=after_finish,
        wait_events=wait_events,
    )
    return write_metatile_tiles(image, mt, out_dir, fmt, quality, background)


DYNAMIC_JOBS_FALLBACK = 2
# Smallest metatile core the governor may fall back to with a single worker.
# Gutter overhead grows as cores shrink: 1.6x at 8, 2.3x at 4, 4x at 2 (gutter 1).
MIN_METATILE = 2
# Worker recycling. After each metatile a worker calls malloc_trim(0): glibc
# otherwise keeps freed heap (measured: +258 MiB over 14 z20 metatiles without,
# a flat ~765 MiB with trim). So a worker is replaced only when its RSS after a
# metatile has grown this much over its RSS right after loading the project,
# or after WORKER_MAX_METAS metatiles; the replacement loads the project while
# the old worker keeps rendering.
WORKER_RECYCLE_GROWTH = 512 * 1024 * 1024
WORKER_MAX_METAS = 150
# Without malloc_trim (non-glibc platforms) freed heap is not returned: recycle often.
WORKER_MAX_METAS_NO_TRIM = 20
WORKER_OOM_SCORE_ADJ = 700
# Wait this long before treating an exited worker as crashed, so results
# still travelling through the queue can be accounted for first.
DEAD_GRACE_S = 2.0
# Last resort: bail out instead of spinning if all bookkeeping is empty but
# tiles are still missing.
STUCK_TIMEOUT_S = 120.0
# How often a worker samples its own RSS while rendering (peak per metatile).
WORKER_RSS_SAMPLE_S = 0.1
_WORKER_SENTINEL = None


def parse_jobs_arg(value: str):
    """Return 'dynamic' or an int >= 1."""
    raw = str(value).strip().lower()
    if raw == "dynamic":
        return "dynamic"
    try:
        n = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "use 'dynamic' or an integer >= 1"
        ) from exc
    if n < 1:
        raise argparse.ArgumentTypeError("use 'dynamic' or an integer >= 1")
    return n


_PARTIAL_TILE_RE = re.compile(r"\.(?:webp|png|jpg)\.tmp\d+$")


def remove_partial_tiles(out_dir: str, zmin: int, zmax: int) -> int:
    """Delete temp files left by workers killed while saving (see save_tile_image)."""
    removed = 0
    for z in range(zmin, zmax + 1):
        zdir = os.path.join(out_dir, str(z))
        if not os.path.isdir(zdir):
            continue
        for xdir in os.scandir(zdir):
            if not xdir.is_dir():
                continue
            for entry in os.scandir(xdir.path):
                if _PARTIAL_TILE_RE.search(entry.name):
                    try:
                        os.remove(entry.path)
                        removed += 1
                    except OSError:
                        pass
    return removed


def metatile_tiles_present(mt: MetaTile, out_dir: str, fmt: str) -> bool:
    """True when every core tile of this metatile is already a non-empty file."""
    for ty in range(mt.y0, mt.y1 + 1):
        for tx in range(mt.x0, mt.x1 + 1):
            if not mt.writes(tx, ty):
                continue
            path = os.path.join(out_dir, str(mt.z), str(tx), f"{ty}.{fmt}")
            if not os.path.isfile(path) or os.path.getsize(path) <= 0:
                return False
    return True


def zoom_totals(metas: Sequence[MetaTile]) -> Dict[int, Tuple[int, int]]:
    """z → (metatile count, core tile count)."""
    out: Dict[int, List[int]] = {}
    for mt in metas:
        pair = out.setdefault(mt.z, [0, 0])
        pair[0] += 1
        pair[1] += mt.tile_count
    return {z: (c[0], c[1]) for z, c in out.items()}


@dataclass
class ZoomTracker:
    expected: Dict[int, Tuple[int, int]]
    metas_done: Dict[int, int] = field(default_factory=dict)
    tiles_done: Dict[int, int] = field(default_factory=dict)
    t_first: Dict[int, float] = field(default_factory=dict)
    t_last: Dict[int, float] = field(default_factory=dict)
    jobs_integral: Dict[int, float] = field(default_factory=dict)
    last_t: Dict[int, float] = field(default_factory=dict)
    last_jobs: Dict[int, int] = field(default_factory=dict)
    logged: set = field(default_factory=set)

    def _acc_jobs(self, z: int, now: float, jobs: int) -> None:
        prev_t = self.last_t.get(z)
        prev_j = self.last_jobs.get(z, jobs)
        if prev_t is not None:
            self.jobs_integral[z] = self.jobs_integral.get(z, 0.0) + prev_j * (
                now - prev_t
            )
        self.last_t[z] = now
        self.last_jobs[z] = jobs

    def add(self, z: int, tile_count: int, now: float, jobs: int) -> Optional[int]:
        """Record a finished metatile. Return z if this zoom just completed."""
        if z not in self.t_first:
            self.t_first[z] = now
        self._acc_jobs(z, now, jobs)
        self.metas_done[z] = self.metas_done.get(z, 0) + 1
        self.tiles_done[z] = self.tiles_done.get(z, 0) + tile_count
        self.t_last[z] = now
        # Completion is tracked by tiles, not metatiles: a metatile may be
        # split into smaller blocks under memory pressure, but the core tiles
        # of a zoom are always the same set.
        _need_m, need_t = self.expected.get(z, (0, 0))
        if z not in self.logged and need_t and self.tiles_done[z] >= need_t:
            self.logged.add(z)
            return z
        return None

    def log_if_done(self, z: int) -> None:
        need_m, need_t = self.expected[z]
        duration = max(0.0, self.t_last[z] - self.t_first[z])
        tiles = self.tiles_done.get(z, need_t)
        metas = self.metas_done.get(z, need_m)
        if duration > 0:
            avg_jobs = self.jobs_integral.get(z, 0.0) / duration
            if tiles:
                # Wall-clock throughput vs. job-normalized cost (avoids
                # looking "faster" just because more workers ran).
                ms_tile = 1000.0 * duration / tiles
                ms_tile_job = ms_tile * avg_jobs
                per = f"{ms_tile:.0f} ms/tile, {ms_tile_job:.0f} ms/tile·job"
            else:
                per = "--"
        else:
            avg_jobs = float(self.last_jobs.get(z, 1))
            per = "--"
        finish_progress_line()
        log(
            "INFO",
            f"z{z} done: {metas} metatiles, {tiles} tiles, "
            f"{format_duration(duration)} ({per}), avg jobs {avg_jobs:.1f}",
        )


def collect_metatiles(
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
    zmin: int,
    zmax: int,
    metatile: "MetatileSizes | int",
    gutter: int,
    *,
    inside: bool = False,
) -> Tuple[List[MetaTile], int]:
    """All metatiles in the zoom range plus total core tile count.

    With inside=True only tiles fully contained in the bbox are kept. Edge
    metatiles shrink to that core; their gutter is still rendered and discarded.
    """
    sizes = MetatileSizes.parse(metatile)
    metas: List[MetaTile] = []
    total_tiles = 0
    for z in range(zmin, zmax + 1):
        if inside:
            covered = tile_range_for_bbox(xmin, ymin, xmax, ymax, z)
            tr = tile_range_inside_bbox(xmin, ymin, xmax, ymax, z)
            dropped = covered.count - tr.count
            if tr.count == 0:
                log(
                    "INFO",
                    f"z{z}: no tile lies fully inside the bbox "
                    f"({covered.count} overlapping tile(s) skipped).",
                )
            elif dropped > 0:
                log(
                    "INFO",
                    f"z{z}: skipping {dropped} edge tile(s) that are not fully "
                    f"inside the bbox ({tr.count} kept).",
                )
        else:
            tr = tile_range_for_bbox(xmin, ymin, xmax, ymax, z)
        zoom_metas = iter_metatiles(tr, z, sizes.at(z), gutter)
        metas.extend(zoom_metas)
        total_tiles += sum(m.tile_count for m in zoom_metas)
    return hilbert_sort_metatiles(metas), total_tiles


def read_tile_list(path: str) -> Set[Tuple[int, int, int]]:
    """Tiles from a text file, one per line: "z/x/y" or "z x y" (# comments)."""
    tiles: Set[Tuple[int, int, int]] = set()
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            parts = re.split(r"[/\s,]+", line)
            if len(parts) != 3:
                raise ValueError(f"{path}:{n}: expected z/x/y, got {line!r}")
            z, x, y = (int(p) for p in parts)
            tiles.add((z, x, y))
    return tiles


def restrict_to_tiles(
    metas: Sequence[MetaTile], tiles: Set[Tuple[int, int, int]], whole: bool = False
) -> Tuple[List[MetaTile], int]:
    """Keep the metatiles that contain listed tiles; they write only those.

    With whole=True a metatile is kept when its render extent (core plus
    gutter) contains a listed tile, and it writes all its core tiles: a
    change in the gutter can move labels anywhere in the metatile.

    Returns the kept metatiles and the number of listed tiles outside every
    metatile (outside the bbox or the zoom range).
    """
    by_z: Dict[int, Set[Tuple[int, int]]] = {}
    for z, x, y in tiles:
        by_z.setdefault(z, set()).add((x, y))
    kept: List[MetaTile] = []
    used = 0
    for mt in metas:
        cand = by_z.get(mt.z)
        if not cand:
            continue
        # Look up the metatile's own tiles in the list. Scanning the whole list for
        # every metatile would take hours with a list of millions of tiles.
        only = frozenset(
            (x, y)
            for x in range(mt.x0, mt.x1 + 1)
            for y in range(mt.y0, mt.y1 + 1)
            if (x, y) in cand
        )
        if whole and not only:
            # listed tile in the gutter ring (render extent minus core)?
            ring = (
                (x, y)
                for y in range(mt.ry0, mt.ry1 + 1)
                for x in (range(mt.rx0, mt.rx1 + 1) if not mt.y0 <= y <= mt.y1 else
                          [*range(mt.rx0, mt.x0), *range(mt.x1 + 1, mt.rx1 + 1)])
            )
            if any(t in cand for t in ring):
                kept.append(mt)
            continue
        if only:
            kept.append(
                MetaTile(mt.z, mt.x0, mt.x1, mt.y0, mt.y1, mt.rx0, mt.rx1, mt.ry0, mt.ry1, None if whole else only)
            )
            used += len(only)
    return kept, len(tiles) - used


@dataclass
class RenderContext:
    app: QgsApplication
    layers: list
    base_settings: QgsMapSettings
    crs_3857: QgsCoordinateReferenceSystem
    background: QColor
    clip: Optional["map_clip.ClipInfo"] = None


# Fixed cost of one render job in tile areas (layer setup, queries); keeps
# the block split from shattering dense areas into many tiny blocks.
BLOCK_OVERHEAD_TILES = 4.0
MIN_BLOCK = 2


def _block(mt: MetaTile, x0: int, x1: int, y0: int, y1: int, gutter: int,
           only: FrozenSet[Tuple[int, int]]) -> MetaTile:
    max_xy = 2**mt.z - 1
    return MetaTile(
        mt.z, x0, x1, y0, y1,
        max(0, x0 - gutter), min(max_xy, x1 + gutter),
        max(0, y0 - gutter), min(max_xy, y1 + gutter),
        only,
    )


def adaptive_blocks(mt: MetaTile, gutter: int, min_block: int = MIN_BLOCK) -> List[MetaTile]:
    """Cover the listed tiles (mt.only) of a metatile with the cheapest blocks.

    Quadtree: a block is rendered as a whole (cost: render area incl. gutter
    plus BLOCK_OVERHEAD_TILES) or split into quadrants that contain listed
    tiles, whichever is cheaper. Only listed tiles are written. This needs a
    style whose rendering does not depend on the render extent (textures with
    clip_to_extent off), otherwise the tiles differ from their neighbours.
    """
    if mt.only is None:
        return [mt]

    def solve(x0: int, x1: int, y0: int, y1: int, only) -> Tuple[float, List[MetaTile]]:
        w, h = x1 - x0 + 1, y1 - y0 + 1
        whole = (w + 2 * gutter) * (h + 2 * gutter) + BLOCK_OVERHEAD_TILES
        if max(w, h) <= min_block:
            return whole, [_block(mt, x0, x1, y0, y1, gutter, only)]
        xm = x0 + (w + 1) // 2 - 1 if w > 1 else x1
        ym = y0 + (h + 1) // 2 - 1 if h > 1 else y1
        split_cost, split_blocks = 0.0, []
        for qx0, qx1 in ((x0, xm), (xm + 1, x1)):
            for qy0, qy1 in ((y0, ym), (ym + 1, y1)):
                if qx0 > qx1 or qy0 > qy1:
                    continue
                q = frozenset(t for t in only if qx0 <= t[0] <= qx1 and qy0 <= t[1] <= qy1)
                if q:
                    c, b = solve(qx0, qx1, qy0, qy1, q)
                    split_cost += c
                    split_blocks += b
        if split_cost < whole:
            return split_cost, split_blocks
        return whole, [_block(mt, x0, x1, y0, y1, gutter, only)]

    return solve(mt.x0, mt.x1, mt.y0, mt.y1, mt.only)[1]


def load_db_clip() -> Optional["map_clip.ClipInfo"]:
    """Boundary clip from public.render_clip, or None (no clip set)."""
    return map_clip.load_clip(DB_NAME, DB_USER, DB_HOST, DB_PORT)


def init_render_context(
    project_path: str,
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
    dpi: int,
    background: QColor,
    *,
    log_info: bool,
    clip: Any = "auto",
) -> RenderContext:
    """Load the QGIS project and build MapSettings shared by sequential and worker paths.

    clip: "auto" reads the boundary clip from the database, None renders
    without clip, a ClipInfo (or its dict) uses that clip. With a clip the
    fade layer is drawn on top of all project layers (with clip.line the
    dash-dot boundary line above it).
    """
    QgsApplication.setPrefixPath("/usr", True)
    app = QgsApplication([], False)
    app.initQgis()
    install_qt_message_filter()

    project = QgsProject.instance()
    if not project.read(project_path):
        app.exitQgis()
        raise RuntimeError(f"Failed to read project: {project_path}")

    layers = collect_visible_layers(project)
    unclipped, effect_kept = unclip_pattern_symbols(layers)
    if log_info and (unclipped or effect_kept):
        log(
            "INFO",
            f"Pattern symbols drawn unclipped, independent of the render extent "
            f"({unclipped}; {effect_kept} with paint effects stay clipped).",
        )
    clipped = localize_shapeburst_layers(layers)
    if log_info and clipped:
        log(
            "INFO",
            f"Shapeburst symbols clipped to the map extent ({clipped}).",
        )
    tuned = 0
    for layer in layers:
        try:
            if tune_postgres_layer(layer):
                tuned += 1
        except Exception as exc:  # noqa: BLE001
            if log_info:
                log("WARN", f"Could not tune datasource of {layer.name()}: {exc}")
    valid = sum(1 for layer in layers if layer.isValid())
    if log_info and tuned:
        log(
            "INFO",
            f"Postgres providers: estimatedmetadata=true, "
            f"checkPrimaryKeyUnicity=0 ({tuned} layers).",
        )
    if log_info:
        log("INFO", f"Loaded project with {valid} visible layer(s).")
    if valid == 0:
        app.exitQgis()
        raise RuntimeError(
            "No valid visible layers — check PGUSER/PGPASSFILE and DB connectivity."
        )

    # Symbols/textures use @project_folder + '/symbols/...' — MapSettings needs the
    # project expression context or data-defined SVG/raster paths stay empty (QGIS "?").
    project_dir = project.absolutePath()
    if project_dir and not project.presetHomePath():
        project.setPresetHomePath(project_dir)

    project_crs = project.crs()
    crs_3857 = QgsCoordinateReferenceSystem("EPSG:3857")
    if not project_crs.isValid():
        app.exitQgis()
        raise RuntimeError("Project CRS is invalid.")
    if project_crs.authid() != "EPSG:3857":
        app.exitQgis()
        raise RuntimeError(
            f"Project CRS is {project_crs.authid()}; expected EPSG:3857 "
            "(direct Web Mercator tile rendering + @mercator_scale)."
        )

    scale, scale_desc = resolve_mercator_scale(project, xmin, ymin, xmax, ymax)
    QgsExpressionContextUtils.setProjectVariable(project, "mercator_scale", scale)
    if log_info:
        log("INFO", f"@mercator_scale: {scale_desc}")

    base_settings = QgsMapSettings()
    base_settings.setDestinationCrs(crs_3857)
    base_settings.setOutputDpi(dpi)
    base_settings.setEllipsoid(project.ellipsoid())
    base_settings.setBackgroundColor(background)
    base_settings.setFlag(Qgis.MapSettingsFlag.Antialiasing, True)
    base_settings.setFlag(Qgis.MapSettingsFlag.DrawLabeling, True)
    # Layer opacity and blend modes (e.g. "roof shape") need this flag. Intermediate
    # effect buffers can emit QPainter engine==0 warnings headless; those are filtered.
    base_settings.setFlag(Qgis.MapSettingsFlag.UseAdvancedEffects, True)
    base_settings.setFlag(Qgis.MapSettingsFlag.LosslessImageRendering, True)
    base_settings.setFlag(Qgis.MapSettingsFlag.RenderMapTile, True)
    # Synchronous SVG/raster load — required for one-shot metatile jobs (no canvas refresh).
    base_settings.setFlag(Qgis.MapSettingsFlag.RenderBlocking, True)
    base_settings.setTransformContext(project.transformContext())
    base_settings.setPathResolver(project.pathResolver())
    base_settings.setExpressionContext(project.createExpressionContext())
    if log_info:
        log("INFO", f"Project folder for symbols: {project_dir}")
        log(
            "INFO",
            "Render CRS EPSG:3857 (direct, no warp); ground metres via @mercator_scale",
        )

    if clip == "auto":
        clip = load_db_clip()
    elif isinstance(clip, dict):
        clip = map_clip.ClipInfo.from_dict(clip)
    if clip is not None:
        fade = map_clip.make_fade_layer(clip, background)
        project.addMapLayer(fade, False)  # keeps the layer alive
        layers = [fade] + list(layers)
        if clip.line:
            line = map_clip.make_line_layer(clip)
            project.addMapLayer(line, False)
            layers = [line] + layers
        if log_info:
            log("INFO", f"Boundary clip: {clip.describe()}")

    return RenderContext(app, layers, base_settings, crs_3857, background, clip)


_worker: Dict[str, Any] = {}


def _load_malloc_trim():
    """glibc malloc_trim, or None (musl, macOS, Windows)."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        func = ctypes.CDLL("libc.so.6").malloc_trim
    except (OSError, AttributeError):
        return None
    func.argtypes = [ctypes.c_size_t]
    func.restype = ctypes.c_int
    return func


def worker_max_metas() -> int:
    return WORKER_MAX_METAS if _load_malloc_trim() is not None else WORKER_MAX_METAS_NO_TRIM


class RenderInterrupted(Exception):
    """Raised when SIGINT/SIGTERM/SIGHUP stops a render; carries progress."""

    def __init__(self, done_tiles: int, total_tiles: int) -> None:
        super().__init__("Interrupted")
        self.done_tiles = done_tiles
        self.total_tiles = total_tiles


def _raise_keyboard_interrupt(signum, _frame) -> None:
    raise KeyboardInterrupt(signal.Signals(signum).name)


def install_stop_signal_handlers() -> None:
    """Turn SIGTERM/SIGHUP into KeyboardInterrupt so the render can clean up."""
    for name in ("SIGTERM", "SIGHUP"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, _raise_keyboard_interrupt)
            except (OSError, ValueError):
                pass


def _worker_atexit() -> None:
    app = _worker.get("app")
    if app is not None:
        app.exitQgis()
        _worker["app"] = None


def _harden_worker_process() -> None:
    """Make the kernel's OOM killer prefer a render worker over the parent or Postgres."""
    if not sys.platform.startswith("linux"):
        return
    try:
        with open("/proc/self/oom_score_adj", "w", encoding="utf-8") as fh:
            fh.write(str(WORKER_OOM_SCORE_ADJ))
    except OSError:
        pass


def _init_worker(cfg: dict) -> None:
    """Spawn-process initializer: one QgsApplication per worker."""
    _harden_worker_process()
    _, background = parse_background_color(cfg["background"])
    ctx = init_render_context(
        cfg["project"],
        cfg["xmin"],
        cfg["ymin"],
        cfg["xmax"],
        cfg["ymax"],
        cfg["dpi"],
        background,
        log_info=False,
        clip=cfg.get("clip"),
    )
    _worker["ctx"] = ctx
    _worker["app"] = ctx.app
    _worker["out"] = cfg["out"]
    _worker["fmt"] = cfg["fmt"]
    _worker["quality"] = cfg["quality"]
    _worker["layer_group"] = cfg.get("layer_group", DEFAULT_LAYER_GROUP)
    _worker["presence"] = (
        LayerPresence(ctx.layers, grid=cfg.get("presence_grid"))
        if cfg.get("skip_empty", True)
        else None
    )
    atexit.register(_worker_atexit)


_PAGE_SIZE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096


def _self_rss() -> Optional[int]:
    """Resident set size of this process (Linux), cheap enough for 10 Hz sampling."""
    try:
        with open("/proc/self/statm", encoding="ascii") as fh:
            return int(fh.read().split()[1]) * _PAGE_SIZE
    except (OSError, ValueError, IndexError):
        return None


class _RssPeak:
    """Track this process' peak RSS while one metatile renders."""

    def __init__(self) -> None:
        self.start = 0
        self.peak = 0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def __enter__(self) -> "_RssPeak":
        self.start = _self_rss() or 0
        self.peak = self.start
        if self.start:
            self._thread = threading.Thread(target=self._run, name="rss-peak", daemon=True)
            self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stop.wait(WORKER_RSS_SAMPLE_S):
            rss = _self_rss()
            if rss and rss > self.peak:
                self.peak = rss

    def __exit__(self, *_exc) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        rss = _self_rss()
        if rss and rss > self.peak:
            self.peak = rss


def _worker_render_metatile(mt: MetaTile) -> dict:
    try:
        ctx: RenderContext = _worker["ctx"]
        with _RssPeak() as rss:
            written = render_metatile(
                ctx.base_settings,
                ctx.layers,
                mt,
                _worker["out"],
                _worker["fmt"],
                _worker["quality"],
                ctx.crs_3857,
                ctx.background,
                layer_group=_worker["layer_group"],
                presence=_worker["presence"],
            )
        return {
            "type": "done",
            "ok": True,
            "pid": os.getpid(),
            "mt": mt,
            "z": mt.z,
            "tile_count": mt.tile_count,
            "written": written,
            "rss_start": rss.start,
            "rss_peak": rss.peak,
        }
    except Exception as exc:  # noqa: BLE001 — send message back to parent
        return {
            "type": "done",
            "ok": False,
            "pid": os.getpid(),
            "mt": mt,
            "error": str(exc),
            "z": mt.z,
        }


def _should_retire(retire_n) -> bool:
    with retire_n.get_lock():
        if retire_n.value > 0:
            retire_n.value -= 1
            return True
    return False


def _mt_label(mt: MetaTile) -> str:
    return f"z{mt.z} x{mt.x0}-{mt.x1} y{mt.y0}-{mt.y1}"


def _worker_main(
    cfg, task_queue, result_queue, retire_n, stop_event, current_jobs, retire_pids
) -> None:
    try:
        _init_worker(cfg)
    except Exception as exc:  # noqa: BLE001
        result_queue.put(
            {
                "type": "done",
                "ok": False,
                "error": f"Worker init failed: {exc}",
                "z": None,
                "pid": os.getpid(),
            }
        )
        return
    pid = os.getpid()
    trim = _load_malloc_trim()
    if trim is not None:
        trim(0)
    result_queue.put({"type": "ready", "pid": pid, "rss": _self_rss()})
    rendered = 0
    # Safety net only; the parent recycles workers (see WORKER_RECYCLE_GROWTH).
    hard_cap = 2 * worker_max_metas()

    def told_to_retire() -> bool:
        if _should_retire(retire_n):
            return True
        try:
            return bool(retire_pids.get(pid))
        except Exception:  # noqa: BLE001 — manager gone: parent is shutting down
            return True

    try:
        while not stop_event.is_set():
            if told_to_retire():
                break
            try:
                mt = task_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if mt is _WORKER_SENTINEL:
                task_queue.task_done()
                break
            # current_jobs is the parent's fallback for a crash between get()
            # and the "started" message, so clear it before reporting "done".
            current_jobs[pid] = mt
            try:
                result_queue.put({"type": "started", "pid": pid, "mt": mt})
                result = _worker_render_metatile(mt)
            finally:
                current_jobs.pop(pid, None)
            if trim is not None:
                trim(0)  # hand freed heap back to the OS
            rendered += 1
            result["rss_after"] = _self_rss()
            result["rendered"] = rendered
            result_queue.put(result)
            task_queue.task_done()
            if rendered >= hard_cap or told_to_retire():
                break
    finally:
        current_jobs.pop(pid, None)
        _worker_atexit()


def _alive_workers(workers: list) -> list:
    return [p for p in workers if p.is_alive()]


def _start_worker(
    ctx_mp,
    cfg,
    task_queue,
    result_queue,
    retire_n,
    stop_event,
    workers,
    current_jobs,
    retire_pids,
):
    proc = ctx_mp.Process(
        target=_worker_main,
        args=(cfg, task_queue, result_queue, retire_n, stop_event, current_jobs, retire_pids),
        name=f"srk-tile-{len(workers)}",
    )
    proc.start()
    workers.append(proc)


def _stop_pool(workers, stop_event, task_queue, *, now: bool = False) -> None:
    """Stop all workers; with now=True (interrupted run) do not wait for metatiles."""
    stop_event.set()
    if now:
        for proc in workers:
            if proc.is_alive():
                proc.terminate()
        for proc in workers:
            proc.join(timeout=5)
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=2)
        return
    for _ in list(workers):
        try:
            task_queue.put_nowait(_WORKER_SENTINEL)
        except Exception:  # noqa: BLE001
            break
    for proc in workers:
        proc.join(timeout=20)
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=5)


def render_sequential(
    ctx: RenderContext,
    metas: Sequence[MetaTile],
    out_dir: str,
    fmt: str,
    quality: int,
    zmax: int,
    total_tiles: int,
    expected: Dict[int, Tuple[int, int]],
    layer_group: int = DEFAULT_LAYER_GROUP,
    reduced: Optional[ReducedMetatiles] = None,
    presence: Optional[LayerPresence] = None,
) -> int:
    start = time.time()
    done_tiles = 0
    done_metas = 0
    written_total = 0
    total_metas = len(metas)
    tracker = ZoomTracker(expected=expected)
    eta = EtaEstimator(sum(metatile_work(m) for m in metas), start)
    try:
        for mt in metas:
            written = render_metatile(
                ctx.base_settings,
                ctx.layers,
                mt,
                out_dir,
                fmt,
                quality,
                ctx.crs_3857,
                ctx.background,
                layer_group=layer_group,
                presence=presence,
            )
            written_total += written
            if reduced is not None:
                reduced.resolve(mt)
            done_tiles += mt.tile_count
            done_metas += 1
            now = time.time()
            eta.add(metatile_work(mt), now, 1)
            finished_z = tracker.add(mt.z, mt.tile_count, now, 1)
            print_progress(
                zoom=mt.z,
                zmax=zmax,
                meta_done=done_metas,
                meta_total=total_metas,
                done_tiles=done_tiles,
                total_tiles=total_tiles,
                elapsed=now - start,
                jobs=1,
                eta_s=eta.remaining(now, 1),
            )
            if finished_z is not None:
                tracker.log_if_done(finished_z)
        return written_total
    except KeyboardInterrupt:
        raise RenderInterrupted(done_tiles, total_tiles) from None
    finally:
        finish_progress_line()
        if reduced is not None:
            reduced.save()


@dataclass
class _Running:
    mt: MetaTile
    since: float
    start_pss: int


def _metatile_size(mt: MetaTile) -> int:
    return max(mt.width_tiles, mt.height_tiles)


def render_parallel(
    cfg: dict,
    metas: Sequence[MetaTile],
    *,
    initial_jobs: int,
    max_jobs: int,
    dynamic: bool,
    zmax: int,
    total_tiles: int,
    expected: Dict[int, Tuple[int, int]],
    metatile: "MetatileSizes | int",
    gutter: int,
    reduced: Optional[ReducedMetatiles] = None,
) -> int:
    """Render metatiles in worker processes.

    Fixed mode keeps initial_jobs workers busy. Dynamic mode asks a
    MemoryGovernor (render/render_control.py) once per tick how many
    metatiles may run, whether to start, retire or stop a worker, and which
    metatile size to hand out.
    """
    start = time.time()
    done_tiles = 0
    done_metas = 0
    written_total = 0
    tracker = ZoomTracker(expected=expected)
    eta = EtaEstimator(sum(metatile_work(m) for m in metas), start)
    pending: deque = deque(metas)
    queued = 0  # put on task_queue, "started" not yet received
    workers: list = []
    ready: set = set()
    running: Dict[int, _Running] = {}
    pss_now: Dict[int, int] = {}
    done_ids: set = set()
    killed_pids: set = set()
    dead_seen: Dict[int, float] = {}
    interrupted = False
    sizes = MetatileSizes.parse(metatile)
    size_cap = max(MIN_METATILE, sizes.max)
    zmin = min((mt.z for mt in metas), default=0)
    size_label = sizes.describe(zmin, zmax)
    idle_since: Optional[float] = None
    estimator = PeakEstimator(gutter=gutter)
    governor = (
        MemoryGovernor(
            max_jobs=max_jobs,
            metatile=sizes,
            min_metatile=MIN_METATILE,
            estimator=estimator,
        )
        if dynamic
        else None
    )
    meter = PressureMeter()
    fixed_target = max(1, min(initial_jobs, max_jobs, len(metas)))
    ctx_mp = multiprocessing.get_context("spawn")
    manager = ctx_mp.Manager()
    current_jobs = manager.dict()
    task_queue = ctx_mp.JoinableQueue()
    result_queue = ctx_mp.Queue()
    retire_n = ctx_mp.Value("i", 0)
    stop_event = ctx_mp.Event()
    retire_pids = manager.dict()  # pid → 1: this worker retires after its metatile
    ready_rss: Dict[int, int] = {}
    recycling: set = set()
    recycle_wait: deque = deque()  # old workers waiting for a ready replacement
    replacement_pid: Optional[int] = None  # at most one replacement loads at a time
    max_metas = worker_max_metas()
    last_level = "ok"
    originals = {_meta_key(mt) for mt in metas}

    def spawn(n: int) -> None:
        for _ in range(n):
            _start_worker(
                ctx_mp,
                cfg,
                task_queue,
                result_queue,
                retire_n,
                stop_event,
                workers,
                current_jobs,
                retire_pids,
            )

    def is_alive(pid: int) -> bool:
        return any(p.pid == pid and p.is_alive() for p in workers)

    def maybe_recycle(pid: int, result: dict) -> None:
        """Replace a worker whose memory grew too much or that rendered enough."""
        if pid in recycling:
            return
        count = int(result.get("rendered") or 0)
        rss_after = result.get("rss_after")
        base = ready_rss.get(pid)
        grown = int(rss_after) - base if rss_after and base else 0
        if count < max_metas and grown <= WORKER_RECYCLE_GROWTH:
            return
        recycling.add(pid)
        why = (
            f"RSS +{format_mib(grown)} since start"
            if grown > WORKER_RECYCLE_GROWTH
            else f"{count} metatiles"
        )
        if (pending or queued) and last_level == "ok":
            # The replacement loads the project while this worker keeps
            # rendering. One replacement at a time keeps the extra memory and
            # CPU of loading bounded; other candidates wait in line.
            recycle_wait.append(pid)
            finish_progress_line()
            log("INFO", f"Recycling worker pid={pid} ({why}); it keeps rendering until a replacement is ready")
            start_replacement()
        else:
            retire_pids[pid] = 1

    def start_replacement() -> None:
        nonlocal replacement_pid
        if replacement_pid is not None and is_alive(replacement_pid):
            return
        replacement_pid = None
        while recycle_wait and not is_alive(recycle_wait[0]):
            recycle_wait.popleft()
        if recycle_wait and (pending or queued):
            spawn(1)
            replacement_pid = workers[-1].pid

    def work_left() -> bool:
        if done_tiles >= total_tiles:
            return False
        return bool(pending) or queued > 0 or bool(running)

    def apply_result(result: dict) -> None:
        nonlocal done_tiles, done_metas, written_total, queued, replacement_pid
        kind = result.get("type", "done")
        pid = result.get("pid")
        if kind == "ready":
            if pid is not None and pid not in killed_pids:
                ready.add(pid)
                if result.get("rss"):
                    ready_rss[pid] = int(result["rss"])
                base = process_pss_bytes(pid) or result.get("rss")
                if base:
                    estimator.record_base(int(base))
                if pid == replacement_pid:
                    replacement_pid = None
                    while recycle_wait:
                        old = recycle_wait.popleft()
                        if is_alive(old):
                            retire_pids[old] = 1
                            break
                    start_replacement()
            return
        if kind == "started":
            queued = max(0, queued - 1)
            mt = result.get("mt")
            if pid is None or mt is None or pid in killed_pids:
                return
            ready.add(pid)
            running[pid] = _Running(mt, time.time(), process_pss_bytes(pid) or 0)
            return

        if pid is not None:
            running.pop(pid, None)
            if pid in killed_pids:
                return
        if not result.get("ok"):
            raise RuntimeError(result.get("error") or "Worker failed")
        mt = result.get("mt")
        if pid is not None:
            maybe_recycle(pid, result)
        if mt is not None:
            peak, base = result.get("rss_peak"), result.get("rss_start")
            if peak and base:
                estimator.record(mt.z, _metatile_size(mt), int(peak) - int(base))
            if reduced is not None and _meta_key(mt) in originals:
                reduced.resolve(mt)  # rendered at full size
            mt_id = (mt.z, mt.x0, mt.x1, mt.y0, mt.y1)
            if mt_id in done_ids:
                # A re-queued metatile whose original result arrived late.
                return
            done_ids.add(mt_id)
        z = int(result["z"])
        tile_count = int(result["tile_count"])
        written_total += int(result["written"])
        done_tiles += tile_count
        done_metas += 1
        now = time.time()
        jobs_n = max(1, len(_alive_workers(workers)))
        eta.add(metatile_work(mt) if mt is not None else 0.0, now, jobs_n)
        finished_z = tracker.add(z, tile_count, now, jobs_n)
        print_progress(
            zoom=z,
            zmax=zmax,
            meta_done=done_metas,
            meta_total=done_metas + len(pending) + queued + len(running),
            done_tiles=done_tiles,
            total_tiles=total_tiles,
            elapsed=now - start,
            jobs=jobs_n,
            eta_s=eta.remaining(now, jobs_n),
        )
        if finished_z is not None:
            tracker.log_if_done(finished_z)

    def drain_results(*, block_s: Optional[float] = None) -> bool:
        got = False
        if block_s is not None:
            try:
                apply_result(result_queue.get(timeout=block_s))
                got = True
            except queue.Empty:
                return False
        while True:
            try:
                apply_result(result_queue.get_nowait())
                got = True
            except queue.Empty:
                break
        return got

    def feed(limit: int) -> None:
        """Queue metatiles while fewer than `limit` are running or queued."""
        nonlocal queued
        while pending and len(running) + queued < limit:
            item = pending.popleft()
            parts = split_metatile(item, size_cap, gutter)
            if len(parts) > 1:
                pending.extendleft(reversed(parts[1:]))
                if reduced is not None and _meta_key(item) in originals:
                    reduced.add(item)
            task_queue.put(parts[0])
            queued += 1

    def take_back(pid: int) -> Optional[MetaTile]:
        """The metatile a vanished worker held (running, or taken but not started)."""
        nonlocal queued
        entry = running.pop(pid, None)
        lost = entry.mt if entry is not None else None
        if lost is None:
            try:
                lost = current_jobs.get(pid)
            except Exception:  # noqa: BLE001
                lost = None
            if lost is not None:
                queued = max(0, queued - 1)  # its "started" never arrived
        try:
            current_jobs.pop(pid, None)
        except Exception:  # noqa: BLE001
            pass
        return lost

    def reap_dead(now: float) -> None:
        for proc in list(workers):
            if proc.is_alive():
                continue
            pid = proc.pid
            first_seen = dead_seen.setdefault(pid, now)
            if now - first_seen < DEAD_GRACE_S:
                continue  # let results still in the queue land first
            workers.remove(proc)
            dead_seen.pop(pid, None)
            ready.discard(pid)
            pss_now.pop(pid, None)
            ready_rss.pop(pid, None)
            recycling.discard(pid)
            try:
                retire_pids.pop(pid, None)
            except Exception:  # noqa: BLE001
                pass
            if pid in killed_pids:
                continue
            lost = take_back(pid)
            if lost is None:
                continue  # clean exit: retired or recycled
            pending.appendleft(lost)
            code = proc.exitcode
            hint = " (OOM killer)" if code == -9 else ""
            finish_progress_line()
            log(
                "WARN",
                f"Worker pid={pid} died unexpectedly, exitcode {code}{hint}, "
                f"while rendering {_mt_label(lost)}; metatile re-queued",
            )
            if governor is not None and code == -9:
                governor.note_worker_lost(now)

    def kill_worker(pid: int) -> None:
        proc = next((p for p in workers if p.pid == pid), None)
        if proc is None:
            return
        killed_pids.add(pid)
        lost = take_back(pid)
        if proc.is_alive():
            proc.kill()
            proc.join(timeout=5)
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=2)
        workers.remove(proc)
        ready.discard(pid)
        pss_now.pop(pid, None)
        if lost is not None:
            pending.appendleft(lost)

    def worker_views() -> List[WorkerView]:
        views = []
        base = estimator.base()
        for proc in _alive_workers(workers):
            pid = proc.pid
            pss = pss_now.get(pid, 0)
            entry = running.get(pid)
            if entry is not None:
                expected_peak = entry.start_pss + estimator.expected(
                    entry.mt.z, _metatile_size(entry.mt)
                )
                views.append(
                    WorkerView(pid, "busy", pss, max(0, expected_peak - pss), entry.since)
                )
            elif pid in ready:
                views.append(WorkerView(pid, "idle", pss, 0))
            else:
                views.append(WorkerView(pid, "starting", pss, max(0, base - pss)))
        return views

    try:
        if dynamic:
            log(
                "INFO",
                f"Dynamic workers: up to {max_jobs}, started and fed by RAM budget "
                f"(metatile {size_label}, minimum {MIN_METATILE}x{MIN_METATILE} "
                "with a single worker under pressure).",
            )
        else:
            spawn(fixed_target)
            log(
                "INFO",
                f"Started {fixed_target} QGIS worker process(es) (fixed, metatile "
                f"{size_label}).",
            )

        while work_left():
            drain_results()
            if not work_left():
                break
            now = time.time()
            reap_dead(now)
            if recycle_wait:
                start_replacement()  # e.g. the previous replacement died while loading
            live = _alive_workers(workers)
            for proc in live:
                pss = process_pss_bytes(proc.pid)
                if pss:
                    pss_now[proc.pid] = pss

            if governor is not None:
                sample = take_sample(now)
                if sample is None:
                    limit = len(live) + 1
                    if not live:
                        spawn(1)
                else:
                    reading = meter.add(sample)
                    last_level = reading.level
                    plan = governor.plan(
                        now,
                        sample,
                        reading,
                        worker_views(),
                        queued=queued,
                        pending=len(pending),
                        next_zoom=pending[0].z if pending else None,
                    )
                    for level, msg in plan.events:
                        finish_progress_line()
                        log(level, msg)
                    if plan.kill_pid is not None:
                        kill_worker(plan.kill_pid)
                        meter.reset()  # judge the effect on fresh samples only
                    with retire_n.get_lock():
                        if plan.spawn:
                            retire_n.value = 0  # pressure is over
                        elif plan.retire:
                            retire_n.value = max(retire_n.value, plan.retire)
                    if plan.spawn:
                        spawn(plan.spawn)
                    size_cap = plan.size_cap
                    limit = plan.dispatch_limit
            else:
                missing = fixed_target - len(live)
                if missing > 0 and (pending or queued):
                    spawn(missing)  # replace recycled or crashed workers
                limit = len(_alive_workers(workers)) + 1

            feed(limit)
            if drain_results(block_s=1.0):
                idle_since = None
            elif pending or running or not task_queue.empty():
                idle_since = None
            elif idle_since is None:
                idle_since = time.time()
            elif time.time() - idle_since >= STUCK_TIMEOUT_S:
                # Nothing queued, nothing running, nothing arriving: the
                # bookkeeping lost a task. Stop instead of spinning forever.
                log(
                    "WARN",
                    f"No progress for {STUCK_TIMEOUT_S:.0f}s with an empty queue; "
                    "giving up on the remaining metatiles",
                )
                queued = 0
                break

        drain_results()
        if governor is not None and (governor.kills or governor.shrinks):
            log(
                "INFO",
                f"Memory governor: {governor.kills} worker(s) stopped, "
                f"{governor.shrinks} metatile size reduction(s).",
            )
        if done_tiles < total_tiles:
            log(
                "WARN",
                f"Only {done_tiles}/{total_tiles} tiles were rendered; "
                "re-run the command with --resume to fill the gaps.",
            )
        return written_total
    except KeyboardInterrupt:
        interrupted = True
        raise RenderInterrupted(done_tiles, total_tiles) from None
    finally:
        finish_progress_line()
        if reduced is not None:
            reduced.save()
        _stop_pool(workers, stop_event, task_queue, now=interrupted)
        manager.shutdown()


def run(args: argparse.Namespace) -> int:
    xmin, ymin, xmax, ymax = parse_extent(args.extent)
    fmt = normalize_tile_format(args.format)
    try:
        bg_hex, background = parse_background_color(args.background)
    except ValueError as exc:
        log("ERROR", str(exc))
        return 1
    metatile_sizes = MetatileSizes.parse(args.metatile)

    metas, total_tiles = collect_metatiles(
        xmin,
        ymin,
        xmax,
        ymax,
        args.zmin,
        args.zmax,
        metatile_sizes,
        args.gutter,
        inside=args.inside,
    )
    if args.tile_list:
        try:
            listed = read_tile_list(args.tile_list)
        except (OSError, ValueError) as exc:
            log("ERROR", f"--tile-list: {exc}")
            return 1
        full_metas = len(metas)
        metas, outside = restrict_to_tiles(metas, listed, whole=args.whole_metatiles)
        if args.adaptive_blocks and not args.whole_metatiles:
            full_count = len(metas)
            metas = [b for mt in metas for b in adaptive_blocks(mt, args.gutter)]
            log("INFO", f"Adaptive blocks: {full_count} metatiles → {len(metas)} render blocks")
        total_tiles = sum(mt.tile_count for mt in metas)
        log(
            "INFO",
            f"Tile list: {len(listed)} tile(s) → {total_tiles} in {len(metas)} of "
            f"{full_metas} metatiles"
            + (f"; {outside} outside the bbox/zoom range skipped" if outside else ""),
        )
    clip = None if args.no_clip else load_db_clip()
    if clip is not None:
        tiles_before, metas_before = total_tiles, len(metas)
        metas = map_clip.clip_metatiles(
            metas, clip, lambda mt, only: dataclasses.replace(mt, only=only)
        )
        total_tiles = sum(mt.tile_count for mt in metas)
        log(
            "INFO",
            f"Boundary clip ({clip.describe()}): {total_tiles} of {tiles_before} tiles "
            f"in {len(metas)} of {metas_before} metatiles touch the boundary + fade.",
        )
    reduced = ReducedMetatiles(args.out)
    if args.resume:
        removed = remove_partial_tiles(args.out, args.zmin, args.zmax)
        if removed:
            log("INFO", f"Resume: removed {removed} partial tile file(s) from an interrupted run.")
        kept: List[MetaTile] = []
        skipped_metas = 0
        skipped_tiles = 0
        redo = sum(1 for mt in metas if mt in reduced)
        if redo:
            log(
                "INFO",
                f"Resume: rendering {redo} metatile(s) again at full size that an "
                f"earlier run split under memory pressure ({REDUCED_MANIFEST}).",
            )
        for mt in metas:
            if mt not in reduced and metatile_tiles_present(mt, args.out, fmt):
                skipped_metas += 1
                skipped_tiles += mt.tile_count
            else:
                kept.append(mt)
        if skipped_metas:
            log(
                "INFO",
                f"Resume: skipping {skipped_metas} metatiles "
                f"({skipped_tiles} tiles) already on disk.",
            )
        metas = kept
        total_tiles = sum(mt.tile_count for mt in metas)
    total_metas = len(metas)
    expected = zoom_totals(metas)
    jobs_arg = args.jobs

    if jobs_arg == "dynamic":
        jobs_label = "dynamic"
    else:
        jobs_label = str(min(int(jobs_arg), max(1, total_metas)))

    log(
        "INFO",
        f"Rendering XYZ tiles z{args.zmin}-{args.zmax} "
        f"(~{total_tiles} tiles, {total_metas} metatiles, "
        f"metatile={metatile_sizes.describe(args.zmin, args.zmax)}, gutter={args.gutter}, "
        f"layer group={args.layer_group or 'off'}, "
        f"skip empty layers={'on' if args.skip_empty else 'off'}, "
        f"jobs={jobs_label}, bg={bg_hex}"
        f"{', inside' if args.inside else ''}) → {args.out}",
    )
    os.makedirs(args.out, exist_ok=True)

    if total_metas == 0:
        log("INFO", "Rendering completed in 0s (0 tiles written).")
        return 0

    presence_grid = (
        build_presence_grid(args.project, metatiles_extent_3857(metas), log_info=True)
        if args.skip_empty
        else None
    )
    worker_cfg = {
        "project": args.project,
        "xmin": xmin,
        "ymin": ymin,
        "xmax": xmax,
        "ymax": ymax,
        "dpi": args.dpi,
        "background": bg_hex,
        "out": args.out,
        "fmt": fmt,
        "quality": args.quality,
        "layer_group": args.layer_group,
        "skip_empty": args.skip_empty,
        "presence_grid": presence_grid,
        "clip": clip.as_dict() if clip is not None else None,
    }

    start = time.time()
    try:
        if jobs_arg == "dynamic":
            if mem_used_fraction() is None:
                log(
                    "WARN",
                    "Could not read available RAM; --jobs dynamic "
                    f"falling back to {DYNAMIC_JOBS_FALLBACK}",
                )
                n = min(DYNAMIC_JOBS_FALLBACK, total_metas)
                if n <= 1:
                    jobs_arg = 1
                else:
                    written_total = render_parallel(
                        worker_cfg,
                        metas,
                        initial_jobs=n,
                        max_jobs=n,
                        dynamic=False,
                        zmax=args.zmax,
                        total_tiles=total_tiles,
                        expected=expected,
                        metatile=metatile_sizes,
                        gutter=args.gutter,
                        reduced=reduced,
                    )
                    elapsed = time.time() - start
                    log(
                        "INFO",
                        f"Rendering completed in {format_duration(elapsed)} "
                        f"({written_total} tiles written).",
                    )
                    return 0
            else:
                # Leave one logical core for OS / Postgres / UI.
                cap = max(1, min((os.cpu_count() or 1) - 1, 8, total_metas))
                if cap <= 1:
                    jobs_arg = 1
                else:
                    written_total = render_parallel(
                        worker_cfg,
                        metas,
                        initial_jobs=1,
                        max_jobs=cap,
                        dynamic=True,
                        zmax=args.zmax,
                        total_tiles=total_tiles,
                        expected=expected,
                        metatile=metatile_sizes,
                        gutter=args.gutter,
                        reduced=reduced,
                    )
                    elapsed = time.time() - start
                    log(
                        "INFO",
                        f"Rendering completed in {format_duration(elapsed)} "
                        f"({written_total} tiles written).",
                    )
                    return 0

        n_fixed = 1 if jobs_arg == 1 else min(int(jobs_arg), total_metas)
        if n_fixed <= 1:
            ctx = init_render_context(
                args.project,
                xmin,
                ymin,
                xmax,
                ymax,
                args.dpi,
                background,
                log_info=True,
                clip=clip,
            )
            try:
                written_total = render_sequential(
                    ctx,
                    metas,
                    args.out,
                    fmt,
                    args.quality,
                    args.zmax,
                    total_tiles,
                    expected,
                    layer_group=args.layer_group,
                    reduced=reduced,
                    presence=(
                        LayerPresence(ctx.layers, log_info=True, grid=presence_grid)
                        if args.skip_empty
                        else None
                    ),
                )
            finally:
                ctx.app.exitQgis()
        else:
            written_total = render_parallel(
                worker_cfg,
                metas,
                initial_jobs=n_fixed,
                max_jobs=n_fixed,
                dynamic=False,
                zmax=args.zmax,
                total_tiles=total_tiles,
                expected=expected,
                metatile=metatile_sizes,
                gutter=args.gutter,
                reduced=reduced,
            )
    except RenderInterrupted as exc:
        pct = exc.done_tiles * 100.0 / exc.total_tiles if exc.total_tiles else 0.0
        log(
            "WARN",
            f"Rendering interrupted after {format_duration(time.time() - start)}: "
            f"{exc.done_tiles}/{exc.total_tiles} tiles ({pct:.1f}%) done. "
            "Written tiles stay on disk; continue with --resume.",
        )
        return 130
    except KeyboardInterrupt:
        log("WARN", "Rendering interrupted before the first metatile finished.")
        return 130
    except Exception as exc:  # noqa: BLE001
        log("ERROR", str(exc))
        return 1

    elapsed = time.time() - start
    log(
        "INFO",
        f"Rendering completed in {format_duration(elapsed)} "
        f"({written_total} tiles written).",
    )
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Render XYZ tiles via PyQGIS metatile loop")
    p.add_argument("--project", required=True, help="Path to .qgz / .qgs")
    p.add_argument(
        "--extent",
        required=True,
        help='Extent as "xmin,ymin,xmax,ymax [EPSG:4326]"',
    )
    p.add_argument("--out", required=True, help="Output tile directory")
    p.add_argument("--zmin", type=int, default=15)
    p.add_argument("--zmax", type=int, default=20)
    p.add_argument(
        "--metatile",
        default=DEFAULT_METATILE_SPEC,
        metavar="SPEC",
        help=(
            "Metatile size in tiles per side: N for every zoom, or N,Z:M to use "
            f"M from zoom Z on (default: {DEFAULT_METATILE_SPEC} = 8 below z18, "
            "16 from z18; larger metatiles render less gutter but need more RAM)"
        ),
    )
    p.add_argument(
        "--gutter",
        type=int,
        default=1,
        help="Extra tiles around each metatile for labels/symbols (discarded after render)",
    )
    p.add_argument("--dpi", type=int, default=96)
    p.add_argument(
        "--background",
        default=DEFAULT_BACKGROUND,
        help=f"Tile background colour as #rrggbb (default: {DEFAULT_BACKGROUND})",
    )
    p.add_argument(
        "--format",
        default="webp",
        choices=["webp", "png", "jpg", "jpeg", "WEBP", "PNG", "JPG", "JPEG"],
    )
    p.add_argument(
        "--quality",
        type=int,
        default=90,
        help="JPEG/WebP quality 0-100 (default: 90; 100 = lossless WebP)",
    )
    p.add_argument(
        "--layer-group",
        type=int,
        default=DEFAULT_LAYER_GROUP,
        metavar="N",
        help=(
            "Render the layer stack in passes of N layers, labels last "
            f"(default: {DEFAULT_LAYER_GROUP}; 0 = one job per metatile). "
            "Same output, far less memory per worker."
        ),
    )
    p.add_argument(
        "--no-skip-empty",
        dest="skip_empty",
        action="store_false",
        help=(
            "Render every layer for every metatile. By default layers without "
            "features in a metatile are skipped (same output): a presence grid "
            "built once per run (all zooms, ~15-25%% faster at z15-z18) plus "
            "one batched PostGIS query per metatile from z19 on."
        ),
    )
    p.add_argument(
        "--resume",
        action="store_true",
        help="Skip metatiles whose core tiles already exist in --out",
    )
    p.add_argument(
        "--whole-metatiles",
        action="store_true",
        help=(
            "With --tile-list: write all core tiles of each rendered metatile, "
            "not only the listed ones (costs no extra rendering; lets the caller "
            "keep every tile that really changed, e.g. through moved labels)."
        ),
    )
    p.add_argument(
        "--adaptive-blocks",
        action="store_true",
        help=(
            "With --tile-list (without --whole-metatiles): render the listed "
            "tiles of each metatile in the cheapest set of smaller blocks "
            f"(quadtree, down to {MIN_BLOCK}x{MIN_BLOCK}) instead of the whole metatile."
        ),
    )
    p.add_argument(
        "--tile-list",
        metavar="FILE",
        help=(
            "Write only the tiles listed in FILE (z/x/y per line). Metatiles "
            "stay those of a full render of --extent, so the new tiles match "
            "their old neighbours; only metatiles with a listed tile are rendered."
        ),
    )
    p.add_argument(
        "--inside",
        action="store_true",
        help="Write only tiles whose full extent lies inside the bbox",
    )
    p.add_argument(
        "--no-clip",
        action="store_true",
        help=(
            "Ignore the boundary clip stored in the database (render_clip): "
            "write all tiles of the bbox, no fade layer"
        ),
    )
    p.add_argument(
        "--jobs",
        type=parse_jobs_arg,
        default="dynamic",
        metavar="N",
        help=(
            "Worker processes: 'dynamic' (default; workers and metatiles "
            "admitted by RAM budget, cap min(CPU-1, 8); under memory pressure "
            "new metatiles wait, and at most one worker is stopped at a time) "
            "or an integer >= 1 (1 = sequential)"
        ),
    )
    return p


def main(argv: Sequence[str] | None = None) -> int:
    install_stop_signal_handlers()
    args = build_arg_parser().parse_args(argv)
    if args.zmin > args.zmax:
        log("ERROR", f"Invalid zoom range: {args.zmin}-{args.zmax}")
        return 1
    try:
        MetatileSizes.parse(args.metatile)
    except ValueError as exc:
        log("ERROR", f"Invalid --metatile: {exc}")
        return 1
    if args.gutter < 0:
        log("ERROR", f"Invalid gutter: {args.gutter}")
        return 1
    if args.layer_group < 0:
        log("ERROR", f"Invalid --layer-group: {args.layer_group} (use 0 or more)")
        return 1
    if args.quality < 0 or args.quality > 100:
        log("ERROR", f"Invalid --quality: {args.quality} (use 0-100)")
        return 1
    if not os.path.isfile(args.project):
        log("ERROR", f"Project not found: {args.project}")
        return 1
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
