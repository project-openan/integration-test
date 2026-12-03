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

"""The 26-winter storage-deployment FIT cases for orchestration-center.

Every function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv, run on disposable
spawned instances (``utils.center``):

- ``storage-deployment-001`` proves the ST-INVALID profiles refuse startup
  (unknown backend, file+cluster, cluster over an uninitialized schema — with
  no silent schema creation and no silent file fallback) and that a database
  outage on a valid SQL single deployment surfaces as HTTP 503 on the
  authenticated routes while ``/health`` stays 200, then recovers.
- ``storage-deployment-002`` pre-initializes one shared schema, runs two
  cluster-mode replicas against it and drives the keyed idempotent execution:
  the unkeyed entry point answers 428, a fresh Idempotency-Key yields one
  job identity that the same key reproduces on the other replica, the stream
  resumes from ``Last-Event-ID`` and the host fixture receives exactly one
  logical dispatch.

The outage and cluster legs use their own disposable PostgreSQL cluster
(the shared session cluster must keep running for the other cases); the
MySQL cluster-schema leg runs when ``OC_MYSQL_*`` is configured. Deterministic
assertions only; the final step of every case is cleanup.
"""

import json

import pytest

from utils import spawned
from utils.http import request
from utils.psops import host_card, host_owned_selfloop_psop, unique_workflow_id

pytestmark = [
    getattr(pytest.mark, "orchestration-center"),
    getattr(pytest.mark, "with-workload-cluster"),
]


def _note(message: str):
    import logging
    logging.getLogger("openan-e2e-oc").info("%s", message)


def _stop_instance_best_effort(instance):
    problems = instance.stop()
    if problems:
        raise RuntimeError(f"instance stop problems: {problems}")


def _stop_cluster_best_effort(cluster):
    problems = cluster.stop()
    if problems:
        raise RuntimeError(f"cluster stop problems: {problems}")


def _drop_pg_database_best_effort(cluster, database):
    cluster.drop_database(database)


def _deregister_card_best_effort(registry, card):
    res = registry.delete_card(card["provider"]["organization"], card["name"])
    if res.status not in (200, 201, 204, 404):
        raise RuntimeError(f"DELETE {card['name']} -> HTTP {res.status}")


def _expect_startup_failure(instance, expected_text, label, timeout=60.0):
    """The invalid profile must refuse startup (exit non-zero, message on stderr)."""
    code, tail = instance.wait_exited(timeout=timeout)
    assert code != 0, f"{label}: the invalid profile kept running (exit code 0)"
    assert expected_text in tail, \
        f"{label}: the startup log lacks {expected_text!r}:\n{tail[-800:]}"
    return tail


