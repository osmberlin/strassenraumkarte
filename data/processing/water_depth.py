#!/usr/bin/env python3
"""
Precompute the water depth shading (table water_body_depth).

The layer "water body (depth effect)" used a whole-shape shapeburst fill on
water_body_dissolved: transparent at the shore, dark blue in the middle. QGIS
computed it per metatile on the geometry clipped to the metatile, which was
slow (several seconds per metatile) and drew seams/pyramids where a large
water polygon crossed metatile borders.

This script computes a seamless replacement once in the data pipeline. Per
water polygon (each one normalised on its own, like the old whole-shape fill):

  a0(p) = t(p) / R(p)

  t  shore distance of p (inside the water polygon)
  R  regional depth scale: the largest shore distance within REGION_M of p
     (inside the same polygon), smoothed. A pond or lake smaller than REGION_M
     gets its own maximum, a narrow canal next to a wide river stays light.

a0 has creases along the medial axis (between islands, in corners). The final
field is the signed shore distance / R, blurred with a gaussian whose sigma
grows with the local depth (BLUR_K * R), and normalised again like a0. It is
smooth everywhere and still 0 at the shore.

This "lake model" gives every widening its own dark core, which is wrong for
flowing and artificial channel water: a harbour basin or a widening of a canal
became darker than the canal itself. Water polygons tagged as channel water
(water=river, canal, harbour, basin, lock, ... in public.water_body, see
RIVER_WATER) therefore use a "channel model":

  a = RIVER_DEPTH * min(t / T, 1)

  T  typical channel half-width: harmonic mean of the shore distance on the
     medial axis of the channel water within ~CHANNEL_M (narrow parts weigh
     more), smoothed.

The channel field rises from the shore to half the typical width and then stays
on a plateau, so a basin is never darker than the middle of the channel next to
it. It is blurred like the lake field (sigma BLUR_K * T). Channel water wider
than about 2 * WIDE_M (e.g. a lake-like bay tagged water=river) is shaded with
the lake model again; between the two models the result is blended over ~MIX_M.

The field is computed on a raster (GDAL proximity, numpy), contoured into
STEPS bands (GDAL contour polygons) and stored with the band's mid value in
column a. The band edges are not equally spaced in a but in the rendered colour
(see band_levels): the style's depth fill darkens slowly near the shore and fast
towards the deepest point, so equal steps in a gave invisible bands near the
shore and visible 2-3 level steps in the middle of lakes. The outermost band
(rendered less than one colour level from plain water) is left out, so the bands
never reach beyond the shore. Large polygons (the river network) are processed
in tiles with a margin as wide as the local context needs. The band outlines
are simplified per raster job as one coverage (ST_CoverageSimplify), so
neighbouring bands keep their shared edges: no gaps or overlaps, even in tiny
ponds where the bands are only centimetres apart. Finally the bands are cut
into small pieces (ST_Subdivide) so QGIS fetches only nearby geometry per
metatile, and the rings are oriented consistently (shells counter-clockwise,
holes clockwise): with mixed orientation, Qt's antialiasing drew bands that are
narrower than a pixel too dark.

Needs Python 3 with the GDAL bindings (osgeo) and numpy; PostGIS >= 3.4 with
GEOS >= 3.12 (ST_CoverageSimplify).

Usage (data_preparation.sh calls it after water_body.sql):
  python3 processing/water_depth.py [--workers N]
Connection: DB_NAME, DB_HOST, DB_PORT, DB_USER (as data/db_config.sh).
"""

from __future__ import annotations

import argparse
import math
import multiprocessing as mp
import os
import sys
import time

import numpy as np
from osgeo import gdal, ogr, osr

gdal.UseExceptions()
ogr.UseExceptions()

