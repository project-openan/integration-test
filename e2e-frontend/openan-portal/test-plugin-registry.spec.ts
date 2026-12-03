import { test, expect, type Page } from '@playwright/test';
import { caseLabels } from './fixtures/labels';
import { env } from './fixtures/env';
import { en, registryApp } from './fixtures/locales';
import { captureContextResponses, captureResponses, loginViaUi, logoutViaUi, nav, openPluginManager } from './fixtures/auth';
import { cleanStorageOnce, seedEnglish, DISABLED_PLUGINS_KEY, expectNoPluginBoundary, disabledPluginIds, langButton } from './fixtures/portal';
import {
  ENABLED_BUNDLE_IDS,
  MANIFEST_PATTERN,
  computeNavModel,
  fetchEnabledManifests,
  fetchManifest,
  manifestUrl,
  readNavOrder,
  type PluginManifest,
} from './fixtures/manifests';

/**
 * Source CSV: docs/plans/26-winter/testcases-openan-portal.csv
 * Covered cases (10): FIT-openan-portal-plugin-registry-001 .. -010
 * (009 is a documented product gap and runs as test.fixme —see README G-2,
 * tracked as openan-portal#108)
 */

const COMPONENTS_RC_OC = 'registry-center;orchestration-center';
const MANAGE_PATTERN = /\/api\/registry-center\/rest\/v1\/registry-center\/agent-cards\/manage/;
const WORKFLOWS_PATTERN = /\/(api\/orchestrate\/)?rest\/v1\/orchestrate\/workflows/;
const PLUGIN_FAILED = en.portalPluginFailed;

const pathname = (page: Page): string => new URL(page.url()).pathname;

async function expectManageOk(responses: Array<{ url: string; status: number }>): Promise<void> {
  await expect
    .poll(() => responses.some((r) => MANAGE_PATTERN.test(r.url) && r.status === 200), {
      message: 'agent-cards/manage must return 200',
    })
    .toBe(true);
}

/** Nav model of the deployed manifests (runtime contract, not a hard-coded list). */
async function expectedNavModel(page: Page): Promise<ReturnType<typeof computeNavModel>> {
  return computeNavModel(await fetchEnabledManifests(page.request, env.portalUrl()));
}

