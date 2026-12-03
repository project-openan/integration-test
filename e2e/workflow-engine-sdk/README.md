# workflow-engine-sdk e2e (26-winter)

Automation for the 26-winter workflow-engine-sdk FIT table
(`docs/plans/26-winter/testcases-workflow-engine-sdk.csv`, plan:
`docs/plans/26-winter/workflow-engine-sdk-test-plan.md`).

## Scope

Batch A (this drop): 16 self-contained cases — dag-execution-001..009,
task-dispatch-009, state-sync-002/003/005/010/012, result-callback-003.
No agent endpoint, no registry and no orchestration-center deployment are
required: every external surface is a test double (StubWorkflowEngineClient or
a scripted subclass, a stdlib stub center on an ephemeral port, an unreachable
reporting endpoint, or a reporter double over the SDK's own `_Run`).
No `.env` and no credentials are used.

## Running

    cd integration-test/e2e
    <workflow-engine-sdk-python repo>/.venv/Scripts/python.exe -m pytest workflow-engine-sdk -v

The interpreter must be the SDK repository's own virtual environment: the CSV
pins workflow-exec-engine 0.1.2 installed editable from source revision
7bc677ce52 (unpublished on PyPI), plus a2a-sdk>=1.1.2,<2 and
a2a-t-sdk>=1.2.0,<2. `conftest.py` verifies the pins and fails fast when they
do not hold. The suite adds no Python dependency of its own.

## Test doubles

- `utils/harness.py` — event collectors and control points (recording, scripted
  self tasks, route denial, input capture, raising).
- `utils/stubs.py` — scripted StubWorkflowEngineClient subclasses: dispatch
  accounting, a blocking dispatch gate, a fail-fast/gated-slow ordered fan and
  an immediate/gated pair for the cancellation cases.
- `utils/psops.py` — case-owned PSOP fixture builders (no mockagent runtime
  directories are read); `utils/agents.py` — minimal AgentCard fixtures.
- `utils/reporting.py` — a reporter double (real `workflow_engine.observation`
  translation over a fake backend), a broken credential, a failing content
  capture, loguru warning capture, and spool reading helpers.
- `utils/center.py` — a stdlib stub orchestration center serving the SDK
  registry endpoints (`POST /api/v1/orchestrate/search`,
  `GET /api/v1/orchestrate/psop/{id}`) and `POST /api/v1/execution-events`
  (503 mode until restored, then a valid acknowledgement).
- `utils/center_mirror.py` — the center-side host rule mirrored from
  orchestration-center's `PSOP.workflow_host_name`, plus the host-selection
  walk task-dispatch-009 specifies (skip with a PSOP_SKIPPED record, fail
  listing each candidate and its declared host).

## Notes

- Every PSOP is a case-owned fixture written under pytest's tmp_path and
  deleted in cleanup; each case asserts zero residue before it ends.
- state-sync-010/012 build real `ExecutionReporter`s with dead or stub
  endpoints and spool roots under tmp_path; the spool directories are removed
  after the reporters close.
- The java-host rows of the CSV are owned elsewhere and left untouched.
