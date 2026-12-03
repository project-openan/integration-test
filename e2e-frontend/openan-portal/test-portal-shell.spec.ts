import { test, expect, request as playwrightRequest } from '@playwright/test';
import { caseLabels } from './fixtures/labels';
import { env } from './fixtures/env';
import { en, zh } from './fixtures/locales';
import {
  AUTH_CHECK_URL,
  AUTH_LOGOUT_URL,
  AUTH_REGISTER_URL,
  AUTH_USERS_URL,
  captureRequestCookies,
  captureResponses,
  expectAuthenticated,
  expectLoginCard,
  expectSessionCookie,
  loginViaUi,
  logoutViaUi,
  nav,
  openSettings,
  sessionToken,
} from './fixtures/auth';
import { I18N_KEY, THEME_KEY, cleanStorageOnce, expectTheme, langButton, localStorageValue, seedEnglish, themeToggle } from './fixtures/portal';

/**
 * Source CSV: docs/plans/26-winter/testcases-openan-portal.csv
 * Covered cases (9): FIT-openan-portal-portal-shell-001 .. -009
 *
 * Every test starts in a fresh browser context (no session_token cookie, no
 * localStorage) and seeds i18nextLng=en before the first navigation. Cleanup
 * steps restore the default state (en / dark, no session) and assert it.
 */

const COMPONENT_OC = 'orchestration-center';

const pathname = (page: import('@playwright/test').Page): string => new URL(page.url()).pathname;

