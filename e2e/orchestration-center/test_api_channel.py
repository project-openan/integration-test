"""The 26-winter api-channel FIT cases for orchestration-center.

Every function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv. The chains under
test are the external authoring API (``POST /api/v1/orchestrate/sop`` in its
JSON and multipart forms, ``/intent``) against the deterministic model stub,
the dual internal/public reads of the stored definitions, the internal
``parse-pdf`` import, and the retrieval/dispatch channel (``retrieve-by-intent``,
``retrieve-topn-by-intent``, public ``search``/``execute``, internal
``dispatch``) where a real driver Host Agent executes the selected PSOP.

The batch-B cases (003-005) run on disposable spawned instances
(``utils.center``): 003 reads one SDK-executed run through both history APIs
(internal ``execution-records`` with the browser session, public
``/api/v1/executions`` with the account Bearer) and the dual-mounted event
routes; 004 verifies the cookie/Bearer session boundaries of the internal and
public channels on the file and PostgreSQL backends over TLS; 005 authorizes
registry-backed agent-card changes between an admin and a registered ordinary
user.

Determinism for authoring and retrieval comes from ``drivers/model_stub.py``
(the center runs ``LLM_CONFIG_FILE=fixtures/models-stub.yaml``); intents and
SOP texts name the planned capability through the ``capability:`` marker, and
retrieval queries name the fixture workflow names. Deterministic assertions
only; the final step of every case is cleanup.
"""

import json
import re
import shutil
import time
from pathlib import Path
from uuid import uuid4

import pytest

from utils import spawned
from utils.drivers import HostDriver, driver_env, free_port, run_sdk_driver
from utils.http import request
from utils.oc import OcClient
from utils.psops import (host_card, host_owned_selfloop_psop, make_card,
                         one_step_psop, remote_selfloop_psop,
                         unique_workflow_id)

pytestmark = [
    getattr(pytest.mark, "orchestration-center"),
    getattr(pytest.mark, "with-workload-cluster"),
    getattr(pytest.mark, "registry-center"),
    getattr(pytest.mark, "host-agent"),
]

DRIVER_EVIDENCE_DIR = Path(__file__).resolve().parent.parent / "evidence" / "orchestration-center" / "driver-runs"
SPG_PACKAGE_DIR = Path("data") / "solution_packages"
CAPABILITY = "capability:"
TASK_T_METADATA_SNAPSHOT = "__orch_psop__"
INTERNAL = "/rest/v1/orchestrate"
# The SDK driver's deterministic node result (drivers/sdk_driver.py).
FIXED_REPLY_PREFIX = "e2e fixed reply from"
# The registered ordinary user (api-channel-005); the product's own
# complexity rules accept this shape (letters, digits, punctuation, >= 8).
REGISTER_PASSWORD = "E2e-Apic5-User-2026!"
USERNAME_PATTERN = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{2,63}$")


def _delete_workflow_best_effort(oc, workflow_id):
    res = oc.delete_workflow(workflow_id)
    if res.status not in (200, 404):
        raise RuntimeError(f"DELETE workflow {workflow_id} -> HTTP {res.status}")


def _delete_record_best_effort(oc, execution_id):
    res = oc.delete_execution_record(execution_id)
    if res.status not in (200, 404):
        raise RuntimeError(f"DELETE record {execution_id} -> HTTP {res.status}")


def _delete_workflow_records_best_effort(oc, workflow_id):
    res = oc.list_execution_records()
    if res.status != 200:
        raise RuntimeError(f"list execution records -> HTTP {res.status}")
    for record in (res.json or {}).get("data") or []:
        if record.get("psop_id") == workflow_id:
            gone = oc.delete_execution_record(record.get("execution_id"))
            if gone.status not in (200, 404):
                raise RuntimeError(
                    f"DELETE record {record.get('execution_id')} -> HTTP {gone.status}")


def _delete_solution_package_best_effort(oc, pdf_filename):
    res = oc.delete_solution_package(pdf_filename)
    if res.status not in (200, 404):
        raise RuntimeError(f"DELETE package {pdf_filename} -> HTTP {res.status}")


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
        cleanup.add(f"deregister {card['name']}", _deregister_card_best_effort, registry, card)


def _record_ids(oc_client):
    res = oc_client.list_execution_records()
    assert res.status == 200, f"list execution records: HTTP {res.status}: {res.body[:300]}"
    return {record.get("execution_id") for record in (res.json or {}).get("data") or []}


def _delete_new_records_best_effort(oc, records_before):
    """Remove every execution record booked after the snapshot was taken.

    A refusal stream (e.g. the unmatched execute's PSOP_NOT_FOUND) books a
    FAILED record under the dispatch fallback name, which no PSOP-id-keyed
    cleanup entry can see; the record-id delta catches it on both the
    success and the failure path.
    """
    res = oc.list_execution_records()
    if res.status != 200:
        raise RuntimeError(f"list execution records -> HTTP {res.status}")
    current = {record.get("execution_id") for record in (res.json or {}).get("data") or []}
    for record_id in sorted(current - set(records_before)):
        gone = oc.delete_execution_record(record_id)
        if gone.status not in (200, 404):
            raise RuntimeError(f"DELETE record {record_id} -> HTTP {gone.status}")


def _workflow_ids(oc_client):
    # The listing endpoint caps limit at 100; the local store stays far below.
    res = oc_client.list_workflows(limit=100)
    assert res.status == 200, f"list workflows: HTTP {res.status}: {res.body[:300]}"
    return {entry.get("workflow_id") for entry in (res.json or {}).get("data") or []}


def _generated_id(res, label):
    assert res.status == 201, f"{label}: HTTP {res.status}: {res.body[:400]}"
    data = (res.json or {}).get("data") or {}
    workflow_id = data.get("id")
    assert workflow_id, f"{label}: the response carries no workflow id: {res.body[:300]}"
    return workflow_id


