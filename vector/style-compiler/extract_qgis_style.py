#!/usr/bin/env python3
"""
Read style/strassenraumkarte.qgz and write the parts the MapLibre style compiler needs as JSON.

    python3 vector/style-compiler/extract_qgis_style.py        # -> vector/style-compiler/qgis-style.json

No QGIS needed: the project is zipped XML. The output keeps QGIS names and units, so a
`git diff` of the JSON shows what a style change upstream really touched.

QGIS stacks one copy of nearly every layer per OSM `layer` value (>= 3 ... <= -2). The copies
are identical except for that filter, so each is stored once ("template") plus the buckets it
exists for. `order` lists the drawing order, bottom to top.
"""

import json
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
QGZ = ROOT / "style" / "strassenraumkarte.qgz"
OUT = Path(__file__).with_name("qgis-style.json")

# Cosmetic keys without influence on the compiled style.
SKIP_KEYS = re.compile(r"(map_unit_scale$|_unit_scale$|^force_rhr$|^clip_to_extent$|^is_animated$|^frame_rate$|^tid$)")
BUCKETS = {">=3": "l3p", "=2": "l2", "=1": "l1", "=0": "l0", "=-1": "lm1", "<=-2": "lm2"}
LAYER_COND = re.compile(
    r'\(?\s*(?:COALESCE\()?"layer"(?:,\s*0\))?\s*(>=|<=|=)\s*(-?\d+)(?:\s+OR\s+"layer"\s+IS\s+NULL)?\s*\)?'
)


def colour(value):
    m = re.match(r"^(\d+),(\d+),(\d+),(\d+)(,.*)?$", value or "")
    if not m:
        return value
    r, g, b, a = (int(m[i]) for i in range(1, 5))
    return f"rgba({r},{g},{b},{round(a / 255, 4):g})"


def options(el):
    """Direct <Option name= value=> children of a symbol layer / effect."""
    out = {}
    for x in (el if el is not None else []):
        k, v = x.get("name"), x.get("value")
        if x.tag != "Option" or k is None or v is None or SKIP_KEYS.search(k):
            continue
        out[k] = colour(v)
    return out


def data_defined(el):
    """Active data-defined properties: {name: expression}."""
    out = {}
    if el is None:
        return out
    for props in [o for o in el.iter("Option") if o.get("name") == "properties"][:1]:
        for o in props.findall("Option"):
            kv = {x.get("name"): x.get("value") for x in o.findall("Option")}
            if kv.get("active") != "true":
                continue
            if kv.get("expression"):
                out[o.get("name")] = kv["expression"].strip()
            elif kv.get("field"):
                out[o.get("name")] = f'"{kv["field"]}"'
    return out


def effects(el):
    """Enabled paint effects in drawing order (QGIS stack: first = bottom)."""
    if el is None or el.get("enabled") != "1":
        return []
    out = []
    for x in el.findall("effect"):
        # The effect's own <Option type="Map"> holds the flat list.
        flat = {}
        for y in x.iter("Option"):
            k, v = y.get("name"), y.get("value")
            if k and v is not None and not SKIP_KEYS.search(k):
                flat[k] = colour(v)
        if flat.pop("enabled", "1") == "1":
            out.append({"type": x.get("type"), **flat})
    # Only the source itself, unchanged: no effect at all.
    if [(e["type"], e.get("opacity", "1"), e.get("blend_mode", "0")) for e in out] == [("drawSource", "1", "0")]:
        return []
    return out


def symbol(el):
    out = {"type": el.get("type"), "alpha": float(el.get("alpha") or 1), "layers": []}
    dd = data_defined(el.find("data_defined_properties"))
    if dd:
        out["dd"] = dd
    for sl in el.findall("layer"):
        if sl.get("enabled") == "0":
            continue
        item = {"class": sl.get("class"), "pass": int(sl.get("pass") or 0), "props": options(sl.find("Option"))}
        dd = data_defined(sl.find("data_defined_properties"))
        if dd:
            item["dd"] = dd
        fx = effects(sl.find("effect"))
        if fx:
            item["effects"] = fx
        subs = [symbol(s) for s in sl.findall("symbol")]
        if subs:
            item["symbol"] = subs[0]
        out["layers"].append(item)
    return out


