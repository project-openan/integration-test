"""result-callback-003: a stable failure code for the caller (batch A).

One-step SelfLoop PSOPs whose control point raises; the stub client never
dispatches, so the case isolates the failure-code mapping from transport
faults. The redaction variant embeds a credential-shaped value in the raised
message and asserts it never leaks into diagnostics.
"""

from __future__ import annotations

import json

import pytest

from utils.harness import EventCollector, RaisingControlPoint
from utils.psops import one_step_self_loop_psop, write_fixture

from workflow_engine import (
    BusinessFailure,
    StubWorkflowEngineClient,
    Workflow,
    WorkflowExecutor,
)

pytestmark = pytest.mark.asyncio


async def _run_variant(tmp_path, error, name: str):
    fixture = write_fixture(tmp_path, f"{name}.json", one_step_self_loop_psop())
    control = RaisingControlPoint(error)
    collector = EventCollector()
    stub = StubWorkflowEngineClient()
    try:
        workflow = Workflow.from_dict(json.loads(fixture.read_text(encoding="utf-8")))
        executor = WorkflowExecutor(
            workflow=workflow, control_point=control,
            engine_client=stub, event_callback=collector,
        )
        result = await executor.run()
    finally:
        fixture.unlink(missing_ok=True)
    assert not fixture.exists()
    return result, collector, stub


async def test_result_callback_003_stable_failure_codes(tmp_path):
    # 1. BusinessFailure keeps its business code and message
    result, collector, stub = await _run_variant(
        tmp_path, BusinessFailure("biz.policy_rejected", "policy rejected"), "business"
    )
    assert result.success is False
    entry = result.history[0]
    assert entry["status"] == "failed"
    assert entry["error_code"] == "biz.policy_rejected"
    assert entry["error"] == "policy rejected"
    collector.clear()

    # 2. a generic exception stays actionable as an integration fault
    result, collector, stub = await _run_variant(tmp_path, ValueError("boom"), "generic")
    entry = result.history[0]
    assert entry["error_code"] == "workflow.execution_failed"
    assert entry["error"] == "boom"
    collector.clear()

    # 3. a timeout maps to the workflow timeout code with a non-empty error
    result, collector, stub = await _run_variant(tmp_path, TimeoutError(), "timeout")
    entry = result.history[0]
    assert entry["error_code"] == "workflow.timeout"
    assert entry["error"]
    collector.clear()

    # 4. the redaction variant: no credential-shaped value leaks
    result, collector, stub = await _run_variant(
        tmp_path,
        ValueError("downstream auth rejected: Bearer s3cr3t-value"),
        "redaction",
    )
    entry = result.history[0]
    assert entry["error_code"] == "workflow.execution_failed"
    assert "Bearer ***" in entry["error"]
    assert "s3cr3t-value" not in entry["error"]
    assert "s3cr3t-value" not in json.dumps(entry, default=str)
    error_events = collector.of_type("error")
    assert error_events and "s3cr3t-value" not in json.dumps(error_events, default=str)
    assert stub.sent == []
    collector.clear()
    assert collector.events == []
