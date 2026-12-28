//! `full-approx` furniture, per OSM layer bucket: barriers, playgrounds, `feature_*` layers
//! (background, middleground, foreground) and entrances.

use anyhow::Result;
use geo_types::Geometry;
use postgres::Row;
use tiny_skia::{BlendMode, Color, FillRule, Path, PathBuilder, Pixmap, Rect, Transform};

use crate::full_ground::{texture, WATER};
use crate::paint::{fill_polygons_inner_shadow_multiply, geometry_points, geometry_polygons, hatch_pass, DropShadow};
use crate::palette::TextureRule;
use crate::qgis::{
    along, circle, drop_shadow, hash_line, hex, hex_a, num, polygon_shadow, rand, randf, simple_fill,
    solid, text, Clip, Cx, Pen,
};
use crate::svg_stamps::SvgStampCatalog;
use crate::textures::TextureCatalog;
use crate::tree_markers::{draw_raster, style_raster};

const GREY: &str = "#808080";
const DARK: &str = "#505050";
const BLACK: &str = "#232323";
const WOOD: (&str, &str) = ("#d2c8a0", "#b7916e");

#[derive(Clone, Copy, PartialEq)]
enum Shape {
    Circle,
    Square,
    /// Left half of the square.
    HalfSquare,
    /// Upper half of the circle.
    SemiCircle,
    /// `cross2`: outline only.
    Cross,
    /// `line`: vertical stroke, outline only.
    Line,
    Pentagon,
    Octagon,
    /// `equilateral_triangle`, tip up.
    Triangle,
    /// `arrow`, tip up.
    Arrow,
    /// `filled_arrowhead`, tip right.
    Arrowhead,
}

/// QGIS SimpleMarker; sizes in ground metres, angles clockwise.
#[derive(Clone, Copy)]
struct Mark {
    shape: Shape,
    size: f64,
    fill: Color,
    line: Color,
    line_w: f64,
    angle: f32,
    /// Turned by `angle`.
    offset: (f64, f64),
}

fn mark(shape: Shape, size: f64, fill: &str, line: &str, line_w: f64) -> Mark {
    let hairline_only = matches!(shape, Shape::Cross | Shape::Line);
    let fill = if hairline_only { Color::TRANSPARENT } else { hex(fill) };
    Mark { shape, size, fill, line: hex(line), line_w, angle: 0.0, offset: (0.0, 0.0) }
}

impl Mark {
    fn turned(mut self, angle: f64) -> Self {
        self.angle = angle as f32;
        self
    }

    fn at(mut self, x: f64, y: f64) -> Self {
        self.offset = (x, y);
        self
    }

    fn fill_alpha(mut self, a: f32) -> Self {
        self.fill.set_alpha(a);
        self
    }

    fn alpha(mut self, a: f32) -> Self {
        self.fill.set_alpha(self.fill.alpha() * a);
        self.line.set_alpha(self.line.alpha() * a);
        self
    }

    fn draw(&self, cx: &Cx, pm: &mut Pixmap, (x, y): (f32, f32)) {
        let Some(path) = shape_path(self.shape, cx.px(self.size) / 2.0) else { return };
        let t = Transform::from_translate(cx.px(self.offset.0), cx.px(self.offset.1))
            .post_rotate(self.angle)
            .post_translate(x, y);
        if self.fill.alpha() > 0.0 {
            pm.fill_path(&path, &solid(self.fill), FillRule::Winding, t, None);
        }
        if self.line_w > 0.0 {
            Pen::new(self.line, cx.px(self.line_w)).stroke_t(pm, &path, t);
        }
    }
}

fn shape_path(shape: Shape, r: f32) -> Option<Path> {
    let mut pb = PathBuilder::new();
    let poly = |pb: &mut PathBuilder, pts: &[(f32, f32)]| {
        pb.move_to(pts[0].0 * r, pts[0].1 * r);
        for p in &pts[1..] {
            pb.line_to(p.0 * r, p.1 * r);
        }
        pb.close();
    };
    match shape {
        Shape::Circle => return PathBuilder::from_circle(0.0, 0.0, r),
        Shape::Square => return Some(PathBuilder::from_rect(Rect::from_ltrb(-r, -r, r, r)?)),
        Shape::HalfSquare => return Some(PathBuilder::from_rect(Rect::from_ltrb(-r, -r, 0.0, r)?)),
        Shape::SemiCircle => {
            let k = 0.5523 * r;
            pb.move_to(r, 0.0);
            pb.cubic_to(r, -k, k, -r, 0.0, -r);
            pb.cubic_to(-k, -r, -r, -k, -r, 0.0);
            pb.close();
        }
        Shape::Cross => {
            pb.move_to(-r, -r);
            pb.line_to(r, r);
            pb.move_to(r, -r);
            pb.line_to(-r, r);
        }
        Shape::Line => {
            pb.move_to(0.0, -r);
            pb.line_to(0.0, r);
        }
        Shape::Pentagon => {
            let p = |d: f32| (d.to_radians().sin(), -d.to_radians().cos());
            poly(&mut pb, &[p(0.0), p(72.0), p(144.0), p(216.0), p(288.0)]);
        }
        Shape::Octagon => {
            let v = 0.4142;
            poly(&mut pb, &[(-v, 1.0), (-1.0, v), (-1.0, -v), (-v, -1.0), (v, -1.0), (1.0, -v), (1.0, v), (v, 1.0)]);
        }
        Shape::Triangle => poly(&mut pb, &[(0.0, -1.0), (0.866, 0.5), (-0.866, 0.5)]),
        Shape::Arrow => poly(
            &mut pb,
            &[(0.0, -1.0), (0.5, -0.5), (0.25, -0.5), (0.25, 1.0), (-0.25, 1.0), (-0.25, -0.5), (-0.5, -0.5)],
        ),
        Shape::Arrowhead => poly(&mut pb, &[(0.0, 0.0), (-1.0, 1.0), (-1.0, -1.0)]),
    }
    pb.finish()
}

/// SVG marker of one feature: size and offset in ground metres, offset turned by `angle`.
struct Icon<'a> {
    rel: &'a str,
    fill: Option<&'a str>,
    size: f64,
    angle: f64,
    offset: (f64, f64),
    alpha: f32,
}

fn icon(rel: &str, size: f64) -> Icon<'_> {
    Icon { rel, fill: None, size, angle: 0.0, offset: (0.0, 0.0), alpha: 1.0 }
}

