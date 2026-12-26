/** The compromises of Stamen's vector maps, rebuilt with our own data: as they had to do it, and as it works now. */
import '../fonts.css'

import { REPO, showPage, VERSION } from '../features/cards'
import { drawImages, EXAMPLES } from './stamen'

const DOCS = `${REPO}/blob/maplibre-proposals/docs`

showPage({
  title: 'Stamen styles in MapLibre',
  intro: [
    'We rebuild the QGIS style of the Straßenraumkarte in MapLibre, and changed MapLibre where it could not draw something (see "MapLibre feature drafts"). This page asks the next question: could these changes also help other maps? The styles of Stamen are a good test. They were famous raster maps, Terrain and Toner became vector styles for MapLibre in 2023, and Stamen wrote openly about the compromises.',
    `We compare up to three maps. First: the original raster map. Then: the way of the vector style that Stadia Maps serves today, rebuilt with our data. We read that style in December 2026, because some things in the articles are out of date. Last: what works now, in MapLibre ${VERSION} as released or with our patches. The name below each map says which.`,
    'This page is not made by Stamen or Stadia Maps. Original map tiles by Stamen Design, CC BY 4.0. Data by OpenStreetMap.',
  ],
  nav: [
    ['Map', 'https://strassenraumkarte-preview.netlify.app/'],
    ['MapLibre feature drafts', './features.html'],
    ['All compromises', `${DOCS}/stamen-styles.md`],
  ],
  cards: EXAMPLES,
  drawImages,
})
