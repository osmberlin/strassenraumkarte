-- params.sql — Central psql variables for the data preparation pipeline.
-- Include at the start of each script:
--   \i 'processing/sql/params/params.sql'
-- Paths are relative to the data/ working directory (see data_preparation.sh).
--
-- Distance / width values below are ground metres (true distance on Earth).
-- Under EPSG:3857, geometric operations must convert them via metres()
-- (see processing/sql/helper/metres.sql and crs_scale.sql). Attribute
-- comparisons stay in ground metres; line_offset applies metres() internally.
--
-- Structure (matches data_preparation.sh where applicable):
--   1) Lanes
--   2) Road markings
--   3) Highway areas
--   4) One-way lines
--   5) Trees / forests
--   6) Buildings
--   7) Railway
--   8) Bridges
--   9) Platforms
--  10) Bus stops


-- =============================================================================
-- 1) LANES
-- =============================================================================

-- Lane geometry (width, offset, count, markings) is computed at osm2pgsql
-- import in lanes.lua, not in SQL.
--
-- Default widths (m):
--   lane_width_default                     3    -- motorized vehicle lanes; also highway=service with service=* except alley
--   lane_width_default_motorway            3.5  -- motorway / motorway_link (incl. construction=*)
--   lane_width_default_bothways            5    -- unmarked two-way road, single shared lane (incl. highway=service without service=* or service=alley)
--   cycleway_width_default                 1.5
--   cycleway_width_default_two_way         2
--   path_width_default                     2
--   crossing_width_default_footway         5    -- marked crossings only (unmarked: path_width_default); same numeric as SQL crossing_default_width
--   crossing_width_default_footway_zebra   4    -- same as SQL crossing_default_width_zebra
--   crossing_width_default_cycleway        1.5
--   parking_width_parallel_default         2
--   parking_width_diagonal_default         4.5
--   parking_width_perpendicular_default    5
--   width:effective redistribution floor   2    -- min m per default vehicle/bus lane
--
-- Default lane counts when lanes=* is untagged:
--   primary/secondary + oneway     2 forward
--   primary/secondary + two-way    2 forward + 2 backward
--   other oneway                   1
--   unmarked two-way               1 both_ways (shared)
--   marked two-way                 1 forward + 1 backward

-- lanes_spread_y_junctions.sql
-- max heading difference (deg) trunk→branch; both branches must pass (0/360 wrap via cos)
\set lanes_spread_y_max_angle_deg 60

-- lanes_connectivity.sql

\set lanes_connectivity_max_dist 5.0
-- max distance (m) for endpoint proximity when lane counts differ
\set lanes_connectivity_close_threshold 1.5
-- max width difference (m) between connected lane candidates
\set lanes_connectivity_max_width_diff 0.5
-- dual_carriageway ↔ shared carriageway of the same street: lane widths
-- often jump at the split (one wide dual lane vs. two narrower two-way
-- lanes), so width/distance filters are relaxed
\set lanes_connectivity_max_dist_dual_single 12.0


-- =============================================================================
-- 2) ROAD MARKINGS
-- =============================================================================

-- OSM-imported road_marking=* (osm_import.lua process_road_marking), if untagged:
--   stroke    dashed  (lane_divider, crossing_edge) / solid (other line markings)
--   width     0.5 stop_line; 0.15 motorway/motorway_link Schmalstrich;
--             0.12 other lane_divider / edge_line / crossing_edge
--   colour    yellow if temporary, else white (not for traffic_sign / crossing)

-- (de) Schmalstrich — default for motorized vehicle lanes
\set narrow_stroke_width 0.12
-- (de) Breitstrich — bus; bicycle toward traffic; center_running/crossing both sides
\set wide_stroke_width 0.25
-- Autobahn (motorway / motorway_link, incl. construction=*)
\set narrow_stroke_width_motorway 0.15
\set wide_stroke_width_motorway 0.3

\set road_marking_default_colour   'white'
\set road_marking_temporary_colour 'yellow'

