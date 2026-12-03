# openan-portal Automated Tests

This directory is the automated test package for the `openan-portal` module of the
OpenAN integration-test repository (profile: **Vitest-free Playwright + TypeScript**,
`language_profile: js`), verifying that the unified pluggable portal delivers the
shell / sub-app-mount / plugin-registry integration contracts on the deployed stack.

> Layering note: this is the FIT (UI) integration layer only — it asserts contracts
> BETWEEN the portal shell and deployed components (HTTP status of APIs the page
> calls, URL/route resolution, DOM readiness, session behavior). Unit tests live in
> the `openan-portal` repo (Vitest); business flows inside sub-apps belong to their
> own FIT tables. Orchestration doc (this file) = the skill's `tests/README.md`,
> adapted to the plan-mandated package path (see "Deviations").

Source of truth: `docs/plans/26-winter/testcases-openan-portal.csv` (28 cases, all
`language_profile: js`, all `Automatable=Yes`, `protocol_primitive: none`).
Plan: `docs/plans/26-winter/openan-portal-test-plan.md` (v0.2).

## Test scope

| Case ID | What it verifies | Type | Priority | Strategy |
| --- | --- | --- | --- | --- |
| FIT-openan-portal-portal-shell-001 | Boot without session: 200 HTML, `auth/check` unauthenticated, login card, no nav | Functional Test | P0 | smoke |
| FIT-openan-portal-portal-shell-002 | Sign-in: login 200 (admin/role), HttpOnly cookie, manifest-driven nav, 6 manifests 200 | Functional Test | P0 | smoke |
| FIT-openan-portal-portal-shell-003 | Deep link `/orchestration` guarded until sign-in, then route resumes | Functional Test | P1 | full |
| FIT-openan-portal-portal-shell-004 | Logout: 200, cookie cleared, login card, no sub-app API after logout | Functional Test | P1 | full |
| FIT-openan-portal-portal-shell-005 | EN↔zh switch persists across reload (`i18nextLng`), localized labels | Functional Test | P1 | full |
| FIT-openan-portal-portal-shell-006 | dark↔light toggle persists across reload (`html.dark`, `colorScheme`, `theme`) | Functional Test | P1 | full |
| FIT-openan-portal-portal-shell-007 | Admin `/users` route: list API 200, admin row rendered, anonymous guard | Functional Test | P2 | full |
| FIT-openan-portal-portal-shell-008 | Non-admin: menu gate, `/users`→`/registry` redirect, backend 403 `Admin role required` | Functional Test | P1 | full |
| FIT-openan-portal-portal-shell-009 | Revoked session (out-of-band): stale cookie dropped on host-scope 401, no restore | Exception Test | P2 | full |
| FIT-openan-portal-subapp-mount-001 | Registry sub-app mounts at `/registry`, gateway data path, fixture AgentCard rendered | Functional Test | P0 | smoke |
| FIT-openan-portal-subapp-mount-002 | Orchestration sub-app mounts at `/orchestration`, workflows/templates 200 | Functional Test | P0 | smoke |
| FIT-openan-portal-subapp-mount-003 | One session shared across sub-apps (same `session_token` on both gateways) | Functional Test | P1 | full |
| FIT-openan-portal-subapp-mount-004 | Bookmarked deep links boot directly into sub-apps with a live session | Functional Test | P1 | full |
| FIT-openan-portal-subapp-mount-005 | Unknown route redirects (replace) to the first plugin route | Functional Test | P1 | full |
| FIT-openan-portal-subapp-mount-006 | Component-scope 401 does NOT clear the host session | Exception Test | P2 | full |
| FIT-openan-portal-subapp-mount-007 | Sub-app 500 / timeout keeps the shell authenticated; failures isolated | Exception Test | P0 | full |
| FIT-openan-portal-subapp-mount-008 | Theme + locale propagate into mounted sub-apps (inline styles, localized labels) | Functional Test | P1 | full |
| FIT-openan-portal-subapp-mount-009 | Route change releases the previous sub-app instance (real unmount, refetch) | Functional Test | P1 | full |
| FIT-openan-portal-plugin-registry-001 | `/plugins/<id>/` artifacts: 6 manifests, UMD marker, unique routes, no-cache | Functional Test | P0 | smoke |
| FIT-openan-portal-plugin-registry-002 | Nav generated in manifest order, grouped menu navigation | Functional Test | P0 | smoke |
| FIT-openan-portal-plugin-registry-003 | Skill Center iframe mount contract + `openan-lang` postMessage forwarding | Functional Test | P1 | full |
| FIT-openan-portal-plugin-registry-004 | Runtime disable/re-enable: nav, route, localStorage, dialog counters | Functional Test | P1 | full |
| FIT-openan-portal-plugin-registry-005 | Failing bundle isolated: role=alert banner, other sub-apps still mount | Exception Test | P1 | full |
| FIT-openan-portal-plugin-registry-006 | Missing `/auth/plugins` endpoint degrades to browser-local preference | Exception Test | P2 | full |
| FIT-openan-portal-plugin-registry-007 | Invalid / duplicate-route manifests rejected in isolation | Exception Test | P0 | full |
| FIT-openan-portal-plugin-registry-008 | Disabled plugin route unreachable even on cold boot; artifacts still served | Functional Test | P1 | full |
| FIT-openan-portal-plugin-registry-009 | Manifest `permissions` declarations gate menu + route (product gap → fixme) | Functional Test | P1 | full |
| FIT-openan-portal-plugin-registry-010 | Reload/navigate races while plugins load: Loading-only shell, stale load not replayed | Exception Test | P2 | full |

