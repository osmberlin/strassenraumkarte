//! Geometry decode + tiny-skia paint helpers.

use anyhow::Result;
use geo_types::{Coord, Geometry, LineString, MultiLineString, MultiPoint, MultiPolygon, Point, Polygon};
use tiny_skia::{
    BlendMode, Color, FillRule, FilterQuality, Paint, PathBuilder, Pattern, Pixmap,
    SpreadMode, Stroke, Transform,
};
use wkb::WKBReadExt;

use crate::textures::Texture;
use crate::tile::{mercator_scale, RenderExtent};

/// Cheap QGIS-like exterior drop shadow (SE offset + box blur).
#[derive(Clone, Copy, Debug)]
pub struct DropShadow {
    /// Offset distance in map metres.
    pub offset_m: f64,
    /// QGIS offset angle in degrees (135 → SE with their convention).
    pub angle_deg: f64,
    /// Blur radius in map metres (approx stack/box blur).
    pub blur_m: f64,
    /// Shadow tint (RGB); alpha multiplied by `opacity`.
    pub color: Color,
    pub opacity: f32,
}

impl DropShadow {
    /// `building_parts_dissolved_height`
    pub fn building() -> Self {
        Self {
            offset_m: 1.0,
            angle_deg: 40.0,
            blur_m: 2.0,
            color: Color::from_rgba8(0x23, 0x23, 0x23, 255),
            opacity: 0.22,
        }
    }

    /// `building_shade`, including its layer opacity of 0.67.
    pub fn building_shade() -> Self {
        Self {
            offset_m: 0.0,
            angle_deg: 40.0,
            blur_m: 1.5,
            color: Color::BLACK,
            opacity: 0.15 * 0.67,
        }
    }

    /// `street parking (> z17)` layer effect: blur 0.8 m, offset 0.5 m @ 40°,
    /// colour #232323, opacity 0.5. Only drawn at scale < 1:2000.
    pub fn parked_car() -> Self {
        let mut color = Color::from_rgba8(0x23, 0x23, 0x23, 255);
        color.set_alpha(1.0);
        Self {
            offset_m: 0.5,
            angle_deg: 40.0,
            blur_m: 0.8,
            color,
            opacity: 0.5,
        }
    }

    /// QGIS: `(-dist*cos(angle+π/2), -dist*sin(angle+π/2))` in painter space (y down).
    pub fn offset_px(&self, extent: RenderExtent) -> (f32, f32) {
        let dist = extent.metres_to_px(self.offset_m);
        let angle = (self.angle_deg.to_radians() + std::f64::consts::FRAC_PI_2) as f32;
        let dx = -dist * angle.cos();
        let dy = -dist * angle.sin();
        (dx, dy)
    }
}

pub fn map_to_px(extent: RenderExtent, c: Coord<f64>) -> (f32, f32) {
    extent.map_to_px(c.x, c.y)
}

fn ring_to_path(pb: &mut PathBuilder, extent: RenderExtent, ring: &LineString<f64>, close: bool) {
    let mut coords = ring.coords();
    if let Some(first) = coords.next() {
        let (x, y) = map_to_px(extent, *first);
        pb.move_to(x, y);
        for c in coords {
            let (x, y) = map_to_px(extent, *c);
            pb.line_to(x, y);
        }
        if close {
            pb.close();
        }
    }
}

pub fn polygon_to_path(extent: RenderExtent, poly: &Polygon<f64>) -> Option<tiny_skia::Path> {
    let mut pb = PathBuilder::new();
    ring_to_path(&mut pb, extent, poly.exterior(), true);
    for hole in poly.interiors() {
        ring_to_path(&mut pb, extent, hole, true);
    }
    pb.finish()
}

pub fn linestring_to_path(extent: RenderExtent, line: &LineString<f64>) -> Option<tiny_skia::Path> {
    let mut pb = PathBuilder::new();
    ring_to_path(&mut pb, extent, line, false);
    pb.finish()
}

pub fn geometry_polygons(geom: Geometry<f64>) -> Vec<Polygon<f64>> {
    match geom {
        Geometry::Polygon(p) => vec![p],
        Geometry::MultiPolygon(MultiPolygon(ps)) => ps,
        Geometry::GeometryCollection(gc) => gc.0.into_iter().flat_map(geometry_polygons).collect(),
        _ => Vec::new(),
    }
}