\set road_markings_dissolve_snap_tolerance 0.5

\set dasharray_bicycle           '1;1'
\set dasharray_bicycle_crossing  '0.5;0.25'
\set dasharray_bus              '5;1'
\set dasharray_parking          '1;1'
\set dasharray_stop_line        '0.5;0.25'
\set dasharray_edge_line        '1;1'
\set dasharray_crossing_edge    '0.5;0.25'
\set dasharray_motorway         '6;6'
\set dasharray_default          '3;3'


-- road_marking_stop_lines.sql

\set stop_line_colour           'white'
\set stop_line_colour_temporary 'yellow'
\set stop_line_stroke           'solid'
\set stop_line_width            0.5


-- road_marking_lanes_prepare.sql

\set crossing_road_trim_ref_tolerance 0.5
\set crossing_road_trim_min_length 0.5


-- road_marking_lane_divider.sql

-- DISABLED: dashed→solid at stop lines (does not match real-world practice)
-- \set lane_divider_stop_solid_max_length 10
\set junction_bicycle_dashed_whole_line_frac 0.67
\set junction_bicycle_dashed_min_fragment_length 0.3
\set junction_bicycle_motorized_lane_distance 1
\set buffer_lane_divider_min_m 0.3
\set buffer_lane_divider_min_road_overlap_frac 0.5


-- road_marking_barred_area.sql

\set barred_area_osm_feature_max_size_ratio 2
\set barred_area_osm_feature_overlap_min_frac 0.25
\set barred_area_crossing_min_fragment_length 0.3


-- road_marking_separation.sql

\set separation_buffer_k 0.25
\set separation_bollard_proximity_m 3.0
\set separation_bollard_node_spacing_m 2.0
\set separation_bollard_coverage_frac 0.3333333333


-- road_marking_crossing_edge.sql

\set cycleway_boundary_min_length 0.05


-- road_marking_arrows.sql

\set stop_line_candidate_max_dist 7.5
\set stop_line_max_end_dist 15

\set turn_arrow_spacing              12.0
\set turn_arrow_spacing_motorway     24.0
\set turn_arrow_start_offset          7.5
\set turn_arrow_min_dist_from_end     5.0
\set turn_arrow_min_dist_from_start   2.5
\set turn_arrow_length                5.0
\set turn_arrow_length_motorway       7.0
\set turn_arrow_length_bicycle        1.2


-- road_marking_nodes.sql

\set traffic_sign_default_width       2
\set traffic_sign_distortion_factor   2
\set road_marking_node_lane_search_m 10
-- road_marking=symbol nodes without OSM width/length: longest side (m); the other side
-- follows the SVG aspect ratio (length / width = SVG height / width, length = along direction)
\set road_marking_symbol_default_size  1.5
\set road_marking_symbol_aspect_bicycle    0.6
\set road_marking_symbol_aspect_footway    1.8442
\set road_marking_symbol_aspect_wheelchair 1.2549
-- any other symbol value
\set road_marking_symbol_aspect_default    1.0


-- road_marking_colour.sql

\set lane_colour_edge_inset 0.125
-- drop a generated lane_colour polygon when at least this share of its area is covered by
-- explicitly mapped area:highway surface:colour polygons (highway_area_colour, same layer)
\set lane_colour_explicit_overlap_share 0.5


-- road_marking_restriction.sql

\set zigzag_side_clip_buffer_m 0.15
\set zigzag_snap_min_m 0.15
\set zigzag_snap_max_m 0.8


-- road_marking_crossing.sql

\set crossing_default_width 5
\set crossing_default_width_zebra 4
\set crossing_extend 5
\set crossing_min_length 1.25
\set crossing_merge_angle_tolerance 45
\set crossing_edge_osm_skip_extra 1
\set crossing_clip_side_extra 0.25
\set crossing_anchor_window 1.5

\set crossing_stripe_spacing 1.0
\set crossing_stripe_width 0.5
\set crossing_stripe_length_extra 1.0


