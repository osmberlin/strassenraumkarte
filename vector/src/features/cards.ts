/** Cards with two or three maps next to each other, shared by the pages `features.html` and `stamen.html`. */
import 'maplibre-gl/dist/maplibre-gl.css'
import './features.css'

import * as patched from 'maplibre-gl'
import patchedWorker from 'maplibre-gl/dist/maplibre-gl-worker-dev.mjs?worker&url'
// Our patch only changes the `-dev` files: the minified build is the one that MapLibre released.
import * as released from 'maplibre-gl/dist/maplibre-gl.mjs'
import releasedWorker from 'maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url'

import { frameRate, msPerFrame } from './measure'

patched.setWorkerUrl(patchedWorker)
released.setWorkerUrl(releasedWorker)
const LIBS = { released, patched }
export const VERSION = released.getVersion()

export type AddImage = (id: string, image: ImageData, pixelRatio: number) => void
export type Side = { name: string; lib: keyof typeof LIBS; style: patched.StyleSpecification; options?: Partial<patched.MapOptions>; /** A finished picture: nothing to measure. */ raster?: boolean }
export type Card = {
  id: string
  title: string
  /** What to look at. */
  text: string
  /** Lines below the maps: label and text. */
  notes: [label: string, text: string][]
  links: [label: string, url: string][]
  sides: Side[]
  /** Options of all maps. */
  options: Partial<patched.MapOptions>
  /** Shows the pixels, this many times larger. */
  magnify?: number
  /** Also measures the frame rate of a movement. */
  moving?: boolean
}

export const REPO = 'https://github.com/osmberlin/strassenraumkarte'
const el = <K extends keyof HTMLElementTagNameMap>(tag: K, className = '', text = '') => {
  const node = document.createElement(tag)
  if (className) node.className = className
  node.textContent = text
  return node
}
/** `code` in the texts. */
const rich = (className: string, text: string, label = '') => {
  const node = el('p', className)
  if (label) node.append(el('strong', '', `${label}: `))
  node.append(...text.split('`').map((part, i) => (i % 2 ? el('code', '', part) : part)))
  return node
}
const link = (label: string, href: string) => Object.assign(el('a', '', label), { href })
const wrap = (tag: 'li', child: Node) => {
  const node = el(tag)
  node.append(child)
  return node
}

/** Maps exist only while their card is near the screen: browsers allow about 16 WebGL contexts. */
const near = new IntersectionObserver((entries) => entries.forEach((e) => visibility.get(e.target)!(e.isIntersecting)), { rootMargin: '200px' })
const visibility = new Map<Element, (visible: boolean) => void>()

export function showPage(page: { title: string; intro: string[]; nav: [label: string, url: string][]; cards: Card[]; drawImages: (add: AddImage) => void }) {
  const header = el('header')
  const nav = el('nav')
  nav.append(...page.nav.map((l) => link(...l)))
  header.append(el('h1', '', page.title), ...page.intro.map((text) => rich('', text)), nav)
  document.querySelector('#features')!.append(header, ...page.cards.map((c) => card(c, page.drawImages)))
}

function card(f: Card, drawImages: (add: AddImage) => void) {
  const section = el('section')
  section.id = f.id
  const title = el('h2')
  title.append(link(f.title, `#${f.id}`))
  const notes = el('div', 'notes')
  const links = el('ul')
  links.append(...f.links.map((l) => wrap('li', link(...l))))
  notes.append(...f.notes.map(([label, text]) => rich('', text, label)), links)
  const panes = el('div', 'panes')
  const sides = f.sides.map((side) => {
    const pane = el('figure')
    const frame = el('div', 'map')
    const container = el('div', f.magnify ? 'magnified' : '')
    if (f.magnify) container.style.setProperty('--magnify', `${f.magnify}`)
    frame.append(container)
    const result = el('output')
    const copy = el('button', '', 'Copy style')
    copy.onclick = () => navigator.clipboard.writeText(JSON.stringify(side.style, null, 2))
    const caption = el('figcaption')
    caption.append(el('strong', '', side.name), result, copy)
    pane.append(frame, caption)
    panes.append(pane)
    return { ...side, container, result, map: undefined as patched.Map | undefined }
  })
  const measure = el('button', 'measure', 'Measure')
  let measuring = false
  measure.onclick = async () => {
    measure.disabled = measuring = true
    for (const { map, result, raster } of sides) {
      if (!map || raster) continue
      result.textContent = '…'
      const parts = [`${(await msPerFrame(map)).toFixed(1)} ms per frame`]
      if (f.moving) parts.push(`${await frameRate(map)} fps in motion`)
      result.textContent = parts.join(' · ')
    }
    measure.disabled = measuring = false
  }
  section.append(title, rich('', f.text), panes, notes, measure)

  visibility.set(section, (visible) => {
    if (!visible) {
      for (const side of sides) {
        side.map?.remove()
        side.map = undefined
      }
      return
    }
    if (sides[0]!.map) return
    for (const side of sides) {
      const map = new LIBS[side.lib].Map({
        container: side.container,
        style: side.style,
        attributionControl: false,
        dragRotate: false,
        pitchWithRotate: false,
        scrollZoom: false,
        fadeDuration: 0,
        canvasContextAttributes: { antialias: true },
        ...(f.magnify ? { pixelRatio: 1, interactive: false } : {}),
        ...f.options,
        ...side.options,
      })
      map.touchZoomRotate.disableRotation()
      if (!f.magnify) map.addControl(new LIBS[side.lib].NavigationControl({ showCompass: false }))
      map.on('styledata', () => drawImages((id, image, pixelRatio) => map.hasImage(id) || map.addImage(id, image, { pixelRatio })))
      side.map = map
    }
    const maps = sides.map((s) => s.map!)
    for (const from of maps) from.on('move', (e) => {
      if (measuring || 'follows' in e) return
      for (const to of maps) if (to !== from) to.jumpTo({ center: from.getCenter(), zoom: from.getZoom() }, { follows: true })
    })
  })
  near.observe(section)
  return section
}
