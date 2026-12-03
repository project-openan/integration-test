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

"""The 26-winter role-gating FIT case for orchestration-center.

The function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv, run on disposable
spawned instances (``utils.center``) — one per configuration profile of plan
§6.5:

- ROLE-OFF (file storage): role execution disabled — role PSOPs can be
  authored, but the preview answers ``MODE_DISABLED`` without a confirmation
  fingerprint and a confirmed execution with a well-formed untrusted
  fingerprint streams ``ROLE_EXECUTION_NOT_ENABLED`` without any dispatch;
- ROLE-PRODUCTION (PostgreSQL storage): pilot mode in the production
  environment — the same authoring works, the preview answers
  ``ENVIRONMENT_NOT_PERMITTED``, and the execution is refused the same way;
- ROLE-PILOT (MySQL, or PostgreSQL when no MySQL server is configured):
  pilot mode in a testing environment with the committed instance registry,
  a fixed execution scope and one authorized instance — the preview resolves
  the scope's technical instance, issues a confirmation fingerprint and the
  confirmed execution dispatches exactly once through the product's pilot
  Host driver;
- ROLE-NO-CATALOG (file storage, an explicitly empty ``role_catalog_path``):
  role authoring (generation and save) refuses with
  ``CATALOG_VERSION_UNAVAILABLE`` before creating any PSOP while an
  instance-bound save still succeeds.

The pilot leg follows the batch-A role-execution case: the center signs role
dispatches with ``ORCH_ROLE_DISPATCH_KEY`` (the spawned instance and the host
driver run the same value) and the technical instances come from the
session's ``technical_pilot`` fixture. Deterministic assertions only; the
final step of the case is cleanup.
"""

import json
import time
from pathlib import Path

import pytest

from utils import spawned
from utils.drivers import HostDriver, driver_env, free_port
from utils.psops import (
    ORGANIZATION,
    ROLE_SCOPE,
    TECHNICAL_AGENT_A,
    TECHNICAL_INSTANCE_A,
    host_card,
    one_step_psop,
    role_psop,
    unique_workflow_id,
)

pytestmark = [
    getattr(pytest.mark, "orchestration-center"),
    getattr(pytest.mark, "with-workload-cluster"),
    getattr(pytest.mark, "registry-center"),
    getattr(pytest.mark, "host-agent"),
]

HERE = Path(__file__).resolve().parent
DRIVER_EVIDENCE_DIR = HERE.parent / "evidence" / "orchestration-center" / "driver-runs"
ROLE_REGISTRY_FIXTURE = str(HERE / "fixtures" / "role-registry-e2e.json")
UNTRUSTED_FINGERPRINT = "0" * 64

# The ROLE-PILOT profile: pilot mode in a testing environment, the committed
# instance registry, the scope's single authorized instance and the shared
# role dispatch signing key (the host driver runs the same value).
PILOT_CONF = {
    "role_execution_mode": "pilot",
    "deployment_environment": "testing",
    "role_registry_path": ROLE_REGISTRY_FIXTURE,
    "role_execution_scope": ROLE_SCOPE,
    "role_authorized_instances": TECHNICAL_INSTANCE_A,
}


def PILOT_ENV(oc_env) -> dict:
    return {"ORCH_ROLE_DISPATCH_KEY": oc_env.role_dispatch_key}


def _note(message: str):
    import logging
    logging.getLogger("openan-e2e-oc").info("%s", message)


def _stop_instance_best_effort(instance):
    problems = instance.stop()
    if problems:
        raise RuntimeError(f"instance stop problems: {problems}")


def _drop_pg_database_best_effort(cluster, database):
    cluster.drop_database(database)


def _deregister_card_best_effort(registry, card):
    res = registry.delete_card(card["provider"]["organization"], card["name"])
    if res.status not in (200, 201, 204, 404):
        raise RuntimeError(f"DELETE {card['name']} -> HTTP {res.status}")


def _register_cards(registry, cleanup, *cards):
    for card in cards:
        registry.delete_card(card["provider"]["organization"], card["name"])
        res = registry.register_cards([card])
        assert res.status in (200, 201), \
            f"register {card['name']}: HTTP {res.status} {res.body[:300]}"
        cleanup.add(f"deregister {card['name']}", _deregister_card_best_effort,
                    registry, card)