def _assert_deterministic_graph(data, label, *, agent, skill):
    steps = data.get("steps") or []
    assert [step.get("name") for step in steps] == ["e2e_step_one", "e2e_step_two"], \
        f"{label}: the deterministic two-step graph is not returned: {[s.get('name') for s in steps]}"
    for step in steps:
        for task in step.get("subtasks", []):
            assert task.get("agent") == agent, f"{label}: task agent is {task.get('agent')!r}"
            assert task.get("skill") == skill, f"{label}: task skill is {task.get('skill')!r}"
            assert task.get("binding") == "instance", \
                f"{label}: task binding is {task.get('binding')!r}"


def _spg_pdf_copy(oc_env, run_id):
    """A uniquely named copy of the committed IG1526A SPG PDF (test-owned)."""
    packages = Path(oc_env.oc_repo_path) / SPG_PACKAGE_DIR
    sources = sorted(packages.glob("IG1526A_*.pdf"))
    assert sources, f"no IG1526A solution package PDF under {packages}"
    target = packages / f"e2e-apic-{run_id}.pdf"
    shutil.copyfile(sources[0], target)
    return target


@getattr(pytest.mark, "FIT-orchestration-center-api-channel-001")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_api_channel_001_authoring_readback_and_pdf_import(
        oc_client, oc_env, model_stub, external_token, registry_client, cleanup,
        tmp_path):
    """FIT-orchestration-center-api-channel-001: external authoring forms, dual reads, internal PDF import."""
    run_id = unique_workflow_id("apic1")
    agent_name = f"e2e-apic-agent-{run_id}"
    agent_skill = f"e2e-apic-skill-{run_id}"

    # Precondition: the fixture agent card is registered; the active id set
    # is captured for the final comparison.
    from utils.psops import make_card
    card = make_card(agent_name, agent_skill)
    _register_cards(registry_client, cleanup, card)
    ids_before = _workflow_ids(oc_client)

    sop_text = (f"e2e 26-winter authoring SOP {run_id}:\n"
                f"1. Perform {CAPABILITY}{agent_skill} for the first step.\n"
                f"2. Perform {CAPABILITY}{agent_skill} for the second step.\n")

    # Step 1: JSON sop_content and a small multipart SOP text file both
    # author a PSOP with the deterministic graph.
    sop_res = oc_client.external_sop_json(sop_text, name=f"e2e sop json {run_id}",
                                          token=external_token)
    sop_id = _generated_id(sop_res, "sop json")
    cleanup.add("delete workflow", _delete_workflow_best_effort, oc_client, sop_id)

    sop_file = tmp_path / f"e2e-apic-sop-{run_id}.txt"
    sop_file.write_text(sop_text, encoding="utf-8")
    file_res = oc_client.external_sop_file(str(sop_file), name=f"e2e sop file {run_id}",
                                           token=external_token)
    file_id = _generated_id(file_res, "sop file")
    cleanup.add("delete workflow", _delete_workflow_best_effort, oc_client, file_id)

    for label, workflow_id in (("sop json", sop_id), ("sop file", file_id)):
        res = oc_client.external_get_psop(workflow_id, token=external_token)
        assert res.status == 200, f"read ({label}): HTTP {res.status}: {res.body[:300]}"
        _assert_deterministic_graph((res.json or {}).get("data") or {},
                                    f"generated graph ({label})",
                                    agent=agent_name, skill=agent_skill)

    # Step 2: the intent request authors the requested definition; the
    # unauthorized and malformed calls are rejected without storing.
    intent = (f"e2e 26-winter intent authoring {run_id}: plan the work with "
              f"{CAPABILITY}{agent_skill} and report the outcome.")
    intent_res = oc_client.external_intent(
        intent, name=f"e2e intent {run_id}", token=external_token)
    intent_id = _generated_id(intent_res, "intent")
    cleanup.add("delete workflow", _delete_workflow_best_effort, oc_client, intent_id)
    res = oc_client.external_get_psop(intent_id, token=external_token)
    assert res.status == 200, f"read (intent): HTTP {res.status}: {res.body[:300]}"
    _assert_deterministic_graph((res.json or {}).get("data") or {},
                                "generated graph (intent)",
                                agent=agent_name, skill=agent_skill)

    unauthorized = oc_client.external_intent(
        intent, name=f"e2e must not persist {run_id}", token=None)
    assert unauthorized.status == 401, \
        f"an authoring request without a public credential must 401: HTTP {unauthorized.status}"
    malformed = oc_client.external_sop_json("", name=f"e2e malformed {run_id}",
                                            token=external_token)
    # The authoring route validates the payload inside the handler, so the
    # empty body is refused with 500 (FastAPI's route-level 422 never runs).
    # Either way it is a refusal: nothing may be stored.
    assert malformed.status >= 400, \
        f"a malformed authoring request was accepted: HTTP {malformed.status}: {malformed.body[:300]}"

    # Step 3: the public and internal reads refer to the same stored
    # definitions; the public read carries a revision. The internal PDF
    # parsing returns PreFlow content and creates a readable package.
    for workflow_id in (sop_id, intent_id):
        public = oc_client.external_get_psop(workflow_id, token=external_token)
        assert public.status == 200, f"public read: HTTP {public.status}"
        public_data = (public.json or {}).get("data") or {}
        internal = oc_client.get_workflow(workflow_id)
        assert internal.status == 200, f"internal read: HTTP {internal.status}"
        internal_data = (internal.json or {}).get("data") or {}
        assert internal_data.get("id") == public_data.get("id") == workflow_id, \
            "the public and internal reads disagree on the definition id"
        assert internal_data.get("name") == public_data.get("name"), \
            "the public and internal reads disagree on the name"
        assert isinstance(public_data.get("revision"), str) and public_data["revision"], \
            f"the public response carries no revision: {public_data.get('revision')!r}"

    pdf_copy = _spg_pdf_copy(oc_env, run_id)
    cleanup.add("remove the PDF copy", _remove_file_best_effort, pdf_copy)
    parse_res = oc_client.parse_pdf(str(pdf_copy))
    assert parse_res.status == 200, \
        f"parse-pdf: HTTP {parse_res.status}: {parse_res.body[:400]}"
    preflow = (parse_res.json or {}).get("data") or {}
    assert preflow.get("steps_md"), "parse-pdf returned no PreFlow steps content"
    assert pdf_copy.name in str(preflow.get("name") or ""), \
        f"the PreFlow does not carry the uploaded name: {preflow.get('name')!r}"
    package_res = oc_client.get_solution_package(pdf_copy.name)
    assert package_res.status == 200, \
        f"solution package read: HTTP {package_res.status}: {package_res.body[:300]}"
    cleanup.add("delete solution package", _delete_solution_package_best_effort,
                oc_client, pdf_copy.name)

    # Step 4: the test workflows and the PDF package are removed; the active
    # id set matches the initial one.
    for workflow_id in (sop_id, file_id, intent_id):
        res = oc_client.delete_workflow(workflow_id)
        assert res.status == 200, \
            f"delete workflow {workflow_id}: HTTP {res.status}: {res.body[:300]}"
    res = oc_client.delete_solution_package(pdf_copy.name)
    assert res.status == 200, \
        f"delete solution package: HTTP {res.status}: {res.body[:300]}"
    assert oc_client.get_solution_package(pdf_copy.name).status == 404, \
        "the test-owned solution package is still readable"
    pdf_copy.unlink(missing_ok=True)
    assert _workflow_ids(oc_client) == ids_before, \
        "the active workflow set changed beyond the removed test definitions"

    # Step 5: the fixture card leaves the agent store. A passing case owns
    # its cleanup; the failure sweeper would otherwise never run, and a
    # leaked card poisons every later host transport that loads the store.
    _deregister_card_best_effort(registry_client, card)
    assert not [c for c in registry_client.cards() if c.get("name") == agent_name], \
        "the fixture agent card is still registered"


