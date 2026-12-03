// One-shot diagnostic #6: capture the toast's actual rendered text.
import { chromium } from '@playwright/test';

const base = process.env.PORTAL_URL || 'http://127.0.0.1:3003';
const browser = await chromium.launch();
const context = await browser.newContext();
const page = await context.newPage();
await page.addInitScript(() => localStorage.setItem('i18nextLng', 'en'));

await page.goto(base + '/');
await page.locator('input[autocomplete="username"]').fill('admin');
await page.locator('input[autocomplete="current-password"]').fill('FitLocal#2026');
await page.getByRole('button', { name: 'Enter', exact: true }).click();
await page.getByRole('button', { name: 'Logout', exact: true }).waitFor({ timeout: 30000 });

await page.route('**/api/registry-center/**', (route) =>
  route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: 'x' }) }));
await page.reload();
for (let i = 0; i < 30; i++) {
  const hit = await page.evaluate(() => {
    const el = document.querySelector('.animate-toast');
    return el ? el.textContent : null;
  });
  if (hit !== null) {
    console.log(`toast element at ~${i * 150}ms:`, JSON.stringify(hit));
    break;
  }
  await page.waitForTimeout(150);
}
const finalBody = await page.evaluate(() => document.body.innerText.slice(0, 150));
console.log('body head:', JSON.stringify(finalBody));
await browser.close();
