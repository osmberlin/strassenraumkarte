//! `full-approx` layers above the street, per OSM layer bucket: trees, buildings and roofs.

use anyhow::Result;
use tiny_skia::{
    BlendMode, Color, FillRule, GradientStop, Pixmap, Point, RadialGradient, SpreadMode, Transform,
};

use crate::paint::{geometry_points, geometry_polygons, polygon_to_path, DropShadow};
use crate::palette::{fill_building, fill_tree_trunk};
use crate::qgis::{
    circle, hex, num, polygon_shadow, rand, randf, simple_fill, solid, text, with_opacity, Clip,
    Cx, Pen,
};
use crate::tree_markers::{Crown, TreeMarkerCatalog};

/// `tree crown (> z16)` (crown shadow raster plus crown) and `(<= z16)` (crown only).
pub fn tree_crown(cx: &mut Cx, pm: &mut Pixmap, catalog: &TreeMarkerCatalog) -> Result<()> {
    let rows = cx.rows(
        Clip::Whole,
        "tree",
        r#"osm_id, "natural" AS kind, leaf_type, diameter_crown, height, source"#,
        r#""natural" IN ('tree', 'shrub')"#,
        "diameter_crown ASC NULLS FIRST, tid",
    )?;
    if rows.is_empty() {
        return Ok(());
    }
    let (extent, scale) = (cx.extent, cx.scale());
    let ms = cx.ms();
    let shadow_alpha = (67.0 * (9000.0 / scale).log2() / 3.0).clamp(0.0, 67.0) as f32 / 100.0;
    cx.paint(|| {
        with_opacity(pm, 0.25, |pm| {
            for (row, geom) in rows {
                let shrub = text(&row, "kind").as_deref() == Some("shrub");
                let kind = match (shrub, text(&row, "leaf_type").as_deref()) {
                    (true, _) => Crown::Shrub,
                    (_, Some("needleleaved")) => Crown::Needleleaved,
                    _ => Crown::Broadleaved,
                };
                for p in geometry_points(geom) {
                    let seed = if text(&row, "source").as_deref() == Some("forest_generated") {
                        (p.x() / 0.1).round() as i64 + (p.y() / 0.1).round() as i64 * 1_000_003
                    } else {
                        row.get("osm_id")
                    };
                    let angle = rand(-20, 20, seed) as f32;
                    let image = rand(1, catalog.variants(kind) as i64, seed + 1) as usize - 1;
                    let size = num(&row, "diameter_crown").filter(|d| *d > 0.0).unwrap_or_else(|| {
                        if shrub { randf(3.0, 6.0, seed + 3) } else { randf(5.0, 9.0, seed + 2) }
                    });
                    let (x, y) = extent.map_to_px(p.x(), p.y());
                    let size = extent.metres_to_px(size * ms);
                    if scale <= 6000.0 && shadow_alpha > 0.0 {
                        // Offset grows with the height above 5 m, up to 4 m towards the south-east.
                        let d = num(&row, "height").map(|h| 4.0 * (1.0 - (-(h - 5.0).max(0.0) / 20.0).exp()));
                        let sin40 = 40f64.to_radians().sin();
                        let cos40 = 40f64.to_radians().cos();
                        let (dx, dy) = match d {
                            Some(d) => (d * ms * sin40, -d * ms * cos40),
                            None if shrub => (0.7071, -0.7071),
                            None => (1.4142, -1.4142),
                        };
                        let grow = if shrub { 1.6667 } else { 1.8571 };
                        let offset = (extent.metres_to_px(dx), extent.metres_to_px(dy));
                        catalog.draw(pm, kind, true, image, (x, y), offset, size * grow, angle, shadow_alpha);
                    }
                    catalog.draw(pm, kind, false, image, (x, y), (0.0, 0.0), size, angle, 1.0);
                }
            }
        });
    });
    Ok(())
}

pub fn trunk(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    if cx.scale() > 6000.0 {
        return Ok(());
    }
    let rows = cx.rows(
        Clip::Whole,
        "tree",
        "circumference",
        r#"source = 'osm_feature' AND "natural" IN ('tree', 'tree_stump')"#,
        "tid",
    )?;
    let mut color = fill_tree_trunk();
    color.set_alpha(0.75);
    for (row, geom) in rows {
        let size = num(&row, "circumference").filter(|c| *c > 0.0).map_or(0.5, |c| c / std::f64::consts::PI);
        for p in geometry_points(geom) {
            let (x, y) = cx.extent.map_to_px(p.x(), p.y());
            circle(pm, x, y, cx.px(size), color, None);
        }
    }
    Ok(())
}

