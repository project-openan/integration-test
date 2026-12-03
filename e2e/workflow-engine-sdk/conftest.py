"""Source CSV: docs/plans/26-winter/testcases-workflow-engine-sdk.csv (26-winter)

Covered case IDs (automated, 28):
FIT-workflow-engine-sdk-dag-execution-001..008,
FIT-workflow-engine-sdk-task-dispatch-001..006,008,
FIT-workflow-engine-sdk-state-sync-001..008,
FIT-workflow-engine-sdk-result-callback-001..005
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from utils.env import WsdkEnv

if importlib.util.find_spec("workflow_engine") is None:
    sdk_source = WsdkEnv.load().sdk_source
    if (sdk_source / "workflow_engine").is_dir():
        sys.path.insert(0, str(sdk_source))

CASE_IDS = (
    "FIT-workflow-engine-sdk-dag-execution-001",
    "FIT-workflow-engine-sdk-dag-execution-002",
    "FIT-workflow-engine-sdk-dag-execution-003",
    "FIT-workflow-engine-sdk-dag-execution-004",
    "FIT-workflow-engine-sdk-dag-execution-005",
    "FIT-workflow-engine-sdk-dag-execution-006",
    "FIT-workflow-engine-sdk-dag-execution-007",
    "FIT-workflow-engine-sdk-dag-execution-008",
    "FIT-workflow-engine-sdk-task-dispatch-001",
    "FIT-workflow-engine-sdk-task-dispatch-002",
    "FIT-workflow-engine-sdk-task-dispatch-003",
    "FIT-workflow-engine-sdk-task-dispatch-004",
    "FIT-workflow-engine-sdk-task-dispatch-005",
    "FIT-workflow-engine-sdk-task-dispatch-006",
    "FIT-workflow-engine-sdk-task-dispatch-008",
    "FIT-workflow-engine-sdk-state-sync-001",
    "FIT-workflow-engine-sdk-state-sync-002",
    "FIT-workflow-engine-sdk-state-sync-003",
    "FIT-workflow-engine-sdk-state-sync-004",
    "FIT-workflow-engine-sdk-state-sync-005",
    "FIT-workflow-engine-sdk-state-sync-006",
    "FIT-workflow-engine-sdk-state-sync-007",
    "FIT-workflow-engine-sdk-state-sync-008",
    "FIT-workflow-engine-sdk-result-callback-001",
    "FIT-workflow-engine-sdk-result-callback-002",
    "FIT-workflow-engine-sdk-result-callback-003",
    "FIT-workflow-engine-sdk-result-callback-004",
    "FIT-workflow-engine-sdk-result-callback-005",
)

MARKER_NAMES = [
    "workflow-engine-sdk",
    "26-winter",
    "with-workload-cluster",
    "docker-compose",
    "P0",
    "P1",
    "P2",
    "smoke",
    "full",
    "slow",
    "skip-temporarily",
    *CASE_IDS,
]


def pytest_configure(config):
    for name in MARKER_NAMES:
        config.addinivalue_line("markers", f"{name}: workflow-engine-sdk e2e label")


@pytest.fixture(scope="session")
def wsdk_env() -> WsdkEnv:
    env = WsdkEnv.load()
    env.fixture_dir.mkdir(parents=True, exist_ok=True)
    return env


class CleanupPlan:
    def __init__(self) -> None:
        self._steps: list[tuple[str, object, tuple, dict]] = []
        self._executed: set[int] = set()

    def add(self, label: str, step, *args, **kwargs) -> None:
        self._steps.append((label, step, args, kwargs))

    def run(self) -> list[str]:
        dirty: list[str] = []
        for index, (label, step, args, kwargs) in reversed(list(enumerate(self._steps))):
            if index in self._executed:
                continue
            self._executed.add(index)
            try:
                step(*args, **kwargs)
            except Exception as exc:
                dirty.append(f"{label}: {type(exc).__name__}: {exc}")
        return dirty


@pytest.fixture
def cleanup(request):
    plan = CleanupPlan()
    yield plan
    dirty = plan.run()
    if dirty:
        pytest.fail("teardown left dirty resources: " + "; ".join(dirty), pytrace=False)