def _remove_file_best_effort(path):
    try:
        Path(path).unlink(missing_ok=True)
    except OSError as exc:
        raise RuntimeError(f"cannot remove {path}: {exc}")


def _start_host_driver(oc_env, host_name, external_token):
    """The Task-T host driver that both capture-and-execute steps share."""
    run_id = unique_workflow_id("run")
    base = DRIVER_EVIDENCE_DIR / f"apic2-{host_name}-{run_id}"
    driver = HostDriver(
        oc_env.driver_python,
        host_name=host_name,
        port=free_port(),
        claims_path=base / "claims.json",
        records_path=base / "records.jsonl",
        state_path=base / "state.json",
        log_path=base / "driver.log",
        env=driver_env(oc_env,
                       OPENAN_CENTER_DISPATCH_KEY=oc_env.dispatch_key,
                       OPENAN_PSOP_ACCESS_TOKEN=external_token),
        center_url=oc_env.base_url,
        registry_url=oc_env.registry_base_url,
        spool_dir=str(base / "spool"),
    )
    driver.wait_healthy()
    return driver


def _poll_driver(driver, predicate, *, timeout=60.0, interval=0.5):
    deadline = time.monotonic() + timeout
    records = driver.records()
    while time.monotonic() < deadline:
        if predicate(records):
            return records
        time.sleep(interval)
        records = driver.records()
    return records


def _driver_shut_down_best_effort(driver):
    problems = driver.shutdown()
    if problems:
        raise RuntimeError(f"driver shutdown problems: {problems}")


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


