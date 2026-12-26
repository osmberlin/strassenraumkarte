//! `full-approx` street layers, drawn once per OSM layer bucket: bridges, street areas, steps,
//! markings, kerbs, rails, platforms, parked cars and tunnel entrances.

use anyhow::Result;
use geo_types::Geometry;
use tiny_skia::{
    BlendMode, Color, FillRule, GradientStop, LineCap, LinearGradient, PathBuilder, Pixmap, Point,
    SpreadMode, Transform,
};

use crate::full_ground::{edge_burst, texture};
use crate::paint::{
    geometry_points, geometry_polygons, hatch_pass, polygon_to_path,
    DropShadow,
};
use crate::palette::{
    fill_for_area_highway, fill_for_soft_edge, highway_surface_rule, platform_surface_rule,
    road_marking_colour, surface_colour,
};
use crate::qgis::{
    along, circle, cross2, drop_shadow, hash_line, hex, hex_a, num, polygon_shadow, simple_fill,
    solid, text, with_opacity, Clip, Cx, Pen,
};
use crate::svg_stamps::{road_marking_node_svg, SvgStampCatalog};
use crate::textures::TextureCatalog;

const ROAD_MARKING_OPACITY: f32 = 0.67;

/// `bridge_shade` (shadow only) and `bridge`.
pub fn bridge(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    if cx.scale() <= 25000.0 {
        let shade = cx.rows(Clip::Whole, "bridge_shade", "", "TRUE", "tid")?;
        let shadow = DropShadow { offset_m: 0.0, angle_deg: 0.0, blur_m: 5.0, color: Color::BLACK, opacity: 0.33 };
        let polys: Vec<_> = shade.into_iter().flat_map(|(_, g)| geometry_polygons(g)).collect();
        polygon_shadow(pm, cx.extent, &polys, shadow, BlendMode::Multiply);
    }
    for (_, geom) in cx.rows(Clip::Polygon, "bridge", "", "TRUE", "tid")? {
        simple_fill(pm, cx.extent, &geom, hex("#dddddd"), None);
    }
    Ok(())
}

const AREA_COLS: &str = r#""area:highway" AS area, class, role, surface, "sett:length" AS sett_length, direction"#;

/// `highway_area lineburst`, `highway_area colour` and `highway_area texture`.
pub fn highway_area(cx: &mut Cx, pm: &mut Pixmap, textures: &TextureCatalog) -> Result<usize> {
    let (extent, scale) = (cx.extent, cx.scale());
    if scale <= 12000.0 {
        let soft = cx.rows(
            Clip::Polygon,
            "highway_area",
            "surface",
            r#"("area:highway" = 'track' AND (class IS NULL OR class IN ('', 'grade2', 'grade3', 'grade4', 'grade5')))
               OR (informal = 'yes' AND surface IS DISTINCT FROM 'concrete:lanes')
               OR surface IN ('ground', 'dirt', 'earth')"#,
            "hierarchy DESC, tid",
        )?;
        let width = cx.px(1.0);
        cx.paint(|| {
            let items: Vec<_> =
                soft.iter().map(|(row, geom)| (fill_for_soft_edge(text(row, "surface").as_deref()), geom)).collect();
            edge_burst(pm, extent, &items, width);
        });
    }
    let rows = cx.rows(Clip::Polygon, "highway_area", AREA_COLS, "TRUE", "hierarchy DESC, tid")?;
    cx.paint(|| {
        for (row, geom) in &rows {
            area_colour(pm, extent, row, geom);
        }
        if scale > 12000.0 {
            return;
        }
        for (row, geom) in &rows {
            let rule = text(row, "surface")
                .as_deref()
                .and_then(|s| highway_surface_rule(s, num(row, "sett_length")));
            if let Some(rule) = rule {
                texture(pm, extent, geom, textures, rule, num(row, "direction"));
            }
        }
    });
    Ok(rows.len())
}

