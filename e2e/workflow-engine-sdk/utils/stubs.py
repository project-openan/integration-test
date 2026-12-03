"""Scripted StubWorkflowEngineClient subclasses for the dag-execution cases.

The base stub records ``sent`` and answers every agent with ``OK from <agent>``.
These subclasses add dispatch accounting ((step, agent, task_id) triples) and the
gating the cancellation cases need: a dispatch that blocks on an asyncio.Event,
a deterministic fail-fast/gate-slow pair, and an immediate-success/gated-slow
pair.
"""

from __future__ import annotations

import asyncio

from workflow_engine import MessageContent, ReceivedMessage, SendMessageResult, StubWorkflowEngineClient


def _ok_result(agent_name: str) -> SendMessageResult:
    received = ReceivedMessage(message=MessageContent.text(f"OK from {agent_name}"))
    return SendMessageResult(
        text=f"OK from {agent_name}", received_messages=(received,),
    )


def _failed_result(agent_name: str) -> SendMessageResult:
    return SendMessageResult(
        text=f"FAILED from {agent_name}",
        task_state="TASK_STATE_FAILED",
        failure_code="a2a.task_failed",
        failure_message="remote agent failed",
    )


class DispatchRecordingStub(StubWorkflowEngineClient):
    """Counts dispatches as (step_name, agent_name, task_id) triples (dag-execution-004)."""

    def __init__(self):
        super().__init__()
        self.dispatched: list[tuple[str, str, str]] = []

    async def dispatch(self, request, content, callbacks=None) -> SendMessageResult:
        self.dispatched.append((request.step_name, request.agent_name, request.task_id))
        return await super().dispatch(request, content, callbacks)


class BlockingDispatchStub(DispatchRecordingStub):
    """Blocks every dispatch on an asyncio.Event (dag-execution-008)."""

    def __init__(self):
        super().__init__()
        self.gate = asyncio.Event()

    async def dispatch(self, request, content, callbacks=None) -> SendMessageResult:
        record = (request.step_name, request.agent_name, request.task_id)
        if record not in self.dispatched:
            self.dispatched.append(record)
        await self.gate.wait()
        return _ok_result(request.agent_name)


class OrderedFanStub(DispatchRecordingStub):
    """Fails one agent immediately and releases the other only after the gate (dag-007)."""

    def __init__(self, fail_agent: str, gated_agent: str):
        super().__init__()
        self._fail_agent = fail_agent
        self._gated_agent = gated_agent
        self.gate = asyncio.Event()

    async def dispatch(self, request, content, callbacks=None) -> SendMessageResult:
        record = (request.step_name, request.agent_name, request.task_id)
        if record not in self.dispatched:
            self.dispatched.append(record)
        if request.agent_name == self._fail_agent:
            return _failed_result(request.agent_name)
        if request.agent_name == self._gated_agent:
            await self.gate.wait()
        return _ok_result(request.agent_name)


class GatedSlowStub(DispatchRecordingStub):
    """Answers one agent immediately and gates the other's dispatch (dag-009)."""

    def __init__(self, immediate_agent: str, gated_agent: str):
        super().__init__()
        self._immediate_agent = immediate_agent
        self._gated_agent = gated_agent
        self.gate = asyncio.Event()

    async def dispatch(self, request, content, callbacks=None) -> SendMessageResult:
        record = (request.step_name, request.agent_name, request.task_id)
        if record not in self.dispatched:
            self.dispatched.append(record)
        if request.agent_name == self._gated_agent:
            await self.gate.wait()
        return _ok_result(request.agent_name)
