import path from 'path'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  server: {
    // E2E SQLite WAL and uploaded files change during each request.
    watch: { ignored: ['**/test-results/**'] },
    proxy: {
      ...(process.env.AI_CAREER_UPLOAD_PROXY ? { '/api/attachments/uploads': process.env.AI_CAREER_UPLOAD_PROXY } : {}),
      '/api': {
        target: process.env.AI_CAREER_API_PROXY || 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
})