/// Fill plus hairline outline in the colour of the feature's group and surface.
fn area_colour(pm: &mut Pixmap, extent: crate::tile::RenderExtent, row: &postgres::Row, geom: &Geometry<f64>) {
    let col = |c: &str| text(row, c);
    let Some(fill) = fill_for_area_highway(
        col("area").as_deref(),
        col("class").as_deref(),
        col("role").as_deref(),
        col("surface").as_deref(),
    ) else {
        return;
    };
    simple_fill(pm, extent, geom, fill, Some(Pen::new(fill, 0.0)));
}

/// `building_passage`: streets under buildings, faintly above the building.
pub fn building_passage(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    if cx.scale() > 12000.0 {
        return Ok(());
    }
    let rows = cx.rows(Clip::Polygon, "highway_area_building_passage", AREA_COLS, "TRUE", "hierarchy DESC, tid")?;
    if rows.is_empty() {
        return Ok(());
    }
    let extent = cx.extent;
    cx.paint(|| {
        with_opacity(pm, 0.33, |pm| {
            for (row, geom) in &rows {
                area_colour(pm, extent, row, geom);
            }
        });
    });
    Ok(())
}

/// `steps`: treads, ramps and handrails.
pub fn steps(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    if cx.scale() > 12000.0 {
        return Ok(());
    }
    let rows = cx.rows(
        Clip::Whole,
        "highway_steps",
        r#"interval, width, "ramp:center" AS rc, "ramp:left" AS rl, "ramp:right" AS rr,
           "handrail:center" AS hc, "handrail:left" AS hl, "handrail:right" AS hr"#,
        "TRUE",
        "tid",
    )?;
    let extent = cx.extent;
    let ms = cx.ms();
    let px = |m: f64| extent.metres_to_px(m * ms);
    cx.paint(|| {
        for (row, geom) in &rows {
            let width = num(row, "width");
            let half = width.unwrap_or(0.0) / 2.0;
            let yes = |c: &str| text(row, c).as_deref() == Some("yes");
            let ramp = Pen::new(hex("#c4c8bc"), px(0.8));
            let rail = Pen::new(hex("#505050"), px(0.08));
            for (col, pen, offset) in [
                ("rc", &ramp, 0.0),
                ("rl", &ramp, (half - 0.5).max(0.0)),
                ("rr", &ramp, -(half - 0.5).max(0.0)),
                ("hc", &rail, 0.0),
                ("hl", &rail, half + 0.15),
                ("hr", &rail, -half - 0.15),
            ] {
                if yes(col) {
                    pen.lines_offset(pm, extent, geom, offset * ms);
                }
            }
        }
        for (row, geom) in &rows {
            let interval = num(row, "interval").unwrap_or(0.6);
            let at = along(extent, geom, interval * ms, interval * ms / 2.0);
            let tread = Pen::new(hex("#979c90"), px(0.06));
            hash_line(pm, &at, px(num(row, "width").unwrap_or(1.8)), 0.0, &tread);
        }
    });
    Ok(())
}

/// Tactile strip: grey band with a row of crosses.
fn tactile(pm: &mut Pixmap, cx: &Cx, geom: &Geometry<f64>, size_m: f64, offset_m: f64) {
    let (extent, ms) = (cx.extent, cx.ms());
    Pen::new(hex("#d3d3d3"), cx.px(size_m)).lines_offset(pm, extent, geom, offset_m * ms);
    let pen = Pen::new(hex("#eae8e3"), cx.px(size_m * 0.12));
    let shift = cx.px(offset_m);
    for (x, y, a) in along(extent, geom, size_m * ms, size_m / 2.0 * ms) {
        let (s, c) = a.to_radians().sin_cos();
        cross2(pm, x - s * shift, y + c * shift, a, cx.px(size_m), &pen);
    }
}

