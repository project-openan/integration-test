"""Source CSV: docs/plans/26-winter/testcases-workflow-engine-sdk.csv

PSOP fixture builders. Every case builds its own workflow through the same
shape ``load_psop`` returns, so each case owns a file on disk (written by
``write_psop``) that the cleanup step deletes.
"""
from __future__ import annotations

import json
from pathlib import Path

RAN_AGENT = "mockagent_an-l4-ran-agent"
RAN_SKILL = "Analysis and Evaluation"
ASSURANCE_AGENT = "mockagent_an-l4-service-assurance-agent"
ASSURANCE_SKILL = "Service Assurance Root Cause Analysis"


def write_psop(case_id: str, workflow: dict, fixture_dir: Path) -> Path:
    fixture_dir.mkdir(parents=True, exist_ok=True)
    path = fixture_dir / f"{case_id.replace('.', '_')}.json"
    path.write_text(json.dumps(workflow, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _subtask(agent: str, description: str, skill: str = "") -> dict:
    subtask = {"agent": agent, "description": description}
    if skill:
        subtask["skill"] = skill
    return subtask


def _step(
    name: str,
    layer: int = 0,
    agent: str = "",
    description: str = "",
    targets: tuple[str, ...] = (),
    step_type: str | None = None,
    context_from: list[str] | None = None,
    subtasks: list[dict] | None = None,
    skill: str = "",
) -> dict:
    step: dict = {
        "name": name,
        "layer": layer,
        "subtasks": subtasks if subtasks is not None else [
            _subtask(agent, description or f"task-{name}", skill)
        ],
    }
    if targets:
        step["next"] = [{"step": target, "condition": ""} for target in targets]
    if step_type:
        step["step_type"] = step_type
    if context_from is not None:
        step["context_from"] = context_from
    return step


def _workflow(name: str, steps: list[dict]) -> dict:
    return {"name": name, "description": f"{name} fixture", "steps": steps}


def linear_three_step() -> dict:
    """dag-execution-001: a -> b -> c -> endNode, root step at layer 0."""
    return _workflow("linear_dag", [
        _step("a", 0, "agent_a", targets=("b",)),
        _step("b", 1, "agent_b", targets=("c",)),
        _step("c", 2, "agent_c", targets=("endNode",)),
    ])


def late_branch_join() -> dict:
    """dag-execution-002: a->b,c; b->d,q; c->d; d->s; s->p; q->m; p->m; m->endNode."""
    return _workflow("late_branch_join", [
        _step("a", 0, "agent_a", targets=("b", "c")),
        _step("b", 1, "agent_b", targets=("d", "q")),
        _step("c", 1, "agent_c", targets=("d",)),
        _step("d", 2, "agent_d", targets=("s",)),
        _step("s", 3, "agent_s", targets=("p",)),
        _step("q", 2, "agent_q", targets=("m",)),
        _step("p", 4, "agent_p", targets=("m",)),
        _step("m", 5, "agent_m", targets=("endNode",)),
    ])


def diamond(context_from: list[str] | None = None) -> dict:
    """dag-execution-003: source -> left, right -> merge."""
    return _workflow("diamond", [
        _step("source", 0, "agent_source", targets=("left", "right")),
        _step("left", 1, "agent_left", targets=("merge",)),
        _step("right", 1, "agent_right", targets=("merge",)),
        _step("merge", 2, "agent_merge", targets=("endNode",), context_from=context_from),
    ])


def deeper(context_from: list[str] | None = None) -> dict:
    """dag-execution-003: source -> mid -> merge2."""
    return _workflow("deeper", [
        _step("source", 0, "agent_source", targets=("mid",)),
        _step("mid", 1, "agent_mid", targets=("merge2",)),
        _step("merge2", 2, "agent_merge2", targets=("endNode",), context_from=context_from),
    ])


def conditional_fanout() -> dict:
    """dag-execution-005: source -> close (unconditional), a (eligible), b (healthy)."""
    return _workflow("conditional_fanout", [
        _step("source", 0, "agent_source", subtasks=[_subtask("agent_source", "source task")]),
        _step("a", 1, "agent_a"),
        _step("b", 1, "agent_b"),
        _step("close", 1, "agent_close"),
    ])


def _with_conditions(workflow: dict) -> dict:
    source = workflow["steps"][0]
    source["next"] = [
        {"step": "close", "condition": ""},
        {"step": "a", "condition": "eligible"},
        {"step": "b", "condition": "healthy"},
    ]
    return workflow


def conditional_fanout_with_conditions() -> dict:
    return _with_conditions(conditional_fanout())


def failing_self_loop_chain() -> dict:
    """dag-execution-006: start (AllSuccess) -> dispatch (SelfLoop) -> aggregate (SelfLoop)."""
    return _workflow("failing_step", [
        _step("start", 0, "agent_start", targets=("dispatch",)),
        _step("dispatch", 1, "host", step_type="SelfLoop", targets=("aggregate",)),
        _step("aggregate", 2, "host", step_type="SelfLoop"),
    ])


def any_success_fan() -> dict:
    """dag-execution-007: fan (AnySuccess) -> report (SelfLoop)."""
    return _workflow("any_success", [
        _step("fan", 0, subtasks=[
            _subtask("agentA", "fast fail"),
            _subtask("agentB", "slow ok"),
        ], step_type="AnySuccess", targets=("report",)),
        _step("report", 1, "local", step_type="SelfLoop"),
    ])


def two_remote() -> dict:
    """dag-execution-008: step1 (agentA) -> step2 (agentB), both AllSuccess."""
    return _workflow("cancel_mid_dispatch", [
        _step("step1", 0, "agentA", targets=("step2",)),
        _step("step2", 1, "agentB"),
    ])


def diagnose_aggregate() -> dict:
    """state-sync-001 / result-callback-001: remote diagnose -> SelfLoop aggregate."""
    return _workflow("diagnose_aggregate", [
        _step("diagnose", 0, RAN_AGENT, "diagnose network load", skill=RAN_SKILL, targets=("aggregate",)),
        _step("aggregate", 1, "host", step_type="SelfLoop"),
    ])


def diagnose_two_skills() -> dict:
    """task-dispatch-002: one step, two subtasks with distinct agent and skill."""
    return _workflow("route_by_agent_skill", [
        _step("diagnose", 0, subtasks=[
            _subtask(RAN_AGENT, "shared diagnosis", RAN_SKILL),
            _subtask(ASSURANCE_AGENT, "shared diagnosis", ASSURANCE_SKILL),
        ], targets=("aggregate",)),
        _step("aggregate", 1, "host", step_type="SelfLoop"),
    ])


def diagnose_report() -> dict:
    """task-dispatch-005/006/008, result-callback-002/004/005."""
    return _workflow("diagnose_report", [
        _step("diagnose", 0, RAN_AGENT, "diagnose network load", skill=RAN_SKILL, targets=("report",)),
        _step("report", 1, "host", step_type="SelfLoop"),
    ])


def ran_only() -> dict:
    """task-dispatch-001/004: a single remote step, then the terminal route."""
    return _workflow("single_dispatch", [
        _step("diagnose", 0, RAN_AGENT, "diagnose network load", skill=RAN_SKILL),
    ])


def collect_consume() -> dict:
    """result-callback-002: collect (two agents) -> consume (local)."""
    return _workflow("collect_consume", [
        _step("collect", 0, subtasks=[
            _subtask(RAN_AGENT, "collect from ran", RAN_SKILL),
            _subtask(ASSURANCE_AGENT, "collect from assurance", ASSURANCE_SKILL),
        ], targets=("consume",)),
        _step("consume", 1, "host", step_type="SelfLoop"),
    ])


def two_agent_single_step() -> dict:
    """task-dispatch-003: one step holding one subtask per agent, no follow-up step."""
    return _workflow("single_step_pair", [
        _step("collect", 0, subtasks=[
            _subtask(RAN_AGENT, "collect from ran", RAN_SKILL),
            _subtask(ASSURANCE_AGENT, "collect from assurance", ASSURANCE_SKILL),
        ]),
    ])


def self_loop_chain() -> dict:
    """state-sync-003: three SelfLoop steps, deterministic without network."""
    return _workflow("persist_chain", [
        _step("a", 0, "host", step_type="SelfLoop", targets=("b",)),
        _step("b", 1, "host", step_type="SelfLoop", targets=("c",)),
        _step("c", 2, "host", step_type="SelfLoop"),
    ])


def self_loop_single() -> dict:
    """state-sync-003 failing variant / result-callback-003: one SelfLoop step."""
    return _workflow("persist_single", [
        _step("only", 0, "host", step_type="SelfLoop"),
    ])


def duplicate_steps() -> dict:
    """dag-execution-004: two steps named 'dup'."""
    return _workflow("dup", [
        _step("dup", 0, "agent_dup", targets=("endNode",)),
        _step("dup", 1, "agent_dup"),
    ])


def unknown_edge_target() -> dict:
    """dag-execution-004: edge to undeclared step 'z'."""
    return _workflow("unknown_edge", [
        _step("a", 0, "agent_a", targets=("z",)),
    ])


def self_cycle() -> dict:
    """dag-execution-004: a -> a."""
    return _workflow("self_cycle", [
        _step("a", 0, "agent_a", targets=("a",)),
    ])


def reserved_terminal_step() -> dict:
    """dag-execution-004: a step named endNode."""
    return _workflow("reserved_terminal", [
        _step("endNode", 0, "agent_end"),
    ])


def mixed_context_from() -> dict:
    """dag-execution-004: context_from combines '*' with a named source."""
    return _workflow("mixed_context", [
        _step("source", 0, "agent_source", targets=("merge",)),
        _step("merge", 1, "agent_merge", context_from=["*", "source"]),
    ])


def blank_agent_subtask() -> dict:
    """dag-execution-004: subtask with a blank agent."""
    return _workflow("blank_agent", [
        _step("a", 0, subtasks=[_subtask("", "orphaned task")]),
    ])
