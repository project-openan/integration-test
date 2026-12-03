# openan-portal (26-winter) Test Report — Draft

> Version: v0.1 (draft) | Date: 2026-12-03 | Prepared by: FIT automation run (harness `e2e-frontend/openan-portal/`) | Review status: Pending review
> Related test plan: [docs/plans/26-winter/openan-portal-test-plan.md](../plans/26-winter/openan-portal-test-plan.md) | Version milestone: `26-winter`
> Tracking PR: [integration-test#47](https://github.com/project-openan/integration-test/pull/47) | Issue drafts: [docs/plans/26-winter/openan-portal-issues-draft.md](../plans/26-winter/openan-portal-issues-draft.md)
> Scope note: this draft covers the **FIT automation bring-up** — the 28 rows of the pre-revision case table, executed on a local process stack. The final FIT report (plan §9, due 2026-12-18) supersedes it once the WG-cluster run and the full entry/exit gate complete.

---

## 1. Test Overview

### 1.1 Test Objects and Versions

| Component | Repository | Version under test | Notes |
|------|------|---------------------------|------|
| Portal shell | `openan-portal` (workspace `openan-website` 1.1.0) | working tree @ run time (post PR #101 breadcrumb feature; execution-center plugin 0.2.4 grouped menu) | Served by the Vite dev server (`npm run dev` equivalent, port 3003); the release-image run is the WG environment's concern |
| Portal SDK | `openan-portal/packages/portal-sdk` | workspace link | Canonical loader; drift vs sub-app copies is plan §10 R-5 |
| Registry Center sub-app | `registry-center` → `registry-center-web` | committed bundle 0.2.0 (`portal/public/plugins/registry-center/`) | Bundle artifact is the SUT; upstream source moved after e6d340a4ba (noted in the CSV) |
| Orchestration Center sub-app | `orchestration-center` → `workflow-designer` | committed bundle 0.1.0 (`portal/public/plugins/orchestration-center/`) | 0.1.0 bundle is the SUT per the CSV note |
| Orchestration Center backend | `orchestration-center` | working tree @ run time | `/rest/v1/orchestrate/auth/*` + `/auth/users` + register; file AND PostgreSQL modes both exercised |
| Registry Center backend | `registry-center` | working tree @ run time | HTTP-dev profile (TLS/signature/owner-isolation off); file persistence |
| Observation dataset | observation-center bundle 1.19.5 | committed | Covered only as nav/artifact data (plugin-registry-014 not yet automated) |

### 1.2 Test Scope

The case table was revised on 2026-12-01 (34 rows: nav baseline re-derived as **5 flat + 3 group / 10 leaves / 8 buttons** after execution-center 0.2.4 became a grouped plugin; six rows added — plugin-registry-011..015, execution-replay-001, execution-statistics-001/002).

- This PR automates the **original 28 rows** (all `Automatable=Yes`; `Automated Test` column backfilled).
- The **6 newly added rows are not automated yet** (follow-up scope; see §5).

### 1.3 Test Environment

| Item | Value |
|----|------|
| Deployment mode | Local process stack — portal Vite dev server (:3003, same gateway contract as nginx via `scripts/backend-proxy.js`) + orchestration-center (`python -m orchestrate.start`, :5011) + registry-center (`python -m agent_registry.start`, :5005, HTTP-dev profile) |
| Orchestration persistence | Both modes exercised: **file** (access_password) and **PostgreSQL** (user store, `auth.register.enabled=true`, seeded admin) — PostgreSQL 16.16 local instance, isolated database `orchestration_center_fit` |
| Browser | Playwright Chromium 159 (bundled), viewport 1366×768, 2 workers |
| LLM dependency | None — no case asserts model-generated text |
| Runtime | Windows host, Node 24.14.1, @playwright/test 1.62.1, TypeScript 5.9 |

### 1.4 Execution Period and Personnel

| Item | Content |
|----|------|
| Execution period | 2026-12-02 ~ 2026-12-03 |
| Executor | FIT automation (harness authored this cycle) |
| Test owner | Portal WG (per CSV `Test Owner`) |

---

## 2. Case Execution Results

### 2.1 Overall Data (PostgreSQL user-store mode — the CSV preconditions' configuration)

| Metric | Value | Target | Met |
|------|------|------|---------|
| Number of planned cases (this PR) | 28 | — | — |
| Case execution rate | 27/27 executed (1 fixme excluded) | — | — |
| Case pass rate (executed) | 26/27 = 96.3% | FIT ≥95% | Yes |
| P0 pass rate | 7/8 = 87.5% | =100% | **No — subapp-mount-007 fails on G-6 (registry-center defect)** |
| P1 pass rate | 13/14 = 92.9% | =100% | **No — subapp-mount-007 (P1 in the pre-revision table)** |
| P2 pass rate | 6/6 = 100% | ≥80% | Yes |
| Failed case archiving rate | 1/1 = 100% | =100% | Yes (G-6 issue draft) |

File mode (additional run): 24 passed / 3 failed / 1 skipped — shell-007/008 additionally fail because file mode has no user store (CSV preconditions require `persistence_mode postgresql or mysql` for those rows).

### 2.2 Results by Test File

| File | Executed | Passed | Failed | Skipped (reason) |
|------|--------|------|------|------|
| `test-portal-shell.spec.ts` | 9 | 9 | 0 | 0 |
| `test-subapp-mount.spec.ts` | 9 | 8 | 1 — subapp-mount-007 (G-6) | 0 |
| `test-plugin-registry.spec.ts` | 9 | 9 | 0 | 1 — plugin-registry-009 (`test.fixme`, G-2) |

Runtime: full suite ≈ 50-80 s (2 workers).

### 2.3 Automation and Execution Layer Statistics

| Metric | Value |
|------|------|
| Automation rate (pre-revision 28 rows) | 28/28 (P0/P1 = 100%) |
| Automation rate (revised 34 rows) | 28/34 — plugin-registry-011..015 and execution-replay-001 / execution-statistics-001/002 are pending automation (follow-up) |
| smoke / full | 6 / 22 |
| `skip-temporarily` / `fixme` (issue-backed) | 1 — plugin-registry-009 (G-2, permissions enforcement pending; issue draft ready) |

### 2.4 Known Failures (defect-attributed, none environment-blocked after DB mode)

| Case | Result | Root cause | Tracking |
|------|------|------|------|
| subapp-mount-007 | Failing | **G-6**: the registry sub-app's load-failure toast (`toast.load_failed`) never renders inside the portal bundle — the catch→toast path exists in the bundle (verified in the committed artifact AND a fresh `build:plugin`), the 500 reaches the browser, but no `.animate-toast` element ever enters the DOM | registry-center issue draft (§ Issue 2) |

### 2.5 Stability

Two consecutive full runs per persistence mode produced identical result sets (PostgreSQL: 26/1/1 twice; file: 24/3/1 twice). No inter-run flake after the login rate limit (G-7) was accommodated.

---

## 3. Defects and Gaps Found

| ID | Summary | Owner | Issue draft |
|----|------|------|------|
| G-1 | README says five bundles while six are enabled; execution-center 0.2.4 / observation-center grouped menus to be confirmed | openan-portal | § Issue 5 |
| G-2 | `permissions` reserved but not enforced (plugin-registry-009 fixme) | openan-portal | § Issue 1 |
| G-3 | `/auth/plugins` endpoints missing (plugin-registry-006 codifies the degradation) | orchestration-center | § Issue 4 |
| G-6 | registry sub-app failure toast never renders (subapp-mount-007 failure) | registry-center | § Issue 2 |
| G-7 | login rate limit 5/min/IP requires raise for UI suites | orchestration-center (deployment) | § Issue 3 |
| G-8/G-9/G-10 | CSV wording vs verified behaviour (sub-app gateway path; register envelope code; 403 refusal envelope) — corrected in the same PR | integration-test (this CSV) | PR commit |

Additional product findings encoded by the 2026-12-01 case-table revision (not yet automated): the AN Ontology / Third-party Observability zh-localization gap (plugin-registry-011 step 5), the 60 s plugin deadline (plugin-registry-012), the observation dataset deployment asset (plugin-registry-014), execution replay/statistics `pending_product_fix` items (execution-replay-001, execution-statistics-002).

---

## 4. Entry/Exit Criteria Mapping

| Gate | Requirement | Status |
|------|------|---------|
| TRR entry | P0/P1 pass rate 100%, P2 ≥80% | **Blocked by G-6 only** — after the registry-center fix, PostgreSQL-mode run reaches 27/27 executed |
| TRR entry | `npm run plugins:validate` passes on the release image | plugin-registry-001 passes (artifact contract); plugin-registry-013 (release.json byte-level gate) pending automation |
| FIT exit | Overall ≥95%, failures archived, no open P0 | 96.3% executed pass rate; G-6 archived with repro; no open P0 besides subapp-mount-007 |
| Localization | — | plugin-registry-011 step 5 (zh fallback) is a pre-declared expected failure of the NEW row, not part of this PR's 28 |

---

## 5. Follow-ups

1. Create the five issues (drafts ready) and back-link them into PR #47, the package README G-register and the affected case annotations.
2. Automate the six new rows (plugin-registry-011..015, execution-replay-001, execution-statistics-001/002) — several need `pending_product_fix` resolution first.
3. WG-cluster FIT run on the release image (plan §9, due 2026-12-18) — needs `PORTAL_URL`/credentials/`REGISTRY_API_URL` and the G-7 rate-limit accommodation.