pub fn tactile_paving(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    if cx.scale() > 12000.0 {
        return Ok(());
    }
    for (row, geom) in cx.rows(Clip::Whole, "tactile_paving", "class", "TRUE", "tid")? {
        let offset = if text(&row, "class").as_deref() == Some("kerb") { -0.5 } else { 0.0 };
        tactile(pm, cx, &geom, 1.0, offset);
    }
    Ok(())
}

/// `highway_oneway`: pale chevrons along one-way streets. The rule for cycle lanes needs a column
/// that the table does not have.
pub fn highway_oneway(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    if cx.scale() > 12000.0 {
        return Ok(());
    }
    let rows = cx.rows(
        Clip::Whole,
        "highway_oneway",
        "highway, \"oneway:bicycle\"",
        "dual_carriageway IS DISTINCT FROM 'yes' AND highway IS DISTINCT FROM 'cycleway'",
        "tid",
    )?;
    let extent = cx.extent;
    let ms = cx.ms();
    cx.paint(|| {
        for (row, geom) in &rows {
            let (with, against) = match text(row, "highway").as_deref() {
                Some("cycleway" | "footway" | "path") => (1.0, 0.6),
                Some("service" | "track") => (1.5, 1.0),
                _ => (2.5, 2.0),
            };
            let chevrons = |pm: &mut Pixmap, size: f64, start: f64, turn: f32, pen: Pen| {
                let half = extent.metres_to_px(size / 2.0 * ms);
                let mut pb = PathBuilder::new();
                pb.move_to(-half, -half);
                pb.line_to(0.0, 0.0);
                pb.line_to(-half, half);
                let Some(path) = pb.finish() else { return };
                let pen = Pen { cap: LineCap::Square, ..pen };
                for (x, y, a) in along(extent, geom, 12.0 * ms, start * ms) {
                    pen.stroke_t(pm, &path, Transform::from_rotate(a + turn).post_translate(x, y));
                }
            };
            chevrons(pm, with, 3.0, 0.0, Pen::new(hex_a("#ffffff", 0.251), extent.metres_to_px(0.2 * ms)));
            if text(row, "oneway:bicycle").as_deref() == Some("no") {
                chevrons(pm, against, 0.0, 180.0, Pen::new(hex_a("#bfacc5", 0.749), extent.metres_to_px(0.3)));
            }
        }
    });
    Ok(())
}

pub fn road_marking_polygon(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    if cx.scale() > 25000.0 {
        return Ok(());
    }
    let rows = cx.rows(
        Clip::Whole,
        "road_marking_polygon",
        "road_marking, colour, pattern, direction::real AS direction",
        "TRUE",
        "tid",
    )?;
    if rows.is_empty() {
        return Ok(());
    }
    let extent = cx.extent;
    let ms = cx.ms();
    let white = hex("#ffffff");
    cx.paint(|| {
        with_opacity(pm, ROAD_MARKING_OPACITY, |pm| {
            for (row, geom) in &rows {
                let colour = text(row, "colour");
                match text(row, "road_marking").as_deref().unwrap_or("") {
                    "restriction" | "barred_area" => {
                        let pattern = text(row, "pattern");
                        let pattern = pattern.as_deref().unwrap_or("");
                        if matches!(pattern, "zigzag" | "x") {
                            continue;
                        }
                        Pen::new(white, extent.metres_to_px(0.12 * ms)).rings(pm, extent, geom);
                        let angle = num(row, "direction").map(|d| 90.0 - d);
                        // A NULL direction falls back to the static angles.
                        let cross = angle.map_or(0.0, |a| a - 90.0);
                        let angle = angle.unwrap_or(135.0);
                        match pattern {
                            "none" => {}
                            "crosshatch" | "chessboard" => {
                                hatch_pass(pm, extent, geom.clone(), white, angle, 0.25 * ms, 1.25 * ms);
                                hatch_pass(pm, extent, geom.clone(), white, cross, 0.25 * ms, 1.25 * ms);
                            }
                            _ => hatch_pass(pm, extent, geom.clone(), white, angle, 0.25 * ms, 0.75 * ms),
                        }
                    }
                    "crossing" | "surface_colour" => {
                        if let Some(mut fill) = surface_colour(colour.as_deref()) {
                            fill.set_alpha(0.45);
                            simple_fill(pm, extent, geom, fill, None);
                        }
                    }
                    _ => {
                        let fill = surface_colour(colour.as_deref()).unwrap_or(white);
                        simple_fill(pm, extent, geom, fill, None);
                    }
                }
            }
        });
    });
    Ok(())
}

