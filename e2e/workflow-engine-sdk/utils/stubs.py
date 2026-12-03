"""Source CSV: docs/plans/26-winter/testcases-workflow-engine-sdk.csv

StubWorkflowEngineClient subclasses used by the offline cases. Each subclass
keeps the SDK's own test double as the base so dispatch semantics stay the
documented ones, adding only the instrumentation a case needs.
"""
from __future__ import annotations

import asyncio

from workflow_engine.client.stub_engine_client import StubWorkflowEngineClient
from workflow_engine.core.models import SendMessageResult


class CountingStub(StubWorkflowEngineClient):
    """dag-execution-001/004, state-sync-002: records every dispatch call."""

    def __init__(self):
        super().__init__()
        self.dispatch_calls: list[tuple[str, str]] = []

    @property
    def active_execution(self) -> str | None:
        return self._active_execution_id

    async def dispatch(self, request, content, callbacks=None) -> SendMessageResult:
        self.dispatch_calls.append((request.step_name, request.agent_name))
        return await super().dispatch(request, content, callbacks)


class OrderedAnySuccessStub(CountingStub):
    """dag-execution-007: fails the configured agents immediately and releases
    the gated agents only after the failing agent's task_response event was
    recorded, which makes the as_completed aggregation order deterministic."""

    def __init__(self, collector, *, failing_agents: set[str], gated_agents: set[str]):
        super().__init__()
        self._collector = collector
        self._failing_agents = set(failing_agents)
        self._gated_agents = set(gated_agents)
        self._release = collector.trigger(_failed_response(failing_agents))

    async def dispatch(self, request, content, callbacks=None) -> SendMessageResult:
        self.dispatch_calls.append((request.step_name, request.agent_name))
        if request.agent_name in self._failing_agents:
            return SendMessageResult(
                failure_code="a2a.task_failed", failure_message="remote agent failed",
            )
        if request.agent_name in self._gated_agents:
            await asyncio.wait_for(self._release.wait(), timeout=5.0)
        return await super().dispatch(request, content, callbacks)


def _failed_response(agents: set[str]):
    def _predicate(record: dict) -> bool:
        data = record.get("data", {})
        return (
            record.get("type") == "task_response"
            and data.get("agent") in agents
            and data.get("status") == "failed"
        )
    return _predicate


class BlockingDispatchStub(StubWorkflowEngineClient):
    """dag-execution-008: blocks its dispatch on a barrier event so the case
    cancels while a dispatch is in flight."""

    def __init__(self):
        super().__init__()
        self.dispatch_calls: list[tuple[str, str]] = []
        self.entered = asyncio.Event()
        self.barrier = asyncio.Event()

    @property
    def active_execution(self) -> str | None:
        return self._active_execution_id

    async def dispatch(self, request, content, callbacks=None) -> SendMessageResult:
        self.dispatch_calls.append((request.step_name, request.agent_name))
        self.entered.set()
        await self.barrier.wait()
        return await self.send_message(request.agent_name, content)

    def release(self) -> None:
        self.barrier.set()