TABLE = "water_body_depth"
STEPS = 40  # bands from shore to the deepest point (about one 8-bit colour level each)
REGION_M = 1000.0  # radius for the regional depth scale R (ground metres)
SMOOTH_M = 100.0  # gaussian sigma applied to R (ground metres)
COARSE_M = 8.0  # grid for R (it is smooth; ground metres)
LEVEL_Q = 1.05  # level factor when computing R
BLUR_K = 0.3  # sigma of the field blur, relative to R
RES_MIN_M, RES_MAX_M = 0.25, 2.0  # raster resolution range (by polygon size)
BAND_MIN_M = 0.25  # small water: fewer bands, at least this far apart
SIMPLIFY_M = 0.5  # simplification of the band outlines (coverage-preserving)
TILE_PX = 1500  # tile core size for large polygons
SUBDIVIDE = 256  # max vertices per stored piece
# Colours of the style (layers "water body" and "water body (depth effect)" in strassenraumkarte.qgz);
# only used to space the band edges evenly in the rendered colour. Keep in sync with the style.
WATER_RGB = (186, 216, 228)  # water fill
DEPTH_RGB0, DEPTH_RGB1 = (225, 240, 245), (0, 85, 140)  # depth fill colour at a = 0 and a = 1 (linear in a)
DEPTH_ALPHA = 0.18  # depth fill alpha at a = 1 (linear in a)
# Channel model (flowing / artificial channel water, by the OSM water=* tag)
RIVER_WATER = ("river", "canal", "harbour", "basin", "lock", "stream", "ditch", "drain", "fishpass", "moat", "wastewater")
RIVER_DEPTH = 0.6  # a on the plateau of channel water
CHANNEL_M = 1000.0  # radius for the typical channel half-width T (ground metres)
CHANNEL_SMOOTH_M = 30.0  # gaussian sigma applied to T (ground metres)
SPUR_M = 50.0  # medial-axis cells below 0.6 x the largest shore distance within this radius are shore spurs
MIX_M = 15.0  # gaussian sigma of the transition between channel and lake model (ground metres)
WIDE_M = (80.0, 120.0)  # half-width range in which channel water changes over to the lake model (ground metres)

SRS = osr.SpatialReference()
SRS.ImportFromEPSG(3857)


def log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  [INFO]      {msg}", flush=True)


def pg_dsn() -> str:
    return "PG:dbname='{}' host='{}' port='{}' user='{}'".format(
        os.environ.get("DB_NAME", "strassenraumkarte"),
        os.environ.get("DB_HOST", "localhost"),
        os.environ.get("DB_PORT", "5433"),
        os.environ.get("DB_USER", "postgres"),
    )


# ---------------------------------------------------------------- raster helpers


def mem_raster(w: int, h: int, gt, dtype=gdal.GDT_Float32):
    ds = gdal.GetDriverByName("MEM").Create("", w, h, 1, dtype)
    ds.SetGeoTransform(gt)
    ds.SetProjection(SRS.ExportToWkt())
    return ds


def rasterize(geom: ogr.Geometry, w: int, h: int, gt) -> np.ndarray:
    ds = mem_raster(w, h, gt, gdal.GDT_Byte)
    src = ogr.GetDriverByName("Memory").CreateDataSource("r")
    lyr = src.CreateLayer("w", SRS, ogr.wkbMultiPolygon)
    f = ogr.Feature(lyr.GetLayerDefn())
    f.SetGeometry(geom)
    lyr.CreateFeature(f)
    gdal.RasterizeLayer(ds, [1], lyr, burn_values=[1])
    return ds.GetRasterBand(1).ReadAsArray().astype(bool)


def proximity(mask: np.ndarray, gt) -> np.ndarray:
    """Distance in pixels from every pixel to the nearest pixel where mask is True."""
    h, w = mask.shape
    src = mem_raster(w, h, gt, gdal.GDT_Byte)
    src.GetRasterBand(1).WriteArray(mask.astype(np.uint8))
    dst = mem_raster(w, h, gt, gdal.GDT_Float32)
    gdal.ComputeProximity(src.GetRasterBand(1), dst.GetRasterBand(1), ["VALUES=1", "DISTUNITS=PIXEL"])
    return dst.GetRasterBand(1).ReadAsArray()


def box_blur(a: np.ndarray, r: int, axis: int) -> np.ndarray:
    pad = [(r + 1, r) if i == axis else (0, 0) for i in range(a.ndim)]
    c = np.cumsum(np.pad(a, pad), axis=axis, dtype=np.float64)
    n = a.shape[axis]
    hi = c[2 * r + 1 : 2 * r + 1 + n] if axis == 0 else c[:, 2 * r + 1 : 2 * r + 1 + n]
    lo = c[:n] if axis == 0 else c[:, :n]
    return ((hi - lo) / (2 * r + 1)).astype(np.float32)


