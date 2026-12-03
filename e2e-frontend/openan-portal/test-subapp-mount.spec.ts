import { test, expect, type Page } from '@playwright/test';
import { caseLabels } from './fixtures/labels';
import { env } from './fixtures/env';
import { registryApp, orchestrationApp, navZh } from './fixtures/locales';
import {
  captureContextResponses,
  captureResponses,
  captureRequestCookies,
  expectAuthenticated,
  expectLoginCard,
  loginViaUi,
  logoutViaUi,
  nav,
  sessionToken,
} from './fixtures/auth';
import {
  seedEnglish,
  expectNoPluginBoundary,
  expectTheme,
  inlineStyle,
  langButton,
  localStorageValue,
  mainArea,
  orchestrationHeading,
  statsCard,
  themeToggle,
} from './fixtures/portal';
import {
  createAgentCard,
  deleteAgentCard,
  fetchAgentCard,
  makeFixtureCard,
  openRegistryApi,
  type RegistryApi,
} from './fixtures/registry';
import { readNavOrder } from './fixtures/manifests';

/**
 * Source CSV: docs/plans/26-winter/testcases-openan-portal.csv
 * Covered cases (9): FIT-openan-portal-subapp-mount-001 .. -009
 */

const COMPONENTS_RC_OC = 'registry-center;orchestration-center';

const MANAGE_PATTERN = /\/api\/registry-center\/rest\/v1\/registry-center\/agent-cards\/manage/;
const HEALTH_PATTERN = /\/api\/registry-center\/rest\/v1\/registry-center\/agents\/health/;
// Portal-plugin mode serves the orchestration sub-app through the gateway path
// (workflow-designer getPortalAwareBaseUrl() 鈫?'/api/orchestrate'); the bare
// /rest/v1/orchestrate/* form is only the nginx compatibility route.
const WORKFLOWS_PATTERN = /\/(api\/orchestrate\/)?rest\/v1\/orchestrate\/workflows/;
const TEMPLATES_PATTERN = /\/(api\/orchestrate\/)?rest\/v1\/orchestrate\/templates/;

const pathname = (page: Page): string => new URL(page.url()).pathname;

function sessionTokenFromCookieHeader(cookieHeader: string): string | undefined {
  return /(?:^|;\s*)session_token=([^;]+)/.exec(cookieHeader)?.[1];
}

/** Assert the registry sub-app mounted (stats bar visible; fixture agent optional). */
async function expectRegistryMounted(page: Page, agentName?: string): Promise<void> {
  await expect(page).toHaveURL(/\/registry$/);
  await expect(statsCard(page, registryApp.statsTotalEn).first()).toBeVisible();
  if (agentName) {
    // The default table view renders the agent id as an exact-text cell
    // (registry_center/index.jsx L162); card view would render it as h3.
    await expect(mainArea(page).getByText(agentName, { exact: true })).toBeVisible();
  }
}

async function expectOrchestrationMounted(page: Page): Promise<void> {
  await expect(page).toHaveURL(/\/orchestration$/);
  await expect(orchestrationHeading(page).first()).toBeVisible();
}

