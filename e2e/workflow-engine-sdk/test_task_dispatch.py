"""task-dispatch-009: resolve and enforce the host a PSOP declares (batch A).

The three fixtures are served by a stub center (stdlib HTTP, ephemeral port);
retrieval goes through the SDK's own registry helpers (``search_psop`` /
``load_psop``), and the center-side host rule is mirrored from
orchestration-center's ``PSOP.workflow_host_name`` so both sides can be
compared on the same definitions.
"""

from __future__ import annotations

import pytest

from utils.center import StubCenter
from utils.center_mirror import (
    HostSelectionError,
    PsopSkipped,
    select_for_host,
    workflow_host_name,
)
from utils.psops import host_declaration_psops, write_fixture

from workflow_engine import Workflow
from workflow_engine.registry import load_psop, search_psop

pytestmark = pytest.mark.asyncio

SERVED_HOST = "Host Agent"


async def test_task_dispatch_009_declared_host(tmp_path):
    definitions = host_declaration_psops()
    fixtures = {
        key: write_fixture(tmp_path, f"{key}.json", payload)
        for key, payload in definitions.items()
    }
    center = StubCenter(psops={payload["id"]: payload for payload in definitions.values()})
    try:
        # 1. declared_host() per fixture
        explicit = Workflow.from_dict(definitions["explicit"])
        assert explicit.declared_host() == SERVED_HOST
        legacy = Workflow.from_dict(definitions["legacy"])
        assert legacy.declared_host() == SERVED_HOST
        conflict = Workflow.from_dict(definitions["conflict"])
        with pytest.raises(ValueError) as raised:
            conflict.declared_host()
        message = str(raised.value)
        assert "Host Agent" in message and "Axis Host" in message
        assert "must identify one host" in message

        # 2. the center-side rule agrees on every fixture that loads
        for key in ("explicit", "legacy"):
            assert Workflow.from_dict(definitions[key]).declared_host() == (
                workflow_host_name(definitions[key])
            )

        # 3. intent retrieval over the center-ranked candidates, skipping
        #    the definition declared for another host
        center.search_results = [
            {"workflow_id": "psop-other", "name": "declared for another host", "score": 0.9},
            {"workflow_id": "psop-explicit-host", "name": "declared for this host", "score": 0.8},
        ]
        center.psops["psop-other"] = {
            "id": "psop-other",
            "name": "declared for another host",
            "workflow_host": "Axis Host",
            "steps": [
                {"name": "s", "subtasks": [{"agent": "worker", "description": "x"}],
                 "next": [{"step": "endNode"}], "step_type": "AllSuccess"},
            ],
        }
        results = await search_psop(center.url, "e2e intent for the host", top_n=5)
        assert [result.workflow_id for result in results] == [
            "psop-other", "psop-explicit-host",
        ]
        assert center.search_requests[-1] == {
            "intent": "e2e intent for the host", "top_n": 5,
        }

        async def load(workflow_id: str) -> Workflow:
            return await load_psop(center.url, workflow_id)

        selected, skipped = await select_for_host(
            results, load, SERVED_HOST, raw_definitions=center.psops
        )
        assert selected is not None and selected.id == "psop-explicit-host"
        assert selected.declared_host() == SERVED_HOST
        assert skipped == [PsopSkipped("psop-other", "Axis Host")]

        # 4. no candidate serves this host: the failure lists every candidate
        #    and its declared host, None where the candidate declares none
        center.search_results = [
            {"workflow_id": "psop-other", "name": "declared for another host", "score": 0.9},
            {"workflow_id": "psop-undeclared", "name": "declares no host", "score": 0.7},
        ]
        center.psops["psop-undeclared"] = {
            "id": "psop-undeclared",
            "name": "declares no host",
            "steps": [
                {"name": "s", "subtasks": [{"agent": "worker", "description": "x"}],
                 "next": [{"step": "endNode"}], "step_type": "AllSuccess"},
            ],
        }
        results = await search_psop(center.url, "e2e intent nobody serves", top_n=5)
        with pytest.raises(HostSelectionError) as raised:
            await select_for_host(results, load, SERVED_HOST, raw_definitions=center.psops)
        message = str(raised.value)
        assert "psop-other is declared for 'Axis Host'" in message
        assert "psop-undeclared is declared for None" in message
    finally:
        for fixture in fixtures.values():
            fixture.unlink(missing_ok=True)
        center.clear()
        center.stop()
    assert all(not fixture.exists() for fixture in fixtures.values())
    assert not center.psops and not center.search_results
