//! QGIS semantics shared by the `full-approx` painters: OSM layer buckets, map scale,
//! `rand()` / `randf()`, sub-pixel pens, layer opacity groups and the drop-shadow effect.

use std::collections::{BTreeSet, HashMap};

use anyhow::Result;
use geo_types::{Coord, Geometry, LineString, Polygon};
use postgres::{Client, Row};
use tiny_skia::{
    BlendMode, Color, FillRule, LineCap, LineJoin, Paint, Path, PathBuilder, Pixmap, PixmapPaint,
    Stroke, StrokeDash, Transform,
};

use crate::paint::{
    clip_line_wkb_sql_fast, clip_polygon_wkb_sql_fast, decode_wkb, envelope_sql, geometry_lines,
    geometry_polygons, linestring_to_path, polygon_to_path, DropShadow,
};
use crate::profile::{StageSlot, StageTimers};
use crate::sql_cache::{query_prep, PreparedCache};
use crate::tile::{mercator_scale, parse_hex_color, RenderExtent};

/// OSM `layer` buckets of the QGIS project, bottom → top (−2 = "≤ −2", 3 = "≥ 3").
pub const BUCKETS: [i32; 6] = [-2, -1, 0, 1, 2, 3];

/// Tables with a `layer` column that the style draws once per bucket.
const BUCKETED_TABLES: &[&str] = &[
    "barrier_node", "barrier_polygon", "barrier_way", "bridge", "bridge_shade",
    "building_lines", "building_parts_dissolved_height", "building_shade", "bus_stop_polygon",
    "bus_stop_sign", "bus_stop_way", "feature_node", "feature_polygon", "feature_way",
    "highway_area", "highway_area_building_passage", "highway_oneway", "highway_steps", "landuse",
    "platform_area", "platform_edge", "platform_shade", "playground_node", "playground_polygon", "playground_way",
    "railway_node", "railway_way", "road_marking_node", "road_marking_polygon",
    "road_marking_way", "roof_lines", "roof_parts", "separation", "street_parking_point",
    "tactile_paving", "tree", "tunnel_entrance",
];
/// Tables below all buckets.
const GROUND_TABLES: &[&str] = &[
    "landscape_node", "landscape_way", "pitch", "pitch_markings", "water_body",
    "water_body_dissolved", "waterway_clipped",
];

/// Which buckets of a table have features in the current extent.
pub type Present = HashMap<String, BTreeSet<i32>>;

/// Tables of this project that exist in the database (older imports miss some).
#[derive(Clone, Debug)]
pub struct TableCache {
    tables: Vec<&'static str>,
}

impl TableCache {
    pub fn probe(client: &mut Client) -> Result<Self> {
        let rows = client.query(
            "SELECT table_name::text FROM information_schema.tables WHERE table_schema = 'public'",
            &[],
        )?;
        let names: BTreeSet<String> = rows.iter().map(|r| r.get(0)).collect();
        let tables = BUCKETED_TABLES
            .iter()
            .chain(GROUND_TABLES)
            .copied()
            .filter(|t| names.contains(*t))
            .collect();
        Ok(Self { tables })
    }

