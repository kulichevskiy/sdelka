import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import path from 'path'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: { '@': path.resolve(__dirname, './src') },
  },
  server: {
    port: 5173,
    // /mcp — тот же бэкенд: адрес из блока «Подключить AI-агента» должен работать и в разработке
    proxy: { '/api': 'http://localhost:8000', '/mcp': 'http://localhost:8000' },
  },
})