-- road_marking_buffer_marking.sql

\set buffer_marking_back_edge_length 6.5
\set buffer_marking_front_edge_length 5.5
\set buffer_marking_depth 2.5
\set buffer_marking_osm_feature_overlap_max_m2 4.0
-- max angle (degrees) between an existing path/footway segment and the target side
-- direction for it to be used as the crossing ray on that side (else generic fallback)
\set buffer_marking_side_match_angle_max 45
-- max undirected angle (degrees) between a lane and road_azimuth for the lane to be
-- considered "parallel" (i.e. a bicycle lane running alongside the road, not crossing it)
\set buffer_marking_bicycle_azimuth_tolerance 25
-- length (m) of the search line projected from the reference point toward the road,
-- used to locate the bicycle lane edge when relocating the reference point
\set buffer_marking_bicycle_search_length 5.0
-- fallback total width (m) of the pedestrian "tunnel" cut out of a buffer marking where
-- a crossing line passes through it, used when the crossing way has no mapped width.
-- Like a mapped width, only half of this value is used as the ST_Buffer radius.
\set buffer_marking_footway_cutout_default_width 1.5
-- rendered size (m) of the footway symbol point placed in the cutout tunnel
\set buffer_marking_footway_symbol_length 1.05
\set buffer_marking_footway_symbol_width 0.65
-- clearance (m) between buffer marking polygons and zebra/ladder stripe bars (§17)
\set buffer_marking_zebra_clearance 0.25
-- bars whose area after the §17 clip is below this share of their original area are dropped
\set buffer_marking_zebra_min_area_ratio 0.5


-- =============================================================================
-- 3) HIGHWAY AREAS
-- =============================================================================

-- osm_import.lua highway.type / highway_area.type grouping (not the OSM highway=* value):
--   motorway  ← motorway, motorway_link, trunk, trunk_link
--   road      ← primary…pedestrian, road (+ area-only bus_bay, turning_circle/loop)
--   service   ← service, bus_guideway, busway, escape, raceway
--   track     ← track (class = tracktype, left empty when the tag is missing;
--             rendering of that case follows grade3)
--   path      ← path, footway, cycleway, bridleway, steps, corridor, via_ferrata
-- highway_area also: role (junction|crossing), subclass (detail; 'segregated' =
--   both halves of a way split from segregated=yes),
--   type parking/parking_space/traffic_island (area-only); parking class = parking=*,
--   construction (construction=*), street_class (parking → overlapping street area:highway)
--   Path/service centerline junctions use role=junction (same as roads); class stays line-like.
-- use_area_highway = true  -- mapped area:highway polygons are imported

-- highway_area_centerline_junctions.sql — rounding of road junction areas.
-- The parts of one junction are merged and closed (+r/−r, junction_close_r_m), which
-- fills gaps and rounds inner corners. Free space that this closing swallows
-- (medians, traffic islands; helper/free_space_islands.sql) is punched out again:
-- parts with inscribed radius between min_width/2 and r, opened with
-- max(round_min_m, alpha × inscribed radius) for rounded tips.
-- rounding radius of junction corners (m)
\set junction_close_r_m 5
-- free space narrower than this (m) or smaller than the area below (m²) is filled
-- (slivers between imprecise widths), as before
\set junction_island_min_width_m 1.0
\set junction_island_min_area_m2 5
-- rounding radius of kept islands: max(min_m, alpha × inscribed radius)
\set junction_island_round_min_m 0.5
\set junction_island_round_alpha 0.8