test.describe('Portal shell —boot and authentication', {
  annotation: caseLabels('FIT-openan-portal-portal-shell-001', { priority: 'P0', execution: 'smoke', components: COMPONENT_OC }),
}, () => {
  test('FIT-openan-portal-portal-shell-001: load shell and show login card without a session @smoke', async ({ page }) => {
    await seedEnglish(page);
    const checkPromise = page.waitForResponse((r) => r.url().includes(AUTH_CHECK_URL));

    // Step 1 —open the entry and wait for the login card (see result 1)
    const docResponse = await page.goto('/');
    expect(docResponse?.status(), 'entry document must return 200').toBe(200);
    expect(docResponse?.headers()['content-type'], 'entry must be HTML').toContain('text/html');
    await expect(page).toHaveTitle('OpenAN Portal');
    await expect(page.locator('#root > *').first()).toBeVisible();

    // Step 2 —boot auth/check payload (see result 2)
    const check = await checkPromise;
    expect(check.status(), 'auth/check must return 200').toBe(200);
    const checkBody = (await check.json()) as { data?: Record<string, unknown> };
    expect(checkBody.data?.auth_required).toBe(true);
    expect(checkBody.data?.authenticated).toBe(false);

    // Step 3 —login card controls, no shell navigation, no plugin route (see result 3)
    await expectLoginCard(page);

    // Step 4 (cleanup) —clear cookies and localStorage, reload, re-check (see result 4)
    await page.evaluate(() => localStorage.clear());
    await page.context().clearCookies();
    const recheckPromise = page.waitForResponse((r) => r.url().includes(AUTH_CHECK_URL));
    await page.reload();
    const recheck = await recheckPromise;
    const recheckBody = (await recheck.json()) as { data?: Record<string, unknown> };
    expect(recheckBody.data?.authenticated).toBe(false);
    await expectLoginCard(page);
  });

  test('FIT-openan-portal-portal-shell-002: sign in and render nav from plugin manifests @smoke', async ({ page }) => {
    await seedEnglish(page);
    const { responses: manifestResponses } = captureResponses(page, /\/plugins\/([^/]+)\/plugin\.manifest\.json/);

    // Step 1 —submit admin credentials (see result 1)
    await page.goto('/');
    const login = await loginViaUi(page, env.adminUser(), env.adminPassword());
    expect(login.status, 'auth/login must return 200').toBe(200);
    expect(login.data?.username).toBe('admin');
    expect(login.data?.role).toBe('admin');
    const cookie = (await page.context().cookies()).find((c) => c.name === 'session_token');
    expect(cookie?.httpOnly, 'session_token cookie must be HttpOnly').toBe(true);

    // Step 2 —header navigation renders manifest-driven entries (see result 2)
    await expect(nav(page).getByRole('button', { name: 'Registry Center', exact: true })).toBeVisible();
    await expect(nav(page).getByRole('button', { name: 'Orchestration Center', exact: true })).toBeVisible();
    await expect(nav(page).getByRole('button', { name: 'AN Ontology', exact: true })).toBeVisible();
    await expect(page.locator('input[autocomplete="username"]')).toHaveCount(0);

    // Step 3 —one 200 manifest response per enabled bundle id (see result 3)
    const enabledIds = ['registry-center', 'orchestration-center', 'observation-center', 'virtual-showroom', 'an-ontology', 'scenario-showcase'];
    await expect
      .poll(
        () => enabledIds.filter((id) => manifestResponses.some((r) => r.url.endsWith(`/plugins/${id}/plugin.manifest.json`) && r.body !== null)).length,
        { message: 'every enabled manifest response body must be captured' },
      )
      .toBe(enabledIds.length);
    for (const id of enabledIds) {
      const record = manifestResponses.filter((r) => r.url.endsWith(`/plugins/${id}/plugin.manifest.json`));
      expect(record.length, `manifest of ${id} must be requested at least once`).toBeGreaterThanOrEqual(1);
      for (const r of record) {
        expect(r.status, `manifest of ${id} must return 200`).toBe(200);
        const body = JSON.parse(r.body ?? '{}') as { id?: string; version?: string };
        expect(body.id, 'manifest body id must equal the requested id').toBe(id);
        expect(body.version, 'manifest version must be non-empty').toBeTruthy();
      }
    }

    // Step 4 (cleanup) —logout revokes the server-side session (see result 4)
    const logoutStatus = await logoutViaUi(page);
    expect(logoutStatus, 'auth/logout must return 200').toBe(200);
    await expectAuthenticated(page.request, env.portalUrl(), false);
  });

  test('FIT-openan-portal-portal-shell-003: guard deep link until sign-in and resume the route @full', async ({ page }) => {
    await seedEnglish(page);
    const { responses: workflowResponses } = captureResponses(page, /\/(api\/orchestrate\/)?rest\/v1\/orchestrate\/workflows/);

    // Step 1 —request /orchestration without a session (see result 1)
    await page.goto('/orchestration');
    await expectLoginCard(page);
    expect(pathname(page), 'pathname must stay /orchestration').toBe('/orchestration');
    await expect(page.getByRole('heading', { name: 'orchestration.build_workflow' })).toHaveCount(0);
    await expect(page.getByRole('heading', { name: 'Build Workflow' })).toHaveCount(0);

    // Step 2 —sign in and resume the route (see result 2)
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    expect(pathname(page), 'pathname must still be /orchestration after login').toBe('/orchestration');
    await expect
      .poll(() => workflowResponses.some((r) => r.status === 200), { message: 'GET /rest/v1/orchestrate/workflows must return 200' })
      .toBe(true);

    // Step 3 (cleanup) —logout and request /orchestration again (see result 3)
    await logoutViaUi(page);
    const { cookies: workflowRequestCookies, stop } = captureRequestCookies(page, /\/(api\/orchestrate\/)?rest\/v1\/orchestrate\/workflows/);
    await page.goto('/orchestration');
    await expectLoginCard(page);
    expect(workflowRequestCookies, 'no workflows request may be issued without a session').toHaveLength(0);
    stop();
  });

  test('FIT-openan-portal-portal-shell-004: log out and confirm the session is revoked @full', async ({ page }) => {
    await seedEnglish(page);

    // Step 1 —sign in, session cookie present, auth/check authenticated (see result 1)
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    await expectSessionCookie(page.context(), true);
    await expectAuthenticated(page.request, env.portalUrl(), true);

    // Step 2 —click Logout: 200, cookie cleared, login card replaces shell (see result 2)
    const logoutStatus = await logoutViaUi(page);
    expect(logoutStatus, 'auth/logout must return 200').toBe(200);
    await expectSessionCookie(page.context(), false);

    // Step 3 —request /registry directly after logout (see result 3)
    const { cookies: registryRequests, stop } = captureRequestCookies(page, /\/api\/registry-center\//);
    await page.goto('/registry');
    await expectLoginCard(page);
    expect(pathname(page), 'pathname must stay /registry').toBe('/registry');
    expect(registryRequests, 'no /api/registry-center request may be issued').toHaveLength(0);
    stop();

    // Step 4 (cleanup) —reload and re-check session state (see result 4)
    const recheckPromise = page.waitForResponse((r) => r.url().includes(AUTH_CHECK_URL));
    await page.reload();
    const recheck = await recheckPromise;
    const body = (await recheck.json()) as { data?: { authenticated?: boolean } };
    expect(body.data?.authenticated).toBe(false);
    await expectLoginCard(page);
  });
});

test.describe('Portal shell —theme and language', {
  annotation: caseLabels('FIT-openan-portal-portal-shell-005', { priority: 'P1', execution: 'full', components: COMPONENT_OC }),
}, () => {
  test('FIT-openan-portal-portal-shell-005: switch language and keep it after reload @full', async ({ page }) => {
    await seedEnglish(page);

    // Step 1 —English shell labels (see result 1)
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    const settings = page.getByRole('button', { name: en.navSettings, exact: true });
    await expect(settings).toBeVisible();
    await expect(settings).toHaveAttribute('aria-label', en.navSettings);
    await expect(nav(page).getByText('Open Autonomous Networks', { exact: true })).toBeVisible();

    // Step 2 —switch to zh (see result 2)
    await langButton(page, 'zh').click();
    await expect(page.getByRole('button', { name: zh.navSettings, exact: true })).toBeVisible();
    expect(await localStorageValue(page, I18N_KEY)).toMatch(/^zh/);
    await expect(page.getByRole('button', { name: zh.navSettings, exact: true })).toHaveAttribute('aria-label', zh.navSettings);
    await expect(nav(page).getByText(zh.navSubtitle, { exact: true })).toBeVisible();

    // Step 3 —reload keeps zh (see result 3)
    await page.reload();
    const settingsZh = page.getByRole('button', { name: zh.navSettings, exact: true });
    await expect(settingsZh).toBeVisible();
    await expect(nav(page).getByText(zh.navSubtitle, { exact: true })).toBeVisible();
    expect(await localStorageValue(page, I18N_KEY)).toMatch(/^zh/);

    // Step 4 (cleanup) —switch back to en (see result 4)
    await langButton(page, 'en').click();
    await expect(page.getByRole('button', { name: en.navSettings, exact: true })).toBeVisible();
    expect(await localStorageValue(page, I18N_KEY)).toBe('en');
    await logoutViaUi(page);
  });

  test('FIT-openan-portal-portal-shell-006: toggle theme and keep it after reload @full', async ({ page }) => {
    await seedEnglish(page);
    cleanStorageOnce(page, THEME_KEY);

    // Step 1 —default dark theme (see result 1)
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    await expectTheme(page, true);

    // Step 2 —toggle to light (see result 2)
    await themeToggle(page).click();
    await expectTheme(page, false);

    // Step 3 —reload keeps light (see result 3)
    await page.reload();
    await expectTheme(page, false);

    // Step 4 (cleanup) —restore the dark default for the next case (see result 4)
    await themeToggle(page).click();
    await expectTheme(page, true);
  });
});

test.describe('Portal shell —admin user management', {
  annotation: caseLabels('FIT-openan-portal-portal-shell-007', { priority: 'P2', execution: 'full', components: COMPONENT_OC }),
}, () => {
  test('FIT-openan-portal-portal-shell-007: open admin user management route @full', async ({ page }) => {
    await seedEnglish(page);

    // Step 1 —sign in, Settings menu, User Management (see result 1)
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    await openSettings(page);
    const usersPromise = page.waitForResponse((r) => r.url().includes(AUTH_USERS_URL));
    await page.getByRole('button', { name: en.usersTitle, exact: true }).click();
    await expect(page).toHaveURL(/\/users$/);
    await expect(page.getByRole('heading', { name: en.usersTitle, exact: true })).toBeVisible();

    // Step 2 —user list request and rendered rows (see result 2)
    const usersResponse = await usersPromise;
    expect(usersResponse.status(), 'GET auth/users must return 200').toBe(200);
    // Exact 'admin' cell — /admin/ alone would also match a concurrently
    // created fixture like fit-nonadmin (tests run in parallel).
    await expect(
      page.getByRole('row').filter({ has: page.getByText('admin', { exact: true }) }),
    ).toBeVisible();

    // Step 3 (cleanup) —logout, then request /users directly (see result 3)
    await logoutViaUi(page);
    const { cookies: userRequests, stop } = captureRequestCookies(page, /\/auth\/users/);
    await page.goto('/users');
    await expectLoginCard(page);
    expect(pathname(page), 'pathname must stay /users').toBe('/users');
    expect(userRequests, 'no auth/users request may be issued without a session').toHaveLength(0);
    stop();
  });
});

test.describe('Portal shell —non-admin gates', {
  annotation: caseLabels('FIT-openan-portal-portal-shell-008', { priority: 'P1', execution: 'full', components: COMPONENT_OC }),
}, () => {
  test('FIT-openan-portal-portal-shell-008: hide user-management menu and redirect /users for a non-admin session @full', async ({ page }) => {
    await seedEnglish(page);
    const provisioned = env.nonAdminUser();
    const fixtureName = provisioned ?? 'fit-nonadmin';
    const fixturePassword = provisioned ? (env.nonAdminPassword() as string) : env.testUserPassword();

    // Fixture —self-registered role-user account (or provider-provisioned).
    if (!provisioned) {
      const registered = await page.request.post(AUTH_REGISTER_URL, {
        data: { username: fixtureName, password: fixturePassword },
      });
      // Success is HTTP 200 with envelope code 201 (response_utils.created);
      // 409 = identical leftover account of a previously aborted run — the
      // deterministic password makes sign-in still work. Anything else is fatal.
      const body = (await registered.json()) as { code?: number };
      const registeredOk =
        (registered.status() === 200 && body?.code === 201) || registered.status() === 409;
      expect(registeredOk, 'self-registration must succeed (HTTP 200 + envelope code 201, or 409 leftover)').toBe(true);
    }

    // Step 1 —register (done above) and sign in with the fixture account (see result 1)
    await page.goto('/');
    const login = await loginViaUi(page, fixtureName, fixturePassword);
    expect(login.status, 'auth/login must return 200').toBe(200);
    expect(login.data?.role, 'the session must be authenticated but not admin').toBe('user');

    // Step 2 —Settings entries of the non-admin session (see result 2)
    await openSettings(page);
    await expect(page.getByRole('button', { name: en.changePasswordTitle, exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: en.pluginManagerTitle, exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: en.usersTitle, exact: true })).toHaveCount(0);
    await page.locator('body').click({ position: { x: 10, y: 300 } });
    await expect(nav(page).getByText(en.usersRoleAdmin, { exact: true })).toHaveCount(0);

    // Step 3 —request /users directly (see result 3)
    const { responses: manageResponses } = captureResponses(page, /\/api\/registry-center\/rest\/v1\/registry-center\/agent-cards\/manage/);
    const { cookies: userRequests, stop: stopUserCapture } = captureRequestCookies(page, /\/auth\/users/);
    await page.goto('/users');
    // The SPA redirect runs after boot (auth/check + plugin settle), so poll.
    await expect
      .poll(() => pathname(page), { message: '/users must be replaced by /registry for a non-admin' })
      .toBe('/registry');
    await expect
      .poll(() => manageResponses.some((r) => r.status === 200), { message: 'the registry sub-app must mount (agent-cards/manage 200)' })
      .toBe(true);
    await expect(page.getByRole('heading', { name: en.usersTitle, exact: true })).toHaveCount(0);
    expect(userRequests, 'no GET auth/users request may be issued').toHaveLength(0);
    stopUserCapture();

    // Step 4 —the backend refuses the same session on the admin API (see result 4)
    const forbidden = await page.request.get(AUTH_USERS_URL);
    expect(forbidden.status(), 'GET auth/users with a non-admin session must return 403').toBe(403);
    // The refusal envelope differs by backend: file mode uses the bare FastAPI
    // detail body, the SQL mode wraps it in the standard message envelope
    // (common/util/response_utils.py). Accept both shapes.
    const forbiddenBody = (await forbidden.json().catch(() => ({}))) as { detail?: string; message?: string };
    expect(forbiddenBody.detail ?? forbiddenBody.message).toBe('Admin role required');

    // Step 5 (cleanup) —sign out, delete the fixture account as admin, verify the list (see result 5)
    await logoutViaUi(page);
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    if (!provisioned) {
      const deleted = await page.request.delete(`${AUTH_USERS_URL}/${fixtureName}`);
      expect(deleted.status(), 'DELETE of the fixture account must return 200').toBe(200);
      const list = await page.request.get(AUTH_USERS_URL);
      expect(list.status(), 'GET auth/users as admin must return 200').toBe(200);
      const listBody = (await list.json()) as { data?: Array<{ username?: string }> };
      expect(listBody.data?.some((u) => u.username === fixtureName) ?? false, 'the fixture account must be gone').toBe(false);
    }
    await logoutViaUi(page);
    await expectLoginCard(page);
  });
});

test.describe('Portal shell —revoked session', {
  annotation: caseLabels('FIT-openan-portal-portal-shell-009', { priority: 'P2', execution: 'full', components: 'orchestration-center;registry-center' }),
}, () => {
  test('FIT-openan-portal-portal-shell-009: refuse to restore protected routes after the session is revoked @full', async ({ page }) => {
    await seedEnglish(page);

    // Step 1 —sign in, record the cookie and the check payload (see result 1)
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    const token = await sessionToken(page.context());
    expect(token, 'session_token cookie must be present').toBeTruthy();
    const checkData = await expectAuthenticated(page.request, env.portalUrl(), true);
    expect(checkData.role).toBe('admin');

    // Step 2 —revoke the session out-of-band. An isolated APIRequestContext
    // does not share the browser cookie jar, so the logout's Set-Cookie never
    // reaches the browser context and the stale cookie is retained there (see result 2).
    const outOfBand = await playwrightRequest.newContext({
      baseURL: env.portalUrl(),
      ignoreHTTPSErrors: true,
    });
    try {
      const revoked = await outOfBand.post(AUTH_LOGOUT_URL, {
        headers: { Authorization: `Bearer ${token}` },
      });
      expect(revoked.status(), 'out-of-band logout must return 200').toBe(200);
    } finally {
      await outOfBand.dispose();
    }
    expect(await sessionToken(page.context()), 'the browser must still hold the stale cookie').toBe(token);
    await expectAuthenticated(page.request, env.portalUrl(), false);

    // Step 3 —without reloading, open /users via the Settings menu (SPA navigation) (see result 3)
    await openSettings(page);
    const usersResponse = page.waitForResponse((r) => r.url().includes(AUTH_USERS_URL));
    await page.getByRole('button', { name: en.usersTitle, exact: true }).click();
    const users = await usersResponse;
    expect(users.status(), 'GET auth/users with the revoked token must return 401').toBe(401);
    await expectLoginCard(page);
    expect(pathname(page), 'pathname must stay /users').toBe('/users');

    // Step 4 —reload and request /registry directly (see result 4)
    const { cookies: registryRequests, stop } = captureRequestCookies(page, /\/api\/registry-center\//);
    await page.goto('/registry');
    await expectLoginCard(page);
    expect(pathname(page), 'pathname must stay /registry').toBe('/registry');
    await expectAuthenticated(page.request, env.portalUrl(), false);
    expect(registryRequests, 'the revoked session must not reach the registry gateway').toHaveLength(0);
    stop();

    // Step 5 (cleanup) —clear the stale cookie, reload, re-check (see result 5)
    await page.context().clearCookies();
    const recheckPromise = page.waitForResponse((r) => r.url().includes(AUTH_CHECK_URL));
    await page.reload();
    const recheck = await recheckPromise;
    const body = (await recheck.json()) as { data?: { authenticated?: boolean } };
    expect(body.data?.authenticated).toBe(false);
    await expectLoginCard(page);
  });
});
