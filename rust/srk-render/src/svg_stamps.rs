//! Lazy SVG stamp catalog for traffic signs / road marking icons under `style/symbols/`.

use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::Mutex;

use anyhow::Result;
use tiny_skia::{Pixmap, PixmapPaint, Transform};


use crate::tile::RenderExtent;

#[derive(Debug)]
pub struct SvgStampCatalog {
    root: PathBuf,
    trees: Mutex<HashMap<String, resvg::usvg::Tree>>,
}

impl SvgStampCatalog {
    pub fn load() -> Result<Self> {
        let root = find_repo_root();
        let symbols = root.join("style/symbols");
        if !symbols.is_dir() {
            anyhow::bail!("style/symbols not found under {}", root.display());
        }
        eprintln!("svg stamps: symbols root {}", symbols.display());
        Ok(Self {
            root,
            trees: Mutex::new(HashMap::new()),
        })
    }

    pub fn fallback() -> Self {
        eprintln!("svg stamps: disabled");
        Self {
            root: PathBuf::from("."),
            trees: Mutex::new(HashMap::new()),
        }
    }

    /// Parsed (cached) SVG with QGIS `param(fill)` resolved to `fill_hex` (the SVG default
    /// when `None`).
    fn tree_for_fill(&self, rel: &str, fill_hex: Option<&str>) -> Option<resvg::usvg::Tree> {
        let key = format!("{rel}#fill={}", fill_hex.unwrap_or(""));
        {
            let guard = self.trees.lock().ok()?;
            if let Some(t) = guard.get(&key) {
                return Some(t.clone());
            }
        }
        let path = self.root.join("style/symbols").join(rel);
        if !path.is_file() {
            return None;
        }
        let data = std::fs::read(&path).ok()?;
        let text = std::str::from_utf8(&data).ok()?;
        let text = resolve_param_fill(text, fill_hex);
        let mut opts = resvg::usvg::Options::default();
        opts.fontdb_mut().load_system_fonts();
        let tree = resvg::usvg::Tree::from_str(&text, &opts).ok()?;
        if let Ok(mut guard) = self.trees.lock() {
            guard.insert(key, tree.clone());
        }
        Some(tree)
    }

    /// Stamp an SVG centred at map position; `fill_hex` replaces its `param(fill)`, `opacity` is 0–1.
    pub fn stamp_at_map_opacity(
        &self,
        pixmap: &mut Pixmap,
        extent: RenderExtent,
        rel_path: &str,
        fill_hex: Option<&str>,
        x: f64,
        y: f64,
        width_m: f64,
        height_m: f64,
        direction_deg: f32,
        opacity: f32,
    ) {
        let Some(tree) = self.tree_for_fill(rel_path, fill_hex) else {
            return;
        };
        self.stamp_tree_at_map_opacity(pixmap, extent, &tree, x, y, width_m, height_m, direction_deg, opacity);
    }

    /// Per-feature SVG marker as QGIS draws `symbols/cars/*.svg`: the SVG's
    /// `param(fill)` takes `fill_hex` (the feature's `colour`, or the SVG default
    /// when `None`), the marker is fitted to `width_m` × `height_m` (`None` keeps the
    /// SVG's aspect ratio) and rotated clockwise by `angle_deg`.
    #[allow(clippy::too_many_arguments)]
    pub fn stamp_feature_marker(
        &self,
        pixmap: &mut Pixmap,
        extent: RenderExtent,
        rel_path: &str,
        fill_hex: Option<&str>,
        x: f64,
        y: f64,
        width_m: f64,
        height_m: Option<f64>,
        angle_deg: f32,
        opacity: f32,
    ) {
        let Some(tree) = self.tree_for_fill(rel_path, fill_hex) else {
            return;
        };
        let size = tree.size();
        // `None` keeps the SVG's own aspect ratio.
        let height_m = height_m.unwrap_or(width_m * f64::from(size.height() / size.width()));
        let w = extent.metres_to_px(width_m);
        // QGIS draws nothing for an SVG marker narrower than one pixel
        // (`street parking (<= z17)` is blank at z15, 0.8 px wide, and visible at z16).
        if w >= 1.0 {
            draw_tree(pixmap, extent, &tree, (x, y), (w, extent.metres_to_px(height_m)), angle_deg, opacity);
        }
    }

    /// Stamp a single character via inline SVG (fire hydrant `H`, etc.).
    pub fn stamp_char_at_map(
        &self,
        pixmap: &mut Pixmap,
        extent: RenderExtent,
        ch: char,
        color_hex: &str,
        x: f64,
        y: f64,
        size_m: f64,
    ) {
        let key = format!("char:{ch}:{color_hex}");
        let Some(tree) = self.tree_for_inline(&key, ch, color_hex) else {
            return;
        };
        self.stamp_tree_at_map(pixmap, extent, &tree, x, y, size_m, size_m, 0.0);
    }

    fn tree_for_inline(&self, key: &str, ch: char, color_hex: &str) -> Option<resvg::usvg::Tree> {
        {
            let guard = self.trees.lock().ok()?;
            if let Some(t) = guard.get(key) {
                return Some(t.clone());
            }
        }
        let svg = format!(
            r#"<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100">
  <text x="50" y="86.5" font-size="100" font-weight="bold" font-family="DejaVu Sans, Arial, Helvetica, sans-serif" fill="{color_hex}" stroke="{color_hex}" stroke-width="8.6" text-anchor="middle">{ch}</text>
</svg>"#
        );
        let mut opts = resvg::usvg::Options::default();
        opts.fontdb_mut().load_system_fonts();
        let tree = resvg::usvg::Tree::from_str(&svg, &opts).ok()?;
        if let Ok(mut guard) = self.trees.lock() {
            guard.insert(key.to_string(), tree.clone());
        }
        Some(tree)
    }