test.describe('Sub-app mount —Registry Center', {
  annotation: caseLabels('FIT-openan-portal-subapp-mount-001', { priority: 'P0', execution: 'smoke', components: 'registry-center' }),
}, () => {
  let registry: RegistryApi;
  const card = makeFixtureCard('fit-portal-agent');

  test.beforeEach(async () => {
    registry = await openRegistryApi();
  });

  test.afterEach(async () => {
    await registry.context.dispose();
  });

  test('FIT-openan-portal-subapp-mount-001: mount registry sub-app at /registry @smoke', async ({ page }) => {
    await seedEnglish(page);

    // Step 1 —fixture AgentCard (see result 1)
    await createAgentCard(registry, card);
    const fetched = await fetchAgentCard(registry, card);
    expect(fetched.status, 'the AgentCard must be retrievable by GET').toBe(200);
    expect(fetched.agentCards, 'the detail route must return the fixture card').toHaveLength(1);

    // Step 2 —sign in and click Registry Center (see result 2)
    const { responses: manageResponses } = captureResponses(page, MANAGE_PATTERN);
    const { responses: healthResponses } = captureResponses(page, HEALTH_PATTERN);
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    await nav(page).getByRole('button', { name: 'Registry Center', exact: true }).click();
    await expect(page).toHaveURL(/\/registry$/);
    await expect
      .poll(() => manageResponses.some((r) => r.status === 200), { message: 'agent-cards/manage must return 200' })
      .toBe(true);
    await expectNoPluginBoundary(page);

    // Step 3 —sub-app data path and rendered AgentCard (see result 3)
    await expectRegistryMounted(page, card.name);
    await expect
      .poll(() => healthResponses.some((r) => r.status === 200), { message: 'agents/health must return 200' })
      .toBe(true);

    // Step 4 (cleanup) —delete the fixture and re-query it (see result 4)
    await deleteAgentCard(registry, card);
  });
});

test.describe('Sub-app mount —Orchestration Center', {
  annotation: caseLabels('FIT-openan-portal-subapp-mount-002', { priority: 'P0', execution: 'smoke', components: 'orchestration-center' }),
}, () => {
  test('FIT-openan-portal-subapp-mount-002: mount orchestration sub-app at /orchestration @smoke', async ({ page }) => {
    await seedEnglish(page);
    const { responses: subAppResponses } = captureResponses(page, /\/(api\/orchestrate\/)?rest\/v1\/orchestrate\/(workflows|templates)/);
    const { responses: manageResponses } = captureResponses(page, MANAGE_PATTERN);

    // Step 1 —sign in and click Orchestration Center (see result 1)
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    await nav(page).getByRole('button', { name: 'Orchestration Center', exact: true }).click();
    await expectOrchestrationMounted(page);

    // Step 2 —sub-app boot API calls (see result 2; responses may land just
    // after the welcome heading paints, so poll the capture)
    await expectOrchestrationMounted(page);
    for (const pattern of [WORKFLOWS_PATTERN, TEMPLATES_PATTERN]) {
      await expect
        .poll(() => subAppResponses.some((r) => pattern.test(r.url) && r.status === 200), { message: `${pattern} must return 200` })
        .toBe(true);
    }

    // Step 3 —sub-app root, no registry DOM, no failure boundary (see result 3)
    await expect(page.getByText(registryApp.statsTotalEn, { exact: true })).toHaveCount(0);
    await expectNoPluginBoundary(page);

    // Step 4 (cleanup) —navigate /registry and back, re-assert the mounted root (see result 4)
    await nav(page).getByRole('button', { name: 'Registry Center', exact: true }).click();
    await expect
      .poll(() => manageResponses.some((r) => r.status === 200), { message: 'agent-cards/manage must return 200 on /registry' })
      .toBe(true);
    await nav(page).getByRole('button', { name: 'Orchestration Center', exact: true }).click();
    await expectOrchestrationMounted(page);
    await expect(orchestrationHeading(page)).toHaveCount(1);
  });
});