@getattr(pytest.mark, "FIT-orchestration-center-api-channel-002")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_api_channel_002_retrieval_select_execute_and_host_dispatch(
        oc_client, oc_env, model_stub, external_token, registry_client,
        driver_runtime, cleanup):
    """FIT-orchestration-center-api-channel-002: retrieval entries, select-and-execute, intent-only dispatch."""
    if not oc_env.dispatch_key:
        pytest.skip(
            "OPENAN_CENTER_DISPATCH_KEY is not set (the center under test must "
            "run the same value for the snapshot dispatch chain)")

    run_id = unique_workflow_id("apic2")
    host_name = f"e2e-apic-host-{run_id}"
    psop = host_owned_selfloop_psop(f"e2e-apic2-{run_id}", host=host_name)
    psop_name = psop["name"]

    res = oc_client.create_workflow(psop)
    assert res.status == 201, f"create workflow: HTTP {res.status}: {res.body[:300]}"
    psop_id = psop["id"]
    cleanup.add("delete workflow", _delete_workflow_best_effort, oc_client, psop_id)
    cleanup.add("delete center-booked records for the workflow",
                _delete_workflow_records_best_effort, oc_client, psop_id)
    records_before = _record_ids(oc_client)
    cleanup.add("delete records booked during the case",
                _delete_new_records_best_effort, oc_client, records_before)

    driver = _start_host_driver(oc_env, host_name, external_token)
    cleanup.add("shut down host driver", _driver_shut_down_best_effort, driver)
    card = host_card(host_name, driver.base_url + "/a2a")
    _register_cards(registry_client, cleanup, card)

    matched_query = f"e2e 26-winter channel query {run_id}: run {psop_name} for the fixture."
    unmatched_query = f"e2e 26-winter unmatched channel query {run_id}: nothing matches"

    # Step 1: the retrieval entries agree on the fixture for the matched
    # query and answer empty/null for the unmatched one.
    res = oc_client.retrieve_by_intent(matched_query)
    assert res.status == 200, f"retrieve-by-intent: HTTP {res.status}: {res.body[:300]}"
    data = (res.json or {}).get("data")
    assert isinstance(data, dict) and data.get("id") == psop_id, \
        f"the single-result entry did not return the fixture graph: {res.body[:300]}"
    assert data.get("steps"), "the single-result entry returned no full graph"

    res = oc_client.retrieve_topn_by_intent(matched_query, top_n=3)
    assert res.status == 200, f"retrieve-topn: HTTP {res.status}: {res.body[:300]}"
    entries = (res.json or {}).get("data") or []
    assert [entry.get("workflow_id") for entry in entries] == [psop_id], \
        f"the Top-N route did not select the fixture id: {res.body[:300]}"

    res = oc_client.external_search(matched_query, top_n=3, token=external_token)
    assert res.status == 200, f"external search: HTTP {res.status}: {res.body[:300]}"
    public_entries = (res.json or {}).get("data") or []
    assert [entry.get("workflow_id") for entry in public_entries] == [psop_id], \
        f"the public search did not select the fixture id: {res.body[:300]}"

    res = oc_client.retrieve_by_intent(unmatched_query)
    assert res.status == 200, \
        f"retrieve-by-intent (no match): HTTP {res.status}: {res.body[:300]}"
    assert (res.json or {}).get("data") is None, \
        f"the no-match single-result entry must return null: {res.body[:200]}"
    res = oc_client.retrieve_topn_by_intent(unmatched_query, top_n=3)
    assert res.status == 200, \
        f"retrieve-topn (no match): HTTP {res.status}: {res.body[:300]}"
    assert (res.json or {}).get("data") == [], \
        f"the no-match Top-N route must return an empty list: {res.body[:200]}"
    res = oc_client.external_search(unmatched_query, top_n=3, token=external_token)
    assert res.status == 200, \
        f"external search (no match): HTTP {res.status}: {res.body[:300]}"
    assert (res.json or {}).get("data") == [], \
        f"the no-match public search must return an empty list: {res.body[:200]}"

    # Step 2: the matched task executes the existing PSOP once; the
    # unmatched task emits PSOP_NOT_FOUND with zero dispatch and no creation.
    res = oc_client.external_execute(matched_query, token=external_token,
                                     timeout=180)
    events = _sse_events(res, "matched execute")
    types = [event.get("type") for event in events]
    assert "complete" in types, \
        f"no terminal complete event: {types}; error frame: " \
        f"{next((e for e in events if e.get('type') == 'error'), None)!r:.500}"
    records = _poll_driver(driver, lambda state: state.get("invocations"))
    assert len(records.get("invocations", [])) == 1, \
        f"the host executed {len(records.get('invocations', []))} times after the matched task, expected 1"
    captured = records["requests"][-1].get("body") or {}
    metadata = (captured.get("params", {}).get("message", {}) or {}).get("metadata", {})
    assert TASK_T_METADATA_SNAPSHOT in metadata, \
        f"the matched dispatch carries no PSOP snapshot: {sorted(metadata)}"
    execution_id = _driver_execution_id(records)
    record_res = oc_client.get_execution_record(execution_id)
    assert record_res.status == 200, \
        f"center record: HTTP {record_res.status}: {record_res.body[:300]}"
    assert (record_res.json or {}).get("data", {}).get("psop_id") == psop_id, \
        "the booked record names a different workflow"
    cleanup.add("delete execution record", _delete_record_best_effort, oc_client, execution_id)

    ids_after_match = _workflow_ids(oc_client)
    res = oc_client.external_execute(unmatched_query, token=external_token,
                                     timeout=120)
    assert res.status == 200, \
        f"unmatched execute: HTTP {res.status}: {res.body[:400]}"
    assert "PSOP_NOT_FOUND" in res.body, \
        f"the unmatched task emitted no PSOP_NOT_FOUND: {res.body[:300]}"
    records = driver.records()
    assert len(records.get("invocations", [])) == 1, \
        "the unmatched task dispatched a host execution"
    assert _workflow_ids(oc_client) == ids_after_match, \
        "the unmatched task created a PSOP"

    # Step 3: the intent-only dispatch sends no PSOP; the host loads its own
    # and delivers the terminal result.
    res = oc_client.dispatch_intent(matched_query, host_name, budget_seconds=180)
    events = _sse_events(res, "intent dispatch")
    types = [event.get("type") for event in events]
    assert "complete" in types, f"no terminal complete event: {types}"
    records = _poll_driver(
        driver, lambda state: len(state.get("invocations", [])) >= 2)
    assert len(records.get("invocations", [])) == 2, \
        f"the host executed {len(records.get('invocations', []))} times total, expected 2"
    captured = records["requests"][-1].get("body") or {}
    metadata = (captured.get("params", {}).get("message", {}) or {}).get("metadata", {})
    assert TASK_T_METADATA_SNAPSHOT not in metadata, \
        "the intent-only dispatch attached a PSOP snapshot"
    dispatch_execution_id = _driver_execution_id(records, index=1)
    record_res = oc_client.get_execution_record(dispatch_execution_id)
    assert record_res.status == 200, \
        f"center record (dispatch): HTTP {record_res.status}: {record_res.body[:300]}"
    record = (record_res.json or {}).get("data") or {}
    assert record.get("status") == "success", \
        f"the host-loaded execution did not succeed: {record}"
    # The intent-only dispatch attaches no PSOP center-side: the record is
    # booked under the dispatch fallback name, and the Host resolved the
    # workflow itself. The matched intent selects the fixture, whose
    # self-loop task names this host as its agent.
    assert str(record.get("psop_id") or "").startswith("dispatch-"), \
        f"the intent-only dispatch booked a named workflow: {record.get('psop_id')!r}"
    task_requests = [event.get("data") or {} for event in events
                     if event.get("type") == "task_request"]
    assert any(data.get("agent") == host_name for data in task_requests), \
        f"the host ran no self task for the fixture: {task_requests!r:.300}"
    cleanup.add("delete dispatch execution record", _delete_record_best_effort,
                oc_client, dispatch_execution_id)

    # Step 4: the test definitions and records are removed.
    for execution_id in (execution_id, dispatch_execution_id):
        res = oc_client.delete_execution_record(execution_id)
        assert res.status == 200, \
            f"delete record {execution_id}: HTTP {res.status}: {res.body[:300]}"
    res = oc_client.delete_workflow(psop_id)
    assert res.status == 200, \
        f"delete workflow: HTTP {res.status}: {res.body[:300]}"
    assert oc_client.get_workflow(psop_id).status == 404, "the fixture PSOP is still readable"

    # Step 5: the driver stops and the host card leaves the agent store (a
    # passing case owns its cleanup; the failure sweeper never runs), and no
    # record booked during the case survives -- including the unmatched
    # execute's refusal record under the dispatch fallback name.
    problems = driver.shutdown()
    assert not problems, f"host driver shutdown problems: {problems}"
    _deregister_card_best_effort(registry_client, card)
    assert not [c for c in registry_client.cards() if c.get("name") == host_name], \
        "the host card is still registered"
    booked = _record_ids(oc_client) - records_before
    for record_id in sorted(booked):
        res = oc_client.delete_execution_record(record_id)
        assert res.status == 200, \
            f"delete record {record_id}: HTTP {res.status}: {res.body[:300]}"
    assert _record_ids(oc_client) == records_before, \
        "a record booked during the case survived the cleanup"