pub fn geometry_lines(geom: Geometry<f64>) -> Vec<LineString<f64>> {
    match geom {
        Geometry::LineString(l) => vec![l],
        Geometry::MultiLineString(MultiLineString(ls)) => ls,
        Geometry::GeometryCollection(gc) => gc.0.into_iter().flat_map(geometry_lines).collect(),
        _ => Vec::new(),
    }
}

pub fn geometry_points(geom: Geometry<f64>) -> Vec<Point<f64>> {
    match geom {
        Geometry::Point(p) => vec![p],
        Geometry::MultiPoint(MultiPoint(ps)) => ps,
        Geometry::GeometryCollection(gc) => gc.0.into_iter().flat_map(geometry_points).collect(),
        _ => Vec::new(),
    }
}

pub fn decode_wkb(bytes: &[u8]) -> Result<Geometry<f64>> {
    // `POLYGON EMPTY` / `MULTI* EMPTY` (byte order + type + zero count): a clip of a
    // feature whose bbox, but not its area, touches the tile. The wkb reader rejects it.
    if bytes.len() == 9 && bytes[5..9] == [0, 0, 0, 0] {
        return Ok(Geometry::GeometryCollection(geo_types::GeometryCollection(Vec::new())));
    }
    let mut cursor = std::io::Cursor::new(bytes);
    cursor
        .read_wkb()
        .map_err(|e| anyhow::anyhow!("WKB decode failed: {e:?}"))
}

pub fn fill_polygons(pixmap: &mut Pixmap, extent: RenderExtent, geom: Geometry<f64>, color: Color) {
    let mut paint = Paint::default();
    paint.set_color(color);
    paint.anti_alias = true;
    for poly in geometry_polygons(geom) {
        let Some(path) = polygon_to_path(extent, &poly) else {
            continue;
        };
        pixmap.fill_path(
            &path,
            &paint,
            FillRule::EvenOdd,
            Transform::identity(),
            None,
        );
    }
}

/// Envelope SQL fragment params $1..$4 (minx,miny,maxx,maxy).
pub fn envelope_sql() -> &'static str {
    "ST_MakeEnvelope($1::float8, $2::float8, $3::float8, $4::float8, 3857)"
}

/// Polygon clip → WKB. Always `ST_MakeValid` (skipping it at z≥18 caused WKB EOF decode errors).
/// Speed comes from lighter WHERE (`geom && env` only) in callers, not from dropping MakeValid.
pub fn clip_polygon_wkb_sql_fast(geom_col: &str, _z: u32) -> String {
    let env = envelope_sql();
    format!(
        r#"ST_AsBinary(
            ST_CollectionExtract(
              ST_MakeValid(
                ST_ClipByBox2D({geom_col}, {env})
              ),
              3
            )
          )"#
    )
}

/// LinePatternFill: parallel lines, `angle_deg` counter-clockwise, sizes in map units.
pub fn hatch_pass(
    pixmap: &mut Pixmap,
    extent: RenderExtent,
    geom: Geometry<f64>,
    color: Color,
    angle_deg: f64,
    line_width_m: f64,
    spacing_m: f64,
) {
    let width_px = extent.metres_to_px(line_width_m).max(0.5);
    let mut paint = Paint::default();
    paint.set_color(color);
    paint.anti_alias = true;
    let stroke = Stroke { width: width_px, ..Stroke::default() };
    let angle_rad = angle_deg.to_radians();
    let dir_x = angle_rad.cos();
    let dir_y = angle_rad.sin();
    let perp_x = -dir_y;
    let perp_y = dir_x;
    for poly in geometry_polygons(geom) {
        let (min_x, min_y, max_x, max_y) = polygon_bbox(&poly);
        let diagonal = ((max_x - min_x).powi(2) + (max_y - min_y).powi(2)).sqrt().max(spacing_m);
        let mid_x = (min_x + max_x) * 0.5;
        let mid_y = (min_y + max_y) * 0.5;
        let half_len = diagonal * 0.75;
        let num_lines = (diagonal / spacing_m).ceil() as i32 + 2;
        for i in -num_lines / 2..=num_lines / 2 {
            let offset = f64::from(i) * spacing_m;
            let origin_x = mid_x + perp_x * offset;
            let origin_y = mid_y + perp_y * offset;
            let ax = origin_x - dir_x * half_len;
            let ay = origin_y - dir_y * half_len;
            let bx = origin_x + dir_x * half_len;
            let by = origin_y + dir_y * half_len;
            for (p0, p1) in clip_segment_to_polygon(ax, ay, bx, by, &poly) {
                let mut pb = PathBuilder::new();
                let (x0, y0) = map_to_px(extent, p0);
                let (x1, y1) = map_to_px(extent, p1);
                pb.move_to(x0, y0);
                pb.line_to(x1, y1);
                if let Some(path) = pb.finish() {
                    pixmap.stroke_path(&path, &paint, &stroke, Transform::identity(), None);
                }
            }
        }
    }
}

