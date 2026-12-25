import type { Map as MapLibre } from 'maplibre-gl'

const nextFrame = () => new Promise<number>((resolve) => requestAnimationFrame(resolve))
const median = (values: number[]) => values.sort((a, b) => a - b)[Math.floor(values.length / 2)]!

/** Time of one complete frame, CPU and GPU: reading a pixel waits until the GPU is done. */
export async function msPerFrame(map: MapLibre, frames = 40) {
  const gl = map.getCanvas().getContext('webgl2')!
  const pixel = new Uint8Array(4)
  const times: number[] = []
  for (let i = 0; i < frames; i++) {
    await nextFrame()
    const start = performance.now()
    map.redraw()
    gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel)
    times.push(performance.now() - start)
  }
  return median(times)
}

/** Frames per second while the map moves for 1.5 seconds. */
export async function frameRate(map: MapLibre, duration = 1500) {
  const center = map.getCenter()
  let frames = 0
  let moving = true
  const start = performance.now()
  map.once('moveend', () => (moving = false))
  map.panBy([400, 150], { duration, easing: (t) => t, essential: true })
  while (moving && performance.now() - start < 2 * duration) {
    await nextFrame()
    frames++
  }
  const fps = Math.round((frames * 1000) / (performance.now() - start))
  map.jumpTo({ center })
  return fps
}
