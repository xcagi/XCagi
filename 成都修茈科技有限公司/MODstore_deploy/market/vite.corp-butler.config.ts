import { defineConfig } from 'vite'
import { materializeSiteBrand } from './scripts/materialize-site-brand.mjs'
import vue from '@vitejs/plugin-vue'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const corpOutDir = path.resolve(__dirname, '../../corp-butler')

// Vite copies market/public into the widget bundle, including the brand assets.
materializeSiteBrand()

export default defineConfig({
  plugins: [vue()],
  base: '/corp-butler/',
  resolve: {
    alias: {
      '@': path.resolve(__dirname, 'src'),
    },
  },
  build: {
    outDir: corpOutDir,
    emptyOutDir: true,
    assetsInlineLimit: 4096,
    rollupOptions: {
      input: path.resolve(__dirname, 'src/corp-butler/main.ts'),
      output: {
        entryFileNames: 'corp-butler.js',
        chunkFileNames: 'chunks/[name]-[hash].js',
        assetFileNames: (assetInfo) => {
          const name = assetInfo.name || ''
          if (name.endsWith('.css')) return 'corp-butler.css'
          return 'assets/[name]-[hash][extname]'
        },
      },
    },
  },
})
