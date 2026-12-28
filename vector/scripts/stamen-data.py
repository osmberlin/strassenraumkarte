# /// script
# requires-python = ">=3.11"
# dependencies = ["shapely>=2", "pyproj"]
# ///
"""Data of the Stamen examples (`stamen.html`) → `src/stamen/data/`.

  osmium extract -b 10.2,51.55,11.2,52.0 -s smart germany-latest.osm.pbf -o harz.osm.pbf
  osmium extract -b 13.40,52.48,13.46,52.51 -s smart berlin-latest.osm.pbf -o city.osm.pbf
  uv run scripts/stamen-data.py harz.osm.pbf city.osm.pbf

Source: © OpenStreetMap contributors (ODbL).
"""
import json
import subprocess
import sys
from pathlib import Path

from pyproj import Transformer
from shapely import make_valid, set_precision, transform
from shapely.geometry import box, mapping, shape
from shapely.ops import linemerge, unary_union

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "src/stamen/data"
to_metres = Transformer.from_crs(4326, 3857, always_xy=True).transform
to_degrees = Transformer.from_crs(3857, 4326, always_xy=True).transform


def features(pbf, *filters):
    """OSM objects with one of these tags, in Web Mercator metres."""
    small = Path(pbf).with_suffix(".filtered.pbf")
    subprocess.run(["osmium", "tags-filter", "--no-progress", "--overwrite", "-o", small, pbf, *filters], check=True)
    out = subprocess.run(["osmium", "export", "--no-progress", "-f", "geojsonseq", "-x", "print_record_separator=false", small], check=True, capture_output=True, text=True)
    for row in out.stdout.splitlines():
        f = json.loads(row)
        yield f["properties"], transform(shape(f["geometry"]), to_metres, interleaved=False)


def parts(geometry, kind):
    if geometry.geom_type == kind:
        return [geometry]
    return [p for g in getattr(geometry, "geoms", []) for p in parts(g, kind)]


def write(name, rows, digits):
    def rounded(c):
        return [round(v, digits) for v in c] if isinstance(c[0], float) else [rounded(x) for x in c]

    out = []
    # `set_precision` keeps areas valid: rings that cross make triangles that cover each other.
    rows = [(p, set_precision(transform(g, to_degrees, interleaved=False), 10**-digits)) for p, g in rows]
    for properties, part in [(p, x) for p, g in rows for x in parts(g, "LineString") + parts(g, "Polygon")]:
        g = mapping(part)
        out.append({"type": "Feature", "properties": properties, "geometry": {"type": g["type"], "coordinates": rounded(json.loads(json.dumps(g["coordinates"])))}})
    DATA.mkdir(parents=True, exist_ok=True)
    path = DATA / f"{name}.json"
    path.write_text(json.dumps({"type": "FeatureCollection", "features": out}, ensure_ascii=False, separators=(",", ":")))
    print(name, len(out), f"{path.stat().st_size / 1024:.0f} KB")


def origin(p):
    """Corner of an area inside its tile of zoom 14, for `fill-pattern-origin-*`."""
    x, _, _, y = p.bounds
    world = 2 * 20037508.342789244
    return {"ox": round((x / world + 0.5) * 2**14 % 1, 6), "oy": round((0.5 - y / world) * 2**14 % 1, 6)}


def areas(found, frame, tolerance, smallest, gap=0.0):
    """One class of areas without overlaps: joined, simplified, without tiny parts. `gap` closes gaps and drops spurs."""
    joined = unary_union([make_valid(g) for g in found if g.geom_type.endswith("Polygon")])
    if gap:
        joined = joined.simplify(gap / 4).buffer(gap).buffer(-2 * gap).buffer(gap)
    # Opened by half the tolerance: no parts that touch in a point, they break the triangles of MapLibre.
    joined = make_valid(joined.simplify(tolerance)).buffer(-tolerance / 2, join_style="mitre").buffer(tolerance / 2, join_style="mitre").intersection(frame)
    for p in parts(joined, "Polygon"):
        if p.area >= smallest:
            yield type(p)(p.exterior, [r for r in p.interiors if type(p)(r).area >= smallest])


def harz(pbf):
    frame = box(*to_metres(10.36, 51.66), *to_metres(10.98, 51.92))
    classes = {
        "farmland": {"landuse": {"farmland", "orchard", "vineyard"}},
        "grass": {"landuse": {"meadow", "grass"}, "natural": {"grassland", "heath", "scrub"}},
        "wood": {"landuse": {"forest"}, "natural": {"wood"}},
        "urban": {"landuse": {"residential", "industrial", "commercial", "retail"}},
        "water": {"natural": {"water"}},
    }
    found = {c: [] for c in classes}
    for tags, g in features(pbf, "a/landuse", "a/natural"):
        for c, rules in classes.items():
            if any(tags.get(k) in v for k, v in rules.items()):
                found[c].append(g)
    write("harz", [({"class": "land"}, frame)] + [({"class": c}, p) for c in classes for p in areas(found[c], frame, 90, 180_000 if c != "water" else 60_000)], 4)
    # The second dataset of the article: few, large shapes.
    write("harz-coarse", [({"class": c}, p) for c in ["farmland", "wood"] for p in areas(found[c], frame, 250, 6_000_000, gap=700)], 3)


def city(pbf):
    frame = box(*to_metres(13.412, 52.4870), *to_metres(13.445, 52.5020))
    green, water, buildings, roads = [], [], [], {}
    major = {"primary", "secondary", "tertiary"}
    minor = {"residential", "living_street", "unclassified", "pedestrian"}
    for tags, g in features(pbf, "a/landuse", "a/natural=water", "a/leisure", "a/building", "w/highway"):
        if g.geom_type.endswith("Polygon"):
            if "building" in tags:
                buildings.append(g)
            elif tags.get("natural") == "water":
                water.append(g)
            elif tags.get("leisure") in {"park", "garden", "playground", "pitch"} or tags.get("landuse") in {"grass", "cemetery", "forest"}:
                green.append(g)
        elif g.geom_type == "LineString" and tags.get("highway") in major | minor:
            key = (tags.get("name", ""), "major" if tags["highway"] in major else "minor")
            roads.setdefault(key, []).append(g)
    rows = [({"class": "green", **origin(p)}, p) for p in areas(green, frame, 2, 700)]
    rows += [({"class": "water"}, p) for p in areas(water, frame, 1, 200)]
    rows += [({"class": "building", **origin(p)}, p) for p in areas(buildings, frame, 0.8, 250)]
    for (name, kind), lines in roads.items():
        merged = linemerge(unary_union([g for g in lines])) if len(lines) > 1 else lines[0]
        rows += [({"class": kind, "name": name}, p) for p in parts(merged.simplify(0.7).intersection(frame), "LineString") if p.length > 40]
    write("city", rows, 6)


harz(sys.argv[1])
city(sys.argv[2])