def scale(value):
    v = float(value or 0)
    return v if v > 0 else None


def rules(el, symbols, parent=None, lo=None, hi=None):
    """Flatten nested rules; a child inherits filter and scale range."""
    out = []
    for r in el.findall("rule"):
        if r.get("checkstate") == "0":
            continue
        f = (r.get("filter") or "").strip()
        is_else = f == "ELSE"
        f = "" if is_else else f
        full = f"({parent}) AND ({f})" if parent and f else (f or parent or "")
        rlo = scale(r.get("scalemindenom")) or lo
        rhi = scale(r.get("scalemaxdenom")) or hi
        if r.get("symbol") in symbols:
            rule = {"label": r.get("label") or "", "filter": full, "symbol": symbol(symbols[r.get("symbol")])}
            if is_else:
                rule["else"] = True  # matches what no sibling rule matched
            if rlo:
                rule["maxDetailScale"] = rlo
            if rhi:
                rule["minDetailScale"] = rhi
            out.append(rule)
        out += rules(r, symbols, full, rlo, rhi)
    return out


def renderer(el):
    if el is None or el.get("type") == "nullSymbol":
        return None
    if el.get("type") == "mergedFeatureRenderer":
        return {**renderer(el.find("renderer-v2")), "merged": True}
    symbols = {s.get("name"): s for s in (el.find("symbols") if el.find("symbols") is not None else [])}
    out = {"symbolLevels": el.get("symbollevels") == "1", "rules": []}
    order = [
        {"expr": re.sub(r"\s+", " ", o.text or "").strip(), "asc": o.get("asc") == "1", "nullsFirst": o.get("nullsFirst") == "1"}
        for o in el.iter("orderByClause")
    ]
    # `tid` is the stable tie-break the project adds everywhere: the export keeps it as feature order.
    out["orderBy"] = [o for o in order if o["expr"] != '"tid"']
    fx = effects(el.find("effect"))
    if fx:
        out["effects"] = fx
    if el.get("type") == "categorizedSymbol":
        out["attr"] = el.get("attr")
        for c in el.find("categories"):
            if c.get("render") == "false":
                continue
            out["rules"].append(
                {"label": c.get("label") or "", "value": c.get("value") or "", "symbol": symbol(symbols[c.get("symbol")])}
            )
    elif el.get("type") == "RuleRenderer":
        out["rules"] = rules(el.find("rules"), symbols)
    else:
        out["rules"] = [{"label": "", "filter": "", "symbol": symbol(s)} for s in symbols.values()]
    return out


def label_settings(s):
    ts, buf = s.find("text-style"), s.find(".//text-buffer")
    keep = lambda e, keys: {k: colour(e.get(k)) for k in keys if e is not None and e.get(k) not in (None, "")}
    return {
        "text": keep(ts, ["fieldName", "isExpression", "fontFamily", "namedStyle", "fontSize", "fontSizeUnit", "textColor", "textOpacity"]),
        "buffer": keep(buf, ["bufferDraw", "bufferSize", "bufferSizeUnits", "bufferColor", "bufferOpacity"]),
        "placement": keep(s.find("placement"), ["placement", "placementFlags", "dist", "distUnits", "offsetType", "quadOffset", "xOffset", "yOffset", "priority"]),
        "rendering": keep(s.find("rendering"), ["scaleVisibility", "scaleMin", "scaleMax", "obstacle"]),
        "dd": data_defined(s.find("dd_properties")),
    }


