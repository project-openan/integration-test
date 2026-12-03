from __future__ import annotations

import importlib.metadata
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent

# Test modules import a top-level `utils` package; put this package's root on
# sys.path and refuse to run when another feature package's utils is imported.
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import utils.harness as _utils_harness  # noqa: E402

if Path(_utils_harness.__file__).resolve().parent != HERE / "utils":
    raise ImportError(
        "another feature package's `utils` is already imported; "
        "run one feature directory per pytest invocation"
    )


def _version_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split(".") if part.isdigit())


@pytest.fixture(scope="session", autouse=True)
def pinned_sdk_environment():
    """The precondition every batch A case pins: the reviewed source revision and SDK bounds.

    The batch A rows require workflow-exec-engine installed from source at revision
    7bc677ce52 (``__version__`` 0.1.2, not published on PyPI) with a2a-sdk>=1.1.2,<2 and
    a2a-t-sdk>=1.2.0,<2, so the suite must run with the SDK repository's own virtual
    environment.
    """
    import workflow_engine

    assert workflow_engine.__version__ == "0.1.2", (
        f"workflow-exec-engine {workflow_engine.__version__} is not the pinned 0.1.2 source "
        "revision; run the suite with the SDK repository's virtual environment"
    )
    for dist, lower in (("a2a-sdk", (1, 1, 2)), ("a2a-t-sdk", (1, 2, 0))):
        version = importlib.metadata.version(dist)
        assert _version_tuple(version) >= lower and int(version.split(".")[0]) < 2, (
            f"{dist} {version} is outside the required >= {lower}, <2 range"
        )
