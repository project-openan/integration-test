"""Source CSV: docs/plans/26-winter/testcases-workflow-engine-sdk.csv

ControlPoint / EventCallback variants used by the cases. The business callback
boundary is the only place flow decisions live, so every recording behaviour the
cases need is expressed as a subclass of the SDK's own contracts.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar

from a2a.types import Part
from workflow_engine.control.control_points import ControlPoint, EventCallback
from workflow_engine.core.models import (
    MessageContent,
    RouteDecision,
    RouteRequest,
    TaskRequest,
    TaskResult,
)

from utils.psop import ASSURANCE_AGENT, RAN_AGENT

TASK_T_URI = "https://projects.tmforum.org/a2aproject/telecommunication/extensions/Task-T/v1"


class RecordingControlPoint(ControlPoint):
    """Records on_task arrival order and every request it receives.

    ``self_results`` maps step_name to a TaskResult (or an exception instance
    to raise) for SelfLoop steps; steps without an entry succeed locally.
    """

    def __init__(self, self_results: dict[str, TaskResult | BaseException] | None = None):
        self.order: list[str] = []
        self.task_requests: list[TaskRequest] = []
        self.self_calls: list[str] = []
        self.route_requests: list[RouteRequest] = []
        self._self_results = dict(self_results or {})

    async def on_task(self, request: TaskRequest) -> MessageContent:
        self.order.append(request.step_name)
        self.task_requests.append(request)
        return MessageContent.text(request.instruction)

    async def on_self_task(self, request: TaskRequest) -> TaskResult:
        self.self_calls.append(request.step_name)
        self.task_requests.append(request)
        outcome = self._self_results.get(request.step_name)
        if isinstance(outcome, BaseException):
            raise outcome
        if isinstance(outcome, TaskResult):
            return outcome
        return TaskResult.succeeded((f"local:{request.step_name}",))

    async def on_route(self, request: RouteRequest) -> RouteDecision:
        self.route_requests.append(request)
        return RouteDecision.allow(request.condition)


class DenyingRouteControlPoint(RecordingControlPoint):
    """dag-execution-005: denies every conditional edge, records each request."""

    async def on_route(self, request: RouteRequest) -> RouteDecision:
        self.route_requests.append(request)
        return RouteDecision.deny("denied by the case")


class TaskTControlPoint(RecordingControlPoint):
    """Dispatch cases: deterministic Task-T payload, never the LLM path.

    The mockagent instances reject a Task-T request whose metadata lacks
    ``templateUri`` plus the prompt keyed under the template protocol's
    extension URI, so the payload carries both; the template per agent comes
    from the instance's own stub-variant bindings.
    """

    TEMPLATE_BY_AGENT: ClassVar[dict[str, str]] = {
        RAN_AGENT: "Task-T/network-layer/ran-energy-saving/v1",
        ASSURANCE_AGENT: "Task-T/network-layer/private-line-complaint/v1",
    }
    DEFAULT_TEMPLATE = "Task-T/network-layer/private-line-complaint/v1"

    def __init__(self, self_results=None, *, activate_task_t: bool = True):
        super().__init__(self_results)
        self._activate_task_t = activate_task_t

    async def on_task(self, request: TaskRequest) -> MessageContent:
        self.order.append(request.step_name)
        self.task_requests.append(request)
        content = MessageContent.text(request.instruction)
        if self._activate_task_t:
            template = self.TEMPLATE_BY_AGENT.get(request.agent_name, self.DEFAULT_TEMPLATE)
            content = MessageContent(
                parts=(Part(text=request.instruction),),
                metadata={"templateUri": template, TASK_T_URI: request.instruction},
                extensions=frozenset({TASK_T_URI}),
            )
        return content


class EventCollector(EventCallback):
    """Appends every (type, data) pair in arrival order; optional JSONL log.

    ``trigger`` returns an asyncio.Event that is set the first time a matching
    event arrives, so a stub can gate on "the failure was recorded" without
    polling.
    """

    def __init__(self, log_path: Path | None = None):
        self.events: list[dict] = []
        self._log_path = log_path
        self._triggers: list[tuple[Callable[[dict], bool], asyncio.Event]] = []

    def on_event(self, event_type: str, data: dict[str, Any]):
        record = {"type": event_type, "data": data}
        self.events.append(record)
        for predicate, event in self._triggers:
            if predicate(record):
                event.set()
        if self._log_path is not None:
            with self._log_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    @property
    def types(self) -> list[str]:
        return [record["type"] for record in self.events]

    def by_type(self, event_type: str) -> list[dict]:
        return [record["data"] for record in self.events if record["type"] == event_type]

    def first(self, event_type: str) -> dict:
        matches = self.by_type(event_type)
        if not matches:
            raise AssertionError(f"no {event_type} event was recorded")
        return matches[0]

    def trigger(self, predicate: Callable[[dict], bool]) -> asyncio.Event:
        event = asyncio.Event()
        self._triggers.append((predicate, event))
        return event

    def clear(self) -> None:
        self.events.clear()
