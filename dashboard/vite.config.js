import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [react()],
  server: { port: 5174 },
  // O three.js, só carregado no digital twin, tem sozinho mais do que o limite de aviso.
  build: { chunkSizeWarningLimit: 1100 },
})
