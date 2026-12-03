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

"""The 26-winter observation-gate FIT case for orchestration-center.

The function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv, run on disposable
spawned instances (``utils.center``) — one per reporting-auth profile of plan
§6.5:

- OBS-ACCOUNT (``external.auth.mode=user``): the account Bearer both loads
  the PSOP and reports the run under the center-issued reporting source, and
  the authorized internal read path serves the stored raw events;
- OBS-BEARER-OFF (``external.auth.mode=bearer``, no ``OPENAN_EXECUTION_HOSTS``):
  the static query Bearer loads the PSOP (which then exposes no
  ``execution_reporting_source``) but the same credential is refused as a
  report identity with ``INVALID_HOST_CREDENTIAL`` problem+json, and neither
  events nor stream serve the unreported execution id;
- OBS-BEARER-ALLOWLIST (bearer plus one pinned host entry): the public query
  Bearer still cannot substitute for the dedicated report credential, the
  scoped host token is accepted for exactly its pinned PSOP, an
  out-of-allowlist PSOP is refused with ``PSOP_FORBIDDEN``, and the internal
  read path exposes exactly the accepted run;
- OBS-MTLS-OFF (``external.auth.mode=mtls`` over a verified-client TLS
  transport): the client certificate is a valid query credential but a
  certificate-only report attempt is refused with ``INVALID_HOST_CREDENTIAL``;
- OBS-MTLS-ALLOWLIST (the same transport plus the pinned host entry): the
  report is accepted only when the dedicated host Bearer rides the verified
  client-certificate transport.

Every profile answers through the single ingest contract
(``POST /api/v1/execution-events``), so the refusal paths share one
problem+json shape. Deterministic assertions only; the final step of the
case is cleanup (the disposable instances are the "restart without the test
allowlist" — nothing outlives the case).
"""

from __future__ import annotations

import json
from uuid import uuid4

import pytest

from utils import spawned
from utils.http import HttpResult, request
from utils.observation import BATCH_CONTENT_TYPE, complete_run_batch, post_batch, problem_code
from utils.psops import one_step_psop, unique_workflow_id

pytestmark = [
    getattr(pytest.mark, "orchestration-center"),
    getattr(pytest.mark, "with-workload-cluster"),
]

INGEST = "/api/v1/execution-events"
HOST_TOKEN_ENV = "E2E_FC4_HOST_TOKEN"


def _note(message: str):
    import logging
    logging.getLogger("openan-e2e-oc").info("%s", message)


def _stop_instance_best_effort(instance):
    problems = instance.stop()
    if problems:
        raise RuntimeError(f"instance stop problems: {problems}")


def _remove_accepted_run(client, execution_id: str, label: str):
    """The admin removal path deletes the accepted record while its
    disposable instance is still up; the instance disposal then removes
    the case's remaining objects (the workspace never outlives the run)."""
    res = client.delete_execution_record(execution_id)
    assert res.status == 200, \
        f"{label}: delete record {execution_id}: HTTP {res.status}: {res.body[:200]}"
    assert client.get_execution_record(execution_id).status == 404, \
        f"{label}: the removed record {execution_id} is still readable"


def _ingest_cert_only(base_url: str, batch: list, certs) -> HttpResult:
    """One ingest attempt with the mTLS query credential only (no Bearer)."""
    return request(
        "POST", base_url.rstrip("/") + INGEST,
        json_body=batch,
        headers=[f"Content-Type: {BATCH_CONTENT_TYPE}"],
        timeout=60, verify_tls=True, ca_cert=certs.ca,
        client_cert=certs.client_cert, client_key=certs.client_key,
    )


def _publish(client, psop_id: str, label: str):
    res = client.create_workflow(one_step_psop(psop_id))
    assert res.status == 201, f"{label}: publish {psop_id}: HTTP {res.status}: {res.body[:300]}"


