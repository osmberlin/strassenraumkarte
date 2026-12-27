"""Optional map clip to an administrative boundary (see data/processing/sql/render_clip.sql).

The clip is defined at data preparation time (data_preparation.sh
--clip-relation / --clip-fade) and stored in public.render_clip. Without that
row nothing here changes the rendering:

* load_clip()        reads the clip from the database (None if there is none)
* clip_metatiles()   keeps only metatiles/tiles that touch boundary + fade
* make_fade_layer()  layer drawn on top of the map that fades it out to the
                     tile background over fade_m metres outside the boundary
* make_line_layer()  optional (--clip-line) dash-dot boundary line drawn on
                     top of the fade

Only QGIS and psql are used (no GDAL, no extra Python packages).
"""

from __future__ import annotations

import math
import os
import subprocess
from dataclasses import dataclass
from typing import Callable, Iterable, List, Optional

from qgis.core import (
    Qgis,
    QgsExpressionContextUtils,
    QgsFeature,
    QgsFillSymbol,
    QgsGeometry,
    QgsLineSymbol,
    QgsProject,
    QgsProperty,
    QgsRectangle,
    QgsSimpleFillSymbolLayer,
    QgsSimpleLineSymbolLayer,
    QgsSingleSymbolRenderer,
    QgsSymbolLayer,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor

ORIGIN = math.pi * 6378137.0
FADE_LAYER_NAME = "clip fade"
LINE_LAYER_NAME = "clip boundary line"
# Boundary line (--clip-line): same colour as the clip outline in the preview.
# Sizes in millimetres (scale with the render DPI): dash, gap, dot, gap.
LINE_COLOR = "#b03a2e"
LINE_OPACITY = 0.85
LINE_WIDTH_MM = 0.5
LINE_DASH_DOT_MM = [3.0, 1.2, 0.5, 1.2]
# The fade polygon is "large frame minus boundary". The frame edge must be far
# from every rendered tile: features crossing the clip area may reach beyond it.
FRAME_MARGIN = 50000.0
# Fade: number of rings with stepped opacity (one step ~ 1/48 of the
# background contrast, below what is visible) and arc segments per quarter
# circle for the ring buffers.
FADE_STEPS = 48
FADE_BUFFER_SEGMENTS = 8
# Data-defined fill colour: QGIS 4 only has the scoped enum
# (Property.FillColor), QGIS 3 the old unscoped name.
FILL_COLOR = (
    QgsSymbolLayer.Property.FillColor
    if hasattr(QgsSymbolLayer.Property, "FillColor")
    else QgsSymbolLayer.PropertyFillColor
)


@dataclass(frozen=True)
class ClipInfo:
    relation: int
    name: str
    fade_m: float
    boundary_wkt: str  # EPSG:3857
    clip_wkt: str  # EPSG:3857, boundary + fade
    line: bool = False  # draw the boundary as a dash-dot line (--clip-line)

    def boundary(self) -> QgsGeometry:
        return QgsGeometry.fromWkt(self.boundary_wkt)

    def clip(self) -> QgsGeometry:
        return QgsGeometry.fromWkt(self.clip_wkt)

    def as_dict(self) -> dict:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, d: Optional[dict]) -> Optional["ClipInfo"]:
        return cls(**d) if d else None

    def describe(self) -> str:
        name = f" ({self.name})" if self.name else ""
        fade = f"fade {self.fade_m:g} m" if self.fade_m > 0 else "hard edge"
        line = ", boundary line" if self.line else ""
        return f"relation {self.relation}{name}, {fade}{line}"


