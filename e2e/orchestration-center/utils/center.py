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

"""Throwaway orchestration-center instances for the batch-B profile cases.

The product's own ``tests/test_isolated_service_startup.py`` establishes the
supported pattern for per-profile subprocess runs: copy the pure-Python
packages into a workspace, write a fresh ``etc/conf/server.conf`` from the
committed example, scrub every deployment env var, and start
``python -m orchestrate.start`` with ``cwd=workspace`` and
``PYTHONPATH=workspace``. Every root-relative resource (conf, db templates,
models file, logs, data root) then resolves inside the workspace, so each
instance owns its configuration, storage and evidence without touching the
shared checkout -- which is what the storage/backend and feature-configuration
profiles need (different persistence backends, restarts, registration and
role-gate switches that have no env aliases).

The pytest process stays dependency-free: the instance runs under
``OC_DRIVER_PYTHON`` (the interpreter with the orchestration-center
dependency set) exactly like the other drivers.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from utils.drivers import CREATE_NO_WINDOW, DriverError, free_port
from utils.http import request

PACKAGES = ("orchestrate", "host_agent", "database", "common")
CONF_EXTRAS = ("server.properties", "log_config.conf")
ROLE_CATALOG = Path("etc") / "config" / "role_catalog" / "spg-v1.json"
WORKFLOW_TEMPLATES = "samples/workflow_templates"
# Package data (non-Python) the spawned tree must carry: the sandbox i18n
# catalog is read at runtime from orchestrate/sandbox/locales, and a spawned
# instance without it crashes every sandbox run with FileNotFoundError inside
# translate() (the job then lingers until its lease goes stale).
RESOURCE_DIRS = ("orchestrate/sandbox/locales",)

# Every env var the product reads for deployment decisions; the profile
# environment is assembled from scratch on top of this scrubbed base.
SCRUB_PREFIXES = (
    "ORCH_", "OC_", "DB_", "MYSQL_", "POSTGRES_", "PERSISTENCE_",
    "REGISTRY_", "LLM_", "OPENAN_", "RETRIEVAL_", "A2AT_", "DATABASE_",
)
SCRUB_NAMES = ("TESTING", "PORT", "PYTHONPATH", "PYTHONHOME")

_live_instances: list["CenterInstance"] = []


def scrubbed_environment() -> dict[str, str]:
    env = {key: value for key, value in os.environ.items()
           if value is not None and not key.startswith(SCRUB_PREFIXES)}
    for name in SCRUB_NAMES:
        env.pop(name, None)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def access_password_hash(python: str, repo_path: Path, password: str) -> str:
    """A fresh ``v4:`` bcrypt hash for file-mode instances (the preflight
    refuses the deprecated bare SHA-256 on fresh data roots).

    Runs the product's own hashing helper under the driver interpreter, so
    the hash scheme always matches the code under test.
    """
    code = ("from common.util.password_hash import FILE_HASH_PREFIX, hash_password; "
            f"print(FILE_HASH_PREFIX + hash_password({password!r}))")
    try:
        proc = subprocess.run(
            [python, "-c", code], cwd=str(repo_path),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60, creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DriverError(f"cannot hash the access password: {exc}") from exc
    value = (proc.stdout or "").strip().splitlines()[-1] if proc.stdout else ""
    if proc.returncode != 0 or not value.startswith("v4:"):
        raise DriverError(f"access password hash failed: {(proc.stderr or '')[-300:]}")
    return value


class CenterInstance:
    """One spawned orchestration-center process bound to a workspace."""

    def __init__(self, launcher: "CenterLauncher", name: str, *,
                 conf_overrides: dict[str, str] | None = None,
                 env: dict[str, str] | None = None,
                 bind_ip: str = "",
                 enable_https: bool = False, verify_client: bool = False,
                 health_ca_cert: str = "", health_client_cert: str = "",
                 health_client_key: str = "",
                 keep_on_failure: bool = True):
        self.launcher = launcher
        self.name = name
        self.port = free_port()
        self.ip = "127.0.0.1"
        # The client-facing address stays loopback; ``bind_ip`` only widens
        # what the server binds (the TLS-PROXY profile serves a non-loopback
        # boundary from the same instance).
        self.bind_ip = bind_ip or self.ip
        self.workspace = launcher.root / name
        self.conf_path = self.workspace / "etc" / "conf" / "server.conf"
        self.data_dir = self.workspace / "data"
        self.log_path = launcher.root / f"{name}.log"
        self.enable_https = enable_https
        self.verify_client = verify_client
        self.health_ca_cert = health_ca_cert
        self.health_client_cert = health_client_cert
        self.health_client_key = health_client_key
        self.keep_on_failure = keep_on_failure
        self._process: subprocess.Popen | None = None
        self._start_count = 0

        overrides = dict(conf_overrides or {})
        self.conf_overrides = overrides
        self.env = {
            "PYTHONPATH": str(self.workspace),
            "ORCH_IP": self.bind_ip,
            "ORCH_PORT": str(self.port),
            "ORCH_ENABLE_HTTPS": "true" if enable_https else "false",
            "ORCH_VERIFY_CLIENT": "true" if verify_client else "false",
            "ORCH_DATA_DIR": str(self.data_dir),
            "TESTING": "true",
            **{key: str(value) for key, value in (env or {}).items()},
        }

    # ---- workspace ------------------------------------------------------

    def build_workspace(self) -> None:
        repo = self.launcher.repo_path
        if self.workspace.exists():
            shutil.rmtree(self.workspace)
        for package in PACKAGES:
            for source in (repo / package).rglob("*.py"):
                target = self.workspace / source.relative_to(repo)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
        conf_dir = self.workspace / "etc" / "conf"
        conf_dir.mkdir(parents=True, exist_ok=True)
        for extra in CONF_EXTRAS:
            shutil.copyfile(repo / "etc" / "conf" / extra, conf_dir / extra)
        if (repo / ROLE_CATALOG).is_file() and "role_catalog_path" not in self.conf_overrides:
            target = self.workspace / ROLE_CATALOG
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(repo / ROLE_CATALOG, target)
        if (repo / WORKFLOW_TEMPLATES).is_dir():
            shutil.copytree(repo / WORKFLOW_TEMPLATES,
                            self.workspace / WORKFLOW_TEMPLATES)
        for resource in RESOURCE_DIRS:
            if (repo / resource).is_dir():
                shutil.copytree(repo / resource, self.workspace / resource)
        self._write_conf()

    def _write_conf(self) -> None:
        base = (self.launcher.repo_path / "etc" / "conf" / "server.conf.example").read_text(
            encoding="utf-8")
        lines = base.splitlines()
        for key, value in self.conf_overrides.items():
            pattern = re.compile(rf"^\s*{re.escape(key)}\s*=.*$")
            for index, line in enumerate(lines):
                if pattern.match(line):
                    lines[index] = f"{key}={value}"
                    break
            else:
                lines.append(f"{key}={value}")
        self.conf_path.parent.mkdir(parents=True, exist_ok=True)
        self.conf_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # ---- process lifecycle ----------------------------------------------

    def start(self) -> None:
        if self._process is not None and self._process.poll() is None:
            raise DriverError(f"center instance {self.name!r} is already running")
        if not self.conf_path.is_file():
            self.build_workspace()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.log_path.open("a" if self._start_count else "w", encoding="utf-8")
        try:
            self._process = subprocess.Popen(
                [self.launcher.python, "-m", "orchestrate.start"],
                cwd=str(self.workspace),
                env={**self.launcher.base_env, **self.env},
                stdout=handle, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError as exc:
            handle.close()
            raise DriverError(f"cannot start center {self.name!r}: {exc}") from exc
        self._start_count += 1
        _live_instances.append(self)

    @property
    def base_url(self) -> str:
        scheme = "https" if self.enable_https else "http"
        return f"{scheme}://{self.ip}:{self.port}"

    def wait_healthy(self, timeout: float = 60.0, interval: float = 0.5) -> None:
        """Poll ``GET /health`` until the instance answers 200.

        A startup that dies on a Windows bind refusal (the picked port slipped
        into a dynamic excluded range between the pick and the bind) is retried
        on a fresh port: the server reads its port from the environment, and
        every later request follows ``self.port``.  Deliberately broken
        profiles never match the bind signature and still fail as designed.
        """
        deadline = time.monotonic() + timeout
        bind_retries = 0
        last = ""
        while time.monotonic() < deadline:
            if self._process is not None and self._process.poll() is not None:
                tail = self.tail()
                if bind_retries < 2 and "error while attempting to bind on address" in tail:
                    bind_retries += 1
                    self.port = free_port()
                    self.env["ORCH_PORT"] = str(self.port)
                    self.start()
                    continue
                raise DriverError(
                    f"center {self.name!r} exited with code {self._process.returncode} "
                    f"before becoming healthy; log: {tail}")
            try:
                res = request("GET", self.base_url + "/health", timeout=5,
                              verify_tls=bool(self.health_ca_cert),
                              ca_cert=self.health_ca_cert or None,
                              client_cert=self.health_client_cert or None,
                              client_key=self.health_client_key or None)
                last = f"HTTP {res.status}: {res.body[:200]}"
                if res.status == 200:
                    return
            except Exception as exc:  # noqa: BLE001 - poll until the deadline
                last = str(exc)
            time.sleep(interval)
        raise DriverError(f"center {self.name!r} not healthy after {timeout}s ({last})")

    def wait_exited(self, timeout: float = 60.0) -> tuple[int, str]:
        """Wait for a deliberately invalid profile to refuse startup."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._process is not None and self._process.poll() is not None:
                return self._process.returncode, self.tail()
            time.sleep(0.5)
        raise DriverError(
            f"center {self.name!r} did not exit within {timeout}s; log: {self.tail()}")

    def restart(self) -> None:
        """Stop and start again on the same workspace (persistence cases)."""
        problems = self.stop()
        if problems:
            raise DriverError(f"restart of {self.name!r} failed to stop: {problems}")
        self.start()

    def stop(self, timeout: float = 15.0) -> list[str]:
        """Terminate (a hard kill on Windows), idempotent."""
        problems: list[str] = []
        process, self._process = self._process, None
        if process is None or process.poll() is not None:
            return problems
        process.terminate()
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                problems.append("center process had to be abandoned")
        return problems

    def dispose_workspace(self) -> None:
        """Remove the workspace (test-owned); keep it for debugging on failure."""
        if self.keep_on_failure:
            return
        shutil.rmtree(self.workspace, ignore_errors=True)

    def tail(self, limit: int = 2000) -> str:
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")[-limit:]
        except OSError:
            return f"(log {self.log_path} unreadable)"


