# Copyright (c) 2026 Huawei Technologies Co, Ltd.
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
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

"""The 26-winter registration-gate FIT case for orchestration-center.

The function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv, run on disposable
spawned instances (``utils.center``): for every storage profile of plan §6.5
(file, PostgreSQL, MySQL) the case runs one instance with
``auth.register.enabled=false`` and one with the switch on.

- The off profiles expose ``registration_enabled=false`` through
  ``GET /rest/v1/orchestrate/auth/check`` and refuse self-registration with
  HTTP 403 ("Self-registration is disabled").
- File mode keeps refusing even with the switch on: a file deployment holds
  no user store, so the capability question stays false, while the
  preconfigured operator's account path keeps working.
- The SQL profiles expose ``registration_enabled=true`` with the switch on;
  ``POST /rest/v1/orchestrate/auth/register`` answers HTTP 200 with the
  ``code: 201`` created envelope (the route's own status code, not the
  wire status), the new account logs in with the ``user`` role, a duplicate
  registration is refused with HTTP 409, and the admin-only user deletion
  removes the test account so its former credentials are no longer accepted.

MySQL is provided through ``OC_MYSQL_*``; without a configured server the
MySQL legs are skipped with a logged note (the file and PostgreSQL legs still
run). Deterministic assertions only; the final step of every leg is cleanup.
"""

from __future__ import annotations

import re

import pytest

from utils import mysql_admin, spawned
from utils.http import request
from utils.oc import API, OcClient
from utils.psops import unique_workflow_id

pytestmark = [
    getattr(pytest.mark, "orchestration-center"),
    getattr(pytest.mark, "with-workload-cluster"),
]

REGISTER_PASSWORD = "E2e-Fc5-User-2026!"
USERNAME_PATTERN = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{2,63}$")


def _note(message: str):
    import logging
    logging.getLogger("openan-e2e-oc").info("%s", message)


def _stop_instance_best_effort(instance):
    problems = instance.stop()
    if problems:
        raise RuntimeError(f"instance stop problems: {problems}")


def _drop_pg_database_best_effort(cluster, database):
    cluster.drop_database(database)


def _drop_mysql_database_best_effort(driver_python, mysql, database):
    mysql_admin.drop_database(driver_python, mysql, database)


def _registration_state(client) -> dict:
    res = client.request("GET", f"{API}/auth/check")
    assert res.status == 200, f"auth/check: HTTP {res.status}: {res.body[:300]}"
    data = (res.json or {}).get("data") or {}
    assert data.get("auth_required") is True, data
    return data


def _register(client, username: str, password: str):
    return client.request("POST", f"{API}/auth/register",
                          json_body={"username": username, "password": password})


def _assert_registration_disabled(client, label: str):
    state = _registration_state(client)
    assert state.get("registration_enabled") is False, \
        f"{label}: registration_enabled is not false: {state}"
    res = _register(client, "should-not-exist", REGISTER_PASSWORD)
    assert res.status == 403, \
        f"{label}: self-registration was not refused with 403: HTTP {res.status}"
    assert "Self-registration is disabled" in res.body, \
        f"{label}: the refusal is not the disabled switch: {res.body[:200]}"


def _assert_sql_registration_enabled(instance, client, admin_client, label: str,
                                     username: str):
    """The on-switch under a SQL store: register, use, duplicate, delete."""
    state = _registration_state(client)
    assert state.get("registration_enabled") is True, \
        f"{label}: registration_enabled is not true: {state}"
    assert state.get("single_account") is False, \
        f"{label}: a SQL deployment must not report single_account: {state}"

    res = _register(client, username, REGISTER_PASSWORD)
    assert res.status == 200, \
        f"{label}: register: HTTP {res.status}: {res.body[:300]}"
    envelope = res.json or {}
    assert envelope.get("code") == 201, \
        f"{label}: the register response is not the created envelope: {envelope}"
    assert (envelope.get("data") or {}).get("username") == username, \
        f"{label}: the register response names another account: {envelope}"

    # The new account logs in and carries the ordinary user role.
    user_client = OcClient(instance.base_url)
    summary = user_client.login(username, REGISTER_PASSWORD)
    assert summary.get("auth_required") is True, \
        f"{label}: the registered account cannot log in: {summary}"
    res = user_client.request("GET", f"{API}/auth/check")
    assert res.status == 200, f"{label}: user auth/check: HTTP {res.status}"
    user_state = (res.json or {}).get("data") or {}
    assert user_state.get("authenticated") is True, user_state
    assert user_state.get("role") == "user", \
        f"{label}: the registered account is not an ordinary user: {user_state}"

    # A duplicate registration is refused; the existing account is intact.
    res = _register(client, username, REGISTER_PASSWORD)
    assert res.status == 409, \
        f"{label}: the duplicate registration was not refused: HTTP {res.status}"
    assert "Username already exists" in res.body, \
        f"{label}: the duplicate refusal names another reason: {res.body[:200]}"

    # The admin-only removal path deletes exactly the test account, and its
    # former credentials stop working.
    res = admin_client.request("DELETE", f"{API}/auth/users/{username}")
    assert res.status == 200, \
        f"{label}: delete test account: HTTP {res.status}: {res.body[:200]}"
    res = request("POST", instance.base_url + f"{API}/auth/login",
                  json_body={"username": username, "password": REGISTER_PASSWORD})
    assert res.status == 401, \
        f"{label}: the removed account's credentials are still accepted: HTTP {res.status}"