    fn stamp_tree_at_map(
        &self,
        pixmap: &mut Pixmap,
        extent: RenderExtent,
        tree: &resvg::usvg::Tree,
        x: f64,
        y: f64,
        width_m: f64,
        height_m: f64,
        direction_deg: f32,
    ) {
        self.stamp_tree_at_map_opacity(pixmap, extent, tree, x, y, width_m, height_m, direction_deg, 1.0);
    }

    #[allow(clippy::too_many_arguments)]
    fn stamp_tree_at_map_opacity(
        &self,
        pixmap: &mut Pixmap,
        extent: RenderExtent,
        tree: &resvg::usvg::Tree,
        x: f64,
        y: f64,
        width_m: f64,
        height_m: f64,
        direction_deg: f32,
        opacity: f32,
    ) {
        // Skip only when the stamp covers less than a quarter pixel.
        let (w, h) = (extent.metres_to_px(width_m), extent.metres_to_px(height_m));
        if w * h >= 0.25 {
            draw_tree(pixmap, extent, tree, (x, y), (w, h), direction_deg, opacity);
        }
    }
}

/// Rasterise the SVG once, already scaled and rotated, centred at map position `at`.
fn draw_tree(
    pixmap: &mut Pixmap,
    extent: RenderExtent,
    tree: &resvg::usvg::Tree,
    at: (f64, f64),
    (w, h): (f32, f32),
    angle_deg: f32,
    opacity: f32,
) {
    let (cx, cy) = extent.map_to_px(at.0, at.1);
    let side = w.hypot(h).ceil() as u32 + 4;
    let (ox, oy) = ((cx - side as f32 * 0.5).floor(), (cy - side as f32 * 0.5).floor());
    let size = tree.size();
    let t = resvg::tiny_skia::Transform::from_scale(w / size.width(), h / size.height())
        .post_translate(-w * 0.5, -h * 0.5)
        .post_rotate(angle_deg)
        .post_translate(cx - ox, cy - oy);
    let Some(mut canvas) = resvg::tiny_skia::Pixmap::new(side, side) else { return };
    resvg::render(tree, t, &mut canvas.as_mut());
    // resvg links its own tiny-skia: hand the premultiplied pixels over.
    let stamp = tiny_skia::IntSize::from_wh(side, side).and_then(|sz| Pixmap::from_vec(canvas.take(), sz));
    let Some(stamp) = stamp else { return };
    let paint = PixmapPaint { opacity: opacity.clamp(0.0, 1.0), ..PixmapPaint::default() };
    pixmap.draw_pixmap(ox as i32, oy as i32, stamp.as_ref(), &paint, Transform::identity(), None);
}

fn find_repo_root() -> PathBuf {
    if let Ok(root) = std::env::var("SRK_REPO_ROOT") {
        return PathBuf::from(root);
    }
    let mut dir = std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."));
    for _ in 0..8 {
        if dir.join("style/symbols").is_dir() {
            return dir;
        }
        if !dir.pop() {
            break;
        }
    }
    PathBuf::from(".")
}

/// QGIS `param(fill) #rrggbb`: the feature colour replaces the SVG default
/// (or the default is kept when `fill_hex` is `None`).
fn resolve_param_fill(text: &str, fill_hex: Option<&str>) -> String {
    const KEY: &str = "param(fill) #";
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(pos) = rest.find(KEY) {
        out.push_str(&rest[..pos]);
        let after = &rest[pos + KEY.len()..];
        let hex_len = after.bytes().take_while(|b| b.is_ascii_hexdigit()).count().min(6);
        let default = &after[..hex_len];
        match fill_hex {
            Some(f) => out.push_str(f),
            None => {
                out.push('#');
                out.push_str(default);
            }
        }
        rest = &after[hex_len..];
    }
    out.push_str(rest);
    out
}

#[cfg(test)]
mod tests {
    use super::resolve_param_fill;

    #[test]
    fn param_fill_takes_feature_colour_or_svg_default() {
        let svg = r##"<g fill="param(fill) #808080"/><g fill="param(fill) #469de4"/>"##;
        assert_eq!(
            resolve_param_fill(svg, Some("#949494")),
            r##"<g fill="#949494"/><g fill="#949494"/>"##
        );
        assert_eq!(
            resolve_param_fill(svg, None),
            r##"<g fill="#808080"/><g fill="#469de4"/>"##
        );
        assert_eq!(resolve_param_fill("no params", Some("#000000")), "no params");
    }
}

/// Resolve relative SVG path for a `road_marking_node` row.
pub fn road_marking_node_svg(
    road_marking: Option<&str>,
    symbol: Option<&str>,
    arrow: Option<&str>,
    class: Option<&str>,
) -> Option<String> {
    match road_marking.unwrap_or("") {
        "arrow" => {
            let a = arrow.filter(|s| !s.is_empty())?;
            Some(format!("traffic_signs/arrows/{a}.svg"))
        }
        "traffic_sign" => {
            let sym = symbol.filter(|s| !s.is_empty())?;
            let cls = class.filter(|s| !s.is_empty()).unwrap_or("DE");
            Some(format!("traffic_signs/{cls}/{sym}.svg"))
        }
        "symbol" => {
            let sym = symbol.filter(|s| !s.is_empty())?;
            match sym {
                "bicycle" | "footway" | "wheelchair" => Some(format!("traffic_signs/symbols/{sym}.svg")),
                "pedestrian" => Some("traffic_signs/symbols/footway.svg".to_string()),
                _ => None,
            }
        }
        _ => None,
    }
}