class CenterLauncher:
    """Session-scoped factory for :class:`CenterInstance` objects."""

    def __init__(self, python: str, repo_path: str, evidence_root: Path):
        self.python = python
        self.repo_path = Path(repo_path)
        self.root = evidence_root
        self.root.mkdir(parents=True, exist_ok=True)
        self.base_env = scrubbed_environment()

    def instance(self, name: str, **kwargs) -> CenterInstance:
        instance = CenterInstance(self, name, **kwargs)
        suffix = time.strftime("%H%M%S")
        instance.log_path = self.root / f"{name}-{suffix}.log"
        instance.workspace = self.root / f"{name}-{suffix}"
        instance.conf_path = instance.workspace / "etc" / "conf" / "server.conf"
        instance.data_dir = instance.workspace / "data"
        instance.env["ORCH_DATA_DIR"] = str(instance.data_dir)
        instance.env["PYTHONPATH"] = str(instance.workspace)
        return instance

    # ---- session safety net ---------------------------------------------

    @classmethod
    def sweep_live(cls) -> list[str]:
        problems: list[str] = []
        for instance in list(_live_instances):
            try:
                problems.extend(f"{instance.name}: {p}" for p in instance.stop())
            except Exception as exc:  # noqa: BLE001 - keep sweeping the rest
                problems.append(f"{instance.name}: sweep failed ({exc})")
        return problems
