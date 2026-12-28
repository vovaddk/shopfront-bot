import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

export default defineConfig({
  base: '/app/',
  plugins: [react()],
  build: { target: 'es2022', assetsInlineLimit: 0 },
  server: { proxy: { '/api': process.env.SHOPFRONT_DEV_API ?? 'http://127.0.0.1:8080' } },
  test: { include: ['test/**/*.test.{ts,tsx}'], environment: 'jsdom' },
})