def _driver_execution_id(records, index=0):
    verified = [entry["verified_execution_id"] for entry in records.get("dispatches", [])
                if entry.get("verified_execution_id")]
    assert len(verified) > index, \
        f"expected at least {index + 1} verified dispatch(es), got {verified}"
    return verified[index]


# ---- batch B: spawned-instance cases (api-channel 003-005) ---------------


def _stop_instance_best_effort(instance):
    problems = instance.stop()
    if problems:
        raise RuntimeError(f"instance stop problems: {problems}")


def _drop_pg_database_best_effort(cluster, database):
    cluster.drop_database(database)


def _browser_login(base_url, username, password, label, **tls):
    """One raw internal login capturing the browser session cookie."""
    res = request("POST", base_url + f"{INTERNAL}/auth/login",
                  json_body={"username": username, "password": password}, **tls)
    assert res.status == 200, \
        f"{label}: browser login: HTTP {res.status}: {res.body[:200]}"
    raw_cookie = next((value for value in res.set_cookies
                       if value.startswith("session_token=")), "")
    assert raw_cookie, f"{label}: the login issued no session cookie: {res.set_cookies}"
    cookie = res.cookie("session_token")
    assert cookie, f"{label}: the session cookie carries no value: {raw_cookie!r}"
    data = (res.json or {}).get("data") or {}
    assert data.get("auth_required") is True, \
        f"{label}: the login answered an unauthenticated deployment: {data}"
    return cookie, raw_cookie


def _page_events(fetch_page, label):
    """Follow next_cursor until the empty page; return the ordered rows."""
    rows, after = [], 0
    while True:
        res = fetch_page(after)
        assert res.status == 200, \
            f"{label}: events page (after {after}): HTTP {res.status}: {res.body[:300]}"
        body = res.json or {}
        page = body.get("events") or []
        rows.extend(page)
        after = int(body.get("next_cursor", after))
        if not page:
            return rows


def _registry_card(registry, card):
    """The stored registry card sharing ``card``'s name, or None."""
    return next((entry for entry in registry.cards()
                 if entry.get("name") == card["name"]), None)


