// One-shot diagnostic: log every sub-app request URL after mounting /orchestration and /registry.
import { chromium } from '@playwright/test';

const base = process.env.PORTAL_URL || 'http://127.0.0.1:3003';
const user = process.env.PORTAL_ADMIN_USER || 'admin';
const pass = process.env.PORTAL_ADMIN_PASSWORD || 'FitLocal#2026';

const browser = await chromium.launch();
const context = await browser.newContext();
const page = await context.newPage();
await page.addInitScript(() => localStorage.setItem('i18nextLng', 'en'));

const seen = [];
page.on('response', (resp) => {
  const u = resp.url();
  if (/orchestrate|registry-center|agents\/health/.test(u) && !/plugin\.manifest|index\.js|index\.css/.test(u)) {
    seen.push(`[${resp.status()}] ${resp.request().method()} ${u.replace(base, '')}`);
  }
});
page.on('requestfailed', (req) => {
  const u = req.url();
  if (/orchestrate|registry-center|agents\/health/.test(u) && !/plugin\.manifest|index\.js|index\.css/.test(u)) {
    seen.push(`[FAILED:${req.failure()?.errorText}] ${req.method()} ${u.replace(base, '')}`);
  }
});

await page.goto(base + '/');
await page.locator('input[autocomplete="username"]').fill(user);
await page.locator('input[autocomplete="current-password"]').fill(pass);
await page.getByRole('button', { name: 'Enter', exact: true }).click();
await page.getByRole('button', { name: 'Logout', exact: true }).waitFor({ timeout: 30000 });

seen.length = 0;
await page.locator('nav').getByRole('button', { name: 'Orchestration Center', exact: true }).click();
await page.getByRole('heading', { name: /Build Workflow|orchestration.build_workflow/ }).first().waitFor({ timeout: 30000 });
await page.waitForTimeout(1500);
console.log('--- orchestration mount requests ---');
for (const s of seen) console.log(s);

seen.length = 0;
await page.locator('nav').getByRole('button', { name: 'Registry Center', exact: true }).click();
await page.getByText('Total Agents', { exact: true }).waitFor({ timeout: 30000 });
await page.waitForTimeout(2000);
console.log('--- registry mount requests ---');
for (const s of seen) console.log(s);

await browser.close();
