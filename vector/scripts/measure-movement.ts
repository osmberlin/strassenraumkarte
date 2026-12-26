/**
 * Frame rate while the map moves, and the time of one complete frame, at some compare locations.
 *
 * Usage: `bun run dev`, then `bun run scripts/measure-movement.ts [location,…]`
 * (1440 × 900 at device pixel ratio 2, three runs per location, the median counts).
 */
import { chromium } from 'playwright'
import type { Map as MapLibre } from 'maplibre-gl'

import { shotLocations } from './shot-locations'

const BASE = process.env.PREVIEW_URL ?? 'http://127.0.0.1:5177'
const wanted = (process.argv[2] ?? 'intersection,dense-housing,playground').split(',')

const browser = await chromium.launch({ args: ['--use-angle=metal', '--ignore-gpu-blocklist'] })
const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 })
for (const loc of shotLocations().filter((l) => wanted.includes(l.id))) {
  await page.goto(`${BASE}/?map=${loc.zoom}/${loc.latitude}/${loc.longitude}`)
  await page.waitForFunction(() => (window as unknown as { __mainMap?: MapLibre }).__mainMap?.isStyleLoaded(), undefined, { timeout: 60_000 })
  await page.waitForTimeout(3000)
  const result = await page.evaluate(async () => {
    const map = (window as unknown as { __mainMap: MapLibre }).__mainMap
    const nextFrame = () => new Promise<number>((resolve) => requestAnimationFrame(resolve))
    const median = (values: number[]) => values.sort((a, b) => a - b)[Math.floor(values.length / 2)]!
    const center = map.getCenter()
    const rates: number[] = []
    const longest: number[] = []
    // The first pan loads the tiles around the start and is not counted.
    for (let run = 0; run < 4; run++) {
      const duration = 2000
      let moving = true
      map.once('moveend', () => (moving = false))
      const start = performance.now()
      let last = await nextFrame()
      let frames = 0
      let worst = 0
      map.panBy([400, 150], { duration, easing: (t) => t, essential: true })
      while (moving && performance.now() - start < 2 * duration) {
        const now = await nextFrame()
        worst = Math.max(worst, now - last)
        last = now
        frames++
      }
      if (run > 0) {
        rates.push((frames * 1000) / (performance.now() - start))
        longest.push(worst)
      }
      map.jumpTo({ center })
      await new Promise((resolve) => setTimeout(resolve, 1500))
    }
    const gl = map.getCanvas().getContext('webgl2')!
    const pixel = new Uint8Array(4)
    const times: number[] = []
    for (let i = 0; i < 20; i++) {
      await nextFrame()
      const start = performance.now()
      map.redraw()
      gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel)
      times.push(performance.now() - start)
    }
    return { fps: median(rates), longest: median(longest), still: median(times) }
  })
  console.log(`${loc.id.padEnd(20)} ${result.fps.toFixed(0).padStart(3)} fps moving   longest frame ${result.longest.toFixed(0).padStart(4)} ms   full frame at rest ${result.still.toFixed(1)} ms`)
}
await browser.close()
