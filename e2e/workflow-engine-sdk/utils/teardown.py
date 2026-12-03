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
    if closable is None:
        return
    try:
        asyncio.run(closable.close())
    except Exception:
        pass
