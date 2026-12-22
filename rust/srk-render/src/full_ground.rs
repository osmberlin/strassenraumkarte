//! `full-approx` layers below the OSM layer buckets: landuse, pitches, water, landscape.

use anyhow::Result;
use geo_types::Geometry;
use tiny_skia::{BlendMode, Color, LineCap, PathBuilder, Pixmap, Transform};

use crate::paint::{
    fill_polygons, fill_polygons_inner_shadow_multiply, fill_polygons_raster_fill,
    geometry_points, geometry_polygons, hatch_pass, DropShadow, RasterFillParams,
};
use crate::palette::{
    fill_for_landuse, fill_for_pitch, fill_sandpit, landuse_class_rules, landuse_surface_rule,
    pitch_surface_rule, TextureRule,
};
use crate::pitch_markings::{stamp_at_map_point, stem_for_feature, PitchMarkingCatalog};
use crate::qgis::{
    along, circle, hex, hex_a, num, polygon_shadow, simple_fill, solid, text, with_opacity, Clip,
    Cx, Pen,
};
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

/// `waterway_clipped`, `water body` (with rim shade and texture) and `wetland`.
pub fn water(cx: &mut Cx, pm: &mut Pixmap, textures: &TextureCatalog) -> Result<()> {
    let ways = cx.rows(Clip::Line, "waterway_clipped", "waterway, width, tunnel, covered", "TRUE", "tid")?;
    let bodies = cx.rows(Clip::Polygon, "water_body_dissolved", "ST_Area(geom)::float8 AS area", "TRUE", "tid")?;
    let wetlands = cx.rows(Clip::Polygon, "water_body", "", r#""natural" = 'wetland'"#, "tid")?;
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