    /// One query per extent: the buckets with data for every table.
    pub fn present(
        &self,
        client: &mut Client,
        prep: &mut PreparedCache,
        extent: RenderExtent,
        timers: &mut Option<&mut StageTimers>,
    ) -> Result<Present> {
        let env = format!("ST_Expand({}, {:.1})", envelope_sql(), REACH_M * mercator_scale(extent.bounds));
        let sql = self
            .tables
            .iter()
            .map(|t| {
                format!(
                    "SELECT DISTINCT '{t}'::text AS t, GREATEST(-2, LEAST(3, COALESCE(layer, 0)))::int AS b \
                     FROM {t} WHERE geom && {env}"
                )
            })
            .collect::<Vec<_>>()
            .join(" UNION ALL ");
        let b = extent.bounds;
        let mut out = Present::new();
        for row in query_prep(client, prep, timers, &sql, &[&b.minx, &b.miny, &b.maxx, &b.maxy])? {
            out.entry(row.get("t")).or_default().insert(row.get("b"));
        }
        Ok(out)
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Clip {
    Polygon,
    Line,
    /// Unclipped: points, and geometries whose length, bbox or marker phase matters.
    Whole,
}

/// What a `full-approx` painter needs besides its target pixmap.
pub struct Cx<'a, 't> {
    pub client: &'a mut Client,
    pub prep: &'a mut PreparedCache,
    pub timers: &'a mut Option<&'t mut StageTimers>,
    pub extent: RenderExtent,
    pub z: u32,
    /// `None`: not probed, query every table.
    pub present: Option<&'a Present>,
    /// `None`: all OSM layers.
    pub bucket: Option<i32>,
}

/// Largest reach of a symbol beyond its geometry, in ground metres (tree crown with shadow).
const REACH_M: f64 = 20.0;

impl Cx<'_, '_> {
    /// `@mercator_scale`
    pub fn ms(&self) -> f64 {
        mercator_scale(self.extent.bounds)
    }

    /// `@map_scale`: nominal Web Mercator scale denominator at 96 dpi.
    pub fn scale(&self) -> f64 {
        self.extent.metres_per_px() / (0.0254 / 96.0)
    }

    /// Ground metres (`@mercator_scale * m`) → pixels.
    pub fn px(&self, ground_m: f64) -> f32 {
        self.extent.metres_to_px(ground_m * self.ms())
    }

    /// Rows with their geometry; empty without a query when the probe found no data.
    pub fn rows(
        &mut self,
        clip: Clip,
        table: &str,
        cols: &str,
        filter: &str,
        order: &str,
    ) -> Result<Vec<(Row, Geometry<f64>)>> {
        if let Some(present) = self.present {
            let Some(buckets) = present.get(table) else {
                return Ok(Vec::new());
            };
            if self.bucket.is_some_and(|b| !buckets.contains(&b)) {
                return Ok(Vec::new());
            }
        }
        let env = match clip {
            // Markers and strokes of features just outside still reach into the extent.
            Clip::Whole => format!("ST_Expand({}, {:.1})", envelope_sql(), REACH_M * self.ms()),
            _ => envelope_sql().to_string(),
        };
        let wkb = match clip {
            Clip::Polygon => clip_polygon_wkb_sql_fast("geom", self.z),
            Clip::Line => clip_line_wkb_sql_fast("geom", self.z),
            Clip::Whole => "ST_AsBinary(geom)".to_string(),
        };
        let layer = match self.bucket {
            None => String::new(),
            Some(-2) => "AND layer <= -2".to_string(),
            Some(0) => "AND (layer = 0 OR layer IS NULL)".to_string(),
            Some(3) => "AND layer >= 3".to_string(),
            Some(b) => format!("AND layer = {b}"),
        };
        let cols = if cols.is_empty() { String::new() } else { format!("{cols},") };
        let sql = format!(
            "SELECT {cols} {wkb} AS wkb FROM {table} WHERE geom && {env} AND ({filter}) {layer} ORDER BY {order}"
        );
        let b = self.extent.bounds;
        let rows = query_prep(
            self.client,
            self.prep,
            self.timers,
            &sql,
            &[&b.minx, &b.miny, &b.maxx, &b.maxy],
        )?;
        let mut out = Vec::with_capacity(rows.len());
        for row in rows {
            let wkb: Option<Vec<u8>> = row.get("wkb");
            let Some(wkb) = wkb.filter(|b| !b.is_empty()) else {
                continue;
            };
            match decode_wkb(&wkb) {
                Ok(geom) => out.push((row, geom)),
                Err(e) => eprintln!("warn: skip {table} WKB: {e:?}"),
            }
        }
        Ok(out)
    }

    pub fn paint<R>(&mut self, f: impl FnOnce() -> R) -> R {
        crate::profile::time_stage(self.timers, StageSlot::Paint, f)
    }
}

pub fn text(row: &Row, col: &str) -> Option<String> {
    row.try_get::<_, Option<String>>(col).ok().flatten()
}

pub fn num(row: &Row, col: &str) -> Option<f64> {
    if let Ok(v) = row.try_get::<_, Option<f32>>(col) {
        return v.map(f64::from);
    }
    if let Ok(v) = row.try_get::<_, Option<i32>>(col) {
        return v.map(f64::from);
    }
    row.try_get::<_, Option<f64>>(col).ok().flatten()
}

pub fn hex(h: &str) -> Color {
    parse_hex_color(h).unwrap_or(Color::BLACK)
}

pub fn hex_a(h: &str, alpha: f32) -> Color {
    let mut c = hex(h);
    c.set_alpha(alpha);
    c
}

// --------------------------------------------------------------------------- rand / randf

/// First output of `std::mt19937_64(seed & 0xFFFFFFFF)`.
fn mt19937_64_first(seed: i64) -> u64 {
    let mut mt = [0u64; 157];
    mt[0] = (seed as u64) & 0xFFFF_FFFF;
    for i in 1..157 {
        mt[i] = 6_364_136_223_846_793_005u64
            .wrapping_mul(mt[i - 1] ^ (mt[i - 1] >> 62))
            .wrapping_add(i as u64);
    }
    let x = (mt[0] & 0xFFFF_FFFF_8000_0000) | (mt[1] & 0x7FFF_FFFF);
    let mut y = mt[156] ^ (x >> 1) ^ if x & 1 == 1 { 0xB502_6F5A_A966_19E9 } else { 0 };
    y ^= (y >> 29) & 0x5555_5555_5555_5555;
    y ^= (y << 17) & 0x71D6_7FFF_EDA6_0000;
    y ^= (y << 37) & 0xFFF7_EEE0_0000_0000;
    y ^ (y >> 43)
}

/// QGIS `rand(lo, hi, seed)`.
pub fn rand(lo: i64, hi: i64, seed: i64) -> i64 {
    lo + (mt19937_64_first(seed) % ((hi - lo + 1) as u64)) as i64
}

/// QGIS `randf(lo, hi, seed)`.
pub fn randf(lo: f64, hi: f64, seed: i64) -> f64 {
    lo + (hi - lo) * (mt19937_64_first(seed) as f64 / u64::MAX as f64)
}

// --------------------------------------------------------------------------- pens and fills

pub fn solid(color: Color) -> Paint<'static> {
    let mut p = Paint::default();
    p.set_color(color);
    p.anti_alias = true;
    p
}

/// A Qt pen in pixels. Width 0 is Qt's cosmetic 1-px hairline; other sub-pixel widths are
/// drawn 1 px wide at proportional alpha (same coverage).
pub struct Pen {
    pub color: Color,
    pub width: f32,
    pub dash: Option<Vec<f32>>,
    pub cap: LineCap,
    pub join: LineJoin,
}

impl Pen {
    pub fn new(color: Color, width: f32) -> Self {
        Self { color, width, dash: None, cap: LineCap::Butt, join: LineJoin::Bevel }
    }