-- highway_area_path_centerline.sql
-- square-cap extension past a free end (m); 0 = half the way width (true square cap)
\set path_area_square_cap_m 0
-- hard cap (m) on that extension — never longer, even for very wide ways
\set path_area_square_cap_max_m 3
-- bend split angle: area_bend_split_deg (shared with highway_area_osm_bend_split.sql,
-- see there); a path run (one area polygon) continues while every segment azimuth
-- stays within ±this angle of the run's first segment; runs also always split where
-- another path line shares a vertex
-- at junctions (3+ arms) a gap between two arms within this angle (degrees) of 180°
-- counts as straight: both arms keep their own (mirrored) corners there, so slightly
-- bent T junctions become rectangles instead of triangles
\set path_area_junction_straight_deg 30
-- junction polygons (3+ arms) reach at most this factor × the widest arm width from
-- the node; farther corners (acute angles) are cut back, the arms overlap beyond
\set path_area_junction_max_dist_factor 2
-- segregated=yes path/footway/cycleway/bridleway split into two areas.
-- Driving side is not set here: db_config.sh DRIVING_SIDE, stored in
-- public._processing_crs.driving_side. Missing variable means right.
-- Width numbers stay in sync with lanes.lua (cycleway_width_default 1.5,
-- path_width_default 2, segregated total 4, shares 0.375 / 0.625).
\set path_area_segregated_width_default 4
\set path_area_segregated_cycle_share 0.375
\set path_area_segregated_foot_share 0.625
\set path_area_segregated_cycle_width_default 1.5
\set path_area_segregated_foot_width_default 2
-- a single-mode continuation is pulled onto its half over this length (m)
-- instead of kinking the whole first segment; the gore between the two
-- continuations is filled over the same length
\set path_area_segregated_transition_m 8

-- highway_steps.sql — drawn tread spacing (ground metres), not the OSM count.
-- With step_count the interval is the segment length divided by that count,
-- but never tighter than the minimum. Without a count the default is used.
\set steps_interval_min_m 0.2
\set steps_interval_default_m 0.6
-- Handrail and ramp geometry in the steps symbol (style/strassenraumkarte.qgz).
-- QGIS cannot read these variables, so the symbol expressions repeat the numbers.
-- Handrail: line centre this far inside the path edge (offset = width/2 - inset).
-- Ramp: outer edge this far inside the path edge. With the band width below, the
-- ramp centre sits at width/2 - (edge inset + band width / 2), i.e. 0.6 m in.
\set steps_handrail_inset_m 0.15
\set steps_handrail_width_m 0.08
\set steps_ramp_width_m 0.8
\set steps_ramp_edge_inset_m 0.2

-- highway_area_fringe.sql — soft outer edge for informal paths and tracks
-- (grade2–grade5), plus a grass median on grade3 / grade4 / surface=concrete:lanes.
-- Peak offset is a ground-metre value per category, not a share of the width.
-- It is reduced only when it would exceed fringe_clamp_of_width × the width,
-- so a very narrow way stays readable. Concrete:lanes that is not one of these
-- tracks keeps a sharp outer edge; only the median waves.
-- Peaks, low to high: grade2, informal, grade3, grade4, grade5.
\set fringe_sample_m 0.4
\set fringe_touch_m 0.2
\set fringe_taper_m 1.5
\set fringe_peak_informal_m 0.09
\set fringe_peak_grade2_m 0.06
\set fringe_peak_grade3_m 0.14
\set fringe_peak_grade4_m 0.18
\set fringe_peak_grade5_m 0.22
\set fringe_peak_concrete_lanes_m 0.14
\set fringe_peak_ground_m 0.14
\set fringe_clamp_of_width 0.16
-- rendered outline of a fringed area is this much narrower than the
-- carriageway (total, both sides). The result stays at least
-- fringe_inset_min_width_m. The width column is not changed.
\set fringe_inset_m 0.75
\set fringe_inset_min_width_m 0.25
\set fringe_grass_grade3_m 0.45
\set fringe_grass_concrete_lanes_m 0.80
\set fringe_grass_grade4_m 1.15
\set fringe_grass_end_trim_m 1.2
\set fringe_grass_min_m 1.5

