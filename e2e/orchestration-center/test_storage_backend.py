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

"""The 26-winter storage-backend FIT cases for orchestration-center.

Every function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv. Both cases run the
ST-FILE / ST-PG / ST-MY profile matrix on disposable spawned instances
(``utils.center``, the product's own isolated-startup pattern): case 001
persists a generated PSOP, its linked solution package and a sandbox dry-run
across a restart on every backend, with backend-level evidence (SQL rows or
files in the isolated root); case 002 executes a PSOP once from a real
host-side SDK driver, restarts the backend, resumes the observation stream
from a cursor and replays the accepted batch (duplicates only).

MySQL is provided through ``OC_MYSQL_*``; without a configured server the
MySQL leg is skipped with a logged note (the file and PostgreSQL legs still
run). Deterministic assertions only; the final step of every case is cleanup.
"""

import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from utils import mysql_admin, spawned
from utils.drivers import driver_env, run_sdk_driver
from utils.observation import post_batch
from utils.psops import make_card, remote_selfloop_psop, unique_workflow_id

pytestmark = [
    getattr(pytest.mark, "orchestration-center"),
    getattr(pytest.mark, "with-workload-cluster"),
    getattr(pytest.mark, "registry-center"),
    getattr(pytest.mark, "host-agent"),
]

SPG_PACKAGE_DIR = Path("data") / "solution_packages"
# The fixed CloudEvents envelope keys (extra keys are rejected by the ingest).
ENVELOPE_KEYS = ("specversion", "id", "source", "type", "subject", "time",
                 "datacontenttype", "seq", "data")


def _stop_instance_best_effort(instance):
    problems = instance.stop()
    if problems:
        raise RuntimeError(f"instance stop problems: {problems}")


def _drop_pg_database_best_effort(cluster, database):
    cluster.drop_database(database)


def _drop_mysql_database_best_effort(driver_python, mysql, database):
    mysql_admin.drop_database(driver_python, mysql, database)


def _deregister_card_best_effort(registry, card):
    res = registry.delete_card(card["provider"]["organization"], card["name"])
    if res.status not in (200, 201, 204, 404):
        raise RuntimeError(f"DELETE {card['name']} -> HTTP {res.status}")


def _read_all_events(oc, execution_id, *, limit=100, view="raw"):
    """Follow next_cursor until the empty page; return the ordered rows."""
    rows, after = [], 0
    while True:
        res = oc.get_execution_events(execution_id, after_cursor=after,
                                      limit=limit, view=view)
        assert res.status == 200, f"events {view}: HTTP {res.status}: {res.body[:300]}"
        body = res.json or {}
        page = body.get("events") or []
        for row in page:
            if isinstance(row.get("cursor"), str):
                row["cursor"] = int(row["cursor"])
        rows.extend(page)
        next_cursor = int(body.get("next_cursor", after))
        if not page:
            return rows
        after = next_cursor


def _envelope_batch(rows):
    """The original batch, rebuilt from the stored raw events (envelope only)."""
    return [{key: row["event"][key] for key in ENVELOPE_KEYS} for row in rows]


def _sql_rows(cluster, database, statement):
    return cluster.sql(database, statement)


def _workflow_graph(res):
    data = (res.json or {}).get("data") or {}
    return {
        "id": data.get("id"),
        "name": data.get("name"),
        "description": data.get("description"),
        "steps": data.get("steps"),
        "revision": data.get("revision"),
    }


def _listed_package(client, pdf_name):
    res = client.list_solution_packages()
    assert res.status == 200, f"list packages: HTTP {res.status}: {res.body[:300]}"
    for package in (res.json or {}).get("data") or []:
        if package.get("pdf_filename") == pdf_name:
            return package
    return None


def _assert_file_evidence(instance, workflow_id, label):
    """The isolated file-mode root holds the persisted objects."""
    data_dir = Path(instance.data_dir)
    psop_files = list((data_dir / "workflow_storage" / "psop").glob("*"))
    assert psop_files, f"{label}: no PSOP file under the isolated file root"
    reports = list((data_dir / "workflow_storage" / "sandbox" / "reports").glob("*"))
    assert reports, f"{label}: no sandbox report file under the isolated file root"
    packages = list((data_dir / "solution_packages").glob("*"))
    assert packages, f"{label}: no solution package artifact under the isolated file root"


