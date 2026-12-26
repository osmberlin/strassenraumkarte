//! Approximate fill/stroke colours for the `full-approx` paint stack.
//!
//! Flat SimpleFill / SimpleLine base colours; RasterFill overlays via `textures` + `paint`.
//! SVG, labels, and full QGIS effect stacks remain deferred.

use tiny_skia::Color;

use crate::tile::parse_hex_color;

fn hex(h: &str) -> Color {
    parse_hex_color(h).expect("static palette hex")
}

/// QGIS `landuse` category → fill; `None` for classes without a category (`commercial`,
/// `industrial`, `construction`, …). `scrub` has its own layers.
pub fn fill_for_landuse(class: &str) -> Option<Color> {
    Some(hex(match class {
        "allotments" | "cemetery" | "park" => "#dfefce",
        "bare_ground" | "brownfield" | "farmland" | "ground" => "#d8dacf",
        "bare_rock" | "rock" => "#cecece",
        "basin" | "salt_pond" => "#e6e6e6",
        "bbq" | "biergarten" | "dog_park" | "flowerbed" | "grass" | "greenery"
        | "recreation_ground" | "tree_pit" | "village_green" => "#d4e3c4",
        "beach" | "dune" | "sand" => "#e3e6c0",
        "blockfield" => "#dbdbdb",
        "car_rental" | "fire_station" | "fuel" => "#e8e8e8",
        "college" | "community_centre" | "kindergarten" | "school" | "social_facility" => "#ede6e0",
        "fitness_station" | "miniature_golf" | "playground" | "traffic_park" => "#dce6cb",
        "forest" | "scrub" | "shrub" | "shrubbery" | "trees" | "wood" => "#c4d8af",
        "garden" => "#cddcbb",
        "glacier" => "#e5e3ed",
        "grassland" | "greenhouse_horticulture" | "heath" | "meadow" | "orchard"
        | "plant_nursery" | "vineyard" => "#cedcbf",
        "gravel" | "landfill" | "quarry" | "railway" | "scree" | "shingle" => "#dddddd",
        "mud" => "#dfcfbb",
        "parking" => "#dbdde1",
        "reef" | "swimming_pool" => "#cac7ed",
        "schoolyard" => "#e1e3bd",
        "shoal" => {
            let mut c = hex("#e3e6c0");
            c.set_alpha(0.502);
            return Some(c);
        }
        "tundra" => "#a8c399",
        "woodchips" => "#e0e4d2",
        _ => return None,
    }))
}

pub fn fill_pitch() -> Color {
    hex("#d1d7c6")
}

/// QGIS `pitch` fill CASE on `surface:colour` / `surface` / `sport`.
pub fn fill_for_pitch(
    surface_colour: Option<&str>,
    surface: Option<&str>,
    sport: Option<&str>,
) -> Color {
    let colour = surface_colour.unwrap_or("").to_ascii_lowercase();
    if colour.contains("red") {
        return hex("#dbc1b9");
    }
    if colour.contains("green") {
        return hex("#b5daa9");
    }
    if colour.contains("blue") {
        return hex("#c3c1d7");
    }
    if colour.contains("gray") || colour.contains("grey") {
        return hex("#c6c9c1");
    }
    if colour.contains("yellow") {
        return hex("#e3e6c0");
    }
    let surface = surface.unwrap_or("");
    match surface {
        "asphalt" | "compacted" | "concrete" | "fine_gravel" | "gravel" | "paved"
        | "paving_stones" | "pebblestone" => return hex("#c6c9c1"),
        _ => {}
    }
    if surface.contains("grass") {
        return hex("#b5daa9");
    }
    if surface.contains("sand") {
        return hex("#e3e6c0");
    }
    if sport == Some("table_tennis") {
        return hex("#c6c9c1");
    }
    fill_pitch()
}

/// Map `pitch_markings.sport` (+ hoops / dist_long) → SVG stem in `style/textures/pitches/`.
pub fn pitch_marking_svg_stem(sport: Option<&str>, hoops: Option<&str>, dist_long: Option<f32>) -> Option<&'static str> {
    let sport = sport.unwrap_or("");
    if sport.contains("multi") {
        return Some("multi");
    }
    if sport.contains("soccer") {
        return if dist_long.unwrap_or(0.0) > 50.0 {
            Some("soccer")
        } else {
            Some("soccer_small")
        };
    }
    if sport.contains("basketball") || sport.contains("streetball") {
        return if hoops == Some("2") {
            Some("basketball_2")
        } else {
            Some("basketball_1")
        };
    }
    if sport.contains("tennis") && !sport.contains("table_tennis") {
        return Some("tennis");
    }
    if sport.contains("volleyball") {
        return Some("volleyball");
    }
    if sport.contains("badminton") {
        return Some("badminton");
    }
    if sport.contains("handball") {
        return Some("handball");
    }
    if sport.contains("field_hockey") {
        return Some("field_hockey");
    }
    if sport.contains("rugby_league") {
        return Some("rugby_league");
    }
    if sport.contains("rugby_union") {
        return Some("rugby_union");
    }
    if sport.contains("chess") {
        return Some("chess");
    }
    None
}