-- highway_area_path_centerline.sql + highway_area_osm_bend_split.sql
-- max direction change (degrees) within one area polygon before it is split
\set area_bend_split_deg 10
-- highway_area_osm_bend_split.sql (OSM area:highway polygons split along their centerline)
-- the centerline direction at a point is the chord over this length (m) centred on
-- it: kinks and jogs shorter than this do not count, and no piece is shorter
\set area_bend_window_m 15
-- sampling step (m) along the centerline
\set area_bend_step_m 1
-- a cut reaches at most this far (m) to each side of the centerline; it must hit the
-- polygon outline on both sides and cross no other centerline, or it is dropped
\set area_bend_cut_max_m 30

-- highway_area_direction.sql

\set area_direction_road_search_m 20


-- highway_area_parking_class.sql

\set parking_class_highway_search_m 30


-- tunnel_entrance.sql — trapezoid depth is independent of portal width,
-- but depends on type (road/motorway, service, path, railway)

-- wing length (m) from the portal line outward, away from the tunnel
\set tunnel_entrance_depth_road 4
\set tunnel_entrance_depth_service 2
\set tunnel_entrance_depth_path 2
\set tunnel_entrance_depth_railway 4
-- generic railway portal width (m); no area:railway
\set tunnel_entrance_railway_width 5
-- flare of each wing away from the portal-line normal (degrees);
-- 0 = legs exactly 90° to the tunnel line in map space
\set tunnel_entrance_flare_deg 0
-- extra half-width (m) so the 5-point ring reaches the kerb without clipping
\set tunnel_entrance_kerb_overlap_m 0.1
-- minimum shared area:highway edge length (m) to use as the portal line
\set tunnel_entrance_shared_min_length 1.0
-- highway_area end-cap vs generic width: keep if within these factors
\set tunnel_entrance_area_width_min_factor 0.5
\set tunnel_entrance_area_width_max_factor 1.5
-- max angle (deg) between an area:highway boundary segment and the road
-- perpendicular; larger → longitudinal kerb edges are ignored
\set tunnel_entrance_area_edge_max_az_diff_deg 45


-- road_marking_parking.sql

\set parking_outline_min_length 0.05
\set parking_symbol_parallel_angle_deg 25
\set parking_symbol_road_search_m 30


-- street_parking.sql — snap street-parking lines to carriageway outer edges
-- (or, for parking=lane beside a traffic_mode:left=parking cycleway, to that
-- cycleway's parking-side edge). Lines from separately mapped parking areas
-- are excluded.

-- max distance (m) from a test/vertex point to a snap edge
\set street_parking_snap_max_m 5
-- min share of near test points required before snapping
\set street_parking_snap_min_coverage 0.8
-- max spacing (m) of proximity-test points along a parking line
\set street_parking_test_spacing_m 4
-- minimum number of proximity-test points (including both endpoints)
\set street_parking_test_min_points 5
-- buffer (m) when subtracting neighbour polygons from a boundary
\set street_parking_edge_eps_m 0.05
-- join kerb pieces whose end points are closer than this (m); must exceed 2 × edge_eps_m
\set street_parking_edge_bridge_m 0.2
-- vertex densification (m) before projecting onto an edge
\set street_parking_sample_m 1
-- simplify (m) after snap, before kink detection
\set street_parking_simplify_m 0.1
-- split snapped lines where azimuth turns more than this (degrees)
\set street_parking_split_angle_deg 30
-- max undirected angle (deg) between a segment and the original line at its nearest point
\set street_parking_parallel_max_deg 30
-- half-window (m) for the original-line azimuth around the nearest point
\set street_parking_parallel_az_window_m 0.01
-- staggered: packet size along the merged highway (cars)
\set street_parking_staggered_group_n_min 3
\set street_parking_staggered_group_n_max 7
-- staggered: tube width (m) from the highway toward a parking side
\set street_parking_staggered_tube_m 10
-- nearest-highway search (m) for layer fallback, road_left, and missing road_oneway
\set street_parking_layer_search_m 15

-- street_parking_point.sql — points along parking lines (vehicle centres)
-- salt for the per-vehicle pseudo-random values (vehicle type mix); any text
\set street_parking_point_seed 0.424242
\set street_parking_point_parallel_m 5.2
\set street_parking_point_diagonal_m 3.1
\set street_parking_point_perpendicular_m 2.5
\set street_parking_point_bus_m 12
\set street_parking_point_bus_end_m 6
\set street_parking_point_offset_parallel_m 1.0
\set street_parking_point_offset_diagonal_m 2.1
\set street_parking_point_offset_perpendicular_m 2.2
\set street_parking_point_diagonal_along_m 1.2
\set street_parking_point_hgv_buffer_m 8
\set street_parking_point_hgv_angle_deg 5
\set street_parking_point_hgv_prob 0.3
\set street_parking_point_landuse_buffer_m 25
-- share of all motor_vehicle points that become hgv (baseline; landuse adds more)
\set street_parking_point_base_hgv 0.08
\set street_parking_point_commercial_hgv 0.20
\set street_parking_point_industrial_hgv 0.35
\set street_parking_point_industrial_articulated 0.08
\set street_parking_point_box_length_m 4.4
\set street_parking_point_box_width_m 2.0
-- vehicle body colours (comma-separated hex) and matching integer weights
\set street_parking_point_colours '#808080,#FFFFFF,#171717,#C0C0C0,#244A73,#B52B32,#356B43,#8B7355,#D4AF37,#E87524,#805080'
\set street_parking_point_colour_weights '52,50,44,18,16,6,6,4,2,1,1'
\set street_parking_point_colour_taxi '#F0E4B2'
\set street_parking_point_colour_emergency '#469de4'
-- mix with standard road carriageway fill (QGIS highway_area road: 168,168,167)
\set street_parking_point_colour_road '#A8A8A7'
\set street_parking_point_colour_mix 0.5


-- =============================================================================
-- 4) ONEWAY LINES
-- =============================================================================

