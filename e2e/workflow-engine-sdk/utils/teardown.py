"""Source CSV: docs/plans/26-winter/testcases-workflow-engine-sdk.csv

Sync helpers for the CleanupPlan fixture (it cannot await) and fixture-file
deletion shared by every test module.
"""
from __future__ import annotations

import asyncio
from pathlib import Path


def delete_path(path: Path) -> None:
    path.unlink(missing_ok=True)


def close_sync(closable) -> None:
    """Close a transport/reporter synchronously; failures propagate into the
    CleanupPlan's dirty report instead of masking resource leaks."""
    if closable is None:
        return
    asyncio.run(closable.close())