### By test file

| File | Covered case IDs | Description |
| --- | --- | --- |
| `test-portal-shell.spec.ts` | portal-shell-001..009 | Shell boot, auth lifecycle, theme/i18n, admin gates, revocation |
| `test-subapp-mount.spec.ts` | subapp-mount-001..009 | Registry/orchestration sub-app mount, session sharing, isolation, propagation, lifecycle |
| `test-plugin-registry.spec.ts` | plugin-registry-001..010 | Artifact gate, nav model, onboarding, enable/disable, manifest rejection, races |

## Directory structure

Per the module test plan §3.4/§11 (overrides the generic `e2e/<feature>/` default of
the skill; one spec per topic, helpers under `fixtures/`):

```text
e2e-frontend/openan-portal/
├── playwright.config.ts          # deployed-entry target, 1366×768, trace/screenshot on failure
├── package.json                  # @playwright/test + typescript
├── tsconfig.json
├── fixtures/
│   ├── env.ts                    # env-only config (PORTAL_URL, credentials, registry base)
│   ├── locales.ts                # locale fixtures pinned from component sources (with citations)
│   ├── labels.ts                 # mandatory annotation set: feature/environment/components/priority/execution/case_id/milestone
│   ├── auth.ts                   # login card / logout / auth-check / request+response capture
│   ├── registry.ts               # AgentCard fixture client (create/get/delete, mTLS optional)
│   ├── manifests.ts              # served-manifest reader + nav model (mirrors shell logic)
│   └── portal.ts                 # theme/i18n/plugin-manager locators & assertions
├── test-portal-shell.spec.ts     # portal-shell-001..009
├── test-subapp-mount.spec.ts     # subapp-mount-001..009
└── test-plugin-registry.spec.ts  # plugin-registry-001..010 (009 = test.fixme until enforcement)
```

## fixtures / test data

1. **Fresh browser context per test** (Playwright default): no `session_token`
   cookie, no localStorage; `i18nextLng=en` seeded via `addInitScript` (CSV
   preconditions 3/4 of shell-001).
2. **AgentCard fixtures** (`fixtures/registry.ts`, shape from
   `e2e/openan-installation/utils/agentcard.py`): `FITPortal/fit-portal-agent`
   (subapp-mount-001), `FITPortal/fit-portal-lifecycle` (subapp-mount-009),
   plus self-sufficiency cards for subapp-mount-003/008 preconditions. Created in
   the case, deleted in teardown, deletion verified by an empty detail query.
3. **Non-admin fixture** (shell-008 / plugin-registry-009): self-registered
   `fit-nonadmin` via `POST .../auth/register` (needs `auth.register.enabled=true`),
   or the provider-provisioned `PORTAL_NONADMIN_USER`; deleted over the admin API.
4. **Locale fixtures** (`fixtures/locales.ts`): pinned values from
   `portal/src/i18n/base-{en,zh}.json`, `registry-center-web/src/locales/*`
   (`registry.stats_total`, `toast.load_failed`), `workflow-designer/src/locales/*`
   (`orchestration.build_workflow`), skill-center `skills.title`.
5. **Manifest fixtures read from the deployment**: the six enabled ids of
   `portal/bundled-plugins.json` fetched live from `/plugins/<id>/plugin.manifest.json`;
   nav model computed at runtime (contract assertion, robust to label drift).