def _revision_of(res: HttpResult, label: str) -> tuple[str, dict]:
    assert res.status == 200, f"{label}: public PSOP read: HTTP {res.status}: {res.body[:300]}"
    data = (res.json or {}).get("data") or {}
    revision = data.get("revision")
    assert isinstance(revision, str) and len(revision) == 64, \
        f"{label}: the public read carries no 64-hex revision: {revision!r}"
    return revision, data


def _public_psop(res: HttpResult, label: str) -> dict:
    """The legacy-mode public PSOP read: it answers and never carries a
    reporting source. Observation is disabled without a host allowlist
    (OPENAN_EXECUTION_HOSTS unset), so the product legitimately publishes no
    revision there; the spec pins only the read itself and the absent
    execution_reporting_source."""
    assert res.status == 200, f"{label}: public PSOP read: HTTP {res.status}: {res.body[:300]}"
    data = (res.json or {}).get("data") or {}
    assert not data.get("execution_reporting_source"), \
        f"{label}: the legacy-mode PSOP exposed a reporting source"
    return data


def _expect_identity_refusal(res: HttpResult, label: str):
    """The report identity is refused as one problem+json envelope."""
    assert res.status == 403, \
        f"{label}: the ingest was not refused with 403, got HTTP {res.status}: {res.body[:200]}"
    assert problem_code(res) == "INVALID_HOST_CREDENTIAL", \
        f"{label}: the refusal is not INVALID_HOST_CREDENTIAL: {res.body[:200]}"
    assert "problem+json" in (res.header("content-type") or ""), \
        f"{label}: the refusal is not a problem+json envelope: {res.header('content-type')!r}"


def _assert_run_absent(client, execution_id: str, label: str):
    """Neither the record, the events nor the stream serve the unreported id."""
    assert client.get_execution_record(execution_id).status == 404, \
        f"{label}: a record exists for the refused execution {execution_id}"
    assert client.get_execution_events(execution_id).status == 404, \
        f"{label}: the event route served the refused execution"
    assert client.get_execution_stream(execution_id).status == 404, \
        f"{label}: the stream served the refused execution"


def _assert_run_visible(client, execution_id: str, psop_id: str, revision: str,
                        batch_size: int, label: str):
    """The authorized internal read path serves exactly the accepted run."""
    res = client.get_execution_record(execution_id)
    assert res.status == 200, f"{label}: run detail: HTTP {res.status}: {res.body[:300]}"
    record = (res.json or {}).get("data") or {}
    assert record.get("execution_id") == execution_id, \
        f"{label}: the run detail names another execution: {record.get('execution_id')!r}"
    assert record.get("psop_revision") == revision, \
        f"{label}: the run carries revision {record.get('psop_revision')!r}"
    assert str(record.get("psop_id")) == psop_id, \
        f"{label}: the run names psop {record.get('psop_id')!r}"
    rows = []
    after = 0
    while True:
        page_res = client.get_execution_events(execution_id, after_cursor=after, limit=100)
        assert page_res.status == 200, f"{label}: events: HTTP {page_res.status}"
        page = (page_res.json or {}).get("events") or []
        rows.extend(page)
        after = int((page_res.json or {}).get("next_cursor", after))
        if not page:
            break
    assert len(rows) == batch_size, \
        f"{label}: the store holds {len(rows)} events for the run, expected {batch_size}"


