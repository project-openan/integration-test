// One-shot diagnostic #5: subapp-007 toast timing under 500 interception.
import { chromium } from '@playwright/test';

const base = process.env.PORTAL_URL || 'http://127.0.0.1:3003';
const browser = await chromium.launch();
const context = await browser.newContext();
const page = await context.newPage();
await page.addInitScript(() => localStorage.setItem('i18nextLng', 'en'));

const net = [];
page.on('response', (r) => {
  if (/agent-cards\/manage|agents\/health/.test(r.url())) net.push(`[${r.status()}] ${r.url().replace(base, '')}`);
});

await page.goto(base + '/');
await page.locator('input[autocomplete="username"]').fill('admin');
await page.locator('input[autocomplete="current-password"]').fill('FitLocal#2026');
await page.getByRole('button', { name: 'Enter', exact: true }).click();
await page.getByRole('button', { name: 'Logout', exact: true }).waitFor({ timeout: 30000 });

await page.route('**/api/registry-center/**', (route) =>
  route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: 'injected 500' }) }));
await page.reload();
const t0 = Date.now();
// sample every 150ms for 8s
let seenToast = false;
for (let i = 0; i < 55; i++) {
  const has = await page.getByText('Failed to load agents.', { exact: true }).count();
  if (has > 0 && !seenToast) { console.log(`toast FIRST VISIBLE at t+${Date.now() - t0}ms`); seenToast = true; }
  if (seenToast && has === 0) { console.log(`toast GONE at t+${Date.now() - t0}ms`); break; }
  await page.waitForTimeout(150);
}
if (!seenToast) console.log(`toast NEVER appeared within ${Date.now() - t0}ms`);
console.log('network:'); for (const n of net) console.log(' ', n);
const bodyText = await page.evaluate(() => document.body.innerText.slice(0, 400));
console.log('body text tail:', JSON.stringify(bodyText.slice(-200)));
await browser.close();
