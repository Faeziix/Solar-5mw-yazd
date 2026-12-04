import { defineConfig } from 'vite';
import { fileURLToPath } from 'node:url';

// host: true listens on the LAN too. Two pages: the 3D model and the drawing set.
export default defineConfig({
  base: './',
  server: { host: true, port: 5180 },
  preview: { host: true, port: 4180 },
  build: {
    target: 'es2022',
    chunkSizeWarningLimit: 900,
    rollupOptions: {
      input: {
        main: fileURLToPath(new URL('./index.html', import.meta.url)),
        drawings: fileURLToPath(new URL('./drawings.html', import.meta.url)),
      },
    },
  },
});
