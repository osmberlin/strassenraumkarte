//! `full-approx` layers below the OSM layer buckets: landuse, pitches, water, landscape.

use anyhow::Result;
use geo_types::{Geometry, Polygon};
use tiny_skia::{
    BlendMode, Color, FillRule, LineCap, Mask, PathBuilder, Pixmap, PixmapPaint, Transform,
};

use crate::paint::{
    fill_polygons, fill_polygons_inner_shadow_multiply, fill_polygons_raster_fill,
    geometry_points, geometry_polygons, hatch_pass, polygon_to_path, DropShadow, RasterFillParams,
};
use crate::palette::{
    fill_for_landuse, fill_for_pitch, fill_sandpit, landuse_class_rules, landuse_surface_rule,
    pitch_surface_rule, TextureRule,
};
use crate::pitch_markings::{stamp_at_map_point, stem_for_feature, PitchMarkingCatalog};
use crate::qgis::{
    along, circle, hex, hex_a, num, polygon_shadow, simple_fill, solid, stack_blur, text,
    with_opacity, Clip, Cx, Pen,
};
use crate::svg_stamps::SvgStampCatalog;
use crate::textures::TextureCatalog;
use crate::tile::RenderExtent;

/// Apply one QGIS RasterFill rule (`palette::TextureRule`) when its texture loaded.
pub fn texture(
    pm: &mut Pixmap,
    extent: RenderExtent,
    geom: &Geometry<f64>,
    textures: &TextureCatalog,
    rule: TextureRule,
    direction: Option<f64>,
) {
    let Some(tex) = textures.get(rule.id) else { return };
    let params = RasterFillParams {
        alpha: rule.alpha,
        width_m: rule.width_m,
        map_units: rule.map_units,
        angle_deg: rule.angle_deg(direction),
        multiply: rule.multiply,
    };
    fill_polygons_raster_fill(pm, extent, geom.clone(), tex, params);
}

/// Colour fading to transparent over `width_px` outside the polygon edges, drawn as nested
/// outlines (the inner half is covered by the fill on top).
pub fn soft_edge(pm: &mut Pixmap, extent: RenderExtent, geom: &Geometry<f64>, color: Color, width_px: f32) {
    let steps = (width_px.ceil() as i32 * 2).clamp(2, 12);
    for i in (1..=steps).rev() {
        let mut c = color;
        // Shares chosen so that the stacked rings ramp linearly from opaque to 0.
        c.set_alpha(if i == steps { 0.5 / steps as f32 } else { 1.0 / (i as f32 + 0.5) });
        let mut pen = Pen::new(c, 2.0 * width_px * i as f32 / steps as f32);
        pen.join = tiny_skia::LineJoin::Round;
        pen.rings(pm, extent, geom);
    }
}

/// QGIS Lineburst outside the edges of merged polygons: from the feature colour to transparent
/// white over `width_px`.
pub fn edge_burst(pm: &mut Pixmap, extent: RenderExtent, items: &[(Color, &Geometry<f64>)], width_px: f32) {
    if items.is_empty() {
        return;
    }
    let steps = (width_px.ceil() as i32 * 2).clamp(2, 16);
    with_opacity(pm, 1.0, |layer| {
        for i in (0..steps).rev() {
            let t = (i as f32 + 0.5) / steps as f32;
            let stroke = tiny_skia::Stroke {
                width: 2.0 * width_px * (i + 1) as f32 / steps as f32,
                line_join: tiny_skia::LineJoin::Round,
                ..Default::default()
            };
            for (color, geom) in items {
                let mix = |c: f32| c + (1.0 - c) * t;
                let c = Color::from_rgba(mix(color.red()), mix(color.green()), mix(color.blue()), 1.0 - t);
                let mut paint = solid(c.unwrap_or(*color));
                paint.blend_mode = BlendMode::Source;
                for poly in geometry_polygons((*geom).clone()) {
                    if let Some(path) = crate::paint::polygon_to_path(extent, &poly) {
                        layer.stroke_path(&path, &paint, &stroke, Transform::identity(), None);
                    }
                }
            }
        }
    });
}