-- oneway.sql

-- punch-out radius (m) around one-way junctions and corridor ends
\set oneway_junction_buffer_m 11
-- drop leftover fragments shorter than this (m)
\set oneway_min_fragment_m 1


-- =============================================================================
-- 5) TREES / FORESTS
-- =============================================================================

-- OSM tree nodes (osm_import.lua process_tree), Berlin cadastre fit:
--   diameter_crown = height * 0.6  |  circumference * 7.6  |  age(years) * 0.2
--   circumference > 50 m ignored as implausible
--   crown rotation ±20° in QGIS (rand seed from tid / position), not in DB
--   forest points / mixed leaf_type / crown size: cell-hash-stable in tree.sql

-- tree.sql — interpolate tree points in forest/wood/trees areas

-- Shrink forest polygons inward so generated trees stay off the edge (m)
\set tree_forest_edge_shrink_m 1.5
-- Shrink clipped grid cells before placing a point (fraction of grid size)
\set tree_forest_cell_shrink_frac 0.2

-- Size classes by forest area (ground m²): small | medium (≥ this) | large (≥ this)
\set tree_forest_area_medium_m2 15000
\set tree_forest_area_large_m2 100000

-- Hexagon grid base edge length (m) for medium forests
\set tree_forest_grid_m 6
-- Dampens size_factor deviation for grid: grid = grid_m * (1 + (size_factor - 1) * this).
-- Crowns scale fully with size_factor, grid only partially — so larger forests still look denser.
\set tree_forest_grid_size_factor 0.67

-- Crown diameter base range (m) for medium forests; small/large scale via factors
\set tree_forest_crown_min_m 8.0
\set tree_forest_crown_max_m 17.0
\set tree_forest_size_factor_small 0.85
\set tree_forest_size_factor_large 1.25

-- leaf_type probabilities when forest leaf_type is mixed / unknown
\set tree_forest_mixed_needleleaved_frac 0.33
\set tree_forest_unknown_needleleaved_frac 0.1

