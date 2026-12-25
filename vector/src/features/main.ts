/** Side-by-side examples of our MapLibre changes: released version left, patched version right. */
import { REPO, showPage, VERSION } from './cards'
import { drawImages, FEATURES } from './features'

showPage({
  title: 'MapLibre feature drafts',
  intro: [
    'The Straßenraumkarte is a detailed street map of Berlin, drawn with QGIS. We try to rebuild its style as a vector map in MapLibre, so that you can zoom and pan it in the browser. Most of it works. This page collects what does not: things that QGIS can draw and MapLibre cannot, or not well enough.',
    `For each of them we changed MapLibre GL JS and show the result here, as a draft for a proposal to the project. Left: MapLibre ${VERSION} as released. Right: our patched ${VERSION}. Each example contains its data and its complete style.`,
  ],
  nav: [
    ['Map', 'https://strassenraumkarte-preview.netlify.app/'],
    ['Stamen styles', './stamen.html'],
    ['Patches', `${REPO}/blob/experiment-rust-pixel-port-vector-map/docs/maplibre-patches.md`],
  ],
  cards: FEATURES.map((f) => ({
    ...f,
    notes: [['Next step', f.upstream]],
    options: { center: [0, 0], zoom: f.zoom },
    sides: [
      { name: `MapLibre ${VERSION}`, lib: 'released', style: f.released },
      { name: 'Patched', lib: 'patched', style: f.patched, options: { progressiveMovement: f.moving } },
    ],
  })),
  drawImages,
})