fn polygon_bbox(poly: &Polygon<f64>) -> (f64, f64, f64, f64) {
    let mut min_x = f64::INFINITY;
    let mut min_y = f64::INFINITY;
    let mut max_x = f64::NEG_INFINITY;
    let mut max_y = f64::NEG_INFINITY;
    for c in poly.exterior().coords() {
        min_x = min_x.min(c.x);
        min_y = min_y.min(c.y);
        max_x = max_x.max(c.x);
        max_y = max_y.max(c.y);
    }
    (min_x, min_y, max_x, max_y)
}

pub(crate) fn clip_segment_to_polygon(ax: f64, ay: f64, bx: f64, by: f64, poly: &Polygon<f64>) -> Vec<(Coord<f64>, Coord<f64>)> {
    let mut ts = vec![0.0, 1.0];
    collect_edge_hits(ax, ay, bx, by, poly.exterior(), &mut ts);
    for hole in poly.interiors() {
        collect_edge_hits(ax, ay, bx, by, hole, &mut ts);
    }
    ts.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    ts.dedup_by(|a, b| (*a - *b).abs() < 1e-9);
    let dx = bx - ax;
    let dy = by - ay;
    let mut out = Vec::new();
    for w in ts.windows(2) {
        let (t0, t1) = (w[0], w[1]);
        if t1 - t0 < 1e-9 { continue; }
        let mx = ax + dx * (t0 + t1) * 0.5;
        let my = ay + dy * (t0 + t1) * 0.5;
        if point_in_polygon(mx, my, poly) {
            out.push((Coord { x: ax + dx * t0, y: ay + dy * t0 }, Coord { x: ax + dx * t1, y: ay + dy * t1 }));
        }
    }
    out
}

fn collect_edge_hits(ax: f64, ay: f64, bx: f64, by: f64, ring: &LineString<f64>, ts: &mut Vec<f64>) {
    for w in ring.0.windows(2) {
        if let Some(t) = segment_intersection_t(ax, ay, bx, by, w[0].x, w[0].y, w[1].x, w[1].y) {
            ts.push(t);
        }
    }
}

fn segment_intersection_t(ax: f64, ay: f64, bx: f64, by: f64, cx: f64, cy: f64, dx: f64, dy: f64) -> Option<f64> {
    let (r_x, r_y) = (bx - ax, by - ay);
    let (s_x, s_y) = (dx - cx, dy - cy);
    let denom = r_x * s_y - r_y * s_x;
    if denom.abs() < 1e-12 { return None; }
    let t = ((cx - ax) * s_y - (cy - ay) * s_x) / denom;
    let u = ((cx - ax) * r_y - (cy - ay) * r_x) / denom;
    if (0.0..=1.0).contains(&t) && (0.0..=1.0).contains(&u) { Some(t) } else { None }
}

fn point_in_polygon(x: f64, y: f64, poly: &Polygon<f64>) -> bool {
    if !point_in_ring(x, y, poly.exterior()) { return false; }
    for hole in poly.interiors() {
        if point_in_ring(x, y, hole) { return false; }
    }
    true
}

