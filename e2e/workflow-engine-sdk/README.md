# workflow-engine-sdk Automated Tests

This directory is the automated test package for the `workflow-engine-sdk` module of `openan/integration-test` (profile: pytest + pytest-asyncio), verifying that the Python SDK (`workflow-exec-engine`, source install) executes a PSOP DAG correctly, dispatches Task-T over A2A-T to the AgentCard-declared agent and skill, exposes ordered state events, and hands results back through the documented callback contract.

> Layering: this package is **e2e/FIT only** — the SDK is exercised as an embedded library with `StubWorkflowEngineClient` for DAG/state/callback cases, and over the real A2A-T transport against the `openan-demo/mockagent` reference stack for dispatch cases. In-repo unit/integration tests stay in `workflow-engine-sdk-python/test_*.py`.

Source CSV: `docs/plans/26-winter/testcases-workflow-engine-sdk.csv` (26-winter; the refreshed table carries 38 rows — the 28 automated rows of this package are the pre-refresh set, the 10 new rows are unautomated follow-up work).

## Test scope

| Case ID | What it verifies | Type | Priority | Exec | Status |
| --- | --- | --- | --- | --- | --- |
| FIT-workflow-engine-sdk-dag-execution-001 | Linear PSOP DAG executes in dependency order with stable uuid5 task identity | Functional | P0 | smoke | offline, green |
| FIT-workflow-engine-sdk-dag-execution-002 | Late-branch merge waits for every active ancestor | Functional | P1 | full | offline, green |
| FIT-workflow-engine-sdk-dag-execution-003 | `context_from` scopes the upstream window (omitted / `["*"]` / `[]` / named) | Functional | P1 | full | offline, green |
| FIT-workflow-engine-sdk-dag-execution-004 | Six malformed DAGs rejected before any dispatch | Exception | P1 | full | offline, green |
| FIT-workflow-engine-sdk-dag-execution-005 | All-denied conditional fan-out ends its branch | Functional | P2 | full | offline, green |
| FIT-workflow-engine-sdk-dag-execution-006 | Failed step projects as a failed workflow outcome | Exception | P2 | full | offline, green |
| FIT-workflow-engine-sdk-dag-execution-007 | `ANY_SUCCESS` partial failure keeps the workflow successful | Functional | P0 | smoke | offline, green |
| FIT-workflow-engine-sdk-dag-execution-008 | `aclose()` mid-dispatch cancels and releases the client binding | Functional | P1 | full | offline, green |
| FIT-workflow-engine-sdk-task-dispatch-001 | Task-T request reaches the AgentCard agent with activated extension | Protocol | P0 | smoke | needs mockagent, green |
| FIT-workflow-engine-sdk-task-dispatch-002 | Each subtask routes to its PSOP agent and skill | Functional | P1 | full | needs mockagent, green |
| FIT-workflow-engine-sdk-task-dispatch-003 | Same-step subtasks dispatch concurrently (rendezvous barrier) | Functional | P1 | full | needs mockagent, green |
| FIT-workflow-engine-sdk-task-dispatch-004 | AgentCards loaded from registry-center then dispatch | Functional | P1 | full | needs registry, green |
| FIT-workflow-engine-sdk-task-dispatch-005 | Missing target AgentCard fails without protocol traffic | Exception | P2 | full | needs mockagent, green |
| FIT-workflow-engine-sdk-task-dispatch-006 | Timeout / unreachable agent yield stable failure codes | Exception | P0 | smoke | needs mockagent, green |
| FIT-workflow-engine-sdk-task-dispatch-008 | Missing-required / undeclared Task-T extension rejected pre-exchange | Protocol | P0 | smoke | needs mockagent, green |
| FIT-workflow-engine-sdk-state-sync-001 | Ordered lifecycle events with stable execution_id | Functional | P0 | smoke | needs mockagent, green |
| FIT-workflow-engine-sdk-state-sync-002 | One client binds one execution; reuse rejected | Exception | P1 | full | offline, green |
| FIT-workflow-engine-sdk-state-sync-003 | `on_finish` persists final state; hook failure keeps the stream terminal | Functional | P1 | full | offline, green |
| FIT-workflow-engine-sdk-state-sync-004 | SDK events surface to the center as task updates | Functional | P2 | full | needs center, green |
| FIT-workflow-engine-sdk-state-sync-005 | Card-map refresh drops cached clients; failed refresh keeps the map | Functional | P2 | full | offline, green |
| FIT-workflow-engine-sdk-state-sync-006 | Second execution cannot bind a busy client | Exception | P1 | full | needs mockagent, green |
| FIT-workflow-engine-sdk-state-sync-007 | Interrupted event stream resumes from Last-Event-ID without duplicates | Functional | P1 | full | needs center, green |
| FIT-workflow-engine-sdk-state-sync-008 | Card removal/replacement invalidates stale clients | Functional | P1 | full | needs mockagent, green |
| FIT-workflow-engine-sdk-result-callback-001 | Final `ExecutionResult` handed back through `on_finish` | Functional | P0 | smoke | needs mockagent, green |
| FIT-workflow-engine-sdk-result-callback-002 | Upstream results and outputs delivered into `on_task` | Functional | P1 | full | needs mockagent, green |
| FIT-workflow-engine-sdk-result-callback-003 | Stable failure codes incl. `BusinessFailure` / timeout / redaction | Exception | P1 | full | offline, green |
| FIT-workflow-engine-sdk-result-callback-004 | `on_event` reshaping: filter, expand, inject; degrade on raise | Functional | P2 | full | needs mockagent, green |
| FIT-workflow-engine-sdk-result-callback-005 | Callback exceptions contained; stream stays terminal | Exception | P1 | full | needs mockagent, green |

