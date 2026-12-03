// One-shot diagnostic #4: EXACT mirror of the suite's plugin-004 body with dumps.
import { chromium } from '@playwright/test';

const base = process.env.PORTAL_URL || 'http://127.0.0.1:3003';
const browser = await chromium.launch();
const context = await browser.newContext();
const page = await context.newPage();
await page.addInitScript(() => localStorage.setItem('i18nextLng', 'en'));

const dump = (tag) => page.evaluate((t) => ({
  tag: t,
  disabled: localStorage.getItem('openan-disabled-plugins'),
  url: location.pathname,
  navHasRegistry: [...document.querySelectorAll('nav button')].some((b) => b.textContent.trim() === 'Registry Center'),
}), tag);

const dumpLog = [];
const dumpNow = async (tag) => { const d = await dump(tag); dumpLog.push(d); console.log(JSON.stringify(d)); };

await page.goto(base + '/');
await page.locator('input[autocomplete="username"]').fill('admin');
await page.locator('input[autocomplete="current-password"]').fill('FitLocal#2026');
await page.getByRole('button', { name: 'Enter', exact: true }).click();
await page.getByRole('button', { name: 'Logout', exact: true }).waitFor({ timeout: 30000 });
await dumpNow('after-login');

await page.getByRole('button', { name: 'Settings', exact: true }).click();
await page.getByRole('button', { name: 'Plugin Management', exact: true }).click();
const overlay = page.locator('div.fixed.inset-0');
await dumpNow('dialog-open');
const row = overlay.locator('div.rounded-xl').filter({ hasText: 'registry-center' }).first();
await row.getByRole('button', { name: 'Disable', exact: true }).click();
await row.getByRole('button', { name: 'Enable', exact: true }).waitFor({ timeout: 5000 });
await dumpNow('after-disable');
await overlay.getByRole('button', { name: 'Close', exact: true }).click();
await dumpNow('after-close');

await page.goto(base + '/registry');
await page.waitForTimeout(3000);
await dumpNow('after-goto-registry');
console.log('--- full log ---');
for (const d of dumpLog) console.log(JSON.stringify(d));
await browser.close();