    pub fn dashed(mut self, dash_px: Vec<f32>) -> Self {
        self.dash = Some(dash_px);
        self
    }

    pub fn stroke(&self, pm: &mut Pixmap, path: &Path) {
        self.stroke_t(pm, path, Transform::identity());
    }

    pub fn stroke_t(&self, pm: &mut Pixmap, path: &Path, t: Transform) {
        let mut color = self.color;
        let mut width = self.width;
        if width <= 0.0 {
            width = 1.0;
        } else if width < 1.0 {
            color.set_alpha(color.alpha() * width);
            width = 1.0;
        }
        let stroke = Stroke {
            width,
            line_cap: self.cap,
            line_join: self.join,
            dash: self.dash.as_ref().and_then(|d| StrokeDash::new(d.clone(), 0.0)),
            ..Stroke::default()
        };
        pm.stroke_path(path, &solid(color), &stroke, t, None);
    }

    pub fn lines(&self, pm: &mut Pixmap, extent: RenderExtent, geom: &Geometry<f64>) {
        for l in geometry_lines(geom.clone()) {
            if let Some(path) = linestring_to_path(extent, &l) {
                self.stroke(pm, &path);
            }
        }
    }

    /// Offset in map units, positive to the right of travel (QGIS SimpleLine offset).
    pub fn lines_offset(&self, pm: &mut Pixmap, extent: RenderExtent, geom: &Geometry<f64>, offset: f64) {
        if offset.abs() < 1e-9 {
            return self.lines(pm, extent, geom);
        }
        for l in geometry_lines(geom.clone()) {
            if let Some(path) = linestring_to_path(extent, &offset_line(&l, offset)) {
                self.stroke(pm, &path);
            }
        }
    }

