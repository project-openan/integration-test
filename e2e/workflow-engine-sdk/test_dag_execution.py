"""Source CSV: docs/plans/26-winter/testcases-workflow-engine-sdk.csv

Covered case IDs:
FIT-workflow-engine-sdk-dag-execution-001..008

Every case in this module runs the SDK embedded with StubWorkflowEngineClient,
so no external agent endpoint is required.
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid

import pytest
from workflow_engine.client.stub_engine_client import StubWorkflowEngineClient
from workflow_engine.core.executor import WorkflowExecutor
from workflow_engine.core.models import TaskResult, Workflow
from workflow_engine.runner import execute_psop

from utils.callbacks import (
    DenyingRouteControlPoint,
    EventCollector,
    RecordingControlPoint,
)
from utils.env import WsdkEnv
from utils.psop import (
    any_success_fan,
    blank_agent_subtask,
    conditional_fanout_with_conditions,
    deeper,
    diamond,
    duplicate_steps,
    failing_self_loop_chain,
    late_branch_join,
    linear_three_step,
    mixed_context_from,
    reserved_terminal_step,
    self_cycle,
    two_remote,
    unknown_edge_target,
    write_psop,
)
from utils.stubs import BlockingDispatchStub, CountingStub, OrderedAnySuccessStub

pytestmark = [
    getattr(pytest.mark, "workflow-engine-sdk"),
    getattr(pytest.mark, "26-winter"),
    getattr(pytest.mark, "docker-compose"),
]

HISTORY_KEYS = {
    "step", "subtask_index", "task", "agent", "status", "task_id",
    "outputs", "error", "error_code", "error_details",
}
TERMINAL_TARGETS = {"end", "retry", "endNode"}
RUNTIME_INTENT = "fit fixed runtime intent"


def _delete(path) -> None:
    path.unlink(missing_ok=True)


def _recomputed_task_id(execution_id: str, entry: dict) -> str:
    return str(uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"{execution_id}:{entry['step']}:{entry['subtask_index']}",
    ))


@getattr(pytest.mark, "FIT-workflow-engine-sdk-dag-execution-001")
@getattr(pytest.mark, "P0")
@getattr(pytest.mark, "smoke")
async def test_linear_dag_executes_in_dependency_order(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-dag-execution-001: Execute a linear PSOP DAG in dependency order"""
    fixture = write_psop("dag-execution-001", linear_three_step(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", _delete, fixture)
    event_log = wsdk_env.fixture_dir / "dag-execution-001-events.jsonl"
    cleanup.add("delete event log", _delete, event_log)
    collector = EventCollector(log_path=event_log)

    workflow = Workflow.from_json(fixture.read_text(encoding="utf-8"))
    assert [step.name for step in workflow.steps] == ["a", "b", "c"]
    assert workflow.steps[0].layer == 0
    assert {edge.step for edge in workflow.steps[0].next} == {"b"}
    assert {edge.step for edge in workflow.steps[1].next} == {"c"}

    control = RecordingControlPoint()
    executor = WorkflowExecutor(
        workflow, control, StubWorkflowEngineClient(), event_callback=collector,
    )
    result = await executor.run()

    assert result.success is True and result.error is None
    assert control.order == ["a", "b", "c"]
    assert set(executor.step_outputs) == {"a", "b", "c"}
    assert len(result.history) == 3
    assert all(HISTORY_KEYS == set(entry.keys()) for entry in result.history)

    for entry in result.history:
        assert entry["task_id"] == _recomputed_task_id(executor.execution_id, entry)

    fixture.unlink()
    event_log.unlink(missing_ok=True)
    control.order.clear()
    collector.clear()
    assert os.path.exists(fixture) is False
    assert os.path.exists(event_log) is False
    assert control.order == [] and collector.events == []


@getattr(pytest.mark, "FIT-workflow-engine-sdk-dag-execution-002")
@getattr(pytest.mark, "P1")
@getattr(pytest.mark, "full")
async def test_merge_step_waits_for_all_ancestors(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-dag-execution-002: Join a merge step only after all ancestors finish"""
    fixture = write_psop("dag-execution-002", late_branch_join(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", _delete, fixture)

    workflow = Workflow.from_json(fixture.read_text(encoding="utf-8"))
    names = {step.name for step in workflow.steps}
    incoming: dict[str, list[str]] = {}
    for step in workflow.steps:
        for edge in step.next:
            assert edge.step in names or edge.step in TERMINAL_TARGETS, (
                f"edge {step.name} -> {edge.step} does not resolve"
            )
            incoming.setdefault(edge.step, []).append(step.name)
    assert sorted(incoming["m"]) == ["p", "q"]

    control = RecordingControlPoint()
    executor = WorkflowExecutor(
        workflow, control, StubWorkflowEngineClient(), event_callback=EventCollector(),
    )
    result = await executor.run()

    assert result.success is True and result.error is None
    assert set(control.order) == {"a", "b", "c", "d", "s", "q", "p", "m"}
    assert control.order.index("m") > control.order.index("p")
    assert control.order.index("m") > control.order.index("q")
    assert control.order[-1] == "m"
    assert executor.step_execution_results["m"]
    assert len(executor.step_outputs["m"]) == 1

    fixture.unlink()
    control.order.clear()
    assert os.path.exists(fixture) is False and control.order == []


@getattr(pytest.mark, "FIT-workflow-engine-sdk-dag-execution-003")
@getattr(pytest.mark, "P1")
@getattr(pytest.mark, "full")
async def test_context_from_scopes_the_upstream_window(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-dag-execution-003: Scope upstream results by the context_from window"""
    shapes = [
        ("diamond-default", diamond()),
        ("diamond-star", diamond(context_from=["*"])),
        ("diamond-empty", diamond(context_from=[])),
        ("deeper-source", deeper(context_from=["source"])),
    ]
    fixtures = {}
    for label, shape in shapes:
        fixtures[label] = write_psop(f"dag-execution-003-{label}", shape, wsdk_env.fixture_dir)
        cleanup.add(f"delete fixture {label}", _delete, fixtures[label])

    controls: dict[str, RecordingControlPoint] = {}
    for label, shape in shapes:
        control = RecordingControlPoint()
        executor = WorkflowExecutor(
            Workflow.from_json(fixtures[label].read_text(encoding="utf-8")),
            control, StubWorkflowEngineClient(), runtime_intent=RUNTIME_INTENT,
        )
        result = await executor.run()
        assert result.success is True, f"{label}: {result.error}"
        controls[label] = control

    default_merge = controls["diamond-default"].task_requests[-1]
    upstream = default_merge.workflow_input.upstream_results
    assert [item.step_name for item in upstream] == ["left", "right"]
    assert all(
        item.task_results[0].outputs == (f"OK from agent_{item.step_name}",)
        for item in upstream
    )

    star_merge = controls["diamond-star"].task_requests[-1]
    assert [item.step_name for item in star_merge.workflow_input.upstream_results] == [
        "left", "right", "source"]
    empty_merge = controls["diamond-empty"].task_requests[-1]
    assert empty_merge.workflow_input.upstream_results == ()

    deep_merge = controls["deeper-source"].task_requests[-1]
    assert [item.step_name for item in deep_merge.workflow_input.upstream_results] == ["source"]
    assert deep_merge.workflow_input.runtime_intent == RUNTIME_INTENT

    for control in controls.values():
        for request in control.task_requests:
            assert request.instruction == f"task-{request.step_name}"
            assert "Runtime Context" not in request.instruction

    for path in fixtures.values():
        path.unlink()
    for control in controls.values():
        control.task_requests.clear()
    assert all(os.path.exists(path) is False for path in fixtures.values())
    assert all(control.task_requests == [] for control in controls.values())


@getattr(pytest.mark, "FIT-workflow-engine-sdk-dag-execution-004")
@getattr(pytest.mark, "P1")
@getattr(pytest.mark, "full")
async def test_invalid_dag_is_rejected_before_any_dispatch(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-dag-execution-004: Reject an invalid DAG before dispatching any task"""
    malformed = [
        ("duplicate", duplicate_steps, "duplicate step 'dup'"),
        ("unknown-edge", unknown_edge_target, "references unknown step 'z'"),
        ("self-cycle", self_cycle, "contains a cycle"),
        ("reserved-terminal", reserved_terminal_step, "is reserved for a terminal route"),
        ("mixed-context", mixed_context_from, "cannot combine '*' with named context sources"),
        ("blank-agent", blank_agent_subtask, "has a subtask with blank agent"),
    ]
    fixtures = {}
    for label, builder, _ in malformed:
        fixtures[label] = write_psop(f"dag-execution-004-{label}", builder(), wsdk_env.fixture_dir)
        cleanup.add(f"delete fixture {label}", _delete, fixtures[label])

    for label, _, fragment in malformed:
        control = RecordingControlPoint()
        stub = CountingStub()
        collector = EventCollector()
        workflow = Workflow.from_json(fixtures[label].read_text(encoding="utf-8"))
        executor = WorkflowExecutor(workflow, control, stub, event_callback=collector)

        result = await executor.run()

        assert result.success is False
        assert result.error.startswith("Invalid workflow: ")
        assert fragment in result.error
        assert control.order == [] and control.self_calls == []
        assert stub.dispatch_calls == []
        error_events = collector.by_type("error")
        assert len(error_events) == 1
        assert error_events[0]["execution_id"] == executor.execution_id
        assert error_events[0]["error"]

    for path in fixtures.values():
        path.unlink()
    assert all(os.path.exists(path) is False for path in fixtures.values())


@getattr(pytest.mark, "FIT-workflow-engine-sdk-dag-execution-005")
@getattr(pytest.mark, "P2")
@getattr(pytest.mark, "full")
async def test_all_denied_conditional_edges_end_their_branch(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-dag-execution-005: End a branch when all conditional edges are denied"""
    fixture = write_psop(
        "dag-execution-005", conditional_fanout_with_conditions(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", _delete, fixture)
    workflow = Workflow.from_json(fixture.read_text(encoding="utf-8"))

    control = DenyingRouteControlPoint()
    collector = EventCollector()
    executor = WorkflowExecutor(
        workflow, control, StubWorkflowEngineClient(), event_callback=collector,
    )
    result = await executor.run()

    assert result.success is True and result.error is None
    assert len(control.route_requests) == 2
    assert [(item.step_name, item.next_step, item.condition) for item in control.route_requests] == [
        ("source", "a", "eligible"), ("source", "b", "healthy")]

    assert set(result.step_outputs) == {"source", "close"}
    started = [data["step"] for data in collector.by_type("step_start")]
    assert "a" not in started and "b" not in started

    decisions = collector.by_type("route_decision")
    assert len(decisions) == 3
    assert all(
        {"step", "next", "condition", "conditional", "allowed", "reason"} <= set(data)
        for data in decisions
    )
    denied = [data for data in decisions if data["conditional"]]
    assert len(denied) == 2
    assert all(data["allowed"] is False for data in denied)
    unconditional = [data for data in decisions if not data["conditional"]]
    assert len(unconditional) == 1
    assert unconditional[0]["next"] == "close"
    assert unconditional[0]["allowed"] is True
    assert unconditional[0]["reason"] == "unconditional edge"

    fixture.unlink()
    control.route_requests.clear()
    collector.clear()
    assert os.path.exists(fixture) is False
    assert control.route_requests == [] and collector.events == []


@getattr(pytest.mark, "FIT-workflow-engine-sdk-dag-execution-006")
@getattr(pytest.mark, "P2")
@getattr(pytest.mark, "full")
async def test_failed_step_reports_failed_workflow_outcome(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-dag-execution-006: Report a failed step as a failed workflow outcome"""
    fixture = write_psop("dag-execution-006", failing_self_loop_chain(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", _delete, fixture)
    workflow = Workflow.from_json(fixture.read_text(encoding="utf-8"))

    control = RecordingControlPoint(self_results={
        "dispatch": TaskResult.failed("biz.policy_rejected", "rejected by policy"),
    })
    collector = EventCollector()
    executor = WorkflowExecutor(
        workflow, control, StubWorkflowEngineClient(), event_callback=collector,
    )
    result = await executor.run()

    completes = collector.by_type("workflow_complete")
    assert len(completes) == 1 and completes[0]["success"] is False
    step_errors = [data for data in collector.by_type("error") if data.get("step")]
    assert [data["step"] for data in step_errors] == ["dispatch"]

    assert result.success is False and result.error == "Step execution failed"

    by_step = {entry["step"]: entry for entry in result.history}
    assert by_step["dispatch"]["status"] == "failed"
    assert by_step["dispatch"]["error"] == "rejected by policy"
    assert by_step["dispatch"]["error_code"] == "biz.policy_rejected"
    assert by_step["start"]["status"] == "success"

    assert step_errors[0]["error_code"] == "workflow.step_failed"
    assert set(result.step_outputs) == {"start", "dispatch"}
    assert "aggregate" not in control.self_calls

    fixture.unlink()
    collector.clear()
    assert os.path.exists(fixture) is False and collector.events == []


@getattr(pytest.mark, "FIT-workflow-engine-sdk-dag-execution-007")
@getattr(pytest.mark, "P0")
@getattr(pytest.mark, "smoke")
async def test_any_success_stays_successful_with_partial_failure(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-dag-execution-007: Keep the workflow successful when ANY_SUCCESS has a partial failure"""
    fixture = write_psop("dag-execution-007", any_success_fan(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", _delete, fixture)
    collector = EventCollector()
    captured: list = []
    control = RecordingControlPoint()
    stub = OrderedAnySuccessStub(
        collector, failing_agents={"agentA"}, gated_agents={"agentB"},
    )

    def on_finish(result, events) -> None:
        captured.append((result, list(events)))

    def record(event) -> dict:
        collector.on_event(event["type"], event["data"])
        return event

    yielded: list[str] = []
    async for event in execute_psop(
        psop=json.loads(fixture.read_text(encoding="utf-8")),
        agent_cards=[],
        control_point=control,
        engine_client=stub,
        on_finish=on_finish,
        on_event=record,
    ):
        yielded.append(event["type"])

    assert yielded[0] == "start" and yielded[-1] == "close"
    assert len(captured) == 1
    result, snapshot = captured[0]

    assert result.success is True and result.error is None

    completes = [item for item in snapshot if item["type"] == "workflow_complete"]
    assert len(completes) == 1 and completes[0]["data"]["success"] is True
    assert all(
        item["data"].get("error_code") != "workflow.step_failed" for item in snapshot
    )
    agent_a = next(
        data for data in collector.by_type("task_response") if data["agent"] == "agentA"
    )
    assert agent_a["status"] == "failed"

    assert [(entry["step"], entry["agent"], entry["status"]) for entry in result.history] == [
        ("fan", "agentA", "failed"), ("fan", "agentB", "success"), ("report", "local", "success"),
    ]
    assert result.history[0]["error"] == "remote agent failed"
    assert result.history[0]["error_code"] == "a2a.task_failed"
    assert result.history[1]["error"] == "" and result.history[1]["error_code"] == ""

    assert set(result.step_outputs["fan"].keys()) == {"fast fail", "slow ok"}
    assert len(result.step_outputs["report"]) == 1
    assert control.self_calls == ["report"]

    fixture.unlink()
    collector.clear()
    captured.clear()
    assert os.path.exists(fixture) is False
    assert collector.events == [] and captured == []


@getattr(pytest.mark, "FIT-workflow-engine-sdk-dag-execution-008")
@getattr(pytest.mark, "P1")
@getattr(pytest.mark, "full")
async def test_closing_stream_mid_dispatch_releases_the_execution(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-dag-execution-008: Close the execution stream mid-dispatch and release the execution"""
    fixture = write_psop("dag-execution-008", two_remote(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", _delete, fixture)
    stub = BlockingDispatchStub()
    cleanup.add("release stub barrier", stub.release)
    control = RecordingControlPoint()
    captured: list = []

    def on_finish(result, events) -> None:
        captured.append((result, list(events)))

    iterator = execute_psop(
        psop=json.loads(fixture.read_text(encoding="utf-8")),
        agent_cards=[],
        control_point=control,
        engine_client=stub,
        on_finish=on_finish,
    ).__aiter__()

    yielded = [await iterator.__anext__() for _ in range(3)]
    assert [event["type"] for event in yielded] == ["start", "step_start", "task_request"]
    await asyncio.wait_for(stub.entered.wait(), timeout=5.0)
    assert stub.dispatch_calls == [("step1", "agentA")]

    await iterator.aclose()
    with pytest.raises(StopAsyncIteration):
        await iterator.__anext__()

    assert len(captured) == 1
    result, snapshot = captured[0]
    assert result.success is False
    assert result.error == "Workflow cancelled (client disconnected)"
    snapshot_types = [item["type"] for item in snapshot]
    assert snapshot_types[:3] == ["start", "step_start", "task_request"]
    assert snapshot_types[-1] == "error"
    assert "complete" not in snapshot_types and "close" not in snapshot_types
    assert result.history == [] and result.step_outputs == {}
    assert snapshot[-1]["data"]["error"] == "Workflow cancelled (client disconnected)"
    assert snapshot[-1]["data"]["history"] == []
    assert snapshot[-1]["data"]["step_outputs"] == {}

    assert stub.dispatch_calls == [("step1", "agentA")]
    assert stub.active_execution is None
    stub.begin_execution("fresh-execution-id", control, EventCollector())
    stub.end_execution("fresh-execution-id")

    stub.release()
    fixture.unlink()
    control.order.clear()
    control.task_requests.clear()
    captured.clear()
    assert os.path.exists(fixture) is False
    assert captured == [] and control.order == []