impl Icon<'_> {
    fn draw(&self, cx: &Cx, pm: &mut Pixmap, svg: &SvgStampCatalog, (x, y): (f64, f64)) {
        let ms = cx.ms();
        let (s, c) = self.angle.to_radians().sin_cos();
        let (dx, dy) = (self.offset.0 * ms, self.offset.1 * ms);
        // Screen offset (y down) turned clockwise, then back to map axes.
        let (x, y) = (x + dx * c - dy * s, y - (dx * s + dy * c));
        svg.stamp_feature_marker(pm, cx.extent, self.rel, self.fill, x, y, self.size * ms, None, self.angle as f32, self.alpha);
    }
}

/// Alpha rule of parking areas, toilets, elevators, …
fn restricted(row: &Row) -> bool {
    matches!(text(row, "access").as_deref(), Some("private" | "customers" | "no"))
}

fn access_fill(value: Option<String>) -> &'static str {
    match value.as_deref() {
        Some("no" | "private") => "#ff0000",
        Some("yes") => "#90ee90",
        Some("permissive" | "destination" | "customers") => "#ffff00",
        _ => "#ffffff",
    }
}

/// Size steps of the station and elevator icons.
fn by_scale(scale: f64, near: f64, mid: f64, far: f64) -> f64 {
    if scale < 750.0 {
        near
    } else if scale < 2000.0 {
        mid
    } else {
        far
    }
}

// --------------------------------------------------------------------------- barriers

pub fn barrier_polygon(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    if cx.scale() > 12000.0 {
        return Ok(());
    }
    for (row, geom) in cx.rows(Clip::Polygon, "barrier_polygon", "barrier, height::text AS height", "TRUE", "tid")? {
        let line = height_colour(&row);
        match text(&row, "barrier").as_deref() {
            Some("hedge" | "fence;hedge" | "hedge;fence") => {
                simple_fill(pm, cx.extent, &geom, hex("#c7d6b8"), Some(Pen::new(hex("#c7d6b8"), 0.0)));
            }
            Some("planter") => {
                simple_fill(pm, cx.extent, &geom, hex("#c7d6b8"), Some(Pen::new(hex(DARK), cx.px(0.06))));
            }
            Some("wall") => {
                simple_fill(pm, cx.extent, &geom, hex("#c0c0c0"), Some(Pen::new(line, cx.px(0.1))));
            }
            _ => Pen::new(line, cx.px(0.1)).rings(pm, cx.extent, &geom),
        }
    }
    Ok(())
}

fn is_low(row: &Row) -> bool {
    text(row, "height").and_then(|h| h.trim().parse::<f64>().ok()).is_some_and(|h| h < 1.0)
}

fn height_colour(row: &Row) -> Color {
    hex(if is_low(row) { "#909090" } else { DARK })
}

pub fn barrier_way(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    if cx.scale() > 12000.0 {
        return Ok(());
    }
    let rows = cx.rows(
        Clip::Whole,
        "barrier_way",
        "barrier, height::text AS height",
        "barrier IS NOT NULL AND barrier <> 'kerb'",
        "tid",
    )?;
    let (extent, ms) = (cx.extent, cx.ms());
    for (row, geom) in &rows {
        let line = height_colour(row);
        let pen = |color: Color, width: f64| Pen::new(color, cx.px(width));
        match text(row, "barrier").as_deref().unwrap_or("") {
            "barrier_board" => {
                pen(hex(DARK), 0.35).lines(pm, extent, geom);
                pen(hex("#ffffff"), 0.2).lines(pm, extent, geom);
                let dash = vec![cx.px(0.6).max(0.01); 2];
                pen(hex("#ff0004"), 0.2).dashed(dash).lines(pm, extent, geom);
            }
            "bollard" => dots(cx, pm, geom, 1.5, 0.4, hex(DARK)),
            "palisade" => dots(cx, pm, geom, 0.2, 0.2, line),
            "chain" | "fence" | "gate" | "guard_rail" | "railing" | "wall" => {
                pen(line, 0.1).lines(pm, extent, geom);
            }
            "yes" => {
                let mut c = line;
                c.set_alpha(0.5);
                pen(c, 0.1).lines(pm, extent, geom);
            }
            "ditch" => pen(hex("#d6d8ed"), 0.6).lines(pm, extent, geom),
            "handrail" => pen(hex(DARK), 0.08).lines(pm, extent, geom),
            "hedge" => pen(hex("#a7cd9d"), 0.5).lines(pm, extent, geom),
            "fence;hedge" | "hedge;fence" => {
                pen(hex("#a7cd9d"), 0.5).lines(pm, extent, geom);
                pen(line, 0.1).lines(pm, extent, geom);
            }
            "retaining_wall" => {
                pen(line, 0.12).lines(pm, extent, geom);
                let (interval, start, size) = if is_low(row) { (0.65, 0.33, 0.4) } else { (2.0, 1.0, 0.6) };
                let mut tooth = mark(Shape::Triangle, size, BLACK, BLACK, 0.0).at(0.0, -0.12);
                tooth.fill = line;
                for (x, y, a) in along(extent, geom, interval * ms, start * ms) {
                    tooth.turned(180.0 + f64::from(a)).draw(cx, pm, (x, y));
                }
            }
            _ => {}
        }
    }
    Ok(())
}

fn dots(cx: &Cx, pm: &mut Pixmap, geom: &Geometry<f64>, interval: f64, size: f64, color: Color) {
    for (x, y, _) in along(cx.extent, geom, interval * cx.ms(), 0.0) {
        circle(pm, x, y, cx.px(size), color, None);
    }
}