-- tree_row.sql — trees along natural=tree_row lines
-- Target distance between trees (m); the real distance is length / round(length / this)
\set tree_row_spacing_m 8
-- Random shift of every tree along the line (fraction of the spacing, +- this value)
\set tree_row_spacing_jitter_frac 0.25
-- Random offset of every tree in x and y (m, radius of the disc around the line point)
\set tree_row_offset_m 0.8
-- Crown diameter range (m); capped at crown_spacing_factor * local spacing
\set tree_row_crown_min_m 4.5
\set tree_row_crown_max_m 9.0
\set tree_row_crown_spacing_factor 1.15


-- =============================================================================
-- 6) BUILDINGS
-- =============================================================================

-- building.sql — shade: base + (max - base) * (1 - exp(-max(height - offset, 0) / scale))

-- Minimum shade length (m) at/below height offset
\set building_shade_base_m 0.0
-- Asymptotic maximum shade length (m)
\set building_shade_max_m 7.5
-- Height (m) below which shade length stays at base (no extrude growth)
\set building_shade_height_offset_m 5.0
-- Characteristic height (m) above offset: ~63% of (max - base) reached at offset + this
\set building_shade_height_scale_m 20.0
-- Extrude direction (degrees; 0 = east, 90 = north → 45 = northeast / sun from SW)
\set building_shade_angle_deg 40

-- roof_shape.sql — roof_parts and generic roof_lines.
-- Distances and areas are ground metres. Masses, flat roofs, domes and
-- parapets use the exact building geometry; roof_facet_close_m and
-- roof_facet_simplify_m only shape the copy that gabled and hipped facets
-- are computed on.

-- Untagged sheds and other small outlines below this (m²) become flat
\set roof_shed_max_area_m2 25
-- Untagged detached outlines at or above this (m²) become flat
\set roof_large_min_area_m2 350
-- Untagged detached outlines with at least this many storeys become flat
\set roof_large_min_levels 5
-- Assumed storeys when both building:levels and height are missing
\set roof_default_levels 3
-- Attached outlines in this storey band (inclusive) become hipped
-- (Gründerzeit rows and perimeter blocks)
\set roof_attached_hip_level_min 3
\set roof_attached_hip_level_max 6
-- Long side / short side at or above this becomes gabled
\set roof_elongation_min 1.25
-- Gabled masses filling less of their oriented envelope than this become hipped
\set roof_gable_fill_min 0.75
-- Cluster distance (m) for areas of the same height and class that touch,
-- including small digitizing gaps
\set roof_touch_eps_m 0.05
-- Do not union a cluster above this area (m²) or building count; it falls
-- back to one mass per building outline
\set roof_mass_max_area_m2 9000
\set roof_mass_max_buildings 60
-- Outline remnants (no part on top although the outline has parts) below this
-- area (m²) join the adjacent part with the longest shared edge
\set roof_sliver_attach_m2 2
-- Morphological close (m) of the facet copy of a gabled or hipped mass
\set roof_facet_close_m 1.2
-- Simplify tolerance (m) of that copy, after closing
\set roof_facet_simplify_m 0.4
-- Facets smaller than this (m²) are dropped before clipping to the exact mass
\set roof_facet_min_m2 0.5
-- Opening (m) applied when the straight skeleton rejects rings touching in a point
\set roof_skeleton_open_m 0.05
-- Hip facets smaller than this (m²) merge into the neighbour with the longest shared edge
\set roof_sliver_m2 3
-- Facets whose aspects differ by at least this (°) meet in a ridge, otherwise an edge
\set roof_ridge_min_angle_deg 150
-- Flat roofs at or above this area (m²) get a parapet line. Domes, canopies
-- and buildings with mapped roof lines do not.
\set roof_parapet_min_area_m2 150
-- Parapet inset from the roof edge (m)
\set roof_parapet_inset_m 0.5
-- Light direction (°, 0 = north, clockwise) for roof_parts.shade; 225 = sun from the southwest
\set roof_light_azimuth_deg 225
-- Tolerance (m) within which a mapped roof:edge or roof:ridge end is pulled
-- onto the building edge
\set roof_line_snap_m 0.5