test.describe('Sub-app mount —one shared session', {
  annotation: caseLabels('FIT-openan-portal-subapp-mount-003', { priority: 'P1', execution: 'full', components: COMPONENTS_RC_OC }),
}, () => {
  let registry: RegistryApi;
  const card = makeFixtureCard('fit-portal-shared-session');

  test.beforeEach(async () => {
    registry = await openRegistryApi();
  });

  test.afterEach(async () => {
    await registry.context.dispose();
  });

  test('FIT-openan-portal-subapp-mount-003: share one session across mounted sub-apps @full', async ({ page }) => {
    await seedEnglish(page);
    // Precondition —the registry holds at least one AgentCard
    await createAgentCard(registry, card);

    // Step 1 —sign in once at the portal entry (see result 1)
    const { cookies: subAppCookies } = captureRequestCookies(page, /\/api\/registry-center\/|\/rest\/v1\/orchestrate\//);
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    const token = await sessionToken(page.context());
    expect(token, 'session_token cookie must be HttpOnly and present').toBeTruthy();
    await expectAuthenticated(page.request, env.portalUrl(), true);

    // Step 2 —navigate /registry 鈫?/orchestration 鈫?/registry (see result 2)
    await nav(page).getByRole('button', { name: 'Registry Center', exact: true }).click();
    await expectRegistryMounted(page, card.name);
    await nav(page).getByRole('button', { name: 'Orchestration Center', exact: true }).click();
    await expectOrchestrationMounted(page);
    await nav(page).getByRole('button', { name: 'Registry Center', exact: true }).click();
    await expectRegistryMounted(page, card.name);
    await expect(page.locator('input[type="password"]')).toHaveCount(0);

    // Step 3 —the same session credential on every sub-app request (see result 3)
    const manageCookie = subAppCookies.map(sessionTokenFromCookieHeader).find(Boolean);
    expect(manageCookie, 'the manage request must carry session_token').toBe(token);

    // Step 4 (cleanup) —logout and re-open /registry (see result 4)
    await deleteAgentCard(registry, card);
    const logoutStatus = await logoutViaUi(page);
    expect(logoutStatus, 'auth/logout must return 200').toBe(200);
    await expectAuthenticated(page.request, env.portalUrl(), false);
    const { cookies: registryRequests, stop } = captureRequestCookies(page, /\/api\/registry-center\//);
    await page.goto('/registry');
    await expectLoginCard(page);
    expect(registryRequests, 'no /api/registry-center request may be issued').toHaveLength(0);
    stop();
  });
});

test.describe('Sub-app mount —bookmarked deep link', {
  annotation: caseLabels('FIT-openan-portal-subapp-mount-004', { priority: 'P1', execution: 'full', components: COMPONENTS_RC_OC }),
}, () => {
  test('FIT-openan-portal-subapp-mount-004: open bookmarked sub-app URL with a live session @full', async ({ page }) => {
    await seedEnglish(page);
    const { responses: subAppResponses } = captureContextResponses(page.context(), /\/(api\/orchestrate\/)?rest\/v1\/orchestrate\/workflows|\/api\/registry-center\/rest\/v1\/registry-center\/agent-cards\/manage/);

    // Step 1 —sign in, then open a fresh page at /orchestration (see result 1)
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    const bookmarked = await page.context().newPage();
    await bookmarked.goto('/orchestration');

    // Step 2 —the shell boots directly into the sub-app (see result 2)
    await expect(bookmarked).toHaveURL(/\/orchestration$/);
    await expectAuthenticated(bookmarked.request, env.portalUrl(), true);
    await expect
      .poll(() => subAppResponses.some((r) => WORKFLOWS_PATTERN.test(r.url) && r.status === 200), { message: 'GET workflows must return 200' })
      .toBe(true);
    await expect(bookmarked.locator('main > div').first()).toBeVisible();
    await expect(bookmarked.locator('input[type="password"]')).toHaveCount(0);
    await bookmarked.close();

    // Step 3 —repeat for /registry (see result 3)
    const registryPage = await page.context().newPage();
    await registryPage.goto('/registry');
    await expect(registryPage).toHaveURL(/\/registry$/);
    await expect
      .poll(() => subAppResponses.some((r) => MANAGE_PATTERN.test(r.url) && r.status === 200), { message: 'agent-cards/manage must return 200' })
      .toBe(true);
    await expect(statsCard(registryPage, registryApp.statsTotalEn).first()).toBeVisible();
    await registryPage.close();

    // Step 4 (cleanup) —logout, then re-open the bookmarked URL (see result 4)
    await logoutViaUi(page);
    await expectAuthenticated(page.request, env.portalUrl(), false);
    await page.goto('/orchestration');
    await expectLoginCard(page);
  });
});

test.describe('Sub-app mount —unknown route', {
  annotation: caseLabels('FIT-openan-portal-subapp-mount-005', { priority: 'P1', execution: 'full', components: 'registry-center' }),
}, () => {
  test('FIT-openan-portal-subapp-mount-005: redirect unknown route to the first plugin route @full', async ({ page }) => {
    await seedEnglish(page);
    const { responses: manageResponses } = captureResponses(page, MANAGE_PATTERN);

    // Step 1 —sign in and navigate to an unknown path (see result 1)
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    await page.goto('/fit-unknown-route');
    await expect(page).toHaveURL(/\/registry$/);
    await expect
      .poll(() => manageResponses.some((r) => r.status === 200), { message: 'the registry sub-app must mount with agent-cards/manage 200' })
      .toBe(true);

    // Step 2 —the unknown path did not add a history entry (Navigate replace) (see result 2)
    await page.goBack();
    await expect(page).toHaveURL(/\/registry$/);
    expect(pathname(page), 'going back must never land on the unknown path').not.toBe('/fit-unknown-route');

    // Step 3 (cleanup) —the entry page mounts the default route (see result 3)
    await page.goto('/');
    await expect(page).toHaveURL(/\/registry$/);
    await expect(statsCard(page, registryApp.statsTotalEn).first()).toBeVisible();
  });
});

test.describe('Sub-app mount —component-scope 401 isolation', {
  annotation: caseLabels('FIT-openan-portal-subapp-mount-006', { priority: 'P2', execution: 'full', components: COMPONENTS_RC_OC }),
}, () => {
  test('FIT-openan-portal-subapp-mount-006: keep host session when sub-app API returns 401 @full', async ({ page }) => {
    await seedEnglish(page);

    // Step 1 —sign in, open /registry, intercept the component gateway with 401 (see result 1)
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    await nav(page).getByRole('button', { name: 'Registry Center', exact: true }).click();
    await expect(page).toHaveURL(/\/registry$/);
    await page.route('**/api/registry-center/**', (route) =>
      route.fulfill({ status: 401, contentType: 'application/json', body: JSON.stringify({ detail: 'injected 401' }) }));
    await page.reload();

    // Step 2 —host authentication state is untouched (see result 2)
    await expect(page).toHaveURL(/\/registry$/);
    await expect(page.getByRole('button', { name: 'Logout', exact: true })).toBeVisible();
    await expect(page.locator('input[autocomplete="username"]')).toHaveCount(0);
    await expectAuthenticated(page.request, env.portalUrl(), true);

    // Step 3 (cleanup) —remove the interception, reload, re-assert the data path (see result 3)
    await page.unroute('**/api/registry-center/**');
    const { responses: manageResponses } = captureResponses(page, MANAGE_PATTERN);
    await page.reload();
    await expect
      .poll(() => manageResponses.some((r) => r.status === 200), { message: 'agent-cards/manage must return 200 again' })
      .toBe(true);
    await expect(statsCard(page, registryApp.statsTotalEn).first()).toBeVisible();
  });
});

test.describe('Sub-app mount —500 and timeout isolation', {
  annotation: caseLabels('FIT-openan-portal-subapp-mount-007', { priority: 'P0', execution: 'full', components: COMPONENTS_RC_OC }),
}, () => {
  test('FIT-openan-portal-subapp-mount-007: keep the shell authenticated when a sub-app returns 500 or times out @full', async ({ page }) => {
    await seedEnglish(page);

    // Step 1 —sign in, open /registry, inject 500 on the component gateway (see result 1)
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    const tokenBefore = await sessionToken(page.context());
    await nav(page).getByRole('button', { name: 'Registry Center', exact: true }).click();
    await expect(page).toHaveURL(/\/registry$/);
    await page.route('**/api/registry-center/**', (route) =>
      route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: 'injected 500' }) }));
    await page.reload();

    await expect(page).toHaveURL(/\/registry$/);
    await expect(page.getByText(registryApp.toastLoadFailed, { exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Logout', exact: true })).toBeVisible();
    await expect(page.locator('input[autocomplete="username"]')).toHaveCount(0);
    await expectNoPluginBoundary(page);

    // Step 2 —host authentication state after the component failure (see result 2)
    await expectAuthenticated(page.request, env.portalUrl(), true);
    expect(await sessionToken(page.context()), 'session_token cookie must be unchanged').toBe(tokenBefore);

    // Step 3 —replace the interception with an aborted shell-gateway request (see result 3)
    await page.unroute('**/api/registry-center/**');
    await page.route('**/rest/v1/orchestrate/workflows', (route) => route.abort('timedout'));
    await page.goto('/orchestration');
    await expect(page).toHaveURL(/\/orchestration$/);
    await expect(page.getByRole('button', { name: 'Logout', exact: true })).toBeVisible();
    await expect(page.locator('input[autocomplete="username"]')).toHaveCount(0);

    // Step 4 —/registry again while the timeout injection is in place (see result 4)
    await page.goto('/registry');
    const { responses: manageResponses } = captureResponses(page, MANAGE_PATTERN);
    await expect
      .poll(() => manageResponses.some((r) => r.status === 200), { message: 'agent-cards/manage must return 200' })
      .toBe(true);
    await expectAuthenticated(page.request, env.portalUrl(), true);
    expect((await readNavOrder(page)).length, 'the nav must render all 8 manifest entries').toBe(8);

    // Step 5 (cleanup) —remove the injections, reload, re-assert the data path (see result 5)
    await page.unroute('**/rest/v1/orchestrate/workflows');
    await page.reload();
    await expect
      .poll(() => manageResponses.some((r) => r.status === 200), { message: 'agent-cards/manage must return 200 after cleanup' })
      .toBe(true);
    await expectNoPluginBoundary(page);
    await expect(statsCard(page, registryApp.statsTotalEn).first()).toBeVisible();
  });
});

test.describe('Sub-app mount —theme/locale propagation', {
  annotation: caseLabels('FIT-openan-portal-subapp-mount-008', { priority: 'P1', execution: 'full', components: COMPONENTS_RC_OC }),
}, () => {
  let registry: RegistryApi;
  const card = makeFixtureCard('fit-portal-propagation');

  test.beforeEach(async () => {
    registry = await openRegistryApi();
  });

  test.afterEach(async () => {
    await registry.context.dispose();
  });

  test('FIT-openan-portal-subapp-mount-008: propagate theme and locale state into the mounted sub-apps @full', async ({ page }) => {
    await seedEnglish(page);
    // Precondition —the stats bar of the registry sub-app renders
    await createAgentCard(registry, card);

    // Step 1 —dark theme + en locale inside the mounted registry sub-app (see result 1)
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    await nav(page).getByRole('button', { name: 'Registry Center', exact: true }).click();
    await expect(page).toHaveURL(/\/registry$/);
    const totalCard = statsCard(page, registryApp.statsTotalEn).first();
    await expect(totalCard).toBeVisible();
    await expectTheme(page, true);
    await expect
      .poll(() => inlineStyle(page, totalCard), { message: 'the stats card must render the dark branch' })
      .toEqual({ background: 'rgb(24, 24, 27)', borderColor: 'rgb(39, 39, 42)' });

    // Step 2 —theme switch reaches the mounted sub-app without a reload (see result 2)
    await themeToggle(page).click();
    await expectTheme(page, false);
    await expect
      .poll(() => inlineStyle(page, totalCard), { message: 'the stats card must switch to the light branch without a reload' })
      .toEqual({ background: 'rgb(255, 255, 255)', borderColor: 'rgb(228, 228, 231)' });

    // Step 3 —/orchestration + zh switch drives the mounted sub-app (see result 3)
    await nav(page).getByRole('button', { name: 'Orchestration Center', exact: true }).click();
    await expect(page).toHaveURL(/\/orchestration$/);
    await langButton(page, 'zh').click();
    expect(await localStorageValue(page, 'i18nextLng')).toMatch(/^zh/);
    const zhHeading = page
      .getByRole('heading', { name: 'orchestration.build_workflow' })
      .or(page.getByRole('heading', { name: orchestrationApp.buildWorkflowZh }));
    await expect(zhHeading.first()).toBeVisible();

    // Step 4 —locale switch reaches a sub-app mounted after the switch; the nav
    // labels are zh now (bundle-loader zhNames), so click the zh label (see result 4)
    await nav(page).getByRole('button', { name: navZh.registryCenter, exact: true }).click();
    await expect(page).toHaveURL(/\/registry$/);
    await expect(statsCard(page, registryApp.statsTotalZh).first()).toBeVisible();

    // Step 5 (cleanup) —restore en + dark defaults (see result 5)
    await langButton(page, 'en').click();
    await expect(statsCard(page, registryApp.statsTotalEn).first()).toBeVisible();
    await themeToggle(page).click();
    await expectTheme(page, true);
    expect(await localStorageValue(page, 'i18nextLng')).toBe('en');
    await deleteAgentCard(registry, card);
    await logoutViaUi(page);
  });
});

test.describe('Sub-app mount —instance release', {
  annotation: caseLabels('FIT-openan-portal-subapp-mount-009', { priority: 'P1', execution: 'full', components: COMPONENTS_RC_OC }),
}, () => {
  let registry: RegistryApi;
  const card = makeFixtureCard('fit-portal-lifecycle');

  test.beforeEach(async () => {
    registry = await openRegistryApi();
  });

  test.afterEach(async () => {
    await registry.context.dispose();
  });

  test('FIT-openan-portal-subapp-mount-009: release the previous sub-app instance when the active route changes @full', async ({ page }) => {
    await seedEnglish(page);
    const { responses: manageResponses } = captureResponses(page, MANAGE_PATTERN);

    // Step 1 —fixture card, sign in, open /registry (see result 1)
    await createAgentCard(registry, card);
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    await nav(page).getByRole('button', { name: 'Registry Center', exact: true }).click();
    await expectRegistryMounted(page, card.name);
    await expect
      .poll(() => manageResponses.some((r) => r.status === 200), { message: 'agent-cards/manage must have returned 200 once for this mount' })
      .toBe(true);
    const firstMount = manageResponses.filter((r) => r.status === 200).length;

    // Step 2 —switch to /orchestration: no hidden container retains the registry sub-app (see result 2)
    await nav(page).getByRole('button', { name: 'Orchestration Center', exact: true }).click();
    await expectOrchestrationMounted(page);
    await expect(page.getByText(card.name, { exact: true })).toHaveCount(0);
    await expect(orchestrationHeading(page)).toHaveCount(1);

    // Step 3 —back to /registry: a fresh mount issues a further manage request (see result 3)
    await nav(page).getByRole('button', { name: 'Registry Center', exact: true }).click();
    await expectRegistryMounted(page, card.name);
    await expect
      .poll(
        () => manageResponses.filter((r) => r.status === 200).length,
        { message: 'a further agent-cards/manage request proves the fresh mount' },
      )
      .toBeGreaterThan(firstMount);
    await expect(page.getByText(card.name, { exact: true })).toHaveCount(1);
    await expect(orchestrationHeading(page)).toHaveCount(0);

    // Step 4 (cleanup) —delete the fixture and re-query it (see result 4)
    await deleteAgentCard(registry, card);
  });
});