def labels(el):
    if el is None:
        return []
    if el.get("type") == "simple":
        return [{"label": "", "filter": "", **label_settings(s)} for s in el.findall("settings")]
    out = []
    for r in el.iter("rule"):
        if r.get("active") == "0":
            continue
        for s in r.findall("settings"):
            item = {"label": r.get("description") or "", "filter": r.get("filter") or "", **label_settings(s)}
            if scale(r.get("scalemindenom")):
                item["maxDetailScale"] = scale(r.get("scalemindenom"))
            if scale(r.get("scalemaxdenom")):
                item["minDetailScale"] = scale(r.get("scalemaxdenom"))
            out.append(item)
    return out


def main():
    with zipfile.ZipFile(QGZ) as z:
        qgs = next(n for n in z.namelist() if n.endswith(".qgs"))
        root = ET.fromstring(z.read(qgs))

    tree = root.find("layer-tree-group")
    custom = tree.find("custom-order")
    nodes = list(tree.iter("layer-tree-layer"))
    order = [n.get("id") for n in nodes]
    if custom is not None and custom.get("enabled") == "1":
        order = [i.text for i in custom.findall("item")]
    hidden = {n.get("id") for n in nodes if n.get("checked") != "Qt::Checked"}
    for group in tree.iter("layer-tree-group"):
        if group.get("checked") == "Qt::Unchecked":
            hidden |= {n.get("id") for n in group.iter("layer-tree-layer")}

    by_id = {m.findtext("id"): m for m in root.find("projectlayers").findall("maplayer")}
    templates, sequence, signatures = {}, [], {}
    for layer_id in reversed(order):  # QGIS lists top first
        ml = by_id.get(layer_id)
        if ml is None or layer_id in hidden:
            continue
        source = ml.findtext("datasource") or ""
        m = re.search(r'table="([^"]+)"(?:\."([^"]+)")?', source)
        if not m:
            continue
        sql = re.search(r" sql=(.*)$", source, re.S)
        sql = re.sub(r"\s+", " ", sql.group(1)).strip() if sql else ""
        bucket = LAYER_COND.search(sql)
        rest = sql
        if bucket:
            bucket_id = BUCKETS[f"{bucket[1]}{bucket[2]}"]
            rest = re.sub(r"^\s*AND\s+|\s+AND\s*$", "", (sql[: bucket.start()] + sql[bucket.end() :])).strip()
            # "(a) AND" leaves the outer brackets of the remaining condition in place.
        else:
            bucket_id = None
        name = ml.findtext("layername")
        body = {"name": name, "table": m.group(2) or m.group(1), "filter": rest}
        if ml.get("hasScaleBasedVisibilityFlag") == "1":
            if scale(ml.get("minScale")) and scale(ml.get("minScale")) < 1e8:
                body["minDetailScale"] = scale(ml.get("minScale"))
            if scale(ml.get("maxScale")):
                body["maxDetailScale"] = scale(ml.get("maxScale"))
        body["opacity"] = round(float(ml.findtext("layerOpacity") or 1), 4)
        body["blend"] = int(ml.findtext("blendMode") or 0)
        r = renderer(ml.find("renderer-v2"))
        if r:
            body["renderer"] = r
        if ml.get("labelsEnabled") == "1":
            body["labels"] = labels(ml.find("labeling"))

        sig = json.dumps(body, sort_keys=True)
        if name in templates and signatures[name] != sig:
            # A bucket copy that drifted from its siblings gets its own template.
            print(f"note: '{name}' differs in bucket {bucket_id}", file=sys.stderr)
            name = f"{name} [{bucket_id}]"
        templates.setdefault(name, {**body, "buckets": []})
        signatures[name] = sig
        if bucket_id:
            templates[name]["buckets"].append(bucket_id)
        sequence.append([name, bucket_id])

    OUT.write_text(json.dumps({"templates": list(templates.values()), "order": sequence}, indent=1, ensure_ascii=False) + "\n")
    print(f"{len(sequence)} layers, {len(templates)} templates -> {OUT.relative_to(ROOT)} ({OUT.stat().st_size // 1024} KiB)")


if __name__ == "__main__":
    main()