fn shadow(offset_m: f64, angle_deg: f64, blur_m: f64, color: &str, opacity: f32) -> DropShadow {
    DropShadow { offset_m, angle_deg, blur_m, color: hex(color), opacity }
}

/// `landuse`, `scrub (<= z16)` / `(> z16)` and `landuse surface`.
pub fn landuse(cx: &mut Cx, pm: &mut Pixmap, textures: &TextureCatalog) -> Result<()> {
    let rows = cx.rows(
        Clip::Polygon,
        "landuse",
        "class, surface, (class = 'scrub') AS scrub",
        "class IS NOT NULL",
        "scrub, ST_Area(geom) DESC, tid",
    )?;
    let (extent, scale) = (cx.extent, cx.scale());
    let glow_px = extent.metres_to_px(1.1);
    let outline_px = cx.px(0.15);
    let ms = cx.ms();
    cx.paint(|| {
        for (row, geom) in &rows {
            let class = text(row, "class").unwrap_or_default();
            if class == "outdoor_seating" {
                hatch_pass(pm, extent, geom.clone(), hex_a("#dce6cb", 0.67), 135.0, 0.5 * ms, 1.2 * ms);
                Pen::new(hex("#dce6cb"), outline_px).rings(pm, extent, geom);
                continue;
            }
            let Some(fill) = fill_for_landuse(&class) else { continue };
            let effect = match class.as_str() {
                "forest" | "trees" | "wood" => Some((shadow(0.4, 40.0, 1.0, "#232323", 0.33), "#c8dbb6")),
                "scrub" if scale <= 4000.0 => Some((shadow(0.4, 40.0, 1.0, "#232323", 0.33), "#c4d8af")),
                "shrub" | "shrubbery" => Some((shadow(0.25, 45.0, 0.75, "#000000", 0.1), "#c8dbb6")),
                _ => None,
            };
            if let Some((sh, glow)) = effect {
                polygon_shadow(pm, extent, &geometry_polygons(geom.clone()), sh, BlendMode::Multiply);
                soft_edge(pm, extent, geom, hex(glow), glow_px);
            }
            simple_fill(pm, extent, geom, fill, None);
            for rule in landuse_class_rules(&class) {
                texture(pm, extent, geom, textures, *rule, None);
            }
        }
        if scale > 25000.0 {
            return;
        }
        for (row, geom) in &rows {
            if let Some(rule) = text(row, "surface").as_deref().and_then(landuse_surface_rule) {
                texture(pm, extent, geom, textures, rule, None);
            }
        }
    });
    Ok(())
}

/// `pitch` and `pitch surface`.
pub fn pitch(cx: &mut Cx, pm: &mut Pixmap, textures: &TextureCatalog) -> Result<()> {
    let rows = cx.rows(
        Clip::Polygon,
        "pitch",
        r#"surface, "surface:colour" AS colour, sport"#,
        "TRUE",
        "ST_Area(geom) DESC, tid",
    )?;
    let (extent, scale) = (cx.extent, cx.scale());
    let width = cx.px(0.12);
    cx.paint(|| {
        for (row, geom) in &rows {
            let fill = fill_for_pitch(
                text(row, "colour").as_deref(),
                text(row, "surface").as_deref(),
                text(row, "sport").as_deref(),
            );
            simple_fill(pm, extent, geom, fill, Some(Pen::new(hex("#ffffff"), width)));
        }
        if scale > 25000.0 {
            return;
        }
        for (row, geom) in &rows {
            if let Some(rule) = text(row, "surface").as_deref().and_then(pitch_surface_rule) {
                texture(pm, extent, geom, textures, rule, None);
            }
        }
    });
    Ok(())
}

