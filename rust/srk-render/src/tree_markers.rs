//! QGIS RasterMarker tree crown images (`style/symbols/trees/`, `trees_shadow/`) and other raster markers.
//!
//! The catalog keeps a mip chain per leaf type (2×2 box halving) so that a
//! crown of any on-screen size is sampled from a source at most ~2× larger than
//! the target. That avoids the speckled, aliased crowns a single 600+ px PNG
//! produces when stamped down to 6–40 px.

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, OnceLock};

use anyhow::{Context, Result};
use tiny_skia::{FilterQuality, Pixmap, PixmapPaint, Transform};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Crown {
    Broadleaved,
    Needleleaved,
    Shrub,
}

const CROWNS: [(Crown, &str); 3] =
    [(Crown::Broadleaved, "broadleaved"), (Crown::Needleleaved, "needleleaved"), (Crown::Shrub, "shrub")];

#[derive(Debug)]
pub struct TreeMarkerCatalog {
    /// Per `Crown`: one mip chain per image variant (`broadleaved01.png` … `broadleaved19.png`).
    crowns: Vec<Vec<Vec<Pixmap>>>,
    /// The same variants from `trees_shadow/`.
    shadows: Vec<Vec<Vec<Pixmap>>>,
}

impl TreeMarkerCatalog {
    pub fn load() -> Result<Self> {
        let root = find_repo_root().join("style/symbols");
        let load = |dir: &str| -> Result<Vec<Vec<Vec<Pixmap>>>> {
            CROWNS
                .iter()
                .map(|(_, name)| Ok(load_variants(&root.join(dir), name)?.into_iter().map(mip_chain).collect()))
                .collect()
        };
        let out = Self { crowns: load("trees")?, shadows: load("trees_shadow")? };
        let counts: Vec<usize> = out.crowns.iter().map(Vec::len).collect();
        eprintln!("tree markers: loaded from {} ({counts:?} variants)", root.display());
        Ok(out)
    }

    /// Procedural stand-in when PNGs are missing (should not happen in normal dev).
    pub fn fallback() -> Self {
        eprintln!("tree markers: procedural fallback (style/symbols/trees/*.png missing)");
        let one = vec![vec![mip_chain(procedural_crown_marker())]; 3];
        Self { crowns: one.clone(), shadows: one }
    }

    pub fn variants(&self, crown: Crown) -> usize {
        self.crowns[crown as usize].len()
    }

    /// Draw one crown (or its shadow raster) `size_px` wide, centred at `at` plus `offset`;
    /// like QGIS, `angle_deg` also turns the offset.
    #[allow(clippy::too_many_arguments)]
    pub fn draw(
        &self,
        pm: &mut Pixmap,
        crown: Crown,
        shadow: bool,
        variant: usize,
        at: (f32, f32),
        offset: (f32, f32),
        size_px: f32,
        angle_deg: f32,
        opacity: f32,
    ) {
        let set = if shadow { &self.shadows } else { &self.crowns };
        let variants = &set[crown as usize];
        draw_raster(pm, &variants[variant % variants.len()], at, offset, size_px, None, angle_deg, opacity);
    }
}

/// QGIS RasterMarker from a mip chain; `height_px` `None` keeps the aspect ratio. Picks the
/// smallest mip that is at least as large as the target, so bilinear sampling stays clean.
#[allow(clippy::too_many_arguments)]
pub fn draw_raster(
    pm: &mut Pixmap,
    chain: &[Pixmap],
    at: (f32, f32),
    offset: (f32, f32),
    width_px: f32,
    height_px: Option<f32>,
    angle_deg: f32,
    opacity: f32,
) {
    // QGIS scales the image to whole pixels, rounding down.
    let width_px = width_px.floor();
    if width_px < 1.0 {
        return;
    }
    let img = chain.iter().rev().find(|p| p.width() as f32 >= width_px).unwrap_or(&chain[0]);
    let (iw, ih) = (img.width() as f32, img.height() as f32);
    let height_px = height_px.unwrap_or(width_px * ih / iw);
    let paint = PixmapPaint { opacity, quality: FilterQuality::Bilinear, ..PixmapPaint::default() };
    let t = Transform::from_translate(-iw / 2.0, -ih / 2.0)
        .post_scale(width_px / iw, height_px / ih)
        .post_translate(offset.0, offset.1)
        .post_rotate(angle_deg)
        .post_translate(at.0, at.1);
    pm.draw_pixmap(0, 0, img.as_ref(), &paint, t, None);
}

