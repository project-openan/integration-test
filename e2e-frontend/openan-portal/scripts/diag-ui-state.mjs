// One-shot diagnostic #2: language switch, theme toggle, cookie headers.
import { chromium } from '@playwright/test';

const base = process.env.PORTAL_URL || 'http://127.0.0.1:3003';
const browser = await chromium.launch();
const context = await browser.newContext();
const page = await context.newPage();
await page.addInitScript(() => localStorage.setItem('i18nextLng', 'en'));

const events = [];
page.on('response', (r) => {
  if (/agent-cards\/manage|workflows/.test(r.url())) events.push(`[resp ${r.status()}] ${r.url().replace(base, '')}`);
});
page.on('request', (req) => {
  if (/agent-cards\/manage/.test(req.url())) {
    const syncCookie = req.headers()['cookie'];
    events.push(`[req sync-cookie=${syncCookie ? syncCookie.slice(0, 40) : 'NONE'}] ${req.url().replace(base, '')}`);
    void req.allHeaders().then((h) => {
      events.push(`[req allHeaders-cookie=${h['cookie'] ? h['cookie'].slice(0, 40) : 'NONE'}]`);
    });
  }
});

await page.goto(base + '/');
await page.locator('input[autocomplete="username"]').fill('admin');
await page.locator('input[autocomplete="current-password"]').fill('FitLocal#2026');
await page.getByRole('button', { name: 'Enter', exact: true }).click();
await page.getByRole('button', { name: 'Logout', exact: true }).waitFor({ timeout: 30000 });

// theme toggle
await page.locator('nav button').filter({ has: page.locator('svg.lucide-sun, svg.lucide-moon') }).click();
await page.waitForTimeout(400);
const t1 = await page.evaluate(() => ({ dark: document.documentElement.classList.contains('dark'), theme: localStorage.getItem('theme') }));
console.log('after theme toggle:', JSON.stringify(t1));

// language switch
await page.getByRole('button', { name: '中', exact: true }).click();
await page.waitForTimeout(600);
const l1 = await page.evaluate(() => ({
  lng: localStorage.getItem('i18nextLng'),
  settingsLabel: document.querySelector('button[aria-label]')?.getAttribute('aria-label'),
  zhBtnCount: [...document.querySelectorAll('button')].filter((b) => b.textContent.trim() === '中').length,
}));
console.log('after 中 click:', JSON.stringify(l1));
await page.getByRole('button', { name: '设置', exact: true }).waitFor({ timeout: 5000 }).then(() => console.log('设置 button: FOUND')).catch(() => console.log('设置 button: NOT FOUND'));

await browser.close();
