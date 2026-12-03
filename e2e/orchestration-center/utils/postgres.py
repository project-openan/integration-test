# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
#
# SPDX-License-Identifier: Apache-2.0
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS,
#    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#    See the License for the specific language governing permissions and
#    limitations under the License.

"""A disposable PostgreSQL cluster for the storage/profile cases (stdlib only).

The batch-B storage cases need a *real* SQL database next to file mode. The
only supported lightweight source on a test host is a local PostgreSQL
installation; ``OC_POSTGRES_BIN`` (or ``psql`` on PATH) locates it, and this
module turns it into a throwaway loopback cluster:

- ``initdb`` a fresh data directory with trust auth on loopback only;
- start on a free port with ``pg_ctl`` (the postmaster outlives the pytest
  process by design, so every helper is crash-safe and idempotent);
- create one disposable database per spawned orchestration-center instance;
- query through ``psql`` for backend-evidence assertions;
- stop with ``pg_ctl stop -m fast`` and drop the data directory.

The cluster is session-scoped: one postmaster serves every case that needs
PostgreSQL, each on its own database, so ``initdb`` runs at most once per
test session. MySQL has no equivalent on a plain test host; the MySQL
profiles skip when no server is provided through ``OC_MYSQL_*``.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path

from utils.drivers import free_port

ADMIN_USER = "e2e"
DATABASE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


class PostgresError(RuntimeError):
    """The disposable cluster could not be created, queried or stopped."""


def postgres_bin_dir() -> Path | None:
    """The PostgreSQL installation to use, or None when none is provisioned.

    ``OC_POSTGRES_BIN`` wins (a full deployment provides it); a ``psql`` on
    PATH is the fallback so a standard installer works unconfigured.
    """
    import os

    configured = os.environ.get("OC_POSTGRES_BIN", "").strip()
    if configured:
        path = Path(configured)
        if (path / "initdb.exe").is_file() or (path / "initdb").is_file():
            return path
        if path.name.startswith("psql"):
            return path.parent
        return None
    found = shutil.which("psql")
    if found:
        return Path(found).parent
    return None


def _run(bin_dir: Path, args: list[str], *, timeout: float = 120.0,
         check: bool = True, sink: Path | None = None) -> subprocess.CompletedProcess:
    """Run one PostgreSQL tool.

    ``pg_ctl start`` launches a postmaster that outlives the call, so its
    output must go to a real file (``sink``): a captured pipe would be
    inherited by the daemon and ``run`` would block until the pipe closes.
    """
    command = [str(bin_dir / args[0]), *[str(a) for a in args[1:]]]
    flags = 0x08000000 if __import__("os").name == "nt" else 0
    try:
        if sink is not None:
            sink.parent.mkdir(parents=True, exist_ok=True)
            with sink.open("ab") as handle:
                proc = subprocess.run(
                    command, stdout=handle, stderr=subprocess.STDOUT,
                    timeout=timeout, creationflags=flags)
            return subprocess.CompletedProcess(
                command, proc.returncode, "",
                sink.read_text(encoding="utf-8", errors="replace")[-500:])
        proc = subprocess.run(
            command,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PostgresError(f"{args[0]} failed: {exc}") from exc
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-500:]
        raise PostgresError(f"{args[0]} exited {proc.returncode}: {detail}")
    return proc


class PostgresCluster:
    """One throwaway postmaster bound to loopback with trust authentication."""

    def __init__(self, bin_dir: Path, data_dir: Path, log_path: Path):
        self.bin_dir = bin_dir
        self.data_dir = data_dir
        self.log_path = log_path
        self.port = free_port()
        self.host = "127.0.0.1"
        self._started = False

    # ---- lifecycle ------------------------------------------------------

    def init_and_start(self) -> None:
        self.data_dir.parent.mkdir(parents=True, exist_ok=True)
        if self.data_dir.exists():
            shutil.rmtree(self.data_dir, ignore_errors=True)
        _run(self.bin_dir, [
            "initdb", "-D", str(self.data_dir), "-U", ADMIN_USER,
            "--auth=trust", "-E", "UTF8", "--locale=C",
        ], timeout=180.0)
        self.start()

    def start(self) -> None:
        """Start the postmaster on an already-initialized data directory."""
        # The postmaster inherits pg_ctl's output handles, so its stdout must
        # be a real file (never a captured pipe) or the call deadlocks.
        # Windows AF_UNIX socket paths are capped at 107 bytes and the data
        # directory lives too deep, so no socket directory is pinned there:
        # the cluster binds loopback TCP only and psql always passes -h.
        options = f"-p {self.port} -h {self.host}"
        if __import__("os").name != "nt":
            options += f' -k "{self.data_dir}"'
        _run(self.bin_dir, [
            "pg_ctl", "-D", str(self.data_dir),
            "-o", options,
            "-l", str(self.log_path), "start", "-w", "-t", "60",
        ], timeout=120.0, sink=self.log_path.parent / "pg_ctl-start.log")
        self._started = True
        self.wait_healthy()

    def wait_healthy(self, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            try:
                rows = self.sql("postgres", "SELECT 1")
                if rows == [["1"]]:
                    return
                last = f"unexpected result {rows!r}"
            except PostgresError as exc:
                last = str(exc)
            time.sleep(0.5)
        raise PostgresError(f"cluster not healthy after {timeout}s ({last})")

    def stop(self, *, keep_data: bool = False) -> list[str]:
        """Idempotent fast stop; the data directory is removed unless kept.

        ``keep_data=True`` serves the database-outage profile: the outage
        step stops the postmaster, the case reads the failure surface, and
        the restoration step starts the same cluster back up.
        """
        problems = []
        if self._started or (self.data_dir / "postmaster.pid").exists():
            proc = _run(self.bin_dir, ["pg_ctl", "-D", str(self.data_dir),
                                      "-m", "fast", "stop", "-w", "-t", "30"],
                       timeout=60.0, check=False,
                       sink=self.log_path.parent / "pg_ctl-stop.log")
            if proc.returncode != 0:
                problems.append(f"pg_ctl stop exited {proc.returncode}: "
                                f"{(proc.stderr or '').strip()[-200:]}")
                self._started = False
                return problems
        self._started = False
        if not keep_data:
            shutil.rmtree(self.data_dir, ignore_errors=True)
        return problems

    # ---- databases ------------------------------------------------------

    def create_database(self, name: str) -> str:
        if not DATABASE_NAME.fullmatch(name):
            raise PostgresError(f"invalid database name {name!r}")
        self.sql("postgres", f"CREATE DATABASE {name}")
        return name

    def drop_database(self, name: str) -> None:
        if not DATABASE_NAME.fullmatch(name):
            raise PostgresError(f"invalid database name {name!r}")
        self.sql("postgres", f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")

    # ---- queries --------------------------------------------------------

    def sql(self, database: str, statement: str, *, timeout: float = 60.0) -> list[list[str]]:
        """Run one statement; rows as lists of string cells (None kept)."""
        proc = _run(self.bin_dir, [
            "psql", "-h", self.host, "-p", str(self.port), "-U", ADMIN_USER,
            "-d", database, "-A", "-t", "-F", "\x1f", "-v", "ON_ERROR_STOP=1",
            "-c", statement,
        ], timeout=timeout, check=False)
        if proc.returncode != 0:
            raise PostgresError(f"psql failed: {(proc.stderr or '').strip()[-300:]}")
        rows = []
        for line in proc.stdout.splitlines():
            if line.strip() == "":
                continue
            rows.append([cell if cell != "" else None for cell in line.split("\x1f")])
        return rows

    def scalar(self, database: str, statement: str) -> str | None:
        rows = self.sql(database, statement)
        if not rows or not rows[0]:
            return None
        return rows[0][0]

    def table_names(self, database: str) -> list[str]:
        rows = self.sql(database,
                        "SELECT tablename FROM pg_tables "
                        "WHERE schemaname = 'public' ORDER BY tablename")
        return [row[0] for row in rows if row and row[0]]

    def json_rows(self, database: str, statement: str) -> list[dict]:
        rows = self.sql(database, statement)
        out = []
        for row in rows:
            if row and row[0]:
                try:
                    out.append(json.loads(row[0]))
                except ValueError:
                    out.append({"raw": row[0]})
        return out

    # ---- orchestration-center connection env ----------------------------

    def connection_env(self, database: str) -> dict[str, str]:
        """The POSTGRES_* block a spawned center needs for ``database``."""
        return {
            "POSTGRES_HOST": self.host,
            "POSTGRES_PORT": str(self.port),
            "POSTGRES_DATABASE": database,
            "POSTGRES_USER": ADMIN_USER,
            "POSTGRES_PASSWORD": "",
            "POSTGRES_CONNECT_TIMEOUT": "5",
        }
