# Stamen's map styles in MapLibre: compromises then and now

State of 2026-12-25: MapLibre GL JS 6.23.0, our patches from [maplibre-patches.md](./maplibre-patches.md).

Stamen moved its raster maps Terrain and Toner to vector styles for MapLibre in 2023, and described the compromises in two posts:

- [Terrain: behind the scenes](https://stamen.com/stamen-x-stadia-series-terrain-behind-the-scenes/) ("Terrain post")
- [Harnessing modern vector cartography](https://stamen.com/stamen-x-stadia-harnessing-modern-vector-cartography/) ("Vector post")

We compare three things: the original raster map, the way of the vector style that Stadia Maps serves today, rebuilt with our data, and what works now. Page: [online](https://strassenraumkarte-maplibre.netlify.app/stamen.html), or `bun run dev`, then `/stamen.html` (code: `vector/src/stamen/`). It is not made by Stamen or Stadia Maps. Colours, pixel sizes and filters of the original maps come from their open source code ([terrain-classic](https://github.com/stamen/terrain-classic), [toner-carto](https://github.com/stamen/toner-carto), [watercolor](https://github.com/stamen/watercolor), ISC licence).

The page shows the original from a few finished tiles; where they come from and their licence is in [vector/public/stamen](../vector/public/stamen/README.md). For Terrain there is one zoom level of the Harz, for Toner one of Berlin.

## The articles and the style of today

The posts are from 2023. On 2026-12-25 we read the styles that Stadia Maps serves ([Terrain](https://tiles.stadiamaps.com/styles/stamen_terrain.json), [Toner](https://tiles.stadiamaps.com/styles/stamen_toner.json), [Watercolor](https://tiles.stadiamaps.com/styles/stamen_watercolor.json)). We found no page that says what changed since the posts.

| Topic | Article | Style of today | Article still right? |
|---|---|---|---|
| Blurred land cover | Two glow lines per class, a little lighter than the area | Two glow lines for all classes together, in the **same** colour; one more line for towns | Yes, but simpler |
| Two datasets | Opacity of both tuned per zoom level | Coarse 0.7 to 0.5, detailed 0.6 to 0.8, then the coarse one ends in one step at zoom 12 | Yes |
| Street names beside the street | Hard or impossible | `text-offset` | **No, out of date** |
| Stripes and dots | "Just different" | Plain `fill-pattern` | Yes |
| Hillshade | Not a compromise | `hillshade` layer, dark shadows, no highlights | – |
| Watercolor | No vector version | One raster source with the original tiles | Yes |

Neither style uses `*-layer-opacity` or `*-layer-blend`, which MapLibre has by now.

## Result

| Compromise | Released MapLibre 6.23.0 | Our patches | Still missing |
|---|---|---|---|
| [Blurred land cover](#blurred-land-cover) | No | **Yes:** `fill-layer-blur`, the same kind of filter as in the original | – |
| [Fade between two datasets](#fade-between-two-datasets) | **Yes:** `fill-layer-opacity` since 6.0.0 | Not needed | – |
| [Labels beside the line](#labels-beside-the-line) | **Yes:** `text-offset` follows curves since 3.0.0, used in the style of today | Not needed | Offset between whole zoom levels |
| [All labels on the same side](#all-labels-on-the-same-side) | Only if the tiles hold all lines from west to east | **Prototype:** `text-offset-side` | A decision with MapLibre about the name and the details |
| [Stripes and halftone dots](#stripes-and-halftone-dots) | No, blurred between zoom levels | **Yes:** `fill-pattern-reference-zoom`, `-nearest`, `-origin-*` | One property instead of an expression with a trick |
| [Watercolor](#watercolor) | Paper and dark edges only | **Prototype:** blur mode `rough` | A texture per class, blur of the finished map |
| [Hillshade that darkens](#hillshade-that-darkens) | **Yes:** `raster-layer-blend: multiply` | Not needed | – |

**What matters most for such a style:**

1. **Layer blur.** It is the one thing that gives Terrain its look and has no replacement in released MapLibre. One layer does the work of five.
2. **Patterns with a fixed size on the screen.** Toner is made of stripes and dots; grey smear destroys it.
3. **The side of labels.** Small change, visible in every street.
4. **Rough edges.** Only for Watercolor, but without them there is no Watercolor.

Two of the compromises need no patch any more. For the names the style of today already uses it (`text-offset`), for the two datasets it could (`fill-layer-opacity`).

**One limit for all of this:** Stadia Maps also offers these styles as raster tiles, which a server draws. We assume that this server does not run MapLibre GL JS but something like MapLibre Native. Then every new property has to exist there too.

## Blurred land cover

![Original raster map. Vector style of today: glow lines on every area. With our patch: one blurred layer](maplibre-progress/17-stamen/soft-landcover.png)

- **Original:** `image-filters: agg-stack-blur(5,5)` in Mapnik. The finished land cover was blurred like a photo.
- **Compromise** (Terrain post, "The blur effect"): the blur is "not exactly replicable with vector map styles". Each class gets two glow lines, with the same expression for `line-width` and `line-blur`. The glow has to be a little lighter than the area, or it looks "splotchy".
- **Now:** `fill-layer-blur` is the same kind of filter. We built it for the shadows of QGIS, so the curve of the blur is not exactly that of Mapnik. It works on the finished layer, so all classes flow into each other. There are no seams at tile edges, which the post names as a problem of a larger blur on raster tiles, and the radius can change with the zoom, which the original could not do.
- **Today:** one fill layer with a colour per class, two glow lines for all of them in the same colour (width and blur from 5 to 12 px and from 5 to 15 px between zoom 7 and 10, opacity 0.8), then the towns with a line of their own. The middle map uses these numbers, with the colours of the raster map in all three.
- **What to see:** in the middle, towns and clearings keep their hard corners and get larger by the width of the line. Right, forest, field and town flow into each other as in the original.
- **Elevation** is only there to make the maps comparable. Both sides use the same `hillshade` layer.
- **The radius must grow with the zoom.** Ours grows 1.5 times per zoom level. With almost the same radius on all levels, villages and clearings dissolve when you zoom out.
- **Not a replacement:** the style specification has `heatmap-geometry-mode: polygon`, a kind of soft area. 6.23.0 does not draw it yet, there is an [open pull request](https://github.com/maplibre/maplibre-gl-js/pull/9284). It gives a density with a colour ramp, not a blur of coloured areas.

## Fade between two datasets

![Vector style of today: the forest is pale. With fill-layer-opacity: it keeps its colour](maplibre-progress/17-stamen/crossfade.png)

- **Compromise** (Terrain post, on the colour palette): from zoom 7 to 12 a coarse and a detailed land cover overlap, and the opacity of both is tuned per zoom level.
- **The problem:** where both show forest, 60 % over 70 % opacity cover only about 88 % of the ground, so the forest is pale. The coarse shapes also shine through the detailed ones, and at zoom 12 they vanish in one step.
- **Now, no patch:** [`fill-layer-opacity`](https://github.com/maplibre/maplibre-style-spec/issues/1651) applies one opacity to the finished layer. The coarse data stays opaque below, the detailed data fades in as one complete picture. For this, the detailed layer needs an area for the plain ground too.
- **Also useful for** borders: the original code sets the opacity of admin borders on the layer because the lines overlap. That is `line-layer-opacity`, released too.
- **Limit of our patch:** the opacity of a [`layer-group`](./maplibre-patches.md#compositing-draw-a-layer-into-an-image-first-then-onto-the-map) (several layers as one picture) is a fixed number, it cannot fade with the zoom. Small to add.

## Labels beside the line

![Original raster map. Vector style of today: names above some streets and below others. With our prototype: always above](maplibre-progress/17-stamen/label-side.png)

- **Original:** `text-dy` in Mapnik moves the names of Toner by 7 to 16 px.
- **The article is out of date here** (Vector post): "labels consistently offset from line features" are on its list of what is hard or impossible in MapLibre. The style of today has them: `text-offset` is `[0, -0.5]`, from zoom 15 `[0, -0.8]`, from zoom 17 `[0, 0.2]`.
- **Why it works, no patch:** `text-offset` follows curves without gaps since [3.0.0](https://github.com/maplibre/maplibre-gl-js/pull/2260) (May 2023, a few months before the post).
- **Small rest:** `text-offset` is a layout property and is calculated at whole zoom levels. In between, the gap to a street that gets wider changes by a pixel or two. MapLibre has `text-translate` as a paint property, but it moves all names in the same direction instead of away from the line.
- **MapLibre Native** has the offset too, but reserves the wrong space for these labels ([open pull request](https://github.com/maplibre/maplibre-native/pull/5016)).

### All labels on the same side

- **What is left:** the side depends on the direction in which the line was drawn. MapLibre turns a name around to keep it upright, but not its offset. So one name stands above its street and the next one below. The style of today does nothing against it. Whether its tiles hold all lines from west to east, we do not know.
- **This is our conclusion.** The post only says "consistently". The raster map has the same effect: in our tiles, Kottbusser Damm stands below its street and Urbanstraße above. The code of Mapnik adds the shift without looking at the direction either.
- **It is on purpose:** the names of two countries on the two sides of a border need exactly this ([mapbox-gl-js 2350](https://github.com/mapbox/mapbox-gl-js/issues/2350)).
- **Without a patch:** draw all lines from west to east when making the tiles. Works while north is up.
- **Prototype:** `text-offset-side: "reading"` turns the offset around together with the text. About 20 lines, tested with turned and tilted maps, and the space for the label moves along. The default `line` is the released behaviour.
- **Open:** whether a property of its own is right, or a third value of `text-keep-upright`. MapLibre would have to decide.

## Stripes and halftone dots

![Three times enlarged. Original raster map: whole pixels. Vector style of today: grey, uneven dots. With our patches: whole pixels](maplibre-progress/17-stamen/halftone.png)

- **Original:** `polygon-pattern-file` with small black and white images. Raster tiles exist only at whole zoom levels, so one pixel of the image was always one pixel of the map.
- **Compromise** (Vector post): patterns are "just different" and "hard to visually recreate exactly".
- **The reason:** between two zoom levels MapLibre enlarges the image, up to two times, and smooths it. Black and white turn into grey, and the dots jump back to their size at the next level.
- **Now, with patches:** `fill-pattern-reference-zoom` gives a pattern a size on the ground. If its value is the current zoom, the size on the screen never changes. `fill-pattern-nearest` keeps each pixel. `fill-pattern-origin-x` and `-y` start the pattern at a corner of each area; without them it swims over the map while you zoom.
- **The trick:** the current zoom as a value must be written as `["interpolate", ["linear"], ["zoom"], 0, 0, 24, 24]`, because the specification does not allow a plain `["zoom"]`.
- **Better:** a property like `fill-pattern-scale` with "size on the screen" as one of its values. The open proposal [2079](https://github.com/maplibre/maplibre-style-spec/issues/2079) is the right place for it.
- **Retina displays** need images with `pixelRatio: 2` for the finest dots. The example uses 1, so a dot has the same size everywhere.

## Watercolor

![Original raster map. Released MapLibre. Our prototype](maplibre-progress/17-stamen/watercolor.png)

- **Compromise:** there is no vector version. Watercolor is "much more challenging to recreate" ([Stamen, 2023](https://stamen.com/here-comes-the-future-of-stamen-maps/)) and stayed a raster map.
- **How the original works** ([process](https://stamen.com/watercolor-process-3dd5135861fe/)): blur the shape, mix it with noise, cut it at a threshold. Result: round corners and wobbly edges. Then darken the edge and multiply it with a scan of real watercolour.
- **Prototype:** our blur gets the mode `rough`, which adds noise and cut in the last step. `*-layer-roughness` is the share of noise, `*-layer-edge-shade` the dark edge. The noise is fixed to the ground, so the edges do not change while the map moves. On Retina displays they are a little softer during the movement. Paper and pigment come from `fill-layer-blend: multiply`, released since [6.20.0](https://github.com/maplibre/maplibre-gl-js/pull/8073).
- **The radius grows with the zoom** here too, 1.5 times per level. With a fixed radius the edges look straight again when you zoom in.
- **Works for** areas and lines, at every zoom level, also on a turned map. **Not for** a tilted map, terrain or half transparent areas (`*-layer-opacity` works).

What is missing for the full look:

| Missing | How it could work | Size |
|---|---|---|
| A texture per class, seen only inside the rough shape | `fill-pattern` together with the mode `rough`: cut the pattern, not the colour | Small |
| Size of the noise as a property | One more value for the shader, now 4 to 32 px | Small |
| Edges between classes that know of each other: the original keeps the ground free around roads | A group of layers that is blurred and cut together. We have `layer-group`, without the mode `rough` | Medium |
| Any filter on the finished map | A list of filter steps in the style, with images in between. Nobody has proposed it for the style specification as far as we know. MapLibre has it only as custom layers, which need own WebGL code | Large, a design question |

## Hillshade that darkens

No example, because nothing is missing. The posts do not name it as a compromise.

- **Original:** hillshade tiles were multiplied with the map (`comp-op: multiply`), so colours stay strong in the shadow.
- **Now, no patch:** `raster-layer-blend: multiply` does the same for hillshade as raster tiles. The `hillshade` layer itself has no blend mode, but black shadows without highlights give the same result: both reduce the colour below by a factor.

## Not a limit of MapLibre

The posts also describe work that comes from other data, not from the renderer: a new schema, no difference between forest types, other names and abbreviations in labels, new colours for the coarse data. No patch helps there.

## Decisions

- **Both prototypes stay in our patches** (`rough`, `text-offset-side`), decided on 2026-12-25. Our own map does not use them, and its picture is the same with and without them, pixel by pixel. The price: two more scripts to port to each new MapLibre version.
- **Open: propose them to MapLibre?** `text-offset-side` is small and general. For the blur, "Stamen's Terrain" is a second use next to our shadows, and it needs only the plain blur. See [maplibre-upstream.md](./maplibre-upstream.md).