pub fn road_marking_way(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    if cx.scale() > 12000.0 {
        return Ok(());
    }
    let rows = cx.rows(
        Clip::Whole,
        "road_marking_way",
        "colour, dasharray, stroke, width::real AS width",
        "NOT COALESCE(road_marking = 'parking_edge' AND class = 'inner', FALSE)
         AND COALESCE(stroke, '') NOT IN ('zebra', 'ladder', 'sharks_teeth')",
        "tid",
    )?;
    if rows.is_empty() {
        return Ok(());
    }
    let extent = cx.extent;
    let ms = cx.ms();
    cx.paint(|| {
        with_opacity(pm, ROAD_MARKING_OPACITY, |pm| {
            for (row, geom) in &rows {
                let width_m = num(row, "width").unwrap_or(0.12);
                let color = road_marking_colour(text(row, "colour").as_deref());
                let mut pen = Pen::new(color, extent.metres_to_px(width_m * ms));
                let dash: Vec<f32> = text(row, "dasharray")
                    .unwrap_or_default()
                    .split(';')
                    .filter_map(|v| v.trim().parse::<f64>().ok())
                    .map(|v| extent.metres_to_px(v * ms))
                    .collect();
                if dash.len() >= 2 && dash.len() % 2 == 0 && dash.iter().all(|d| *d > 0.0) {
                    pen = pen.dashed(dash);
                }
                let stroke = text(row, "stroke").unwrap_or_default();
                if stroke.contains("double") || stroke.contains(';') {
                    let off = width_m / 1.25 * ms;
                    pen.lines_offset(pm, extent, geom, off);
                    pen.lines_offset(pm, extent, geom, -off);
                } else {
                    pen.lines(pm, extent, geom);
                }
            }
        });
    });
    Ok(())
}

/// `road_marking_node`: painted arrows, traffic signs and symbols.
pub fn road_marking_node(cx: &mut Cx, pm: &mut Pixmap, svg: &SvgStampCatalog) -> Result<()> {
    if cx.scale() > 12000.0 {
        return Ok(());
    }
    let rows = cx.rows(
        Clip::Whole,
        "road_marking_node",
        "road_marking, symbol, arrow, class, colour, width::real AS width, length::real AS length, direction::real AS direction",
        "road_marking IN ('traffic_sign', 'arrow', 'symbol')",
        "tid",
    )?;
    let extent = cx.extent;
    let ms = cx.ms();
    cx.paint(|| {
        for (row, geom) in rows {
            let col = |c: &str| text(&row, c);
            let kind = col("road_marking");
            let Some(rel) = road_marking_node_svg(
                kind.as_deref(),
                col("symbol").as_deref(),
                col("arrow").as_deref(),
                col("class").as_deref(),
            ) else {
                continue;
            };
            // Traffic signs keep their own colours.
            let fill = (kind.as_deref() != Some("traffic_sign")).then(|| {
                let c = road_marking_colour(col("colour").as_deref()).to_color_u8();
                format!("#{:02x}{:02x}{:02x}", c.red(), c.green(), c.blue())
            });
            let mut direction = num(&row, "direction").unwrap_or(0.0) as f32;
            let (width, length) = (num(&row, "width"), num(&row, "length"));
            let (w, h) = if kind.as_deref() == Some("arrow") {
                let l = length.unwrap_or(5.0);
                (l * 0.3 * (2.0 - l / 5.0).clamp(1.0, 2.0), l)
            } else {
                direction += 180.0;
                (width.or(length).unwrap_or(1.0), length.or(width).unwrap_or(1.0))
            };
            for p in geometry_points(geom) {
                svg.stamp_at_map_opacity(
                    pm,
                    extent,
                    &rel,
                    fill.as_deref(),
                    p.x(),
                    p.y(),
                    w * ms,
                    h * ms,
                    direction,
                    ROAD_MARKING_OPACITY,
                );
            }
        }
    });
    Ok(())
}

