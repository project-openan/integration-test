import { expect, type Page } from '@playwright/test';
import { en, registryApp } from './locales';

/**
 * Shared UI locators/assertions for the portal shell and mounted sub-apps.
 */

export const DISABLED_PLUGINS_KEY = 'openan-disabled-plugins';
export const I18N_KEY = 'i18nextLng';
export const THEME_KEY = 'theme';

/**
 * addInitScript runs on EVERY navigation — seeding/cleanup helpers therefore
 * guard themselves with a sessionStorage marker so they only apply to the
 * FIRST document of the tab and never clobber state a test mutates later
 * (e.g. the i18nextLng a language-switch case asserts after reload).
 */

/** Seed i18nextLng=en on the first document of the tab only. */
export function seedEnglish(page: Page): void {
  page.addInitScript(() => {
    if (sessionStorage.getItem('__fit_seed_lng__')) return;
    sessionStorage.setItem('__fit_seed_lng__', '1');
    localStorage.setItem('i18nextLng', 'en');
  });
}

/** Remove a localStorage key on the first document of the tab only. */
export function cleanStorageOnce(page: Page, key: string): void {
  page.addInitScript((k) => {
    if (sessionStorage.getItem(`__fit_clean_${k}__`)) return;
    sessionStorage.setItem(`__fit_clean_${k}__`, '1');
    localStorage.removeItem(k);
  }, key);
}

export const mainArea = (page: Page): ReturnType<Page['locator']> => page.locator('main');

export const alertBanners = (page: Page): ReturnType<Page['getByRole']> => page.getByRole('alert');

/** ErrorBoundary fallback (portal/src/components/error_boundary/index.jsx L45). */
export async function expectNoPluginBoundary(page: Page): Promise<void> {
  await expect(alertBanners(page)).toHaveCount(0);
  await expect(page.getByText('Plugin Error', { exact: true })).toHaveCount(0);
}

/** Header theme toggle: the nav button carrying the Sun/Moon icon. */
export function themeToggle(page: Page): ReturnType<Page['locator']> {
  return page.locator('nav button').filter({
    has: page.locator('svg.lucide-sun, svg.lucide-moon'),
  });
}

export function langButton(page: Page, which: 'zh' | 'en'): ReturnType<Page['getByRole']> {
  return page.getByRole('button', { name: which === 'zh' ? '中' : 'EN', exact: true });
}

/** dark class + colorScheme + localStorage theme (ThemeContext.jsx L28-39). */
export async function expectTheme(page: Page, dark: boolean): Promise<void> {
  const state = await page.evaluate(() => ({
    darkClass: document.documentElement.classList.contains('dark'),
    colorScheme: document.documentElement.style.colorScheme,
    stored: localStorage.getItem('theme'),
  }));
  expect(state.darkClass, `html.dark class must be ${dark ? 'present' : 'absent'}`).toBe(dark);
  expect(state.colorScheme, 'documentElement.style.colorScheme must follow the theme').toBe(dark ? 'dark' : 'light');
  expect(state.stored, 'localStorage theme must match the rendered theme').toBe(dark ? 'dark' : 'light');
}

export async function localStorageValue(page: Page, key: string): Promise<string | null> {
  return page.evaluate((k) => localStorage.getItem(k), key);
}

export async function disabledPluginIds(page: Page): Promise<string[]> {
  const raw = await localStorageValue(page, DISABLED_PLUGINS_KEY);
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

/** The orchestration sub-app welcome heading (workflow-designer h2, L381-383). */
export function orchestrationHeading(page: Page): ReturnType<Page['getByRole']> {
  return page
    .getByRole('heading', { name: 'orchestration.build_workflow' })
    .or(page.getByRole('heading', { name: 'Build Workflow' }));
}

/**
 * One registry stats card (registry-center-web StatsCard, L90-124): the label
 * (registry.stats_total) and its theme-dependent computed style.
 */
export const statsCard = (page: Page, labelText: string): ReturnType<Page['locator']> =>
  page.locator('main div.rounded-2xl').filter({ hasText: labelText });

/** Computed style of an element as rgb(...) strings (StatsCard dark/light branches). */
export async function inlineStyle(
  page: Page,
  locator: ReturnType<Page['locator']>,
): Promise<{ background: string; borderColor: string }> {
  return locator.evaluate((el) => {
    const computed = getComputedStyle(el);
    return { background: computed.backgroundColor, borderColor: computed.borderColor };
  });
}

export { en, registryApp };