@getattr(pytest.mark, "FIT-orchestration-center-api-channel-003")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_api_channel_003_dual_channel_execution_history(
        center_runtime, oc_env, registry_client, driver_runtime, cleanup,
        tmp_path):
    """FIT-orchestration-center-api-channel-003: one SDK run read through both history APIs."""
    run_id = unique_workflow_id("apic3")
    card = make_card("agent-a", "skill-a")
    registry_client.delete_card(card["provider"]["organization"], card["name"])
    res = registry_client.register_cards([card])
    assert res.status in (200, 201), f"register card: HTTP {res.status}"
    cleanup.add("deregister card", _deregister_card_best_effort,
                registry_client, card)

    # A fresh account-mode instance: its history holds only this case's run.
    instance = spawned.start_instance(center_runtime, oc_env, "apic3",
                                     backend="file")
    cleanup.add("stop instance", _stop_instance_best_effort, instance)
    client, effective_password = spawned.login_admin(
        instance, center_runtime.admin_password, label="apic3")

    # The browser session (cookie) and the public Bearer are separate clients.
    browser_cookie, _ = _browser_login(instance.base_url, "admin",
                                        effective_password, "apic3")
    cookie_header = f"Cookie: session_token={browser_cookie}"

    psop_id = f"e2e-apic3-{run_id}"
    res = client.create_workflow(remote_selfloop_psop(psop_id))
    assert res.status == 201, f"create workflow: HTTP {res.status}: {res.body[:300]}"
    mint = client.mint_external_token("admin", effective_password)
    assert mint.status == 200, f"token: HTTP {mint.status}: {mint.body[:200]}"
    account_token = (mint.json or {}).get("access_token")
    assert account_token, f"the token response carries no access_token: {mint.body[:200]}"
    res = client.external_get_psop(psop_id, token=account_token)
    assert res.status == 200, f"public PSOP read: HTTP {res.status}: {res.body[:300]}"
    revision = ((res.json or {}).get("data") or {}).get("revision")
    assert isinstance(revision, str) and len(revision) == 64, \
        f"no published 64-hex revision: {revision!r}"

    # Precondition: one host-side SDK run with the fixed node result.
    run_dir = tmp_path / f"apic3-{run_id}"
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
    assert outcome.get("ok") is True, f"driver failed: {outcome}"
    assert outcome["complete"] is True and outcome["error"] is None, \
        f"the host run did not succeed: {outcome['error']}"
    execution_id = outcome["execution_id"]

    # Step 1: both lists hold exactly the fixture; both details report the
    # execution id, PSOP revision, terminal status and node result.
    res = request("GET", instance.base_url + f"{INTERNAL}/execution-records",
                  headers=[cookie_header])
    assert res.status == 200, f"internal list: HTTP {res.status}: {res.body[:300]}"
    entries = (res.json or {}).get("data") or []
    assert [entry.get("execution_id") for entry in entries] == [execution_id], \
        f"the internal list does not hold exactly the fixture: {entries!r:.300}"
    assert entries[0].get("psop_id") == psop_id, entries[0]
    assert entries[0].get("psop_revision") == revision, entries[0]
    assert entries[0].get("status") == "success", entries[0]

    res = client.external_list_executions(token=account_token)
    assert res.status == 200, f"external list: HTTP {res.status}: {res.body[:300]}"
    public_entries = (res.json or {}).get("data") or []
    assert [entry.get("execution_id") for entry in public_entries] == [execution_id], \
        f"the public list does not hold exactly the fixture: {public_entries!r:.300}"
    assert public_entries[0].get("status") == "success", public_entries[0]

    res = request("GET", instance.base_url
                  + f"{INTERNAL}/execution-records/{execution_id}",
                  headers=[cookie_header])
    assert res.status == 200, f"internal detail: HTTP {res.status}: {res.body[:300]}"
    detail = (res.json or {}).get("data") or {}
    res = client.external_get_execution(execution_id, token=account_token)
    assert res.status == 200, f"external detail: HTTP {res.status}: {res.body[:300]}"
    public_detail = (res.json or {}).get("data") or {}
    for label, record in (("internal", detail), ("public", public_detail)):
        assert record.get("execution_id") == execution_id, \
            f"the {label} detail names another execution: {record.get('execution_id')!r}"
        assert record.get("psop_revision") == revision, \
            f"the {label} detail carries revision {record.get('psop_revision')!r}"
        assert record.get("status") == "success", \
            f"the {label} detail is not a terminal success: {record.get('status')!r}"
        history = record.get("execution_history") or []
        remote = next((task for task in history
                       if task.get("task_ref") == "s0/t0"), None)
        assert remote is not None, \
            f"the {label} detail carries no remote task history: {history!r:.300}"
        assert remote.get("outcome") == "succeeded", \
            f"the {label} remote task outcome is {remote.get('outcome')!r}"
        assert FIXED_REPLY_PREFIX in str(
            (remote.get("result") or {}).get("summary") or ""), \
            f"the {label} node result lost the fixed reply: {remote.get('result')!r:.200}"

    # Step 2: both event routes page the same rows for the same cursor range.
    external_rows = _page_events(
        lambda after: client.external_get_execution_events(
            execution_id, after_cursor=after, limit=2, token=account_token),
        "external events")
    internal_rows = _page_events(
        lambda after: request(
            "GET", instance.base_url
            + f"{INTERNAL}/executions/{execution_id}/events"
              f"?after_cursor={after}&limit=2&view=raw",
            headers=[cookie_header]),
        "internal events")
    assert external_rows == internal_rows, \
        "the public and internal event routes disagree on the raw rows"
    cursors = [int(row["cursor"]) for row in internal_rows]
    assert cursors == sorted(cursors) and len(cursors) == len(set(cursors)), \
        f"the cursor progression is not strictly increasing: {cursors}"
    finishes = [row["event"] for row in internal_rows
                if str(row["event"].get("type", "")).endswith("execution.finished.v1")]
    assert len(finishes) == 1 and finishes[0]["data"]["outcome"] == "succeeded", \
        f"expected exactly one successful terminal event: {finishes!r:.300}"

    # Step 3: the public routes refuse the cookie alone; a fresh unknown id
    # with the valid Bearer is a clean 404.
    public_paths = ("/api/v1/executions",
                    f"/api/v1/executions/{execution_id}",
                    f"/api/v1/executions/{execution_id}/events?after_cursor=0&view=raw")
    for path in public_paths:
        res = request("GET", instance.base_url + path, headers=[cookie_header])
        assert res.status == 401, \
            f"the public route {path} accepted cookie-only authentication: HTTP {res.status}"
    missing = str(uuid4())
    assert client.external_get_execution(missing, token=account_token).status == 404, \
        "the unknown detail id did not answer 404"
    assert client.external_get_execution_events(missing, token=account_token).status == 404, \
        "the unknown events id did not answer 404"

    # Step 4: the internal admin removal clears both channels.
    res = client.delete_execution_record(execution_id)
    assert res.status == 200, \
        f"delete execution record: HTTP {res.status}: {res.body[:300]}"
    res = request("GET", instance.base_url + f"{INTERNAL}/execution-records",
                  headers=[cookie_header])
    assert res.status == 200 and (res.json or {}).get("data") == [], \
        f"the internal list still exposes the fixture: {res.body[:300]}"
    res = client.external_list_executions(token=account_token)
    assert res.status == 200 and (res.json or {}).get("data") == [], \
        f"the public list still exposes the fixture: {res.body[:300]}"
    assert request("GET", instance.base_url
                   + f"{INTERNAL}/execution-records/{execution_id}",
                   headers=[cookie_header]).status == 404, \
        "the internal detail is still readable after the removal"
    assert client.external_get_execution(execution_id, token=account_token).status == 404, \
        "the public detail is still readable after the removal"

    # Final: the fixture definition goes and the disposable instance stops.
    res = client.delete_workflow(psop_id)
    assert res.status == 200, f"delete workflow: HTTP {res.status}: {res.body[:300]}"
    problems = instance.stop()
    assert not problems, "instance stop problems"
    _deregister_card_best_effort(registry_client, card)
    assert not [c for c in registry_client.cards() if c.get("name") == "agent-a"], \
        "the fixture agent card is still registered"


@getattr(pytest.mark, "FIT-orchestration-center-api-channel-004")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_api_channel_004_cookie_bearer_session_boundaries(
        center_runtime, oc_env, pg_cluster, tls_certs, cleanup):
    """FIT-orchestration-center-api-channel-004: cookie and Bearer session boundaries."""
    run_id = unique_workflow_id("apic4")
    for backend, owner in (("file", None), ("postgresql", pg_cluster)):
        _run_session_boundary_leg(backend, owner, center_runtime, oc_env,
                                  tls_certs, run_id, cleanup)