def _assert_sql_evidence(cluster, database, workflow_id, label):
    rows = _sql_rows(cluster, database, "SELECT id FROM psop")
    ids = [row[0] for row in rows]
    assert workflow_id in ids, \
        f"{label}: the PSOP row is absent from the SQL database (rows: {ids})"
    documents = _sql_rows(cluster, database, "SELECT count(*) FROM orchestration_documents")
    assert documents and int(documents[0][0]) >= 1, \
        f"{label}: no documents in the SQL database ({documents!r})"


@getattr(pytest.mark, "FIT-orchestration-center-storage-backend-001")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_storage_backend_001_persist_across_backends(
        center_runtime, oc_env, model_stub, empty_registry, pg_cluster,
        mysql_profile, driver_runtime, cleanup, tmp_path):
    """FIT-orchestration-center-storage-backend-001: PSOP, package and sandbox objects survive a restart on every backend."""
    # The generation needs the deterministic chat stub; every spawned instance
    # gets the same LLM wiring as the shared deployment.
    llm_env = {"LLM_CONFIG_FILE": spawned.STUB_CONFIG,
               "LLM_CHAT_API_KEY": oc_env.llm_chat_api_key}
    registry = empty_registry
    run_id = unique_workflow_id("sb1")
    agent_name = f"e2e-sb1-agent-{run_id}"
    card = make_card(agent_name, f"e2e-sb1-skill-{run_id}")
    # The emptied registry plus this one card make the generation catalog (and
    # therefore the planned graph) deterministic for every backend leg.
    res = registry.register_cards([card])
    assert res.status in (200, 201), f"register card: HTTP {res.status}"
    cleanup.add("deregister card", _deregister_card_best_effort, registry, card)

    # The SPG PDF fixture: a uniquely named copy of the committed IG1526A seed.
    packages = Path(oc_env.oc_repo_path) / SPG_PACKAGE_DIR
    sources = sorted(packages.glob("IG1526A_*.pdf"))
    assert sources, f"no IG1526A solution package PDF under {packages}"
    pdf_copy = tmp_path / f"e2e-sb1-{run_id}.pdf"
    shutil.copyfile(sources[0], pdf_copy)

    backends = [("file", None)]
    backends.append(("postgresql", pg_cluster))
    if mysql_profile:
        backends.append(("mysql", mysql_profile))
    else:
        _note("storage-backend-001: OC_MYSQL_HOST is unset; the ST-MY leg is skipped")

    for backend, backend_owner in backends:
        _run_persistence_leg(backend, backend_owner, center_runtime, oc_env,
                             run_id, str(pdf_copy), llm_env, cleanup)

    # The case-owned card leaves the emptied registry (the fixture restores
    # the original store in teardown even on failure).
    _deregister_card_best_effort(registry, card)
    assert not [c for c in registry.cards() if c.get("name") == agent_name], \
        "the fixture agent card is still registered"