pub fn fill_sandpit() -> Color {
    hex("#e3e6c0")
}

pub fn fill_building() -> Color {
    hex("#f4e7e5")
}

/// Road marking line colour (CSS names from PostGIS).
pub fn road_marking_colour(name: Option<&str>) -> Color {
    css_colour(name).unwrap_or(Color::WHITE)
}

/// CSS colour names as Qt knows them (the ones in use), or `#rrggbb`.
fn css_colour(name: Option<&str>) -> Option<Color> {
    let n = name?.trim().to_ascii_lowercase();
    Some(hex(match n.as_str() {
        "black" => "#000000",
        "blue" => "#0000ff",
        "green" => "#008000",
        "grey" | "gray" => "#808080",
        "orange" => "#ffa500",
        "red" => "#ff0000",
        "white" => "#ffffff",
        "yellow" => "#ffff00",
        _ => return parse_hex_color(&n).ok(),
    }))
}

/// `road_marking_polygon` surface colours: CSS names, except for the cycleway green.
pub fn surface_colour(name: Option<&str>) -> Option<Color> {
    match name {
        Some("green") => Some(hex("#00c503")),
        _ => css_colour(name),
    }
}

pub fn fill_tree_trunk() -> Color {
    hex("#8d8a63")
}

/// Surface columns of the `highway_area` colour tables; the last entry is the ELSE colour.
type SurfaceColours = [&'static str; 10];

const ROAD: SurfaceColours = [
    "#d0d0d0", "#a8be96", "#d6c692", "#bea476", "#c4b8a4", "#b7c4ae", "#cdb89a", "#c5c8cc", "#bebeb8", "#a8a8a7",
];
const ROAD_CALMED: SurfaceColours = [
    "#dddddd", "#c1cfb5", "#ded4b3", "#cfbea1", "#d3cbbe", "#cbd3c5", "#d9cbb8", "#d4d5d8", "#cfcfcb", "#c1c1c1",
];
const SERVICE: SurfaceColours = [
    "#e0e0e0", "#c6d3bc", "#e0d7ba", "#d3c4aa", "#d6cfc4", "#cfd6ca", "#dbcfbf", "#d7d8db", "#d3d3cf", "#c6c6c6",
];
const CYCLEWAY: SurfaceColours = [
    "#e3e3e3", "#c6d4c9", "#dcd8c7", "#d0c8ba", "#d3d2d0", "#cdd7d5", "#d8d2cb", "#d4d9e3", "#d0d4da", "#c6cad1",
];
/// Rule `footway`: sidewalks, links and crossings.
const FOOTWAY_LINK: SurfaceColours = [
    "#f3f3ec", "#e6e9dd", "#edebdc", "#e9e6d8", "#eae9df", "#e8eae0", "#ece9dd", "#eaebe4", "#e9e9e2", "#e6e6df",
];
/// Rule `sidewalk`: all other footways and paths.
const FOOTWAY: SurfaceColours = [
    "#efefe8", "#dfe5d4", "#eae7d3", "#e5decc", "#e6e3d7", "#e3e6da", "#e8e3d5", "#e6e7e1", "#e5e5dc", "#dfdfd8",
];

fn by_surface(table: &SurfaceColours, surface: Option<&str>) -> Color {
    let i = match surface.unwrap_or("") {
        "compacted" | "gravel" | "fine_gravel" | "pebblestone" => 0,
        "grass" => 1,
        "sand" => 2,
        "woodchips" => 3,
        "ground" | "dirt" | "earth" | "unpaved" => 4,
        "grass_paver" => 5,
        "wood" => 6,
        "metal" => 7,
        "stone" => 8,
        _ => 9,
    };
    hex(table[i])
}

/// QGIS `highway_area colour` (and `building_passage`): group rule by `area:highway`, colour by
/// `surface`. A feature can match both footway rules; the later one ends on top.
pub fn fill_for_area_highway(
    area: Option<&str>,
    class: Option<&str>,
    role: Option<&str>,
    surface: Option<&str>,
) -> Option<Color> {
    let table = match area? {
        "motorway" | "trunk" | "motorway_link" | "trunk_link" | "primary" | "primary_link"
        | "secondary" | "secondary_link" | "tertiary" | "tertiary_link" | "residential"
        | "unclassified" | "road" | "bus_guideway" | "bus_bay" | "turning_circle"
        | "turning_loop" | "parking" => &ROAD,
        "living_street" | "pedestrian" => &ROAD_CALMED,
        "service" | "busway" | "escape" | "raceway" | "shoulder" | "track" => &SERVICE,
        "cycleway" => &CYCLEWAY,
        "footway" | "path" | "steps" => {
            let link = matches!(class, Some("sidewalk" | "link" | "crossing"));
            if link && role == Some("crossing") {
                &FOOTWAY_LINK
            } else {
                &FOOTWAY
            }
        }
        "bridleway" | "corridor" | "via_ferrata" => &FOOTWAY,
        _ => return None,
    };
    Some(by_surface(table, surface))
}

/// Colour of the soft edge around unpaved tracks and paths (`highway_area lineburst`).
pub fn fill_for_soft_edge(surface: Option<&str>) -> Color {
    by_surface(&SERVICE, surface)
}

/// How QGIS evaluates a RasterFill `angle` data-defined property.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TextureAngle {
    /// Fixed 0° (or `rand(0, 360)` in the project: not reproducible per feature, drawn unrotated).
    Zero,
    /// Fixed angle in degrees.
    Fixed(i32),
    /// `"direction"` attribute; NULL falls back to the RasterFill default (0°).
    Direction,
    /// `"direction" + 45` (paving stones); NULL falls back to 0°.
    DirectionPlus45,
}

