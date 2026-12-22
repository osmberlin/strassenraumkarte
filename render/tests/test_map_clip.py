"""Tests for render/map_clip.py (optional boundary clip of the tile renderer).

Run from the repository root:
  python3 -m unittest discover -s render/tests -v
"""

from __future__ import annotations

import dataclasses
import os
import sys
import unittest
from typing import FrozenSet, Optional, Tuple

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from qgis.core import Qgis, QgsApplication, QgsGeometry, QgsRectangle  # noqa: E402
from qgis.PyQt.QtGui import QColor  # noqa: E402

import map_clip  # noqa: E402

QgsApplication.setPrefixPath("/usr", True)
_APP = QgsApplication([], False)
_APP.initQgis()


@dataclasses.dataclass(frozen=True)
class Meta:
    z: int
    x0: int
    x1: int
    y0: int
    y1: int
    only: Optional[FrozenSet[Tuple[int, int]]] = None


def rebuild(mt, only):
    return dataclasses.replace(mt, only=only)


def clip_for_tiles(z: int, x0: int, y0: int, x1: int, y1: int, inset: float = 0.25) -> map_clip.ClipInfo:
    """A clip area covering tiles x0..x1/y0..y1, shrunk a bit so neighbours do not touch."""
    rect = map_clip._tile_rect(z, x0, y0, x1, y1)
    size = rect.width() / (x1 - x0 + 1)
    inner = QgsRectangle(rect.xMinimum() + inset * size, rect.yMinimum() + inset * size,
                         rect.xMaximum() - inset * size, rect.yMaximum() - inset * size)
    wkt = QgsGeometry.fromRect(inner).asWkt()
    return map_clip.ClipInfo(1, "test", 100.0, wkt, wkt)


class ClipMetatilesTest(unittest.TestCase):
    def test_partial_inside_outside(self):
        z = 10
        clip = clip_for_tiles(z, 2, 2, 5, 5)
        metas = [
            Meta(z, 0, 3, 0, 3),    # overlaps tiles 2..3 x 2..3
            Meta(z, 8, 11, 8, 11),  # far away
            Meta(z, 3, 4, 3, 4),    # fully inside the clip area
        ]
        kept = map_clip.clip_metatiles(metas, clip, rebuild)
        self.assertEqual(len(kept), 2)
        self.assertEqual(kept[0].only, frozenset({(2, 2), (3, 2), (2, 3), (3, 3)}))
        self.assertIsNone(kept[1].only)  # all its tiles are written

    def test_keeps_tile_list_restriction(self):
        z = 10
        clip = clip_for_tiles(z, 2, 2, 5, 5)
        mt = Meta(z, 0, 3, 0, 3, only=frozenset({(0, 0), (3, 3)}))
        kept = map_clip.clip_metatiles([mt], clip, rebuild)
        self.assertEqual([m.only for m in kept], [frozenset({(3, 3)})])
        mt = Meta(z, 0, 3, 0, 3, only=frozenset({(0, 0)}))
        self.assertEqual(map_clip.clip_metatiles([mt], clip, rebuild), [])

    def test_order_preserved(self):
        z = 10
        clip = clip_for_tiles(z, 0, 0, 20, 20)
        metas = [Meta(z, x, x, 1, 1) for x in (5, 1, 3)]
        kept = map_clip.clip_metatiles(metas, clip, rebuild)
        self.assertEqual([m.x0 for m in kept], [5, 1, 3])


class FadeLayerTest(unittest.TestCase):
    def test_layers(self):
        clip = clip_for_tiles(12, 10, 10, 12, 12)
        for fade, symbol_type in ((100.0, "GeometryGenerator"), (0.0, "SimpleFill")):
            info = dataclasses.replace(clip, fade_m=fade)
            layer = map_clip.make_fade_layer(info, QColor("#ededed"))
            self.assertTrue(layer.isValid())
            self.assertEqual(layer.featureCount(), 1)
            geom = next(layer.getFeatures()).geometry()
            self.assertFalse(geom.contains(QgsGeometry.fromWkt(info.boundary_wkt).centroid()))
            sym = layer.renderer().symbol()
            self.assertEqual(sym.symbolLayer(0).layerType(), symbol_type)


class LineLayerTest(unittest.TestCase):
    def test_layer(self):
        info = dataclasses.replace(clip_for_tiles(12, 10, 10, 12, 12), line=True)
        layer = map_clip.make_line_layer(info)
        self.assertTrue(layer.isValid())
        self.assertEqual(layer.featureCount(), 1)
        geom = next(layer.getFeatures()).geometry()
        self.assertEqual(geom.type(), Qgis.GeometryType.Line)
        boundary = QgsGeometry.fromWkt(info.boundary_wkt)
        self.assertAlmostEqual(geom.length(), boundary.length(), places=3)
        sym = layer.renderer().symbol()
        self.assertFalse(sym.clipFeaturesToExtent())
        self.assertTrue(sym.symbolLayer(0).useCustomDashPattern())
        self.assertEqual(len(sym.symbolLayer(0).customDashVector()), 4)

    def test_dict_roundtrip(self):
        info = dataclasses.replace(clip_for_tiles(12, 10, 10, 12, 12), line=True)
        self.assertEqual(map_clip.ClipInfo.from_dict(info.as_dict()), info)
        old = info.as_dict()
        del old["line"]
        self.assertFalse(map_clip.ClipInfo.from_dict(old).line)


if __name__ == "__main__":
    unittest.main()