test.describe('Plugin registry —served artifacts', {
  annotation: caseLabels('FIT-openan-portal-plugin-registry-001', { priority: 'P0', execution: 'smoke', components: 'n/a' }),
}, () => {
  test('FIT-openan-portal-plugin-registry-001: serve validated plugin bundles from /plugins @smoke', async ({ request }) => {
    const portalBase = env.portalUrl();
    const routePaths = new Set<string>();
    const cacheControl: string[] = [];

    // Step 1 —one 200 manifest per enabled id (see result 1)
    const manifests: PluginManifest[] = [];
    for (const id of ENABLED_BUNDLE_IDS) {
      const resp = await request.get(manifestUrl(portalBase, id));
      expect(resp.status(), `manifest of ${id} must return 200`).toBe(200);
      cacheControl.push(resp.headers()['cache-control'] ?? '');
      const manifest = (await resp.json()) as PluginManifest;
      expect(manifest.id, 'manifest body id must equal the requested id').toBe(id);
      expect(manifest.version, 'manifest version must be non-empty').toBeTruthy();
      expect((manifest.routes ?? []).length, 'manifest must declare at least one route').toBeGreaterThanOrEqual(1);
      for (const route of manifest.routes ?? []) {
        expect(route.path.startsWith('/'), `route path of ${id} must be absolute`).toBe(true);
        routePaths.add(route.path);
      }
      manifests.push(manifest);
    }

    // Step 2 —artifacts: js + css return 200 with a non-empty body (see result 2)
    for (const id of ENABLED_BUNDLE_IDS) {
      const manifest = manifests.find((m) => m.id === id) as PluginManifest;
      const js = await request.get(`${portalBase}/plugins/${id}/${manifest.entry ?? 'index.js'}`);
      expect(js.status(), `index.js of ${id} must return 200`).toBe(200);
      expect(js.headers()['content-type'] ?? '', `index.js of ${id} must have a javascript content type`).toContain('javascript');
      const jsBody = await js.text();
      expect(jsBody.length, 'index.js body must be non-empty').toBeGreaterThan(0);
      cacheControl.push(js.headers()['cache-control'] ?? '');
      if (manifest.css) {
        const css = await request.get(`${portalBase}/plugins/${id}/${manifest.css}`);
        expect(css.status(), `index.css of ${id} must return 200`).toBe(200);
        expect((await css.text()).length, 'index.css body must be non-empty').toBeGreaterThan(0);
        cacheControl.push(css.headers()['cache-control'] ?? '');
      }
    }

    // Step 3 —UMD global marker and unique route union (see result 3)
    for (const id of ENABLED_BUNDLE_IDS) {
      const manifest = manifests.find((m) => m.id === id) as PluginManifest;
      const globalMarker = `__OPENAN_PLUGIN__${id.replace(/-/g, '_')}`;
      const jsBody = await (await request.get(`${portalBase}/plugins/${id}/${manifest.entry ?? 'index.js'}`)).text();
      expect(jsBody, `index.js of ${id} must contain its UMD global marker`).toContain(globalMarker);
    }
    expect(routePaths.size, 'the union of all manifest routes must contain no duplicate path').toBe(
      manifests.reduce((sum, m) => sum + (m.routes?.length ?? 0), 0),
    );

    // Step 4 (cleanup) —the shell entry is unaffected; artifact responses are no-cache (see result 4)
    const entry = await request.get(`${portalBase}/`);
    expect(entry.status(), 'GET / must return 200').toBe(200);
    expect(entry.headers()['content-type'] ?? '', 'GET / must return the portal HTML').toContain('text/html');
    for (const header of cacheControl) {
      expect(header, 'every /plugins response must carry Cache-Control: no-cache').toContain('no-cache');
    }
  });
});

test.describe('Plugin registry —manifest-driven nav', {
  annotation: caseLabels('FIT-openan-portal-plugin-registry-002', { priority: 'P0', execution: 'smoke', components: COMPONENTS_RC_OC }),
}, () => {
  test('FIT-openan-portal-plugin-registry-002: generate nav in manifest order with a grouped menu @smoke', async ({ page }) => {
    await seedEnglish(page);

    // Expected model computed from the served manifests (contract, not a hard-coded list)
    const model = await expectedNavModel(page);

    // Step 1 —sign in and read the header navigation in DOM order (see result 1)
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    const domOrder = await readNavOrder(page);
    expect(domOrder.length, 'the nav must render one entry per distinct enabled manifest menu entry').toBe(model.length);

    // Step 2 —flat entries and their order (see result 2)
    expect(domOrder, 'nav labels must follow the manifest menu order').toEqual(model.map((e) => e.label));

    // Step 3 —grouped entry and sub-menu navigation (see result 3)
    const groupButton = nav(page).getByRole('button', { name: 'AN Ontology', exact: true });
    await expect(groupButton).toBeVisible();
    await groupButton.click();
    const childButton = nav(page).getByRole('button', { name: 'AN Ontology', exact: true }).last();
    await expect(childButton).toBeVisible();
    await childButton.click();
    await expect(page).toHaveURL(/\/an-ontology$/);

    // Step 4 (cleanup) —close the dropdown, confirm the group state did not leak (see result 4)
    await page.locator('body').click({ position: { x: 10, y: 400 } });
    await expect(groupButton).toBeVisible();
    expect(pathname(page), 'pathname must still be /an-ontology').toBe('/an-ontology');
    await logoutViaUi(page);
  });
});

