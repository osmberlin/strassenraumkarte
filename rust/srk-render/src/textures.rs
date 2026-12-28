//! RasterFill texture catalog — load PNGs from `style/textures/` or the packed sprite,
//! with procedural fallbacks when assets are missing.
//!
//! v1 limits (documented in `audit/tile-regression/STYLE_ITERATE_GAPS.md`):
//! - MapUnit widths scale with zoom; sprite PNGs are baked @ z18 ground width.
//! - Map-anchored repeat (Web Mercator phase); QGIS viewport phase may differ on metatile refs.
//! - Class/surface overlays only; no effect stacks on textures.

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use anyhow::{Context, Result};
use tiny_skia::{IntRect, Pixmap};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TextureSource {
    File,
    Sprite,
    Procedural,
}

#[derive(Debug)]
pub struct Texture {
    pub id: &'static str,
    pub pixmap: Pixmap,
    pub source: TextureSource,
    /// Downscaled copies by pixel width.
    scaled: Mutex<HashMap<u32, Arc<Pixmap>>>,
}

impl Texture {
    /// The image `width` pixels wide (area average, as QGIS caches it); never enlarged.
    pub fn scaled_to(&self, width: u32) -> Arc<Pixmap> {
        let width = width.clamp(1, self.pixmap.width());
        let mut cache = self.scaled.lock().unwrap_or_else(|e| e.into_inner());
        cache.entry(width).or_insert_with(|| Arc::new(downscale(&self.pixmap, width))).clone()
    }
}

/// Area-average resize of premultiplied pixels, keeping the aspect ratio.
fn downscale(src: &Pixmap, width: u32) -> Pixmap {
    let (sw, sh) = (src.width() as usize, src.height() as usize);
    let w = width as usize;
    let h = ((sh * w) as f64 / sw as f64).round().max(1.0) as usize;
    if w == sw {
        return src.clone();
    }
    // Per target pixel: source range with fractional weights at both ends.
    let spans = |n: usize, m: usize| -> Vec<Vec<(usize, f32)>> {
        let k = n as f64 / m as f64;
        (0..m)
            .map(|i| {
                let (a, b) = (i as f64 * k, (i + 1) as f64 * k);
                (a.floor() as usize..(b.ceil() as usize).min(n))
                    .map(|j| (j, ((b.min((j + 1) as f64) - a.max(j as f64)) / k) as f32))
                    .collect()
            })
            .collect()
    };
    let (xs, ys) = (spans(sw, w), spans(sh, h));
    let mut rows = vec![0f32; sh * w * 4];
    for y in 0..sh {
        for (x, span) in xs.iter().enumerate() {
            for (j, f) in span {
                for c in 0..4 {
                    rows[(y * w + x) * 4 + c] += f32::from(src.data()[(y * sw + j) * 4 + c]) * f;
                }
            }
        }
    }
    let mut out = Pixmap::new(w as u32, h as u32).expect("texture alloc");
    for (y, span) in ys.iter().enumerate() {
        for x in 0..w * 4 {
            let v: f32 = span.iter().map(|(j, f)| rows[j * w * 4 + x] * f).sum();
            out.data_mut()[y * w * 4 + x] = v.round() as u8;
        }
    }
    out
}

#[derive(Debug)]
pub struct TextureCatalog {
    repo_root: PathBuf,
    textures: HashMap<&'static str, Texture>,
}

impl TextureCatalog {
    pub fn load() -> Result<Self> {
        let repo_root = find_repo_root();
        let mut catalog = Self {
            repo_root: repo_root.clone(),
            textures: HashMap::new(),
        };
        let sprite = load_sprite_sheet(&repo_root).ok();

        for id in TEXTURE_IDS {
            let tex = catalog.load_one(id, sprite.as_ref())?;
            catalog.textures.insert(id, tex);
        }

        let missing: Vec<_> = catalog
            .textures
            .values()
            .filter(|t| t.source == TextureSource::Procedural)
            .map(|t| t.id)
            .collect();
        if !missing.is_empty() {
            eprintln!(
                "textures: procedural fallback for: {}",
                missing.join(", ")
            );
        }
        let from_file = catalog
            .textures
            .values()
            .filter(|t| t.source == TextureSource::File)
            .count();
        let from_sprite = catalog
            .textures
            .values()
            .filter(|t| t.source == TextureSource::Sprite)
            .count();
        eprintln!(
            "textures: {from_file} from style/textures, {from_sprite} from sprite ({})",
            catalog.repo_root.display()
        );

        Ok(catalog)
    }

    pub fn get(&self, id: &str) -> Option<&Texture> {
        self.textures.get(id)
    }

    fn load_one(
        &self,
        id: &str,
        sprite: Option<&(Pixmap, SpriteLayout)>,
    ) -> Result<Texture> {
        if let Some(pm) = load_from_file(&self.repo_root, id) {
            return Ok(Texture {
                id: leak_str(id),
                pixmap: pm,
                source: TextureSource::File,
                scaled: Default::default(),
            });
        }
        if let Some((sheet, layout)) = sprite {
            if let Some(pm) = crop_sprite(sheet, layout, id) {
                    return Ok(Texture {
                    id: leak_str(id),
                    pixmap: pm,
                    source: TextureSource::Sprite,
                    scaled: Default::default(),
                });
            }
        }
        Ok(Texture {
            id: leak_str(id),
            pixmap: procedural_texture(id),
            source: TextureSource::Procedural,
            scaled: Default::default(),
        })
    }
}

