"""Test doubles around the control surface: event collectors and control points."""

from __future__ import annotations

from typing import Any, Callable, Optional

from workflow_engine import (
    ControlPoint,
    EventCallback,
    MessageContent,
    RouteDecision,
    TaskResult,
)


class EventCollector(EventCallback):
    """Records every (event_type, data) pair the executor or runner emits."""

    def __init__(self, on_event_hook: Optional[Callable[[str, dict], None]] = None):
        self.events: list[tuple[str, dict]] = []
        self._hook = on_event_hook

    def on_event(self, event_type: str, data: dict) -> None:
        self.events.append((event_type, data))
        if self._hook is not None:
            self._hook(event_type, data)

    def of_type(self, event_type: str) -> list[dict]:
        return [data for kind, data in self.events if kind == event_type]

    def types(self) -> list[str]:
        return [kind for kind, _ in self.events]

    def clear(self) -> None:
        self.events.clear()


class RecordingControlPoint(ControlPoint):
    """Serves every request and records what it saw, per callback kind."""

    def __init__(self):
        self.task_requests: list[Any] = []
        self.self_requests: list[Any] = []
        self.route_requests: list[Any] = []

    @property
    def order(self) -> list[str]:
        return [request.step_name for request in self.task_requests]

    async def on_task(self, request) -> MessageContent:
        self.task_requests.append(request)
        return MessageContent.text(f"content for {request.step_name}")

    async def on_self_task(self, request) -> TaskResult:
        self.self_requests.append(request)
        return TaskResult.succeeded([f"self-done {request.step_name}"])

    async def on_route(self, request) -> RouteDecision:
        self.route_requests.append(request)
        return RouteDecision.allow("recorded route")


class ScriptedSelfControlPoint(RecordingControlPoint):
    """Serves SelfLoop steps from a per-step script of TaskResults (dag-execution-006)."""

    def __init__(self, script: dict[str, "list[TaskResult] | TaskResult"]):
        super().__init__()
        self._script = script
        self._served: dict[str, int] = {}

    async def on_self_task(self, request) -> TaskResult:
        self.self_requests.append(request)
        step = request.step_name
        served = self._served.get(step, 0)
        self._served[step] = served + 1
        result = self._script.get(step)
        if isinstance(result, list):
            return result[min(served, len(result) - 1)]
        return result or TaskResult.succeeded([f"self-done {step}"])


class DenyingRouteControlPoint(RecordingControlPoint):
    """Denies every conditional edge and records each RouteRequest (dag-execution-005)."""

    def __init__(self, reason: str = "not allowed"):
        super().__init__()
        self._reason = reason

    async def on_route(self, request) -> RouteDecision:
        self.route_requests.append(request)
        return RouteDecision.deny(self._reason)


class InputCapturingControlPoint(RecordingControlPoint):
    """Records every TaskRequest's workflow_input (dag-execution-003)."""

    def __init__(self):
        super().__init__()
        self.captured_inputs: list[tuple[str, Any]] = []

    async def on_task(self, request) -> MessageContent:
        self.task_requests.append(request)
        self.captured_inputs.append((request.step_name, request.workflow_input))
        return MessageContent.text(f"content for {request.step_name}")


class RaisingControlPoint(RecordingControlPoint):
    """Raises a fixed exception from on_self_task (result-callback-003, state-sync-003)."""

    def __init__(self, error: BaseException | Callable[[], BaseException]):
        super().__init__()
        self._error = error

    async def on_self_task(self, request) -> TaskResult:
        self.self_requests.append(request)
        error = self._error
        raise error() if callable(error) else error