test.describe('Plugin registry —Skill Center onboarding', {
  annotation: caseLabels('FIT-openan-portal-plugin-registry-003', { priority: 'P1', execution: 'full', components: 'n/a' }),
}, () => {
  test('FIT-openan-portal-plugin-registry-003: onboard Skill Center plugin and forward language @full', async ({ page }) => {
    await seedEnglish(page);

    // Step 1 —sign in and click Skill Center (see result 1)
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    await nav(page).getByRole('button', { name: 'Skill Center', exact: true }).click();
    await expect(page).toHaveURL(/\/skills$/);
    await expect(nav(page).getByRole('button', { name: 'Skill Center', exact: true })).toBeVisible();

    // Step 2 —iframe mount contract (see result 2)
    const iframe = page.locator('iframe[title="OpenAN SkillHub"]');
    await expect(iframe).toBeVisible();
    expect((await iframe.getAttribute('src')) ?? '').toMatch(/^\/skillhub-app\/\?lang=(en|zh)$/);

    // Step 3 —language switch forwarded via postMessage (same-origin frame) (see result 3)
    const hostFrame = page.frames().find((f) => f.url().includes('/skillhub-app'));
    expect(hostFrame, 'the embedded frame must be addressable').toBeTruthy();
    await hostFrame?.evaluate(() => {
      const w = window as unknown as { __fitMessages?: Array<{ type?: string; lang?: string }> };
      w.__fitMessages = [];
      window.addEventListener('message', (event: MessageEvent) => {
        w.__fitMessages?.push(event.data as { type?: string; lang?: string });
      });
    });
    await langButton(page, 'zh').click();
    await expect
      .poll(
        async () => {
          const messages = (await hostFrame?.evaluate(() => (window as unknown as { __fitMessages?: Array<{ type?: string; lang?: string }> }).__fitMessages)) ?? [];
          return messages.some((m) => m.type === 'openan-lang' && m.lang === 'zh');
        },
        { message: 'the frame must receive an openan-lang postMessage with lang=zh' },
      )
      .toBe(true);

    // Step 4 (cleanup) —switch back and confirm the reverse message (see result 4)
    await langButton(page, 'en').click();
    await expect
      .poll(
        async () => {
          const messages = (await hostFrame?.evaluate(() => (window as unknown as { __fitMessages?: Array<{ type?: string; lang?: string }> }).__fitMessages)) ?? [];
          return messages.some((m) => m.type === 'openan-lang' && m.lang === 'en');
        },
        { message: 'the frame must receive an openan-lang postMessage with lang=en' },
      )
      .toBe(true);
    expect((await iframe.getAttribute('src')) ?? '').toMatch(/^\/skillhub-app\//);
    await logoutViaUi(page);
  });
});

test.describe('Plugin registry —runtime enable/disable', {
  annotation: caseLabels('FIT-openan-portal-plugin-registry-004', { priority: 'P1', execution: 'full', components: COMPONENTS_RC_OC }),
}, () => {
  test('FIT-openan-portal-plugin-registry-004: disable and re-enable a plugin at runtime @full', async ({ page }) => {
    await seedEnglish(page);
    cleanStorageOnce(page, DISABLED_PLUGINS_KEY);
    const { responses: manageResponses } = captureResponses(page, MANAGE_PATTERN);

    // Step 1 —Plugin Management dialog (see result 1)
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    await openPluginManager(page);
    const overlay = page.locator('div.fixed.inset-0');
    for (const id of ENABLED_BUNDLE_IDS) {
      await expect(overlay.getByText(id, { exact: true })).toBeVisible();
    }

    // Step 2 —toggle Registry Center off (see result 2)
    const registryRow = overlay.locator('div.rounded-xl').filter({ hasText: 'registry-center' }).first();
    await registryRow.getByRole('button', { name: en.pluginManagerDisable, exact: true }).click();
    await expect(registryRow.getByRole('button', { name: en.pluginManagerEnable, exact: true })).toBeVisible();
    expect(await disabledPluginIds(page)).toEqual(['registry-center']);
    await expect(nav(page).getByRole('button', { name: 'Registry Center', exact: true })).toHaveCount(0);
    await overlay.getByRole('button', { name: 'Close', exact: true }).click();

    // Step 3 —request /registry directly (see result 3)
    const manageCountBeforeDirect = manageResponses.length;
    await page.goto('/registry');
    await expect(page).toHaveURL(/\/orchestration$/);
    expect(pathname(page), '/registry must be replaced by /orchestration').toBe('/orchestration');
    expect(manageResponses.length, 'no /api/registry-center request may be issued').toBe(manageCountBeforeDirect);

    // Step 4 (cleanup) —toggle back on and re-assert the state (see result 4)
    await openPluginManager(page);
    await registryRow.getByRole('button', { name: en.pluginManagerEnable, exact: true }).click();
    await expect(nav(page).getByRole('button', { name: 'Registry Center', exact: true })).toBeVisible();
    expect(await disabledPluginIds(page)).toEqual([]);
    await overlay.getByRole('button', { name: 'Close', exact: true }).click();
    await nav(page).getByRole('button', { name: 'Registry Center', exact: true }).click();
    await expectManageOk(manageResponses);
  });
});

test.describe('Plugin registry —failing bundle isolation', {
  annotation: caseLabels('FIT-openan-portal-plugin-registry-005', { priority: 'P1', execution: 'full', components: COMPONENTS_RC_OC }),
}, () => {
  test('FIT-openan-portal-plugin-registry-005: isolate a failing bundle from the shell @full', async ({ page }) => {
    await seedEnglish(page);

    // Step 1 —intercept the manifest before the first navigation, then sign in (see result 1)
    // The login redirect already mounts /registry, so capture from the start.
    const { responses: bootResponses } = captureResponses(page, new RegExp(`${MANAGE_PATTERN.source}|${WORKFLOWS_PATTERN.source}`));
    await page.route('**/plugins/observation-center/plugin.manifest.json', (route) =>
      route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: 'injected 500' }) }));
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    const banner = page.getByRole('alert');
    await expect(banner).toBeVisible();
    await expect(banner).toContainText(PLUGIN_FAILED);
    await expect(banner).toContainText('observation-center');
    await expect(nav(page).getByRole('button', { name: 'Observation Center', exact: true })).toHaveCount(0);

    // Step 2 —the remaining sub-apps still mount (see result 2)
    await expect(nav(page).getByRole('button', { name: 'Registry Center', exact: true })).toBeVisible();
    await expect(nav(page).getByRole('button', { name: 'Orchestration Center', exact: true })).toBeVisible();
    await nav(page).getByRole('button', { name: 'Registry Center', exact: true }).click();
    await expect(page).toHaveURL(/\/registry$/);
    await expectManageOk(bootResponses);
    await nav(page).getByRole('button', { name: 'Orchestration Center', exact: true }).click();
    await expect(page).toHaveURL(/\/orchestration$/);
    await expect
      .poll(() => bootResponses.some((r) => WORKFLOWS_PATTERN.test(r.url) && r.status === 200), { message: 'workflows must return 200' })
      .toBe(true);

    // Step 3 —remove the interception and reload (see result 3)
    await page.unroute('**/plugins/observation-center/plugin.manifest.json');
    await page.reload();
    await expect(nav(page).getByRole('button', { name: 'Observation Center', exact: true })).toBeVisible();
    await expect(page.getByRole('alert')).toHaveCount(0);

    // Step 4 (cleanup) —no failure state left behind (see result 4)
    await expectNoPluginBoundary(page);
  });
});

