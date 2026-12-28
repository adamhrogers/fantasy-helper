// The browser check: the built app and the real API on made-up data, opened the way a phone opens
// it. `npm run e2e`, with FH_TEST_DATABASE_URL set (see .claude/skills/verify/SKILL.md, step 6).
import { defineConfig, devices } from '@playwright/test';

const api = 'http://localhost:8010';
const app = 'http://localhost:5183'; // the one address the demo API accepts the app from

// Safari is what the app is used on. It needs its own download (`npx playwright install webkit`),
// so it runs where that is done (CI) and Chromium runs everywhere.
const safari = Boolean(process.env.E2E_SAFARI);

const OPEN_TIME = '**/open-time.spec.ts';

export default defineConfig({
  testDir: 'e2e',
  outputDir: 'test-results',
  forbidOnly: Boolean(process.env.CI),
  retries: 0, // a check that passes on the second try has still seen something wrong
  workers: 2,
  reporter: process.env.CI ? [['github'], ['list']] : 'list',
  use: { baseURL: app, serviceWorkers: 'block', screenshot: 'only-on-failure', actionTimeout: 10_000 },
  projects: [
    { name: 'chromium', testIgnore: OPEN_TIME, use: { ...devices['iPhone 13'], defaultBrowserType: 'chromium' } },
    ...(safari ? [{ name: 'safari', testIgnore: OPEN_TIME, use: devices['iPhone 13'] }] : []),
    // On its own, after the others: a busy computer would make the app look slow.
    {
      name: 'open time',
      testMatch: OPEN_TIME,
      dependencies: ['chromium', ...(safari ? ['safari'] : [])],
      workers: 1,
      use: { ...devices['iPhone 13'], defaultBrowserType: 'chromium' },
    },
  ],
  webServer: [
    {
      command: 'uv run python .claude/skills/verify/demo.py serve',
      cwd: '..',
      env: { PYTHONPATH: '.' },
      url: `${api}/livez`,
      timeout: 60_000,
      reuseExistingServer: false,
    },
    {
      command: 'npx vite build && npx vite preview --port 5183 --strictPort --host localhost',
      env: { VITE_API_URL: api, VITE_SUPABASE_URL: api, VITE_SUPABASE_PUBLISHABLE_KEY: 'demo' },
      url: app,
      timeout: 60_000,
      reuseExistingServer: false,
    },
  ],
});