def _technical_card(pilot, city):
    """The live pilot instance card, tagged with the e2e organization."""
    card = pilot.card(city)
    card.setdefault("provider", {})["organization"] = ORGANIZATION
    return card


def _driver_shut_down_best_effort(driver):
    problems = driver.shutdown()
    if problems:
        raise RuntimeError(f"driver shutdown problems: {problems}")


def _poll_driver(driver, predicate, *, timeout=90.0, interval=0.5):
    deadline = time.monotonic() + timeout
    records = driver.records()
    while time.monotonic() < deadline:
        if predicate(records):
            return records
        time.sleep(interval)
        records = driver.records()
    return records


def _remove_leg_objects(client, psop_id: str, execution_id: str, label: str):
    """Delete the leg's execution record and workflow while its instance is
    still up (the leg stops it right after); the disposable workspace then
    swallows whatever a failed leg never got to clean."""
    res = client.delete_execution_record(execution_id)
    assert res.status == 200, \
        f"{label}: delete record {execution_id}: HTTP {res.status}"
    res = client.delete_workflow(psop_id)
    assert res.status == 200, f"{label}: delete workflow: HTTP {res.status}"
    assert _record_ids_for(client, psop_id) == set(), \
        f"{label}: a record for {psop_id} survived the cleanup"


def _record_ids_for(oc, psop_id):
    res = oc.list_execution_records()
    assert res.status == 200, f"list execution records: HTTP {res.status}"
    return {record.get("execution_id") for record in (res.json or {}).get("data") or []
            if record.get("psop_id") == psop_id}


def _sse_events(res, label):
    assert res.status == 200, f"{label}: HTTP {res.status}: {res.body[:400]}"
    events = []
    for line in res.body.splitlines():
        if line.startswith("data:"):
            try:
                events.append(json.loads(line[5:].strip()))
            except ValueError:
                pass
    assert events, f"{label}: the SSE stream carried no data events: {res.body[:300]}"
    return events


def _assert_refused_execution(client, psop_id, label):
    """A well-formed but untrusted fingerprint must be refused with
    ROLE_EXECUTION_NOT_ENABLED, book exactly one FAILED record that keeps the
    submitted digest, and never reach any host."""
    res = client.role_execution_execute(
        psop_id, UNTRUSTED_FINGERPRINT, scope=ROLE_SCOPE, budget_seconds=60)
    events = _sse_events(res, f"{label}: refused execute")
    refused = [event for event in events
               if event.get("type") == "error"
               and "ROLE_EXECUTION_NOT_ENABLED" in json.dumps(event)]
    assert refused, \
        f"{label}: the untrusted fingerprint was not refused: " \
        f"{[event.get('type') for event in events]}"
    records = _record_ids_for(client, psop_id)
    assert len(records) == 1, \
        f"{label}: the refused execution booked {len(records)} records: {records}"
    execution_id = records.pop()
    res = client.get_execution_record(execution_id)
    assert res.status == 200, f"{label}: refused record: HTTP {res.status}"
    record = (res.json or {}).get("data") or {}
    assert record.get("status") == "failed", \
        f"{label}: the refused record is {record.get('status')!r}"
    assert record.get("confirm_fingerprint") == UNTRUSTED_FINGERPRINT, \
        f"{label}: the refused record lost the submitted fingerprint"
    return execution_id


