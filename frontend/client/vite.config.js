import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// The backend (backend/main.py) serves exactly three static files from
// frontend/: index.html, app.js and theme.css. It has no catch-all route, so
// the build here is pinned to those three filenames (single JS bundle, single
// CSS file, no hashed chunks) rather than Vite's default hashed-asset layout.
// `npm run build` writes to dist/ and postbuild.mjs copies the three files up
// into frontend/ — the backend never has to change.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': 'http://127.0.0.1:8000',
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    cssCodeSplit: false,
    rollupOptions: {
      output: {
        entryFileNames: 'app.js',
        chunkFileNames: 'app.js',
        assetFileNames: (info) =>
          info.name && info.name.endsWith('.css') ? 'theme.css' : 'assets/[name][extname]',
        inlineDynamicImports: true,
      },
    },
  },
});