/// `kerb shade` (Lineburst from black at the kerb to transparent on its right side) and `kerb`.
pub fn kerb(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    if cx.scale() > 12000.0 {
        return Ok(());
    }
    let rows = cx.rows(Clip::Line, "barrier_way", "kerb", "barrier = 'kerb'", "tid")?;
    let (extent, scale) = (cx.extent, cx.scale());
    let ms = cx.ms();
    let width = cx.px(0.15);
    cx.paint(|| {
        if scale <= 8000.0 {
            const STEPS: i32 = 5;
            // Equal shares: the stacked bands ramp from 0.2 at the kerb to 0.
            let black = Color::from_rgba(0.0, 0.0, 0.0, 0.2 / STEPS as f32).unwrap_or(Color::BLACK);
            for (row, geom) in &rows {
                let k = match text(row, "kerb").as_deref() {
                    Some("flush") => continue,
                    Some("lowered") => 0.5,
                    _ => 1.0,
                };
                let band = (scale / 2800.0).sqrt() * ms * k;
                for i in 0..STEPS {
                    let w = band * (f64::from(i) + 0.5) / f64::from(STEPS);
                    Pen::new(black, extent.metres_to_px(w)).lines_offset(pm, extent, geom, w / 2.0);
                }
            }
        }
        for (row, geom) in &rows {
            let color = match text(row, "kerb").as_deref() {
                Some("flush") => hex_a("#cccccc", 0.2),
                Some("lowered") => hex_a("#7e7e7e", 0.5),
                _ => hex("#7e7e7e"),
            };
            Pen::new(color, width).lines(pm, extent, geom);
        }
    });
    Ok(())
}

/// `separation`: posts and bumps on lane separations.
pub fn separation(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    if cx.scale() > 12000.0 {
        return Ok(());
    }
    let rows = cx.rows(Clip::Whole, "separation", "separation", "separation IS NOT NULL", "tid")?;
    let extent = cx.extent;
    let ms = cx.ms();
    let px = |m: f64| extent.metres_to_px(m * ms);
    cx.paint(|| {
        for (row, geom) in &rows {
            let kind = text(row, "separation").unwrap_or_default();
            let at = along(extent, geom, 2.0 * ms, ms);
            let rim = Pen::new(hex_a("#ededed", 0.67), px(0.1));
            for (name, color, size) in [
                ("bollard", "#505050", 0.35),
                ("flex_post", "#a0a0a0", 0.3),
                ("vertical_panel", "#505050", 0.25),
            ] {
                if kind.contains(name) {
                    for (x, y, _) in &at {
                        circle(pm, *x, *y, px(size), hex_a(color, 0.67), Some(&rim));
                    }
                }
            }
            if kind.contains("bump") {
                hash_line(pm, &at, px(1.0), 90.0, &Pen::new(hex_a("#505050", 0.67), px(0.25)));
            }
        }
    });
    Ok(())
}

