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
    QgsFeature,
    QgsFillSymbol,
    QgsGeometry,
    QgsGeometryGeneratorSymbolLayer,
    QgsLineSymbol,
    QgsProperty,
    QgsRectangle,
    QgsShapeburstFillSymbolLayer,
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
# Data-defined shapeburst distance: QGIS 4 only has the scoped enum
# (Property.ShapeburstMaxDistance), QGIS 3 the old unscoped name.
SHAPEBURST_MAX_DISTANCE = (
    QgsSymbolLayer.Property.ShapeburstMaxDistance
    if hasattr(QgsSymbolLayer.Property, "ShapeburstMaxDistance")
    else QgsSymbolLayer.PropertyShapeburstMaxDistance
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


def make_fade_layer(clip: ClipInfo, background: QColor) -> QgsVectorLayer:
    """Top layer: transparent at the boundary, tile background from fade_m outside.

    One polygon (frame minus boundary) with a shapeburst gradient over
    fade_m ground metres (@mercator_scale). The renderer draws it clipped to
    the map extent plus a margin wider than the fade, so the cut at the
    margin never shows (metatiles stay seamless). With fade_m = 0 it is a
    plain fill (hard edge).
    """
    boundary = clip.boundary()
    frame = QgsGeometry.fromRect(boundary.boundingBox().buffered(FRAME_MARGIN))
    outside = frame.difference(boundary)
    layer = QgsVectorLayer("MultiPolygon?crs=EPSG:3857", FADE_LAYER_NAME, "memory")
    feature = QgsFeature()
    feature.setGeometry(outside)
    layer.dataProvider().addFeature(feature)

    solid = QColor(background)
    solid.setAlpha(255)
    if clip.fade_m <= 0:
        fill = QgsSimpleFillSymbolLayer(solid, Qt.BrushStyle.SolidPattern, solid, Qt.PenStyle.NoPen)
        layer.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol([fill])))
        return layer

    clear = QColor(solid)
    clear.setAlpha(0)
    burst = QgsShapeburstFillSymbolLayer(clear, solid)
    burst.setUseWholeShape(False)
    burst.setDistanceUnit(Qgis.RenderUnit.MapUnits)
    burst.setMaxDistance(clip.fade_m)
    burst.setBlurRadius(0)
    fade_expr = f"{clip.fade_m!r} * @mercator_scale"
    burst.setDataDefinedProperty(
        SHAPEBURST_MAX_DISTANCE, QgsProperty.fromExpression(fade_expr)
    )
    gen = QgsGeometryGeneratorSymbolLayer.create({"SymbolType": "Fill"})
    gen.setSymbolType(Qgis.SymbolType.Fill)
    # 150 mm of screen distance as for the other shapeburst layers, plus
    # twice the fade width, so the gradient from the cut edge stays outside.
    gen.setGeometryExpression(
        "intersection($geometry, buffer(@map_extent, "
        f"150 * @map_scale / 1000 + 2 * {fade_expr} + 20))"
    )
    gen.setSubSymbol(QgsFillSymbol([burst]))
    layer.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol([gen])))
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