test.describe('Plugin registry —preference degradation', {
  annotation: caseLabels('FIT-openan-portal-plugin-registry-006', { priority: 'P2', execution: 'full', components: 'orchestration-center' }),
}, () => {
  test('FIT-openan-portal-plugin-registry-006: keep plugin preference when server sync is missing @full', async ({ page }) => {
    await seedEnglish(page);
    cleanStorageOnce(page, DISABLED_PLUGINS_KEY);
    const { responses: preferenceResponses } = captureResponses(page, /\/auth\/plugins/);

    // Step 1 —the absent /auth/plugins route does not block the shell (see result 1)
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    await expect
      .poll(() => preferenceResponses.length, { message: 'the shell must attempt GET /auth/plugins after sign-in' })
      .toBeGreaterThan(0);
    for (const r of preferenceResponses) {
      expect(r.status, 'the deployed orchestration-center exposes no /auth/plugins route').toBe(404);
    }
    await openPluginManager(page);
    const overlay = page.locator('div.fixed.inset-0');
    await expect(page.getByRole('alert')).toHaveCount(0);
    await expect(page.locator('input[autocomplete="username"]')).toHaveCount(0);

    // Step 2 —toggle Execution Center off (applied locally) (see result 2)
    const executionRow = overlay.locator('div.rounded-xl').filter({ hasText: 'execution-center' }).first();
    await executionRow.getByRole('button', { name: en.pluginManagerDisable, exact: true }).click();
    await expect(nav(page).getByRole('button', { name: 'Execution Center', exact: true })).toHaveCount(0);
    expect(await disabledPluginIds(page)).toEqual(['execution-center']);

    // Step 3 —reload keeps the disabled state (browser-local list is authoritative) (see result 3)
    await overlay.getByRole('button', { name: 'Close', exact: true }).click();
    await page.reload();
    await expect(nav(page).getByRole('button', { name: 'Execution Center', exact: true })).toHaveCount(0);
    expect(await disabledPluginIds(page)).toEqual(['execution-center']);

    // Step 4 (cleanup) —toggle back on (see result 4)
    await openPluginManager(page);
    await executionRow.getByRole('button', { name: en.pluginManagerEnable, exact: true }).click();
    await expect(nav(page).getByRole('button', { name: 'Execution Center', exact: true })).toBeVisible();
    expect(await disabledPluginIds(page)).toEqual([]);
    await overlay.getByRole('button', { name: 'Close', exact: true }).click();
    await logoutViaUi(page);
  });
});