6. **Negative injection**: `page.route` per case only — manifest 500, substitute
   bodies (missing version / duplicate route), component 401, 500, abort(timedout),
   1.5 s delayed fulfil, held response — all removed in the cleanup step.

## Environment variables

All from the repo-root `e2e/.env.template` (copy to `.env` locally; **never commit
`.env`**; the portal group must be (re-)synced into the template at generation time):

```bash
# ---------- openan-portal Frontend FIT ----------
PORTAL_URL=http://<ingress-host>:8080    # required
PORTAL_ADMIN_USER=admin                  # required
PORTAL_ADMIN_PASSWORD=...                # required
REGISTRY_API_URL=                        # fixture cases; fallback REGISTRY_CENTER_URL
PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH=     # optional
PORTAL_TEST_USER_PASSWORD=               # optional (disposable fit-nonadmin password)
PORTAL_NONADMIN_USER=                    # optional (provisioned non-admin)
PORTAL_NONADMIN_PASSWORD=                # optional
PLAYWRIGHT_WORKERS=2                     # optional
```

| Variable | Purpose | Default behavior |
| --- | --- | --- |
| `PORTAL_URL` | Portal entry (release image, container port 8080) | missing → clear error, no run |
| `PORTAL_ADMIN_USER/PASSWORD` | Sign-in fixture for P0/P1 UI cases | missing → clear error |
| `REGISTRY_API_URL` | Registry API base for AgentCard fixtures | falls back to `REGISTRY_CENTER_URL`; missing → fixture cases error |
| `REGISTRY_CLIENT_CERT/KEY` | mTLS client cert (strict owner isolation deployments) | absent → direct call (relaxed mode) |
| `PORTAL_TEST_USER_PASSWORD` | Password of the disposable self-registered fixture | documented default, not a real credential |
| `PORTAL_NONADMIN_USER/PASSWORD` | Provisioned non-admin account | absent → self-register `fit-nonadmin` |
| `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` | Browser binary override in CI images | absent → Playwright-managed Chromium |
| `PLAYWRIGHT_WORKERS` | Parallel workers | default 2 |

## Cross-component topology (Component Deps ≠ n/a)

Not started by the suite — real-environment execution against the deployed stack
(plan §3.3: no mocked backends; interception only for negative cases, removed in-case).

| Service | Source | Provided by | Portal path |
| --- | --- | --- | --- |
| openan-portal (nginx, 8080) | openan/openan-portal | Environment provider | entry under test |
| orchestration-center | openan/orchestration-center | Environment provider | `/api/orchestrate/*` (host auth), `/rest/v1/orchestrate/*` (sub-app) |
| registry-center | openan/registry-center | Environment provider | `/api/registry-center/*` (plugin gateway), direct `REGISTRY_API_URL` for fixtures |

Readiness: the artifact-gate case (plugin-registry-001) validates `/plugins/*`
before mount cases; auth reachability is asserted by `auth/check` on every boot.

## Suite lifecycle

Setup (per test): fresh context → seed `i18nextLng=en` → (fixture cases) create
AgentCard / register non-admin → navigate.

Teardown (per test, asserted): delete fixture AgentCard (detail query returns
empty list) → delete `fit-nonadmin` (user list re-queried without it) → remove all
`page.route` handlers → restore localStorage defaults (en, dark, no disabled
plugins) → logout + `auth/check` reports `authenticated=false`.

## Running

```bash
cd e2e-frontend/openan-portal
npm install && npx playwright install chromium

# all 28
npm run test

# local self-check (fast subset — execution_strategy=smoke, 6 cases, PR gate)
npm run test:smoke            # = npx playwright test --grep @smoke

# Daily layer (execution_strategy=full, 22 cases)
npm run test:full             # = npx playwright test --grep @full

# filter by case ID
npx playwright test --grep "FIT-openan-portal-subapp-mount-007"

npm run typecheck             # tsc --noEmit (minimal validation)
npm run show-report           # HTML report (trace/screenshot of failures)
```

Minimal validation before delivery: `npm run typecheck` + `npx playwright test
--list` (28 collected, 6 smoke / 22 full, 1 fixme).

## Known limitations & registered gaps