def _run_persistence_leg(backend, backend_owner, center_runtime, oc_env,
                         run_id, pdf_path, llm_env, cleanup):
    label = f"storage-backend-001 ({backend})"
    database = spawned.backend_database("storage_backend_001", backend)
    if backend == "postgresql":
        backend_owner.create_database(database)
        cleanup.add("drop pg database", _drop_pg_database_best_effort,
                    backend_owner, database)
    elif backend == "mysql":
        mysql_admin.create_database(oc_env.driver_python, backend_owner, database)
        cleanup.add("drop mysql database", _drop_mysql_database_best_effort,
                    oc_env.driver_python, backend_owner, database)

    instance = spawned.start_instance(
        center_runtime, oc_env, f"sb1-{backend}", backend=backend,
        database=database, pg_cluster=backend_owner if backend == "postgresql" else None,
        mysql=backend_owner if backend == "mysql" else None,
        env_extra=dict(llm_env))
    cleanup.add(f"stop instance ({backend})", _stop_instance_best_effort, instance)
    client, effective_password = spawned.login_admin(
        instance, center_runtime.admin_password, label=label)

    # Step 1: generate a PSOP from the SPG PDF; the import links the package.
    res = client.generate_psop_pdf(pdf_path, name=f"e2e storage backend {backend} {run_id}")
    assert res.status == 200, f"{label}: generate-psop: HTTP {res.status}: {res.body[:400]}"
    workflow_id = ((res.json or {}).get("data") or {}).get("id")
    assert workflow_id, f"{label}: generation returned no workflow id: {res.body[:300]}"
    package = _listed_package(client, Path(pdf_path).name)
    assert package is not None, f"{label}: the uploaded package is not listed"
    workflow_links = [str(item) for item in (package.get("workflow_ids") or [])]
    assert str(workflow_id) in workflow_links, \
        f"{label}: the package does not link the generated workflow: {package!r:.300}"

    # The published revision for the restart comparison.
    mint = client.mint_external_token("admin", effective_password)
    assert mint.status == 200, f"{label}: token: HTTP {mint.status}: {mint.body[:200]}"
    external_token = (mint.json or {}).get("access_token")
    res = client.external_get_psop(workflow_id, token=external_token)
    assert res.status == 200, f"{label}: public PSOP read: HTTP {res.status}"
    revision = ((res.json or {}).get("data") or {}).get("revision")
    assert isinstance(revision, str) and len(revision) == 64, \
        f"{label}: the public read carries no 64-hex revision: {revision!r}"

    # Step 2: the step-scoped sandbox template and the completed dry run.
    template = {
        "template_id": "T1",
        "workflow_id": workflow_id,
        "step": "e2e_step_one",
        "subtask_index": 0,
        "response_text": "stub {{step_name}}/{{skill}}",
    }
    res = client.put_templates(workflow_id, [template])
    assert res.status in (200, 201), \
        f"{label}: save template: HTTP {res.status}: {res.body[:300]}"
    res = client.run_sandbox(workflow_id, scenario="success", templates=[template])
    # The route answers 202 Accepted (the run is queued; the report is
    # polled through /sandbox/verifications/{id} below).
    assert res.status == 202, \
        f"{label}: sandbox run: HTTP {res.status}: {res.body[:300]}"
    verification_id = ((res.json or {}).get("data") or {}).get("verification_id")
    assert verification_id, f"{label}: no verification id: {res.body[:200]}"
    report_payload = client.wait_for_report(verification_id)
    report = report_payload.get("report") or {}
    assert report.get("verdict") == "pass", \
        f"{label}: the dry run did not pass: {report.get('verdict')!r}"
    assert report.get("workflow_id") == workflow_id, \
        f"{label}: the report names another workflow: {report.get('workflow_id')!r}"
    interactions = report.get("stub_interactions") or []
    assert interactions, f"{label}: the report carries no stub interaction"
    assert interactions[0].get("template_id") == "T1", \
        f"{label}: the run did not use the scoped template: {interactions[0]!r:.200}"
    assert "e2e_step_one" in str(interactions[0].get("response_text") or ""), \
        f"{label}: the template was not rendered for the step: {interactions[0]!r:.200}"

    # Backend evidence before the restart.
    if backend == "file":
        _assert_file_evidence(instance, workflow_id, label)
    else:
        _assert_sql_evidence(backend_owner, database, workflow_id, label)

    # The captured pre-restart state (graph, link, report, template).
    saved_graph = _workflow_graph(client.get_workflow(workflow_id))
    saved_report = client.get_verification(verification_id).json
    saved_templates = client.get_templates(workflow_id).json

    # Step 3: restart on the same backend, reauthenticate, and re-read.
    instance.restart()
    instance.wait_healthy()
    client2, password2 = spawned.login_admin(instance, effective_password, label=label)
    if backend != "file":
        # SQL sessions survive the restart: the pre-restart external token
        # must still authorize (its own documented SQL behaviour).
        res = client2.external_get_psop(workflow_id, token=external_token)
        assert res.status == 200, \
            f"{label}: the SQL session token did not survive the restart: HTTP {res.status}"
    else:
        mint2 = client2.mint_external_token("admin", password2)
        assert mint2.status == 200, f"{label}: re-mint: HTTP {mint2.status}"
        external_token = (mint2.json or {}).get("access_token")

    assert _workflow_graph(client2.get_workflow(workflow_id)) == saved_graph, \
        f"{label}: the saved PSOP graph changed across the restart"
    res = client2.external_get_psop(workflow_id, token=external_token)
    assert res.status == 200, f"{label}: public re-read: HTTP {res.status}"
    data = (res.json or {}).get("data") or {}
    assert data.get("revision") == revision, \
        f"{label}: the published revision changed across the restart"
    package2 = _listed_package(client2, Path(pdf_path).name)
    assert package2 is not None and str(workflow_id) in \
        [str(item) for item in (package2.get("workflow_ids") or [])], \
        f"{label}: the package link did not survive the restart: {package2!r:.200}"
    assert client2.get_verification(verification_id).json == saved_report, \
        f"{label}: the sandbox report changed across the restart"
    assert client2.get_templates(workflow_id).json == saved_templates, \
        f"{label}: the sandbox template changed across the restart"

    # Step 4: remove the test-owned objects and dispose of the backend.
    res = client2.delete_workflow(workflow_id)
    assert res.status == 200, f"{label}: delete workflow: HTTP {res.status}"
    assert client2.get_workflow(workflow_id).status == 404, \
        f"{label}: the workflow is still readable after the delete"
    res = client2.delete_solution_package(Path(pdf_path).name)
    assert res.status == 200, f"{label}: delete package: HTTP {res.status}"
    assert _listed_package(client2, Path(pdf_path).name) is None, \
        f"{label}: the package is still listed after the delete"
    res = client2.delete_verification(verification_id)
    assert res.status == 200, f"{label}: delete verification: HTTP {res.status}"

    problems = instance.stop()
    assert not problems, f"{label}: instance stop problems: {problems}"
    if backend == "postgresql":
        backend_owner.drop_database(database)
    elif backend == "mysql":
        mysql_admin.drop_database(oc_env.driver_python, backend_owner, database)
    # The disposable schema is gone; the workspace stays as case evidence.


