/**
 * Named comparison viewpoints over the Nord-Neukölln starter bbox
 * (13.386–13.440 E, 52.466–52.493 N) — keep them inside the tile extent.
 * Chosen via density queries (trees / buildings / parking) + water + intersection.
 */
export type CompareLocation = {
  id: string
  label: string
  longitude: number
  latitude: number
  zoom: number
  note: string
}

export const COMPARE_LOCATIONS: CompareLocation[] = [
  {
    id: 'intersection',
    label: 'Intersection',
    longitude: 13.4235,
    latitude: 52.4771,
    zoom: 18,
    note: 'Herrfurthstraße — red cycle lane + nearby playground',
  },
  {
    id: 'dense-trees',
    label: 'Dense trees',
    longitude: 13.412,
    latitude: 52.484,
    zoom: 18,
    note: 'Hasenheide — highest tree count in a 0.002° cell',
  },
  {
    id: 'dense-housing',
    label: 'Dense housing',
    longitude: 13.429,
    latitude: 52.477,
    zoom: 17,
    note: 'Schillerkiez — highest building count in a 0.002° cell',
  },
  {
    id: 'parking-street',
    label: 'Residential street',
    longitude: 13.4265,
    latitude: 52.476,
    zoom: 19,
    note: 'Weisestraße — kerbs, parking, street furniture at overzoom',
  },
  {
    id: 'playground',
    label: 'Playground',
    longitude: 13.42956,
    latitude: 52.47692,
    zoom: 18,
    note: 'Largest playground polygon — sand, equipment, fences',
  },
  {
    id: 'courtyard-furniture',
    label: 'Courtyard furniture',
    longitude: 13.42672,
    latitude: 52.47793,
    zoom: 19,
    note: 'Waste-disposal enclosures — small polygons with QGIS drop shadows',
  },
  {
    id: 'sett-street',
    label: 'Sett street',
    longitude: 13.42607,
    latitude: 52.47511,
    zoom: 20,
    note: 'Sett carriageway (direction 260°) — texture scale and rotation at overzoom',
  },
  {
    id: 'park-water',
    label: 'Park / water / pitches',
    longitude: 13.4168,
    latitude: 52.4798,
    zoom: 17,
    note: 'Hasenheide pond and sports pitches',
  },
]

export type CompareMode = 'side-by-side' | 'swipe' | 'blend'

export const COMPARE_MODES: { id: CompareMode; label: string }[] = [
  { id: 'side-by-side', label: 'Side by side' },
  { id: 'swipe', label: 'Swipe' },
  { id: 'blend', label: 'Blend' },
]

/** Named compare spot, or `undefined` when none / unknown id. */
export function findLocation(
  id: string | null | undefined,
): CompareLocation | undefined {
  if (id == null || id === '') return undefined
  return COMPARE_LOCATIONS.find((l) => l.id === id)
}

export function locationById(id: string | null | undefined): CompareLocation {
  return findLocation(id) ?? COMPARE_LOCATIONS[0]!
}

/** Approx. ground distance (m) between map center and a compare location. */
export function metersFromLocation(
  map: { lat: number; lng: number },
  loc: CompareLocation,
): number {
  const dLat = (map.lat - loc.latitude) * 111_000
  const dLng =
    (map.lng - loc.longitude) *
    111_000 *
    Math.cos((map.lat * Math.PI) / 180)
  return Math.hypot(dLat, dLng)
}

/** Clear the location select when the camera has left the named spot. */
export const LOCATION_CLEAR_METERS = 350
export const LOCATION_CLEAR_ZOOM_DELTA = 1.5

export function isNearCompareLocation(
  map: { lat: number; lng: number; zoom: number },
  loc: CompareLocation,
): boolean {
  if (Math.abs(map.zoom - loc.zoom) > LOCATION_CLEAR_ZOOM_DELTA) return false
  return metersFromLocation(map, loc) <= LOCATION_CLEAR_METERS
}

export function modeById(id: string | null | undefined): CompareMode {
  if (id === 'swipe' || id === 'blend' || id === 'side-by-side') return id
  return 'side-by-side'
}

/** Compare panes that can be toggled on/off. */
export type ComparePaneId = 'qgis' | 'rust' | 'vector'

export const COMPARE_PANES: { id: ComparePaneId; label: string }[] = [
  { id: 'qgis', label: 'QGIS' },
  { id: 'rust', label: 'Rust' },
  { id: 'vector', label: 'Vector' },
]

/** Styles of the Rust renderer, one tile folder each (`scripts/render-preview-tiles.sh`). */
export const RUST_STYLES = [
  { id: 'full-approx', label: 'QGIS port' },
  { id: 'la-cars', label: 'Landscape plan' },
  { id: 'ink-cars', label: 'Fantasy ink map' },
  { id: 'bold', label: 'Bold lines' },
] as const

export type RustStyleId = (typeof RUST_STYLES)[number]['id']

export function rustStyleFromParam(raw: string | null | undefined): RustStyleId {
  return RUST_STYLES.find((s) => s.id === raw)?.id ?? 'full-approx'
}

export type ComparePanes = Record<ComparePaneId, boolean>

export const DEFAULT_COMPARE_PANES: ComparePanes = {
  qgis: true,
  rust: true,
  vector: true,
}

/** Parse `?panes=qgis,rust,vector` (comma-separated). Empty/invalid → all on. */
export function panesFromParam(raw: string | null | undefined): ComparePanes {
  if (raw == null || raw.trim() === '') return { ...DEFAULT_COMPARE_PANES }
  const set = new Set(
    raw
      .split(',')
      .map((s) => s.trim().toLowerCase())
      .filter(Boolean),
  )
  if (set.size === 0) return { ...DEFAULT_COMPARE_PANES }
  const next: ComparePanes = { qgis: false, rust: false, vector: false }
  for (const id of COMPARE_PANES) {
    if (set.has(id.id)) next[id.id] = true
  }
  // Keep at least one pane visible.
  if (!next.qgis && !next.rust && !next.vector) return { ...DEFAULT_COMPARE_PANES }
  return next
}

export function panesToParam(panes: ComparePanes): string {
  return COMPARE_PANES.filter((p) => panes[p.id])
    .map((p) => p.id)
    .join(',')
}
