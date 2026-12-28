import { defineConfig, devices } from '@playwright/test'

const port = Number(process.env.DEMO_PORT ?? 8090)

/** The real service with a stand-in Telegram and a shop in memory. Needs PostgreSQL. */
export default defineConfig({
  testDir: 'e2e',
  fullyParallel: true,
  workers: 2,
  forbidOnly: Boolean(process.env.CI),
  reporter: process.env.CI ? [['list'], ['html', { open: 'never' }]] : 'list',
  timeout: 30_000,
  expect: { timeout: 10_000 },
  use: { baseURL: `http://127.0.0.1:${port}`, trace: 'retain-on-failure' },
  projects: [
    { name: 'android', use: { ...devices['Pixel 7'] } },
    { name: 'iphone', use: { ...devices['iPhone 15'] } },
  ],
  webServer: {
    command: `uv run --frozen python -m scripts.demo --port ${port}`,
    cwd: '..',
    url: `http://127.0.0.1:${port}/`,
    timeout: 120_000,
  },
})