@getattr(pytest.mark, "FIT-orchestration-center-storage-backend-002")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_storage_backend_002_replay_after_restart(
        center_runtime, oc_env, pg_cluster, mysql_profile, driver_runtime,
        registry_client, cleanup, tmp_path):
    """FIT-orchestration-center-storage-backend-002: host reports replay as duplicates after a backend restart."""
    run_id = unique_workflow_id("sb2")
    card = make_card("agent-a", "skill-a")
    registry_client.delete_card(card["provider"]["organization"], card["name"])
    res = registry_client.register_cards([card])
    assert res.status in (200, 201), f"register card: HTTP {res.status}"
    cleanup.add("deregister card", _deregister_card_best_effort, registry_client, card)

    backends = [("file", None)]
    backends.append(("postgresql", pg_cluster))
    if mysql_profile:
        backends.append(("mysql", mysql_profile))
    else:
        _note("storage-backend-002: OC_MYSQL_HOST is unset; the ST-MY leg is skipped")

    for backend, backend_owner in backends:
        _run_replay_leg(backend, backend_owner, center_runtime, oc_env,
                        run_id, cleanup, tmp_path)

    _deregister_card_best_effort(registry_client, card)


def _run_replay_leg(backend, backend_owner, center_runtime, oc_env,
                    run_id, cleanup, tmp_path):
    label = f"storage-backend-002 ({backend})"
    database = spawned.backend_database("storage_backend_002", backend)
    if backend == "postgresql":
        backend_owner.create_database(database)
        cleanup.add("drop pg database", _drop_pg_database_best_effort,
                    backend_owner, database)
    elif backend == "mysql":
        mysql_admin.create_database(oc_env.driver_python, backend_owner, database)
        cleanup.add("drop mysql database", _drop_mysql_database_best_effort,
                    oc_env.driver_python, backend_owner, database)

    # external.auth.mode=user (the default) with the account Bearer identity.
    instance = spawned.start_instance(
        center_runtime, oc_env, f"sb2-{backend}", backend=backend,
        database=database, pg_cluster=backend_owner if backend == "postgresql" else None,
        mysql=backend_owner if backend == "mysql" else None)
    cleanup.add(f"stop instance ({backend})", _stop_instance_best_effort, instance)
    client, effective_password = spawned.login_admin(
        instance, center_runtime.admin_password, label=label)

    # A PSOP with one deterministic remote Task-T task plus the merge step.
    psop_id = f"e2e-sb2-{backend}-{run_id}"
    psop = remote_selfloop_psop(psop_id)
    res = client.create_workflow(psop)
    assert res.status == 201, f"{label}: create workflow: HTTP {res.status}: {res.body[:300]}"
    mint = client.mint_external_token("admin", effective_password)
    assert mint.status == 200, f"{label}: token: HTTP {mint.status}"
    account_token = (mint.json or {}).get("access_token")
    res = client.external_get_psop(psop_id, token=account_token)
    assert res.status == 200, f"{label}: public PSOP read: HTTP {res.status}"
    data = (res.json or {}).get("data") or {}
    revision = data.get("revision")
    reporting_source = data.get("execution_reporting_source")
    assert isinstance(revision, str) and len(revision) == 64, \
        f"{label}: no published revision: {revision!r}"
    assert reporting_source, \
        f"{label}: user mode exposed no execution_reporting_source: {data!r:.200}"

    # Step 1: one host-side SDK run against this instance.
    run_dir = tmp_path / f"sb2-{backend}-{run_id}"
    outcome = run_sdk_driver(
        oc_env.driver_python,
        args=["--center-url", instance.base_url,
              "--psop-id", psop_id,
              "--access-token", account_token,
              "--spool", str(run_dir / "spool"),
              "--output", str(run_dir / "outcome.json")],
        log_path=run_dir / "driver.log",
        output_path=run_dir / "outcome.json",
        env=driver_env(oc_env),
    )
    assert outcome.get("ok") is True, f"{label}: driver failed: {outcome}"
    assert outcome["revision"] == revision, \
        f"{label}: the host loaded revision {outcome['revision']!r}, expected {revision!r}"
    assert outcome["delivered"] is True and outcome["complete"] is True, \
        f"{label}: the host run did not complete: {outcome['error']}"
    execution_id = outcome["execution_id"]

    detail_res = client.get_execution_record(execution_id)
    assert detail_res.status == 200, \
        f"{label}: run detail: HTTP {detail_res.status}: {detail_res.body[:300]}"
    detail = (detail_res.json or {}).get("data") or {}
    assert detail.get("psop_revision") == revision, detail
    rows = _read_all_events(client, execution_id)
    starts = [row["event"] for row in rows
              if row["event"]["type"].endswith("execution.started.v1")]
    finishes = [row["event"] for row in rows
                if row["event"]["type"].endswith("execution.finished.v1")]
    assert len(starts) == 1 and len(finishes) == 1, \
        f"{label}: expected one started/finished pair, got {len(starts)}/{len(finishes)}"
    assert finishes[0]["data"]["outcome"] == "succeeded", finishes[0]["data"]

    # Backend evidence: the observation writes landed in the selected backend.
    if backend == "file":
        db_path = Path(instance.data_dir) / spawned.FILE_OBSERVATION_DB
        assert db_path.is_file(), \
            f"{label}: {db_path.name} is absent from the file-mode data root"
        with sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True) as conn:
            count = conn.execute(
                "SELECT count(*) FROM observation_events WHERE run_id = ?",
                (execution_id,)).fetchone()[0]
        assert count == len(rows), \
            f"{label}: the sqlite observation store holds {count} events, expected {len(rows)}"
    else:
        counts = _sql_rows(backend_owner, database,
                           f"SELECT count(*) FROM observation_events WHERE run_id = '{execution_id}'")
        assert counts and int(counts[0][0]) == len(rows), \
            f"{label}: the SQL observation store holds {counts!r} events, expected {len(rows)}"
        runs = _sql_rows(backend_owner, database,
                         f"SELECT revision FROM observation_runs WHERE id = '{execution_id}'")
        assert runs and runs[0][0] == revision, \
            f"{label}: the SQL run row is absent or wrong: {runs!r}"

    saved_detail = detail_res.json
    saved_rows = [dict(row) for row in rows]
    saved_cursors = [row["cursor"] for row in rows]
    mid_cursor = saved_cursors[len(saved_cursors) // 2]

    # Step 2: restart the center on the same backend and reauthenticate.
    instance.restart()
    instance.wait_healthy()
    client2, password2 = spawned.login_admin(instance, effective_password, label=label)
    detail_res2 = client2.get_execution_record(execution_id)
    assert detail_res2.status == 200, \
        f"{label}: post-restart detail: HTTP {detail_res2.status}: {detail_res2.body[:300]}"
    assert (detail_res2.json or {}).get("data", {}).get("psop_revision") == revision, \
        f"{label}: the frozen revision did not survive the restart"
    # Resume the observation stream from the saved cursor.
    res = client2.get_execution_stream(execution_id, last_event_id=str(mid_cursor))
    assert res.status == 200, \
        f"{label}: SSE resume: HTTP {res.status}: {res.body[:300]}"
    resumed_ids = _sse_ids(res.body)
    expected_ids = [cursor for cursor in saved_cursors if cursor > mid_cursor]
    assert resumed_ids == expected_ids, \
        f"{label}: the resumed stream delivered {resumed_ids}, expected {expected_ids}"

    # Step 3: replay the original batch (same ids, same seq, same source).
    if backend == "file":
        # File-mode sessions are in-process: a fresh account credential.
        mint2 = client2.mint_external_token("admin", password2)
        assert mint2.status == 200, f"{label}: re-mint: HTTP {mint2.status}"
        replay_token = (mint2.json or {}).get("access_token")
    else:
        # SQL sessions survive the restart; the original token still works.
        replay_token = account_token
    batch = _envelope_batch(saved_rows)
    assert batch, f"{label}: the captured batch is empty"
    replay = post_batch(instance.base_url, replay_token, batch)
    assert replay.status == 200, \
        f"{label}: replay: HTTP {replay.status}: {replay.body[:300]}"
    body = replay.json or {}
    assert body.get("accepted") == 0 and body.get("duplicates") == len(batch), \
        f"{label}: the replay was not reported as duplicates: {body}"
    # The snapshot and the event order are unchanged.
    assert client2.get_execution_record(execution_id).json == saved_detail, \
        f"{label}: the replay changed the run detail"
    rows_after = _read_all_events(client2, execution_id)
    assert [row["event"] for row in rows_after] == [row["event"] for row in saved_rows], \
        f"{label}: the replay changed the raw event order"
    finishes_after = [row["event"] for row in rows_after
                      if row["event"]["type"].endswith("execution.finished.v1")]
    assert len(finishes_after) == 1, \
        f"{label}: the replay added a terminal event: {len(finishes_after)}"

    # Step 4: remove the fixture and dispose of the backend.
    res = client2.delete_execution_record(execution_id)
    assert res.status == 200, f"{label}: delete record: HTTP {res.status}"
    assert client2.get_execution_record(execution_id).status == 404, \
        f"{label}: the record is still queryable"
    res = client2.delete_workflow(psop_id)
    assert res.status == 200, f"{label}: delete workflow: HTTP {res.status}"
    assert client2.get_workflow(psop_id).status == 404, \
        f"{label}: the workflow is still queryable"

    problems = instance.stop()
    assert not problems, f"{label}: instance stop problems: {problems}"
    if backend == "postgresql":
        backend_owner.drop_database(database)
    elif backend == "mysql":
        mysql_admin.drop_database(oc_env.driver_python, backend_owner, database)


def _sse_ids(body: str):
    ids = []
    for line in body.splitlines():
        if line.startswith("id:"):
            try:
                ids.append(int(line[3:].strip().split(":")[-1]))
            except ValueError:
                continue
    return ids


def _note(message: str):
    # A logged skip note for an optional backend leg (pytest.skip would end
    # the whole case; the case still covers the available backends).
    import logging
    logging.getLogger("openan-e2e-oc").info("%s", message)