/// `building_shade`: soft contact shadow only, the shape itself is not drawn.
pub fn building_shade(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    let rows = cx.rows(Clip::Polygon, "building_shade", "", "TRUE", "tid")?;
    let extent = cx.extent;
    let polys: Vec<_> = rows.into_iter().flat_map(|(_, g)| geometry_polygons(g)).collect();
    cx.paint(|| polygon_shadow(pm, extent, &polys, DropShadow::building_shade(), BlendMode::SourceOver));
    Ok(())
}

/// `building_parts_dissolved_height`: low to high, each part casts its shadow on the lower ones.
pub fn building(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    let rows = cx.rows(Clip::Polygon, "building_parts_dissolved_height", "", "TRUE", "height NULLS FIRST, tid")?;
    let extent = cx.extent;
    let width = cx.px(0.015);
    cx.paint(|| {
        for (_, geom) in rows {
            polygon_shadow(pm, extent, &geometry_polygons(geom.clone()), DropShadow::building(), BlendMode::SourceOver);
            simple_fill(pm, extent, &geom, fill_building(), Some(Pen::new(hex("#808080"), width)));
        }
    });
    Ok(())
}

/// `roof_parts`: roof planes tinted by their slope direction.
pub fn roof_parts(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    let rows = cx.rows(Clip::Whole, "roof_parts", "class, shade", "TRUE", "tid")?;
    if rows.is_empty() {
        return Ok(());
    }
    let extent = cx.extent;
    cx.paint(|| {
        with_opacity(pm, 0.12, |pm| {
            for (row, geom) in &rows {
                match text(row, "class").as_deref() {
                    Some("flat") => simple_fill(pm, extent, geom, hex("#ddd1cf"), None),
                    Some("gabled" | "hipped") => {
                        let v = 1.0 - num(row, "shade").unwrap_or(0.0) as f32 * 200.0 / 255.0;
                        let c = Color::from_rgba(v, v * 0.9451, v * 0.9373, 1.0).unwrap_or(Color::WHITE);
                        simple_fill(pm, extent, geom, c, None);
                    }
                    Some("dome") => {
                        for poly in geometry_polygons(geom.clone()) {
                            dome(pm, extent, &poly);
                        }
                    }
                    _ => {}
                }
            }
        });
    });
    Ok(())
}

/// Radial gradient from the light centre (0.35, 0.65) to the corner of the bounding box.
fn dome(pm: &mut Pixmap, extent: crate::tile::RenderExtent, poly: &geo_types::Polygon<f64>) {
    let Some(path) = polygon_to_path(extent, poly) else { return };
    let b = path.bounds();
    let c = Point::from_xy(b.left() + 0.35 * b.width(), b.top() + 0.65 * b.height());
    let radius = (b.right() - c.x).hypot(b.bottom() - c.y);
    let stops = vec![GradientStop::new(0.0, hex("#fff1ef")), GradientStop::new(1.0, Color::BLACK)];
    if let Some(shader) = RadialGradient::new(c, 0.0, c, radius, stops, SpreadMode::Pad, Transform::identity()) {
        let mut paint = solid(Color::BLACK);
        paint.shader = shader;
        pm.fill_path(&path, &paint, FillRule::EvenOdd, Transform::identity(), None);
    }
}

/// `building_lines` and `roof_lines`.
pub fn building_lines(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    if cx.scale() > 12000.0 {
        return Ok(());
    }
    let lines = cx.rows(Clip::Line, "building_lines", "class", "TRUE", "tid")?;
    let roofs = cx.rows(Clip::Line, "roof_lines", "class", ROOF_LINES, "tid")?;
    let extent = cx.extent;
    let ms = cx.ms();
    let px = |m: f64| extent.metres_to_px(m * ms);
    let grey = hex("#808080");
    cx.paint(|| {
        for (row, geom) in &lines {
            let width = match text(row, "class").as_deref() {
                Some("footline_covered") => {
                    Pen::new(hex("#cacaca"), px(0.2)).lines(pm, extent, geom);
                    let dash = vec![px(0.45).max(0.01); 2];
                    Pen::new(grey, px(0.1)).dashed(dash).lines(pm, extent, geom);
                    continue;
                }
                Some("footline_uncovered") => 0.05,
                Some("part_outline") => 0.02,
                _ => continue,
            };
            Pen::new(grey, px(width)).lines(pm, extent, geom);
        }
        for (row, geom) in &roofs {
            let width = if text(row, "class").as_deref() == Some("parapet") { 0.03 } else { 0.04 };
            Pen::new(grey, px(width)).lines(pm, extent, geom);
        }
    });
    Ok(())
}

/// The layer filter: generated edges and ridges stay hidden, mapped ones are drawn.
const ROOF_LINES: &str = "class = 'parapet' OR (class IN ('edge', 'ridge') AND source = 'osm_feature')";