@getattr(pytest.mark, "FIT-orchestration-center-storage-deployment-001")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_storage_deployment_001_reject_invalid_and_surface_outage(
        center_runtime, oc_env, mysql_profile, driver_runtime, cleanup):
    """FIT-orchestration-center-storage-deployment-001: invalid backends refuse startup; outages surface as 503."""
    from utils.postgres import PostgresCluster, postgres_bin_dir

    bin_dir = postgres_bin_dir()
    if bin_dir is None:
        pytest.skip("OC_POSTGRES_BIN is not set and no psql is on PATH "
                    "(the storage-deployment profiles need a local PostgreSQL)")
    cluster_root = spawned.HERE.parent / "evidence" / "orchestration-center" / \
        f"pg-deployment-{unique_workflow_id('run')}"
    cluster = PostgresCluster(bin_dir, cluster_root / "data", cluster_root / "postgres.log")
    cluster.init_and_start()
    cleanup.add("stop outage cluster", _stop_cluster_best_effort, cluster)

    # Step 1: the ST-INVALID profiles refuse startup before any listener opens.
    unknown = center_runtime.launcher.instance(
        "sd1-unknown-mode",
        conf_overrides={"persistence_mode": "e2e-bogus-mode"})
    unknown.build_workspace()
    unknown.start()
    _expect_startup_failure(unknown, "Unsupported persistence_mode", "unknown mode")

    file_cluster = center_runtime.launcher.instance(
        "sd1-file-cluster",
        conf_overrides={"persistence_mode": "file", "deployment_mode": "cluster"},
        env={"ORCH_ACCESS_PASSWORD": center_runtime.access_password_hash})
    file_cluster.build_workspace()
    file_cluster.start()
    tail = _expect_startup_failure(
        file_cluster, "Cluster deployment requires PostgreSQL or MySQL", "file+cluster")
    # No process silently switched to file mode: the instance exited instead
    # of serving anything.
    assert "Uvicorn running" not in tail, \
        "the file+cluster profile opened a listener before failing"

    # Step 2: cluster over an uninitialized schema refuses and provisions
    # nothing (the documented initialization path stays explicit).
    schema_db = spawned.backend_database("storage_deployment_001", "cluster")
    cluster.create_database(schema_db)
    cleanup.add("drop cluster-schema database", _drop_pg_database_best_effort,
                cluster, schema_db)
    pg_cluster_inst = center_runtime.launcher.instance(
        "sd1-pg-cluster-missing-schema",
        conf_overrides={"persistence_mode": "postgresql",
                        "deployment_mode": "cluster"},
        env={"PERSISTENCE_MODE": "postgresql",
             "OC_ADMIN_INITIAL_PASSWORD": center_runtime.admin_password,
             **cluster.connection_env(schema_db)})
    pg_cluster_inst.build_workspace()
    pg_cluster_inst.start()
    _expect_startup_failure(pg_cluster_inst,
                            "Run the storage migration before cluster startup",
                            "pg cluster without schema")
    assert cluster.table_names(schema_db) == [], \
        "the refused cluster startup silently created schema objects"

    if mysql_profile:
        from utils import mysql_admin
        my_db = spawned.backend_database("storage_deployment_001", "mycluster")
        mysql_admin.create_database(oc_env.driver_python, mysql_profile, my_db)
        cleanup.add("drop mysql cluster-schema database",
                    mysql_admin.drop_database, oc_env.driver_python,
                    mysql_profile, my_db)
        my_cluster_inst = center_runtime.launcher.instance(
            "sd1-my-cluster-missing-schema",
            conf_overrides={"persistence_mode": "mysql",
                            "deployment_mode": "cluster"},
            env={"PERSISTENCE_MODE": "mysql",
                 "OC_ADMIN_INITIAL_PASSWORD": center_runtime.admin_password,
                 "MYSQL_HOST": mysql_profile["host"],
                 "MYSQL_PORT": str(mysql_profile["port"]),
                 "MYSQL_USER": mysql_profile["user"],
                 "MYSQL_PASSWORD": mysql_profile["password"],
                 "MYSQL_DATABASE": my_db})
        my_cluster_inst.build_workspace()
        my_cluster_inst.start()
        _expect_startup_failure(my_cluster_inst,
                                "Run the storage migration before cluster startup",
                                "mysql cluster without schema")
        assert mysql_admin.table_names(oc_env.driver_python, mysql_profile, my_db) == [], \
            "the refused mysql cluster startup silently created schema objects"
    else:
        _note("storage-deployment-001: OC_MYSQL_HOST is unset; "
              "the ST-MY cluster-schema leg is skipped")

    # Step 3: a valid SQL single deployment surfaces a database outage as
    # HTTP 503 (never empty data, 404 or a file-mode response) and recovers.
    outage_db = spawned.backend_database("storage_deployment_001", "outage")
    cluster.create_database(outage_db)
    cleanup.add("drop outage database", _drop_pg_database_best_effort,
                cluster, outage_db)
    instance = spawned.start_instance(
        center_runtime, oc_env, "sd1-pg-outage", backend="postgresql",
        database=outage_db, pg_cluster=cluster)
    cleanup.add("stop outage instance", _stop_instance_best_effort, instance)
    client, effective_password = spawned.login_admin(
        instance, center_runtime.admin_password, label="outage instance")
    psop = host_owned_selfloop_psop(
        unique_workflow_id("sd1"), host="e2e-sd1-unused-host")
    res = client.create_workflow(psop)
    assert res.status == 201, f"create workflow: HTTP {res.status}: {res.body[:300]}"
    psop_id = psop["id"]
    saved = client.get_workflow(psop_id).json

    mint = client.mint_external_token("admin", effective_password)
    assert mint.status == 200, f"token: HTTP {mint.status}"
    account_token = (mint.json or {}).get("access_token")

    # The controlled connection cut: the postmaster stops, the data directory
    # is kept for the restoration step.
    problems = cluster.stop(keep_data=True)
    assert not problems, f"cluster stop problems: {problems}"

    down = client.get_workflow(psop_id)
    assert down.status == 503, \
        f"the outage must surface as HTTP 503, got {down.status}: {down.body[:200]}"
    # The middleware maps the unreachable session store to its own 503
    # ("Authentication backend unavailable") before the route's storage
    # mapping could answer; both are failure envelopes, never empty data,
    # a 404 or a file-mode success, and never leak connection details.
    assert (down.json or {}).get("status") == "error", \
        f"the outage body is not an error envelope: {down.body[:200]}"
    assert "password=" not in down.body, \
        f"the outage body leaked connection details: {down.body[:200]}"
    assert client.list_workflows(limit=10).status == 503, \
        "the workflow listing did not surface the outage"
    res = client.external_get_psop(psop_id, token=account_token)
    assert res.status == 503, \
        f"the public PSOP read during the outage: HTTP {res.status} (expected 503)"
    health = request("GET", instance.base_url + "/health", timeout=10)
    assert health.status == 200 and (health.json or {}).get("status") == "ok", \
        f"/health must stay 200 during the outage: HTTP {health.status}"
    res = client.request("POST", "/rest/v1/orchestrate/auth/login",
                          json_body={"username": "admin",
                                     "password": effective_password})
    assert res.status == 503, \
        f"a login during the outage must fail closed with 503, got {res.status}"

    # Restoration: the same cluster comes back; the same session re-reads the
    # original workflow.
    cluster.start()
    restored = client.get_workflow(psop_id)
    assert restored.status == 200, \
        f"the restored read: HTTP {restored.status}: {restored.body[:200]}"
    assert restored.json == saved, "the restored workflow differs from the saved one"

    # Step 4: the fixture state is removed and every process is stopped.
    res = client.delete_workflow(psop_id)
    assert res.status == 200, f"delete workflow: HTTP {res.status}"
    problems = instance.stop()
    assert not problems, f"instance stop problems: {problems}"
    cluster.drop_database(outage_db)
    cluster.drop_database(schema_db)
    problems = cluster.stop()
    assert not problems, f"cluster stop problems: {problems}"


