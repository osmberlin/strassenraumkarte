"""Shadow layers: QGIS drop shadows rendered at reduced resolution.

A layer whose *renderer* (layer-level, not symbol-level) carries a paint effect
made only of drop shadows and outer glows (plus an optional "draw source") is a
shadow layer.
QGIS computes such an effect on a full-resolution image of the whole layer,
which is slow for wide blurs. The tile renderer instead

  1. renders the layer with the effect switched off as a coverage mask at
     reduced resolution (same extent, DPI reduced by the same factor, so the
     map scale and all map-unit/mm sizes stay the same),
  2. per effect: spreads the mask for a glow (QGIS' own distance transform),
     blurs it in numpy with the sigma QGIS itself would use,
  3. colourises it and draws it upscaled (bilinear) with the effect's offset,
     opacity and blend mode, in the stack order (first effect at the bottom),
  4. renders the source at full resolution if the stack draws it.

A blurred shadow carries no fine detail, so the reduced resolution is chosen
such that the blur still spans SIGMA_LOW_PX pixels at that resolution; the
result matches the real QGIS effect to a few colour levels. Only the part of
the mask that has features (plus the blur margin) is processed and drawn, so a
layer with little or nothing in the metatile costs little more than its query.

The project keeps the real effect, so QGIS Desktop (and single-job renders,
e.g. --layer-group 0 or selective masking) shows the reference look.
Symbol sizes in pixels would grow by the reduction factor in the mask; shadow
layers should use map units or millimetres.
"""

from __future__ import annotations

import math
from typing import List, Optional

