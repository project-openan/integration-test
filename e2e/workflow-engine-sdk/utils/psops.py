"""PSOP fixture builders for the workflow-engine-sdk e2e suite.

Every case owns its PSOP as data (test plan §10, risk 6): nothing depends on the
mockagent ``scenarios/`` or ``workflows/`` runtime directories. Builders return
plain JSON-shaped dicts so a case can write one to disk, load it back with
``Workflow.from_dict`` and delete it in cleanup.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# A revision that satisfies the reporter's 64-hex precondition, and a reporting
# identity that satisfies CenterExecutionReporting.for_psop.
E2E_REVISION = "7bc677ce52" + "0" * 54
E2E_SOURCE = "urn:openan:host:identity-" + "1a2b3c4d" * 8


def _task(agent: str, description: str, skill: str = "e2e-skill") -> dict:
    return {"agent": agent, "skill": skill, "description": description}


def _edge(target: str, condition: str = "") -> dict:
    return {"step": target, "condition": condition}


def _step(
    name: str,
    subtasks: list[dict],
    next_steps: list[Any] | None = None,
    **extra: Any,
) -> dict:
    edges = [
        entry if isinstance(entry, dict) else _edge(entry)
        for entry in next_steps or []
    ]
    step: dict[str, Any] = {"name": name, "subtasks": list(subtasks), "next": edges}
    step.update(extra)
    return step


def write_fixture(directory: Path, filename: str, payload: Any) -> Path:
    path = Path(directory) / filename
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_fixture(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


# --------------------------------------------------------------------------
# dag-execution fixtures
# --------------------------------------------------------------------------

def linear_psop() -> dict:
    """a -> b -> c -> endNode, the root step at layer 0 (dag-execution-001)."""
    return {
        "id": "e2e-linear",
        "name": "e2e linear dependency order",
        "steps": [
            _step("a", [_task("agentA", "do a")], ["b"], layer=0),
            _step("b", [_task("agentB", "do b")], ["c"]),
            _step("c", [_task("agentC", "do c")], ["endNode"]),
        ],
    }


def merge_psop() -> dict:
    """a->b,c; b->d,q; c->d; d->s; s->p; q->m; p->m; m->endNode (dag-execution-002)."""
    return {
        "id": "e2e-merge",
        "name": "e2e merge waits for every ancestor",
        "steps": [
            _step("a", [_task("agentA", "do a")], ["b", "c"]),
            _step("b", [_task("agentB", "do b")], ["d", "q"]),
            _step("c", [_task("agentC", "do c")], ["d"]),
            _step("d", [_task("agentD", "do d")], ["s"]),
            _step("q", [_task("agentQ", "do q")], ["m"]),
            _step("s", [_task("agentS", "do s")], ["p"]),
            _step("p", [_task("agentP", "do p")], ["m"]),
            _step("m", [_task("agentM", "merge p and q")], ["endNode"]),
        ],
    }


def diamond_psop(merge_context_from: list[str] | None) -> dict:
    """source->left,right; left->merge; right->merge (dag-execution-003)."""
    merge = _step(
        "merge",
        [_task("agentMerge", "merge the branches")],
        ["endNode"],
    )
    if merge_context_from is not None:
        merge["context_from"] = merge_context_from
    return {
        "id": f"e2e-diamond-{merge_context_from}",
        "name": "e2e diamond context window",
        "steps": [
            _step("source", [_task("agentSource", "produce source facts")], ["left", "right"]),
            _step("left", [_task("agentLeft", "branch left")], ["merge"]),
            _step("right", [_task("agentRight", "branch right")], ["merge"]),
            merge,
        ],
    }


def chain_psop() -> dict:
    """source->mid->merge2 with merge2 context_from=["source"] (dag-execution-003)."""
    return {
        "id": "e2e-chain",
        "name": "e2e chain context window",
        "steps": [
            _step("source", [_task("agentSource", "produce source facts")], ["mid"]),
            _step("mid", [_task("agentMid", "enrich in the middle")], ["merge2"]),
            _step(
                "merge2",
                [_task("agentMerge", "collect the source facts")],
                ["endNode"],
                context_from=["source"],
            ),
        ],
    }


def invalid_psops() -> dict[str, dict]:
    """The six malformed fixtures of dag-execution-004, keyed by the fragment they carry."""
    return {
        "duplicate": {
            "id": "e2e-invalid-dup",
            "steps": [
                _step("dup", [_task("agentA", "x")], ["endNode"]),
                _step("dup", [_task("agentA", "x")], ["endNode"]),
            ],
        },
        "unknown-target": {
            "id": "e2e-invalid-unknown",
            "steps": [_step("a", [_task("agentA", "x")], ["z"])],
        },
        "self-cycle": {
            "id": "e2e-invalid-cycle",
            "steps": [_step("a", [_task("agentA", "x")], ["a"])],
        },
        "reserved-name": {
            "id": "e2e-invalid-endnode",
            "steps": [_step("endNode", [_task("agentA", "x")])],
        },
        "star-combined": {
            "id": "e2e-invalid-star",
            "steps": [
                _step("source", [_task("agentSource", "x")], ["b"]),
                _step("b", [_task("agentB", "x")], ["endNode"], context_from=["*", "source"]),
            ],
        },
        "blank-agent": {
            "id": "e2e-invalid-blank",
            "steps": [_step("a", [_task("", "x")], ["endNode"])],
        },
    }


def conditional_branch_psop() -> dict:
    """source->close (unconditional, terminal), ->a ("eligible"), ->b ("healthy").

    "close" has no outgoing edge so the run emits exactly the three
    route_decision events of "source" the case counts.
    """
    return {
        "id": "e2e-conditional",
        "name": "e2e conditional branch denial",
        "steps": [
            _step(
                "source",
                [_task("agentSource", "produce source facts")],
                [_edge("close"), _edge("a", "eligible"), _edge("b", "healthy")],
                step_type="AllSuccess",
            ),
            _step("close", [_task("agentClose", "close the branch")], step_type="AllSuccess"),
            _step("a", [_task("agentA", "run when eligible")], ["endNode"], step_type="AllSuccess"),
            _step("b", [_task("agentB", "run when healthy")], ["endNode"], step_type="AllSuccess"),
        ],
    }


def step_failure_psop() -> dict:
    """start (AllSuccess, remote) -> dispatch (SelfLoop) -> aggregate (SelfLoop)."""
    return {
        "id": "e2e-step-failure",
        "name": "e2e step failure fails the workflow",
        "steps": [
            _step("start", [_task("agentStart", "start the run")], ["dispatch"], step_type="AllSuccess"),
            _step(
                "dispatch",
                [_task("localHost", "dispatch the policy decision")],
                ["aggregate"],
                step_type="SelfLoop",
            ),
            _step("aggregate", [_task("localHost", "aggregate the results")], ["endNode"], step_type="SelfLoop"),
        ],
    }


def any_success_psop() -> dict:
    """fan (AnySuccess: fast fail/slow ok) -> report (SelfLoop) — dag-execution-007."""
    return {
        "id": "e2e-any-success",
        "name": "e2e any success tolerates a failed subtask",
        "steps": [
            _step(
                "fan",
                [_task("agentA", "fast fail"), _task("agentB", "slow ok")],
                ["report"],
                step_type="AnySuccess",
            ),
            _step("report", [_task("localHost", "local report")], ["endNode"], step_type="SelfLoop"),
        ],
    }


def cancel_after_success_psop() -> dict:
    """fan (AnySuccess: fast ok/slow pending) -> report (SelfLoop) — dag-execution-009."""
    return {
        "id": "e2e-cancel-losing",
        "name": "e2e cancel the losing subtask",
        "revision": E2E_REVISION,
        "steps": [
            _step(
                "fan",
                [_task("agentA", "fast ok"), _task("agentB", "slow pending")],
                ["report"],
                step_type="AnySuccess",
            ),
            _step("report", [_task("localHost", "local report")], ["endNode"], step_type="SelfLoop"),
        ],
    }


def linear_remote_psop() -> dict:
    """step1 (AllSuccess, agentA) -> step2 (AllSuccess, agentB) — dag-execution-008."""
    return {
        "id": "e2e-linear-remote",
        "name": "e2e remote steps for stream close",
        "steps": [
            _step("step1", [_task("agentA", "first remote step")], ["step2"], step_type="AllSuccess"),
            _step("step2", [_task("agentB", "second remote step")], ["endNode"], step_type="AllSuccess"),
        ],
    }


# --------------------------------------------------------------------------
# task-dispatch / state-sync / result-callback fixtures
# --------------------------------------------------------------------------

def host_declaration_psops() -> dict[str, dict]:
    """The three host-declaration fixtures of task-dispatch-009."""
    return {
        "explicit": {
            "id": "psop-explicit-host",
            "name": "declares its host explicitly",
            "workflow_host": "Host Agent",
            "steps": [
                _step("plan", [_task("workerOne", "plan remotely")], ["act"], step_type="AllSuccess"),
                _step("act", [_task("workerTwo", "act remotely")], ["endNode"], step_type="AllSuccess"),
            ],
        },
        "legacy": {
            "id": "psop-legacy-host",
            "name": "legacy definition, SelfLoop agent names the host",
            "steps": [
                _step("local", [_task("Host Agent", "run locally")], ["endNode"], step_type="SelfLoop"),
            ],
        },
        "conflict": {
            "id": "psop-conflicting-hosts",
            "name": "names two hosts",
            "workflow_host": "Host Agent",
            "steps": [
                _step("local", [_task("Axis Host", "run locally")], ["endNode"], step_type="SelfLoop"),
            ],
        },
    }


def self_loop_psop(step_names: tuple[str, ...] = ("one", "two"), psop_id: str = "e2e-self-loop") -> dict:
    """A deterministic SelfLoop chain, optionally reporter-enabled (state-sync cases)."""
    steps = [
        _step(name, [_task("localHost", f"local {name}")], [step_names[i + 1]] if i + 1 < len(step_names) else ["endNode"], step_type="SelfLoop")
        for i, name in enumerate(step_names)
    ]
    return {
        "id": psop_id,
        "name": "e2e deterministic local run",
        "steps": steps,
        "revision": E2E_REVISION,
        "workflow_host": "Host Agent",
    }


def one_step_self_loop_psop(psop_id: str = "e2e-one-step") -> dict:
    return self_loop_psop(("only",), psop_id=psop_id)