test.describe('Plugin registry —invalid or conflicting manifest', {
  annotation: caseLabels('FIT-openan-portal-plugin-registry-007', { priority: 'P0', execution: 'full', components: COMPONENTS_RC_OC }),
}, () => {
  test('FIT-openan-portal-plugin-registry-007: reject an invalid or conflicting plugin manifest and keep the others @full', async ({ page }) => {
    await seedEnglish(page);
    const baseline = (await expectedNavModel(page)).length;
    // The login redirect already mounts /registry, so capture from the start.
    const { responses: bootResponses } = captureResponses(page, new RegExp(`${MANAGE_PATTERN.source}|${WORKFLOWS_PATTERN.source}`));

    // Step 1 —intercept virtual-showroom with a 200 body that omits version (see result 1)
    const showroom = await fetchManifest(page.request, env.portalUrl(), 'virtual-showroom');
    expect(showroom.manifest, 'virtual-showroom manifest must be served').toBeTruthy();
    const { version: _omittedVersion, ...invalidBody } = showroom.manifest as PluginManifest;
    void _omittedVersion;
    await page.route('**/plugins/virtual-showroom/plugin.manifest.json', (route) =>
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(invalidBody) }));

    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    const banner = page.getByRole('alert');
    await expect(banner).toBeVisible();
    await expect(banner).toContainText(PLUGIN_FAILED);
    await expect(banner).toContainText('virtual-showroom: Invalid plugin manifest');
    await expect(banner).toContainText('manifest.version');
    await expect(nav(page).getByRole('button', { name: 'Demo Showcase', exact: true })).toHaveCount(0);
    expect((await readNavOrder(page)).length, 'the remaining plugins must register').toBe(baseline - 1);
    await expect(page.locator('input[autocomplete="username"]')).toHaveCount(0);

    // Step 2 —the remaining plugins still register and mount (see result 2)
    await nav(page).getByRole('button', { name: 'Registry Center', exact: true }).click();
    await expectManageOk(bootResponses);
    await nav(page).getByRole('button', { name: 'Orchestration Center', exact: true }).click();
    await expect
      .poll(() => bootResponses.some((r) => WORKFLOWS_PATTERN.test(r.url) && r.status === 200), { message: 'workflows must return 200' })
      .toBe(true);
    await page.goto('/showroom');
    await expect(page).toHaveURL(/\/registry$/);
    expect(pathname(page), 'the unregistered /showroom must land on /registry').toBe('/registry');

    // Step 3 —conflicting manifest: scenario-showcase declares /registry (see result 3)
    await page.unroute('**/plugins/virtual-showroom/plugin.manifest.json');
    const scenario = await fetchManifest(page.request, env.portalUrl(), 'scenario-showcase');
    expect(scenario.manifest, 'scenario-showcase manifest must be served').toBeTruthy();
    const conflictingBody = { ...(scenario.manifest as PluginManifest), routes: [{ path: '/registry', menuId: 'scenario-showcase' }] };
    await page.route('**/plugins/scenario-showcase/plugin.manifest.json', (route) =>
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(conflictingBody) }));
    await page.reload();
    const conflictBanner = page.getByRole('alert');
    await expect(conflictBanner).toBeVisible();
    await expect(conflictBanner).toContainText('scenario-showcase: Duplicate plugin id or route');
    await expect(nav(page).getByRole('button', { name: 'Registry Center', exact: true })).toBeVisible();
    await expect(nav(page).getByRole('button', { name: 'Scenario Showcase', exact: true })).toHaveCount(0);
    const { responses: conflictResponses } = captureResponses(page, MANAGE_PATTERN);
    await page.goto('/registry');
    await expectManageOk(conflictResponses);
    await expect(page).toHaveURL(/\/registry$/);

    // Step 4 (cleanup) —remove both interceptions and reload (see result 4)
    await page.unroute('**/plugins/scenario-showcase/plugin.manifest.json');
    await page.reload();
    await expect(nav(page).getByRole('button', { name: 'Registry Center', exact: true })).toBeVisible();
    await expect(page.getByRole('alert')).toHaveCount(0);
    expect((await readNavOrder(page)).length, 'all baseline nav entries must be restored').toBe(baseline);
    const { responses: finalResponses } = captureResponses(page, MANAGE_PATTERN);
    await page.goto('/registry');
    await expectManageOk(finalResponses);
  });
});