def gauss(a: np.ndarray, sigma_px: float) -> np.ndarray:
    """Gaussian approximated by three box blurs per axis; normalised at the array border."""
    r = int(round(math.sqrt(12 * sigma_px**2 / 3 + 1) / 2))
    if r < 1:
        return a.astype(np.float32)
    num = a.astype(np.float32)
    dy = np.ones(a.shape[0], np.float32)
    dx = np.ones(a.shape[1], np.float32)
    for _ in range(3):
        num = box_blur(box_blur(num, r, 0), r, 1)
        dy = box_blur(dy, r, 0)
        dx = box_blur(dx, r, 0)
    return num / np.maximum(dy[:, None] * dx[None, :], 1e-6)


def _lin_index(n_out: int, f: float, n_in: int):
    x = (np.arange(n_out, dtype=np.float32) + 0.5) / f - 0.5
    x0 = np.floor(x).astype(int)
    fx = (x - x0).astype(np.float32)
    return np.clip(x0, 0, n_in - 1), np.clip(x0 + 1, 0, n_in - 1), fx


def upsample(c: np.ndarray, f: int, h: int, w: int) -> np.ndarray:
    """Bilinear upsampling of a coarse grid (cell size f pixels) to h x w pixels (separable)."""
    y0, y1, fy = _lin_index(h, f, c.shape[0])
    x0, x1, fx = _lin_index(w, f, c.shape[1])
    rows = c[y0] * (1 - fy)[:, None] + c[y1] * fy[:, None]
    return (rows[:, x0] * (1 - fx)[None, :] + rows[:, x1] * fx[None, :]).astype(np.float32)