/// One QGIS RasterFill overlay as evaluated for a feature. Values transcribed from
/// `style/strassenraumkarte.qgz` (`highway_area`, `landuse`, `landuse surface`, `pitch surface`).
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct TextureRule {
    /// Key into [`crate::textures::TextureCatalog`] (`style/textures/**/*.png`).
    pub id: &'static str,
    /// Symbol `alpha` from the project XML.
    pub alpha: f32,
    /// Ground metres per texture repeat (`MapUnit × @mercator_scale`); `None` → native texture pixels.
    pub width_m: Option<f64>,
    /// `width_m` is in Web Mercator map units (no `@mercator_scale`).
    pub map_units: bool,
    pub angle: TextureAngle,
    /// Multiply composite (`landuse surface` / `pitch surface`, layer blend 6); else Normal.
    pub multiply: bool,
}

impl TextureRule {
    /// Pattern rotation in degrees for a feature's `direction` attribute.
    pub fn angle_deg(self, direction: Option<f64>) -> f64 {
        match self.angle {
            TextureAngle::Zero => 0.0,
            TextureAngle::Fixed(a) => f64::from(a),
            TextureAngle::Direction => direction.unwrap_or(0.0),
            TextureAngle::DirectionPlus45 => direction.map(|d| d + 45.0).unwrap_or(0.0),
        }
    }
}

/// `highway_area texture` overlays (Normal blend, rotated by `direction`).
pub fn highway_surface_rule(surface: &str, sett_length_m: Option<f64>) -> Option<TextureRule> {
    let (id, alpha, width_m, map_units) = match surface {
        "asphalt" => ("asphalt", 0.04, Some(5.0), false),
        "paved" => ("asphalt", 0.03, Some(6.0), false),
        "sett" | "cobblestone" | "unhewn_cobblestone" => {
            let near = |v: f64| sett_length_m.is_some_and(|l| (l - v).abs() < 1e-4);
            let w = if near(0.05) { 6.0 } else if near(0.1) { 8.5 } else { 11.0 };
            ("sett", 0.08, Some(w), false)
        }
        "paving_stones" | "brick" => ("paving_stones", 0.10, Some(2.0), false),
        "concrete" | "concrete:lanes" | "concrete:plates" | "stone" => ("concrete", 0.18, Some(3.0), false),
        "woodchips" => ("woodchips", 0.12, Some(8.0), false),
        "compacted" | "fine_gravel" => ("gravel", 0.12, Some(8.0), true),
        "gravel" | "pebblestone" => ("gravel", 0.12, Some(16.0), true),
        "grass" => ("grass", 0.10, None, false),
        "sand" => ("sand", 0.10, None, false),
        "ground" | "dirt" | "earth" | "unpaved" => ("sand", 0.08, None, false),
        "grass_paver" => ("concrete", 0.12, None, false),
        _ => return None,
    };
    Some(TextureRule { id, alpha, width_m, map_units, angle: TextureAngle::Direction, multiply: false })
}

