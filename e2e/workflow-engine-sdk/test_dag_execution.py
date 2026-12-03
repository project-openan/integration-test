"""dag-execution-001..009 for workflow-exec-engine 0.1.2 (batch A).

Every case drives the executor with the SDK's own StubWorkflowEngineClient (or a
scripted subclass of it), so no agent endpoint, registry or center is involved.
Fixtures are case-owned JSON files written under tmp_path and deleted in cleanup.
"""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

import pytest

from utils.agents import make_card
from utils.harness import (
    DenyingRouteControlPoint,
    EventCollector,
    InputCapturingControlPoint,
    RecordingControlPoint,
    ScriptedSelfControlPoint,
)
from utils.psops import (
    any_success_psop,
    cancel_after_success_psop,
    chain_psop,
    conditional_branch_psop,
    diamond_psop,
    invalid_psops,
    linear_psop,
    linear_remote_psop,
    load_fixture,
    merge_psop,
    step_failure_psop,
    write_fixture,
)
from utils.reporting import ReporterDouble
from utils.stubs import (
    BlockingDispatchStub,
    DispatchRecordingStub,
    GatedSlowStub,
    OrderedFanStub,
)

from workflow_engine import (
    StubWorkflowEngineClient,
    TaskResult,
    Workflow,
    WorkflowExecutor,
    execute_psop,
)
from workflow_engine.core.context_builder import ContextBuilder

pytestmark = pytest.mark.asyncio

HISTORY_KEYS = {
    "step", "subtask_index", "task", "agent", "status", "task_id",
    "outputs", "error", "error_code", "error_details",
}


async def test_dag_execution_001_linear_dependency_order(tmp_path):
    fixture = write_fixture(tmp_path, "linear.json", linear_psop())
    control = RecordingControlPoint()
    try:
        workflow = Workflow.from_dict(load_fixture(fixture))
        assert [step.name for step in workflow.steps] == ["a", "b", "c"]
        assert workflow.steps[0].layer == 0
        builder = ContextBuilder(workflow)
        for downstream in ("b", "c"):
            assert "a" in builder.get_all_predecessors(downstream)

        executor = WorkflowExecutor(
            workflow=workflow, control_point=control, engine_client=StubWorkflowEngineClient()
        )
        result = await executor.run()

        assert result.success is True
        assert result.error is None
        assert control.order == ["a", "b", "c"]
        assert set(executor.step_outputs) == {"a", "b", "c"}
        assert set(result.step_outputs) == {"a", "b", "c"}
        assert len(result.history) == 3
        for entry in result.history:
            assert set(entry.keys()) == HISTORY_KEYS
        for entry in result.history:
            recomputed = str(uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"{executor.execution_id}:{entry['step']}:{entry['subtask_index']}",
            ))
            assert entry["task_id"] == recomputed
    finally:
        fixture.unlink()
        control.task_requests.clear()
    assert not fixture.exists()
    assert control.order == []


async def test_dag_execution_002_merge_waits_for_all_ancestors(tmp_path):
    fixture = write_fixture(tmp_path, "merge.json", merge_psop())
    control = RecordingControlPoint()
    try:
        workflow = Workflow.from_dict(load_fixture(fixture))
        builder = ContextBuilder(workflow)
        assert sorted(builder.get_step_predecessors("m")) == ["p", "q"]
        declared = {step.name for step in workflow.steps}
        for step in workflow.steps:
            for jump in step.next:
                assert jump.step in declared | {"endNode"}

        executor = WorkflowExecutor(
            workflow=workflow, control_point=control, engine_client=StubWorkflowEngineClient()
        )
        result = await executor.run()

        assert result.success is True
        assert result.error is None
        assert set(control.order) == {"a", "b", "c", "d", "q", "s", "p", "m"}
        assert control.order.index("m") > control.order.index("p")
        assert control.order.index("m") > control.order.index("q")
        assert control.order[-1] == "m"
        assert executor.step_execution_results["m"]
        assert len(executor.step_outputs["m"]) == 1
    finally:
        fixture.unlink()
        control.task_requests.clear()
    assert not fixture.exists()
    assert control.order == []