@getattr(pytest.mark, "FIT-orchestration-center-feature-configuration-004")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_feature_configuration_004_gate_replay_by_auth_and_identity(
        center_runtime, oc_env, tls_certs, cleanup):
    """FIT-orchestration-center-feature-configuration-004: report ingestion is gated by the deployment's auth mode and reporting identity."""
    run_id = unique_workflow_id("fc4")

    # ---- Profile 1: OBS-ACCOUNT (user mode, the account identity) ----------
    account = spawned.start_instance(center_runtime, oc_env, "fc4-account",
                                     backend="file")
    cleanup.add("stop account instance", _stop_instance_best_effort, account)
    account_client, account_password = spawned.login_admin(
        account, center_runtime.admin_password, label="fc4-account")
    account_psop = f"e2e-fc4-account-{run_id}"
    _publish(account_client, account_psop, "fc4-account")

    mint = account_client.mint_external_token("admin", account_password)
    assert mint.status == 200, f"fc4-account: token: HTTP {mint.status}: {mint.body[:200]}"
    account_token = (mint.json or {}).get("access_token")
    revision, data = _revision_of(
        account_client.external_get_psop(account_psop, token=account_token),
        "fc4-account")
    reporting_source = data.get("execution_reporting_source")
    assert reporting_source, \
        f"fc4-account: user mode exposed no execution_reporting_source: {data!r:.200}"

    account_run = str(uuid4())
    batch = complete_run_batch(account_run, account_psop, revision,
                               source=reporting_source,
                               reply_text=f"e2e fc4 account reply {run_id}")
    res = post_batch(account.base_url, account_token, batch)
    assert res.status == 200, \
        f"fc4-account: the account report was not accepted: HTTP {res.status}: {res.body[:300]}"
    body = res.json or {}
    assert body.get("accepted") == len(batch) and body.get("duplicates") == 0, \
        f"fc4-account: the acceptance summary is wrong: {body}"
    _assert_run_visible(account_client, account_run, account_psop, revision,
                        len(batch), "fc4-account")
    _remove_accepted_run(account_client, account_run, "fc4-account")

    problems = account.stop()
    assert not problems, "fc4-account: instance stop problems"

    # ---- Profile 2: OBS-BEARER-OFF (static query Bearer, no allowlist) ----
    static_token = f"e2e-fc4-bearer-query-{run_id}-{'k' * 12}"
    bearer_off = spawned.start_instance(
        center_runtime, oc_env, "fc4-bearer-off", backend="file",
        conf_extra={"external.auth.mode": "bearer"},
        env_extra={"ORCH_API_TOKEN": static_token})
    cleanup.add("stop bearer-off instance", _stop_instance_best_effort, bearer_off)
    bearer_client, _ = spawned.login_admin(
        bearer_off, center_runtime.admin_password, label="fc4-bearer-off")
    bearer_psop = f"e2e-fc4-bearer-{run_id}"
    _publish(bearer_client, bearer_psop, "fc4-bearer-off")

    # The refused batch only needs a structurally valid revision: the
    # identity gate rejects the report before the revision is consulted.
    revision = _public_psop(
        bearer_client.external_get_psop(bearer_psop, token=static_token),
        "fc4-bearer-off").get("revision") or "0" * 64

    bearer_run = str(uuid4())
    batch = complete_run_batch(bearer_run, bearer_psop, revision,
                               source="urn:e2e:fc4:reporter",
                               reply_text=f"e2e fc4 bearer reply {run_id}")
    res = post_batch(bearer_off.base_url, static_token, batch)
    _expect_identity_refusal(res, "fc4-bearer-off")
    _assert_run_absent(bearer_client, bearer_run, "fc4-bearer-off")

    problems = bearer_off.stop()
    assert not problems, "fc4-bearer-off: instance stop problems"

    # ---- Profile 3: OBS-BEARER-ALLOWLIST (the pinned host credential) ----
    host_token = f"e2e-fc4-host-report-{run_id}-{'h' * 12}"
    # The report identity must match the product's host-source grammar
    # (urn:openan:host:<id>; _hosts() refuses anything else with a 503).
    host_source = f"urn:openan:host:fc4-host-{run_id}"
    allow_psop = f"e2e-fc4-allow-{run_id}"
    scope_psop = f"e2e-fc4-allow2-{run_id}"
    hosts_map = {host_source: {"token_env": HOST_TOKEN_ENV, "psop_ids": [allow_psop]}}
    bearer_allow = spawned.start_instance(
        center_runtime, oc_env, "fc4-bearer-allow", backend="file",
        conf_extra={"external.auth.mode": "bearer"},
        env_extra={"ORCH_API_TOKEN": static_token,
                   HOST_TOKEN_ENV: host_token,
                   "OPENAN_EXECUTION_HOSTS": json.dumps(hosts_map)})
    cleanup.add("stop bearer-allow instance", _stop_instance_best_effort, bearer_allow)
    allow_client, _ = spawned.login_admin(
        bearer_allow, center_runtime.admin_password, label="fc4-bearer-allow")
    _publish(allow_client, allow_psop, "fc4-bearer-allow")
    _publish(allow_client, scope_psop, "fc4-bearer-allow")

    revision, _ = _revision_of(
        allow_client.external_get_psop(allow_psop, token=static_token),
        "fc4-bearer-allow")
    out_revision, _ = _revision_of(
        allow_client.external_get_psop(scope_psop, token=static_token),
        "fc4-bearer-allow")

    # The public query credential cannot substitute for the report identity.
    allow_run = str(uuid4())
    batch = complete_run_batch(allow_run, allow_psop, revision, source=host_source,
                               reply_text=f"e2e fc4 allowlist reply {run_id}")
    res = post_batch(bearer_allow.base_url, static_token, batch)
    _expect_identity_refusal(res, "fc4-bearer-allow (query credential)")

    # The dedicated host credential reports its pinned PSOP.
    res = post_batch(bearer_allow.base_url, host_token, batch)
    assert res.status == 200, \
        f"fc4-bearer-allow: the scoped report was not accepted: HTTP {res.status}: {res.body[:300]}"
    assert (res.json or {}).get("accepted") == len(batch), \
        f"fc4-bearer-allow: the acceptance summary is wrong: {res.json}"
    _assert_run_visible(allow_client, allow_run, allow_psop, revision,
                        len(batch), "fc4-bearer-allow")
    _remove_accepted_run(allow_client, allow_run, "fc4-bearer-allow")

    # The same credential cannot report a PSOP outside its pinned scope.
    out_run = str(uuid4())
    out_batch = complete_run_batch(out_run, scope_psop, out_revision,
                                   source=host_source,
                                   reply_text=f"e2e fc4 out-of-scope reply {run_id}")
    res = post_batch(bearer_allow.base_url, host_token, out_batch)
    assert res.status == 403, \
        f"fc4-bearer-allow: the out-of-scope report was not refused: HTTP {res.status}"
    assert problem_code(res) == "PSOP_FORBIDDEN", \
        f"fc4-bearer-allow: the out-of-scope refusal is not PSOP_FORBIDDEN: {res.body[:200]}"
    _assert_run_absent(allow_client, out_run, "fc4-bearer-allow")

    problems = bearer_allow.stop()
    assert not problems, "fc4-bearer-allow: instance stop problems"

    # ---- Profile 4: OBS-MTLS-OFF (certificate query, no allowlist) --------
    mtls_off = spawned.start_instance(
        center_runtime, oc_env, "fc4-mtls-off", backend="file",
        conf_extra={"external.auth.mode": "mtls"},
        tls_certs=tls_certs, enable_https=True, verify_client=True,
        health_ca_cert=tls_certs.ca, health_client_cert=tls_certs.client_cert,
        health_client_key=tls_certs.client_key)
    cleanup.add("stop mtls-off instance", _stop_instance_best_effort, mtls_off)
    mtls_client, _ = spawned.login_admin(
        mtls_off, center_runtime.admin_password, label="fc4-mtls-off",
        verify_tls=True, ca_cert=tls_certs.ca,
        client_cert=tls_certs.client_cert, client_key=tls_certs.client_key)
    mtls_psop = f"e2e-fc4-mtls-{run_id}"
    _publish(mtls_client, mtls_psop, "fc4-mtls-off")

    res = request("GET", mtls_off.base_url + f"/api/v1/orchestrate/psop/{mtls_psop}",
                  verify_tls=True, ca_cert=tls_certs.ca,
                  client_cert=tls_certs.client_cert, client_key=tls_certs.client_key)
    # Observation is disabled in this legacy mode (no host allowlist), so the
    # read carries no revision; the refused batch only needs a syntactically
    # valid one because the identity gate runs first.
    revision = _public_psop(res, "fc4-mtls-off").get("revision") or "0" * 64

    mtls_run = str(uuid4())
    batch = complete_run_batch(mtls_run, mtls_psop, revision,
                               source="urn:e2e:fc4:mtls-reporter",
                               reply_text=f"e2e fc4 mtls reply {run_id}")
    res = _ingest_cert_only(mtls_off.base_url, batch, tls_certs)
    _expect_identity_refusal(res, "fc4-mtls-off")
    _assert_run_absent(mtls_client, mtls_run, "fc4-mtls-off")

    problems = mtls_off.stop()
    assert not problems, "fc4-mtls-off: instance stop problems"

    # ---- Profile 5: OBS-MTLS-ALLOWLIST (cert + pinned host credential) ----
    mtls_allow_psop = f"e2e-fc4-mtls-allow-{run_id}"
    mtls_source = f"urn:openan:host:fc4-mtls-host-{run_id}"
    hosts_map = {mtls_source: {"token_env": HOST_TOKEN_ENV,
                               "psop_ids": [mtls_allow_psop]}}
    mtls_allow = spawned.start_instance(
        center_runtime, oc_env, "fc4-mtls-allow", backend="file",
        conf_extra={"external.auth.mode": "mtls"},
        env_extra={HOST_TOKEN_ENV: host_token,
                   "OPENAN_EXECUTION_HOSTS": json.dumps(hosts_map)},
        tls_certs=tls_certs, enable_https=True, verify_client=True,
        health_ca_cert=tls_certs.ca, health_client_cert=tls_certs.client_cert,
        health_client_key=tls_certs.client_key)
    cleanup.add("stop mtls-allow instance", _stop_instance_best_effort, mtls_allow)
    mtls_allow_client, _ = spawned.login_admin(
        mtls_allow, center_runtime.admin_password, label="fc4-mtls-allow",
        verify_tls=True, ca_cert=tls_certs.ca,
        client_cert=tls_certs.client_cert, client_key=tls_certs.client_key)
    _publish(mtls_allow_client, mtls_allow_psop, "fc4-mtls-allow")

    res = request("GET", mtls_allow.base_url + f"/api/v1/orchestrate/psop/{mtls_allow_psop}",
                  verify_tls=True, ca_cert=tls_certs.ca,
                  client_cert=tls_certs.client_cert, client_key=tls_certs.client_key)
    revision, _ = _revision_of(res, "fc4-mtls-allow")

    mtls_allow_run = str(uuid4())
    batch = complete_run_batch(mtls_allow_run, mtls_allow_psop, revision,
                               source=mtls_source,
                               reply_text=f"e2e fc4 mtls-allow reply {run_id}")
    # The certificate alone is still only a query credential.
    res = _ingest_cert_only(mtls_allow.base_url, batch, tls_certs)
    _expect_identity_refusal(res, "fc4-mtls-allow (certificate alone)")
    # The dedicated host Bearer rides the verified client-certificate transport.
    res = post_batch(mtls_allow.base_url, host_token, batch,
                     verify_tls=True, ca_cert=tls_certs.ca,
                     client_cert=tls_certs.client_cert,
                     client_key=tls_certs.client_key)
    assert res.status == 200, \
        f"fc4-mtls-allow: the mtls report was not accepted: HTTP {res.status}: {res.body[:300]}"
    _assert_run_visible(mtls_allow_client, mtls_allow_run, mtls_allow_psop, revision,
                        len(batch), "fc4-mtls-allow")
    _remove_accepted_run(mtls_allow_client, mtls_allow_run, "fc4-mtls-allow")

    problems = mtls_allow.stop()
    assert not problems, "fc4-mtls-allow: instance stop problems"
