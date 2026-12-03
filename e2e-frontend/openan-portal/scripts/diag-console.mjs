// One-shot diagnostic #7: console/pageerror + manual fetch probe under 500 interception.
import { chromium } from '@playwright/test';

const base = process.env.PORTAL_URL || 'http://127.0.0.1:3003';
const browser = await chromium.launch();
const context = await browser.newContext();
const page = await context.newPage();
await page.addInitScript(() => localStorage.setItem('i18nextLng', 'en'));

const logs = [];
page.on('console', (m) => { if (m.type() === 'error' || m.type() === 'warning') logs.push(`[console.${m.type()}] ${m.text().slice(0, 180)}`); });
page.on('pageerror', (e) => logs.push(`[pageerror] ${String(e).slice(0, 200)}`));

await page.goto(base + '/');
await page.locator('input[autocomplete="username"]').fill('admin');
await page.locator('input[autocomplete="current-password"]').fill('FitLocal#2026');
await page.getByRole('button', { name: 'Enter', exact: true }).click();
await page.getByRole('button', { name: 'Logout', exact: true }).waitFor({ timeout: 30000 });

await page.route('**/api/registry-center/**', (route) =>
  route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: 'x' }) }));
await page.reload();
await page.getByText('Total Agents', { exact: true }).waitFor({ timeout: 15000 });
await page.waitForTimeout(1500);

// Direct probe: what does the same URL return from INSIDE the page?
const probe = await page.evaluate(async () => {
  const resp = await fetch('/api/registry-center/rest/v1/registry-center/agent-cards/manage', { credentials: 'include' });
  return { status: resp.status, bodyHead: (await resp.text()).slice(0, 80) };
});
console.log('in-page fetch probe:', JSON.stringify(probe));

// Is the registry plugin's portal api instance present? Check the portal context api via a hook is hard;
// instead check whether the toast state ever got set by scanning React fiber? Too deep — check body for
// any element with fixed bottom positioning (toast anchor):
const domProbe = await page.evaluate(() => ({
  toastEl: !!document.querySelector('.animate-toast'),
  fixedBottomEls: [...document.querySelectorAll('body > *')].map((e) => e.className && String(e.className).slice(0, 60)).slice(-4),
  i18next: localStorage.getItem('i18nextLng'),
}));
console.log('dom probe:', JSON.stringify(domProbe));
console.log('--- console/pageerror captured ---');
for (const l of logs.slice(0, 12)) console.log(l);
await browser.close();