async def _run_and_capture(fixture, runtime_intent: str = "") -> InputCapturingControlPoint:
    control = InputCapturingControlPoint()
    workflow = Workflow.from_dict(load_fixture(fixture))
    executor = WorkflowExecutor(
        workflow=workflow, control_point=control,
        engine_client=StubWorkflowEngineClient(), runtime_intent=runtime_intent,
    )
    result = await executor.run()
    assert result.success is True
    return control


def _captured_input(control: InputCapturingControlPoint, step_name: str):
    inputs = [
        workflow_input
        for name, workflow_input in control.captured_inputs
        if name == step_name
    ]
    assert len(inputs) == 1
    return inputs[0]


async def test_dag_execution_003_context_from_window(tmp_path):
    fixtures: dict[str, Path] = {}
    captures: list[InputCapturingControlPoint] = []
    try:
        fixtures["default"] = write_fixture(tmp_path, "diamond-default.json", diamond_psop(None))
        fixtures["star"] = write_fixture(tmp_path, "diamond-star.json", diamond_psop(["*"]))
        fixtures["empty"] = write_fixture(tmp_path, "diamond-empty.json", diamond_psop([]))
        fixtures["chain"] = write_fixture(tmp_path, "chain.json", chain_psop())

        # 1. an omitted context_from selects the direct predecessors (left, right)
        control = await _run_and_capture(fixtures["default"])
        captures.append(control)
        upstream = _captured_input(control, "merge").upstream_results
        assert [item.step_name for item in upstream] == ["left", "right"]
        for item in upstream:
            assert item.task_results[0].outputs == (f"OK from agent{item.step_name.capitalize()}",)

        # 2. "*" selects every ancestor; [] selects none
        control = await _run_and_capture(fixtures["star"])
        captures.append(control)
        star = _captured_input(control, "merge").upstream_results
        assert [item.step_name for item in star] == ["left", "right", "source"]
        control = await _run_and_capture(fixtures["empty"])
        captures.append(control)
        assert _captured_input(control, "merge").upstream_results == ()

        # 3. a named source selects only that ancestor, and runtime_intent is carried
        control = await _run_and_capture(fixtures["chain"], runtime_intent="e2e fixed intent")
        captures.append(control)
        chain_input = _captured_input(control, "merge2")
        assert [item.step_name for item in chain_input.upstream_results] == ["source"]
        assert chain_input.runtime_intent == "e2e fixed intent"

        # 4. the instruction is never rewritten with upstream results
        request = [r for r in control.task_requests if r.step_name == "merge2"][0]
        assert request.instruction == "collect the source facts"
        assert "Runtime Context" not in request.instruction
        assert "OK from" not in request.instruction
    finally:
        for path in fixtures.values():
            path.unlink(missing_ok=True)
        for captured in captures:
            captured.task_requests.clear()
            captured.captured_inputs.clear()
    assert all(not path.exists() for path in fixtures.values())
    assert all(captured.captured_inputs == [] for captured in captures)


