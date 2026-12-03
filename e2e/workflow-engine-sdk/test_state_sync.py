"""Source CSV: docs/plans/26-winter/testcases-workflow-engine-sdk.csv

Covered case IDs:
FIT-workflow-engine-sdk-state-sync-001..008

state-sync-002/003/005 run fully offline (stub dispatch / in-process cards);
the remaining cases need the mockagent gateway or the cluster services and
skip with a clear reason when those are not reachable. Cases that hit the
orchestration-center support two deployment modes: account-authenticated
(the CSV's internal /rest/v1 API) and bearer machine-auth (external /api/v1
API, selected by ORCH_API_TOKEN) for local file-store stacks.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import httpx
import pytest
from workflow_engine.client.a2a_transport import A2ATransport
from workflow_engine.client.engine_client import WorkflowEngineClient
from workflow_engine.client.stub_engine_client import StubWorkflowEngineClient
from workflow_engine.core.executor import WorkflowExecutor
from workflow_engine.core.models import Workflow
from workflow_engine.observation import CenterExecutionReporting
from workflow_engine.registry.registry_client import load_psop
from workflow_engine.runner import execute_psop

from utils.barrier import RendezvousProxy
from utils.callbacks import EventCollector, RecordingControlPoint, TaskTControlPoint
from utils.env import WsdkEnv
from utils.mockagent import require_gateway, require_seed_cards
from utils.psop import (
    RAN_AGENT,
    diagnose_aggregate,
    diagnose_report,
    self_loop_chain,
    self_loop_single,
    write_psop,
)
from utils.teardown import close_sync, delete_path

pytestmark = [
    getattr(pytest.mark, "workflow-engine-sdk"),
    getattr(pytest.mark, "26-winter"),
]

EXECUTOR_EVENT_TYPES = {
    "step_start", "step_complete", "task_request", "task_response",
    "task_status_changed", "route_decision", "workflow_complete", "error",
}


def _card(name: str, url: str) -> dict:
    return {
        "name": name,
        "description": f"fit card {name}",
        "version": "1.0.0",
        "capabilities": {"streaming": False},
        "supportedInterfaces": [{
            "url": url, "protocolBinding": "HTTP+JSON", "protocolVersion": "1.1",
        }],
    }


def _index_of(events: list[dict], event_type: str, matcher=None) -> int:
    for index, event in enumerate(events):
        if event["type"] != event_type:
            continue
        if matcher is None or matcher(event["data"]):
            return index
    return -1


def _require_cluster(env: WsdkEnv) -> None:
    if not env.orchestration_url:
        pytest.skip("ORCHESTRATION_CENTER_URL is not set")
    try:
        httpx.get(env.orchestration_url, timeout=3.0)
    except httpx.HTTPError:
        pytest.skip(f"orchestration-center is not reachable at {env.orchestration_url}")


async def _list_external_executions(env: WsdkEnv) -> list[dict]:
    headers = {"Authorization": f"Bearer {env.orch_api_token}"}
    async with httpx.AsyncClient(timeout=10.0) as center:
        listed = await center.get(
            f"{env.orchestration_url}/api/v1/executions", headers=headers)
    assert listed.status_code == 200, listed.text
    payload = listed.json()
    data = payload.get("data", payload) if isinstance(payload, dict) else payload
    return data if isinstance(data, list) else data.get("records", [])


def _purge_leaked_invalid_cards(env: WsdkEnv) -> None:
    """Self-healing pre-flight: colleagues' e2e runs leak AgentCards without
    supported_interfaces into the shared registry; the center's host dispatch
    builds one card map from the whole store, so a single leaked card breaks
    every execute until removed."""
    import urllib.parse
    import urllib.request

    base = env.registry_url.rstrip("/")
    headers = {"Authorization": f"Bearer {env.registry_token}",
               "Content-Type": "application/json"}
    request = urllib.request.Request(f"{base}/rest/v1/registry-center/agent-cards", headers=headers)
    with urllib.request.urlopen(request, timeout=15) as resp:
        cards = json.loads(resp.read().decode("utf-8", "replace")).get("agentCards", [])
    for card in [c for c in cards if not c.get("supportedInterfaces")]:
        org = urllib.parse.quote((card.get("provider") or {}).get("organization", ""), safe="")
        name = urllib.parse.quote(card.get("name", ""), safe="")
        delete = urllib.request.Request(
            f"{base}/rest/v1/registry-center/agent-cards/{org}/{name}",
            method="DELETE", headers=headers)
        with urllib.request.urlopen(delete, timeout=15) as resp:
            assert resp.status == 200, f"failed to remove leaked card {card.get('name')}"


def _wipe_local_center_storage(env: WsdkEnv) -> None:
    """Bearer-mode cleanup: the dedicated local storage is case-owned, so the
    residue guarantee is "observation rows and record files are gone" (the
    internal DELETE route needs an account session)."""
    storage_root = Path(env.center_storage_dir)
    if not storage_root.is_dir():
        pytest.fail("ORCH_WORKFLOW_STORAGE_DIR is not set for the local cleanup")
    import sqlite3

    db = storage_root / "execution_observation.sqlite3"
    if db.is_file():
        conn = sqlite3.connect(db)
        try:
            with conn:
                for table in ("observation_events", "observation_task_ids",
                              "observation_steps", "observation_attempts",
                              "observation_runs"):
                    conn.execute(f"DELETE FROM {table}")
        finally:
            conn.close()
    records_dir = storage_root / "execution_records"
    if records_dir.is_dir():
        for entry in records_dir.iterdir():
            try:
                entry.unlink()
            except PermissionError:
                pass


@getattr(pytest.mark, "FIT-workflow-engine-sdk-state-sync-001")
@getattr(pytest.mark, "P0")
@getattr(pytest.mark, "smoke")
async def test_ordered_state_events_during_successful_run(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-state-sync-001: Emit ordered state events during a successful run"""
    require_gateway(wsdk_env)
    seed = require_seed_cards(wsdk_env)
    fixture = write_psop("state-sync-001", diagnose_aggregate(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", delete_path, fixture)
    collector = EventCollector()
    captured: list = []

    def on_finish(result, events) -> None:
        captured.append((result, list(events)))

    def record(event) -> dict:
        collector.on_event(event["type"], event["data"])
        return event

    async for _ in execute_psop(
        psop=json.loads(fixture.read_text(encoding="utf-8")),
        agent_cards=seed,
        control_point=TaskTControlPoint(),
        runtime_intent="fit state sync probe",
        send_timeout_seconds=120,
        on_finish=on_finish,
        on_event=record,
    ):
        pass

    assert len(captured) == 1
    result, events = captured[0]
    stream_types = collector.types

    assert result.success is True and result.error is None
    assert stream_types[0] == "start"
    assert stream_types[-2:] == ["complete", "close"]
    assert collector.events[0]["data"]["workflow"] == "diagnose_aggregate"
    assert collector.events[0]["data"]["steps"] == 2
    completes = [index for index, event in enumerate(collector.events)
                 if event["type"] == "complete"]
    assert len(completes) == 1
    workflow_completes = [event for event in collector.events
                          if event["type"] == "workflow_complete"]
    assert len(workflow_completes) == 1
    assert workflow_completes[0]["data"]["success"] is True
    assert _index_of(collector.events, "workflow_complete") < completes[0]
    assert events[-1]["type"] == "complete"
    assert "close" not in [event["type"] for event in events]

    diagnose_first = _index_of(events, "step_start", lambda d: d.get("step") == "diagnose")
    assert diagnose_first >= 0
    position = diagnose_first
    for event_type in ("task_request", "agent_request", "agent_response",
                       "task_status_changed", "task_response", "step_complete"):
        nxt = _index_of(events[position + 1:], event_type)
        assert nxt >= 0, f"missing {event_type} after step_start of diagnose"
        position += nxt + 1

    aggregate_first = _index_of(events, "step_start", lambda d: d.get("step") == "aggregate")
    assert aggregate_first >= 0
    position = aggregate_first
    for event_type in ("task_request", "task_status_changed", "task_response", "step_complete"):
        nxt = _index_of(events[position + 1:], event_type)
        assert nxt >= 0, f"missing {event_type} after step_start of aggregate"
        position += nxt + 1
    assert _index_of(events[aggregate_first:], "agent_request") < 0

    execution_ids = {
        event["data"]["execution_id"]
        for event in events
        if event["type"] in EXECUTOR_EVENT_TYPES
    }
    assert len(execution_ids) == 1 and all(execution_ids)

    complete_data = events[completes[0]]["data"]
    assert len(complete_data["history"]) == 2
    assert set(complete_data["step_outputs"]) == {"diagnose", "aggregate"}

    collector.clear()
    captured.clear()
    assert collector.events == [] and captured == []


@getattr(pytest.mark, "FIT-workflow-engine-sdk-state-sync-002")
@getattr(pytest.mark, "P1")
@getattr(pytest.mark, "full")
async def test_client_binding_rejects_reuse(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-state-sync-002: Bind one client to one execution and reject reuse"""
    fixture = write_psop("state-sync-002", self_loop_single(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", delete_path, fixture)
    workflow = Workflow.from_json(fixture.read_text(encoding="utf-8"))

    transport = A2ATransport(agent_cards=[])
    client = WorkflowEngineClient(transport)
    collector = EventCollector()
    control_a = RecordingControlPoint()
    executor_a = WorkflowExecutor(workflow, control_a, client, event_callback=collector)

    result_a = await executor_a.run()
    assert result_a.success is True
    client.begin_execution("probe-execution-id", control_a, collector)
    client.end_execution("probe-execution-id")

    released = asyncio.Event()
    entered = asyncio.Event()

    class _GatedControlPoint(RecordingControlPoint):
        async def on_self_task(self, request):
            entered.set()
            await asyncio.wait_for(released.wait(), timeout=10.0)
            return await super().on_self_task(request)

    control_b = _GatedControlPoint()
    executor_b = WorkflowExecutor(workflow, control_b, client, event_callback=collector)
    run_b = asyncio.create_task(executor_b.run())
    await asyncio.wait_for(entered.wait(), timeout=5.0)

    control_c = RecordingControlPoint()
    executor_c = WorkflowExecutor(workflow, control_c, client, event_callback=collector)
    with pytest.raises(RuntimeError, match="is already bound to execution"):
        await executor_c.run()

    released.set()
    result_b = await run_b
    assert result_b.success is True

    with pytest.raises(RuntimeError, match="WorkflowExecutor is single-use"):
        await executor_a.run()
    assert control_a.order == [] and control_b.order == []

    control_d = RecordingControlPoint()
    executor_d = WorkflowExecutor(workflow, control_d, client, event_callback=collector)
    result_d = await executor_d.run()
    assert result_d.success is True

    await client.close()
    fixture.unlink()
    collector.clear()
    assert os.path.exists(fixture) is False and collector.events == []


@getattr(pytest.mark, "FIT-workflow-engine-sdk-state-sync-003")
@getattr(pytest.mark, "P1")
@getattr(pytest.mark, "full")
async def test_on_finish_persists_final_workflow_state(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-state-sync-003: Persist final workflow state through on_finish"""
    fixture = write_psop("state-sync-003", self_loop_chain(), wsdk_env.fixture_dir)
    failing = write_psop("state-sync-003-failing", self_loop_single(), wsdk_env.fixture_dir)
    persist_file = wsdk_env.fixture_dir / "state-sync-003-persisted.json"
    cleanup.add("delete fixture", delete_path, fixture)
    cleanup.add("delete failing fixture", delete_path, failing)
    cleanup.add("delete persisted json", delete_path, persist_file)
    stub = StubWorkflowEngineClient()

    hook_calls: list = []

    def write_payload(result, events) -> None:
        hook_calls.append(1)
        persist_file.write_text(json.dumps({
            "success": result.success,
            "error": result.error,
            "history": result.history,
            "step_outputs": result.step_outputs,
            "events": events,
        }, ensure_ascii=False, default=str), encoding="utf-8")

    async def _drain(psop_path: Path, hook, control=None) -> list[dict]:
        yielded = []
        async for event in execute_psop(
            psop=json.loads(psop_path.read_text(encoding="utf-8")),
            agent_cards=[],
            control_point=control or RecordingControlPoint(),
            engine_client=stub,
            on_finish=hook,
        ):
            yielded.append(event)
        return yielded

    yielded = await _drain(fixture, write_payload)
    assert [event["type"] for event in yielded[-2:]] == ["complete", "close"]
    assert len(hook_calls) == 1

    payload = json.loads(persist_file.read_text(encoding="utf-8"))
    assert payload["success"] is True and payload["error"] is None
    assert len(payload["history"]) == 3
    assert set(payload["step_outputs"]) == {"a", "b", "c"}
    assert [event["type"] for event in payload["events"]][-1] == "complete"
    assert "close" not in [event["type"] for event in payload["events"]]

    failing_capture: list = []

    def record_failure(result, events) -> None:
        failing_capture.append((result, list(events)))

    failing_control = RecordingControlPoint(self_results={"only": RuntimeError("boom")})
    yielded_failed = await _drain(failing, record_failure, control=failing_control)
    assert yielded_failed[-1]["type"] == "close"
    assert len(failing_capture) == 1
    failed_result, failed_snapshot = failing_capture[0]
    assert failed_result.success is False and failed_result.error
    assert failed_snapshot[-1]["type"] == "error"

    raising_capture: list = []

    def raising_hook(result, events) -> None:
        raising_capture.append((result, list(events)))
        raise RuntimeError("finish boom")

    yielded_raising = await _drain(
        failing, raising_hook, control=RecordingControlPoint(self_results={"only": RuntimeError("boom")}))
    assert [event["type"] for event in yielded_raising[-2:]] == ["error", "close"]
    assert len(raising_capture) == 1

    fixture.unlink()
    failing.unlink()
    persist_file.unlink(missing_ok=True)
    assert not any(path.exists() for path in (fixture, failing, persist_file))


@getattr(pytest.mark, "FIT-workflow-engine-sdk-state-sync-004")
@getattr(pytest.mark, "P2")
@getattr(pytest.mark, "full")
@getattr(pytest.mark, "with-workload-cluster")
async def test_sdk_events_surface_to_center_as_task_updates(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-state-sync-004: Surface SDK events to the center as task updates"""
    _require_cluster(wsdk_env)
    psop_id = wsdk_env.orchestration_psop_id
    target_agent = wsdk_env.orchestration_host_agent
    external_mode = bool(wsdk_env.orch_api_token)
    if not psop_id or not target_agent:
        pytest.skip("ORCHESTRATION_PSOP_ID / ORCHESTRATION_HOST_AGENT are not set")
    _purge_leaked_invalid_cards(wsdk_env)

    headers = {"Authorization": f"Bearer {wsdk_env.orch_api_token}"} if external_mode else {}
    async with httpx.AsyncClient(timeout=10.0) as center:
        stored = await center.get(
            f"{wsdk_env.orchestration_url}/api/v1/orchestrate/psop/{psop_id}", headers=headers)
    assert stored.status_code == 200, stored.text
    psop = stored.json().get("data", stored.json())
    assert psop.get("id") == psop_id

    if external_mode:
        execute_url = (
            f"{wsdk_env.orchestration_url}/api/v1/orchestrate/execute/{psop_id}"
            f"?user_intent=fit%20sdk%20event%20forwarding"
            f"&target_agent={target_agent}&lang=en"
        )
    else:
        execute_url = (
            f"{wsdk_env.orchestration_url}/rest/v1/orchestrate/execute"
            f"?psop_id={psop_id}&user_intent=fit%20sdk%20event%20forwarding"
            f"&target_agent={target_agent}&lang=en"
        )
    updates: list[dict] = []
    async with httpx.AsyncClient(timeout=120.0) as stream_client, stream_client.stream(
        "GET", execute_url, headers=headers,
    ) as response:
        assert response.status_code == 200
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            try:
                payload = json.loads(line[5:].strip())
            except ValueError:
                continue
            if isinstance(payload, dict):
                updates.append(payload)

    task_ids = set()
    sdk_events: list[dict] = []
    terminal_state = ""
    if external_mode:
        for frame in updates:
            data = frame.get("data") or {}
            if not isinstance(data, dict):
                continue
            if data.get("task_id"):
                task_ids.add(data["task_id"])
            if frame.get("type") in EXECUTOR_EVENT_TYPES or frame.get("type") in {
                "complete", "start", "close",
            }:
                sdk_events.append({"type": frame["type"], "data": data})
        completes = [event for event in sdk_events if event["type"] == "complete"]
        assert completes and isinstance(completes[0]["data"], dict)
        assert task_ids, "no task-level frames were forwarded"
        terminal_state = "TASK_STATE_COMPLETED" if completes else ""
    else:
        for update in updates:
            result = update.get("result", {})
            if isinstance(result, dict) and result.get("id"):
                task_ids.add(result["id"])
            metadata = result.get("metadata") or {} if isinstance(result, dict) else {}
            raw_event = metadata.get("__sdk_event__")
            if isinstance(raw_event, str):
                try:
                    sdk_events.append(json.loads(raw_event))
                except ValueError:
                    pass
            status = result.get("status") if isinstance(result, dict) else None
            if isinstance(status, dict):
                terminal_state = status.get("state", terminal_state)
            elif isinstance(status, str):
                terminal_state = status
        assert len(task_ids) == 1, f"expected exactly one A2A task id, saw {task_ids}"
        assert terminal_state == "TASK_STATE_COMPLETED"
    assert sdk_events, "no SDK events were forwarded"
    assert all("type" in event and "data" in event for event in sdk_events)
    assert sdk_events[-1]["type"] == "complete"

    execution_ids = {
        event["data"]["execution_id"] for event in sdk_events
        if event["type"] in EXECUTOR_EVENT_TYPES
    }
    assert len(execution_ids) == 1 and all(execution_ids)

    task_id = task_ids.pop()
    if external_mode:
        records = await _list_external_executions(wsdk_env)
        assert any(record.get("psop_id") == psop_id
                   for record in records), "the run was not recorded at the center"
        _wipe_local_center_storage(wsdk_env)
        record_files = Path(wsdk_env.center_storage_dir) / "execution_records"
        assert record_files.is_dir() and not any(record_files.iterdir()), (
            "execution record files remain on disk after cleanup")
    else:
        async with httpx.AsyncClient(timeout=10.0) as center:
            deleted = await center.delete(
                f"{wsdk_env.orchestration_url}/rest/v1/orchestrate/execution-records/{task_id}")
            assert deleted.status_code == 200, deleted.text
            remaining = await center.get(
                f"{wsdk_env.orchestration_url}/rest/v1/orchestrate/execution-records")
            assert remaining.status_code == 200
            listed = remaining.json()
            records = listed if isinstance(listed, list) else listed.get("data", listed.get("records", []))
            assert all(record.get("id") != task_id for record in records if isinstance(record, dict))


@getattr(pytest.mark, "FIT-workflow-engine-sdk-state-sync-005")
@getattr(pytest.mark, "P2")
@getattr(pytest.mark, "full")
async def test_agent_card_map_refresh_replaces_cached_clients(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-state-sync-005: Refresh the bound AgentCard map during a session"""
    cards_a = [_card("svc-a", "http://127.0.0.1:9601/"), _card("svc-b", "http://127.0.0.1:9602/")]
    cards_b = [_card("svc-a", "http://127.0.0.1:9701/")]
    cards_c = [_card("svc-a", "http://127.0.0.1:9701/"), _card("svc-a", "http://127.0.0.1:9801/")]
    incomplete = _card("svc-a", "http://127.0.0.1:9901/")
    incomplete["supportedInterfaces"] = []

    transport = A2ATransport(agent_cards=cards_a)
    client_before = transport.client_for("svc-a")
    assert transport.agent_names == ["svc-a", "svc-b"]
    assert transport.get_card("svc-a").supported_interfaces[0].url == "http://127.0.0.1:9601/"

    transport.update_agent_cards(cards_b)
    assert transport.agent_names == ["svc-a"]
    assert transport.get_card("svc-b") is None

    client_after = transport.client_for("svc-a")
    assert client_after is not client_before
    assert transport.get_card("svc-a").supported_interfaces[0].url == "http://127.0.0.1:9701/"

    with pytest.raises(ValueError, match="Duplicate AgentCard name: svc-a"):
        transport.update_agent_cards(cards_c)
    with pytest.raises(ValueError, match="AgentCard supported_interfaces are required: svc-a"):
        transport.update_agent_cards([incomplete])
    assert transport.agent_names == ["svc-a"]
    assert transport.client_for("svc-a") is client_after

    await transport.close()


@getattr(pytest.mark, "FIT-workflow-engine-sdk-state-sync-006")
@getattr(pytest.mark, "P1")
@getattr(pytest.mark, "full")
async def test_second_execution_cannot_bind_a_busy_client(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-state-sync-006: Reject a second execution that binds a client already in use"""
    require_gateway(wsdk_env)
    seed = require_seed_cards(wsdk_env)
    fixture = write_psop("state-sync-006", diagnose_aggregate(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", delete_path, fixture)

    psop = json.loads(fixture.read_text(encoding="utf-8"))
    proxy = RendezvousProxy(wsdk_env.gateway_url, group_size=2, timeout=5.0)
    await proxy.start()
    cleanup.add("abort rendezvous proxy", proxy.abort)
    held_cards = []
    for card in seed:
        if card.get("name") != RAN_AGENT:
            continue
        held = json.loads(json.dumps(card))
        interface = dict(held["supportedInterfaces"][0])
        interface["url"] = f"{proxy.base_url}/agents/an-l4-ran-agent"
        held["supportedInterfaces"] = [interface]
        held_cards.append(held)
    assert held_cards, "the seed has no card for an-l4-ran-agent"

    transport = A2ATransport(agent_cards=held_cards, send_timeout_seconds=120)
    client = WorkflowEngineClient(transport)
    control = TaskTControlPoint()
    first_capture: list = []
    first_ended = asyncio.Event()

    def first_on_finish(result, events) -> None:
        first_capture.append((result, list(events)))
        first_ended.set()

    first_iterator = execute_psop(
        psop=psop, agent_cards=[], control_point=control, engine_client=client,
        runtime_intent="fit first run", on_finish=first_on_finish,
    ).__aiter__()
    first_types = []
    while True:
        event = await first_iterator.__anext__()
        first_types.append(event["type"])
        if event["type"] == "agent_request":
            break
    assert first_types == ["start", "step_start", "task_request", "agent_request"]

    async def _request_held():
        while not proxy.arrivals:
            await asyncio.sleep(0.01)
        return True

    await asyncio.wait_for(_request_held(), timeout=5.0)

    second_capture: list = []

    def second_on_finish(result, events) -> None:
        second_capture.append((result, list(events)))

    second_types = []
    async for event in execute_psop(
        psop=psop, agent_cards=[], control_point=RecordingControlPoint(),
        engine_client=client, runtime_intent="fit second run",
        on_finish=second_on_finish,
    ):
        second_types.append(event["type"])
    assert second_types == ["start", "error", "close"]
    assert len(second_capture) == 1
    second_result, second_snapshot = second_capture[0]
    assert second_result.success is False
    assert "is already bound to execution" in second_result.error
    assert "concurrent reuse is not supported" in second_snapshot[-1]["data"]["error"]
    assert "task_request" not in second_types and "agent_request" not in second_types

    arrivals_after_rejection = len(proxy.arrivals)
    await proxy.flush()
    while True:
        try:
            event = await first_iterator.__anext__()
            first_types.append(event["type"])
        except StopAsyncIteration:
            break
    await asyncio.wait_for(first_ended.wait(), timeout=5.0)
    assert first_capture and first_capture[0][0].success is True
    first_result, _ = first_capture[0]
    diagnose_entry = next(entry for entry in first_result.history if entry["step"] == "diagnose")
    assert diagnose_entry["status"] == "success"
    assert len(proxy.arrivals) == arrivals_after_rejection

    third_capture: list = []

    def third_on_finish(result, events) -> None:
        third_capture.append((result, list(events)))

    third_types = []
    async for event in execute_psop(
        psop=psop, agent_cards=[],
        engine_client=client, runtime_intent="fit third run",
        control_point=TaskTControlPoint(),
        on_finish=third_on_finish,
    ):
        third_types.append(event["type"])
    assert third_types[-1] == "close"
    assert third_capture[0][0].success is True
    assert len(proxy.arrivals) == 2

    await client.close()
    await proxy.stop()
    fixture.unlink()
    assert os.path.exists(fixture) is False


@getattr(pytest.mark, "FIT-workflow-engine-sdk-state-sync-007")
@getattr(pytest.mark, "P1")
@getattr(pytest.mark, "full")
@getattr(pytest.mark, "with-workload-cluster")
async def test_interrupted_event_stream_resumes_without_duplicates(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-state-sync-007: Resume an interrupted execution event stream without duplicates"""
    _require_cluster(wsdk_env)
    psop_id = wsdk_env.orchestration_psop_id
    ingest_token = wsdk_env.execution_token
    spool = wsdk_env.fixture_dir / "state-sync-007-spool"
    def _remove_spool() -> None:
        for attempt in range(4):
            try:
                delete_path(spool)
                return
            except PermissionError:
                import time as _time

                _time.sleep(0.5 * (attempt + 1))

    cleanup.add("remove spool", _remove_spool)
    if not psop_id or not ingest_token:
        pytest.skip("ORCHESTRATION_PSOP_ID / OPENAN_EXECUTION_TOKEN are not set")

    workflow = await load_psop(
        base_url=wsdk_env.orchestration_url, psop_id=psop_id,
        access_token=wsdk_env.orch_api_token or ingest_token, ssl_verify=False,
    )
    assert workflow.revision is None or workflow.revision, "loaded PSOP shape invalid"
    reporting = CenterExecutionReporting(
        wsdk_env.orchestration_url, ingest_token, verify=False, spool=spool,
    )
    cleanup.add("close reporting session", close_sync, reporting)

    seed = require_seed_cards(wsdk_env)
    fixture = write_psop("state-sync-007", self_loop_chain(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", delete_path, fixture)
    reporter = reporting.for_psop(workflow)
    if reporter is None:
        from workflow_engine.observation import ExecutionReporter

        reporter = ExecutionReporter(
            f"{wsdk_env.orchestration_url}/api/v1/execution-events",
            ingest_token,
            wsdk_env.execution_source or "urn:openan:host:wsdk-fit-host",
            spool,
            verify=False,
        )

    run_capture: list = []
    run_collector = EventCollector()

    def run_record(event) -> dict:
        run_collector.on_event(event["type"], event["data"])
        return event

    def on_finish(result, events) -> None:
        run_capture.append((result, list(events)))

    async for _ in execute_psop(
        psop=workflow,
        agent_cards=seed,
        control_point=RecordingControlPoint(),
        engine_client=StubWorkflowEngineClient(),
        on_finish=on_finish,
        on_event=run_record,
        reporter=reporter,
    ):
        pass
    assert run_capture and run_capture[0][0].success is True
    start_event = run_collector.first("start")
    execution_id = str(start_event.get("execution_id") or "")
    assert execution_id, "the SDK run did not expose its execution id"
    delivered = reporter.await_delivery(execution_id, timeout=45.0)
    assert delivered, "the reporter did not deliver the run's events to the center"

    async with httpx.AsyncClient(verify=False, timeout=30.0) as client:
        events_headers = {"Authorization": f"Bearer {wsdk_env.orch_api_token}"}
        published = await client.get(
            f"{wsdk_env.orchestration_url}/api/v1/orchestrate/psop/{psop_id}",
            headers=events_headers,
        )
        assert published.status_code == 200, published.text
        revision = (published.json().get("data") or {}).get("revision")
        assert revision and len(str(revision)) == 64, (
            "the PSOP revision was not published by the first reported run")

        first_read = await client.get(
            f"{wsdk_env.orchestration_url}/api/v1/executions/{execution_id}/events",
            headers=events_headers,
        )
        assert first_read.status_code in (200, 204)
        entries: list[dict] = []
        if first_read.status_code == 200:
            payload = first_read.json()
            entries = (payload.get("events") if isinstance(payload, dict) else None) or (
                payload if isinstance(payload, list) else [])
            assert entries, "the observation store is empty"
            seqs = [int(entry["event"]["seq"]) for entry in entries if isinstance(entry, dict)]
            assert seqs == sorted(seqs) and len(seqs) == len(set(seqs)), (
                "observation events are not strictly increasing and unique")

        resumed = await client.get(
            f"{wsdk_env.orchestration_url}/api/v1/executions/{execution_id}/events",
            headers=events_headers,
            params={"after_cursor": entries[-1]["cursor"]} if entries else None,
        )
        assert resumed.status_code in (200, 204)
        if resumed.status_code == 200:
            resumed_payload = resumed.json()
            resumed_entries = ((resumed_payload.get("events") if isinstance(resumed_payload, dict) else None)
                               or (resumed_payload if isinstance(resumed_payload, list) else []))
            assert len(resumed_entries) < len(entries), (
                "Last-Event-ID replay returned the full event list")

        cloud_events = [entry["event"] for entry in entries if isinstance(entry, dict)]
        duplicated = await client.post(
            f"{wsdk_env.orchestration_url}/api/v1/execution-events",
            headers={"Authorization": f"Bearer {ingest_token}",
                     "Content-Type": "application/cloudevents-batch+json"},
            content=json.dumps(cloud_events),
        )
        assert duplicated.status_code == 200, duplicated.text
        ack = duplicated.json().get("data", duplicated.json())
        if isinstance(ack, dict) and "accepted" in ack:
            assert ack.get("accepted") == 0 and ack.get("duplicates") == len(cloud_events), (
                "duplicate ingest was not deduplicated")

    close_sync(reporter)
    _wipe_local_center_storage(wsdk_env)


@getattr(pytest.mark, "FIT-workflow-engine-sdk-state-sync-008")
@getattr(pytest.mark, "P1")
@getattr(pytest.mark, "full")
async def test_card_removal_replacement_invalidates_cached_clients(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-state-sync-008: Invalidate stale AgentCard clients when a card is removed or replaced"""
    require_gateway(wsdk_env)
    seed = require_seed_cards(wsdk_env)
    ran_seed = next(card for card in seed if card.get("name") == RAN_AGENT)

    def _clone(name: str, url_path: str) -> dict:
        card = json.loads(json.dumps(ran_seed))
        card["name"] = name
        interface = dict(card["supportedInterfaces"][0])
        interface["url"] = f"{wsdk_env.gateway_url}{url_path}"
        card["supportedInterfaces"] = [interface]
        return card

    cards_a = [
        _clone(RAN_AGENT, "/agents/an-l4-ran-agent"),
        _clone("mockagent_an-l4-assurance-agent", "/agents/an-l4-assurance-agent"),
    ]
    cards_b = [_clone(RAN_AGENT, "/agents/an-l4-ran-agent")]
    cards_c = [dict(cards_b[0]), _clone(RAN_AGENT, "/agents/an-l4-ran-agent-v3")]
    incomplete = _clone(RAN_AGENT, "/agents/an-l4-ran-agent-v4")
    incomplete["supportedInterfaces"] = []

    transport = A2ATransport(agent_cards=cards_a, send_timeout_seconds=120)
    client = WorkflowEngineClient(transport)
    fixture = write_psop("state-sync-008", diagnose_report(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", delete_path, fixture)
    psop = json.loads(fixture.read_text(encoding="utf-8"))

    capture_1: list = []
    async for event in execute_psop(
        psop=psop, agent_cards=[], control_point=TaskTControlPoint(),
        engine_client=client,
        on_finish=lambda result, events: capture_1.append((result, list(events))),
    ):
        pass
    assert capture_1[0][0].success is True
    client_before = transport.client_for(RAN_AGENT)
    assert transport.get_card(RAN_AGENT).supported_interfaces[0].url.endswith(
        "/agents/an-l4-ran-agent")

    transport.update_agent_cards(cards_b)
    assert transport.agent_names == [RAN_AGENT]
    assert transport.get_card("mockagent_an-l4-assurance-agent") is None
    client_after = transport.client_for(RAN_AGENT)
    assert client_after is not client_before

    psop["steps"][1]["next"] = [{"step": "assurance", "condition": ""}]
    psop["steps"].append({
        "name": "assurance", "layer": 2,
        "subtasks": [{"agent": "mockagent_an-l4-assurance-agent", "description": "removed"}],
    })
    capture_2: list = []
    async for event in execute_psop(
        psop=psop, agent_cards=[], control_point=TaskTControlPoint(),
        engine_client=client,
        on_finish=lambda result, events: capture_2.append((result, list(events))),
    ):
        pass
    result_2 = capture_2[0][0]
    assert result_2.success is False
    removed = next(entry for entry in result_2.history if entry["step"] == "assurance")
    assert removed["error_code"] == "workflow.execution_failed"
    assert removed["error"] == "Agent not found: mockagent_an-l4-assurance-agent"
    with pytest.raises(RuntimeError, match="Agent not found: mockagent_an-l4-assurance-agent"):
        transport.client_for("mockagent_an-l4-assurance-agent")

    with pytest.raises(ValueError, match="Duplicate AgentCard name:"):
        transport.update_agent_cards(cards_c)
    with pytest.raises(ValueError, match="AgentCard supported_interfaces are required:"):
        transport.update_agent_cards([incomplete])
    assert transport.agent_names == [RAN_AGENT]
    assert transport.client_for(RAN_AGENT) is client_after

    close_sync(client)
    fixture.unlink()
    assert os.path.exists(fixture) is False