import numpy as np
from qgis.core import (
    Qgis,
    QgsDrawSourceEffect,
    QgsDropShadowEffect,
    QgsEffectStack,
    QgsGradientColorRamp,
    QgsImageOperation,
    QgsInnerGlowEffect,
    QgsOuterGlowEffect,
    QgsMapRendererCustomPainterJob,
    QgsMapSettings,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QRectF, QSize
from qgis.PyQt.QtGui import QColor, QImage, QPainter

# Blur sigma (px) the mask keeps at reduced resolution. 0.7 px: max 5–10
# colour levels difference to the real effect on test metatiles (z16–z20).
SIGMA_LOW_PX = 0.7
# Largest reduction factor (keeps the upscaled shadow edge smooth).
MAX_REDUCTION = 8.0
TRUNCATE = 3.5

# QGIS blurs effects with QgsImageOperation::stackBlur for radius <= 16 px and
# gaussianBlur above. Measured edge-profile sigma (px) of stackBlur per radius;
# gaussianBlur(r) has sigma = r / 3.03. The jump at 16/17 px is QGIS' own
# behaviour (an old bridge shadow is ~2.5x wider in metres at z18 than at z20).
_STACK_BLUR_SIGMA = [0, 0.54, 1.34, 1.91, 2.87, 3.65, 3.65, 4.81,
                     6.65, 6.65, 6.65, 6.65, 10.39, 10.39, 10.39, 10.39, 10.39]


def qgis_blur_sigma(radius_px: float) -> float:
    r = int(round(radius_px))
    if r <= 0:
        return 0.0
    if r <= 16:
        return _STACK_BLUR_SIGMA[r]
    return r / 3.03


_effects_cache: dict = {}


def shadow_effects(layer) -> Optional[list]:
    """Enabled effects of a shadow layer, or None if it is not one."""
    if not isinstance(layer, QgsVectorLayer):
        return None
    renderer = layer.renderer()
    pe = renderer.paintEffect() if renderer is not None else None
    if pe is None or not pe.enabled():
        return None
    effects = pe.effectList() if isinstance(pe, QgsEffectStack) else [pe]
    effects = [e for e in effects if e.enabled()]
    if not effects or not all(
        isinstance(e, (QgsDropShadowEffect, QgsOuterGlowEffect, QgsDrawSourceEffect))
        and not isinstance(e, QgsInnerGlowEffect)
        for e in effects
    ):
        return None
    if not any(isinstance(e, (QgsDropShadowEffect, QgsOuterGlowEffect)) for e in effects):
        return None
    if any(
        isinstance(e, QgsOuterGlowEffect) and e.colorType() != QgsOuterGlowEffect.GlowColorType.SingleColor
        for e in effects
    ):
        return None  # colour-ramp glows are not rebuilt
    return effects


def is_shadow_layer(layer) -> bool:
    lid = layer.id()
    cached = _effects_cache.get(lid)
    if cached is None:
        cached = shadow_effects(layer) is not None
        _effects_cache[lid] = cached
    return cached


def _to_px(value: float, unit, mupp: float, dpi: float) -> float:
    if unit in (Qgis.RenderUnit.MapUnits, Qgis.RenderUnit.MetersInMapUnits):
        return value / mupp
    if unit == Qgis.RenderUnit.Millimeters:
        return value * dpi / 25.4
    if unit == Qgis.RenderUnit.Points:
        return value * dpi / 72.0
    if unit == Qgis.RenderUnit.Inches:
        return value * dpi
    return value  # pixels


def _conv1d(p: np.ndarray, k: np.ndarray, r: int, axis: int, n: int) -> np.ndarray:
    """Convolve p (zero-padded by r along axis) with the symmetric kernel k."""
    sl = (lambda i: p[:, i : i + n]) if axis == 1 else (lambda i: p[i : i + n])
    out = sl(r) * k[r]
    tmp = np.empty_like(out)
    for i in range(r):
        np.add(sl(i), sl(2 * r - i), out=tmp)
        tmp *= k[i]
        out += tmp
    return out


def gaussian_blur(a: np.ndarray, sigma: float) -> np.ndarray:
    """Separable gaussian with zero padding (as scipy gaussian_filter, mode='constant')."""
    r = int(TRUNCATE * sigma + 0.5)
    if r < 1:
        return a
    x = np.arange(-r, r + 1, dtype=np.float64)
    k = np.exp(-0.5 * (x / sigma) ** 2)
    k = (k / k.sum()).astype(np.float32)
    h, w = a.shape
    p = np.zeros((h, w + 2 * r), np.float32)
    p[:, r : r + w] = a
    t = _conv1d(p, k, r, 1, w)
    p = np.zeros((h + 2 * r, w), np.float32)
    p[r : r + h] = t
    return _conv1d(p, k, r, 0, h)


def _alpha(img: QImage) -> np.ndarray:
    bits = img.constBits()
    bits.setsize(img.sizeInBytes())
    a = np.frombuffer(bits, np.uint8).reshape(img.height(), img.bytesPerLine() // 4, 4)
    return a[:, : img.width(), 3].astype(np.float32) / 255.0


def _coloured(alpha: np.ndarray, color: QColor, opacity: float) -> QImage:
    """Premultiplied ARGB32 image of colour with the given alpha (0..1)."""
    a = np.clip(alpha * (opacity * color.alphaF()), 0.0, 1.0)
    h, w = a.shape
    out = np.empty((h, w, 4), np.uint8)
    out[..., 3] = np.round(a * 255)
    out[..., 2] = np.round(a * color.red())
    out[..., 1] = np.round(a * color.green())
    out[..., 0] = np.round(a * color.blue())
    img = QImage(out.data, w, h, w * 4, QImage.Format.Format_ARGB32_Premultiplied)
    return img.copy()  # detach from the numpy buffer


def _spread(mask: QImage, spread_px: float) -> np.ndarray:
    """Outer glow alpha: QGIS' distance transform (linear ramp over spread_px)."""
    img = mask.copy()
    if spread_px > 0:
        props = QgsImageOperation.DistanceTransformProperties()
        props.spread = spread_px
        props.useMaxDistance = False
        props.shadeExterior = True
        ramp = QgsGradientColorRamp(QColor(0, 0, 0, 255), QColor(0, 0, 0, 0))
        props.ramp = ramp  # keep a Python reference while QGIS uses it
        QgsImageOperation.distanceTransform(img, props)
    return _alpha(img)


def draw_shadow_layer(painter: QPainter, settings: QgsMapSettings, layer) -> None:
    """Draw a shadow layer onto painter (settings: full-resolution pass settings)."""
    effects = shadow_effects(layer)
    width, height = settings.outputSize().width(), settings.outputSize().height()
    mupp = settings.extent().width() / width
    dpi = settings.outputDpi()

    specs: List[dict] = []  # bottom first, like QgsEffectStack
    for e in effects:
        if isinstance(e, QgsDrawSourceEffect):
            continue
        spec = dict(
            sigma=qgis_blur_sigma(_to_px(e.blurLevel(), e.blurUnit(), mupp, dpi)),
            dx=0.0,
            dy=0.0,
            spread=0.0,
            color=e.color(),
            opacity=e.opacity(),
            blend=e.blendMode(),
        )
        if isinstance(e, QgsDropShadowEffect):
            dist = _to_px(e.offsetDistance(), e.offsetUnit(), mupp, dpi)
            ang = math.radians(e.offsetAngle())  # 0 = up, clockwise
            spec["dx"] = -dist * math.cos(ang + math.pi / 2)
            spec["dy"] = -dist * math.sin(ang + math.pi / 2)
        else:
            spec["spread"] = _to_px(e.spread(), e.spreadUnit(), mupp, dpi)
        specs.append(spec)

    factor = min(s["sigma"] + s["spread"] / 2 for s in specs) / SIGMA_LOW_PX
    factor = max(1.0, min(MAX_REDUCTION, factor))
    w = max(1, round(width / factor))
    h = max(1, round(height / factor))
    factor = width / w

    mask_settings = QgsMapSettings(settings)
    mask_settings.setLayers([layer])
    mask_settings.setOutputSize(QSize(w, h))
    mask_settings.setOutputDpi(dpi / factor)
    mask_settings.setBackgroundColor(QColor(0, 0, 0, 0))
    mask_settings.setFlag(Qgis.MapSettingsFlag.DrawLabeling, False)

    pe = layer.renderer().paintEffect()
    pe.setEnabled(False)
    try:
        mask = QImage(QSize(w, h), QImage.Format.Format_ARGB32_Premultiplied)
        mask.fill(0)
        mp = QPainter(mask)
        mp.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        job = QgsMapRendererCustomPainterJob(mask_settings, mp)
        job.start()
        job.waitForFinished()
        mp.end()
        del job
        coverage = _alpha(mask)
        rows = np.flatnonzero(coverage.any(axis=1))
        if rows.size == 0:
            return  # nothing of this layer in the metatile
        cols = np.flatnonzero(coverage.any(axis=0))
        # work on the covered part plus what spread and blur add around it
        margin = max(
            math.ceil((s["spread"] + TRUNCATE * s["sigma"]) / factor) + 2 for s in specs
        )
        y0, y1 = max(0, rows[0] - margin), min(h, rows[-1] + 1 + margin)
        x0, x1 = max(0, cols[0] - margin), min(w, cols[-1] + 1 + margin)
        mask = mask.copy(int(x0), int(y0), int(x1 - x0), int(y1 - y0))
        coverage = coverage[y0:y1, x0:x1]
        target = (x0 * factor, y0 * factor, (x1 - x0) * factor, (y1 - y0) * factor)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        for s in specs:
            alpha = _spread(mask, s["spread"] / factor) if s["spread"] > 0 else coverage
            if s["sigma"] > 0:
                alpha = gaussian_blur(alpha, s["sigma"] / factor)
            painter.setCompositionMode(s["blend"])
            painter.drawImage(
                QRectF(target[0] + s["dx"], target[1] + s["dy"], target[2], target[3]),
                _coloured(alpha, s["color"], s["opacity"]),
            )
        painter.restore()

        if any(isinstance(e, QgsDrawSourceEffect) for e in effects):
            source_settings = QgsMapSettings(settings)
            source_settings.setLayers([layer])
            source_settings.setBackgroundColor(QColor(0, 0, 0, 0))
            source_settings.setFlag(Qgis.MapSettingsFlag.DrawLabeling, False)
            job = QgsMapRendererCustomPainterJob(source_settings, painter)
            job.start()
            job.waitForFinished()
            del job
    finally:
        pe.setEnabled(True)