test.describe('Plugin registry —disabled plugin route', {
  annotation: caseLabels('FIT-openan-portal-plugin-registry-008', { priority: 'P1', execution: 'full', components: 'registry-center' }),
}, () => {
  test('FIT-openan-portal-plugin-registry-008: block direct access to a disabled plugin route @full', async ({ page }) => {
    await seedEnglish(page);
    cleanStorageOnce(page, DISABLED_PLUGINS_KEY);

    // Step 1 —disable Demo Showcase (see result 1)
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    await openPluginManager(page);
    const overlay = page.locator('div.fixed.inset-0');
    await expect(overlay.getByText('8', { exact: true }).first()).toBeVisible();
    const showroomRow = overlay.locator('div.rounded-xl').filter({ hasText: 'virtual-showroom' }).first();
    await showroomRow.getByRole('button', { name: en.pluginManagerDisable, exact: true }).click();
    await expect(overlay.getByText('7', { exact: true }).first()).toBeVisible();
    await expect(nav(page).getByRole('button', { name: 'Demo Showcase', exact: true })).toHaveCount(0);
    expect(await disabledPluginIds(page)).toEqual(['virtual-showroom']);
    await overlay.getByRole('button', { name: 'Close', exact: true }).click();

    // Step 2 —fresh page requests /showroom directly (see result 2)
    const { responses: freshBoot } = captureContextResponses(page.context(), new RegExp(`${MANAGE_PATTERN.source}|${MANIFEST_PATTERN.source}`));
    const freshPage = await page.context().newPage();
    await freshPage.addInitScript(
      (payload) => localStorage.setItem(payload.key, payload.value),
      { key: DISABLED_PLUGINS_KEY, value: JSON.stringify(['virtual-showroom']) },
    );
    await freshPage.goto('/showroom');
    await expect(freshPage).toHaveURL(/\/registry$/);
    await expect
      .poll(() => freshBoot.some((r) => MANAGE_PATTERN.test(r.url) && r.status === 200), { message: 'the registry sub-app must mount for the disabled route' })
      .toBe(true);
    await expect(freshPage.getByRole('button', { name: 'Demo Showcase', exact: true })).toHaveCount(0);
    expect(await disabledPluginIds(freshPage)).toEqual(['virtual-showroom']);

    // Step 3 —artifact delivery is unaffected by the runtime disable (see result 3)
    const manifestRequests = freshBoot.filter((r) => r.url.includes('/plugins/virtual-showroom/plugin.manifest.json'));
    expect(manifestRequests.length, 'the disabled plugin manifest must still be delivered').toBeGreaterThanOrEqual(1);
    for (const r of manifestRequests) {
      expect(r.status, 'the manifest response must be 200').toBe(200);
    }
    await freshPage.close();

    // Step 4 (cleanup) —re-enable Demo Showcase and re-check the route (see result 4)
    await openPluginManager(page);
    await showroomRow.getByRole('button', { name: en.pluginManagerEnable, exact: true }).click();
    await expect(nav(page).getByRole('button', { name: 'Demo Showcase', exact: true })).toBeVisible();
    expect(await disabledPluginIds(page)).toEqual([]);
    await overlay.getByRole('button', { name: 'Close', exact: true }).click();
    await page.goto('/showroom');
    await expect(page).toHaveURL(/\/showroom$/);
    await logoutViaUi(page);
  });
});

