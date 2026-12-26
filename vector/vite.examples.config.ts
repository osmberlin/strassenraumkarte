import { defineConfig } from 'vite'

/** Only the example pages, without the map and its tiles (`scripts/build-examples.ts`). */
export default defineConfig({
  publicDir: false,
  build: {
    target: 'es2022',
    outDir: 'dist-examples',
    rollupOptions: { input: ['features.html', 'stamen.html'] },
  },
})