async def test_dag_execution_004_invalid_dag_rejected_before_dispatch(tmp_path):
    fixture_dir = tmp_path / "invalid"
    fixture_dir.mkdir()
    fragments = {
        "duplicate": "duplicate step 'dup'",
        "unknown-target": "references unknown step 'z'",
        "self-cycle": "contains a cycle",
        "reserved-name": "is reserved for a terminal route",
        "star-combined": "cannot combine '*' with named context sources",
        "blank-agent": "has a subtask with blank agent",
    }
    paths: dict[str, Path] = {}
    collector = EventCollector()
    stub = DispatchRecordingStub()
    control = RecordingControlPoint()
    try:
        for key, payload in invalid_psops().items():
            paths[key] = write_fixture(fixture_dir, f"invalid-{key}.json", payload)
        # a seventh fixture carries two fragments, to pin the "; " join
        combined = invalid_psops()["duplicate"]
        combined["steps"][0]["subtasks"][0]["agent"] = ""
        paths["combined"] = write_fixture(fixture_dir, "invalid-combined.json", combined)

        for key, fixture in paths.items():
            workflow = Workflow.from_dict(load_fixture(fixture))
            executor = WorkflowExecutor(
                workflow=workflow, control_point=control,
                engine_client=stub, event_callback=collector,
            )
            collector.clear()
            result = await executor.run()

            assert result.success is False
            assert (result.error or "").startswith("Invalid workflow: ")
            if key == "combined":
                assert "duplicate step 'dup'" in result.error
                assert "has a subtask with blank agent" in result.error
                assert "; " in result.error
            else:
                assert fragments[key] in result.error
            error_events = collector.of_type("error")
            assert len(error_events) == 1
            assert error_events[0]["execution_id"] == executor.execution_id
            assert error_events[0]["error"]
            # nothing was dispatched and no agent was contacted
            assert control.task_requests == []
            assert control.self_requests == []
            assert stub.dispatched == []
    finally:
        for path in paths.values():
            path.unlink(missing_ok=True)
        shutil.rmtree(fixture_dir, ignore_errors=True)
        collector.clear()
    assert not fixture_dir.exists()
    assert collector.events == [] and control.task_requests == [] and stub.dispatched == []


async def test_dag_execution_005_conditional_edges_denied(tmp_path):
    fixture = write_fixture(tmp_path, "conditional.json", conditional_branch_psop())
    control = DenyingRouteControlPoint("denied by policy")
    collector = EventCollector()
    try:
        workflow = Workflow.from_dict(load_fixture(fixture))
        executor = WorkflowExecutor(
            workflow=workflow, control_point=control,
            engine_client=StubWorkflowEngineClient(), event_callback=collector,
        )
        result = await executor.run()

        assert result.success is True
        assert result.error is None
        # on_route saw exactly the two conditional edges, never the unconditional one
        assert len(control.route_requests) == 2
        by_edge = {(r.step_name, r.next_step): r for r in control.route_requests}
        assert set(by_edge) == {("source", "a"), ("source", "b")}
        assert by_edge[("source", "a")].condition == "eligible"
        assert by_edge[("source", "b")].condition == "healthy"

        assert set(result.step_outputs) == {"source", "close"}
        assert all(
            data["step"] not in {"a", "b"}
            for data in collector.of_type("step_start")
        )

        routes = collector.of_type("route_decision")
        assert len(routes) == 3
        required_keys = {"step", "next", "condition", "conditional", "allowed", "reason"}
        by_next = {route["next"]: route for route in routes}
        assert all(required_keys <= set(route) for route in routes)
        assert by_next["close"]["conditional"] is False
        assert by_next["close"]["allowed"] is True
        assert by_next["close"]["reason"] == "unconditional edge"
        for denied in ("a", "b"):
            assert by_next[denied]["allowed"] is False
            assert by_next[denied]["conditional"] is True
    finally:
        fixture.unlink()
        control.route_requests.clear()
        collector.clear()
    assert not fixture.exists()
    assert control.route_requests == []
    assert collector.events == []


async def test_dag_execution_006_failed_step_fails_workflow(tmp_path):
    fixture = write_fixture(tmp_path, "step-failure.json", step_failure_psop())
    control = ScriptedSelfControlPoint({
        "dispatch": TaskResult.failed("biz.policy_rejected", "rejected by policy"),
        "aggregate": TaskResult.succeeded(["aggregated"]),
    })
    collector = EventCollector()
    try:
        workflow = Workflow.from_dict(load_fixture(fixture))
        executor = WorkflowExecutor(
            workflow=workflow, control_point=control,
            engine_client=StubWorkflowEngineClient(), event_callback=collector,
        )
        result = await executor.run()

        types = collector.types()
        assert result.success is False
        assert result.error == "Step execution failed"
        by_task = {(h["step"], h["agent"]): h for h in result.history}
        dispatch_entry = by_task[("dispatch", "localHost")]
        assert dispatch_entry["status"] == "failed"
        assert dispatch_entry["error"] == "rejected by policy"
        assert dispatch_entry["error_code"] == "biz.policy_rejected"
        assert by_task[("start", "agentStart")]["status"] == "success"

        step_errors = collector.of_type("error")
        assert len(step_errors) == 1
        assert step_errors[0]["step"] == "dispatch"
        assert step_errors[0]["error_code"] == "workflow.step_failed"
        assert types.index("error") < types.index("workflow_complete")
        completes = collector.of_type("workflow_complete")
        assert len(completes) == 1 and completes[0]["success"] is False
        assert set(result.step_outputs) == {"start", "dispatch"}
        assert [r.step_name for r in control.self_requests] == ["dispatch"]
    finally:
        fixture.unlink()
        collector.clear()
    assert not fixture.exists()
    assert collector.events == []


