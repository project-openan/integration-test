# openan-portal FIT — Tracking Issue Drafts (26-winter)

> Found by: [integration-test PR #47](https://github.com/project-openan/integration-test/pull/47) (e2e Playwright suite, `e2e-frontend/openan-portal/`, 28 cases; local-stack verification baseline 26 passed / 1 failed / 1 skipped).
> Each draft below is ready to paste into the target repository's issue tracker. After creation, back-link the issue numbers into PR #47, the package README gap register (G-1..G-10) and the affected case annotations.

---

## Issue 1 — G-2 → `openan-portal`

**Title:** Portal does not enforce plugin manifest `permissions` (menu[].permissions / routes[].permissions reserved but pass-through)

**Body:**

The plugin manifest contract reserves `menu[].permissions` and `routes[].permissions` as "future use" (`packages/portal-sdk/src/plugin-manifest.js` L29/L38), but neither the navigation filter (`portal/src/components/header/index.jsx` menuItems) nor the route table (`portal/src/PortalApp.jsx` routes) reads them. Any session can see and enter any plugin route regardless of declared permissions.

**Found by:** integration-test PR #47 — case `FIT-openan-portal-plugin-registry-009` (P1), currently `test.fixme` because the required behaviour is not implemented (package README G-2).

**Required behaviour (the FIT contract):**

1. A manifest declaring `permissions: ["portal:admin"]` on `menu[0]`/`routes[0]`: a session holding the permission sees the nav entry and can open the route (admin → visible/usable).
2. A session without the permission: the nav entry is not rendered and a direct URL visit is replaced by an enabled route (no error banner — the entry simply does not exist for that session).
3. Backend APIs are unchanged; this is a UI-level gate.

**Repro:** intercept `GET /plugins/virtual-showroom/plugin.manifest.json` and fulfil with the served manifest plus `permissions:["portal:admin"]` on `menu[0]` and `routes[0]`; sign in as admin (entry visible, /showroom mounts), then sign in as a role=user session (entry absent, /showroom direct visit replaced by /registry). Today BOTH sessions see and enter the route.

**Acceptance:** the FIT case above is enabled (remove `test.fixme` in integration-test PR #47) and passes; `validateManifestMetadata` keeps accepting the field; behaviour documented in `openan-portal/README.md` (Plugin Spec).

---

## Issue 2 — G-6 → `registry-center`

**Title:** Portal bundle: the load-failure toast (`toast.load_failed`) never renders when `agent-cards/manage` fails inside the Portal

**Body:**

When the Registry Center sub-app runs inside the Portal and its data API fails, the expected self-owned error toast (`registry.toast.load_failed` = "Failed to load agents.") never appears — the UI silently falls back to an empty registry ("No agents found").

**Found by:** integration-test PR #47 — case `FIT-openan-portal-subapp-mount-007` (P0; the only failing case of the 28-case local verification, 26/28 pass).

**Evidence chain:**

1. The bundle contains the failure path — minified: `catch{E('toast.load_failed','error'),l([])}` — present in BOTH the committed `portal/public/plugins/registry-center/index.js` AND a fresh `npm run build:plugin` output (source: `registry_center/index.jsx` fetchData catch, L350-356).
2. The 500 reaches the browser: network log shows `[500] GET /api/registry-center/rest/v1/registry-center/agent-cards/manage`; an in-page `fetch` probe returns 500.
3. The catch branch runs: `setAgents([])` takes effect (stats bar renders 0) — the toast state update sits in the same batch.
4. The toast element never enters the DOM: `document.querySelector('.animate-toast')` is null across 8.5 s of 150 ms sampling (also checked `body.innerText` for both the key and the localized text). No console errors, no pageerror, no error-boundary fallback.

**Prime suspect:** the toast is rendered as `<AnimatePresence>{toast && createPortal(<motion.div .../>, document.body)}</AnimatePresence>` (`registry_center/index.jsx` L909-928) — an `AnimatePresence` whose child is a `createPortal` node. Portal children detach from AnimatePresence's child-tracking subtree; this combination is a known framer-motion pitfall. Note the same pattern exists in the heartbeat monitor toast.

**Repro:** portal + registry bundle; intercept `**/api/registry-center/**` → 500; open/reload `/registry`; sample for `.animate-toast` — never appears. Standalone-mode repro (registry web served by its own Vite, same interception) is the suggested next step to isolate bundle-vs-component.

**Acceptance:** the failure toast renders inside the portal bundle; `FIT-openan-portal-subapp-mount-007` passes on the deployed stack.

---

## Issue 3 — G-7 → `orchestration-center` (deployment/configuration)

**Title:** FIT/UI test environments require a raised `/auth/login` rate limit (`flowcontrol.ratelimit.login`)

**Body:**

`LoginRateLimiter` throttles `/rest/v1/orchestrate/auth/login` to **5 requests/min/IP** by default (`orchestrate/server/middleware.py`; `flowcontrol.ratelimit.login`, persisted in `etc/conf/server.properties`). A browser UI suite performs one login per case (~25 logins in a 28-case run), so after the fifth login within a minute every subsequent login returns 429 and the portal stays on the login card — cascading failures unrelated to product behaviour.

**Found by:** integration-test PR #47 — local full-suite runs collapsed to 8-11 passes until the limit was raised; README G-7.

**Evidence:** 6 consecutive logins from one IP → `200,200,200,200,200,429`; with `flowcontrol.ratelimit.login=1000` the same sequence is all 200 and the full suite is stable (26 passed).

**Request:** the FIT environment deployment (and any environment running browser-level suites) sets `flowcontrol.ratelimit.login` to ≥1000 (server.properties / server.conf). The production-facing default does not need to change.

**Acceptance:** the openan-portal FIT suite runs the full 28 cases on the deployed FIT environment without 429s.

---

## Issue 4 — G-3 → `orchestration-center`

**Title:** Implement `GET/PUT /rest/v1/orchestrate/auth/plugins` for per-user plugin preferences

**Body:**

The Portal shell calls `GET /rest/v1/orchestrate/auth/plugins` (per-user disabled-plugin list) once authenticated and `PUT .../auth/plugins` on every toggle (`portal/src/service/api.js` `getDisabledPlugins`/`setDisabledPlugins`; `PortalApp.jsx` L159-183). The endpoint is not implemented: GET returns 404, so per-user plugin preferences silently degrade to the browser-local `openan-disabled-plugins` list and never follow the account.

**Found by:** integration-test PR #47 — case `FIT-openan-portal-plugin-registry-006` codifies the degradation as the current contract (asserts the 404 capture and the localStorage persistence). Pre-registered as plan §10 risk (openan-portal-test-plan.md).

**Requested endpoints** (shape per the Portal client):

- `GET /rest/v1/orchestrate/auth/plugins` → `{ code, data: { disabled_plugins: string[], stored: boolean } }` (`stored:false` = account never saved preferences)
- `PUT /rest/v1/orchestrate/auth/plugins` body `{ disabled_plugins: string[] }` → persists per account; sessions of the account observe the saved list on next `GET`

**Acceptance:** FIT-openan-portal-plugin-registry-006 is updated to assert server-side persistence (and remains green when the endpoint is present), and a regression case verifies the preference follows the account across browsers.

---

## Issue 5 — G-1 → `openan-portal`

**Title:** Docs/artifact drift: README says five bundles while six are enabled; observation-center ships a grouped menu

**Body:**

1. `openan-portal/README.md` states "five independent bundles" while `portal/bundled-plugins.json` enables **six** (registry-center, orchestration-center, observation-center, virtual-showroom, an-ontology, scenario-showcase). The integration suite therefore derives the enabled set from `bundled-plugins.json` at run time rather than trusting the README.
2. The shipped `portal/public/plugins/observation-center/plugin.manifest.json` declares **two menu items sharing `group: "Observation Center"`** (orders 7/8) and the updated `plugins/execution-center/plugin.manifest.js` (0.2.4) declares a two-entry `group: "Execution Center"` — so the deployed shell renders **5 flat buttons + 3 group buttons** (8 entries / 10 leaves). ~~The integration case table wording assumed a flat "Observation Center" entry~~ — **RESOLVED**: the case-table revision (2026-12-01, `nav_baseline:5 flat + 3 group / 10 leaves / 8 buttons`) already encodes the runtime-derived baseline, and the suite asserts the served-manifest contract. Remaining: confirm the grouping is intended and keep the README bundle count accurate.

**Found by:** integration-test PR #47 — package README G-1; case `FIT-openan-portal-plugin-registry-002` (nav generated in manifest order with grouped menus).

**Acceptance:** README corrected to six bundles; the execution-center/observation-center grouping confirmed as intended (traceable to openan-portal PR #101); the integration case-table wording already aligned.
