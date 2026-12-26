/** The compare locations, or other places: `SHOT_AT="name=zoom/lat/lng;name2=…"`. */
import { COMPARE_LOCATIONS, type CompareLocation } from '../locations'

export const shotLocations = (): CompareLocation[] =>
  process.env.SHOT_AT?.split(';').map((part) => {
    const [id, map] = part.split('=') as [string, string]
    const [zoom, latitude, longitude] = map.split('/').map(Number) as [number, number, number]
    return { id, label: id, zoom, latitude, longitude, note: '' }
  }) ?? COMPARE_LOCATIONS
