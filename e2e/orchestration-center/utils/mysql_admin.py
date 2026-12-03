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

"""Admin operations on the disposable MySQL server of the ST-MY profiles.

The pytest process stays dependency-free: every query runs through
``OC_DRIVER_PYTHON`` (the orchestration-center interpreter, where PyMySQL
is part of the dependency set) as a one-shot ``python -c`` subprocess whose
result travels as one JSON line. The admin connection deliberately targets
the server itself (no database), so the cases can create and drop their own
disposable schemas.
"""

from __future__ import annotations

import json
import subprocess

from utils.drivers import CREATE_NO_WINDOW, DriverError


def _run(python: str, code: str, *, timeout: float = 60.0):
    try:
        proc = subprocess.run(
            [python, "-c", code],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DriverError(f"mysql admin call failed: {exc}") from exc
    if proc.returncode != 0:
        raise DriverError(
            f"mysql admin call exited {proc.returncode}: "
            f"{(proc.stderr or proc.stdout or '')[-400:]}")
    return (proc.stdout or "").strip()


def _connect_literal(mysql: dict, database: str | None) -> str:
    # A single-quoted Python literal inside the driver code; the OC_MYSQL_*
    # values come from the test environment, never from untrusted input.
    return ("pymysql.connect(host={!r}, port={!r}, user={!r}, password={!r}, "
            "database={}, charset='utf8mb4', autocommit=True)"
            .format(mysql["host"], int(mysql["port"]), mysql["user"],
                    mysql["password"], repr(database)))


def sql(python: str, mysql: dict, statement: str, *,
        database: str | None = None) -> list[list]:
    """Run one admin statement; return its rows as a list of lists."""
    code = (
        "import json, pymysql\n"
        f"conn = {_connect_literal(mysql, database)}\n"
        "try:\n"
        "    with conn.cursor() as cur:\n"
        f"        cur.execute({statement!r})\n"
        "        print(json.dumps([list(row) for row in cur.fetchall()]))\n"
        "finally:\n"
        "    conn.close()\n"
    )
    out = _run(python, code)
    try:
        return json.loads(out) if out else []
    except ValueError as exc:
        raise DriverError(f"mysql admin output unreadable ({exc}): {out[:200]}") from exc


def create_database(python: str, mysql: dict, name: str) -> None:
    sql(python, mysql, f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4")


def drop_database(python: str, mysql: dict, name: str) -> None:
    sql(python, mysql, f"DROP DATABASE IF EXISTS `{name}`")


def table_names(python: str, mysql: dict, name: str) -> list[str]:
    rows = sql(python, mysql,
               "SELECT table_name FROM information_schema.tables "
               f"WHERE table_schema = '{name}' ORDER BY table_name")
    return [row[0] for row in rows]
