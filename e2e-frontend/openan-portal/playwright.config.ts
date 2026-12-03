import { defineConfig } from '@playwright/test';

// FIT suite for openan-portal (docs/plans/26-winter/openan-portal-test-plan.md §6).
// Runs against the deployed portal entry (release image, container port 8080);
// no local web server is started and no backend is mocked. Negative cases use
// per-test request interception, removed before the test ends.
//
// Required environment (see e2e/.env.template): PORTAL_URL, PORTAL_ADMIN_USER,
// PORTAL_ADMIN_PASSWORD. Optional: REGISTRY_API_URL, REGISTRY_CLIENT_CERT/KEY,
// PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH, PLAYWRIGHT_WORKERS.

const chromiumExecutable = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH;

export default defineConfig({
  testDir: '.',
  testMatch: 'test-*.spec.ts',
  timeout: 90_000,
  expect: { timeout: 10_000 },
  fullyParallel: true,
  workers: process.env.PLAYWRIGHT_WORKERS ? Number(process.env.PLAYWRIGHT_WORKERS) : 2,
  retries: 0,
  reporter: [['list'], ['html', { open: 'never' }]],
  outputDir: 'test-results',
  use: {
    baseURL: process.env.PORTAL_URL,
    viewport: { width: 1366, height: 768 },
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
    actionTimeout: 15_000,
    navigationTimeout: 30_000,
    ignoreHTTPSErrors: true,
    ...(chromiumExecutable ? { launchOptions: { executablePath: chromiumExecutable } } : {}),
  },
  projects: [{ name: 'chromium', use: { browserName: 'chromium' } }],
});