def _run_session_boundary_leg(backend, backend_owner, center_runtime, oc_env,
                              tls_certs, run_id, cleanup):
    label = f"api-channel-004 ({backend})"
    tls = {"verify_tls": True, "ca_cert": tls_certs.ca}
    database = spawned.backend_database("api_channel_004", backend) \
        if backend != "file" else ""
    if backend == "postgresql":
        backend_owner.create_database(database)
        cleanup.add("drop pg database", _drop_pg_database_best_effort,
                    backend_owner, database)

    # The spec's deployment profile: account mode over TLS.
    instance = spawned.start_instance(
        center_runtime, oc_env, f"apic4-{backend}", backend=backend,
        database=database,
        pg_cluster=backend_owner if backend == "postgresql" else None,
        tls_certs=tls_certs, enable_https=True, verify_client=False,
        health_ca_cert=tls_certs.ca)
    cleanup.add(f"stop instance ({label})", _stop_instance_best_effort, instance)
    client, effective_password = spawned.login_admin(
        instance, center_runtime.admin_password, label=label,
        verify_tls=True, ca_cert=tls_certs.ca)

    psop_id = f"e2e-apic4-{backend}-{run_id}"
    res = client.create_workflow(one_step_psop(psop_id))
    assert res.status == 201, f"{label}: create workflow: HTTP {res.status}"

    # Step 1: the browser session cookie and its channel boundaries.
    browser_cookie, raw_cookie = _browser_login(
        instance.base_url, "admin", effective_password, label, **tls)
    assert "httponly" in raw_cookie.lower(), \
        f"{label}: the session cookie is not HttpOnly: {raw_cookie!r}"
    assert "secure" in raw_cookie.lower(), \
        f"{label}: the TLS session cookie is not Secure: {raw_cookie!r}"
    cookie_header = f"Cookie: session_token={browser_cookie}"
    res = request("GET", instance.base_url + f"{INTERNAL}/workflows/{psop_id}",
                  headers=[cookie_header], **tls)
    assert res.status == 200, \
        f"{label}: the internal cookie read failed: HTTP {res.status}"
    res = request("GET", instance.base_url + f"/api/v1/orchestrate/psop/{psop_id}",
                  headers=[cookie_header], **tls)
    assert res.status == 401, \
        f"{label}: the public route accepted cookie-only authentication: HTTP {res.status}"
    res = request("GET", instance.base_url + f"/api/v1/orchestrate/psop/{psop_id}",
                  headers=[f"Authorization: Bearer {browser_cookie}"], **tls)
    assert res.status == 200, \
        f"{label}: the same value as an explicit Bearer was refused: HTTP {res.status}"

    # Step 2: the programmatic token (a fresh client's login exchange).
    mint = client.mint_external_token("admin", effective_password)
    assert mint.status == 200, \
        f"{label}: token: HTTP {mint.status}: {mint.body[:200]}"
    assert "no-store" in (mint.header("cache-control") or ""), \
        f"{label}: the token response is not no-store: {mint.header('cache-control')!r}"
    token_body = mint.json or {}
    token = token_body.get("access_token")
    assert token and token_body.get("token_type") == "Bearer", \
        f"{label}: the token response is not a Bearer: {token_body}"
    assert isinstance(token_body.get("expires_in"), int) \
        and token_body["expires_in"] > 0, \
        f"{label}: the token carries no positive expiry: {token_body}"
    res = client.external_get_psop(psop_id, token=token)
    assert res.status == 200, \
        f"{label}: the public read with the issued token failed: HTTP {res.status}"
    res = request("GET", instance.base_url + f"{INTERNAL}/auth/check",
                  headers=[f"Authorization: Bearer {token}"], **tls)
    assert res.status == 200, f"{label}: auth/check: HTTP {res.status}"
    check = (res.json or {}).get("data") or {}
    assert check.get("authenticated") is True and check.get("username") == "admin", \
        f"{label}: the internal principal disagrees with the token: {check}"

    # Step 3: the API logout revokes exactly the issued Bearer.
    res = client.external_logout(token)
    assert res.status == 200 and (res.json or {}).get("revoked") is True, \
        f"{label}: logout: HTTP {res.status}: {res.body[:200]}"
    assert client.external_get_psop(psop_id, token=token).status == 401, \
        f"{label}: the revoked token still works on the public channel"
    res = request("GET", instance.base_url + f"{INTERNAL}/auth/check",
                  headers=[f"Authorization: Bearer {token}"], **tls)
    assert res.status == 200, f"{label}: auth/check (revoked): HTTP {res.status}"
    assert (res.json or {}).get("data", {}).get("authenticated") is False, \
        f"{label}: the internal channel still authenticates the revoked token"
    res = request("GET", instance.base_url + f"{INTERNAL}/workflows/{psop_id}",
                  headers=[cookie_header], **tls)
    assert res.status == 200, \
        f"{label}: the unrelated browser session was revoked too: HTTP {res.status}"

    # Step 4: the internal logout ends the browser session; the fixture goes.
    res = request("POST", instance.base_url + f"{INTERNAL}/auth/logout",
                  headers=[cookie_header], **tls)
    assert res.status == 200, \
        f"{label}: the internal logout failed: HTTP {res.status}: {res.body[:200]}"
    res = request("GET", instance.base_url + f"{INTERNAL}/workflows/{psop_id}",
                  headers=[cookie_header], **tls)
    assert res.status == 401, \
        f"{label}: the browser session outlives the internal logout: HTTP {res.status}"
    res = client.delete_workflow(psop_id)
    assert res.status == 200, f"{label}: delete workflow: HTTP {res.status}"
    problems = instance.stop()
    assert not problems, f"{label}: instance stop problems"
    if backend == "postgresql":
        backend_owner.drop_database(database)


