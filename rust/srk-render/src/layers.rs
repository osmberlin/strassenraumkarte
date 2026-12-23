//! Layer paint passes for `highway_area` isolate and `full-approx`.

use anyhow::{Context, Result};
use postgres::Client;
use tiny_skia::Pixmap;

use crate::pitch_markings::PitchMarkingCatalog;
use crate::profile::{StageSlot, StageTimers};
use crate::qgis::{Cx, TableCache, BUCKETS};
use crate::sql_cache::PreparedCache;
use crate::svg_stamps::SvgStampCatalog;
use crate::textures::TextureCatalog;
use crate::tile::{crop_tile, parse_hex_color, MetaTile, RenderExtent, DEFAULT_BACKGROUND};
use crate::tree_markers::TreeMarkerCatalog;
use crate::{full_features, full_ground, full_street, full_top};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LayerPreset {
    HighwayArea,
    FullApprox,
    /// Design research: landscape-architecture plan.
    La,
    /// Design research: fantasy-book ink map.
    Ink,
    /// Design research: bold-line print.
    Bold,
    /// Design research: roof shapes preview (roof_mass / roof_facet / roof_shape_line).
    Roofs,
}

impl LayerPreset {
    pub fn parse(layers: &[String]) -> Result<Self> {
        let names: Vec<String> = layers
            .iter()
            .map(|s| s.trim().to_ascii_lowercase())
            .filter(|s| !s.is_empty())
            .collect();
        if names.len() == 1 && names[0] == "highway_area" {
            return Ok(Self::HighwayArea);
        }
        if names.len() == 1 && (names[0] == "full-approx" || names[0] == "full_approx") {
            return Ok(Self::FullApprox);
        }
        if names.len() == 1 && names[0] == "la" {
            return Ok(Self::La);
        }
        if names.len() == 1 && names[0] == "ink" {
            return Ok(Self::Ink);
        }
        if names.len() == 1 && names[0] == "bold" {
            return Ok(Self::Bold);
        }
        if names.len() == 1 && names[0] == "roofs" {
            return Ok(Self::Roofs);
        }
        anyhow::bail!(
            "supported --layers: highway_area | full-approx | la | ink | bold | roofs (got {:?})",
            layers
        )
    }
}

fn empty_pixmap(extent: RenderExtent) -> Result<Pixmap> {
    let bg = parse_hex_color(DEFAULT_BACKGROUND)?;
    let mut pixmap = Pixmap::new(extent.width_px, extent.height_px).context("pixmap alloc")?;
    pixmap.fill(bg);
    Ok(pixmap)
}

/// Write a tile image. Extension selects codec: `.png` (lossless harness),
/// `.webp` / `.jpg` / `.jpeg` (lossy at `quality`, live farm formats).
pub fn save_tile(
    pixmap: &Pixmap,
    out_path: &std::path::Path,
    quality: f32,
    timers: &mut Option<&mut StageTimers>,
) -> Result<()> {
    if let Some(parent) = out_path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let ext = out_path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    crate::profile::time_stage(timers, StageSlot::Encode, || {
        match ext.as_str() {
            "png" => {
                pixmap.save_png(out_path)?;
            }
            "webp" => {
                let w = pixmap.width();
                let h = pixmap.height();
                let encoder = webp::Encoder::from_rgba(pixmap.data(), w, h);
                let mut config = webp::WebPConfig::new()
                    .map_err(|()| anyhow::anyhow!("WebPConfig::new failed"))?;
                config.quality = quality.clamp(0.0, 100.0);
                // method 0–6: 1 = fast farm encode (libwebp default is 4).
                config.method = 1;
                let memory = encoder
                    .encode_advanced(&config)
                    .map_err(|e| anyhow::anyhow!("webp encode_advanced: {e:?}"))?;
                std::fs::write(out_path, memory.as_ref())
                    .with_context(|| format!("write webp {}", out_path.display()))?;
            }
            "jpg" | "jpeg" => {
                let w = pixmap.width();
                let h = pixmap.height();
                let rgba = pixmap.data();
                let mut rgb = Vec::with_capacity((w * h * 3) as usize);
                for px in rgba.chunks_exact(4) {
                    rgb.push(px[0]);
                    rgb.push(px[1]);
                    rgb.push(px[2]);
                }
                let img = image::RgbImage::from_raw(w, h, rgb)
                    .context("build rgb image for jpeg")?;
                let q = quality.clamp(1.0, 100.0) as u8;
                let mut file = std::fs::File::create(out_path)
                    .with_context(|| format!("create jpeg {}", out_path.display()))?;
                let mut encoder =
                    image::codecs::jpeg::JpegEncoder::new_with_quality(&mut file, q);
                encoder
                    .encode(img.as_raw(), w, h, image::ExtendedColorType::Rgb8)
                    .with_context(|| format!("encode jpeg {}", out_path.display()))?;
            }
            other => {
                anyhow::bail!("unsupported tile extension .{other} (use png, webp, or jpg)")
            }
        }
        Ok::<(), anyhow::Error>(())
    })?;
    Ok(())
}