pub fn barrier_node(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    use Shape::{Circle, SemiCircle};
    if cx.scale() > 3000.0 {
        return Ok(());
    }
    let rows = cx.rows(
        Clip::Whole,
        "barrier_node",
        "osm_id, barrier, foot, bicycle, direction::real AS direction",
        "TRUE",
        "tid",
    )?;
    for (row, geom) in &rows {
        let foot = access_fill(text(row, "foot"));
        let direction = num(row, "direction");
        let marks: Vec<Mark> = match text(row, "barrier").as_deref().unwrap_or("") {
            "artwork" => vec![mark(Circle, 0.6, DARK, BLACK, 0.0).alpha(0.5)],
            "bollard" => vec![mark(Circle, 0.4, DARK, BLACK, 0.0)],
            "bump_gate" | "kissing_gate" | "sliding_gate" => vec![mark(Circle, 0.75, foot, BLACK, 0.1)],
            "chain" => vec![mark(Circle, 1.5, DARK, DARK, 0.12).fill_alpha(0.0)],
            "collision_protection" => vec![mark(Circle, 0.24, GREY, GREY, 0.0)],
            "entrance" => vec![mark(Circle, 1.25, "#e6e2bc", "#a8a8a7", 0.1)],
            "flowerpot" => vec![mark(Circle, 1.0, "#c7d6b8", BLACK, 0.06)],
            "full-height_turnstile" | "turnstile" => vec![mark(Circle, 1.5, foot, DARK, 0.1)],
            "gate" => {
                let bicycle = access_fill(text(row, "bicycle"));
                // A NULL direction falls back to the static angles 180 and 0.
                let (a, b) = direction.map_or((180.0, 0.0), |d| (d.rem_euclid(180.0), d.rem_euclid(180.0) - 180.0));
                vec![
                    mark(SemiCircle, 0.75, bicycle, "#ffffff", 0.0).turned(a),
                    mark(SemiCircle, 0.75, foot, "#ffffff", 0.0).turned(b),
                    mark(Circle, 0.75, foot, BLACK, 0.1).fill_alpha(0.0),
                ]
            }
            "lift_gate" => vec![mark(SemiCircle, 1.5, foot, DARK, 0.1).turned(direction.unwrap_or(0.0))],
            "swing_gate" => vec![mark(SemiCircle, 1.5, foot, DARK, 0.1).turned(direction.unwrap_or(90.0))],
            "planter" => vec![mark(Circle, 0.75, "#c7d6b8", DARK, 0.12)],
            kind @ ("block" | "rock" | "stone") => {
                let size = if kind == "block" { 0.5 } else { 0.6 };
                let angle = rand(0, 360, row.get("osm_id")) as f64;
                raster(cx, pm, geom, "rock/rock01.png", (size, None), (0.0, 0.0), angle, 0.67);
                continue;
            }
            _ => continue,
        };
        draw_marks(cx, pm, geom, &marks);
    }
    Ok(())
}