    pub fn rings(&self, pm: &mut Pixmap, extent: RenderExtent, geom: &Geometry<f64>) {
        for p in geometry_polygons(geom.clone()) {
            if let Some(path) = polygon_to_path(extent, &p) {
                self.stroke(pm, &path);
            }
        }
    }
}

/// QGIS SimpleFill: fill plus optional outline.
pub fn simple_fill(pm: &mut Pixmap, extent: RenderExtent, geom: &Geometry<f64>, fill: Color, outline: Option<Pen>) {
    for p in geometry_polygons(geom.clone()) {
        if let Some(path) = polygon_to_path(extent, &p) {
            pm.fill_path(&path, &solid(fill), FillRule::EvenOdd, Transform::identity(), None);
            if let Some(pen) = &outline {
                pen.stroke(pm, &path);
            }
        }
    }
}

/// Parallel line with mitred corners (positive = right of travel).
pub fn offset_line(line: &LineString<f64>, offset: f64) -> LineString<f64> {
    let mut c: Vec<Coord<f64>> = line.0.clone();
    c.dedup_by(|a, b| (a.x - b.x).hypot(a.y - b.y) < 1e-9);
    if c.len() < 2 {
        return line.clone();
    }
    let closed = c.len() > 3 && c.first() == c.last();
    let normals: Vec<(f64, f64)> = c
        .windows(2)
        .map(|w| {
            let (dx, dy) = (w[1].x - w[0].x, w[1].y - w[0].y);
            let l = dx.hypot(dy);
            (dy / l, -dx / l)
        })
        .collect();
    let last = normals.len() - 1;
    LineString(
        (0..c.len())
            .map(|i| {
                let a = if i > 0 { normals[i - 1] } else if closed { normals[last] } else { normals[0] };
                let b = if i <= last { normals[i] } else if closed { normals[0] } else { normals[last] };
                let (mx, my) = (a.0 + b.0, a.1 + b.1);
                // |m|² / 2 = 1 + cos θ; limit the mitre at sharp corners.
                let k = offset * 2.0 / (mx * mx + my * my).max(1.0);
                Coord { x: c[i].x + mx * k, y: c[i].y + my * k }
            })
            .collect(),
    )
}

/// QGIS interval placement along each line: `(x px, y px, bearing of travel)` with the angle
/// in screen degrees clockwise from +x. `interval` and `start` in map units.
pub fn along(extent: RenderExtent, geom: &Geometry<f64>, interval: f64, start: f64) -> Vec<(f32, f32, f32)> {
    let mut out = Vec::new();
    if !(interval > 0.0) {
        return out;
    }
    for line in geometry_lines(geom.clone()) {
        let mut next = start;
        let mut done = 0.0;
        for w in line.0.windows(2) {
            let (dx, dy) = (w[1].x - w[0].x, w[1].y - w[0].y);
            let len = dx.hypot(dy);
            if len < 1e-9 {
                continue;
            }
            while next <= done + len {
                let t = (next - done) / len;
                let (x, y) = extent.map_to_px(w[0].x + dx * t, w[0].y + dy * t);
                out.push((x, y, (-dy).atan2(dx).to_degrees() as f32));
                next += interval;
            }
            done += len;
        }
    }
    out
}

/// HashLine: strokes of `length_px` across the line (`hash_angle` 0 = perpendicular).
pub fn hash_line(pm: &mut Pixmap, at: &[(f32, f32, f32)], length_px: f32, hash_angle: f32, pen: &Pen) {
    let mut pb = PathBuilder::new();
    pb.move_to(0.0, -length_px / 2.0);
    pb.line_to(0.0, length_px / 2.0);
    let Some(path) = pb.finish() else { return };
    for (x, y, a) in at {
        pen.stroke_t(pm, &path, Transform::from_rotate(a + hash_angle).post_translate(*x, *y));
    }
}

/// `cross2` marker: an X of the given size.
pub fn cross2(pm: &mut Pixmap, x: f32, y: f32, angle: f32, size_px: f32, pen: &Pen) {
    let h = size_px / 2.0;
    let mut pb = PathBuilder::new();
    pb.move_to(-h, -h);
    pb.line_to(h, h);
    pb.move_to(-h, h);
    pb.line_to(h, -h);
    if let Some(path) = pb.finish() {
        pen.stroke_t(pm, &path, Transform::from_rotate(angle).post_translate(x, y));
    }
}

pub fn circle(pm: &mut Pixmap, x: f32, y: f32, diameter_px: f32, fill: Color, outline: Option<&Pen>) {
    let Some(path) = PathBuilder::from_circle(x, y, diameter_px / 2.0) else { return };
    pm.fill_path(&path, &solid(fill), FillRule::Winding, Transform::identity(), None);
    if let Some(pen) = outline {
        pen.stroke(pm, &path);
    }
}

/// Draw a layer on its own canvas and composite it at `opacity` (QGIS layer opacity).
pub fn with_opacity(pm: &mut Pixmap, opacity: f32, draw: impl FnOnce(&mut Pixmap)) {
    let Some(mut layer) = Pixmap::new(pm.width(), pm.height()) else { return };
    draw(&mut layer);
    let paint = PixmapPaint { opacity, ..PixmapPaint::default() };
    pm.draw_pixmap(0, 0, layer.as_ref(), &paint, Transform::identity(), None);
}

// --------------------------------------------------------------------------- drop shadow

/// `QgsImageOperation::stackBlur` / `gaussianBlur` on one channel.
pub fn qgis_blur(a: &mut [u8], w: usize, h: usize, radius: u32) {
    const TAB: [i32; 17] = [14, 10, 8, 6, 5, 5, 4, 3, 3, 3, 3, 2, 2, 2, 2, 2, 2];
    if radius == 0 || w == 0 || h == 0 {
        return;
    }
    if radius > 16 {
        return gaussian(a, w, h, radius as usize);
    }
    stack_blur(a, w, h, TAB[radius as usize - 1]);
}

/// The four one-pole passes of `QgsImageOperation::stackBlur`, each keeping `16 - k` sixteenths.
pub fn stack_blur(a: &mut [u8], w: usize, h: usize, k: i32) {
    if w == 0 || h == 0 {
        return;
    }
    let mut pass = |starts: &mut dyn Iterator<Item = usize>, step: isize, n: usize| {
        for s in starts {
            let mut acc = i32::from(a[s]) << 4;
            let mut i = s as isize;
            for _ in 1..n {
                i += step;
                let p = &mut a[i as usize];
                acc += ((i32::from(*p) << 4) - acc) * k / 16;
                *p = (acc >> 4) as u8;
            }
        }
    };
    let wi = w as isize;
    pass(&mut (0..w), wi, h);
    pass(&mut (0..h).map(|y| y * w), 1, w);
    pass(&mut (0..w).map(|x| (h - 1) * w + x), -wi, h);
    pass(&mut (0..h).map(|y| y * w + w - 1), -1, w);
}

fn gaussian(a: &mut [u8], w: usize, h: usize, radius: usize) {
    let sigma = radius as f32 / 3.0;
    let mut kernel: Vec<f32> = (0..=2 * radius)
        .map(|i| (-(i as f32 - radius as f32).powi(2) / (2.0 * sigma * sigma)).exp())
        .collect();
    let sum: f32 = kernel.iter().sum();
    kernel.iter_mut().for_each(|k| *k /= sum);
    let run = |src: &[f32], dst: &mut [f32], n: usize, at: &dyn Fn(usize) -> usize| {
        for i in 0..n {
            let mut v = 0.0;
            for (j, k) in kernel.iter().enumerate() {
                let p = (i + j).saturating_sub(radius).min(n - 1);
                v += src[at(p)] * k;
            }
            dst[at(i)] = v;
        }
    };
    let src: Vec<f32> = a.iter().map(|v| f32::from(*v)).collect();
    let mut tmp = src.clone();
    for y in 0..h {
        run(&src, &mut tmp, w, &|x| y * w + x);
    }
    let mut out = tmp.clone();
    for x in 0..w {
        run(&tmp, &mut out, h, &|y| y * w + x);
    }
    for (d, v) in a.iter_mut().zip(out) {
        *d = v.round().clamp(0.0, 255.0) as u8;
    }
}

/// Shadow of everything drawn in `source`: alpha → blur → tint → offset, onto `pm`.
pub fn drop_shadow(pm: &mut Pixmap, extent: RenderExtent, source: &Pixmap, at: (i32, i32), shadow: DropShadow, blend: BlendMode) {
    let (w, h) = (source.width() as usize, source.height() as usize);
    let mut a: Vec<u8> = source.data().chunks_exact(4).map(|p| p[3]).collect();
    qgis_blur(&mut a, w, h, extent.metres_to_px(shadow.blur_m).round().max(0.0) as u32);
    let Some(mut img) = Pixmap::new(source.width(), source.height()) else { return };
    let c = shadow.color;
    for (px, a) in img.data_mut().chunks_exact_mut(4).zip(&a) {
        let a = f32::from(*a) * shadow.opacity;
        px[0] = (c.red() * a).round() as u8;
        px[1] = (c.green() * a).round() as u8;
        px[2] = (c.blue() * a).round() as u8;
        px[3] = a.round() as u8;
    }
    let (dx, dy) = shadow.offset_px(extent);
    let paint = PixmapPaint { blend_mode: blend, ..PixmapPaint::default() };
    pm.draw_pixmap(
        at.0 + dx.round() as i32,
        at.1 + dy.round() as i32,
        img.as_ref(),
        &paint,
        Transform::identity(),
        None,
    );
}

/// Shadow of one polygon, on a canvas just large enough for it.
pub fn polygon_shadow(pm: &mut Pixmap, extent: RenderExtent, polys: &[Polygon<f64>], shadow: DropShadow, blend: BlendMode) {
    let mut pb = PathBuilder::new();
    for p in polys {
        if let Some(path) = polygon_to_path(extent, p) {
            pb.push_path(&path);
        }
    }
    let Some(path) = pb.finish() else { return };
    let b = path.bounds();
    let pad = extent.metres_to_px(shadow.blur_m) * 3.0 + 2.0;
    // Only the part that can reach the buffer.
    let x0 = (b.left() - pad).max(-pad).floor() as i32;
    let y0 = (b.top() - pad).max(-pad).floor() as i32;
    let x1 = (b.right() + pad).min(pm.width() as f32 + pad).ceil() as i32;
    let y1 = (b.bottom() + pad).min(pm.height() as f32 + pad).ceil() as i32;
    if x1 <= x0 || y1 <= y0 {
        return;
    }
    let Some(mut src) = Pixmap::new((x1 - x0) as u32, (y1 - y0) as u32) else { return };
    let t = Transform::from_translate(-x0 as f32, -y0 as f32);
    src.fill_path(&path, &solid(Color::BLACK), FillRule::EvenOdd, t, None);
    drop_shadow(pm, extent, &src, (x0, y0), shadow, blend);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mt19937_64_matches_reference() {
        // std::mt19937_64 with the default seed 5489: first output 14514284786278117030.
        assert_eq!(mt19937_64_first(5489), 14_514_284_786_278_117_030);
    }

    #[test]
    fn rand_stays_in_range() {
        for seed in -50..50 {
            assert!((-20..=20).contains(&rand(-20, 20, seed)));
            assert!((5.0..=9.0).contains(&randf(5.0, 9.0, seed)));
        }
    }

    #[test]
    fn offset_line_goes_right_of_travel() {
        let l = LineString(vec![Coord { x: 0.0, y: 0.0 }, Coord { x: 10.0, y: 0.0 }, Coord { x: 10.0, y: 10.0 }]);
        let o = offset_line(&l, 1.0);
        assert!((o.0[0].y + 1.0).abs() < 1e-9);
        assert!((o.0[1].x - 11.0).abs() < 1e-9 && (o.0[1].y + 1.0).abs() < 1e-9);
    }
}