fn point_in_ring(x: f64, y: f64, ring: &LineString<f64>) -> bool {
    let coords = &ring.0;
    if coords.len() < 3 { return false; }
    let mut inside = false;
    let mut j = coords.len() - 1;
    for i in 0..coords.len() {
        let (xi, yi, xj, yj) = (coords[i].x, coords[i].y, coords[j].x, coords[j].y);
        if (yi > y) != (yj > y) && x < (xj - xi) * (y - yi) / (yj - yi + f64::EPSILON) + xi {
            inside = !inside;
        }
        j = i;
    }
    inside
}

pub fn clip_line_wkb_sql_fast(geom_col: &str, _z: u32) -> String {
    let env = envelope_sql();
    format!(
        r#"ST_AsBinary(
            ST_CollectionExtract(
              ST_MakeValid(
                ST_ClipByBox2D({geom_col}, {env})
              ),
              2
            )
          )"#
    )
}

/// One QGIS RasterFill as evaluated for a feature (see `palette::TextureRule`).
#[derive(Clone, Copy, Debug)]
pub struct RasterFillParams {
    pub alpha: f32,
    /// Ground metres per repeat (`MapUnit × @mercator_scale`); `None` → native texture pixels.
    pub width_m: Option<f64>,
    /// `width_m` is in map units already (no `@mercator_scale`).
    pub map_units: bool,
    /// Pattern rotation in degrees (QGIS `angle`).
    pub angle_deg: f64,
    /// Multiply composite; `false` → Normal (source-over).
    pub multiply: bool,
}

/// RasterFill over `geom`: map-anchored (QGIS coordinate mode *Feature*), i.e. the pattern
/// origin is the Web Mercator origin, rotated by `angle_deg` about it. Texture width follows
/// the QGIS data-defined `width` (ground metres × `@mercator_scale`).
///
/// Anti-aliasing is off for the texture pass: the base fill already anti-aliases the edge.
pub fn fill_polygons_raster_fill(
    pixmap: &mut Pixmap,
    extent: RenderExtent,
    geom: Geometry<f64>,
    texture: &Texture,
    params: RasterFillParams,
) {
    if params.alpha <= 0.0 {
        return;
    }
    // QGIS scales the image to whole pixels first, then rotates the tiling.
    let width_px = params.width_m.map(|wm| {
        let k = if params.map_units { 1.0 } else { mercator_scale(extent.bounds) };
        f64::from(extent.metres_to_px(wm * k)).floor().max(1.0)
    });
    let native = f64::from(texture.pixmap.width());
    let image = texture.scaled_to(width_px.unwrap_or(native).min(native) as u32);
    let (pw, ph) = (f64::from(image.width()), f64::from(image.height()));
    let k = width_px.map_or(1.0, |w| w / pw);
    let (s, c) = params.angle_deg.to_radians().sin_cos();
    // Texel (u, v) → device: X = O.x + m00·u + m01·v, Y = O.y + m10·u + m11·v.
    let (m00, m01, m10, m11) = (k * c, -k * s, k * s, k * c);
    let det = m00 * m11 - m01 * m10;
    // Device position of the world origin, in f64 (z20 coordinates overflow f32 precision).
    let mpp = extent.metres_per_px();
    let ox = -extent.bounds.minx / mpp;
    let oy = extent.bounds.maxy / mpp;
    // Pattern is periodic: shift the origin by whole texture periods before narrowing to f32.
    let tu = (m11 * ox - m01 * oy) / det;
    let tv = (-m10 * ox + m00 * oy) / det;
    let nu = (tu / pw).round() * pw;
    let nv = (tv / ph).round() * ph;
    let (tu, tv) = (tu - nu, tv - nv);
    let x0 = (m00 * tu + m01 * tv) as f32;
    let y0 = (m10 * tu + m11 * tv) as f32;

    let transform = Transform::from_row(m00 as f32, m10 as f32, m01 as f32, m11 as f32, x0, y0);
    let shader = Pattern::new(
        image.as_ref().as_ref(),
        SpreadMode::Repeat,
        FilterQuality::Bilinear,
        params.alpha,
        transform,
    );
    let mut paint = Paint::default();
    paint.shader = shader;
    paint.anti_alias = false;
    paint.blend_mode = if params.multiply {
        BlendMode::Multiply
    } else {
        BlendMode::SourceOver
    };
    for poly in geometry_polygons(geom) {
        let Some(path) = polygon_to_path(extent, &poly) else {
            continue;
        };
        pixmap.fill_path(&path, &paint, FillRule::EvenOdd, Transform::identity(), None);
    }
}