### By test file

| File | Covered case IDs | Description |
| --- | --- | --- |
| `test_dag_execution.py` | dag-execution-001..008 | DAG traversal, validation-before-dispatch, join/route semantics, ANY_SUCCESS aggregation, stream cancellation (all with `StubWorkflowEngineClient`) |
| `test_task_dispatch.py` | task-dispatch-001..006, 008 | Task-T dispatch, agent/skill routing, barrier concurrency, registry card loading, missing-card/timeout/unreachable negatives, extension gate |
| `test_state_sync.py` | state-sync-001..008 | Event stream ordering, client binding, `on_finish` persistence, center SSE forwarding, card-map refresh, busy-client rejection, Last-Event-ID resume |
| `test_result_callback.py` | result-callback-001..005 | Result hand-back contract, upstream delivery, stable failure codes + redaction, event reshaping, callback exception containment |

## Directory structure

```text
e2e/workflow-engine-sdk/
├── README.md                  # this file (orchestration doc)
├── pytest.ini                 # asyncio_mode=auto, strict markers
├── ruff.toml                  # B009 (hyphenated marker names), BLE001/S110 (best-effort teardown)
├── conftest.py                # 28 case-ID markers, env loading, CleanupPlan fixture, SDK source fallback
├── test_dag_execution.py
├── test_task_dispatch.py
├── test_state_sync.py
├── test_result_callback.py
└── utils/
    ├── env.py                 # WsdkEnv: e2e/.env loading, default paths
    ├── psop.py                # PSOP fixture builders (Workflow.from_dict shape) + write_psop
    ├── callbacks.py           # Recording/Denying/TaskT ControlPoints + EventCollector (JSONL log, triggers)
    ├── stubs.py               # Counting / OrderedAnySuccess / BlockingDispatch StubWorkflowEngineClient
    ├── mockagent.py           # seed-card loading (registry_seed/agentcard.json) + gateway reachability skip guards
    ├── barrier.py             # RendezvousProxy: holds requests until the group arrives (or flush)
    └── teardown.py            # sync close/delete helpers for the CleanupPlan
```

## fixtures / test data

