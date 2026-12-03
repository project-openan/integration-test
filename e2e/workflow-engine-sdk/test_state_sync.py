"""state-sync-002/003/005/010/012 for workflow-exec-engine 0.1.2 (batch A).

- 002 pins client/executor lifecycle (one client per execution, single-use executor).
- 003 pins the on_finish persistence contract of execute_psop.
- 005 pins AgentCard map refresh semantics on the transport.
- 010 proves reporting faults never change the run: a begin failure, an unusable
  spool, a transient HTTP 503, a failed credential renewal and a failing content
  capture each stay at their own boundary (host logging, pending delivery, or
  the terminal event).
- 012 proves only authorized content is reported, read straight from the spool.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest

from utils.agents import card_sets, card_without_interfaces, duplicate_cards, make_card
from utils.center import StubCenter
from utils.harness import RecordingControlPoint, RaisingControlPoint
from utils.psops import (
    E2E_SOURCE,
    linear_psop,
    load_fixture,
    one_step_self_loop_psop,
    self_loop_psop,
    write_fixture,
)
from utils.reporting import (
    DEAD_ENDPOINT,
    BrokenCredential,
    ExplodingCapture,
    capture_warnings,
    spool_events,
)
from utils.stubs import BlockingDispatchStub

from workflow_engine import (
    A2ATransport,
    TaskResult,
    Workflow,
    WorkflowExecutor,
    execute_psop,
)
from workflow_engine.observation import CenterExecutionReporting, ExecutionReporter
from workflow_engine.observation_content import ContentCapture

pytestmark = pytest.mark.asyncio


async def _wait_until(predicate, timeout: float = 5.0, interval: float = 0.01):
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(interval)
    return predicate()


async def test_state_sync_002_one_client_one_execution(tmp_path):
    fixtures = [
        write_fixture(tmp_path, "wf-first.json", linear_psop()),
        write_fixture(tmp_path, "wf-second.json", linear_psop()),
    ]
    stub = BlockingDispatchStub()
    try:
        # 1. the first executor binds the shared client and blocks in dispatch
        first_executor = WorkflowExecutor(
            workflow=Workflow.from_dict(load_fixture(fixtures[0])),
            control_point=RecordingControlPoint(), engine_client=stub,
        )
        first_run = asyncio.create_task(first_executor.run())
        assert await _wait_until(lambda: len(stub.dispatched) == 1)

        # 2. a concurrent second executor on the same client is refused
        second_executor = WorkflowExecutor(
            workflow=Workflow.from_dict(load_fixture(fixtures[1])),
            control_point=RecordingControlPoint(), engine_client=stub,
        )
        with pytest.raises(RuntimeError, match="is already bound to an execution"):
            await second_executor.run()
        stub.gate.set()
        first_result = await first_run
        assert first_result.success is True
        assert stub._active_execution_id is None
        dispatch_count = len(stub.dispatched)

        # 3. run() a second time on the same executor is refused
        with pytest.raises(RuntimeError, match="WorkflowExecutor is single-use"):
            await first_executor.run()
        assert len(stub.dispatched) == dispatch_count

        # 4. a fresh executor binds the same client again
        fresh = WorkflowExecutor(
            workflow=Workflow.from_dict(load_fixture(fixtures[1])),
            control_point=RecordingControlPoint(), engine_client=stub,
        )
        assert (await fresh.run()).success is True
    finally:
        stub.gate.set()
        await stub.close()
        for fixture in fixtures:
            fixture.unlink(missing_ok=True)
    assert all(not fixture.exists() for fixture in fixtures)
    assert stub._active_execution_id is None


async def test_state_sync_003_on_finish_persistence(tmp_path):
    fixture = write_fixture(tmp_path, "self-loop.json", self_loop_psop(("one", "two", "three")))
    failing_fixture = write_fixture(tmp_path, "failing.json", one_step_self_loop_psop("e2e-failing"))
    card_fixture = write_fixture(
        tmp_path, "cards.json", [make_card("localHost", "http://127.0.0.1:9/local")]
    )
    cards = load_fixture(card_fixture)
    persisted = tmp_path / "persisted.json"
    persisted_failing = tmp_path / "persisted-failing.json"
    hook_results: list = []
    snapshots: list = []
    events: list = []
    failing_events: list = []

    async def persisting_hook(result, events_collected):
        hook_results.append(result)
        snapshots.append(list(events_collected))
        payload = {
            "success": result.success,
            "history": [dict(entry) for entry in result.history],
            "step_outputs": {name: dict(outputs) for name, outputs in result.step_outputs.items()},
        }
        persisted.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
        )

    async def raising_hook(result, events_collected):
        hook_results.append(result)
        snapshots.append(list(events_collected))
        persisted_failing.write_text(
            json.dumps({"success": result.success}), encoding="utf-8"
        )
        raise ValueError("persist failed")

    try:
        async for event in execute_psop(
            load_fixture(fixture), cards, RecordingControlPoint(),
            on_finish=persisting_hook, send_timeout_seconds=60,
        ):
            events.append(event)
        assert [e["type"] for e in events][-2:] == ["complete", "close"]
        assert len(hook_results) == 1
        assert snapshots[0][-1]["type"] == "complete"
        assert all(e["type"] != "close" for e in snapshots[0])
        payload = json.loads(persisted.read_text(encoding="utf-8"))
        assert payload["success"] is True
        assert len(payload["history"]) == 3
        assert set(payload["step_outputs"]) == {"one", "two", "three"}

        # the failing variant: the hook still fires, and its own exception does
        # not remove the close event from the stream
        async for event in execute_psop(
            load_fixture(failing_fixture), cards, RaisingControlPoint(ValueError("boom")),
            on_finish=raising_hook, send_timeout_seconds=60,
        ):
            failing_events.append(event)
        assert len(hook_results) == 2
        failing_result = hook_results[1]
        assert failing_result.success is False
        assert failing_result.error
        assert snapshots[1][-1]["type"] == "error"
        assert failing_events[-1]["type"] == "close"
    finally:
        persisted.unlink(missing_ok=True)
        persisted_failing.unlink(missing_ok=True)
        for path in (fixture, failing_fixture, card_fixture):
            path.unlink(missing_ok=True)
        hook_results.clear()
        snapshots.clear()
        events.clear()
        failing_events.clear()
    assert not persisted.exists() and not persisted_failing.exists()
    assert all(
        not path.exists() for path in (fixture, failing_fixture, card_fixture)
    )
    assert hook_results == [] and snapshots == []


async def test_state_sync_005_refresh_agent_card_map(tmp_path):
    card_fixture = write_fixture(tmp_path, "cards.json", card_sets())
    duplicate_fixture = write_fixture(tmp_path, "cards-duplicate.json", duplicate_cards())
    incomplete_fixture = write_fixture(
        tmp_path, "cards-incomplete.json", card_without_interfaces()
    )
    transport = None
    try:
        sets = load_fixture(card_fixture)
        set_a, set_b = sets["A"], sets["B"]

        # 1. set A builds the map and caches a client for the shared agent
        transport = A2ATransport(agent_cards=set_a)
        assert transport.agent_names == ["alpha", "beta"]
        card = transport.get_card("alpha")
        assert card is not None
        assert list(card.supported_interfaces)[0].url == "http://127.0.0.1:9101/a"
        client_before = transport.client_for("alpha")

        # 2. set B swaps the map and drops the removed agent
        transport.update_agent_cards(set_b)
        assert transport.agent_names == ["alpha", "gamma"]
        assert transport.get_card("beta") is None

        # 3. the cached client is not reused after the update
        client_after = transport.client_for("alpha")
        assert client_after is not client_before
        assert list(transport.get_card("alpha").supported_interfaces)[0].url == (
            "http://127.0.0.1:9103/b"
        )

        # 4. the invalid updates are rejected and the map is retained
        with pytest.raises(ValueError) as raised:
            transport.update_agent_cards(load_fixture(duplicate_fixture))
        assert str(raised.value) == "Duplicate AgentCard name: alpha"
        with pytest.raises(ValueError) as raised:
            transport.update_agent_cards(load_fixture(incomplete_fixture))
        assert str(raised.value) == "AgentCard supported_interfaces are required: delta"
        assert transport.agent_names == ["alpha", "gamma"]
    finally:
        if transport is not None:
            await transport.close()
        for path in (card_fixture, duplicate_fixture, incomplete_fixture):
            path.unlink(missing_ok=True)
    assert all(
        not path.exists()
        for path in (card_fixture, duplicate_fixture, incomplete_fixture)
    )


class FixedOutputsControlPoint(RecordingControlPoint):
    """Serves one SelfLoop task with fixed outputs (state-sync-012)."""

    def __init__(self, outputs):
        super().__init__()
        self._outputs = outputs

    async def on_self_task(self, request) -> TaskResult:
        self.self_requests.append(request)
        return TaskResult.succeeded(self._outputs)


async def _drain_run(psop, cards, *, reporter=None, control=None):
    results: list = []
    events: list = []

    async def on_finish(result, events_collected):
        results.append(result)

    async for event in execute_psop(
        psop, cards, control or RecordingControlPoint(),
        reporter=reporter, on_finish=on_finish, send_timeout_seconds=60,
    ):
        events.append(event)
    return results[0], events


def _fingerprint(result, events):
    """The run with IDs masked: reporting faults must not change anything else."""
    return (
        result.success,
        result.error,
        [{k: v for k, v in entry.items() if k != "task_id"} for entry in result.history],
        {name: sorted(outputs) for name, outputs in result.step_outputs.items()},
        [event["type"] for event in events],
    )


async def _finished_event(spool_root: Path, source: str, endpoint: str, execution_id: str):
    for _ in range(200):
        events = spool_events(spool_root, source, endpoint, execution_id)
        finished = [
            event for event in events
            if event["type"] == "dev.openan.workflow.execution.finished.v1"
        ]
        if finished:
            return finished[0]
        await asyncio.sleep(0.05)
    pytest.fail("execution.finished was never persisted to the spool")


async def test_state_sync_010_reporting_faults_isolated(tmp_path):
    psop = self_loop_psop(("one", "two"))
    cards = [make_card("localHost", "http://127.0.0.1:9/local")]
    spool_dirs: list[Path] = []
    centers: list = []

    # the no-reporter control: expected task events and business result
    control_result, control_events = await _drain_run(psop, cards)
    assert control_result.success is True
    assert control_result.error is None
    assert [entry["step"] for entry in control_result.history] == ["one", "two"]
    control = _fingerprint(control_result, control_events)

    class BeginFailureReporter:
        def begin(self, workflow, execution_id, **kwargs):
            raise RuntimeError("reporter begin exploded")

    # 1. reporter begin failure: a warning, the run unaffected
    with capture_warnings() as warnings:
        result, events = await _drain_run(psop, cards, reporter=BeginFailureReporter())
    assert _fingerprint(result, events) == control
    assert any("Execution reporting could not start" in line for line in warnings)

    # 2. unusable spool: setup is refused with a warning, the run continues unreported
    reporting_psop = {**psop, "execution_reporting_source": E2E_SOURCE}
    blocker = tmp_path / "spool-blocker"
    blocker.write_text("a file where the spool root should be", encoding="utf-8")
    session = CenterExecutionReporting(
        base_url="http://127.0.0.1:1", auth="e2e-token", spool=blocker
    )
    try:
        with capture_warnings() as warnings:
            assert session.for_psop(Workflow.from_dict(reporting_psop)) is None
        assert any("Execution reporting unavailable" in line for line in warnings)
        result, events = await _drain_run(reporting_psop, cards)
        assert _fingerprint(result, events) == control
    finally:
        session.close()
        blocker.unlink()

    # 3. transient HTTP 503: delivery stays pending, then succeeds after restore
    center = StubCenter()
    centers.append(center)
    spool_v3 = tmp_path / "spool-v3"
    spool_dirs.append(spool_v3)
    reporter_v3 = ExecutionReporter(
        endpoint=f"{center.url}/api/v1/execution-events", token="e2e-token",
        source=E2E_SOURCE, spool=spool_v3,
    )
    try:
        center.ack_mode = False
        result, events = await _drain_run(reporting_psop, cards, reporter=reporter_v3)
        assert _fingerprint(result, events) == control
        execution_id = events[0]["data"]["execution_id"]
        assert reporter_v3.await_delivery(execution_id, 0.5) is False
        center.ack_mode = True  # restore the ingest fault
        assert reporter_v3.await_delivery(execution_id, 30) is True
        assert center.ingest_batches
    finally:
        reporter_v3.close()

    # 4. failed credential renewal: a warning, delivery pending, run unaffected
    center_v4 = StubCenter()
    centers.append(center_v4)
    spool_v4 = tmp_path / "spool-v4"
    spool_dirs.append(spool_v4)
    reporter_v4 = ExecutionReporter(
        endpoint=f"{center_v4.url}/api/v1/execution-events", token=BrokenCredential(),
        source=E2E_SOURCE, spool=spool_v4,
    )
    try:
        with capture_warnings() as warnings:
            result, events = await _drain_run(reporting_psop, cards, reporter=reporter_v4)
            assert _fingerprint(result, events) == control
            execution_id = events[0]["data"]["execution_id"]
            assert reporter_v4.await_delivery(execution_id, 2.0) is False
        assert any("could not authenticate" in line for line in warnings)
    finally:
        reporter_v4.close()

    # 5. failing content capture: only this fixture degrades the terminal event
    spool_v5 = tmp_path / "spool-v5"
    spool_dirs.append(spool_v5)
    reporter_v5 = ExecutionReporter(
        endpoint=DEAD_ENDPOINT, token="e2e-token",
        source=E2E_SOURCE, spool=spool_v5, capture=ExplodingCapture(),
    )
    try:
        result, events = await _drain_run(reporting_psop, cards, reporter=reporter_v5)
        assert _fingerprint(result, events) == control
        execution_id = events[0]["data"]["execution_id"]
        finished = await _finished_event(spool_v5, E2E_SOURCE, DEAD_ENDPOINT, execution_id)
        assert finished["data"]["outcome"] == "succeeded"
        assert finished["data"]["capture_status"] == "degraded"
    finally:
        reporter_v5.close()

    for center_ in centers:
        center_.stop()
    for spool in spool_dirs:
        shutil.rmtree(spool, ignore_errors=True)
    assert all(not spool.exists() for spool in spool_dirs)


async def _task_finished_event(spool_root: Path, source: str, execution_id: str):
    for _ in range(200):
        events = spool_events(spool_root, source, DEAD_ENDPOINT, execution_id)
        finished = [
            event for event in events
            if event["type"] == "dev.openan.workflow.task.finished.v1"
        ]
        if finished:
            return finished[0]
        await asyncio.sleep(0.05)
    pytest.fail("task.finished was never persisted to the spool")


async def test_state_sync_012_report_only_authorized_content(tmp_path):
    psop = one_step_self_loop_psop("e2e-authorized-content")
    cards = [make_card("localHost", "http://127.0.0.1:9/local")]
    structured = {
        "result": "final answer",
        "token": "tok-123",
        "password": "pw-456",
        "secret": "sec-789",
        "api_key": "key-abc",
    }
    long_text = (
        "analysis: Bearer s3cr3t-value then token=abc123 and finally "
        + "x" * 3000
    )
    sentinels = ("tok-123", "pw-456", "sec-789", "key-abc", "s3cr3t-value", "abc123")
    credential_keys = ("token", "password", "secret", "api_key")
    reporters: list = []
    spool_root = tmp_path / "spools"
    spool_root.mkdir()

    async def reported_outputs(capture) -> tuple[dict, str]:
        spool = spool_root / f"s{len(reporters)}"
        reporter = ExecutionReporter(
            endpoint=DEAD_ENDPOINT, token="e2e-token", source=E2E_SOURCE,
            spool=spool, capture=capture,
        )
        reporters.append(reporter)
        result, events = await _drain_run(
            psop, cards, control=FixedOutputsControlPoint([structured, long_text]),
            reporter=reporter,
        )
        assert result.success is True
        execution_id = events[0]["data"]["execution_id"]
        finished = await _task_finished_event(spool, E2E_SOURCE, execution_id)
        return finished["data"], json.dumps(finished, ensure_ascii=False)

    try:
        # 1. the default summaries() capture: readable text only, no structured outputs
        data, blob = await reported_outputs(ContentCapture.summaries())
        assert "result" in data and "outputs" not in data["result"]
        assert "summary" in data["result"]
        for sentinel in sentinels:
            assert sentinel not in blob
        for key in credential_keys:
            assert f'"{key}"' not in blob
        # free text: only the supported credential patterns are masked
        assert "Bearer ***" in data["result"]["summary"]
        assert "token=***" in data["result"]["summary"]

        # 2. the explicit whitelist: only "result" survives; no text with 0 chars
        data, blob = await reported_outputs(ContentCapture(0, ["result"]))
        assert data["result"]["outputs"] == {"result": "final answer"}
        assert "summary" not in data["result"]
        assert "summary" not in data
        for sentinel in sentinels:
            assert sentinel not in blob
        for key in credential_keys:
            assert f'"{key}"' not in blob

        # 3. an over-limit event is trimmed but keeps identity and outcome
        bulk = dict(structured, result="y" * 70000)
        control = FixedOutputsControlPoint([bulk, long_text])
        spool = spool_root / "s-bulk"
        reporter = ExecutionReporter(
            endpoint=DEAD_ENDPOINT, token="e2e-token", source=E2E_SOURCE,
            spool=spool, capture=ContentCapture(200, ["result"]),
        )
        reporters.append(reporter)
        result, events = await _drain_run(psop, cards, control=control, reporter=reporter)
        assert result.success is True
        execution_id = events[0]["data"]["execution_id"]
        finished = await _task_finished_event(spool, E2E_SOURCE, execution_id)
        data = finished["data"]
        assert data["step_ref"] and data["task_ref"] and data["outcome"]
        # the bulky output value was trimmed away (the key may remain, empty)
        assert not data.get("result", {}).get("outputs")
        if "summary" in data.get("result", {}):
            assert len(data["result"]["summary"]) <= 200
        assert len(json.dumps(finished, ensure_ascii=False)) < 60 * 1024 + 512
    finally:
        for reporter in reporters:
            reporter.close()
        shutil.rmtree(spool_root, ignore_errors=True)
    assert not spool_root.exists()