fn draw_marks(cx: &Cx, pm: &mut Pixmap, geom: &Geometry<f64>, marks: &[Mark]) {
    for p in geometry_points(geom.clone()) {
        let at = cx.extent.map_to_px(p.x(), p.y());
        for m in marks {
            m.draw(cx, pm, at);
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn raster(
    cx: &Cx,
    pm: &mut Pixmap,
    geom: &Geometry<f64>,
    rel: &'static str,
    (width, height): (f64, Option<f64>),
    offset: (f64, f64),
    angle: f64,
    alpha: f32,
) {
    let Some(chain) = style_raster(rel) else { return };
    let offset = (cx.px(offset.0), cx.px(offset.1));
    for p in geometry_points(geom.clone()) {
        let at = cx.extent.map_to_px(p.x(), p.y());
        draw_raster(pm, &chain, at, offset, cx.px(width), height.map(|h| cx.px(h)), angle as f32, alpha);
    }
}

/// `cycle barrier`: bars across the way, by `cycle_barrier` type.
pub fn cycle_barrier(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    if cx.scale() > 6000.0 {
        return Ok(());
    }
    let rows = cx.rows(
        Clip::Whole,
        "barrier_node",
        r#"cycle_barrier, direction::real AS direction, width::real AS width, opening::real AS opening,
           overlap::real AS overlap, spacing::real AS spacing, "maxwidth:physical"::real AS maxwidth"#,
        "barrier = 'cycle_barrier'",
        "tid",
    )?;
    let pen = Pen::new(hex(BLACK), cx.px(0.12));
    for (row, geom) in &rows {
        let n = |c: &str| num(row, c);
        let dir = n("direction").unwrap_or(0.0);
        let width = n("width").unwrap_or(2.0);
        let gap = n("maxwidth").or(n("opening")).unwrap_or(1.2);
        let overlap = n("overlap").unwrap_or(0.4) / 2.0;
        let spacing = n("spacing").unwrap_or(1.2);
        let side = (width - gap) / 2.0;
        let long = width / 2.0 + overlap;
        // (angle, x, y from, y to) of each bar before turning.
        let bars: Vec<(f64, f64, f64, f64)> = match text(row, "cycle_barrier").as_deref().unwrap_or("") {
            "single" | "tilted" => {
                vec![(dir + 90.0, 0.0, gap / 2.0, gap / 2.0 + side), (dir + 90.0, 0.0, -gap / 2.0, -gap / 2.0 - side)]
            }
            "double" => vec![
                (dir + 90.0, -spacing / 2.0, -overlap, long - overlap),
                (dir + 90.0, spacing / 2.0, overlap, overlap - long),
            ],
            "triple" => vec![
                (dir - 90.0, spacing, -overlap, long - overlap),
                (dir - 90.0, 0.0, overlap, overlap - long),
                (dir + 90.0, spacing, overlap, overlap - long),
            ],
            "diagonal" => {
                let s = n("maxwidth").unwrap_or(spacing) / 2.0;
                vec![(dir + 45.0, -s, -overlap, long - overlap), (dir + 45.0, s, overlap, overlap - long)]
            }
            _ => continue,
        };
        for p in geometry_points(geom.clone()) {
            let (x, y) = cx.extent.map_to_px(p.x(), p.y());
            for (angle, bx, y0, y1) in &bars {
                let mut pb = PathBuilder::new();
                pb.move_to(cx.px(*bx), cx.px(*y0));
                pb.line_to(cx.px(*bx), cx.px(*y1));
                if let Some(path) = pb.finish() {
                    pen.stroke_t(pm, &path, Transform::from_rotate(*angle as f32).post_translate(x, y));
                }
            }
        }
    }
    Ok(())
}

// --------------------------------------------------------------------------- playground

/// `playground_way`, `playground_polygon (except sandpit)` and `playground_node`.
pub fn playground(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    let scale = cx.scale();
    if scale > 25000.0 {
        return Ok(());
    }
    let (extent, ms) = (cx.extent, cx.ms());
    for (_, geom) in cx.rows(Clip::Line, "playground_way", "", "TRUE", "tid")? {
        Pen::new(hex(WOOD.1), cx.px(0.5)).lines(pm, extent, &geom);
        Pen::new(hex(WOOD.0), cx.px(0.36)).lines(pm, extent, &geom);
    }
    let areas = cx.rows(
        Clip::Polygon,
        "playground_polygon",
        "playground",
        "playground IS DISTINCT FROM 'sandpit'",
        "ST_Area(geom) DESC, tid",
    )?;
    for (row, geom) in &areas {
        simple_fill(pm, extent, geom, hex(WOOD.0), Some(Pen::new(hex(WOOD.1), cx.px(0.12))));
        if text(row, "playground").as_deref() == Some("climbingframe") {
            for angle in [45.0, 135.0] {
                hatch_pass(pm, extent, geom.clone(), hex_a(WOOD.1, 0.2), angle, 0.24 * ms, 0.48 * ms);
            }
        }
    }
    if scale <= 3000.0 {
        for (_, geom) in cx.rows(Clip::Whole, "playground_node", "", "TRUE", "tid")? {
            draw_marks(cx, pm, &geom, &[mark(Shape::Circle, 0.6, WOOD.0, WOOD.1, 0.12)]);
        }
    }
    Ok(())
}

// --------------------------------------------------------------------------- feature_way

/// `feature_way (background)`: piers with a layer shadow (blur 1 mm).
pub fn feature_way_background(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    if cx.scale() > 25000.0 {
        return Ok(());
    }
    let rows = cx.rows(Clip::Line, "feature_way", "", "class = 'pier'", "tid")?;
    if rows.is_empty() {
        return Ok(());
    }
    let Some(mut layer) = Pixmap::new(pm.width(), pm.height()) else { return Ok(()) };
    for (_, geom) in &rows {
        Pen::new(hex("#dddddd"), cx.px(2.0)).lines(&mut layer, cx.extent, geom);
    }
    let blur_m = 96.0 / 25.4 * cx.extent.metres_per_px();
    drop_shadow(pm, cx.extent, &layer, (0, 0), soft(0.0, blur_m, BLACK, 0.2), BlendMode::Multiply);
    pm.draw_pixmap(0, 0, layer.as_ref(), &Default::default(), Transform::identity(), None);
    Ok(())
}

fn soft(offset_m: f64, blur_m: f64, color: &str, opacity: f32) -> DropShadow {
    DropShadow { offset_m, angle_deg: 45.0, blur_m, color: hex(color), opacity }
}

/// `feature_way (middleground)`.
pub fn feature_way(cx: &mut Cx, pm: &mut Pixmap) -> Result<()> {
    if cx.scale() > 25000.0 {
        return Ok(());
    }
    let rows = cx.rows(
        Clip::Whole,
        "feature_way",
        "class, subclass, direction::real AS direction",
        "class IS DISTINCT FROM 'pier'",
        "tid",
    )?;
    let (extent, ms) = (cx.extent, cx.ms());
    for (row, geom) in &rows {
        // 0.26 mm, about one pixel at every zoom.
        let mm = 0.26 * 96.0 / 25.4 * extent.metres_per_px() / ms;
        let line = |pm: &mut Pixmap, color: Color, width: f64, offset: f64| {
            Pen::new(color, cx.px(width)).lines_offset(pm, extent, geom, offset * ms);
        };
        match text(row, "class").as_deref().unwrap_or("") {
            "artwork" => line(pm, hex(GREY), 0.4, 0.0),
            "bench" => {
                let backrest = text(row, "subclass").is_some_and(|s| s.contains("backrest_yes"));
                let side = if num(row, "direction").is_some_and(|d| !(90.0..=270.0).contains(&d)) { -1.0 } else { 1.0 };
                if backrest {
                    line(pm, hex(GREY), 0.14, 0.35 * side);
                    line(pm, hex(GREY), 0.14, 0.15 * side);
                    line(pm, hex(GREY), 0.3, -0.18 * side);
                } else {
                    line(pm, hex(GREY), 0.3, 0.0);
                }
            }
            "gantry" => {
                let beam = hex_a(BLACK, 0.165);
                line(pm, hex_a(BLACK, 0.09), 1.0, 0.0);
                line(pm, beam, 0.15, 0.5);
                line(pm, beam, 0.15, -0.5);
                for (angle, start) in [(45.0, 1.25), (-45.0, 0.5)] {
                    let at = along(extent, geom, 1.5 * ms, start * ms);
                    hash_line(pm, &at, cx.px(1.0), angle, &Pen::new(beam, cx.px(0.15)));
                }
                let post = mark(Shape::Square, 0.9, GREY, GREY, 0.0).alpha(0.5);
                for (x, y, a) in along(extent, geom, 3.0, 0.0) {
                    post.turned(f64::from(a)).draw(cx, pm, (x, y));
                }
            }
            "lock_gate" => line(pm, hex(GREY), 1.4, 0.0),
            "skatepark_obstacle" => {
                line(pm, hex("#93958f"), 0.5, 0.0);
                line(pm, hex("#abaea7"), 0.36, 0.0);
            }
            "planter" => line(pm, hex("#dede32"), mm, 0.0),
            "pole" => line(pm, hex("#5d8cc8"), mm, 0.0),
            "street_lamp" => line(pm, hex("#d73aab"), mm, 0.0),
            _ => {}
        }
    }
    Ok(())
}

// --------------------------------------------------------------------------- feature_polygon

const TWO_WHEELED: &str = "'bicycle_parking', 'bicycle_rental', 'small_electric_vehicle_parking'";

/// Outline-parallel line inside the polygon: `width` wide, centred `inset` from the edge.
pub fn inset(cx: &Cx, pm: &mut Pixmap, geom: &Geometry<f64>, color: Color, width: f64, inset: f64) {
    for poly in geometry_polygons(geom.clone()) {
        let mut ring = poly.exterior().clone();
        let area2: f64 = ring.lines().map(|l| l.start.x * l.end.y - l.end.x * l.start.y).sum();
        if area2 > 0.0 {
            // Clockwise, so that the right-hand side is the inside.
            ring.0.reverse();
        }
        let line = Geometry::LineString(ring);
        Pen::new(color, cx.px(width)).lines_offset(pm, cx.extent, &line, inset * cx.ms());
    }
}

/// `feature_polygon (background)` / `(foreground)`.
pub fn feature_polygon(
    cx: &mut Cx,
    pm: &mut Pixmap,
    svg: &SvgStampCatalog,
    textures: &TextureCatalog,
    foreground: bool,
) -> Result<()> {
    let scale = cx.scale();
    if scale > 25000.0 {
        return Ok(());
    }
    let classes = if foreground {
        "'chimney', 'elevator', 'recycling', 'skatepark_obstacle', 'toilets', 'waste_disposal'".to_string()
    } else {
        format!(
            "'artwork', 'bench', 'clock', 'fountain', 'information', 'manhole', 'mast', 'mobility_hub',
             'monitoring_station', 'parklet', 'pier', 'planter', 'public_bookcase', 'shelter',
             'street_cabinet', {TWO_WHEELED}"
        )
    };
    let rows = cx.rows(
        Clip::Whole,
        "feature_polygon",
        "class, subclass, access, capacity::text AS capacity, ST_Area(geom)::float8 AS area,
         ST_X(ST_Centroid(geom))::float8 AS cx, ST_Y(ST_Centroid(geom))::float8 AS cy",
        &format!("class IN ({classes})"),
        "tid",
    )?;
    let (extent, ms) = (cx.extent, cx.ms());
    for (row, geom) in &rows {
        let sub = text(row, "subclass").unwrap_or_default();
        let centre = (num(row, "cx").unwrap_or(0.0), num(row, "cy").unwrap_or(0.0));
        let small = num(row, "area").unwrap_or(0.0) < 150.0 * ms * ms;
        let alpha = if restricted(row) { 0.5 } else { 1.0 };
        let fill = |pm: &mut Pixmap, color: Color, line: Option<(&str, f64)>, alpha: f32| {
            let mut color = color;
            color.set_alpha(color.alpha() * alpha);
            let pen = line.map(|(c, w)| Pen::new(hex_a(c, alpha), cx.px(w)));
            simple_fill(pm, extent, geom, color, pen);
        };
        let shade = |pm: &mut Pixmap, s: DropShadow| {
            polygon_shadow(pm, extent, &geometry_polygons(geom.clone()), s, BlendMode::Multiply);
        };
        // Small service buildings: the building layer already draws the body.
        let body = |pm: &mut Pixmap, color: &str, line_w: f64, alpha: f32| {
            if !sub.contains("is_building") {
                shade(pm, soft(1.0, 2.0, "#000000", 0.1 * alpha));
                fill(pm, hex(color), Some((GREY, line_w)), alpha);
            }
        };
        let badge = |pm: &mut Pixmap, rel: &str, size: f64| {
            if scale < 3000.0 {
                Icon { fill: Some(DARK), alpha, ..icon(rel, size) }.draw(cx, pm, svg, centre);
            }
        };
        match text(row, "class").as_deref().unwrap_or("") {
            "artwork" | "information" => fill(pm, hex("#dbdbdb"), None, 1.0),
            "bench" => {
                fill(pm, hex("#bababa"), None, 1.0);
                if sub.contains("backrest_yes") {
                    inset(cx, pm, geom, hex(GREY), 0.14, 0.68);
                    inset(cx, pm, geom, hex(GREY), 0.14, 0.48);
                }
                inset(cx, pm, geom, hex(GREY), 0.3, 0.15);
            }
            class @ ("bicycle_parking" | "bicycle_rental" | "small_electric_vehicle_parking") => {
                fill(pm, hex("#bfbecf"), None, if restricted(row) { 0.33 } else { 0.67 });
                if scale <= 750.0 {
                    let icon = two_wheeled_icon(row, class, &sub, alpha);
                    icon.draw(cx, pm, svg, centre);
                }
            }
            "clock" => fill(pm, hex("#63d9c6"), Some((BLACK, 0.06)), 1.0),
            "fountain" => {
                fill(pm, hex("#cac7ed"), Some(("#a396d9", 0.1)), 1.0);
                let sigma = extent.metres_to_px(4.0) * 0.5;
                fill_polygons_inner_shadow_multiply(pm, extent, &[geom.clone()], sigma, 0.7, 1.0);
                texture(pm, extent, geom, textures, TextureRule { width_m: Some(30.0), ..WATER }, None);
                if scale < 3000.0 {
                    Icon { fill: Some("#a396d9"), ..icon("amenity/fountain.svg", 3.2) }.draw(cx, pm, svg, centre);
                }
            }
            "manhole" => {
                if small {
                    // Qt diagonal cross brush: 1 px lines, 8 px apart.
                    let px = extent.metres_per_px();
                    for angle in [45.0, 135.0] {
                        hatch_pass(pm, extent, geom.clone(), hex_a("#63d9c6", 0.5), angle, px, 5.66 * px);
                    }
                }
                Pen::new(hex_a(DARK, 0.5), cx.px(0.06)).rings(pm, extent, geom);
            }
            "mast" => {
                shade(pm, soft(0.5, 2.0, "#000000", 0.1));
                fill(pm, hex_a(GREY, 0.502), Some((GREY, 0.2)), 1.0);
            }
            "mobility_hub" => {
                fill(pm, hex_a("#bfbecf", 0.67), None, 1.0);
                let jelbi = sub.contains("Jelbi");
                if jelbi {
                    inset(cx, pm, geom, hex_a("#f0d722", 0.502), 0.5, 0.25);
                }
                if scale <= 750.0 {
                    let rel = if sub == "Jelbi" { "amenity/mobility_hub_Jelbi.svg" } else { "amenity/mobility_hub.svg" };
                    icon(rel, 2.2).draw(cx, pm, svg, centre);
                }
            }
            "monitoring_station" | "street_cabinet" => {
                if small {
                    fill(pm, hex("#63d9c6"), Some((DARK, 0.06)), 1.0);
                } else {
                    Pen::new(hex(DARK), cx.px(0.06)).rings(pm, extent, geom);
                }
            }
            "parklet" => {
                fill(pm, hex(WOOD.0), None, 1.0);
                hatch_pass(pm, extent, geom.clone(), hex("#e4b389"), 135.0, 0.5 * ms, 1.2 * ms);
                inset(cx, pm, geom, hex("#e4b389"), 0.6, 0.3);
            }
            "pier" => {
                shade(pm, soft(0.0, 1.0, BLACK, 0.2));
                fill(pm, hex("#dddddd"), None, 1.0);
            }
            "planter" => fill(pm, hex("#c7d6b8"), Some((DARK, 0.06)), 1.0),
            "public_bookcase" => fill(pm, hex_a(WOOD.1, 0.502), Some((WOOD.1, 0.06 / ms)), 1.0),
            "shelter" => body(pm, "#dadada", 0.02, 1.0),
            "chimney" => {
                shade(pm, soft(0.5, 2.0, "#000000", 0.1));
                fill(pm, hex_a(DARK, 0.502), Some((DARK, 0.2)), 1.0);
            }
            "elevator" => {
                body(pm, "#cbcbcb", 0.05, alpha);
                badge(pm, "highway/elevator.svg", by_scale(scale, 1.6, 1.8, 2.0));
            }
            "toilets" => {
                body(pm, "#cbcbcb", 0.05, alpha);
                badge(pm, "amenity/toilets.svg", 1.6);
            }
            "recycling" if !small => {}
            "recycling" | "waste_disposal" => {
                body(pm, "#dadada", 0.02, alpha);
                badge(pm, "amenity/recycling.svg", 2.0);
            }
            "skatepark_obstacle" => fill(pm, hex("#abaea7"), Some(("#93958f", 0.12)), 1.0),
            _ => {}
        }
    }
    Ok(())
}

/// Bicycle, cargo bike or scooter symbol; with a capacity it moves up to leave room for the label.
fn two_wheeled_icon(row: &Row, class: &str, sub: &str, alpha: f32) -> Icon<'static> {
    let rel = match class {
        "bicycle_rental" => "amenity/bicycle_rental.svg",
        _ if sub.contains("cargo_bike") => "amenity/cargo_bike.svg",
        "small_electric_vehicle_parking" => "amenity/small_electric_vehicle.svg",
        _ => "amenity/bicycle.svg",
    };
    let up = match (text(row, "capacity"), class) {
        (None, _) => 0.0,
        _ if sub == "cargo_bike" => -0.2,
        (_, "bicycle_rental") => -0.7,
        _ => -0.4,
    };
    let size = if sub == "cargo_bike" { 2.2 } else { 1.8 };
    Icon { offset: (0.0, up), alpha, ..icon(rel, size) }
}

// --------------------------------------------------------------------------- feature_node

const NODE_COLS: &str = "osm_id, class, subclass, support, access, capacity::text AS capacity,
     direction::real AS direction, width::real AS width, length::real AS length";

/// `feature_node (middleground)`.
pub fn feature_node(cx: &mut Cx, pm: &mut Pixmap, svg: &SvgStampCatalog) -> Result<()> {
    if cx.scale() > 6000.0 {
        return Ok(());
    }
    // Four classes show from 1:6000, the others from 1:3000.
    let filter = if cx.scale() > 3000.0 {
        "class IN ('fountain', 'loading_ramp', 'shelter', 'traffic_calming')
         OR (class = 'street_lamp' AND subclass ~ 'bent_mast' AND direction IS NOT NULL)"
    } else {
        "class IS NOT NULL"
    };
    let rows = cx.rows(Clip::Whole, "feature_node", NODE_COLS, filter, "tid")?;
    for (row, geom) in &rows {
        middle_node(cx, pm, svg, row, geom);
    }
    Ok(())
}

fn middle_node(cx: &Cx, pm: &mut Pixmap, svg: &SvgStampCatalog, row: &Row, geom: &Geometry<f64>) {
    use Shape::*;
    let scale = cx.scale();
    let sub = text(row, "subclass").unwrap_or_default();
    let support = text(row, "support");
    let direction = num(row, "direction");
    let dir = direction.unwrap_or(0.0);
    // Data-defined angle `direction + off`; NULL falls back to the static 0.
    let turn = |off: f64| direction.map_or(0.0, |d| d + off);
    let marks = |pm: &mut Pixmap, list: &[Mark]| draw_marks(cx, pm, geom, list);
    let stamp = |pm: &mut Pixmap, i: Icon| {
        for p in geometry_points(geom.clone()) {
            i.draw(cx, pm, svg, (p.x(), p.y()));
        }
    };
    match text(row, "class").as_deref().unwrap_or("") {
        "advertising_column" => {
            marks(pm, &[mark(Circle, 1.6, "#d0d0c5", DARK, 0.2), mark(Circle, 1.0, "#d0d0c5", DARK, 0.12)]);
        }
        "artwork" => stamp(pm, Icon { alpha: 0.67, ..icon("tourism/artwork.svg", 1.6) }),
        "bench" => {
            let rel = if sub.contains("backrest_no") { "amenity/bench_backrest_no.svg" } else { "amenity/bench.svg" };
            stamp(pm, Icon { angle: turn(-180.0), ..icon(rel, 1.7) });
        }
        class @ ("bicycle_parking" | "bicycle_rental" | "small_electric_vehicle_parking") => {
            let (disc, alpha) = if restricted(row) { (0.33, 0.5) } else { (0.67, 1.0) };
            marks(pm, &[mark(Circle, 1.5, "#bfbecf", BLACK, 0.0).alpha(disc)]);
            if scale <= 750.0 {
                stamp(pm, two_wheeled_icon(row, class, &sub, alpha));
            }
        }
        "charging_station" => marks(pm, &[mark(Square, 0.5, "#74b0d9", DARK, 0.05).turned(dir)]),
        "chimney" => marks(pm, &[mark(Circle, 1.25, DARK, DARK, 0.12).fill_alpha(0.5)]),
        "clock" if !matches!(support.as_deref(), Some("wall" | "wall_mounted")) => {
            marks(pm, &[mark(Square, 0.6, "#63d9c6", BLACK, 0.06)]);
        }
        "drinking_water" => marks(pm, &[mark(Circle, 0.6, "#d6d8ed", DARK, 0.06)]),
        "fire_hydrant" => {
            // Red ring for hydrants above ground, "H" for the others.
            if matches!(sub.as_str(), "pillar" | "pipe" | "wall") {
                marks(pm, &[mark(Circle, 0.7, "#ff0000", "#ff0000", 0.2).fill_alpha(0.0)]);
            } else if scale <= 1500.0 {
                for p in geometry_points(geom.clone()) {
                    svg.stamp_char_at_map(pm, cx.extent, 'H', "#ff0000", p.x(), p.y(), 0.7 * cx.ms());
                }
            }
        }
        "flagpole" => {
            marks(pm, &[mark(Circle, 0.3, GREY, BLACK, 0.0)]);
            // The flag is a "~" glyph in QGIS.
            let angle = 335.0 + randf(-6.0, 6.0, row.get("osm_id"));
            for p in geometry_points(geom.clone()) {
                let (x, y) = cx.extent.map_to_px(p.x(), p.y());
                let mut pb = PathBuilder::new();
                let u = cx.px(0.25);
                pb.move_to(0.2 * u, -0.6 * u);
                pb.cubic_to(1.2 * u, -2.0 * u, 2.4 * u, 0.4 * u, 3.6 * u, -1.0 * u);
                if let Some(path) = pb.finish() {
                    let t = Transform::from_rotate(angle as f32).post_translate(x, y);
                    Pen::new(hex_a(GREY, 0.4), cx.px(0.18)).stroke_t(pm, &path, t);
                }
            }
        }
        "fountain" => {
            marks(pm, &[mark(Circle, 3.2, "#cac7ed", DARK, 0.12)]);
            if scale < 3000.0 {
                stamp(pm, Icon { fill: Some("#a396d9"), ..icon("amenity/fountain.svg", 3.2) });
            }
        }
        "grit_bin" => marks(pm, &[mark(HalfSquare, 1.0, "#e9a95f", "#8b8579", 0.2).turned(turn(90.0))]),
        "information" if sub == "guidepost" => stamp(pm, icon("tourism/guidepost.svg", 1.8)),
        "loading_ramp" => raster(cx, pm, geom, "amenity/loading_ramp.png", (2.5, None), (0.0, -0.8), dir, 1.0),
        "manhole" => stamp(pm, Icon { alpha: 0.5, ..icon("man_made/manhole.svg", 0.75) }),
        "monitoring_station" => marks(pm, &[mark(Circle, 0.3, GREY, DARK, 0.0)]),
        "picnic_table" | "table" => stamp(pm, icon("leisure/picnic_table.svg", 1.75)),
        "planter" => marks(pm, &[mark(Circle, 0.75, "#c7d6b8", DARK, 0.12)]),
        "pole" => marks(pm, &[mark(Circle, 0.5, GREY, BLACK, 0.0)]),
        "post_box" => {
            let rel = if sub == "PIN Mail" { "amenity/post_box_green.svg" } else { "amenity/post_box_yellow.svg" };
            stamp(pm, Icon { alpha: 0.5, ..icon(rel, 1.2) });
        }
        "recycling" => stamp(pm, Icon { fill: Some(GREY), ..icon("amenity/recycling.svg", 1.4) }),
        "shelter" => marks(pm, &[mark(Circle, 3.0, "#dadada", DARK, 0.12)]),
        "street_cabinet" => marks(pm, &[mark(HalfSquare, 0.8, "#63d9c6", GREY, 0.05).turned(turn(90.0))]),
        "street_lamp" => {
            let lamp = |a: f32, x: f64, y: f64| {
                [
                    mark(Circle, 0.67, "#dadada", GREY, 0.11).fill_alpha(a).at(x, y),
                    mark(Cross, 0.45, GREY, GREY, 0.11).at(x, y),
                ]
            };
            let (s, c) = (dir - 90.0).to_radians().sin_cos();
            if direction.is_some() && sub.contains("bent_mast") {
                stamp(pm, Icon { fill: Some(GREY), angle: dir - 90.0, ..icon("highway/street_lamp_bent_mast.svg", 6.0) });
                marks(pm, &lamp(0.67, c * 2.55, s * 2.55));
                marks(pm, &[mark(Circle, 0.35, GREY, BLACK, 0.0)]);
            }
            if direction.is_some() && sub.contains("wall") {
                marks(pm, &[mark(Line, 0.4, GREY, "#606060", 0.3).turned(dir)]);
                marks(pm, &lamp(1.0, c * 0.4, s * 0.4));
            }
            if direction.is_none() || !(sub.contains("bent_mast") || sub.contains("wall")) {
                marks(pm, &lamp(1.0, 0.0, 0.0));
            }
        }
        "table_tennis" => {
            let rel = match sub.as_str() {
                "net_no" => "leisure/table_tennis_net_no.svg",
                "net_yes" => "leisure/table_tennis_net_yes.svg",
                _ => "leisure/table_tennis.svg",
            };
            stamp(pm, Icon { angle: dir, ..icon(rel, 1.7) });
        }
        "telephone" => stamp(pm, icon("amenity/telephone.svg", 1.2)),
        "traffic_calming" => match sub.as_str() {
            "hump" => {
                let size = (num(row, "width").unwrap_or(3.0), Some(num(row, "length").unwrap_or(3.0)));
                raster(cx, pm, geom, "traffic_calming/hump.png", size, (0.0, 0.0), dir, 0.75);
            }
            "bump" => raster(cx, pm, geom, "traffic_calming/bump.png", (3.0, None), (0.0, 0.0), dir, 0.2),
            _ => {}
        },
        "traffic_sign" => {
            let angle = turn(180.0);
            let on_pole = matches!(support.as_deref(), None | Some("pole"));
            let pole = |size: f64, width: f64, y: f64| mark(Line, size, GREY, GREY, width).at(0.0, y).turned(angle);
            let sign = |rel, size| Icon { angle, ..icon(rel, size) };
            if sub.contains("222") {
                if on_pole {
                    marks(pm, &[pole(0.15, 0.11, 0.4)]);
                }
                let rel = if sub.contains("222-10") { "traffic_signs/DE/222-10.svg" } else { "traffic_signs/DE/222.svg" };
                stamp(pm, sign(rel, 0.9));
            }
            if sub.contains("605") {
                let rel = ["605-20", "605-11", "605-21"]
                    .into_iter()
                    .find(|n| sub.contains(n))
                    .map_or("traffic_signs/DE/605-10.svg".to_string(), |n| format!("traffic_signs/DE/{n}.svg"));
                stamp(pm, Icon { angle, ..icon(&rel, 0.4) });
            }
            if sub.contains("street_name_sign") {
                if on_pole {
                    marks(pm, &[pole(0.2, 0.16, 0.1)]);
                }
                stamp(pm, sign("traffic_signs/street_name_sign.svg", 1.4));
            }
            // A NULL subclass matches no rule (NOT NULL is NULL).
            if !sub.is_empty() && !["222", "605", "street_name_sign"].iter().any(|s| sub.contains(s)) {
                if on_pole {
                    marks(pm, &[pole(0.2, 0.16, 0.4)]);
                }
                let size = if on_pole { 0.67 } else { 0.33 };
                marks(pm, &[mark(Pentagon, size, "#ededed", GREY, 0.11).fill_alpha(0.5).turned(angle)]);
            }
        }
        "vending_machine" => {
            let box_of = |size| mark(Square, size, "#63d9c6", GREY, 0.04).turned(turn(90.0));
            if sub == "parking_tickets" {
                marks(pm, &[box_of(0.5)]);
            }
            marks(pm, &[box_of(0.3)]);
        }
        "waste_basket" => stamp(pm, Icon { fill: Some(GREY), ..icon("amenity/waste_basket.svg", 0.8) }),
        "water_well" => marks(pm, &[mark(Arrow, 1.25, GREY, BLACK, 0.0)]),
        _ => {}
    }
}

/// `feature_node (foreground)`.
pub fn feature_node_foreground(cx: &mut Cx, pm: &mut Pixmap, svg: &SvgStampCatalog) -> Result<()> {
    let scale = cx.scale();
    if scale > 6000.0 {
        return Ok(());
    }
    let filter = if scale > 3000.0 {
        "class = 'viewpoint'"
    } else {
        "class IN ('elevator', 'guard_stone', 'information', 'mast', 'memorial', 'public_bookcase', 'toilets', 'viewpoint')"
    };
    let rows = cx.rows(Clip::Whole, "feature_node", NODE_COLS, filter, "tid")?;
    for (row, geom) in &rows {
        let sub = text(row, "subclass");
        let direction = num(row, "direction");
        let alpha = if restricted(row) { 0.5 } else { 1.0 };
        let marks = |pm: &mut Pixmap, m: Mark| draw_marks(cx, pm, geom, &[m]);
        let stamp = |pm: &mut Pixmap, i: Icon| {
            for p in geometry_points(geom.clone()) {
                i.draw(cx, pm, svg, (p.x(), p.y()));
            }
        };
        match (text(row, "class").as_deref().unwrap_or(""), sub.as_deref()) {
            ("guard_stone", _) => {
                let angle = direction.map_or(0.0, |d| d - 90.0);
                marks(pm, mark(Shape::Arrowhead, 0.5, GREY, GREY, 0.1).at(0.25, 0.0).turned(angle));
            }
            ("elevator", s) if !s.is_some_and(|s| s.contains("subway") || s.contains("s-train")) => {
                let size = by_scale(scale, 1.6, 1.8, 2.0);
                stamp(pm, Icon { fill: Some(DARK), alpha, ..icon("highway/elevator.svg", size) });
            }
            ("information", Some(s)) if s != "guidepost" => {
                stamp(pm, Icon { fill: Some(DARK), ..icon("tourism/information.svg", 1.2) });
            }
            ("mast", _) => marks(pm, mark(Shape::Circle, 0.75, GREY, BLACK, 0.0)),
            ("memorial", Some("stolperstein")) => {
                let m = mark(Shape::Square, 0.3, "#c9b46a", "#ab7c2c", 0.03).fill_alpha(0.75);
                marks(pm, m.turned(direction.unwrap_or(0.0)));
            }
            ("memorial", Some(_)) => stamp(pm, icon("historic/memorial.svg", 1.2)),
            ("public_bookcase", _) => {
                marks(pm, mark(Shape::Octagon, 1.0, WOOD.1, WOOD.1, 0.06).fill_alpha(0.5));
            }
            ("toilets", _) => stamp(pm, Icon { fill: Some(DARK), alpha, ..icon("amenity/toilets.svg", 1.6) }),
            ("viewpoint", s) => {
                // Direction 0 counts as "no direction" in the style.
                let angle = direction.filter(|d| *d != 0.0).unwrap_or(90.0);
                let i = if s.is_some_and(|s| s.contains("all_directions")) {
                    icon("tourism/viewpoint_all_directions.svg", 5.2)
                } else {
                    Icon { offset: (0.0, -0.9), ..icon("tourism/viewpoint.svg", 3.0) }
                };
                stamp(pm, Icon { fill: Some(GREY), angle, ..i });
            }
            _ => {}
        }
    }
    Ok(())
}

/// `entrance`: building, parking and station entrances.
pub fn entrance(cx: &mut Cx, pm: &mut Pixmap, svg: &SvgStampCatalog) -> Result<()> {
    let scale = cx.scale();
    if scale > 3000.0 {
        return Ok(());
    }
    let rows = cx.rows(
        Clip::Whole,
        "feature_node",
        "class, subclass",
        "class = 'entrance' OR (class = 'elevator' AND subclass ~ 'subway|s-train')",
        "tid",
    )?;
    for (row, geom) in &rows {
        let sub = text(row, "subclass").unwrap_or_default();
        let elevator = text(row, "class").as_deref() == Some("elevator");
        let gap = by_scale(scale, 1.0, 1.1, 1.2);
        let up = if elevator { -gap } else { 0.0 };
        let stamp = |pm: &mut Pixmap, i: Icon| {
            for p in geometry_points(geom.clone()) {
                i.draw(cx, pm, svg, (p.x(), p.y()));
            }
        };
        let mut generic = true;
        if sub == "parking_entrance" {
            let mut m = mark(Shape::Circle, 1.1, "#20ecdb", "#230077", 0.2);
            m.line.set_alpha(0.5);
            draw_marks(cx, pm, geom, &[m.alpha(0.5)]);
            generic = false;
        }
        let stations = [
            ("subway", "public_transport/subway.svg", by_scale(scale, 1.6, 1.8, 2.0)),
            ("s-train", "public_transport/s-train.svg", by_scale(scale, 1.8, 2.0, 2.2)),
        ];
        for (name, rel, size) in stations {
            if !sub.contains(name) {
                continue;
            }
            // Two systems at one entrance stand side by side.
            let x = if sub.starts_with(&format!("{name};")) {
                -gap
            } else if sub.contains(&format!(";{name}")) {
                gap
            } else {
                0.0
            };
            stamp(pm, Icon { offset: (x, up), ..icon(rel, size) });
            generic = false;
        }
        if elevator {
            let i = icon("highway/elevator.svg", by_scale(scale, 1.6, 1.8, 2.0));
            stamp(pm, Icon { fill: Some(DARK), offset: (0.0, by_scale(scale, 0.9, 1.0, 1.1)), ..i });
        } else if generic {
            draw_marks(cx, pm, geom, &[mark(Shape::Circle, 0.6, "#dad1d1", DARK, 0.03)]);
        }
    }
    Ok(())
}