@getattr(pytest.mark, "FIT-orchestration-center-storage-deployment-002")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_storage_deployment_002_shared_keyed_run_across_replicas(
        center_runtime, oc_env, driver_runtime, registry_client, cleanup):
    """FIT-orchestration-center-storage-deployment-002: one keyed run shared across two SQL replicas."""
    from utils.drivers import HostDriver, driver_env, free_port
    from utils.http import request
    from utils.oc import OcClient
    from utils.postgres import PostgresCluster, postgres_bin_dir

    if not oc_env.dispatch_key:
        pytest.skip("OPENAN_CENTER_DISPATCH_KEY is not set (the replicas and the "
                    "host fixture must run the same value for the dispatch chain)")
    if len(oc_env.dispatch_key.encode()) < 32:
        pytest.skip("OPENAN_CENTER_DISPATCH_KEY must be at least 32 bytes")
    bin_dir = postgres_bin_dir()
    if bin_dir is None:
        pytest.skip("OC_POSTGRES_BIN is not set and no psql is on PATH "
                    "(the cluster profile needs a local PostgreSQL)")

    # One shared, pre-initialized schema: a single-mode instance provisions
    # it (the documented initialization path), then the replicas verify it.
    cluster_root = spawned.HERE.parent / "evidence" / "orchestration-center" / \
        f"pg-cluster-run-{unique_workflow_id('run')}"
    cluster = PostgresCluster(bin_dir, cluster_root / "data", cluster_root / "postgres.log")
    cluster.init_and_start()
    cleanup.add("stop cluster", _stop_cluster_best_effort, cluster)
    database = spawned.backend_database("storage_deployment_002", "cluster")
    cluster.create_database(database)

    bootstrap = spawned.start_instance(
        center_runtime, oc_env, "sd2-bootstrap", backend="postgresql",
        database=database, pg_cluster=cluster)
    problems = bootstrap.stop()
    assert not problems, f"bootstrap stop problems: {problems}"
    tables = cluster.table_names(database)
    assert "psop" in tables, f"the single-mode bootstrap created no schema: {tables[:8]}"

    # The replicas share the registry wiring of every spawned instance plus
    # the cluster profile and the dispatch key both sides must sign with.
    cluster_conf = {"persistence_mode": "postgresql", "deployment_mode": "cluster"}
    cluster_env = {"OPENAN_CENTER_DISPATCH_KEY": oc_env.dispatch_key}
    replica_a = spawned.start_instance(
        center_runtime, oc_env, "sd2-replica-a", backend="postgresql",
        database=database, pg_cluster=cluster,
        conf_extra=cluster_conf, env_extra=cluster_env)
    replica_b = spawned.start_instance(
        center_runtime, oc_env, "sd2-replica-b", backend="postgresql",
        database=database, pg_cluster=cluster,
        conf_extra=cluster_conf, env_extra=cluster_env)
    cleanup.add("stop replica A", _stop_instance_best_effort, replica_a)
    cleanup.add("stop replica B", _stop_instance_best_effort, replica_b)

    # The Task-T host fixture: the dispatch target that counts logical starts.
    run_id = unique_workflow_id("sd2")
    host_name = f"e2e-sd2-host-{run_id}"
    driver_dir = spawned.HERE.parent / "evidence" / "orchestration-center" / "driver-runs"
    driver = HostDriver(
        oc_env.driver_python,
        host_name=host_name,
        port=free_port(),
        claims_path=driver_dir / f"sd2-{run_id}-claims.json",
        records_path=driver_dir / f"sd2-{run_id}-records.jsonl",
        state_path=driver_dir / f"sd2-{run_id}-state.json",
        log_path=driver_dir / f"sd2-{run_id}-driver.log",
        env=driver_env(oc_env, OPENAN_CENTER_DISPATCH_KEY=oc_env.dispatch_key),
        center_url=replica_a.base_url,
        registry_url=oc_env.registry_base_url,
        spool_dir=str(driver_dir / f"sd2-{run_id}-spool"),
    )
    driver.wait_healthy()
    cleanup.add("shut down host driver", _driver_shut_down_best_effort, driver)
    card = host_card(host_name, driver.base_url + "/a2a")
    registry_client.delete_card(card["provider"]["organization"], card["name"])
    res = registry_client.register_cards([card])
    assert res.status in (200, 201), f"register host card: HTTP {res.status}"
    cleanup.add("deregister host card", _deregister_card_best_effort,
                registry_client, card)

    # Step 1: sign in through replica A; the same SQL-backed session reads the
    # workflow through replica B.
    client_a, effective_password = spawned.login_admin(
        replica_a, center_runtime.admin_password, label="replica A")
    psop = host_owned_selfloop_psop(f"e2e-sd2-{run_id}", host=host_name)
    res = client_a.create_workflow(psop)
    assert res.status == 201, f"create workflow via A: HTTP {res.status}: {res.body[:300]}"
    psop_id = psop["id"]

    client_b = OcClient(replica_b.base_url)
    client_b.token = client_a.token
    res = client_b.get_workflow(psop_id)
    assert res.status == 200, \
        f"replica B rejected the SQL-backed session: HTTP {res.status}: {res.body[:200]}"
    assert ((res.json or {}).get("data") or {}).get("id") == psop_id, \
        "replica B did not see the workflow saved through replica A"

    mint = client_a.mint_external_token("admin", effective_password)
    assert mint.status == 200, f"token: HTTP {mint.status}"
    account_token = (mint.json or {}).get("access_token")

    # Step 2: the unkeyed cluster entry point refuses with 428 and nothing
    # is dispatched; a fresh key yields one job identity.
    execute_path = f"/api/v1/orchestrate/execute/{psop_id}"
    auth = [f"Authorization: Bearer {account_token}"]
    unkeyed = request("GET", replica_a.base_url + execute_path,
                      headers=auth, timeout=30)
    assert unkeyed.status == 428, \
        f"the unkeyed execute: HTTP {unkeyed.status} (expected 428): {unkeyed.body[:200]}"
    assert "Idempotency-Key" in unkeyed.body, \
        f"the 428 body does not name the required header: {unkeyed.body[:200]}"
    assert driver.records().get("invocations", []) == [], \
        "the refused unkeyed execute dispatched a host task"

    idempotency_key = f"e2e-sd2-{run_id}"
    keyed = request("GET", replica_a.base_url + execute_path,
                    headers=auth + [f"Idempotency-Key: {idempotency_key}"],
                    timeout=240)
    assert keyed.status == 200, \
        f"the keyed execute: HTTP {keyed.status}: {keyed.body[:300]}"
    job_id = keyed.header("x-execution-id")
    assert job_id, "the keyed stream carries no X-Execution-ID header"
    assert keyed.header("x-execution-lifecycle") == "durable", \
        f"unexpected lifecycle header: {keyed.header('x-execution-lifecycle')!r}"
    frames = _sse_frames(keyed.body)
    accepted = [frame for frame in frames if frame.get("type") == "execution_accepted"]
    assert len(accepted) == 1 and accepted[0].get("data", {}).get("execution_id") == job_id, \
        f"the stream does not open with the accepted frame for {job_id}: {accepted!r:.200}"
    types = [frame.get("type") for frame in frames if frame.get("type")]
    assert "complete" in types, \
        f"the keyed run reached no terminal complete event: {types[:12]}; " \
        f"stream tail: {frames[-3:]!r:.600}"
    events_a = _sse_ids(keyed.body)
    assert events_a, "the keyed stream carried no id frames"
    driver_records = _poll_driver(driver, lambda state: state.get("invocations"))
    assert len(driver_records.get("invocations", [])) == 1, \
        f"the host fixture received {len(driver_records.get('invocations', []))} dispatches, expected 1"

    # Step 3: the same key through replica B refers to the same run; the
    # replay resumes after the saved cursor and adds no logical dispatch.
    retry = request("GET", replica_b.base_url + execute_path,
                    headers=auth + [f"Idempotency-Key: {idempotency_key}"],
                    timeout=240)
    assert retry.status == 200, \
        f"the same key through B: HTTP {retry.status}: {retry.body[:300]}"
    assert retry.header("x-execution-id") == job_id, \
        (f"the same key through B yielded a different run identity: "
         f"{retry.header('x-execution-id')!r} != {job_id!r}")
    retry_frames = _sse_frames(retry.body)
    assert any(frame.get("type") == "complete" for frame in retry_frames), \
        "the retry through B did not reach the terminal event"
    assert len(driver.records().get("invocations", [])) == 1, \
        "the retry through B dispatched a second host execution"

    mid_seq = events_a[len(events_a) // 2]
    resume = request("GET", replica_b.base_url + execute_path,
                     headers=auth + [f"Last-Event-ID: {job_id}:{mid_seq}"],
                     timeout=240)
    assert resume.status == 200, \
        f"the cursor resume: HTTP {resume.status}: {resume.body[:300]}"
    resumed_ids = _sse_ids(resume.body)
    expected_ids = [seq for seq in events_a if seq > mid_seq]
    assert resumed_ids == expected_ids, \
        f"the resume delivered {resumed_ids}, expected the events after {mid_seq}: {expected_ids}"
    assert len(driver.records().get("invocations", [])) == 1, \
        "the cursor resume dispatched another host execution"

    # The terminal record is readable through B.
    res = client_b.get_execution_record(job_id)
    assert res.status == 200, \
        f"the durable run record through B: HTTP {res.status}: {res.body[:300]}"
    record = (res.json or {}).get("data") or {}
    assert record.get("status") == "success", \
        f"the shared keyed run did not succeed: {record.get('status')!r}"

    # Step 4: sign out through B revokes the shared session; A rejects it.
    res = client_b.request("POST", "/rest/v1/orchestrate/auth/logout")
    assert res.status == 200, f"logout via B: HTTP {res.status}: {res.body[:200]}"
    revoked = client_a.get_workflow(psop_id)
    assert revoked.status == 401, \
        f"replica A accepted the revoked session: HTTP {revoked.status}"

    # Remove the fixture state through a separate admin session and stop the
    # deployment.
    admin = OcClient(replica_a.base_url)
    admin.login("admin", effective_password)
    res = admin.delete_workflow(psop_id)
    assert res.status == 200, f"delete workflow: HTTP {res.status}: {res.body[:200]}"
    res = admin.delete_execution_record(job_id)
    assert res.status in (200, 404), f"delete run record: HTTP {res.status}"

    problems = driver.shutdown()
    assert not problems, f"driver shutdown problems: {problems}"
    for replica in (replica_a, replica_b):
        problems = replica.stop()
        assert not problems, f"replica stop problems: {problems}"
    cluster.drop_database(database)
    problems = cluster.stop()
    assert not problems, f"cluster stop problems: {problems}"
    _deregister_card_best_effort(registry_client, card)
    assert not [c for c in registry_client.cards() if c.get("name") == host_name], \
        "the host card is still registered"


def _driver_shut_down_best_effort(driver):
    problems = driver.shutdown()
    if problems:
        raise RuntimeError(f"driver shutdown problems: {problems}")


def _poll_driver(driver, predicate, *, timeout=90.0, interval=0.5):
    import time
    deadline = time.monotonic() + timeout
    records = driver.records()
    while time.monotonic() < deadline:
        if predicate(records):
            return records
        time.sleep(interval)
        records = driver.records()
    return records


def _sse_frames(body: str):
    frames = []
    for line in body.splitlines():
        if line.startswith("data:"):
            try:
                frames.append(json.loads(line[5:].strip()))
            except ValueError:
                continue
    return frames


def _sse_ids(body: str):
    ids = []
    for line in body.splitlines():
        if line.startswith("id:"):
            try:
                ids.append(int(line[3:].strip().rsplit(":", 1)[-1]))
            except ValueError:
                continue
    return ids