def load_clip(db_name: str, db_user: str, db_host: str, db_port: str) -> Optional[ClipInfo]:
    """The clip stored by render_clip.sql, or None (no table, empty, psql missing)."""
    env = os.environ.copy()
    if "PGPASSFILE" not in env and os.path.isfile(os.path.expanduser("~/.pgpass")):
        env["PGPASSFILE"] = os.path.expanduser("~/.pgpass")
    sql = (
        "SELECT relation, COALESCE(name, ''), fade_m, "
        "ST_AsText(ST_Transform(boundary, 3857)), ST_AsText(ST_Transform(clip, 3857)), "
        # a render_clip from before --clip-line has no line column
        "COALESCE((to_jsonb(render_clip) ->> 'line')::boolean, false) "
        "FROM public.render_clip WHERE to_regclass('public.render_clip') IS NOT NULL LIMIT 1;"
    )
    try:
        raw = subprocess.check_output(
            ["psql", "-U", db_user, "-h", db_host, "-p", db_port, "-d", db_name,
             "-At", "-F", "\t", "-v", "ON_ERROR_STOP=1", "-c", sql],
            env=env,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    if not raw:
        return None
    parts = raw.split("\t")
    if len(parts) != 6:
        return None
    return ClipInfo(int(parts[0]), parts[1], float(parts[2]), parts[3], parts[4], parts[5] == "t")


def _tile_rect(z: int, x0: int, y0: int, x1: int, y1: int) -> QgsRectangle:
    size = 2 * ORIGIN / 2**z
    return QgsRectangle(-ORIGIN + x0 * size, ORIGIN - (y1 + 1) * size,
                        -ORIGIN + (x1 + 1) * size, ORIGIN - y0 * size)


def clip_metatiles(metas: Iterable, clip: ClipInfo, rebuild: Callable) -> List:
    """Metatiles touching the clip area; each writes only its tiles inside it.

    rebuild(mt, only) returns a copy of the metatile writing only the given
    core tiles (frozenset of (x, y)). Metatiles already restricted (tile list)
    keep that restriction as well. The render extent is unchanged, so labels
    and patterns match a render without clip.
    """
    area = clip.clip()  # must outlive the engine, which only points to it
    engine = QgsGeometry.createGeometryEngine(area.constGet())
    engine.prepareGeometry()

    # Keep each QgsGeometry in a variable: the engine gets only a pointer to
    # its content, which a temporary would free before the test runs.
    def touches(rect: QgsRectangle) -> bool:
        geom = QgsGeometry.fromRect(rect)
        return engine.intersects(geom.constGet())

    def inside(rect: QgsRectangle) -> bool:
        geom = QgsGeometry.fromRect(rect)
        return engine.contains(geom.constGet())

    kept = []
    for mt in metas:
        core = _tile_rect(mt.z, mt.x0, mt.y0, mt.x1, mt.y1)
        if not touches(core):
            continue
        if inside(core):
            kept.append(mt)
            continue
        tiles = frozenset(
            (x, y)
            for y in range(mt.y0, mt.y1 + 1)
            for x in range(mt.x0, mt.x1 + 1)
            if (mt.only is None or (x, y) in mt.only)
            and touches(_tile_rect(mt.z, x, y, x, y))
        )
        if tiles:
            kept.append(rebuild(mt, tiles))
    return kept


def _mercator_scale(boundary: QgsGeometry) -> float:
    """@mercator_scale of this render run (project variable set by
    xyz_tiles before the fade layer is built), else from the boundary centre."""
    scope = QgsExpressionContextUtils.projectScope(QgsProject.instance())
    value = scope.variable("mercator_scale")
    try:
        if value is not None and float(value) > 0:
            return float(value)
    except (TypeError, ValueError):
        pass
    y = boundary.boundingBox().center().y()
    lat = math.degrees(2 * math.atan(math.exp(y / 6378137.0)) - math.pi / 2)
    return 1 / math.cos(math.radians(lat))


def make_fade_layer(clip: ClipInfo, background: QColor) -> QgsVectorLayer:
    """Top layer: transparent at the boundary, tile background from fade_m outside.

    The fade zone (fade_m ground metres, @mercator_scale) is split into
    FADE_STEPS rings around the boundary, each filled with the background at
    a fixed opacity rising from 0 to 1; everything beyond is a solid fill.
    The rings are plain fills of precomputed geometries, so they are cheap to
    draw (a shapeburst gradient computed per metatile used to cost ~5 % of the
    whole render time) and seamless across metatiles. With fade_m = 0 it is a
    plain fill (hard edge).
    """
    boundary = clip.boundary()
    frame = QgsGeometry.fromRect(boundary.boundingBox().buffered(FRAME_MARGIN))
    layer = QgsVectorLayer("MultiPolygon?crs=EPSG:3857&field=a:double", FADE_LAYER_NAME, "memory")
    solid = QColor(background)
    solid.setAlpha(255)

    features = []

    def add(geom: QgsGeometry, alpha: float) -> None:
        if geom.isEmpty():
            return
        feature = QgsFeature(layer.fields())
        feature.setGeometry(geom)
        feature["a"] = alpha
        features.append(feature)

    inner = boundary
    if clip.fade_m > 0:
        fade = clip.fade_m * _mercator_scale(boundary)
        for i in range(1, FADE_STEPS + 1):
            outer = boundary.buffer(fade * i / FADE_STEPS, FADE_BUFFER_SEGMENTS)
            add(outer.difference(inner), (i - 0.5) / FADE_STEPS)
            inner = outer
    add(frame.difference(inner), 1.0)
    layer.dataProvider().addFeatures(features)

    fill = QgsSimpleFillSymbolLayer(solid, Qt.BrushStyle.SolidPattern, solid, Qt.PenStyle.NoPen)
    r, g, b = solid.red(), solid.green(), solid.blue()
    fill.setDataDefinedProperty(
        FILL_COLOR, QgsProperty.fromExpression(f'color_rgba({r}, {g}, {b}, round(255 * "a"))')
    )
    layer.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol([fill])))
    return layer


def make_line_layer(clip: ClipInfo) -> QgsVectorLayer:
    """Top layer: the boundary as a red dash-dot line (--clip-line).

    The symbol is not clipped to the map extent: QGIS would otherwise start
    the dash pattern anew at the cut, so it would jump at metatile edges.
    The whole ring is handed to Qt, whose dasher skips the parts outside the
    paint area but keeps counting their length (seamless pattern).
    """
    boundary = clip.boundary()
    rings = QgsGeometry(boundary.constGet().boundary())
    layer = QgsVectorLayer("MultiLineString?crs=EPSG:3857", LINE_LAYER_NAME, "memory")
    feature = QgsFeature()
    feature.setGeometry(rings)
    layer.dataProvider().addFeature(feature)

    color = QColor(LINE_COLOR)
    color.setAlphaF(LINE_OPACITY)
    line = QgsSimpleLineSymbolLayer(color, LINE_WIDTH_MM)
    line.setWidthUnit(Qgis.RenderUnit.Millimeters)
    line.setUseCustomDashPattern(True)
    line.setCustomDashVector(LINE_DASH_DOT_MM)
    line.setCustomDashPatternUnit(Qgis.RenderUnit.Millimeters)
    line.setPenCapStyle(Qt.PenCapStyle.FlatCap)
    line.setPenJoinStyle(Qt.PenJoinStyle.RoundJoin)
    symbol = QgsLineSymbol([line])
    symbol.setClipFeaturesToExtent(False)
    layer.setRenderer(QgsSingleSymbolRenderer(symbol))
    return layer