def downsample(a: np.ndarray, f: int) -> np.ndarray:
    """Block mean (cell size f pixels); the last partial cells repeat the edge."""
    h, w = a.shape
    hh, ww = -(-h // f) * f, -(-w // f) * f
    p = np.pad(a.astype(np.float32), ((0, hh - h), (0, ww - w)), mode="edge")
    return p.reshape(hh // f, f, ww // f, f).mean(axis=(1, 3))


def blur_at(a: np.ndarray, sigma_px: float) -> np.ndarray:
    """Gaussian blur; large sigmas on a block-mean grid, upsampled bilinearly."""
    f = max(1, int(sigma_px / 3))
    if f == 1:
        return gauss(a, sigma_px)
    return upsample(gauss(downsample(a, f), sigma_px / f), f, *a.shape)


def _crop_range(idx: np.ndarray, n: int, f: int, margin: int):
    """Index range around idx (grown by margin), aligned to the block size f."""
    lo = max(0, (int(idx.min()) - margin) // f * f)
    hi = min(n, -(-(int(idx.max()) + 1 + margin) // f) * f)
    return lo, hi


def varblur(a: np.ndarray, sigma_px: np.ndarray, need: np.ndarray, smin: float = 0.7) -> np.ndarray:
    """Gaussian blur with a per-pixel sigma: blend of blurs at sigma levels sqrt(2) apart.

    Only the pixels in need get a result. Each level is blurred only on the bounding box of the
    pixels that use it (plus the blur's reach), which is a small part of the raster for the large
    sigmas of wide water. The bookkeeping works on the list of needed pixels, not on full rasters.
    """
    out = a.astype(np.float32).copy()
    h, w = a.shape
    idx = np.flatnonzero(need)
    if idx.size == 0:
        return out
    sig = sigma_px.ravel()[idx]
    smax = float(sig.max())
    if smax <= smin:
        return out
    levels = [smin]
    while levels[-1] < smax:
        levels.append(levels[-1] * math.sqrt(2))
    lsig = np.log(np.maximum(sig, 1e-6)).astype(np.float32)
    rows, cols = idx // w, idx % w
    vals = out.ravel()[idx]
    prev_s, prev = 0.0, None  # prev: (blurred crop, y0, x0) of the previous level
    for i, s in enumerate(levels):
        nxt = levels[i + 1] if i + 1 < len(levels) else np.inf
        use = (sig > prev_s) & (sig <= nxt)  # pixels blending this level
        cur = None
        if use.any():
            f = max(1, int(s / 3))  # block size of blur_at
            r = int(round(math.sqrt(12 * (s / f) ** 2 / 3 + 1) / 2))
            margin = (3 * r + 4) * f  # reach of the three box blurs + bilinear upsampling
            y0, y1 = _crop_range(rows[use], h, f, margin)
            x0, x1 = _crop_range(cols[use], w, f, margin)
            cur = (blur_at(a[y0:y1, x0:x1], s), y0, x0)
        m = (sig > prev_s) & (sig <= s)
        if m.any():
            rm, cm = rows[m], cols[m]
            bm = cur[0][rm - cur[1], cm - cur[2]]
            if prev is None:
                vals[m] = bm
            else:
                u = (lsig[m] - math.log(prev_s)) / (math.log(s) - math.log(prev_s))
                vals[m] = prev[0][rm - prev[1], cm - prev[2]] * (1 - u) + bm * u
        prev_s, prev = s, cur
    out.ravel()[idx] = vals
    return out


# ---------------------------------------------------------------- depth field


def disk_max(a: np.ndarray, rad: float) -> np.ndarray:
    """Largest value within a pixel-centre distance of rad pixels (rows of the disk via a sparse max table)."""
    h, w = a.shape
    R = int(rad)
    p = np.full((h + 2 * R, w + 2 * R), -np.inf, np.float32)
    p[R : R + h, R : R + w] = a
    table = [p]  # table[k][:, i] = max of p[:, i : i + 2**k]
    while 2 ** len(table) <= 2 * R + 1:
        q, s = table[-1], 2 ** (len(table) - 1)
        table.append(np.maximum(q[:, :-s], q[:, s:]))
    out = np.full((h, w), -np.inf, np.float32)
    for dy in range(-R, R + 1):
        hw = int(math.floor(math.sqrt(max(rad * rad - dy * dy, 0))))
        while math.hypot(hw + 1, dy) <= rad:
            hw += 1
        while hw > 0 and math.hypot(hw, dy) > rad:
            hw -= 1
        n = 2 * hw + 1
        k = n.bit_length() - 1
        t, s0 = table[k], R - hw
        rows = slice(R + dy, R + dy + h)
        np.maximum(out, t[rows, s0 : s0 + w], out=out)
        np.maximum(out, t[rows, s0 + n - 2**k : s0 + n - 2**k + w], out=out)
    return out


def regional_max(t: np.ndarray, res: float, scale: float) -> np.ndarray:
    """Smoothed largest value of t within REGION_M, on a coarse grid.

    The maximum is rounded down to levels LEVEL_Q**k (in t / scale, lowest level 0.1) before
    smoothing. The levels are absolute, so the result does not depend on the raster extent
    (the tiling of large polygons).
    """
    h, w = t.shape
    cf = max(1, int(round(COARSE_M * scale / res)))
    hh, ww = -(-h // cf) * cf, -(-w // cf) * cf
    tp = np.zeros((hh, ww), np.float32)
    tp[:h, :w] = t
    tc = tp.reshape(hh // cf, cf, ww // cf, cf).max(axis=(1, 3))
    if float(tc.max()) <= 0:
        return np.maximum(t, 1e-6)
    m = disk_max(tc, REGION_M * scale / (res * cf)).astype(np.float64) / scale
    k = np.floor(np.log(np.maximum(m, 0.1)) / math.log(LEVEL_Q))
    rc = (LEVEL_Q**k * scale).astype(np.float32)
    rc = gauss(rc, SMOOTH_M * scale / (res * cf))
    return np.maximum(upsample(rc, cf, h, w), t)


_river_db = None


def river_mask(w: int, h: int, gt) -> np.ndarray:
    """Raster mask of the water polygons tagged as channel water (RIVER_WATER); one connection per worker."""
    global _river_db
    if _river_db is None:
        _river_db = ogr.Open(pg_dsn())
    x0, y1 = gt[0], gt[3]
    x1, y0 = x0 + w * gt[1], y1 + h * gt[5]
    tags = ",".join(f"'{v}'" for v in RIVER_WATER)
    res = _river_db.ExecuteSQL(
        f"SELECT ST_Union(geom) AS geom FROM public.water_body WHERE water IN ({tags}) "
        f"AND geom && ST_MakeEnvelope({x0}, {y0}, {x1}, {y1}, 3857)"
    )
    f = res.GetNextFeature()
    g = f.GetGeometryRef() if f is not None else None
    g = g.Clone() if g is not None and not g.IsEmpty() else None
    _river_db.ReleaseResultSet(res)
    if g is None:
        return np.zeros((h, w), bool)
    return rasterize(g, w, h, gt)


def coarse(a: np.ndarray, cf: int, how: str) -> np.ndarray:
    """Block max / mean / any with cell size cf (the last partial cells padded with zeros)."""
    h, w = a.shape
    hh, ww = -(-h // cf) * cf, -(-w // cf) * cf
    p = np.zeros((hh, ww), np.float32)
    p[:h, :w] = a
    p = p.reshape(hh // cf, cf, ww // cf, cf)
    return p.max(axis=(1, 3)) if how == "max" else p.mean(axis=(1, 3))


def channel_model(t, tout, water, river, res, scale):
    """Channel field (a on channel water, 0 elsewhere) and the weight m of the channel model per pixel."""
    h, w = t.shape
    cf = max(1, int(round(COARSE_M * scale / res)))
    cell = res * cf  # coarse cell size (map units)
    tc = coarse(t, cf, "max")
    rc = coarse(river, cf, "mean")

    # medial axis of the channel water: local maximum of t across some direction (not along a plateau)
    p = np.pad(tc, 1)
    c = p[1:-1, 1:-1]
    ridge = np.zeros(tc.shape, bool)
    for dy, dx in ((0, 1), (1, 0), (1, 1), (1, -1)):
        n1 = p[1 + dy : p.shape[0] - 1 + dy, 1 + dx : p.shape[1] - 1 + dx]
        n2 = p[1 - dy : p.shape[0] - 1 - dy, 1 - dx : p.shape[1] - 1 - dx]
        ridge |= (c >= n1) & (c >= n2) & ((c > n1) | (c > n2))
    ridge &= (c > 0) & (rc > 0)
    ridge &= c >= 0.6 * disk_max(tc, SPUR_M * scale / cell)  # drop spurs towards the shore
    # typical half-width T: harmonic mean of t on the medial axis within ~CHANNEL_M
    sig = CHANNEL_M * scale / cell / 2
    num = gauss(ridge.astype(np.float32), sig)
    den = gauss(np.where(ridge, 1 / np.maximum(c, 1e-3), 0).astype(np.float32), sig)
    Tc = np.where(num > 1e-4, num / np.maximum(den, 1e-9), 1e9)
    Tc = gauss(np.minimum(Tc, max(float(t.max()), 1e-6)).astype(np.float32), CHANNEL_SMOOTH_M * scale / cell)
    T = np.maximum(upsample(Tc, cf, h, w), 1e-6)

    # weight of the channel model: soft river mask, faded out where the channel water is very wide
    if h * w > 4_000_000:  # large rasters: the smooth mask on the coarse grid (same result within ~0.05 in a)
        m = upsample(gauss(rc, MIX_M * scale / cell), cf, h, w)
    else:  # small ones, also water bodies smaller than a coarse cell: full resolution
        m = gauss(river.astype(np.float32), MIX_M * scale / res)
    m = np.where(river, np.maximum(m, 0.5), m)
    if float(tc.max()) / scale > WIDE_M[0]:  # otherwise nothing is wide enough for the lake model
        lw = gauss(disk_max(tc, 1.2 * WIDE_M[1] * scale / cell), 0.5 * WIDE_M[1] * scale / cell) / scale
        wl = np.clip((lw - WIDE_M[0]) / (WIDE_M[1] - WIDE_M[0]), 0, 1)
        m = m * upsample((1 - wl * wl * (3 - 2 * wl)).astype(np.float32), cf, h, w)
    m = np.clip(m, 0, 1).astype(np.float32)

    f0 = np.clip(t / T, 0, 1)
    sd = np.where(water, f0, -tout / T).astype(np.float32)
    ar = varblur(sd, BLUR_K * T / res, river & (m > 1e-3))
    ar = np.where(river, np.clip(np.minimum(np.maximum(ar, 0), 3 * f0), 0, 1), 0).astype(np.float32) * RIVER_DEPTH
    return ar, m


def depth_alpha(geom, x0, y0, w, h, res, scale, crop, whole):
    """Smoothed relative depth on a w x h raster at (x0, y0); returns (a, geotransform) cropped by crop - 2 px.

    whole: the raster holds the complete polygon and the polygon is smaller than REGION_M,
    so the regional scale is simply its own maximum (cheaper, same result).
    """
    gt = (x0, res, 0, y0, 0, -res)
    water = rasterize(geom, w, h, gt)
    if not water.any():
        return None
    t = np.maximum(proximity(~water, gt) - 0.5, 0) * res
    t[~water] = 0
    tout = np.maximum(proximity(water, gt) - 0.5, 0) * res  # distance to the water on land
    river = river_mask(w, h, gt) & water
    ar, m = channel_model(t, tout, water, river, res, scale) if river.any() else (None, None)

    if whole:
        R = np.full(t.shape, max(float(t.max()), 1e-6), np.float32)
    else:
        R = regional_max(t, res, scale)
    a0 = np.clip(t / R, 0, 1)

    # signed distance / R, blurred with sigma = BLUR_K * R (R extended onto land from the nearest water)
    sd = np.where(water, t / R, -tout / np.maximum(R, 1e-6)).astype(np.float32)
    a = varblur(sd, BLUR_K * R / res, water if m is None else water & (m < 0.999))
    a = np.where(water, np.minimum(np.maximum(a, 0), 3 * a0), 0).astype(np.float32)  # stays 0 at the shore
    if whole:
        a /= max(float(a.max()), 1e-6)
    else:
        a /= np.maximum(regional_max(a, res, scale), 1e-6)
    if m is not None:
        a = np.where(water, m * ar + (1 - m) * np.clip(a, 0, 1), 0).astype(np.float32)

    if crop > 2:
        c = crop - 2
        a, water = a[c : h - c, c : w - c], water[c : h - c, c : w - c]
        gt = (gt[0] + c * res, res, 0, gt[3] - c * res, 0, -res)
    a = np.clip(a, 0, 1).astype(np.float32)
    a[~water] = 0
    return a, gt


def band_levels(steps: int):
    """Band edges (steps - 1) and band mid values (steps) in a, evenly spaced in the rendered colour.

    The rendered colour is the depth fill (DEPTH_RGB0..1, alpha DEPTH_ALPHA * a) over WATER_RGB;
    "evenly" means equal length of its path in RGB, measured in the largest channel change.
    """
    a = np.linspace(0, 1, 20001)
    alpha = (DEPTH_ALPHA * a)[:, None]
    fill = np.array(DEPTH_RGB0, float) + a[:, None] * (np.array(DEPTH_RGB1, float) - np.array(DEPTH_RGB0, float))
    rgb = np.array(WATER_RGB, float) * (1 - alpha) + fill * alpha
    path = np.concatenate([[0], np.cumsum(np.abs(np.diff(rgb, axis=0)).max(axis=1))])
    inv = lambda q: np.interp(q * path[-1], path, a)
    return inv(np.arange(1, steps) / steps), inv((np.arange(steps) + 0.5) / steps)


def contour(a, gt, steps, core_wkb):
    """Band polygons of a; returns [(a_mid, wkb), ...] (not simplified: one coverage per job)."""
    h, w = a.shape
    ds = mem_raster(w, h, gt)
    ds.GetRasterBand(1).WriteArray(a)
    src = ogr.GetDriverByName("Memory").CreateDataSource("c")
    lyr = src.CreateLayer("c", SRS, ogr.wkbMultiPolygon)
    lyr.CreateField(ogr.FieldDefn("id", ogr.OFTInteger))
    lyr.CreateField(ogr.FieldDefn("amin", ogr.OFTReal))
    lyr.CreateField(ogr.FieldDefn("amax", ogr.OFTReal))
    edges, mids = band_levels(steps)
    levels = ",".join(f"{v:.6f}" for v in edges)
    gdal.ContourGenerateEx(
        ds.GetRasterBand(1),
        lyr,
        options=[f"FIXED_LEVELS={levels}", "POLYGONIZE=YES", "ID_FIELD=0", "ELEV_FIELD_MIN=1", "ELEV_FIELD_MAX=2"],
    )
    core = ogr.CreateGeometryFromWkb(core_wkb) if core_wkb else None
    out = []
    for f in lyr:
        amin = f.GetField("amin")
        if amin < edges[0] - 1e-6:  # outermost band (a ~ 0): left out
            continue
        g = f.GetGeometryRef()
        if g is None or g.IsEmpty():
            continue
        if not g.IsValid():
            g = g.MakeValid()
        if core is not None:
            g = g.Intersection(core)
        if g is None or g.IsEmpty():
            continue
        g = ogr.ForceToMultiPolygon(g)
        if g.IsEmpty():
            continue
        i = int(np.argmin(np.abs(edges - amin))) + 1
        out.append((float(mids[i]), g.ExportToWkb()))
    return out


def run_job(job):
    """One water polygon, or one tile of a large one."""
    gdal.PushErrorHandler("CPLQuietErrorHandler")
    jid, layer, wkb, x0, y0, w, h, res, scale, crop, steps, core_wkb, whole = job
    geom = ogr.CreateGeometryFromWkb(wkb)
    r = depth_alpha(geom, x0, y0, w, h, res, scale, crop, whole)
    if r is None:
        return jid, layer, []
    return jid, layer, contour(*r, steps, core_wkb)


# ---------------------------------------------------------------- jobs


def make_jobs(layer, geom, rmax, area, scale):
    """Split one water polygon into raster jobs."""
    res = min(max(math.sqrt(area) / scale / 50, RES_MIN_M), RES_MAX_M) * scale
    steps = int(min(STEPS, max(8, rmax / scale / BAND_MIN_M)))
    minx, maxx, miny, maxy = geom.GetEnvelope()
    wpx = int(math.ceil((maxx - minx) / res))
    hpx = int(math.ceil((maxy - miny) / res))
    nx, ny = max(1, math.ceil(wpx / TILE_PX)), max(1, math.ceil(hpx / TILE_PX))
    if nx * ny == 1:
        # whole polygon on one raster; land margin for the field blur (3 sigma of the largest R)
        whole = max(maxx - minx, maxy - miny) <= REGION_M * scale
        m = int(math.ceil(3 * BLUR_K * rmax / res)) + 3
        return [(layer, geom.ExportToWkb(), minx - m * res, maxy + m * res, wpx + 2 * m, hpx + 2 * m, res, scale, 0, steps, None, whole)]

    # coarse shore distance → how much context each tile needs
    cres, cpad = 8 * res, 2
    cw = int(math.ceil((maxx - minx) / cres)) + 2 * cpad
    ch = int(math.ceil((maxy - miny) / cres)) + 2 * cpad
    cx0, cy1 = minx - cpad * cres, maxy + cpad * cres
    cgt = (cx0, cres, 0, cy1, 0, -cres)
    cwater = rasterize(geom, cw, ch, cgt)
    tco = (proximity(~cwater, cgt) + 1) * cres
    tco[~cwater] = 0

    def local_depth(x0, x1, y0, y1):
        """Largest shore distance that can matter inside the box (grows the box by itself)."""
        d = 0.0
        for _ in range(20):
            i0 = max(0, int((cy1 - (y1 + d)) / cres))
            i1 = min(ch, int((cy1 - (y0 - d)) / cres) + 1)
            j0 = max(0, int((x0 - d - cx0) / cres))
            j1 = min(cw, int((x1 + d - cx0) / cres) + 1)
            win = tco[i0:i1, j0:j1]
            dn = float(win.max()) if win.size else 0.0
            if dn <= d * 1.01:
                break
            d = dn
        return d

    jobs = []
    for ix in range(nx):
        for iy in range(ny):
            x0 = minx + ix * TILE_PX * res
            y1 = maxy - iy * TILE_PX * res
            tw = min(TILE_PX, wpx - ix * TILE_PX)
            th = min(TILE_PX, hpx - iy * TILE_PX)
            core = ogr.CreateGeometryFromWkt(
                f"POLYGON(({x0} {y1},{x0 + tw * res} {y1},{x0 + tw * res} {y1 - th * res},{x0} {y1 - th * res},{x0} {y1}))"
            )
            if not core.Intersects(geom):
                continue
            d = local_depth(x0, x0 + tw * res, y1 - th * res, y1)
            # context for R (region, its smoothing, the coarse grid), for the field blur (3 sigma <= d)
            # and for normalising the blurred field (region again)
            m = int(math.ceil((2 * d + (2 * REGION_M + 6 * SMOOTH_M + 4 * COARSE_M) * scale) / res)) + 4
            part = geom.Intersection(core.Buffer(m * res, 1))
            if part is None or part.IsEmpty():
                continue
            jobs.append((layer, part.ExportToWkb(), x0 - m * res, y1 + m * res, tw + 2 * m, th + 2 * m, res, scale, m, steps, core.ExportToWkb(), False))
    return jobs


# ---------------------------------------------------------------- main


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--workers", type=int, default=min(4, os.cpu_count() or 1))
    args = ap.parse_args()
    gdal.PushErrorHandler("CPLQuietErrorHandler")
    t_start = time.time()

    db = ogr.Open(pg_dsn(), update=1)
    if db is None:
        print("water_depth.py: cannot connect to the database", file=sys.stderr)
        return 1
    res = db.ExecuteSQL("SELECT scale_factor FROM public._processing_crs LIMIT 1")
    scale = res.GetNextFeature().GetField(0)
    db.ReleaseResultSet(res)

    # each polygon part separately: every water body is normalised on its own
    src = db.ExecuteSQL(
        "SELECT layer, (ST_MaximumInscribedCircle(geom)).radius AS rmax, ST_Area(geom) AS area, geom "
        "FROM (SELECT layer, (ST_Dump(geom)).geom AS geom FROM public.water_body_dissolved "
        "      WHERE NOT ST_IsEmpty(geom)) d "
        "ORDER BY ST_NPoints(geom) DESC"
    )
    jobs = []
    for f in src:
        jobs += make_jobs(f.GetField("layer"), f.GetGeometryRef().Clone(), f.GetField("rmax"), f.GetField("area"), scale)
    db.ReleaseResultSet(src)
    jobs = [(i,) + j for i, j in enumerate(jobs)]
    log(f"water depth: {len(jobs)} raster jobs, {args.workers} workers")

    db.ExecuteSQL(f"DROP TABLE IF EXISTS public.{TABLE}_raw")
    out = db.CreateLayer(f"{TABLE}_raw", SRS, ogr.wkbMultiPolygon, ["GEOMETRY_NAME=geom", "FID=fid", "SPATIAL_INDEX=NONE"])
    out.CreateField(ogr.FieldDefn("job", ogr.OFTInteger))
    out.CreateField(ogr.FieldDefn("layer", ogr.OFTInteger))
    out.CreateField(ogr.FieldDefn("a", ogr.OFTReal))
    defn = out.GetLayerDefn()
    out.StartTransaction()
    n = done = 0
    t_log = time.time()
    with mp.Pool(args.workers) as pool:
        for jid, layer, feats in pool.imap_unordered(run_job, jobs, chunksize=1):
            done += 1
            if time.time() - t_log > 60:
                log(f"water depth: {done}/{len(jobs)} raster jobs ({time.time() - t_start:.0f} s)")
                t_log = time.time()
            for a, wkb in feats:
                o = ogr.Feature(defn)
                o.SetField("job", jid)
                o.SetField("layer", layer)
                o.SetField("a", a)
                o.SetGeometry(ogr.CreateGeometryFromWkb(wkb))
                out.CreateFeature(o)
                n += 1
    out.CommitTransaction()
    log(f"water depth: {n} bands computed ({time.time() - t_start:.0f} s), simplifying")

    tol = SIMPLIFY_M * scale
    for sql in (
        f"DROP TABLE IF EXISTS public.{TABLE}",
        # the bands of one raster job form a coverage: simplify them together (shared edges stay shared)
        f"CREATE TABLE public.{TABLE} AS "
        # consistent ring orientation: Qt's antialiased odd-even fill overestimates the coverage of rings
        # narrower than a pixel when a hole runs the same way as its shell (dark spots in small ponds)
        f"SELECT layer, a, ST_ForcePolygonCCW(ST_Multi(ST_Subdivide(g, {SUBDIVIDE})))::geometry(MultiPolygon, 3857) AS geom "
        f"FROM (SELECT layer, a, ST_CoverageSimplify(geom, {tol}) OVER (PARTITION BY job) AS g "
        f"      FROM public.{TABLE}_raw) s "
        f"WHERE g IS NOT NULL AND NOT ST_IsEmpty(g)",
        f"DROP TABLE public.{TABLE}_raw",
        f"CREATE INDEX {TABLE}_geom_idx ON public.{TABLE} USING GIST (geom)",
    ):
        db.ExecuteSQL(sql)
    res = db.ExecuteSQL(f"SELECT count(*), sum(ST_NPoints(geom)) FROM public.{TABLE}")
    row = res.GetNextFeature()
    pieces, vertices = row.GetField(0), row.GetField(1)
    db.ReleaseResultSet(res)
    log(f"water depth: {n} bands, {pieces} pieces, {vertices} vertices in {TABLE} ({time.time() - t_start:.0f} s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