1. **PSOP fixtures** — built per case by `utils/psop.py` in the exact `Workflow.from_dict` shape, written under `SDK_FIXTURE_DIR`, deleted by the case's cleanup step; no case depends on an uncommitted mockagent scenario file.
2. **AgentCards** — loaded from `openan-demo/mockagent/registry_seed/agentcard.json` (26 cards, `provider.organization=OpenAN-Stub`, Task-T declared, gateway URLs `http://127.0.0.1:9300/agents/<id>`); synthetic card sets A/B/C/D built in code for the refresh cases.
3. **Stubs and callbacks** — `RecordingControlPoint` / `DenyingRouteControlPoint` / `TaskTControlPoint` (deterministic Task-T payload, `A2AT_LLM_*` unset enforced), `EventCollector` (arrival-order capture, JSONL log, trigger events), `OrderedAnySuccessStub` (gates the surviving agent on the failed agent's `task_response`), `BlockingDispatchStub` (parks a dispatch for cancellation).
4. **Determinism** — assertions land on structure/status/ids/error codes only; `task_id` recomputed via `uuid5(NAMESPACE_URL, "<execution_id>:<step>:<index>")`; synchronization uses the rendezvous proxy, never sleeps.

## Environment variables

All loaded from the repo-root `e2e/.env` (template `e2e/.env.template`; **never commit `.env`**; new variables below are synced to the template):

| Variable | Purpose | Default behavior |
| --- | --- | --- |
| `MOCKAGENT_GATEWAY_URL` | mockagent gateway entry | `http://127.0.0.1:9300`; unreachable → gateway cases skip |
| `MOCKAGENT_COMPOSE_DIR` | mockagent checkout holding `registry_seed/agentcard.json` | `../openan-demo/mockagent` |
| `WORKFLOW_ENGINE_SDK_SOURCE` | SDK checkout used when the venv has no editable install | `../workflow-engine-sdk-python` |
| `SDK_FIXTURE_DIR` | Per-case fixture/event-log directory | system temp |
| `REGISTRY_CENTER_URL` / `REGISTRY_ACCESS_TOKEN` / `REGISTRY_CA_CERT` | Registry Center for task-dispatch-004 | unset → case skips |
| `ORCHESTRATION_CENTER_URL` / `ORCHESTRATION_PSOP_ID` / `ORCHESTRATION_HOST_AGENT` | Center cases state-sync-004/007 | unset/unreachable → cases skip |
| `ORCH_API_TOKEN` | Machine Bearer for the center's external API (`external.auth.mode=bearer` deployments) | set → bearer-mode paths for 004/007 |
| `ORCH_WORKFLOW_STORAGE_DIR` | The center's dedicated file-store dir (local bearer-mode cleanup) | unset → local cleanup fails loud |
| `OPENAN_CENTER_EVENTS_URL` / `OPENAN_EXECUTION_TOKEN` / `OPENAN_EXECUTION_SOURCE` / `OPENAN_EXECUTION_SPOOL` | Execution-observation contract (state-sync-007) | unset → case skips |

No secret is hardcoded; tokens and CA paths are injected via env only.

## Cross-component topology (Component Deps ≠ n/a)

| Service | Source | Startup method | Port |
| --- | --- | --- | --- |
| mockagent gateway | `openan-demo/mockagent` | WG compose, or `python -m mockagent_engine.gateway --port 9300 --public-url-base http://127.0.0.1:9300` | 9300 (`/agents/<id>`) |
| registry-center | `openan/registry-center` | WG-deployed, or source: `python -m agent_registry.start` (`server.conf` + integration credentials + seeded cards via `mockagent/tools/register_mockagents.py`) | 5000 (local: 5015) |
| orchestration-center | `openan/orchestration-center` | WG-deployed, or source: `python -m orchestrate.start` (`external.auth.mode=bearer`, `agent_registry_url` → registry, host agent via `python -m samples.start_agents_server`) | 5001 (local: 5002) |
| LLM model stub | `e2e/orchestration-center/drivers/model_stub.py` | `python drivers/model_stub.py --port 18993 --api-key <key> --records <json>` + `etc/config/models.yaml` pointing at it | 18993 |

Startup order and readiness: gateway = HTTP reachability probe; registry = `GET /rest/v1/registry-center/agent-cards` with the bearer; center = `GET /health`; the host agent registers its card into the registry at launch. No real LLM is required (`A2AT_LLM_*` unset; the deterministic stub answers the center's dispatch planner).

## Suite lifecycle

Setup phase (per case): write the case PSOP fixture; build control points / stubs / collectors; gateway cases probe reachability first; cluster cases probe their service env.

Teardown phase (post-yield, LIFO via `CleanupPlan`, asserts nothing dirty): delete every fixture and event log; close transports/clients (async in-test, sync fallback in cleanup — close failures surface into the CleanupPlan's dirty report); stop the rendezvous proxy; release stub barriers; bearer-mode center cases additionally wipe their dedicated storage (observation rows + record files). No session-scoped mutable fixture state; every case is independently rerunnable.

## Running

```bash
# all 28 (offline cases run; gateway/cluster cases skip with a reason when down)
pytest e2e/workflow-engine-sdk/ -q

# PR gate: the 7 smoke rows of the CSV
pytest e2e/workflow-engine-sdk/ -m smoke

# daily full set (21 rows; note: -m full deselects the smoke rows)
pytest e2e/workflow-engine-sdk/ -m full

# filter by case ID (-k matches the docstring id)
pytest e2e/workflow-engine-sdk/ -k fit_workflow_engine_sdk_dag_execution_004
```

Minimal validation: `pytest e2e/workflow-engine-sdk/ --collect-only -q` (28 items) + `ruff check e2e/workflow-engine-sdk/`.

### `Automated Test` column backfill

Each CSV row's `Automated Test` cell is backfilled with `<test file>::<test function>` (done for all 28 rows of the pre-refresh table), keeping `docs/plans/26-winter/testcases-workflow-engine-sdk.csv` as the traceability record.

## Known limitations

1. All three cluster rows (task-dispatch-004, state-sync-004/007) are verified green against a **local self-hosted stack** (registry-center :5015, orchestration-center :5002 in `external.auth.mode=bearer` + file persistence + the deterministic LLM model stub, host agent :8904; see `start-wsdk-stack.ps1` recipe in the harness author's environment) — **28/28 pass in-suite** (2026-12-02/03).
2. **Task-T payload contract (empirically confirmed).** The mockagent instances reject a Task-T request whose metadata lacks `templateUri` plus the prompt keyed under the template protocol's extension URI (`missing A2A-T metadata (templateUri or extension prompt text)` → `a2a.task_rejected`), so `TaskTControlPoint` sends `{"templateUri": <per-agent template>, Task-T-URI: prompt}`; template per agent follows the instance stub-variant bindings.
3. **history carries no `skill` key** — the CSV's task-dispatch-001 "history entry has skill …" is satisfied through the recorded `TaskRequest.skill` instead (the SDK's `_task_history` projection omits skill).
4. Access-log corroboration (task-dispatch-005/006/008, state-sync-006/008) is asserted in-process today (event-level silence); compose-log capture is a WG-environment refinement. For state-sync-008, the local gateway serves only one URL per agent, so card set B's "v2" points at the same instance path.
5. task-dispatch-004's ambiguous-card `ValueError` branch only fires when the deployed registry actually holds duplicate card names.
6. **state-sync-007 local mode + intermittent center-adjacent failures (root-caused).** The bearer-mode center cannot authorize `for_psop` (no account session), so the case constructs `ExecutionReporter` directly with the host source URN; the PSOP revision must be published once in the observation store before the run (`ExecutionObservationStore.publish` — the stack script does it). The intermittent in-suite failures of the center-adjacent rows were NOT spool-lock residue: the post-mortem spool was always empty and the A/B fresh-process experiment moved the failing row between runs. The actual mechanism: the center's host dispatch loads ONE card map from the whole registry, so any leaked invalid card (colleagues' e2e runs register cards without `supportedInterfaces` through the shared center) breaks every execute until removed. state-sync-004 now self-heals (purges leaked cards pre-flight) and the stack script cleans them at startup. The replay assertions run against `GET /api/v1/executions/{id}/events` (`after_cursor` implements the Last-Event-ID resume).
7. Deviations from the CSV recorded against the SDK source: dag-execution-008's `on_finish` snapshot also carries the cancelled task's terminal events (`task_status_changed`/`task_response` — executor `_report_cancelled`), so the case asserts the CSV prefix/suffix rather than exact equality; dag-execution-004 asserts fragment containment (validator messages carry the step name); the `on_finish` snapshot is JSON-serialized (tuples→lists), so result-callback-001 compares it through a deep plain-data normalizer; state-sync-004's bearer mode asserts the forwarded SDK-event stream (`data.execution_id`, terminal `complete`) instead of the internal API's A2A `result`/`__sdk_event__` envelope.