/// `pitch_markings`: SVG field markings, stretched to the pitch.
pub fn pitch_markings(cx: &mut Cx, pm: &mut Pixmap, catalog: &PitchMarkingCatalog) -> Result<()> {
    if cx.scale() > 12000.0 {
        return Ok(());
    }
    let rows = cx.rows(
        Clip::Whole,
        "pitch_markings",
        "sport, hoops, dist_long::real AS dist_long, dist_short::real AS dist_short, direction::real AS direction",
        "TRUE",
        "tid",
    )?;
    let extent = cx.extent;
    cx.paint(|| {
        for (row, geom) in rows {
            let long = num(&row, "dist_long");
            let short = num(&row, "dist_short");
            let direction = num(&row, "direction").unwrap_or(0.0) as f32;
            let (sport, hoops) = (text(&row, "sport"), text(&row, "hoops"));
            let Some(stem) = stem_for_feature(sport.as_deref(), hoops.as_deref(), long.map(|v| v as f32)) else {
                continue;
            };
            let width_m = long.unwrap_or(20.0) * 0.95;
            let height_m = short.or(long).unwrap_or(20.0) * 0.95;
            for p in geometry_points(geom) {
                stamp_at_map_point(catalog, pm, extent, stem, p.x(), p.y(), width_m, height_m.max(2.0), direction);
            }
        }
    });
    Ok(())
}

pub fn sandpit(cx: &mut Cx, pm: &mut Pixmap, textures: &TextureCatalog) -> Result<()> {
    if cx.scale() > 25000.0 {
        return Ok(());
    }
    let rows = cx.rows(Clip::Polygon, "playground_polygon", "", "playground = 'sandpit'", "tid")?;
    let extent = cx.extent;
    let sigma = extent.metres_to_px(1.0) * 0.5;
    cx.paint(|| {
        for (_, geom) in rows {
            fill_polygons(pm, extent, geom.clone(), fill_sandpit());
            fill_polygons_inner_shadow_multiply(pm, extent, &[geom.clone()], sigma, 0.0, 0.2);
            texture(pm, extent, &geom, textures, landuse_class_rules("sand")[0], None);
        }
    });
    Ok(())
}