fn write_meta_cores(
    mt: &MetaTile,
    pixmap: &Pixmap,
    out_dir: &std::path::Path,
    format_ext: &str,
    quality: f32,
    timers: &mut Option<&mut StageTimers>,
) -> Result<usize> {
    let mut written = 0usize;
    for y in mt.y0..=mt.y1 {
        for x in mt.x0..=mt.x1 {
            let core = crop_tile(pixmap, mt.rx0, mt.ry0, x, y);
            let path = out_dir.join(format!("{}/{}/{}.{}", mt.z, x, y, format_ext));
            save_tile(&core, &path, quality, timers)?;
            written += 1;
        }
    }
    Ok(written)
}

/// Design-research presets (`la`, `ink`, `bold`): own paint stacks in `style_la` / `style_ink`.
pub fn render_style(
    client: &mut Client,
    prep_cache: &mut PreparedCache,
    mt: MetaTile,
    out_dir: &std::path::Path,
    format_ext: &str,
    quiet: bool,
    preset: LayerPreset,
    webp_quality: f32,
    timers: &mut Option<&mut StageTimers>,
) -> Result<usize> {
    let extent = RenderExtent::for_metatile(&mt);
    let pixmap = match preset {
        LayerPreset::La => crate::style_la::render(client, prep_cache, extent, mt.z)?,
        LayerPreset::Roofs => crate::roof_shapes::render(client, prep_cache, extent, mt.z)?,
        LayerPreset::Bold => crate::style_bold::render(client, prep_cache, extent, mt.z)?,
        _ => crate::style_ink::render(client, prep_cache, extent, mt.z)?,
    };
    let written = write_meta_cores(&mt, &pixmap, out_dir, format_ext, webp_quality, timers)?;
    if !quiet {
        eprintln!("rendered metatile z{} cores {}x{}-{}x{} → {} tiles ({:?})", mt.z, mt.x0, mt.y0, mt.x1, mt.y1, written, preset);
    }
    Ok(written)
}

/// Isolate: `highway_area` class fills only.
pub fn render_highway_area(
    client: &mut Client,
    prep_cache: &mut PreparedCache,
    mt: MetaTile,
    out_dir: &std::path::Path,
    format_ext: &str,
    quiet: bool,
    textures: &TextureCatalog,
    webp_quality: f32,
    timers: &mut Option<&mut StageTimers>,
) -> Result<usize> {
    let extent = RenderExtent::for_metatile(&mt);
    let mut pixmap = empty_pixmap(extent)?;
    let mut cx = Cx { client, prep: prep_cache, timers: &mut *timers, extent, z: mt.z, present: None, bucket: None };
    let painted = full_street::highway_area(&mut cx, &mut pixmap, textures)?;
    let written = write_meta_cores(&mt, &pixmap, out_dir, format_ext, webp_quality, timers)?;
    if !quiet {
        eprintln!(
            "rendered metatile z{} cores {}x{}-{}x{} → {} tiles (highway_area parts≈{painted})",
            mt.z,
            mt.x0,
            mt.y0,
            mt.x1,
            mt.y1,
            written,
        );
    }
    Ok(written)
}

