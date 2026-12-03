"""Source CSV: docs/plans/26-winter/testcases-workflow-engine-sdk.csv

Covered case IDs:
FIT-workflow-engine-sdk-result-callback-001..005

result-callback-003 runs fully offline with StubWorkflowEngineClient; the
remaining cases need the mockagent reference stack and skip with a clear
reason when it is not reachable.
"""
from __future__ import annotations

import json
import os
from collections.abc import Mapping

import pytest
from workflow_engine.client.stub_engine_client import StubWorkflowEngineClient
from workflow_engine.core.models import BusinessFailure
from workflow_engine.runner import execute_psop

from utils.callbacks import RecordingControlPoint, TaskTControlPoint
from utils.env import WsdkEnv
from utils.mockagent import RAN_AGENT, RAN_SKILL, require_gateway, require_seed_cards
from utils.psop import (
    collect_consume,
    diagnose_aggregate,
    diagnose_report,
    self_loop_single,
    write_psop,
)
from utils.teardown import delete_path

pytestmark = [
    getattr(pytest.mark, "workflow-engine-sdk"),
    getattr(pytest.mark, "26-winter"),
]


def _plain(value):
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


@getattr(pytest.mark, "FIT-workflow-engine-sdk-result-callback-001")
@getattr(pytest.mark, "P0")
@getattr(pytest.mark, "smoke")
async def test_final_workflow_result_is_handed_back(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-result-callback-001: Hand the final workflow result back to the caller"""
    require_gateway(wsdk_env)
    seed = require_seed_cards(wsdk_env)
    fixture = write_psop("result-callback-001", diagnose_aggregate(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", delete_path, fixture)
    captured: list = []
    yielded: list[str] = []

    def on_finish(result, events) -> None:
        captured.append((result, list(events)))

    async for event in execute_psop(
        psop=json.loads(fixture.read_text(encoding="utf-8")),
        agent_cards=seed,
        control_point=TaskTControlPoint(),
        runtime_intent="fit fixed runtime intent",
        send_timeout_seconds=120,
        on_finish=on_finish,
    ):
        yielded.append(event["type"])

    assert len(captured) == 1 and yielded[-1] == "close"
    result, events = captured[0]

    assert result.success is True and result.error is None
    assert len(result.history) == 2
    assert set(result.step_outputs) == {"diagnose", "aggregate"}

    diagnose = next(entry for entry in result.history if entry["step"] == "diagnose")
    assert diagnose["agent"] == RAN_AGENT
    assert diagnose["task"] == "diagnose network load"
    assert diagnose["status"] == "success"
    assert diagnose["task_id"]
    assert diagnose["outputs"]
    assert diagnose["error"] == "" and diagnose["error_code"] == ""

    assert events[-1]["type"] == "complete"
    complete_data = events[-1]["data"]
    assert complete_data["step_outputs"] == _plain(result.step_outputs)
    assert len(complete_data["history"]) == len(result.history)

    fixture.unlink()
    captured.clear()
    assert captured == [] and not os.path.exists(fixture)


@getattr(pytest.mark, "FIT-workflow-engine-sdk-result-callback-002")
@getattr(pytest.mark, "P1")
@getattr(pytest.mark, "full")
async def test_upstream_results_and_outputs_reach_on_task(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-result-callback-002: Deliver upstream results and outputs to on_task"""
    require_gateway(wsdk_env)
    seed = require_seed_cards(wsdk_env)
    fixture = write_psop("result-callback-002", collect_consume(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", delete_path, fixture)
    control = TaskTControlPoint()
    captured: list = []

    async for _ in execute_psop(
        psop=json.loads(fixture.read_text(encoding="utf-8")),
        agent_cards=seed,
        control_point=control,
        runtime_intent="fit fixed runtime intent",
        send_timeout_seconds=120,
        on_finish=lambda result, events: captured.append((result, list(events))),
    ):
        pass

    assert captured[0][0].success is True
    consume = next(
        request for request in control.task_requests if request.step_name == "consume"
    )
    assert consume.workflow_input.runtime_intent == "fit fixed runtime intent"

    upstream = consume.workflow_input.upstream_results
    assert [item.step_name for item in upstream] == ["collect"]
    item_results = list(upstream[0].task_results)
    assert len(item_results) == 2
    for task_result in item_results:
        assert task_result.agent_name in (RAN_AGENT, "mockagent_an-l4-service-assurance-agent")
        assert task_result.skill in (RAN_SKILL, "Service Assurance Root Cause Analysis")
        assert task_result.task_id
        assert task_result.task_description.startswith("collect from ")
        assert task_result.status.value == "success"
        assert task_result.outputs
        assert not task_result.error and not task_result.error_code

    for task_result in item_results:
        for message in task_result.received_messages:
            for artifact in message.artifacts:
                assert artifact.artifact_id and artifact.name
            projected = task_result.outputs
            assert projected and all(value is not None for value in projected)
        if any(message.artifacts for message in task_result.received_messages):
            artifact_values = tuple(
                value
                for message in task_result.received_messages
                for value in message.outputs()
            )
            assert task_result.outputs == artifact_values

    fixture.unlink()
    control.task_requests.clear()
    captured.clear()
    assert control.task_requests == [] and captured == [] and not os.path.exists(fixture)


@getattr(pytest.mark, "FIT-workflow-engine-sdk-result-callback-003")
@getattr(pytest.mark, "P1")
@getattr(pytest.mark, "full")
async def test_stable_failure_codes_reach_the_caller(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-result-callback-003: Return a stable failure code to the caller"""
    fixture = write_psop("result-callback-003", self_loop_single(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", delete_path, fixture)
    workflow_json = fixture.read_text(encoding="utf-8")

    variants = [
        ("business", BusinessFailure("biz.policy_rejected", "policy rejected"),
         "biz.policy_rejected", "policy rejected"),
        ("generic", ValueError("boom"), "workflow.execution_failed", "boom"),
        ("timeout", TimeoutError(), "workflow.timeout", None),
        ("redaction", RuntimeError("Authorization: Bearer s3cr3t-value rejected"),
         "workflow.execution_failed", None),
    ]
    from workflow_engine.core.executor import WorkflowExecutor
    from workflow_engine.core.models import Workflow

    for label, failure, expected_code, expected_error in variants:
        control = RecordingControlPoint(self_results={"only": failure})
        executor = WorkflowExecutor(
            Workflow.from_json(workflow_json), control, StubWorkflowEngineClient(),
        )
        result = await executor.run()
        entry = result.history[0]
        assert result.success is False, label
        assert entry["status"] == "failed", label
        assert entry["error_code"] == expected_code, f"{label}: {entry}"
        assert entry["error"], label
        if expected_error:
            assert entry["error"] == expected_error, label
        assert "s3cr3t-value" not in json.dumps(result.history, default=str), label
        if label == "redaction":
            assert "Bearer ***" in entry["error"], label
            assert "s3cr3t-value" not in str(entry.get("error_details")), label

    fixture.unlink()
    assert not os.path.exists(fixture)


@getattr(pytest.mark, "FIT-workflow-engine-sdk-result-callback-004")
@getattr(pytest.mark, "P2")
@getattr(pytest.mark, "full")
async def test_sdk_events_reshaped_for_the_application_stream(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-result-callback-004: Reshape SDK events for the application stream"""
    require_gateway(wsdk_env)
    seed = require_seed_cards(wsdk_env)
    fixture = write_psop("result-callback-004", diagnose_report(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", delete_path, fixture)
    psop = json.loads(fixture.read_text(encoding="utf-8"))
    injected_sent: dict = {}

    def transform(event) -> object:
        event_type = event["type"]
        if event_type.startswith("agent_"):
            return None
        if event_type == "task_response":
            return [
                {"type": "business_response", "data": event["data"]},
                {"type": "business_audit", "data": event["data"]},
            ]
        if event_type == "step_start" and "psop_update" not in injected_sent:
            injected_sent["psop_update"] = "injected"
            return [
                event,
                {"type": "psop_update", "data": {"intent": "fit intent injection"}},
            ]
        return event

    yielded: list[dict] = []
    captured: list = []
    async for event in execute_psop(
        psop=json.loads(json.dumps(psop)),
        agent_cards=seed,
        control_point=TaskTControlPoint(),
        send_timeout_seconds=120,
        on_finish=lambda result, events: captured.append((result, list(events))),
        on_event=transform,
    ):
        yielded.append(event)

    types = [event["type"] for event in yielded]
    assert types[0] == "start" and types[-1] == "close"
    assert "agent_request" not in types and "agent_response" not in types
    snapshot_types = [event["type"] for event in captured[0][1]]
    task_responses = snapshot_types.count("task_response")
    assert types.count("business_response") == task_responses
    assert types.count("business_audit") == task_responses
    psop_updates = [event for event in yielded if event["type"] == "psop_update"]
    assert len(psop_updates) == 1
    assert psop_updates[0]["data"] == {"intent": "fit intent injection"}
    assert "agent_request" in snapshot_types and "agent_response" in snapshot_types

    def raising_transform(event) -> object:
        raise RuntimeError("transformer exploded")

    raising_yielded: list[str] = []
    raising_capture: list = []
    async for event in execute_psop(
        psop=json.loads(json.dumps(psop)),
        agent_cards=seed,
        control_point=TaskTControlPoint(),
        send_timeout_seconds=120,
        on_finish=lambda result, events: raising_capture.append((result, list(events))),
        on_event=raising_transform,
    ):
        raising_yielded.append(event["type"])
    raising_snapshot_types = [event["type"] for event in raising_capture[0][1]]
    assert raising_yielded[:-1] == raising_snapshot_types
    assert raising_yielded[-1] == "close"

    fixture.unlink()
    captured.clear()
    raising_capture.clear()
    injected_sent.clear()
    assert not os.path.exists(fixture) and captured == [] and raising_capture == []


@getattr(pytest.mark, "FIT-workflow-engine-sdk-result-callback-005")
@getattr(pytest.mark, "P1")
@getattr(pytest.mark, "full")
async def test_callback_exceptions_are_contained(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-result-callback-005: Contain exceptions raised by on_task, on_event and on_finish"""
    require_gateway(wsdk_env)
    seed = require_seed_cards(wsdk_env)
    fixture = write_psop("result-callback-005", diagnose_report(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", delete_path, fixture)
    psop = json.loads(fixture.read_text(encoding="utf-8"))

    class _ExplodingTaskControlPoint(TaskTControlPoint):
        async def on_task(self, request):
            raise RuntimeError("on_task exploded")

    expected_types = [
        "start", "step_start", "task_request", "task_status_changed",
        "task_response", "error", "workflow_complete", "error", "close",
    ]

    task_capture: list = []
    task_yielded: list[str] = []
    async for event in execute_psop(
        psop=json.loads(json.dumps(psop)),
        agent_cards=seed,
        control_point=_ExplodingTaskControlPoint(),
        send_timeout_seconds=120,
        on_finish=lambda result, events: task_capture.append((result, list(events))),
    ):
        task_yielded.append(event["type"])
    assert task_yielded == expected_types
    result, events = task_capture[0]
    diagnose = next(entry for entry in result.history if entry["step"] == "diagnose")
    assert diagnose["status"] == "failed"
    assert diagnose["error"] == "on_task exploded"
    assert diagnose["error_code"] == "workflow.execution_failed"
    step_error = events[5]["data"]
    assert step_error["step"] == "diagnose"
    assert step_error["error_code"] == "workflow.step_failed"
    assert events[7]["data"]["error"] == "Step execution failed"
    assert result.error == "Step execution failed"
    assert "report" not in result.step_outputs

    event_capture: list = []
    event_yielded: list[str] = []

    def raising_on_event(event) -> object:
        raise RuntimeError("on_event exploded")

    async for event in execute_psop(
        psop=json.loads(json.dumps(psop)),
        agent_cards=seed,
        control_point=_ExplodingTaskControlPoint(),
        send_timeout_seconds=120,
        on_finish=lambda result, events: event_capture.append((result, list(events))),
        on_event=raising_on_event,
    ):
        event_yielded.append(event["type"])
    assert event_yielded == expected_types and event_yielded[-1] == "close"

    finish_capture: list = []
    finish_yielded: list[str] = []

    def raising_on_finish(result, events) -> None:
        finish_capture.append((result, list(events)))
        raise RuntimeError("finish boom")

    async for event in execute_psop(
        psop=json.loads(json.dumps(psop)),
        agent_cards=seed,
        control_point=TaskTControlPoint(),
        send_timeout_seconds=120,
        on_finish=raising_on_finish,
    ):
        finish_yielded.append(event["type"])
    assert finish_yielded[-2:] == ["complete", "close"]
    assert len(finish_capture) == 1
    assert finish_capture[0][0].success is True

    fixture.unlink()
    task_capture.clear()
    event_capture.clear()
    finish_capture.clear()
    assert not os.path.exists(fixture)
    assert task_capture == [] and event_capture == [] and finish_capture == []
