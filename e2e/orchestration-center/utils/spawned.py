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

"""Shared plumbing for the batch-B spawned-instance cases.

Every batch-B case spawns its own orchestration-center process through
``utils.center`` (the product's own isolated-startup pattern) instead of
touching the pre-started shared deployment. The helpers here keep the
per-backend wiring in one place:

- ``start_instance`` assembles the workspace conf and env for a backend
  (file with a v4 access-password hash, PostgreSQL/MySQL with a disposable
  schema and the OC_ADMIN_INITIAL_PASSWORD bootstrap) plus the shared
  Registry Center wiring (``agent_registry_url`` + its token, outbound
  verification off for the self-signed test registry);
- ``login_admin`` returns a logged-in internal client and tracks the
  effective admin password across the SQL first-boot forced rotation;
- ``backend_databases`` names the per-case disposable schema.

Credential budget note: login and ``POST /api/v1/auth/token`` share one
5/minute per-IP budget *inside each spawned instance*
(``orchestrate/server/middleware.py`` LoginRateLimiter), so the cases keep
each instance at <= 4 login-family calls per minute.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from utils.drivers import DriverError
from utils.http import HttpResult
from utils.oc import OcClient, OcLoginError

HERE = Path(__file__).resolve().parent.parent
STUB_CONFIG = str(HERE / "fixtures" / "models-stub.yaml")
VECTOR_CONFIG = str(HERE / "fixtures" / "models-stub-vector.yaml")

# File-mode data layout under ORCH_DATA_DIR (orchestrate/persistence/documents.py).
FILE_PSOP_DIR = ("workflow_storage", "psop")
FILE_SANDBOX_REPORT_DIR = ("workflow_storage", "sandbox", "reports")
FILE_SANDBOX_TEMPLATE_DIR = ("workflow_storage", "sandbox", "templates")
FILE_SOLUTION_PACKAGE_DIR = ("solution_packages",)
FILE_OBSERVATION_DB = Path("workflow_storage") / "execution_observation.sqlite3"

# The workspace-relative TLS layout. The spawned process resolves every conf
# path against its CWD, and the startup validator (common/cert) requires an
# encrypted server key plus its password file -- exactly the material
# ``drivers/gen_certs.py`` writes and ``_install_tls_certs`` copies in.
TLS_CONF = {
    "ssl_certfile": "etc/ssl/server.cer",
    "ssl_keyfile": "etc/ssl/server_key.pem",
    "ssl_keyfile_password": "etc/ssl/cert_pwd",
    "ssl_ca_certs": "etc/ssl/trust.cer",
}


def _install_tls_certs(workspace: Path, certs) -> None:
    ssl_dir = workspace / "etc" / "ssl"
    ssl_dir.mkdir(parents=True, exist_ok=True)
    for source, filename in ((certs.server_cert, "server.cer"),
                             (certs.server_key, "server_key.pem"),
                             (certs.server_key_password, "cert_pwd"),
                             (certs.ca, "trust.cer")):
        shutil.copyfile(source, ssl_dir / filename)


def start_instance(center_runtime, oc_env, name: str, *, backend: str = "file",
                    database: str = "", pg_cluster=None, mysql=None,
                    conf_extra: dict | None = None, env_extra: dict | None = None,
                    tls_certs=None, bind_ip: str = "",
                    driver_python: str = "", **instance_kwargs) -> "object":
    """Build, start and health-check one spawned center instance.

    ``backend`` is ``file``, ``postgresql`` or ``mysql``; the SQL backends
    need the per-case ``database`` plus the owning cluster/server connection
    (``pg_cluster`` is a :class:`utils.postgres.PostgresCluster`, ``mysql``
    the OC_MYSQL_* mapping from the environment). ``conf_extra``/``env_extra``
    layer per-profile settings on top of the shared wiring. ``tls_certs``
    (the ``tls_certs`` fixture) installs the disposable TLS material into
    the workspace for the HTTPS/mTLS profiles; ``bind_ip`` widens the
    server's bind address while the client-facing ``base_url`` stays
    loopback (the TLS-PROXY profile serves a non-loopback boundary).
    ``instance_kwargs`` forwards transport-level options to the launcher
    (``enable_https``, ``verify_client``, ``health_ca_cert``,
    ``health_client_cert``, ``health_client_key`` for the mTLS profiles).
    Returns the started :class:`utils.center.CenterInstance`.
    """
    if backend not in ("file", "postgresql", "mysql"):
        raise DriverError(f"unknown spawned-instance backend {backend!r}")
    conf = {
        "client_verify_server": "false",
        "agent_registry_url": oc_env.registry_base_url,
    }
    conf.update(conf_extra or {})
    if tls_certs is not None:
        conf.update(TLS_CONF)
    env = {"REGISTRY_ACCESS_TOKEN": oc_env.registry_token}
    if backend == "file":
        env["ORCH_ACCESS_PASSWORD"] = center_runtime.access_password_hash
    else:
        env["OC_ADMIN_INITIAL_PASSWORD"] = center_runtime.admin_password
        env["PERSISTENCE_MODE"] = backend
        if backend == "postgresql":
            if pg_cluster is None:
                raise DriverError("the postgresql backend needs pg_cluster")
            env.update(pg_cluster.connection_env(database))
        else:
            if not mysql:
                raise DriverError("the mysql backend needs the OC_MYSQL_* mapping")
            env.update({
                "MYSQL_HOST": mysql["host"],
                "MYSQL_PORT": str(mysql["port"]),
                "MYSQL_USER": mysql["user"],
                "MYSQL_PASSWORD": mysql["password"],
                "MYSQL_DATABASE": database,
            })
    env.update(env_extra or {})
    instance = center_runtime.launcher.instance(name, conf_overrides=conf, env=env,
                                                bind_ip=bind_ip, **instance_kwargs)
    instance.build_workspace()
    if tls_certs is not None:
        _install_tls_certs(instance.workspace, tls_certs)
    instance.start()
    instance.wait_healthy()
    return instance


def login_admin(instance, password: str, *, username: str = "admin",
                label: str = "instance", verify_tls: bool = False,
                ca_cert: str = "", client_cert: str = "",
                client_key: str = "") -> tuple[OcClient, str]:
    """Log the admin in and track the effective password across the
    SQL first-boot rotation (``<pw>1aA!``, mirroring OcClient.login).

    The optional TLS parameters serve the mTLS profiles, where every route
    (including the internal login) sits behind the required client
    certificate.
    """
    client = OcClient(instance.base_url, verify_tls=verify_tls,
                      ca_cert=ca_cert or None, client_cert=client_cert or None,
                      client_key=client_key or None)
    summary = client.login(username, password)
    if not summary.get("auth_required"):
        raise OcLoginError(
            f"{label}: the spawned instance exposed its API without authentication")
    effective = password + "1aA!" if summary.get("changed") else password
    return client, effective


def backend_database(case: str, backend: str) -> str:
    """The disposable per-case schema name (MySQL identifiers must match
    ``^[A-Za-z_][A-Za-z0-9_]{0,62}$``; keep PostgreSQL aligned)."""
    return f"e2e_{case}_{backend}"


def stop_instance(instance) -> list[str]:
    """Best-effort stop for the failure sweeper (idempotent)."""
    return instance.stop()


def read_json_field(res: HttpResult, *keys, default=None):
    payload = res.json or {}
    for key in keys:
        if not isinstance(payload, dict):
            return default
        payload = payload.get(key)
    return payload if payload is not None else default