/// Port of `style/strassenraumkarte.qgz`: ground layers, then the street, furniture, tree and
/// building layers once per OSM `layer` bucket, then labels. Order as in the QGIS layer tree.
///
/// Not ported: `dog park` (paw pattern at 7 % opacity), `water body (depth effect)`, the
/// capacity / ref / diameter labels below 1:750.
#[allow(clippy::too_many_arguments)]
pub fn render_full_approx(
    client: &mut Client,
    prep_cache: &mut PreparedCache,
    mt: MetaTile,
    out_dir: &std::path::Path,
    format_ext: &str,
    quiet: bool,
    cache: &TableCache,
    textures: &TextureCatalog,
    trees: &TreeMarkerCatalog,
    pitch_markings: &PitchMarkingCatalog,
    svg: &SvgStampCatalog,
    webp_quality: f32,
    timers: &mut Option<&mut StageTimers>,
) -> Result<usize> {
    let extent = RenderExtent::for_metatile(&mt);
    let mut pixmap = empty_pixmap(extent)?;
    let pm = &mut pixmap;
    let present = cache.present(client, prep_cache, extent, timers)?;
    let mut cx = Cx {
        client,
        prep: prep_cache,
        timers: &mut *timers,
        extent,
        z: mt.z,
        present: Some(&present),
        bucket: None,
    };
    let cx = &mut cx;

    full_ground::landuse(cx, pm, textures)?;
    full_ground::pitch(cx, pm, textures)?;
    full_ground::pitch_markings(cx, pm, pitch_markings)?;
    full_ground::sandpit(cx, pm, textures)?;
    full_ground::water(cx, pm, textures)?;
    full_ground::landscape_way(cx, pm)?;
    full_ground::landscape_node(cx, pm)?;

    for bucket in BUCKETS {
        cx.bucket = Some(bucket);
        full_street::bridge(cx, pm)?;
        full_street::highway_area(cx, pm, textures)?;
        full_street::steps(cx, pm)?;
        full_street::tactile_paving(cx, pm)?;
        full_street::highway_oneway(cx, pm)?;
        full_street::road_marking_polygon(cx, pm)?;
        full_street::kerb(cx, pm)?;
        full_street::road_marking_node(cx, pm, svg)?;
        full_street::road_marking_way(cx, pm)?;
        full_street::separation(cx, pm)?;
        full_street::railway(cx, pm)?;
        full_street::platform(cx, pm, textures)?;
        full_street::street_parking(cx, pm, svg)?;
        full_street::tunnel_entrance(cx, pm)?;
        full_features::feature_polygon(cx, pm, svg, textures, false)?;
        full_features::feature_way_background(cx, pm)?;
        full_street::bus_stop_platform(cx, pm)?;
        full_features::barrier_polygon(cx, pm)?;
        full_features::barrier_way(cx, pm)?;
        full_features::playground(cx, pm)?;
        full_features::feature_way(cx, pm)?;
        full_features::feature_node(cx, pm, svg)?;
        full_features::barrier_node(cx, pm)?;
        full_features::cycle_barrier(cx, pm)?;
        full_street::construction(cx, pm)?;
        full_top::tree_crown(cx, pm, trees)?;
        full_top::trunk(cx, pm)?;
        full_top::building_shade(cx, pm)?;
        full_top::building(cx, pm)?;
        full_top::roof_parts(cx, pm)?;
        full_street::building_passage(cx, pm)?;
        full_top::building_lines(cx, pm)?;
        full_features::feature_polygon(cx, pm, svg, textures, true)?;
        full_features::feature_node_foreground(cx, pm, svg)?;
        full_street::bus_stop_sign(cx, pm, svg)?;
        full_features::entrance(cx, pm, svg)?;
    }

    crate::labels_full::paint(cx.client, cx.prep, pm, extent, mt.z, cx.timers)?;

    let written = write_meta_cores(&mt, &pixmap, out_dir, format_ext, webp_quality, timers)?;
    if !quiet {
        eprintln!(
            "rendered metatile z{} cores {}x{}-{}x{} → {written} tiles (full-approx)",
            mt.z, mt.x0, mt.y0, mt.x1, mt.y1,
        );
    }
    Ok(written)
}