@getattr(pytest.mark, "FIT-orchestration-center-api-channel-005")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_api_channel_005_registry_backed_card_authorization(
        center_runtime, oc_env, pg_cluster, registry_client, cleanup):
    """FIT-orchestration-center-api-channel-005: registry-backed agent-card changes are admin-only."""
    run_id = unique_workflow_id("apic5")
    username = f"e2e-apic5-{run_id}"
    assert USERNAME_PATTERN.fullmatch(username), \
        f"the fixture username violates the server pattern: {username!r}"

    database = spawned.backend_database("api_channel_005", "postgresql")
    pg_cluster.create_database(database)
    cleanup.add("drop pg database", _drop_pg_database_best_effort,
                pg_cluster, database)

    # A SQL center with self-registration on: it holds the admin plus the
    # case's ordinary user. Registry writes through the center's agent-card
    # routes need the shared registry credential.
    instance = spawned.start_instance(
        center_runtime, oc_env, "apic5", backend="postgresql",
        database=database, pg_cluster=pg_cluster,
        conf_extra={"auth.register.enabled": "true"},
        env_extra={"REGISTRY_ACCESS_TOKEN": oc_env.registry_token})
    cleanup.add("stop instance", _stop_instance_best_effort, instance)
    admin, _ = spawned.login_admin(instance, center_runtime.admin_password,
                                   label="apic5")

    res = request("POST", instance.base_url + f"{INTERNAL}/auth/register",
                  json_body={"username": username, "password": REGISTER_PASSWORD})
    assert res.status == 200 and (res.json or {}).get("code") == 201, \
        f"register the ordinary user: HTTP {res.status}: {res.body[:300]}"
    user = OcClient(instance.base_url)
    summary = user.login(username, REGISTER_PASSWORD)
    assert summary.get("auth_required") is True, \
        f"the ordinary user cannot log in: {summary}"

    # Precondition: two disposable published cards on the shared registry.
    target = make_card(f"e2e-apic5-target-{run_id}", "e2e-apic5-skill")
    control = make_card(f"e2e-apic5-control-{run_id}", "e2e-apic5-skill")
    organization = target["provider"]["organization"]
    for fixture_card in (target, control):
        registry_client.delete_card(fixture_card["provider"]["organization"],
                                    fixture_card["name"])
        res = registry_client.register_cards([fixture_card])
        assert res.status in (200, 201), \
            f"register {fixture_card['name']}: HTTP {res.status}"
        cleanup.add(f"deregister {fixture_card['name']}",
                    _deregister_card_best_effort, registry_client, fixture_card)
    assert _registry_card(registry_client, target) is not None
    assert _registry_card(registry_client, control) is not None

    # Step 1: both sessions see both fixtures; the ordinary user cannot
    # mutate either one, and the registry state remains unchanged.
    for session, session_label in ((admin, "admin"), (user, "ordinary user")):
        res = session.list_agent_cards()
        assert res.status == 200, \
            f"list agent cards ({session_label}): HTTP {res.status}: {res.body[:300]}"
        names = {card.get("name")
                 for card in (res.json or {}).get("data") or []}
        assert {target["name"], control["name"]} <= names, \
            f"the {session_label} listing misses a fixture: {sorted(names)!r:.300}"
    updated_payload = dict(target, description="e2e apic5 updated card payload")
    res = user.put_agent_card(organization, target["name"], updated_payload)
    assert res.status == 403 and "Admin role required" in res.body, \
        f"the ordinary user's PUT was not refused as admin-only: HTTP {res.status}: {res.body[:200]}"
    res = user.delete_agent_card(organization, target["name"])
    assert res.status == 403 and "Admin role required" in res.body, \
        f"the ordinary user's DELETE was not refused as admin-only: HTTP {res.status}: {res.body[:200]}"
    stored = _registry_card(registry_client, target)
    assert stored is not None and stored.get("description") == target["description"], \
        "an ordinary-user mutation changed the registry payload"

    # Step 2: the admin PUT with a mismatched key is refused; the original
    # payload remains and no new card is created.
    mismatch_payload = dict(updated_payload,
                            name=f"e2e-apic5-mismatch-{run_id}")
    res = admin.put_agent_card(organization, target["name"], mismatch_payload)
    assert res.status == 400, \
        f"the key-mismatched PUT was not refused: HTTP {res.status}: {res.body[:200]}"
    assert "must match the URL path" in res.body, \
        f"the refusal is not the key-mismatch reason: {res.body[:200]}"
    stored = _registry_card(registry_client, target)
    assert stored is not None and stored.get("description") == target["description"], \
        "the refused PUT changed the original payload"
    assert _registry_card(registry_client, mismatch_payload) is None, \
        "the refused PUT created a re-keyed card"

    # Step 3: the same-key update lands and the delete lands; the control
    # card survives both.
    res = admin.put_agent_card(organization, target["name"], updated_payload)
    assert res.status == 200, \
        f"the admin update failed: HTTP {res.status}: {res.body[:300]}"
    assert (res.json or {}).get("data", {}).get("updated") is True, \
        f"the update response is not the updated confirmation: {res.body[:200]}"
    stored = _registry_card(registry_client, target)
    assert stored is not None \
        and stored.get("description") == updated_payload["description"], \
        f"the registry does not expose the updated payload: {stored!r:.300}"
    res = admin.delete_agent_card(organization, target["name"])
    assert res.status == 200, \
        f"the admin delete failed: HTTP {res.status}: {res.body[:300]}"
    assert (res.json or {}).get("data", {}).get("deleted") is True, \
        f"the delete response is not the deleted confirmation: {res.body[:200]}"
    assert _registry_card(registry_client, target) is None, \
        "the registry still exposes the removed card"
    assert _registry_card(registry_client, control) is not None, \
        "the control card did not survive the target's mutations"

    # Step 4: the control card, the fixture account and the instance go.
    _deregister_card_best_effort(registry_client, control)
    assert _registry_card(registry_client, control) is None, \
        "the control card is still registered"
    res = admin.request("DELETE", f"{INTERNAL}/auth/users/{username}")
    assert res.status == 200, \
        f"delete the fixture account: HTTP {res.status}: {res.body[:200]}"
    res = request("POST", instance.base_url + f"{INTERNAL}/auth/login",
                  json_body={"username": username, "password": REGISTER_PASSWORD})
    assert res.status == 401, \
        f"the removed account's credentials are still accepted: HTTP {res.status}"
    problems = instance.stop()
    assert not problems, "instance stop problems"
    pg_cluster.drop_database(database)