/// `railway tie` and `railway profile`.
pub fn railway(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    let rows = cx.rows(Clip::Whole, "railway_way", "railway, gauge", "tunnel IS DISTINCT FROM 'yes'", "tid")?;
    if rows.is_empty() {
        return Ok(());
    }
    let (extent, scale) = (cx.extent, cx.scale());
    let ms = cx.ms();
    let px = |m: f64| extent.metres_to_px(m * ms);
    let parts: Vec<_> = rows
        .iter()
        .map(|(row, geom)| {
            let unused = matches!(text(row, "railway").as_deref(), Some("abandoned" | "construction" | "disused"));
            let gauge = num(row, "gauge").filter(|g| *g > 100.0 && *g < 5000.0).map(|g| g / 1000.0);
            (unused, gauge, geom)
        })
        .collect();
    cx.paint(|| {
        if scale > 12000.0 {
            for (unused, gauge, geom) in &parts {
                let gauge = gauge.unwrap_or(1.435);
                let (bed, rail) = if *unused {
                    (hex_a("#b0b0af", 0.067), hex_a("#8ea08e", 0.29))
                } else {
                    (hex_a("#a8a8a7", 0.13), hex_a("#808080", 0.29))
                };
                Pen::new(bed, px(gauge + 1.1)).lines(pm, extent, geom);
                Pen::new(rail, px(gauge + 0.24)).lines(pm, extent, geom);
            }
            return;
        }
        with_opacity(pm, 0.4, |pm| {
            for (unused, gauge, geom) in &parts {
                let color = if *unused { hex_a("#b0b0af", 0.5) } else { hex("#a8a8a7") };
                let at = along(extent, geom, 0.9 * ms, 0.0);
                hash_line(pm, &at, px(gauge.map_or(2.5, |g| g + 1.1)), 0.0, &Pen::new(color, px(0.3)));
            }
        });
        for (unused, gauge, geom) in &parts {
            let half = gauge.map_or(0.7175, |g| g / 2.0) * ms;
            let pen = Pen::new(hex(if *unused { "#8ea08e" } else { "#808080" }), px(0.24));
            pen.lines_offset(pm, extent, geom, -half);
            pen.lines_offset(pm, extent, geom, half);
        }
    });
    railway_node(cx, pm)
}

/// `railway_node`: buffer stops and signals.
fn railway_node(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    if cx.scale() > 6000.0 {
        return Ok(());
    }
    let rows = cx.rows(
        Clip::Whole,
        "railway_node",
        "railway, direction",
        "railway IN ('buffer_stop', 'signal')",
        "tid",
    )?;
    for (row, geom) in rows {
        let angle = num(&row, "direction").unwrap_or(0.0) as f32;
        let bar = text(&row, "railway").as_deref() == Some("buffer_stop");
        for p in geometry_points(geom) {
            let (x, y) = cx.extent.map_to_px(p.x(), p.y());
            if bar {
                let mut pb = PathBuilder::new();
                pb.move_to(-cx.px(1.5), 0.0);
                pb.line_to(cx.px(1.5), 0.0);
                if let Some(path) = pb.finish() {
                    let t = Transform::from_rotate(angle).post_translate(x, y);
                    Pen::new(hex("#787878"), cx.px(0.4)).stroke_t(pm, &path, t);
                }
            } else {
                let (s, c) = angle.to_radians().sin_cos();
                let d = cx.px(0.2);
                for k in [d, -d] {
                    circle(pm, x - s * k, y + c * k, cx.px(0.75), hex("#939393"), None);
                }
            }
        }
    }
    Ok(())
}