/// `platform texture`: the highway table with a stronger asphalt.
pub fn platform_surface_rule(surface: &str) -> Option<TextureRule> {
    let mut rule = highway_surface_rule(surface, None)?;
    rule.angle = TextureAngle::Zero;
    if surface == "asphalt" {
        (rule.alpha, rule.width_m) = (0.06, Some(6.0));
    }
    Some(rule)
}

/// `landuse surface` (layer blend Multiply). `pitch surface` shares this table.
pub fn landuse_surface_rule(surface: &str) -> Option<TextureRule> {
    let (id, alpha, width_m, angle) = match surface {
        "artificial_turf" | "asphalt" | "rubber" | "rubbercrumb" | "tartan" => {
            ("asphalt", 0.06, Some(6.0), TextureAngle::Zero)
        }
        "clay" | "compacted" | "dirt" | "earth" | "fine_gravel" | "ground" | "gravel" | "sand" => {
            ("sand", 0.08, None, TextureAngle::Zero)
        }
        "concrete" | "concrete:plates" => ("concrete", 0.15, Some(3.0), TextureAngle::Zero),
        "grass" => ("grass", 0.06, None, TextureAngle::Zero),
        "paving_stones" => (
            "paving_stones",
            0.07,
            Some(4.5),
            TextureAngle::DirectionPlus45,
        ),
        "sett" => ("sett", 0.12, Some(11.0), TextureAngle::Zero),
        "woodchips" => ("woodchips", 0.10, Some(8.0), TextureAngle::Zero),
        _ => return None,
    };
    Some(TextureRule {
        id,
        alpha,
        width_m,
        map_units: false,
        angle,
        multiply: true,
    })
}

/// `pitch surface` uses the same surface table as `landuse surface`.
pub fn pitch_surface_rule(surface: &str) -> Option<TextureRule> {
    landuse_surface_rule(surface)
}

const fn class_overlay(id: &'static str, alpha: f32, width_m: Option<f64>) -> TextureRule {
    TextureRule {
        id,
        alpha,
        width_m,
        map_units: false,
        angle: TextureAngle::Zero,
        multiply: false,
    }
}

const CLASS_GRASS_006: TextureRule = class_overlay("grass", 0.06, None);
const CLASS_GRASS_009: TextureRule = class_overlay("grass", 0.09, None);
const CLASS_GRAVEL_008: TextureRule = class_overlay("gravel", 0.08, None);
const CLASS_GRAVEL_008_W65: TextureRule = class_overlay("gravel", 0.08, Some(65.0));
const CLASS_SAND_008: TextureRule = class_overlay("sand", 0.08, None);
const CLASS_WOODCHIPS_010: TextureRule = class_overlay("woodchips", 0.10, Some(8.0));
const CLASS_GARDEN_080: TextureRule = class_overlay("garden", 0.80, Some(20.0));
const CLASS_FLOWERBED_025: TextureRule = class_overlay("flowerbed", 0.25, Some(10.0));
const CLASS_WATER_020: TextureRule = class_overlay("water", 0.20, Some(30.0));
const CLASS_WETLAND_015: TextureRule = class_overlay("wetland", 0.15, Some(30.0));

/// `landuse` class RasterFill overlays (Normal blend), drawn above the class SimpleFill.
pub fn landuse_class_rules(class: &str) -> &'static [TextureRule] {
    match class {
        "allotments" | "bbq" | "biergarten" | "cemetery" | "dog_park" | "grass"
        | "greenery" | "park" | "recreation_ground" | "tree_pit" | "village_green" => {
            &[CLASS_GRASS_006]
        }
        "garden" => &[CLASS_GARDEN_080],
        "flowerbed" => &[CLASS_GRASS_006, CLASS_FLOWERBED_025],
        "forest" | "grassland" | "heath" | "meadow" | "orchard" | "plant_nursery" | "scrub"
        | "shrub" | "shrubbery" | "trees" | "tundra" | "vineyard" | "wood" => &[CLASS_GRASS_009],
        "bare_rock" | "gravel" | "landfill" | "quarry" | "railway" | "rock" | "scree" => &[CLASS_GRAVEL_008],
        "blockfield" | "shingle" => &[CLASS_GRAVEL_008_W65],
        "basin" | "beach" | "dune" | "sand" | "salt_pond" => &[CLASS_SAND_008],
        "woodchips" => &[CLASS_WOODCHIPS_010],
        "glacier" | "mud" | "shoal" | "swimming_pool" => &[CLASS_WATER_020],
        "reef" => &[CLASS_WATER_020, CLASS_WETLAND_015],
        _ => &[],
    }
}