/// QGIS layer-level innerShadow with zero offset (kerb / edge shading): over the union of
/// `geoms`, multiplies the existing pixels by `1 - opacity * S * (1 - shade)` where
/// `S = A * (1 - blur(A))` and `A` is polygon coverage. `sigma_px` is the Gaussian blur.
pub fn fill_polygons_inner_shadow_multiply(
    pixmap: &mut Pixmap,
    extent: RenderExtent,
    geoms: &[Geometry<f64>],
    sigma_px: f32,
    shade: f32,
    opacity: f32,
) {
    if geoms.is_empty() || opacity <= 0.0 {
        return;
    }
    let w = pixmap.width() as usize;
    let h = pixmap.height() as usize;
    let Some(mut mask) = Pixmap::new(w as u32, h as u32) else {
        return;
    };
    let mut mask_paint = Paint::default();
    mask_paint.set_color(Color::from_rgba8(255, 255, 255, 255));
    mask_paint.anti_alias = true;
    for geom in geoms {
        for poly in geometry_polygons(geom.clone()) {
            let Some(path) = polygon_to_path(extent, &poly) else {
                continue;
            };
            mask.fill_path(&path, &mask_paint, FillRule::EvenOdd, Transform::identity(), None);
        }
    }
    let coverage: Vec<f32> = mask
        .data()
        .chunks_exact(4)
        .map(|px| f32::from(px[3]) / 255.0)
        .collect();
    let blurred = gaussian_blur_f32(&coverage, w, h, sigma_px);
    let k = opacity * (1.0 - shade);
    let data = pixmap.data_mut();
    for (i, (a, b)) in coverage.iter().zip(blurred.iter()).enumerate() {
        let s = a * (1.0 - b);
        if s <= 1e-4 {
            continue;
        }
        let f = 1.0 - k * s;
        let o = i * 4;
        for ch in 0..3 {
            data[o + ch] = (f32::from(data[o + ch]) * f).round().clamp(0.0, 255.0) as u8;
        }
    }
}

/// Separable Gaussian over a `w × h` float buffer (zero outside the buffer).
fn gaussian_blur_f32(src: &[f32], w: usize, h: usize, sigma: f32) -> Vec<f32> {
    if sigma < 0.05 {
        return src.to_vec();
    }
    let r = (sigma * 3.0).ceil() as i32;
    let mut kernel: Vec<f32> = (-r..=r)
        .map(|i| (-((i * i) as f32) / (2.0 * sigma * sigma)).exp())
        .collect();
    let sum: f32 = kernel.iter().sum();
    for kv in &mut kernel {
        *kv /= sum;
    }
    let mut tmp = vec![0f32; w * h];
    for y in 0..h {
        for x in 0..w {
            let mut acc = 0f32;
            for (j, kv) in kernel.iter().enumerate() {
                let xx = x as i32 + j as i32 - r;
                if xx >= 0 && (xx as usize) < w {
                    acc += kv * src[y * w + xx as usize];
                }
            }
            tmp[y * w + x] = acc;
        }
    }
    let mut out = vec![0f32; w * h];
    for y in 0..h {
        for x in 0..w {
            let mut acc = 0f32;
            for (j, kv) in kernel.iter().enumerate() {
                let yy = y as i32 + j as i32 - r;
                if yy >= 0 && (yy as usize) < h {
                    acc += kv * tmp[yy as usize * w + x];
                }
            }
            out[y * w + x] = acc;
        }
    }
    out
}

pub fn clip_point_wkb_sql(geom_col: &str) -> String {
    let env = envelope_sql();
    // Points: keep those inside the envelope (ClipByBox2D works for points too).
    format!(
        r#"ST_AsBinary(
            ST_CollectionExtract(
              ST_ClipByBox2D({geom_col}, {env}),
              1
            )
          )"#
    )
}
