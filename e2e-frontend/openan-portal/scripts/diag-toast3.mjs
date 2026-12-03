// One-shot diagnostic #8: trigger manage-500 via route SWITCH (no reload).
import { chromium } from '@playwright/test';

const base = process.env.PORTAL_URL || 'http://127.0.0.1:3003';
const browser = await chromium.launch();
const context = await browser.newContext();
const page = await context.newPage();
await page.addInitScript(() => localStorage.setItem('i18nextLng', 'en'));

const logs = [];
page.on('console', (m) => { if (m.type() === 'error') logs.push(`[err] ${m.text().slice(0, 120)}`); });

await page.goto(base + '/');
await page.locator('input[autocomplete="username"]').fill('admin');
await page.locator('input[autocomplete="current-password"]').fill('FitLocal#2026');
await page.getByRole('button', { name: 'Enter', exact: true }).click();
await page.getByRole('button', { name: 'Logout', exact: true }).waitFor({ timeout: 30000 });
await page.getByText('Total Agents', { exact: true }).waitFor({ timeout: 15000 });

await page.route('**/api/registry-center/**', (route) =>
  route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: 'x' }) }));

// switch to orchestration and back → registry remounts → fetchData fails
await page.locator('nav').getByRole('button', { name: 'Orchestration Center', exact: true }).click();
await page.waitForTimeout(500);
await page.locator('nav').getByRole('button', { name: 'Registry Center', exact: true }).click();
await page.getByText('Total Agents', { exact: true }).waitFor({ timeout: 15000 });

let seen = false;
for (let i = 0; i < 25; i++) {
  const hit = await page.evaluate(() => {
    const el = document.querySelector('.animate-toast');
    return el ? el.textContent : null;
  });
  if (hit !== null) { console.log(`toast at ~${i * 150}ms:`, JSON.stringify(hit)); seen = true; break; }
  await page.waitForTimeout(150);
}
if (!seen) {
  const probe = await page.evaluate(async () => {
    const r = await fetch('/api/registry-center/rest/v1/registry-center/agent-cards/manage', { credentials: 'include' });
    return r.status;
  });
  console.log('toast never rendered; in-page probe status:', probe);
  console.log('console errors:', JSON.stringify(logs.slice(0, 6)));
}
await browser.close();
