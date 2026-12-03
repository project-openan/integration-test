// One-shot diagnostic #3: plugin-004 disable flow with localStorage dumps.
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

const dump = () => page.evaluate(() => ({
  disabled: localStorage.getItem('openan-disabled-plugins'),
  nav: [...document.querySelectorAll('nav button')].map((b) => b.textContent.trim()).slice(0, 12),
  url: location.pathname,
}));

await page.getByRole('button', { name: 'Settings', exact: true }).click();
await page.getByRole('button', { name: 'Plugin Management', exact: true }).click();
const overlay = page.locator('div.fixed.inset-0');
const row = overlay.locator('div.rounded-xl').filter({ hasText: 'registry-center' }).first();
await row.getByRole('button', { name: 'Disable', exact: true }).click();
await row.getByRole('button', { name: 'Enable', exact: true }).waitFor({ timeout: 5000 });
console.log('after disable:', JSON.stringify(await dump()));

await overlay.getByRole('button', { name: 'Close', exact: true }).click();
await page.waitForTimeout(300);
console.log('after close:', JSON.stringify(await dump()));

await page.goto(base + '/registry');
await page.waitForTimeout(2500);
console.log('after goto /registry:', JSON.stringify(await dump()));
await browser.close();