/// The platform layers: shade, fill, texture, outline, safety line, tactile strip.
pub fn platform(cx: &mut Cx, pm: &mut Pixmap, textures: &TextureCatalog) -> Result<()> {
    let (extent, scale) = (cx.extent, cx.scale());
    if scale > 50000.0 {
        return Ok(());
    }
    let near = scale <= 12000.0;
    let is_tram = |row: &postgres::Row| text(row, "class").as_deref() == Some("tram");
    if near {
        for (row, geom) in cx.rows(Clip::Polygon, "platform_shade", "class", "TRUE", "tid")? {
            let opacity = if is_tram(&row) { 0.12 } else { 0.3 };
            let blur = DropShadow { offset_m: 0.0, angle_deg: 0.0, blur_m: 1.0, color: hex("#232323"), opacity };
            polygon_shadow(pm, extent, &geometry_polygons(geom), blur, BlendMode::SourceOver);
        }
    }
    let areas = cx.rows(Clip::Polygon, "platform_area", "class, surface", "TRUE", "tid")?;
    if areas.is_empty() {
        return Ok(());
    }
    for (row, geom) in &areas {
        simple_fill(pm, extent, geom, hex(if is_tram(row) { "#e9e8e2" } else { "#eceae3" }), None);
    }
    if !near {
        return Ok(());
    }
    with_opacity(pm, 0.5, |pm| {
        for (row, geom) in &areas {
            if let Some(rule) = text(row, "surface").as_deref().and_then(platform_surface_rule) {
                texture(pm, extent, geom, textures, rule, None);
            }
        }
    });
    for (row, geom) in &areas {
        Pen::new(hex("#7e7e7e"), cx.px(if is_tram(row) { 0.12 } else { 0.15 })).rings(pm, extent, geom);
    }
    let edges = cx.rows(Clip::Whole, "platform_edge", "class, type", "TRUE", "type, tid")?;
    for (row, geom) in &edges {
        match text(row, "type").as_deref() {
            Some("safety_line") => Pen::new(hex("#ffffff"), cx.px(0.12)).lines(pm, extent, geom),
            Some("tactile") => {
                let offset = if text(row, "class").as_deref() == Some("kerb") { -0.5 } else { 0.0 };
                tactile(pm, cx, geom, 0.6, offset);
            }
            _ => {}
        }
    }
    Ok(())
}

/// `street parking (> z17)` and `(<= z17)`: one layer, the drop shadow only below 1:2000.
pub fn street_parking(cx: &mut Cx, pm: &mut Pixmap, svg: &SvgStampCatalog) -> Result<()> {
    const CAR_WIDTH_M: f64 = 2.4;
    const OPACITY: f32 = 0.67;
    let (extent, scale) = (cx.extent, cx.scale());
    if scale > 25000.0 {
        return Ok(());
    }
    let rows = cx.rows(Clip::Whole, "street_parking_point", "type, colour, angle", "type IS NOT NULL", "tid")?;
    if rows.is_empty() {
        return Ok(());
    }
    let width = CAR_WIDTH_M * cx.ms();
    let Some(mut cars) = Pixmap::new(pm.width(), pm.height()) else { return Ok(()) };
    cx.paint(|| {
        for (row, geom) in rows {
            let rel = format!("cars/{}.svg", text(&row, "type").unwrap_or_default());
            let angle = num(&row, "angle").unwrap_or(0.0) as f32;
            let colour = text(&row, "colour");
            for p in geometry_points(geom) {
                svg.stamp_feature_marker(&mut cars, extent, &rel, colour.as_deref(), p.x(), p.y(), width, None, angle, 1.0);
            }
        }
        with_opacity(pm, OPACITY, |pm| {
            if scale < 2000.0 {
                drop_shadow(pm, extent, &cars, (0, 0), DropShadow::parked_car(), BlendMode::SourceOver);
            }
            pm.draw_pixmap(0, 0, cars.as_ref(), &Default::default(), Transform::identity(), None);
        });
    });
    Ok(())
}