test.describe('Plugin registry —manifest permissions (product gap)', {
  annotation: caseLabels('FIT-openan-portal-plugin-registry-009', { priority: 'P1', execution: 'full', components: COMPONENTS_RC_OC }),
}, () => {
  // Product gap: menu[].permissions / routes[].permissions are reserved fields
  // (packages/portal-sdk/src/plugin-manifest.js L29/L38) and the shell does not
  // enforce them today. The case encodes the required behaviour and stays
  // skipped until enforcement lands (test-plan 搂10, plugin-registry-009 note;
  // README gap G-2). Un-skip when openan-portal implements enforcement.
  // Tracking: https://github.com/project-openan/openan-portal/issues/108
  test.fixme('FIT-openan-portal-plugin-registry-009: check manifest permission declarations on menu and route access @full', async ({ page }) => {
    await seedEnglish(page);

    // Step 1 —read the six served manifests; none declares permissions (see result 1)
    const manifests = await fetchEnabledManifests(page.request, env.portalUrl());
    for (const manifest of manifests) {
      for (const item of manifest.menu ?? []) {
        expect(item.permissions, `${manifest.id} menu must not declare permissions yet`).toBeUndefined();
      }
      for (const route of manifest.routes ?? []) {
        expect(route.permissions, `${manifest.id} routes must not declare permissions yet`).toBeUndefined();
      }
    }

    // Step 2 —substitute virtual-showroom with permissions portal:admin and reload as admin (see result 2)
    const showroom = manifests.find((m) => m.id === 'virtual-showroom') as PluginManifest;
    const gated = JSON.parse(JSON.stringify(showroom)) as PluginManifest & {
      menu: Array<Record<string, unknown>>;
      routes: Array<Record<string, unknown>>;
    };
    gated.menu[0].permissions = ['portal:admin'];
    gated.routes[0].permissions = ['portal:admin'];
    await page.route('**/plugins/virtual-showroom/plugin.manifest.json', (route) =>
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(gated) }));
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    await expect(page.getByRole('alert')).toHaveCount(0);
    await expect(nav(page).getByRole('button', { name: 'Demo Showcase', exact: true })).toBeVisible();
    await page.goto('/showroom');
    await expect(page).toHaveURL(/\/showroom$/);

    // Step 3 —a role-user session must be denied the gated entry and route (see result 3)
    const provisioned = env.nonAdminUser();
    const fixtureName = provisioned ?? 'fit-nonadmin';
    const fixturePassword = provisioned ? (env.nonAdminPassword() as string) : env.testUserPassword();
    await logoutViaUi(page);
    await loginViaUi(page, fixtureName, fixturePassword);
    await expect(nav(page).getByRole('button', { name: 'Demo Showcase', exact: true })).toHaveCount(0);
    await page.goto('/showroom');
    await expect(page).not.toHaveURL(/\/showroom$/);

    // Step 4 (cleanup) —restore the shipped artifacts (see result 4)
    await page.unroute('**/plugins/virtual-showroom/plugin.manifest.json');
    await logoutViaUi(page);
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    await page.reload();
    await expect(page.getByRole('alert')).toHaveCount(0);
    await page.goto('/showroom');
    await expect(page).toHaveURL(/\/showroom$/);
    await logoutViaUi(page);
  });
});