@getattr(pytest.mark, "FIT-orchestration-center-feature-configuration-003")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_feature_configuration_003_role_gating(
        center_runtime, oc_env, pg_cluster, mysql_profile, registry_client,
        technical_pilot, driver_runtime, cleanup):
    """FIT-orchestration-center-feature-configuration-003: role authoring and pilot execution are gated by mode, environment and catalog."""
    if not oc_env.role_dispatch_key:
        pytest.skip("ORCH_ROLE_DISPATCH_KEY is not set (the spawned pilot "
                    "instance and the host driver must run the same value)")
    if len(oc_env.role_dispatch_key.encode()) < 32:
        pytest.skip("ORCH_ROLE_DISPATCH_KEY must be at least 32 bytes")

    run_id = unique_workflow_id("fc3")
    host_name = f"e2e-fc3-host-{run_id}"

    # The pilot Host driver serves every leg: the refused legs must leave its
    # request/invocation logs empty, and the admitted leg dispatches once.
    base = DRIVER_EVIDENCE_DIR / f"fc3-{host_name}-{run_id}"
    driver = HostDriver(
        oc_env.driver_python,
        host_name=host_name,
        port=free_port(),
        claims_path=base / "claims.json",
        records_path=base / "records.jsonl",
        state_path=base / "state.json",
        log_path=base / "driver.log",
        env=driver_env(oc_env, ORCH_ROLE_DISPATCH_KEY=oc_env.role_dispatch_key),
        center_url=oc_env.base_url,
        registry_url=oc_env.registry_base_url,
        spool_dir=str(base / "spool"),
        role_execution_mode="pilot",
        deployment_environment="testing",
    )
    driver.wait_healthy()
    cleanup.add("shut down host driver", _driver_shut_down_best_effort, driver)
    card_host = host_card(host_name, driver.base_url + "/a2a")
    card_tech_a = _technical_card(technical_pilot, "a")
    card_tech_b = _technical_card(technical_pilot, "b")
    _register_cards(registry_client, cleanup, card_host, card_tech_a, card_tech_b)

    # ---- Leg 1: ROLE-OFF (file storage, mode disabled) --------------------
    off = spawned.start_instance(
        center_runtime, oc_env, "fc3-role-off", backend="file",
        conf_extra={"role_execution_mode": "disabled",
                    "deployment_environment": "testing"})
    cleanup.add("stop role-off instance", _stop_instance_best_effort, off)
    off_client, _ = spawned.login_admin(
        off, center_runtime.admin_password, label="role-off")
    off_id = f"e2e-fc3-off-{run_id}"
    res = off_client.create_workflow(role_psop(off_id, f"e2e fc3 off {run_id}"))
    assert res.status == 201, f"role-off authoring: HTTP {res.status}: {res.body[:300]}"
    res = off_client.role_execution_preview(off_id, scope=ROLE_SCOPE)
    assert res.status == 200, f"role-off preview: HTTP {res.status}: {res.body[:400]}"
    preview = (res.json or {}).get("data") or {}
    admission = preview.get("execution_admission") or {}
    assert admission.get("allowed") is False, admission
    assert admission.get("reasons") == ["MODE_DISABLED"], admission
    assert preview.get("can_execute") is False, preview
    assert preview.get("resolution_fingerprint") is None, \
        f"the disabled preview must not issue a fingerprint: {preview!r:.200}"
    refused_id = _assert_refused_execution(off_client, off_id, "role-off")
    assert driver.records().get("requests", []) == [], \
        "the disabled profile dispatched a host task"
    assert driver.records().get("invocations", []) == [], \
        "the disabled profile reached the host control point"
    _remove_leg_objects(off_client, off_id, refused_id, "role-off")
    problems = off.stop()
    assert not problems, "role-off instance stop problems"

    # ---- Leg 2: ROLE-PRODUCTION (PostgreSQL storage, pilot/production) ----
    prod_db = spawned.backend_database("feature_configuration_003", "production")
    pg_cluster.create_database(prod_db)
    cleanup.add("drop production database", _drop_pg_database_best_effort,
                pg_cluster, prod_db)
    prod = spawned.start_instance(
        center_runtime, oc_env, "fc3-role-production", backend="postgresql",
        database=prod_db, pg_cluster=pg_cluster,
        conf_extra={"role_execution_mode": "pilot",
                    "deployment_environment": "production"})
    cleanup.add("stop role-production instance", _stop_instance_best_effort, prod)
    prod_client, _ = spawned.login_admin(
        prod, center_runtime.admin_password, label="role-production")
    prod_id = f"e2e-fc3-prod-{run_id}"
    res = prod_client.create_workflow(role_psop(prod_id, f"e2e fc3 prod {run_id}"))
    assert res.status == 201, f"role-production authoring: HTTP {res.status}: {res.body[:300]}"
    res = prod_client.role_execution_preview(prod_id, scope=ROLE_SCOPE)
    assert res.status == 200, f"role-production preview: HTTP {res.status}: {res.body[:400]}"
    preview = (res.json or {}).get("data") or {}
    admission = preview.get("execution_admission") or {}
    assert admission.get("allowed") is False, admission
    assert admission.get("reasons") == ["ENVIRONMENT_NOT_PERMITTED"], admission
    assert preview.get("can_execute") is False, preview
    assert preview.get("resolution_fingerprint") is None, \
        f"the production preview must not issue a fingerprint: {preview!r:.200}"
    refused_id = _assert_refused_execution(prod_client, prod_id, "role-production")
    assert driver.records().get("requests", []) == [], \
        "the production profile dispatched a host task"
    _remove_leg_objects(prod_client, prod_id, refused_id, "role-production")
    problems = prod.stop()
    assert not problems, "role-production instance stop problems"

    # ---- Leg 3: ROLE-PILOT (MySQL, or PostgreSQL without a MySQL server) --
    pilot_backend = "mysql" if mysql_profile else "postgresql"
    if not mysql_profile:
        _note("feature-configuration-003: OC_MYSQL_HOST is unset; the "
              "ROLE-PILOT profile runs on the disposable PostgreSQL cluster")
    pilot_db = spawned.backend_database("feature_configuration_003", "pilot")
    if pilot_backend == "postgresql":
        pg_cluster.create_database(pilot_db)
        cleanup.add("drop pilot database", _drop_pg_database_best_effort,
                    pg_cluster, pilot_db)
        pilot = spawned.start_instance(
            center_runtime, oc_env, "fc3-role-pilot", backend="postgresql",
            database=pilot_db, pg_cluster=pg_cluster,
            conf_extra=PILOT_CONF, env_extra=PILOT_ENV(oc_env))
    else:
        from utils import mysql_admin
        mysql_admin.create_database(oc_env.driver_python, mysql_profile, pilot_db)
        cleanup.add("drop pilot mysql database", mysql_admin.drop_database,
                    oc_env.driver_python, mysql_profile, pilot_db)
        pilot = spawned.start_instance(
            center_runtime, oc_env, "fc3-role-pilot", backend="mysql",
            database=pilot_db, mysql=mysql_profile,
            conf_extra=PILOT_CONF, env_extra=PILOT_ENV(oc_env))
    cleanup.add("stop role-pilot instance", _stop_instance_best_effort, pilot)
    pilot_client, _ = spawned.login_admin(
        pilot, center_runtime.admin_password, label="role-pilot")
    pilot_id = f"e2e-fc3-pilot-{run_id}"
    res = pilot_client.create_workflow(role_psop(pilot_id, f"e2e fc3 pilot {run_id}"))
    assert res.status == 201, f"role-pilot authoring: HTTP {res.status}: {res.body[:300]}"

    res = pilot_client.role_execution_preview(pilot_id, scope=ROLE_SCOPE)
    assert res.status == 200, f"role-pilot preview: HTTP {res.status}: {res.body[:400]}"
    preview = (res.json or {}).get("data") or {}
    digest = preview.get("resolution_fingerprint")
    assert isinstance(digest, str) and len(digest) >= 64, \
        f"the pilot preview issued no confirmation fingerprint: {digest!r}"
    assert preview.get("can_execute") is True, \
        f"the pilot preview must allow execution: {preview.get('execution_admission')}"
    units = preview.get("units") or []
    candidates = {candidate.get("instance_id"): candidate.get("agent_name")
                  for unit in units for candidate in unit.get("candidates", [])}
    assert candidates == {TECHNICAL_INSTANCE_A: TECHNICAL_AGENT_A}, \
        f"the pilot preview candidates are not the scope's instance: {candidates}"

    res = pilot_client.role_execution_execute(
        pilot_id, digest, scope=ROLE_SCOPE, target_agent=host_name,
        user_intent=f"e2e fc3 confirmed role run {run_id}", budget_seconds=180)
    events = _sse_events(res, "role-pilot confirmed execute")
    assert any(event.get("type") == "complete" for event in events), \
        f"the confirmed role run reached no terminal event: {[e.get('type') for e in events]}"
    records = _poll_driver(driver, lambda state: state.get("invocations"))
    assert len(records.get("invocations", [])) == 1, \
        f"the pilot leg dispatched {len(records.get('invocations', []))} times, expected 1"
    assert len(records.get("requests", [])) == 1, \
        f"the host received {len(records.get('requests', []))} dispatches, expected 1"
    resolution_ids = [event.get("data", {}).get("execution_id")
                      for event in events if event.get("type") == "resolution"]
    assert len(resolution_ids) == 1 and resolution_ids[0], \
        f"the confirmed role run streamed no resolution event: {[e.get('type') for e in events]}"
    res = pilot_client.get_execution_record(resolution_ids[0])
    assert res.status == 200, f"confirmed role record: HTTP {res.status}"
    record = (res.json or {}).get("data") or {}
    assert record.get("status") == "success", \
        f"the confirmed role run is {record.get('status')!r}"
    assert record.get("confirm_fingerprint") == digest, \
        "the confirmed role record lost the confirmed fingerprint"
    _remove_leg_objects(pilot_client, pilot_id, resolution_ids[0], "role-pilot")
    problems = pilot.stop()
    assert not problems, "role-pilot instance stop problems"
    if pilot_backend == "postgresql":
        pg_cluster.drop_database(pilot_db)
    else:
        from utils import mysql_admin
        mysql_admin.drop_database(oc_env.driver_python, mysql_profile, pilot_db)

    # ---- Leg 4: ROLE-NO-CATALOG (file storage, empty role_catalog_path) ---
    no_catalog = spawned.start_instance(
        center_runtime, oc_env, "fc3-no-catalog", backend="file",
        conf_extra={"role_catalog_path": ""})
    cleanup.add("stop no-catalog instance", _stop_instance_best_effort, no_catalog)
    nc_client, _ = spawned.login_admin(
        no_catalog, center_runtime.admin_password, label="no-catalog")
    nc_id = f"e2e-fc3-nc-{run_id}"
    res = nc_client.generate_psop_json(
        source="intent", input_data=f"e2e fc3 role generation {run_id}",
        name=f"e2e fc3 no-catalog role {run_id}", binding="role")
    assert res.status == 422, \
        f"role generation without a catalog: HTTP {res.status}: {res.body[:300]}"
    assert "CATALOG_VERSION_UNAVAILABLE" in res.body, \
        f"the role generation refusal is not catalog-specific: {res.body[:300]}"
    res = nc_client.create_workflow(role_psop(nc_id, f"e2e fc3 nc {run_id}"))
    assert res.status == 422, \
        f"role save without a catalog: HTTP {res.status}: {res.body[:300]}"
    assert "CATALOG_VERSION_UNAVAILABLE" in res.body, \
        f"the role save refusal is not catalog-specific: {res.body[:300]}"
    assert nc_client.get_workflow(nc_id).status == 404, \
        "the refused role authoring still created a PSOP"
    control_id = f"e2e-fc3-control-{run_id}"
    res = nc_client.create_workflow(one_step_psop(control_id))
    assert res.status == 201, \
        f"instance-bound control save: HTTP {res.status}: {res.body[:300]}"
    res = nc_client.delete_workflow(control_id)
    assert res.status == 200, f"delete control workflow: HTTP {res.status}"
    problems = no_catalog.stop()
    assert not problems, "no-catalog instance stop problems"

    # ---- Final: the host evidence shows exactly the one admitted dispatch -
    final_records = driver.records()
    assert len(final_records.get("invocations", [])) == 1, \
        "the host evidence does not show exactly the admitted role dispatch"

    problems = driver.shutdown()
    assert not problems, "host driver shutdown problems"
    _deregister_card_best_effort(registry_client, card_host)
    _deregister_card_best_effort(registry_client, card_tech_a)
    _deregister_card_best_effort(registry_client, card_tech_b)
    assert not [c for c in registry_client.cards() if c.get("name") == host_name], \
        "the case host card is still registered"
    pg_cluster.drop_database(prod_db)
