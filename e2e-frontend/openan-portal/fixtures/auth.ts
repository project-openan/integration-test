import { expect, type APIRequestContext, type BrowserContext, type Page, type Request, type Response } from '@playwright/test';
import { en } from './locales';
export const AUTH_CHECK_URL = '/api/orchestrate/rest/v1/orchestrate/auth/check';
export const AUTH_LOGIN_URL = '/api/orchestrate/rest/v1/orchestrate/auth/login';
export const AUTH_LOGOUT_URL = '/api/orchestrate/rest/v1/orchestrate/auth/logout';
export const AUTH_USERS_URL = '/api/orchestrate/rest/v1/orchestrate/auth/users';
export const AUTH_REGISTER_URL = '/api/orchestrate/rest/v1/orchestrate/auth/register';

export interface AuthCheckData {
  auth_required: boolean;
  authenticated?: boolean;
  username?: string | null;
  role?: string | null;
  registration_enabled?: boolean;
  must_change_password?: boolean;
  [key: string]: unknown;
}

interface Envelope<T> {
  code?: number;
  message?: string;
  data?: T;
  detail?: string;
}

export async function authCheckVia(request: APIRequestContext, portalBase: string): Promise<{ status: number; data: AuthCheckData | undefined }> {
  const resp = await request.get(`${portalBase}${AUTH_CHECK_URL}`);
  const body = (await resp.json().catch(() => ({}))) as Envelope<AuthCheckData>;
  return { status: resp.status(), data: body.data };
}

export async function expectAuthenticated(request: APIRequestContext, portalBase: string, authenticated: boolean): Promise<AuthCheckData> {
  const { status, data } = await authCheckVia(request, portalBase);
  expect(status, 'auth/check must answer 200').toBe(200);
  expect(data?.authenticated, `auth/check must report authenticated=${authenticated}`).toBe(authenticated);
  return data as AuthCheckData;
}

/** The HttpOnly session cookie of the browser context, if present. */
export async function sessionToken(context: BrowserContext): Promise<string | undefined> {
  const cookie = (await context.cookies()).find((c) => c.name === 'session_token');
  return cookie?.value;
}

export async function expectSessionCookie(context: BrowserContext, present: boolean): Promise<void> {
  const token = await sessionToken(context);
  if (present) expect(token, 'session_token cookie must be present').toBeTruthy();
  else expect(token, 'session_token cookie must be cleared').toBeUndefined();
}

/**
 * Login through the login card (en locale). Resolves with the captured
 * POST /auth/login response (status + unwrapped data) so cases can assert on
 * username/role/cookie in the same step that submits the form.
 */
export async function loginViaUi(
  page: Page,
  username: string,
  password: string,
): Promise<{ status: number; data: Record<string, unknown> | undefined }> {
  const loginResponse = page.waitForResponse(
    (r) => r.url().includes(AUTH_LOGIN_URL) && r.request().method() === 'POST',
  );
  await page.locator('input[autocomplete="username"]').fill(username);
  await page.locator('input[autocomplete="current-password"]').fill(password);
  await page.getByRole('button', { name: en.loginButton, exact: true }).click();
  const resp = await loginResponse;
  const body = (await resp.json().catch(() => ({}))) as Envelope<Record<string, unknown>>;
  // Wait for the shell to replace the login card.
  await expect(page.getByRole('button', { name: en.logout, exact: true })).toBeVisible();
  return { status: resp.status(), data: body.data };
}

/** Assert the full-screen login card replaces the shell (no header nav). */
export async function expectLoginCard(page: Page): Promise<void> {
  await expect(page.locator('input[autocomplete="username"]')).toBeVisible();
  await expect(page.locator('input[autocomplete="current-password"]')).toBeVisible();
  await expect(page.getByRole('button', { name: en.loginButton, exact: true })).toBeVisible();
  await expect(page.locator('nav')).toHaveCount(0);
}

export async function logoutViaUi(page: Page): Promise<number> {
  const logoutResponse = page.waitForResponse(
    (r) => r.url().includes(AUTH_LOGOUT_URL) && r.request().method() === 'POST',
  );
  await page.getByRole('button', { name: en.logout, exact: true }).click();
  const resp = await logoutResponse;
  await expectLoginCard(page);
  return resp.status();
}

/** Open the header Settings dropdown (en locale). */
export async function openSettings(page: Page): Promise<void> {
  await page.getByRole('button', { name: en.navSettings, exact: true }).click();
}

/** Open the header Settings dropdown and click Plugin Management. */
export async function openPluginManager(page: Page): Promise<void> {
  await openSettings(page);
  // When any plugin is disabled the entry carries an active/total badge, so
  // the accessible name becomes "Plugin Management 7/8" — match by prefix.
  await page.getByRole('button', { name: new RegExp(`^${en.pluginManagerTitle}`) }).click();
  await expect(page.getByRole('heading', { name: en.pluginManagerTitle, exact: true })).toBeVisible();
}

export const nav = (page: Page): ReturnType<Page['locator']> => page.locator('nav');

export function navButton(page: Page, name: string): ReturnType<Page['getByRole']> {
  return nav(page).getByRole('button', { name, exact: true });
}

/** Collect response records for URLs matching `pattern` from the page. */
export interface CapturedResponse {
  url: string;
  status: number;
  method: string;
  headers: Record<string, string>;
  body: string | null;
}

export function captureResponses(page: Page, pattern: RegExp): { responses: CapturedResponse[]; stop: () => void } {
  const responses: CapturedResponse[] = [];
  const handler = (resp: Response): void => {
    if (!pattern.test(resp.url())) return;
    const record: CapturedResponse = {
      url: resp.url(),
      status: resp.status(),
      method: resp.request().method(),
      headers: resp.headers(),
      body: null,
    };
    responses.push(record);
    void resp.text().then((text) => { record.body = text; }).catch(() => { /* body unavailable (aborted) */ });
  };
  page.on('response', handler);
  return { responses, stop: () => page.off('response', handler) };
}

/** Cookie header attached to a captured request (session sharing assertions). */
export function captureRequestCookies(page: Page, pattern: RegExp): { cookies: string[]; stop: () => void } {
  const cookies: string[] = [];
  const handler = (req: Request): void => {
    if (!pattern.test(req.url())) return;
    // Sync headers() can miss Cookie (attached at the network layer);
    // allHeaders() is the reliable snapshot.
    void req.allHeaders().then((h) => {
      if (h['cookie'] !== undefined) cookies.push(h['cookie']);
    }).catch(() => { /* request gone */ });
  };
  page.on('request', handler);
  return { cookies, stop: () => page.off('request', handler) };
}

/** Context-level response capture: covers pages opened by the test too. */
export function captureContextResponses(context: BrowserContext, pattern: RegExp): { responses: CapturedResponse[]; stop: () => void } {
  const responses: CapturedResponse[] = [];
  const handler = (resp: Response): void => {
    if (!pattern.test(resp.url())) return;
    const record: CapturedResponse = {
      url: resp.url(),
      status: resp.status(),
      method: resp.request().method(),
      headers: resp.headers(),
      body: null,
    };
    responses.push(record);
    void resp.text().then((text) => { record.body = text; }).catch(() => { /* body unavailable */ });
  };
  context.on('response', handler);
  return { responses, stop: () => context.off('response', handler) };
}