/// `waterway_clipped`, `water body` (with rim shade and texture), its depth effect and `wetland`.
pub fn water(cx: &mut Cx, pm: &mut Pixmap, textures: &TextureCatalog) -> Result<()> {
    let ways = cx.rows(Clip::Line, "waterway_clipped", "waterway, width, tunnel, covered", "TRUE", "tid")?;
    let bodies = cx.rows(Clip::Polygon, "water_body_dissolved", "ST_Area(geom)::float8 AS area", "TRUE", "tid")?;
    let wetlands = cx.rows(Clip::Polygon, "water_body", "", r#""natural" = 'wetland'"#, "tid")?;
    // Unclipped, with the radius of the largest inner circle: the depth ramp spans the whole
    // shape, and clipped edges must not count as shores (both would give seams between tiles).
    let depths = cx.rows(
        Clip::Whole,
        "water_body_dissolved",
        "(ST_MaximumInscribedCircle(geom)).radius::float8 AS radius",
        "TRUE",
        "tid",
    )?;
    let extent = cx.extent;
    let ms = cx.ms();
    cx.paint(|| {
        for (row, geom) in &ways {
            let set = |c: &str| text(row, c).is_some_and(|v| v != "no");
            let default = if matches!(text(row, "waterway").as_deref(), Some("river" | "canal")) { 12.0 } else { 1.5 };
            let width = extent.metres_to_px(num(row, "width").filter(|w| *w > 0.0).unwrap_or(default) * ms);
            let pen = if set("tunnel") || set("covered") {
                // Qt dot line: 1 on, 2 off in pen widths.
                Pen::new(hex_a("#b2abe0", 0.5), width).dashed(vec![width.max(0.5), (2.0 * width).max(1.0)])
            } else {
                Pen::new(hex("#b2abe0"), width)
            };
            pen.lines(pm, extent, geom);
        }
        for (row, geom) in &bodies {
            simple_fill(pm, extent, geom, hex("#cac7ed"), Some(Pen::new(hex("#a396d9"), 0.0)));
            let rim = (10.0 * num(row, "area").unwrap_or(1.0).max(1.0).log10() - 25.0).clamp(1.5, 20.0);
            let sigma = extent.metres_to_px(4.0) * 0.5;
            fill_polygons_inner_shadow_multiply(pm, extent, &[geom.clone()], sigma, 0.7, 1.0);
            inner_glow(pm, extent, geom, hex_a("#ffffff", 0.2), extent.metres_to_px(rim * ms));
            texture(pm, extent, geom, textures, WATER, None);
        }
        for (row, geom) in &depths {
            let max_px = extent.metres_to_px(num(row, "radius").unwrap_or(0.0));
            for poly in geometry_polygons(geom.clone()) {
                depth_effect(pm, extent, &poly, max_px);
            }
        }
        for (_, geom) in &wetlands {
            texture(pm, extent, geom, textures, WETLAND, None);
        }
    });
    Ok(())
}

pub const WATER: TextureRule = TextureRule {
    id: "water",
    alpha: 0.2,
    width_m: Some(35.0),
    map_units: false,
    angle: crate::palette::TextureAngle::Fixed(30),
    multiply: false,
};
const WETLAND: TextureRule = TextureRule {
    id: "wetland",
    alpha: 0.3,
    width_m: Some(30.0),
    map_units: false,
    angle: crate::palette::TextureAngle::Zero,
    multiply: false,
};

/// Shapeburst from `color` at the edge to transparent `width_px` inside it.
fn inner_glow(pm: &mut Pixmap, extent: RenderExtent, geom: &Geometry<f64>, color: Color, width_px: f32) {
    for poly in geometry_polygons(geom.clone()) {
        let Some(path) = crate::paint::polygon_to_path(extent, &poly) else { continue };
        let Some(mut mask) = tiny_skia::Mask::new(pm.width(), pm.height()) else { return };
        mask.fill_path(&path, tiny_skia::FillRule::EvenOdd, true, Transform::identity());
        const STEPS: i32 = 6;
        let mut c = color;
        c.set_alpha(color.alpha() / STEPS as f32);
        for i in 1..=STEPS {
            let stroke = tiny_skia::Stroke {
                width: 2.0 * width_px * i as f32 / STEPS as f32,
                line_join: tiny_skia::LineJoin::Round,
                ..Default::default()
            };
            pm.stroke_path(&path, &solid(c), &stroke, Transform::identity(), Some(&mask));
        }
    }
}

/// `water body (depth effect)`: ShapeburstFill from transparent grey at the shore to blue at the
/// innermost point, blurred, on a layer of 15 % opacity. `max_px` is that point's shore distance.
fn depth_effect(pm: &mut Pixmap, extent: RenderExtent, poly: &Polygon<f64>, max_px: f32) {
    // Three standard deviations of the blur.
    const BLUR_REACH: f32 = 66.0;
    if max_px <= 0.0 {
        return;
    }
    let Some(path) = polygon_to_path(extent, poly) else { return };
    let b = path.bounds();
    // The buffer and what the blur pulls into it.
    let x0 = (b.left() - 2.0).max(-BLUR_REACH).floor() as i32;
    let y0 = (b.top() - 2.0).max(-BLUR_REACH).floor() as i32;
    let x1 = (b.right() + 2.0).min(pm.width() as f32 + BLUR_REACH).ceil() as i32;
    let y1 = (b.bottom() + 2.0).min(pm.height() as f32 + BLUR_REACH).ceil() as i32;
    if x1 <= 0 || y1 <= 0 || x0 >= pm.width() as i32 || y0 >= pm.height() as i32 {
        return;
    }
    let (w, h) = ((x1 - x0) as usize, (y1 - y0) as usize);
    // Distances need every shore within `max_px` of that window. A large lake makes this canvas
    // huge, so it gets coarser then; the ramp is smooth enough for that.
    let pad = max_px + BLUR_REACH;
    let left = (b.left() - 2.0).max(-pad).floor();
    let top = (b.top() - 2.0).max(-pad).floor();
    let right = (b.right() + 2.0).min(pm.width() as f32 + pad).ceil();
    let bottom = (b.bottom() + 2.0).min(pm.height() as f32 + pad).ceil();
    let step = ((right - left).max(bottom - top) / 2048.0).ceil().max(1.0);
    let cols = ((right - left) / step).ceil() as usize + 1;
    let rows = ((bottom - top) / step).ceil() as usize + 1;
    let (Some(mut inside), Some(mut clip)) =
        (Mask::new(cols as u32, rows as u32), Mask::new(pm.width(), pm.height()))
    else {
        return;
    };
    let coarse = Transform::from_translate(-left, -top).post_scale(1.0 / step, 1.0 / step);
    inside.fill_path(&path, FillRule::EvenOdd, false, coarse);
    clip.fill_path(&path, FillRule::EvenOdd, true, Transform::identity());
    let dist = shore_distance(inside.data(), cols, rows);
    // Bilinear; exact where `step` is 1.
    let at = |x: usize, y: usize| {
        let u = ((x0 as f32 + x as f32 + 0.5 - left) / step - 0.5).clamp(0.0, (cols - 1) as f32);
        let v = ((y0 as f32 + y as f32 + 0.5 - top) / step - 0.5).clamp(0.0, (rows - 1) as f32);
        let (i, j) = (u as usize, v as usize);
        let row = |j: usize| {
            let (a, b) = (dist[j * cols + i], dist[j * cols + (i + 1).min(cols - 1)]);
            a + (b - a) * (u - i as f32)
        };
        let (upper, lower) = (row(j), row((j + 1).min(rows - 1)));
        step * (upper + (lower - upper) * (v - j as f32))
    };
    // Premultiplied channels, blurred one by one.
    let mut channels = [vec![0u8; w * h], vec![0u8; w * h], vec![0u8; w * h], vec![0u8; w * h]];
    for i in 0..w * h {
        let t = (at(i % w, i / w) / max_px).min(1.0);
        // QGIS two-colour ramp: rgba(237,237,237,0) → rgba(0,0,205,255).
        let grey = 237.0 * (1.0 - t);
        for (c, v) in [grey, grey, 237.0 - 32.0 * t].into_iter().enumerate() {
            channels[c][i] = (v * t).round() as u8;
        }
        channels[3][i] = (255.0 * t).round() as u8;
    }
    // Blur radius 18 px; Qt's stack blur uses k = 1 from radius 18 on.
    for c in &mut channels {
        stack_blur(c, w, h, 1);
    }
    let Some(mut img) = Pixmap::new(w as u32, h as u32) else { return };
    for (i, px) in img.data_mut().chunks_exact_mut(4).enumerate() {
        let a = channels[3][i];
        px.copy_from_slice(&[channels[0][i].min(a), channels[1][i].min(a), channels[2][i].min(a), a]);
    }
    let paint = PixmapPaint { opacity: 0.15, ..PixmapPaint::default() };
    pm.draw_pixmap(x0, y0, img.as_ref(), &paint, Transform::identity(), Some(&clip));
}

/// Euclidean distance of every covered pixel to the nearest uncovered one (Felzenszwalb).
fn shore_distance(mask: &[u8], w: usize, h: usize) -> Vec<f32> {
    // Larger than any squared distance in a canvas, small enough to stay exact in f32 sums.
    const FAR: f32 = 1e10;
    let mut d: Vec<f32> = mask.iter().map(|m| if *m > 127 { FAR } else { 0.0 }).collect();
    let n = w.max(h);
    let (mut f, mut v, mut z) = (vec![0f32; n], vec![0usize; n], vec![0f32; n + 1]);
    // Lower envelope of parabolas along one line.
    let mut line = |d: &mut [f32], start: usize, step: usize, len: usize| {
        for i in 0..len {
            f[i] = d[start + i * step];
        }
        let cross = |f: &[f32], q: usize, p: usize| {
            ((f[q] + (q * q) as f32) - (f[p] + (p * p) as f32)) / (2 * (q - p)) as f32
        };
        let mut k = 0;
        v[0] = 0;
        z[0] = f32::NEG_INFINITY;
        z[1] = f32::INFINITY;
        for q in 1..len {
            let mut s = cross(&f, q, v[k]);
            while s <= z[k] {
                k -= 1;
                s = cross(&f, q, v[k]);
            }
            k += 1;
            v[k] = q;
            z[k] = s;
            z[k + 1] = f32::INFINITY;
        }
        k = 0;
        for q in 0..len {
            while z[k + 1] < q as f32 {
                k += 1;
            }
            let dx = q as f32 - v[k] as f32;
            d[start + q * step] = dx * dx + f[v[k]];
        }
    };
    for x in 0..w {
        line(&mut d, x, w, h);
    }
    for y in 0..h {
        line(&mut d, y * w, 1, w);
    }
    d.iter_mut().for_each(|v| *v = v.sqrt());
    d
}

/// Centres of the `dog park` PointPatternFill (map units) inside `window` = (xmin, ymin, xmax,
/// ymax). The grid starts at the top left corner of the feature (`anchor`); every second row is
/// shifted right by half a step, every second column up by a quarter. As QGIS draws it, the
/// column at the left edge is a shifted one.
fn paw_grid(anchor: (f64, f64), step: f64, window: (f64, f64, f64, f64)) -> Vec<(f64, f64)> {
    let (ax, ay) = anchor;
    let first = |v: f64| (v / step).floor() as i64 - 1;
    let last = |v: f64| (v / step).ceil() as i64 + 1;
    let mut out = Vec::new();
    for i in first(window.0 - ax)..=last(window.2 - ax) {
        for j in first(ay - window.3)..=last(ay - window.1) {
            let x = ax + i as f64 * step + if j.rem_euclid(2) == 1 { step / 2.0 } else { 0.0 };
            let y = ay - j as f64 * step + if i.rem_euclid(2) == 0 { step / 4.0 } else { 0.0 };
            if x >= window.0 && x <= window.2 && y >= window.1 && y <= window.3 {
                out.push((x, y));
            }
        }
    }
    out
}

/// `dog park`: paw prints every 10 m, clipped to the area, at 10 % marker × 75 % layer opacity.
pub fn dog_park(cx: &mut Cx, pm: &mut Pixmap, svg: &SvgStampCatalog) -> Result<()> {
    if cx.scale() > 6000.0 {
        return Ok(());
    }
    // Unclipped: the grid hangs on the feature's bounding box.
    let rows = cx.rows(Clip::Whole, "landuse", "", "class = 'dog_park'", "tid")?;
    let (extent, ms) = (cx.extent, cx.ms());
    let size = 3.0 * ms;
    let b = extent.bounds;
    cx.paint(|| {
        for (_, geom) in rows {
            for poly in geometry_polygons(geom) {
                let Some(path) = polygon_to_path(extent, &poly) else { continue };
                let pts = &poly.exterior().0;
                let min = |f: fn(&geo_types::Coord) -> f64| pts.iter().map(f).fold(f64::INFINITY, f64::min);
                let max = |f: fn(&geo_types::Coord) -> f64| pts.iter().map(f).fold(f64::NEG_INFINITY, f64::max);
                let (x0, y0, x1, y1) = (min(|c| c.x), min(|c| c.y), max(|c| c.x), max(|c| c.y));
                let window = (
                    x0.max(b.minx) - size,
                    y0.max(b.miny) - size,
                    x1.min(b.maxx) + size,
                    y1.min(b.maxy) + size,
                );
                if window.0 > window.2 || window.1 > window.3 {
                    continue;
                }
                let (Some(mut layer), Some(mut clip)) =
                    (Pixmap::new(pm.width(), pm.height()), Mask::new(pm.width(), pm.height()))
                else {
                    return;
                };
                for (x, y) in paw_grid((x0, y1), 10.0 * ms, window) {
                    svg.stamp_feature_marker(&mut layer, extent, "leisure/paw.svg", None, x, y, size, None, 20.0, 1.0);
                }
                clip.fill_path(&path, FillRule::EvenOdd, true, Transform::identity());
                let paint = PixmapPaint { opacity: 0.075, ..PixmapPaint::default() };
                pm.draw_pixmap(0, 0, layer.as_ref(), &paint, Transform::identity(), Some(&clip));
            }
        }
    });
    Ok(())
}

/// `landscape_way`: cliff / embankment / earth bank, a spine with one-sided triangles.
pub fn landscape_way(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    let rows = cx.rows(
        Clip::Whole,
        "landscape_way",
        "ST_Length(geom)::float8 AS len",
        "class IN ('cliff', 'embankment', 'earth_bank')",
        "tid",
    )?;
    let extent = cx.extent;
    let ms = cx.ms();
    cx.paint(|| {
        with_opacity(pm, 0.5, |pm| {
            for (row, geom) in &rows {
                // Short lines use half-size symbols.
                let k = if num(row, "len").unwrap_or(0.0) < 20.0 { 0.5 } else { 1.0 };
                let color = hex("#965220");
                let mut pen = Pen::new(color, extent.metres_to_px(0.6 * k * ms));
                pen.cap = LineCap::Square;
                pen.lines(pm, extent, geom);
                let offset = extent.metres_to_px(0.6 * k * ms);
                let half = extent.metres_to_px(0.8 * k * ms);
                let Some(tri) = triangle(half) else { continue };
                for (x, y, a) in along(extent, geom, 2.4 * k * ms, 0.8 * k * ms) {
                    let t = Transform::from_rotate(180.0)
                        .post_translate(0.0, offset)
                        .post_rotate(a)
                        .post_translate(x, y);
                    pm.fill_path(&tri, &solid(color), tiny_skia::FillRule::Winding, t, None);
                }
            }
        });
    });
    Ok(())
}

/// `equilateral_triangle` marker, tip up.
fn triangle(half: f32) -> Option<tiny_skia::Path> {
    let mut pb = PathBuilder::new();
    pb.move_to(0.0, -half);
    pb.line_to(half * 0.866, half * 0.5);
    pb.line_to(-half * 0.866, half * 0.5);
    pb.close();
    pb.finish()
}

/// `landscape_node`: springs (the `peak` SVG path does not exist, QGIS draws nothing useful).
pub fn landscape_node(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    if cx.scale() > 6000.0 {
        return Ok(());
    }
    let rows = cx.rows(Clip::Whole, "landscape_node", "", "class = 'spring'", "tid")?;
    let (extent, size, width) = (cx.extent, cx.px(2.0), cx.px(0.5));
    for (_, geom) in rows {
        for p in geometry_points(geom) {
            let (x, y) = extent.map_to_px(p.x(), p.y());
            circle(pm, x, y, size, hex("#cac7ed"), Some(&Pen::new(hex("#a396d9"), width)));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shore_distance_counts_pixels_to_the_nearest_uncovered_one() {
        let mut mask = vec![255u8; 25];
        mask[0] = 0;
        let d = shore_distance(&mask, 5, 5);
        assert_eq!((d[0], d[1], d[5]), (0.0, 1.0, 1.0));
        assert!((d[24] - 32f32.sqrt()).abs() < 1e-4);
    }

    #[test]
    fn paw_grid_shifts_every_second_row_and_column() {
        let pts = paw_grid((0.0, 0.0), 10.0, (0.0, -10.0, 16.0, 3.0));
        for p in [(0.0, 2.5), (5.0, -7.5), (10.0, 0.0), (15.0, -10.0)] {
            assert!(pts.contains(&p), "{p:?} missing in {pts:?}");
        }
    }
}