async def test_dag_execution_007_any_success_partial_failure(tmp_path):
    fixture = write_fixture(tmp_path, "any-success.json", any_success_psop())
    psop = load_fixture(fixture)
    stub = OrderedFanStub(fail_agent="agentA", gated_agent="agentB")
    control = RecordingControlPoint()
    finished: list = []

    async def on_finish(result, events):
        finished.append((result, events))

    try:
        async for event in execute_psop(
            psop,
            [make_card("agentA", "http://127.0.0.1:9/a"), make_card("agentB", "http://127.0.0.1:9/b")],
            control, engine_client=stub, on_finish=on_finish,
        ):
            # release agentB only after agentA's failure is recorded
            if event["type"] == "task_response" and event["data"].get("status") == "failed":
                stub.gate.set()

        assert len(finished) == 1
        result, snapshot = finished[0]
        assert result.success is True
        assert result.error is None
        completes = [e for e in snapshot if e["type"] == "workflow_complete"]
        assert len(completes) == 1 and completes[0]["data"]["success"] is True
        assert all(e["data"].get("error_code") != "workflow.step_failed" for e in snapshot)
        agent_a = [
            e for e in snapshot
            if e["type"] == "task_response" and e["data"]["agent"] == "agentA"
        ]
        assert len(agent_a) == 1 and agent_a[0]["data"]["status"] == "failed"

        assert [(h["step"], h["agent"], h["status"]) for h in result.history] == [
            ("fan", "agentA", "failed"),
            ("fan", "agentB", "success"),
            ("report", "localHost", "success"),
        ]
        fan_failed = result.history[0]
        assert fan_failed["error"] == "remote agent failed"
        assert fan_failed["error_code"] == "a2a.task_failed"
        fan_ok = result.history[1]
        assert fan_ok["error"] == "" and fan_ok["error_code"] == ""
        assert set(result.step_outputs["fan"]) == {"fast fail", "slow ok"}
        assert len(result.step_outputs["report"]) == 1
        assert [r.step_name for r in control.self_requests] == ["report"]
    finally:
        stub.gate.set()
        fixture.unlink()
        finished.clear()
    assert not fixture.exists()
    assert finished == []