/// `tunnel_entrance shade` (gradient from the portal outwards) and `tunnel_entrance outline`.
pub fn tunnel_entrance(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    const SHADE_ALPHA: f32 = 210.0 / 255.0 * 0.5;
    if cx.scale() > 50000.0 {
        return Ok(());
    }
    let rows = cx.rows(Clip::Whole, "tunnel_entrance", "type, grad_x1, grad_y1, grad_x2, grad_y2", "TRUE", "tid")?;
    let extent = cx.extent;
    for (row, geom) in &rows {
        let g: Option<Vec<f64>> = ["grad_x1", "grad_y1", "grad_x2", "grad_y2"].iter().map(|c| num(row, c)).collect();
        let Some(g) = g else { continue };
        for poly in geometry_polygons(geom.clone()) {
            let Some(path) = polygon_to_path(extent, &poly) else { continue };
            // Gradient references are fractions of the bounding box, origin top left.
            let b = path.bounds();
            let at = |x: f64, y: f64| Point::from_xy(b.left() + x as f32 * b.width(), b.top() + y as f32 * b.height());
            let stops = vec![
                GradientStop::new(0.0, Color::from_rgba(0.0, 0.0, 0.0, SHADE_ALPHA).unwrap_or(Color::BLACK)),
                GradientStop::new(1.0, Color::TRANSPARENT),
            ];
            let Some(shader) =
                LinearGradient::new(at(g[0], g[1]), at(g[2], g[3]), stops, SpreadMode::Pad, Transform::identity())
            else {
                continue;
            };
            let mut paint = solid(Color::BLACK);
            paint.shader = shader;
            pm.fill_path(&path, &paint, FillRule::EvenOdd, Transform::identity(), None);
        }
    }
    let ms = cx.ms();
    let pen = Pen::new(hex("#606060"), cx.px(0.3));
    for (row, geom) in &rows {
        if text(row, "type").as_deref() != Some("road") {
            continue;
        }
        for poly in geometry_polygons(geom.clone()) {
            // Both portal walls, plus the threshold extended by 0.15 m at each end.
            let c = &poly.exterior().0;
            if c.len() < 5 {
                continue;
            }
            let (dx, dy) = (c[4].x - c[3].x, c[4].y - c[3].y);
            let k = 0.15 * ms / dx.hypot(dy).max(1e-9);
            let ends = [(c[0], c[1]), (c[2], c[3]), (
                geo_types::Coord { x: c[3].x - dx * k, y: c[3].y - dy * k },
                geo_types::Coord { x: c[4].x + dx * k, y: c[4].y + dy * k },
            )];
            for (a, b) in ends {
                let line = Geometry::LineString(geo_types::LineString(vec![a, b]));
                pen.lines(pm, extent, &line);
            }
        }
    }
    Ok(())
}

/// `bus stop platform (polygon)` and `(way)`.
pub fn bus_stop_platform(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    if cx.scale() > 25000.0 {
        return Ok(());
    }
    let yellow = hex_a("#f0c900", 0.333);
    for (_, geom) in cx.rows(Clip::Polygon, "bus_stop_polygon", "", "TRUE", "tid")? {
        simple_fill(pm, cx.extent, &geom, yellow, None);
    }
    for (_, geom) in cx.rows(Clip::Line, "bus_stop_way", "", "TRUE", "tid")? {
        Pen::new(yellow, cx.px(1.0)).lines(pm, cx.extent, &geom);
    }
    Ok(())
}

pub fn bus_stop_sign(cx: &mut Cx, pm: &mut Pixmap, svg: &SvgStampCatalog) -> Result<()> {
    if cx.scale() > 25000.0 {
        return Ok(());
    }
    let size = 1.8 * cx.ms();
    for (_, geom) in cx.rows(Clip::Whole, "bus_stop_sign", "", "TRUE", "tid")? {
        for p in geometry_points(geom) {
            svg.stamp_at_map_opacity(pm, cx.extent, "traffic_signs/DE/224.svg", None, p.x(), p.y(), size, size, 0.0, 0.75);
        }
    }
    Ok(())
}

/// `construction`: yellow stripes over the site, inside a yellow edge.
pub fn construction(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    let rows = cx.rows(Clip::Whole, "landuse", "", "class = 'construction'", "tid")?;
    if rows.is_empty() {
        return Ok(());
    }
    let ms = cx.ms();
    with_opacity(pm, 0.2, |pm| {
        for (_, geom) in &rows {
            hatch_pass(pm, cx.extent, geom.clone(), hex("#ffea00"), 67.0, 1.2 * ms, 2.6 * ms);
            crate::full_features::inset(cx, pm, geom, hex("#ffea00"), 0.6, 0.3);
        }
    });
    Ok(())
}
