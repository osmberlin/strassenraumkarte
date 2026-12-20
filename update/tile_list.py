#!/usr/bin/env python3
"""
Turn the change boxes of `render_diff.py diff` into the list of tiles to render.

Every changed row (its old and its new bounding box) marks the tiles it
touches, per zoom level. The box is first widened by what the style draws
beyond the geometry:

  --buffer-m   ground metres, for symbols sized in metres (tree crowns up to
               ~25 m, vehicles, arrows, shadows); scaled to map units with the
               Web Mercator factor 1/cos(latitude) of the area
  --buffer-px  screen pixels at each zoom, for text and pixel-sized markers

Tiles outside the area bbox or the zoom range are left out. The list (one
z/x/y per line) goes to `render/xyz_tiles.py --tile-list`, which renders the
same metatiles as a full render and writes only these tiles.

Usage (from repository root):
  update/tile_list.py --changes changes.geojson --bbox 13.23,52.41,13.54,52.58 \\
      --zmin 13 --zmax 20 --out tiles.txt [--summary summary.json] [--geojson tiles.geojson]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

ORIGIN = 20037508.342789244  # half the EPSG:3857 world width
WORLD = 2 * ORIGIN
TILE_PX = 256

DEFAULT_BUFFER_M = 15.0
DEFAULT_BUFFER_PX = 32.0


def lonlat_to_3857(lon: float, lat: float) -> tuple[float, float]:
    lat = max(-85.05112878, min(85.05112878, lat))
    x = lon * ORIGIN / 180.0
    y = math.log(math.tan((90.0 + lat) * math.pi / 360.0)) * 6378137.0
    return x, y


def tile_size(z: int) -> float:
    return WORLD / (2**z)


def tile_range(minx: float, miny: float, maxx: float, maxy: float, z: int) -> tuple[int, int, int, int]:
    """Tiles (x0, x1, y0, y1) touching a box in EPSG:3857 (XYZ: y grows southwards)."""
    size = tile_size(z)
    n = 2**z
    x0 = int(math.floor((minx + ORIGIN) / size))
    x1 = int(math.floor((maxx + ORIGIN) / size))
    y0 = int(math.floor((ORIGIN - maxy) / size))
    y1 = int(math.floor((ORIGIN - miny) / size))
    clamp = lambda v: max(0, min(n - 1, v))  # noqa: E731
    return clamp(x0), clamp(x1), clamp(y0), clamp(y1)


def area_tile_range(bbox: tuple[float, float, float, float], z: int) -> tuple[int, int, int, int]:
    """Tiles a full render of the WGS84 bbox covers (as xyz_tiles.tile_range_for_bbox)."""
    xmin, ymin, xmax, ymax = bbox
    n = 2**z
    x0 = int((xmin + 180.0) / 360.0 * n)
    x1 = int((xmax + 180.0) / 360.0 * n)

    def ty(lat: float) -> int:
        lat = max(-85.05112878, min(85.05112878, lat))
        r = math.radians(lat)
        return int((1.0 - math.log(math.tan(r) + 1.0 / math.cos(r)) / math.pi) / 2.0 * n)

    y0 = ty(ymax)
    y1 = ty(ymin)
    clamp = lambda v: max(0, min(n - 1, v))  # noqa: E731
    return clamp(x0), clamp(x1), clamp(y0), clamp(y1)


def build(
    boxes: list[tuple[float, float, float, float]],
    bbox: tuple[float, float, float, float],
    zmin: int,
    zmax: int,
    buffer_m: float,
    buffer_px: float,
) -> dict[int, set[tuple[int, int]]]:
    mid_lat = (bbox[1] + bbox[3]) / 2.0
    scale = 1.0 / math.cos(math.radians(mid_lat))
    tiles: dict[int, set[tuple[int, int]]] = {}
    for z in range(zmin, zmax + 1):
        ax0, ax1, ay0, ay1 = area_tile_range(bbox, z)
        pad = buffer_m * scale + buffer_px * tile_size(z) / TILE_PX
        found: set[tuple[int, int]] = set()
        for minx, miny, maxx, maxy in boxes:
            x0, x1, y0, y1 = tile_range(minx - pad, miny - pad, maxx + pad, maxy + pad, z)
            x0, x1 = max(x0, ax0), min(x1, ax1)
            y0, y1 = max(y0, ay0), min(y1, ay1)
            if x0 > x1 or y0 > y1:
                continue
            for x in range(x0, x1 + 1):
                for y in range(y0, y1 + 1):
                    found.add((x, y))
        tiles[z] = found
    return tiles


def read_boxes(path: Path) -> tuple[list[tuple[float, float, float, float]], dict]:
    data = json.loads(path.read_text())
    boxes = []
    for f in data.get("features", []):
        ring = f["geometry"]["coordinates"][0]
        xs = [p[0] for p in ring]
        ys = [p[1] for p in ring]
        boxes.append((min(xs), min(ys), max(xs), max(ys)))
    return boxes, data.get("properties", {})


def tile_polygon(z: int, x: int, y: int) -> list:
    size = tile_size(z)
    minx = -ORIGIN + x * size
    maxx = minx + size
    maxy = ORIGIN - y * size
    miny = maxy - size

    def ll(px: float, py: float) -> list:
        lon = px / ORIGIN * 180.0
        lat = math.degrees(2 * math.atan(math.exp(py / 6378137.0)) - math.pi / 2)
        return [round(lon, 7), round(lat, 7)]

    return [[ll(minx, miny), ll(maxx, miny), ll(maxx, maxy), ll(minx, maxy), ll(minx, miny)]]


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--changes", type=Path, required=True, help="GeoJSON from render_diff.py diff --out")
    p.add_argument("--bbox", required=True, help="Area bbox xmin,ymin,xmax,ymax (WGS84), as for the full render")
    p.add_argument("--zmin", type=int, default=15)
    p.add_argument("--zmax", type=int, default=20)
    p.add_argument("--buffer-m", type=float, default=DEFAULT_BUFFER_M, help=f"Ground metres around each change (default: {DEFAULT_BUFFER_M})")
    p.add_argument("--buffer-px", type=float, default=DEFAULT_BUFFER_PX, help=f"Pixels around each change at every zoom (default: {DEFAULT_BUFFER_PX})")
    p.add_argument("--out", type=Path, required=True, help="Tile list, one z/x/y per line")
    p.add_argument("--summary", type=Path, help="JSON with tile counts per zoom")
    p.add_argument("--geojson", type=Path, help="Tile outlines (WGS84) for a map view")
    args = p.parse_args(argv)

    try:
        bbox = tuple(float(v) for v in args.bbox.split(","))
        assert len(bbox) == 4
    except (ValueError, AssertionError):
        print(f"Invalid --bbox: {args.bbox}", file=sys.stderr)
        return 1

    boxes, props = read_boxes(args.changes)
    tiles = build(boxes, bbox, args.zmin, args.zmax, args.buffer_m, args.buffer_px)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w") as fh:
        for z in sorted(tiles):
            for x, y in sorted(tiles[z]):
                fh.write(f"{z}/{x}/{y}\n")

    per_zoom = {z: len(t) for z, t in sorted(tiles.items())}
    total = sum(per_zoom.values())
    print(f"{len(boxes)} change boxes → {total} tiles (" + ", ".join(f"z{z}: {n}" for z, n in per_zoom.items()) + ")")

    if args.summary:
        args.summary.write_text(
            json.dumps(
                {
                    "changes": len(boxes),
                    "tiles": total,
                    "per_zoom": per_zoom,
                    "buffer_m": args.buffer_m,
                    "buffer_px": args.buffer_px,
                    "diff": props,
                },
                indent=2,
            )
        )
    if args.geojson:
        feats = [
            {"type": "Feature", "properties": {"z": z, "x": x, "y": y}, "geometry": {"type": "Polygon", "coordinates": tile_polygon(z, x, y)}}
            for z in sorted(tiles)
            for x, y in sorted(tiles[z])
        ]
        args.geojson.write_text(json.dumps({"type": "FeatureCollection", "features": feats}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