async def test_dag_execution_008_close_stream_mid_dispatch(tmp_path):
    fixture = write_fixture(tmp_path, "linear-remote.json", linear_remote_psop())
    psop = load_fixture(fixture)
    stub = BlockingDispatchStub()
    control = RecordingControlPoint()
    finished: list = []
    yielded: list = []

    async def on_finish(result, events):
        finished.append((result, events))

    try:
        stream = execute_psop(
            psop, [make_card("agentA", "http://127.0.0.1:9/a")], control,
            engine_client=stub, on_finish=on_finish,
        )
        for _ in range(3):
            yielded.append(await stream.__anext__())
        assert [e["type"] for e in yielded] == ["start", "step_start", "task_request"]
        assert yielded[2]["data"]["step"] == "step1"
        step1_task_id = yielded[2]["data"]["task_id"]
        assert stub.dispatched == [("step1", "agentA", step1_task_id)]

        await stream.aclose()

        assert len(finished) == 1
        result, snapshot = finished[0]
        assert result.success is False
        assert result.error == "Workflow cancelled (client disconnected)"
        assert [e["type"] for e in snapshot] == [
            "start", "step_start", "task_request",
            "task_status_changed", "task_response", "error",
        ]
        status_events = [e for e in snapshot if e["type"] == "task_status_changed"]
        assert [e["data"]["status"] for e in status_events] == ["cancelled"]
        responses = [e for e in snapshot if e["type"] == "task_response"]
        assert len(responses) == 1
        assert responses[0]["data"]["status"] == "cancelled"
        assert responses[0]["data"]["error_code"] == "workflow.cancelled"
        assert snapshot[-1]["type"] == "error"
        assert snapshot[-1]["data"]["error"] == "Workflow cancelled (client disconnected)"
        assert result.history == []
        assert result.step_outputs == {}
        assert all(e["type"] != "complete" for e in snapshot)
        # step2/agentB were never dispatched and the binding was released
        assert stub.dispatched == [("step1", "agentA", step1_task_id)]
        fresh_id = str(uuid.uuid4())
        stub.begin_execution(fresh_id, control, EventCollector())
        stub.end_execution(fresh_id)
    finally:
        stub.gate.set()
        fixture.unlink()
        yielded.clear()
        finished.clear()
    assert not fixture.exists()
    assert finished == [] and yielded == []


async def test_dag_execution_009_cancel_losing_subtask_after_success(tmp_path):
    fixture = write_fixture(tmp_path, "cancel-losing.json", cancel_after_success_psop())
    psop = load_fixture(fixture)
    stub = GatedSlowStub(immediate_agent="agentA", gated_agent="agentB")
    control = RecordingControlPoint()
    reporter = ReporterDouble()
    finished: list = []

    async def on_finish(result, events):
        finished.append(result)

    try:
        events = []
        async for event in execute_psop(
            psop,
            [make_card("agentA", "http://127.0.0.1:9/a"), make_card("agentB", "http://127.0.0.1:9/b")],
            control, engine_client=stub, on_finish=on_finish, reporter=reporter,
        ):
            events.append(event)

        assert len(finished) == 1
        result = finished[0]
        assert result.success is True
        assert result.error is None
        completes = [e for e in events if e["type"] == "workflow_complete"]
        assert len(completes) == 1 and completes[0]["data"]["success"] is True

        slow_requests = [
            e for e in events
            if e["type"] == "task_request" and e["data"]["task"] == "slow pending"
        ]
        assert len(slow_requests) == 1
        slow_task_id = slow_requests[0]["data"]["task_id"]
        slow_status = [
            e for e in events
            if e["type"] == "task_status_changed" and e["data"]["task_id"] == slow_task_id
        ]
        assert [e["data"]["status"] for e in slow_status] == ["cancelled"]
        slow_responses = [
            e for e in events
            if e["type"] == "task_response" and e["data"]["task_id"] == slow_task_id
        ]
        assert len(slow_responses) == 1
        assert slow_responses[0]["data"]["status"] == "cancelled"
        assert slow_responses[0]["data"]["error_code"] == "workflow.cancelled"

        assert all(h["task"] != "slow pending" for h in result.history)
        assert set(result.step_outputs["fan"]) == {"fast ok"}
        sibling = [h for h in result.history if h["task"] == "fast ok"]
        assert len(sibling) == 1 and sibling[0]["status"] == "success"

        reported = reporter.drain()
        task_finished = [
            e for e in reported if e["type"] == "dev.openan.workflow.task.finished.v1"
        ]
        cancelled = [e for e in task_finished if e["data"]["outcome"] == "cancelled"]
        assert len(cancelled) == 1
        assert cancelled[0]["data"]["task_ref"] == "s0/t1"
        assert cancelled[0]["data"]["step_ref"] == "s0"
    finally:
        stub.gate.set()
        reporter.drain()
        reporter.close()
        fixture.unlink()
        finished.clear()
        events = []
    assert not fixture.exists()
    assert finished == [] and events == []
