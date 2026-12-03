"""The center-side host rule, mirrored from orchestration-center, plus host selection.

``workflow_host_name`` mirrors ``PSOP.workflow_host_name`` in
``orchestration-center/orchestrate/core/model/psop.py`` (an explicit
``workflow_host`` wins; SelfLoop agents are the legacy declaration; a mismatch
is a data problem the center logs, not a failure). task-dispatch-009 compares
it with the SDK's ``Workflow.declared_host()`` so both sides of a dispatch
agree on the same name.

``select_for_host`` is the host-side walk the case specifies: read the ranked
candidates in order, skip (with a record) every definition declared for another
host, select the first that serves this host, and fail listing every candidate
and its declared host when none does. It is deliberately stricter than the
example's no-host fallback: this case enforces the declaration.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional


def workflow_host_name(definition: dict) -> Optional[str]:
    names: list[str] = []
    for step in definition.get("steps", []):
        step_type = step.get("type") or step.get("step_type")
        if step_type != "SelfLoop":
            continue
        for task in step.get("subtasks", []):
            agent = (task.get("agent") or "").strip()
            if agent and agent not in names:
                names.append(agent)
    declared = (definition.get("workflow_host") or "").strip()
    if declared:
        return declared
    return names[0] if names else None


@dataclass(frozen=True)
class PsopSkipped:
    """One PSOP_SKIPPED record: a candidate this host refused to execute."""

    psop_id: str
    declared_host: Optional[str]


class HostSelectionError(RuntimeError):
    """No retrieved workflow is executed by this host."""


async def select_for_host(candidates, load: Callable, served_host: str, raw_definitions: dict | None = None):
    """Return (workflow, skipped_records) for the first candidate serving ``served_host``.

    ``candidates`` are WorkflowSearchResult objects in rank order; ``load`` maps a
    workflow id to the loaded Workflow. ``raw_definitions`` (id -> dict) backs the
    skip record when a definition names more than one host and ``declared_host()``
    raises: such a candidate cannot serve any single host.
    """
    raw_definitions = raw_definitions or {}
    skipped: list[PsopSkipped] = []
    for result in candidates:
        try:
            workflow = await load(result.workflow_id)
            declared = workflow.declared_host()
        except ValueError:
            # A definition naming more than one host cannot serve any single host;
            # record it under the host its explicit declaration names.
            workflow = None
            declared = workflow_host_name(_raw_definitions.get(result.workflow_id, {}))
        if declared == served_host:
            return workflow, skipped
        skipped.append(PsopSkipped(result.workflow_id, declared))
    listing = "; ".join(
        f"{record.psop_id} is declared for {record.declared_host!r}" for record in skipped
    )
    raise HostSelectionError(
        "no retrieved workflow is executed by this host: " + listing
    )