@getattr(pytest.mark, "FIT-orchestration-center-feature-configuration-005")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_feature_configuration_005_gate_self_registration(
        center_runtime, oc_env, pg_cluster, mysql_profile, cleanup):
    """FIT-orchestration-center-feature-configuration-005: self-registration is gated by the flag and by the SQL user store."""
    run_id = unique_workflow_id("fc5")

    # ---- AUTH-REGISTER-FILE: both switch states on the file backend -------
    for enabled in (False, True):
        _run_leg("file", None, enabled, center_runtime, oc_env, run_id, cleanup)
    # ---- AUTH-REGISTER-PG: both switch states on PostgreSQL ---------------
    _run_leg("postgresql", pg_cluster, False, center_runtime, oc_env, run_id, cleanup)
    _run_leg("postgresql", pg_cluster, True, center_runtime, oc_env, run_id, cleanup)
    # ---- AUTH-REGISTER-MY: both switch states on MySQL --------------------
    if mysql_profile:
        _run_leg("mysql", mysql_profile, False, center_runtime, oc_env, run_id, cleanup)
        _run_leg("mysql", mysql_profile, True, center_runtime, oc_env, run_id, cleanup)
    else:
        _note("feature-configuration-005: OC_MYSQL_HOST is unset; "
              "the AUTH-REGISTER-MY legs are skipped")


def _run_leg(backend, owner, enabled, center_runtime, oc_env, run_id, cleanup):
    label = f"feature-configuration-005 ({backend}, register={'on' if enabled else 'off'})"
    database = spawned.backend_database("feature_configuration_005", backend) \
        if backend != "file" else ""
    if backend == "postgresql":
        owner.create_database(database)
        cleanup.add("drop pg database", _drop_pg_database_best_effort, owner, database)
    elif backend == "mysql":
        mysql_admin.create_database(oc_env.driver_python, owner, database)
        cleanup.add("drop mysql database", _drop_mysql_database_best_effort,
                    oc_env.driver_python, owner, database)

    instance = spawned.start_instance(
        center_runtime, oc_env, f"fc5-{backend}-{'on' if enabled else 'off'}",
        backend=backend, database=database,
        pg_cluster=owner if backend == "postgresql" else None,
        mysql=owner if backend == "mysql" else None,
        conf_extra={"auth.register.enabled": "true" if enabled else "false"})
    cleanup.add(f"stop instance ({label})", _stop_instance_best_effort, instance)
    client, _ = spawned.login_admin(instance, center_runtime.admin_password, label=label)

    if not enabled:
        _assert_registration_disabled(client, label)
    elif backend == "file":
        # Step 2: file mode still cannot offer registration (no user store)
        # while the preconfigured operator's account path keeps working.
        _assert_registration_disabled(client, label)
        operator, _ = spawned.login_admin(
            instance, center_runtime.admin_password, label=f"{label} re-login")
        assert operator.token, f"{label}: the operator re-login issued no session"
    else:
        username = f"e2efc5-{run_id}-{backend}"
        assert USERNAME_PATTERN.fullmatch(username), \
            f"{label}: the fixture username violates the server pattern: {username!r}"
        _assert_sql_registration_enabled(instance, client, client, label, username)

    problems = instance.stop()
    assert not problems, f"{label}: instance stop problems"
    if backend == "postgresql":
        owner.drop_database(database)
    elif backend == "mysql":
        mysql_admin.drop_database(oc_env.driver_python, owner, database)