/// `style/symbols/<rel>` as a mip chain, loaded once.
pub fn style_raster(rel: &'static str) -> Option<Arc<Vec<Pixmap>>> {
    static CACHE: OnceLock<Mutex<HashMap<&'static str, Option<Arc<Vec<Pixmap>>>>>> = OnceLock::new();
    let mut cache = CACHE.get_or_init(Default::default).lock().ok()?;
    cache
        .entry(rel)
        .or_insert_with(|| {
            let path = find_repo_root().join("style/symbols").join(rel);
            Pixmap::load_png(path).ok().map(|p| Arc::new(mip_chain(p)))
        })
        .clone()
}

/// `name01.png`, `name02.png`, …
fn load_variants(dir: &Path, name: &str) -> Result<Vec<Pixmap>> {
    let mut out = Vec::new();
    for i in 1..=99 {
        let path = dir.join(format!("{name}{i:02}.png"));
        if !path.is_file() {
            break;
        }
        out.push(Pixmap::load_png(&path).with_context(|| format!("load {}", path.display()))?);
    }
    anyhow::ensure!(!out.is_empty(), "no {name}*.png in {}", dir.display());
    Ok(out)
}

/// Level 0 is the source PNG; each next level halves both sides (2×2 box).
/// Stops at 2–3 px.
fn mip_chain(base: Pixmap) -> Vec<Pixmap> {
    let mut levels = vec![base];
    loop {
        let last = levels.last().expect("non-empty");
        if last.width().max(last.height()) < 4 {
            break;
        }
        let next = halve(last);
        levels.push(next);
    }
    levels
}

/// Premultiplied 2×2 box average (correct for premultiplied RGBA).
fn halve(src: &Pixmap) -> Pixmap {
    let sw = src.width() as usize;
    let sh = src.height() as usize;
    let dw = (sw / 2).max(1);
    let dh = (sh / 2).max(1);
    let mut dst = Pixmap::new(dw as u32, dh as u32).expect("mip alloc");
    let s = src.data();
    let d = dst.data_mut();
    for y in 0..dh {
        for x in 0..dw {
            let x0 = (2 * x).min(sw - 1);
            let x1 = (2 * x + 1).min(sw - 1);
            let y0 = (2 * y).min(sh - 1);
            let y1 = (2 * y + 1).min(sh - 1);
            let idx = [
                (y0 * sw + x0) * 4,
                (y0 * sw + x1) * 4,
                (y1 * sw + x0) * 4,
                (y1 * sw + x1) * 4,
            ];
            let o = (y * dw + x) * 4;
            for c in 0..4 {
                let sum: u32 = idx.iter().map(|&i| u32::from(s[i + c])).sum();
                d[o + c] = ((sum + 2) / 4) as u8;
            }
        }
    }
    dst
}

fn find_repo_root() -> PathBuf {
    if let Ok(root) = std::env::var("SRK_REPO_ROOT") {
        return PathBuf::from(root);
    }
    let mut dir = std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."));
    for _ in 0..8 {
        if dir.join("style/symbols/trees").is_dir() {
            return dir;
        }
        if !dir.pop() {
            break;
        }
    }
    PathBuf::from(".")
}

/// Soft radial disk when PNGs are unavailable.
fn procedural_crown_marker() -> Pixmap {
    let size = 64u32;
    let mut pm = Pixmap::new(size, size).expect("procedural crown alloc");
    let cx = size as f32 / 2.0;
    let cy = size as f32 / 2.0;
    let r = size as f32 / 2.0 - 1.0;
    let data = pm.data_mut();
    for y in 0..size {
        for x in 0..size {
            let dx = x as f32 + 0.5 - cx;
            let dy = y as f32 + 0.5 - cy;
            let d = (dx * dx + dy * dy).sqrt() / r;
            let i = ((y * size + x) * 4) as usize;
            if d > 1.0 {
                continue;
            }
            // Soft edge + green tint (#6b8f4e), premultiplied.
            let edge = (1.0 - d).powf(1.8);
            let a = edge * 0.85;
            data[i] = (0x6b as f32 * a).round() as u8;
            data[i + 1] = (0x8f as f32 * a).round() as u8;
            data[i + 2] = (0x4e as f32 * a).round() as u8;
            data[i + 3] = (a * 255.0).round() as u8;
        }
    }
    pm
}