test.describe('Plugin registry —load-time races', {
  annotation: caseLabels('FIT-openan-portal-plugin-registry-010', { priority: 'P2', execution: 'full', components: COMPONENTS_RC_OC }),
}, () => {
  test('FIT-openan-portal-plugin-registry-010: reload and navigate rapidly while plugins are still loading @full', async ({ page }) => {
    await seedEnglish(page);

    // Step 1 —sign in and record the settled nav entries (see result 1)
    await page.goto('/');
    await loginViaUi(page, env.adminUser(), env.adminPassword());
    const settled = await readNavOrder(page);
    expect(settled.length, 'the settled shell renders 8 nav entries').toBe(8);

    // Step 2 —delay one manifest by 1.5 s and reload twice inside that window (see result 2)
    const delayedBody = JSON.stringify(((await fetchManifest(page.request, env.portalUrl(), 'scenario-showcase')).manifest) as PluginManifest);
    await page.route('**/plugins/scenario-showcase/plugin.manifest.json', async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 1500));
      await route.fulfill({ status: 200, contentType: 'application/json', body: delayedBody }).catch(() => undefined);
    });
    const supersededReload = page.reload().catch(() => undefined);
    await page.reload();
    await supersededReload;
    // While the delayed manifest is pending the shell only renders the Loading placeholder
    await expect(page.getByText('Loading...', { exact: true })).toBeVisible();
    await expect(nav(page)).toHaveCount(0);
    await expect(page.locator('main')).toHaveCount(0);

    // Step 3 —the surviving document settles with a consistent shell (see result 3)
    await expect(nav(page).getByRole('button', { name: 'Registry Center', exact: true })).toBeVisible({ timeout: 20_000 });
    expect(await readNavOrder(page), 'no duplicated label may remain').toEqual(settled);
    await expect(page.getByRole('alert')).toHaveCount(0);

    // Step 4 —hold /rest/v1/orchestrate/workflows and switch routes mid-flight (see result 4)
    let releaseWorkflows: (() => void) | undefined;
    await page.route('**/rest/v1/orchestrate/workflows', async (route) => {
      await new Promise<void>((resolve) => { releaseWorkflows = resolve; });
      await route.abort('timedout').catch(() => undefined);
    });
    await nav(page).getByRole('button', { name: 'Orchestration Center', exact: true }).click();
    await nav(page).getByRole('button', { name: 'Registry Center', exact: true }).click();
    await expect(page).toHaveURL(/\/registry$/);
    expect(pathname(page), 'the route switch must land on /registry').toBe('/registry');
    await expect(page.getByText(registryApp.statsTotalEn, { exact: true })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Build Workflow' })).toHaveCount(0);
    await expect(page.getByRole('heading', { name: 'orchestration.build_workflow' })).toHaveCount(0);
    await expectNoPluginBoundary(page);

    // Step 5 (cleanup) —release the held response, remove interceptions, re-assert (see result 5)
    releaseWorkflows?.();
    await page.unroute('**/rest/v1/orchestrate/workflows');
    await page.unroute('**/plugins/scenario-showcase/plugin.manifest.json');
    const { responses: finalResponses } = captureResponses(page, MANAGE_PATTERN);
    await page.reload();
    await expectManageOk(finalResponses);
    expect((await readNavOrder(page)).length, '8 entries after cleanup reload').toBe(8);
    await expect(page.getByRole('alert')).toHaveCount(0);
  });
});