/// Textures needed for highway_area + landuse surface/class overlays (v1).
const TEXTURE_IDS: &[&str] = &[
    "asphalt",
    "concrete",
    "paving_stones",
    "sett",
    "grass",
    "gravel",
    "sand",
    "woodchips",
    "water",
    "wetland",
    "flowerbed",
    "garden",
];

fn leak_str(s: &str) -> &'static str {
    Box::leak(s.to_string().into_boxed_str())
}

fn find_repo_root() -> PathBuf {
    if let Ok(root) = std::env::var("SRK_REPO_ROOT") {
        return PathBuf::from(root);
    }
    let mut dir = std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."));
    for _ in 0..8 {
        if dir.join("style").is_dir() || dir.join("vector/public/sprites").is_dir() {
            return dir;
        }
        if !dir.pop() {
            break;
        }
    }
    PathBuf::from(".")
}

fn texture_file_path(root: &Path, id: &str) -> PathBuf {
    root.join("style/textures").join(format!("{id}.png"))
}

fn load_from_file(root: &Path, id: &str) -> Option<Pixmap> {
    let path = texture_file_path(root, id);
    Pixmap::load_png(&path).ok()
}

type SpriteLayout = HashMap<String, SpriteRect>;

#[derive(serde::Deserialize)]
struct SpriteRect {
    x: u32,
    y: u32,
    width: u32,
    height: u32,
}

fn load_sprite_sheet(root: &Path) -> Result<(Pixmap, SpriteLayout)> {
    let png_path = root.join("vector/public/sprites/strassenraumkarte.png");
    let json_path = root.join("vector/public/sprites/strassenraumkarte.json");
    let sheet = Pixmap::load_png(&png_path)
        .with_context(|| format!("load sprite sheet {}", png_path.display()))?;
    let json = std::fs::read_to_string(&json_path)
        .with_context(|| format!("read {}", json_path.display()))?;
    let layout: SpriteLayout = serde_json::from_str(&json)?;
    Ok((sheet, layout))
}

fn crop_sprite(sheet: &Pixmap, layout: &SpriteLayout, id: &str) -> Option<Pixmap> {
    let rect = layout.get(id)?;
    let r = IntRect::from_xywh(rect.x as i32, rect.y as i32, rect.width, rect.height)?;
    sheet.clone_rect(r)
}

/// Cheap procedural tiles when PNGs are absent from the working tree.
fn procedural_texture(id: &str) -> Pixmap {
    let w = 48u32;
    let h = 48u32;
    let mut pm = Pixmap::new(w, h).expect("procedural alloc");
    let data = pm.data_mut();
    for y in 0..h {
        for x in 0..w {
            let i = ((y * w + x) * 4) as usize;
            let (r, g, b, a) = procedural_pixel(id, x, y, w, h);
            data[i] = r;
            data[i + 1] = g;
            data[i + 2] = b;
            data[i + 3] = a;
        }
    }
    pm
}

fn procedural_pixel(id: &str, x: u32, y: u32, _w: u32, _h: u32) -> (u8, u8, u8, u8) {
    let hash = |a: u32, b: u32| -> u32 {
        let mut v = a.wrapping_mul(374761393).wrapping_add(b.wrapping_mul(668265263));
        v = (v ^ (v >> 13)).wrapping_mul(1274126177);
        v ^ (v >> 16)
    };
    match id {
        "asphalt" => {
            let n = hash(x, y) % 28;
            let g = 155u8.saturating_add(n as u8);
            (g, g, g.saturating_sub(2), 220)
        }
        "concrete" => {
            let g = 178u8.saturating_add((hash(x / 2, y / 2) % 12) as u8);
            (g, g, g, 200)
        }
        "paving_stones" => {
            let cell = 12u32;
            let cx = x / cell;
            let cy = y / cell;
            let edge = (x % cell < 1) || (y % cell < 1);
            let v = 165u8.saturating_add(((cx + cy) % 5) as u8 * 6);
            if edge {
                (v.saturating_sub(25), v.saturating_sub(25), v.saturating_sub(28), 210)
            } else {
                (v, v, v.saturating_sub(3), 200)
            }
        }
        "sett" => {
            let cell = 10u32;
            let cx = x / cell;
            let cy = y / cell;
            let ox = (hash(cx, cy) % (cell - 2)) + 1;
            let oy = (hash(cy, cx) % (cell - 2)) + 1;
            let dx = x % cell;
            let dy = y % cell;
            let in_stone = dx >= ox && dx < ox + cell - 3 && dy >= oy && dy < oy + cell - 3;
            if in_stone {
                (142, 140, 136, 215)
            } else {
                (108, 106, 102, 180)
            }
        }
        "grass" => {
            let n = hash(x, y) % 20;
            (118u8.saturating_add(n as u8), 148u8.saturating_add((n / 2) as u8), 78, 190)
        }
        "gravel" => {
            let n = hash(x, y) % 35;
            let g = 185u8.saturating_add(n as u8);
            (g, g, g.saturating_sub(4), 200)
        }
        "sand" => {
            let n = hash(x, y) % 18;
            (218u8.saturating_add(n as u8), 210u8.saturating_add(n as u8), 160, 200)
        }
        "woodchips" => {
            let stripe = (x + y * 3) % 9 < 2;
            if stripe {
                (160, 120, 70, 200)
            } else {
                (190, 150, 95, 190)
            }
        }
        _ => {
            let g = 160u8.saturating_add((hash(x, y) % 30) as u8);
            (g, g, g, 180)
        }
    }
}