-- =============================================================================
-- 7) RAILWAY
-- =============================================================================

-- node_railway_direction.sql — along-track walk from railway=buffer_stop
-- in each direction, looking for a track end. A switch aborts that direction.

-- Maximum walk length (m, along the rails, not straight-line)
\set railway_buffer_stop_end_walk_m 50


-- =============================================================================
-- 8) BRIDGES
-- =============================================================================

-- bridge_generic.sql — decks from highway/railway lines with bridge=*
-- that do not intersect an explicit man_made=bridge area.

-- extra half-width (m) beyond the carriageway / track so the deck is
-- visible around the road (parapet / sidewalk overhang)
\set generic_bridge_overhang_m 1.0
-- default deck width (m) for railway ways (no mapped width)
\set generic_bridge_railway_width_m 5
-- max gap (m) to dissolve parallel same-layer leftovers (road + path + track)
\set generic_bridge_cluster_eps_m 3
-- drop leftover polygons smaller than this (m²)
\set generic_bridge_min_area_m2 2


-- =============================================================================
-- 9) PLATFORMS
-- =============================================================================

-- platform.sql — outdoor railway / tram platform areas, dissolved per layer
-- and class, plus a short shade extruded like building_shade.

-- A platform is kept only if its nearest track within this distance (m) is
-- an outdoor (non-tunnel) track. Drops underground platforms without
-- tunnel/location tags. Tram stops at the kerb can be ~7 m from the track.
\set platform_track_max_dist_m 8
-- Default platform height (m) if no plausible height=* is mapped
\set platform_height_rail_m 0.76
\set platform_height_tram_m 0.2
-- Mapped height=* outside this range (m) is ignored (e.g. roof heights)
\set platform_height_max_m 2.0
-- Shade length (m) = height * factor, at least platform_shade_min_m.
-- Direction: building_shade_angle_deg (same light as buildings).
\set platform_shade_factor 1.2
\set platform_shade_min_m 0.15
-- Grid size (m) for the dissolve union (closes float slivers between parts)
\set platform_union_grid_m 0.01
-- Edge markings (platform_edge): a boundary segment counts as track-facing
-- if it runs along an outdoor track within this distance (m), track outside
-- (track axis to platform edge is ~1.7 m for rail, ~1.4 m for tram; mapped
-- tram stops are often 2-2.5 m off, so allow some slack)
\set platform_edge_track_dist_m 3.0
-- Drop edge pieces shorter than this (m)
\set platform_edge_min_length_m 2.0
-- Distance (m) from the edge to the white safety line (rail platforms
-- without tactile paving)
\set platform_safety_line_offset_m 0.8
-- Distance (m) from the edge to the centre of the tactile paving strip
\set platform_tactile_offset_rail_m 0.9
\set platform_tactile_offset_tram_m 0.6


-- =============================================================================
-- 10) BUS STOPS
-- =============================================================================

-- bus_stop.sql — bus stop signs (H symbol) at the bus platforms.

-- highway=bus_stop on a stop_position node (carriageway) is moved to the
-- closest bus platform within this distance (m)
\set bus_stop_platform_max_dist_m 25
-- ... unless that platform already has a sign node within this distance (m)
\set bus_stop_sign_dedup_dist_m 15
-- A sign node without layer takes the layer of a platform within this
-- distance (m)
\set bus_stop_platform_snap_dist_m 5
-- Moved signs on platform areas are set into the area: on its middle line
-- if it is locally at most sign size * wide_factor wide,
-- otherwise half the sign size + edge margin (m) behind the edge.
-- Sign size (m) must match the QGIS symbol size (bus stop sign layer).
\set bus_stop_sign_size_m 1.8
\set bus_stop_sign_wide_factor 2.75
\set bus_stop_sign_edge_margin_m 0.3
-- Radius (m) around the platform edge point in which the local area width
-- is measured (must exceed sign size * wide_factor so that wide areas are
-- recognised as wide)
\set bus_stop_sign_local_radius_m 8