1. **G-1 nav-model drift** (tracked: [openan-portal#109](https://github.com/project-openan/openan-portal/issues/109)): CSV plugin-registry-002 expects "7 flat + 1 group",
   but the shipped `observation-center` manifest groups its two menu items under
   "Observation Center" → deployed shell renders 6 flat + 2 groups (8 entries).
   The suite asserts the served-manifest contract (runtime nav model) instead of
   the hard-coded split; file a defect against openan-portal artifacts/docs.
2. **G-2 permissions not enforced** (plugin-registry-009; tracked: [openan-portal#108](https://github.com/project-openan/openan-portal/issues/108)): reserved manifest field,
   shell pass-through today → `test.fixme` with the gap issue reference; encode
   the required behaviour for when enforcement lands.
3. **G-3 `/auth/plugins` missing** in orchestration-center (tracked: [orchestration-center#236](https://github.com/project-openan/orchestration-center/issues/236); plan §10): codified by
   plugin-registry-006 (asserts 404 capture + localStorage degradation).
4. **G-4 SkillHub mount**: `/skillhub-app/` has no nginx location (SPA fallback);
   plugin-registry-003 asserts iframe/postMessage contract only.
5. **G-5 agent name renders as heading only in card view** (deviation note 2);
   suite uses exact-text assertions.
6. **G-6 registry sub-app load-failure toast never renders** (subapp-mount-007; tracked: [registry-center#107](https://github.com/project-openan/registry-center/issues/107)):
   when the manage API fails inside the portal, the registry sub-app shows no
   toast. Verified with BOTH the committed artifact AND a fresh
   `npm run build:plugin` from current source: the bundle contains the
   `catch { showToast('toast.load_failed') }` path (minified) and the 500
   reaches the browser, yet no `.animate-toast` element ever appears in the
   DOM (150 ms sampling over 8 s). Root cause needs registry-center
   investigation (framer-motion `AnimatePresence` + `createPortal` interaction
   inside the UMD bundle is the prime suspect). The CSV assertion is the
   release contract; the case legitimately fails until registry-center fixes
   the render path.
7. **G-7 login rate limit** (tracked: [orchestration-center#235](https://github.com/project-openan/orchestration-center/issues/235)): orchestration-center throttles `/auth/login` to
   **5/min/IP** (`flowcontrol.ratelimit.login`, server.properties). A 28-case
   suite exceeds it quickly → cascading 429 login failures. Test environments
   must raise the limit (local stack: 1000 set in the uncommitted local
   `server.properties`); otherwise the suite is unusable on the deployed FIT
   environment.
8. **G-8 sub-app orchestration gateway path**: in portal-plugin mode the
   orchestration sub-app actually calls **`/api/orchestrate/rest/v1/orchestrate/*`**
   (`workflow-designer getPortalAwareBaseUrl()`), not the bare
   `/rest/v1/orchestrate/*` stated in the CSV (that path is only the nginx
   compatibility route for independently-built plugins). Captures accept both.
9. **G-9 self-registration success shape**: OC returns HTTP **200** with the
   envelope `{"code": 201, ...}` (`response_utils.created`), not HTTP 201 as
   the CSV wording implies; duplicate names return HTTP 409. The suite accepts
   both shapes.
10. **G-10 refusal envelope**: `GET /auth/users` as a non-admin returns 403
    wrapped in the standard envelope `{"code":403,"message":"Admin role
    required"}` in SQL mode, while file mode returns the bare FastAPI
    `{"detail": ...}` body. The suite accepts both shapes.

## Local-stack verification (2026-12-03)

Full suite executed against the local stack (portal Vite dev :3003 →
orchestration-center :5011 PostgreSQL user-store mode (uth.register.enabled=true)
+ registry-center :5005 HTTP-dev profile), stable across consecutive runs:

- **26 passed / 1 failed / 1 skipped** — the single failure is subapp-mount-007
  (G-6 product defect); plugin-registry-009 runs as test.fixme (G-2).
- The smoke subset (6 cases, PR gate) is green in every run.
- Deployment prerequisites exercised by the stack: user store with the built-in
  admin account, uth.register.enabled=true, and the login rate limit raised
  (G-7).
## Deviations from skill defaults (for traceability)

- Package path: `e2e-frontend/openan-portal/` per test-plan §11 (integration-test
  repo is the FIT hub; the skill default `e2e/<feature>/` inside the component
  repo would violate the plan's archive contract).
- Spec naming: `test-<topic>.spec.ts` per plan §3.4 (supersedes js.md's
  `{module}.{scenario}.spec.ts`).
- This README sits at the package root (`e2e-frontend/openan-portal/README.md`),
  the js-profile equivalent of the skill's `tests/README.md`.
