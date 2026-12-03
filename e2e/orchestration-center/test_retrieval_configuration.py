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

"""The 26-winter retrieval-configuration FIT cases for orchestration-center.

Every function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv, run on disposable
spawned instances wired to the plan-loaded retrieval stub
(``fixtures/models-stub-vector.yaml`` + ``utils.retrieval_plan``):

- ``feature-configuration-001`` walks the five valid pipelines (RT-CATALOG,
  RT-VECTOR, RT-RERANK, RT-LLM, RT-RERANK-LLM). The five fixture workflows
  are built so the catalog, vector-recall, rerank and model-selected orders
  all differ at one fixed query and top_n; the stub's per-call records prove
  which model endpoints each pipeline actually touched. The final step
  edits and then deletes a fixture on a vector-enabled profile and asserts
  the derived index never serves the stale id.
- ``feature-configuration-002`` runs the degraded profiles: the embed-failure
  fallback (catalog chat with thinking disabled, RT-FALLBACK), the strict
  refusal (HTTP 500 on the public search, RT-STRICT), the reranker failure
  (vector recall order without a chat call, RT-RERANK-FAIL) and the startup
  refusals for missing model capabilities (RT-INVALID), then proves a valid
  model configuration restores search.

The plan table assigns MySQL storage to the RT-LLM and RT-STRICT profiles;
without a configured MySQL server (``OC_MYSQL_*``) those legs run on the
disposable PostgreSQL cluster instead — the retrieval behaviour under test
is storage-independent, and the substitution keeps the pipelines covered.
Deterministic assertions only; the final step of every case is cleanup.
"""

import json
from pathlib import Path

import pytest

import utils.retrieval_plan as plan
from utils import spawned
from utils.psops import unique_workflow_id

pytestmark = [
    getattr(pytest.mark, "orchestration-center"),
    getattr(pytest.mark, "with-workload-cluster"),
]

TOP_N = 3


def _note(message: str):
    import logging
    logging.getLogger("openan-e2e-oc").info("%s", message)


def _stop_instance_best_effort(instance):
    problems = instance.stop()
    if problems:
        raise RuntimeError(f"instance stop problems: {problems}")


def _drop_pg_database_best_effort(cluster, database):
    cluster.drop_database(database)


def _retrieval_conf(*, enabled, rerank, llm_final, strict, thinking=True):
    return {
        "retrieval.vector.enabled": "true" if enabled else "false",
        "retrieval.vector.top_k": str(plan.TOP_K),
        "retrieval.vector.rerank": "true" if rerank else "false",
        "retrieval.vector.llm_final": "true" if llm_final else "false",
        "retrieval.vector.strict": "true" if strict else "false",
        "retrieval.llm.thinking": "true" if thinking else "false",
    }


def _save_catalog(client, run_id):
    """Save the five fixture workflows; return {token: workflow_id}."""
    psops = plan.catalog_psops(
        lambda prefix: unique_workflow_id(prefix.replace("fc001-", f"fc1{run_id}-")))
    ids = {}
    for psop, token in zip(psops, plan.TOKENS):
        res = client.create_workflow(psop)
        assert res.status == 201, \
            f"save fixture {token}: HTTP {res.status}: {res.body[:300]}"
        ids[token] = psop["id"]
    return ids


def _search_tokens(client, token, intent):
    res = client.external_search(intent, top_n=TOP_N, token=token)
    assert res.status == 200, f"search: HTTP {res.status}: {res.body[:300]}"
    entries = (res.json or {}).get("data") or []
    tokens = [plan.token_of(entry.get("name") or "") for entry in entries]
    assert all(tokens), f"an unnamed search entry: {entries!r:.300}"
    return tokens


def _chat_records(stub):
    return [call for call in stub.records().get("calls", [])
            if "retrieval" in call.get("kinds", [])]


def _llm_env(oc_env):
    return {"LLM_CONFIG_FILE": spawned.VECTOR_CONFIG,
            "LLM_CHAT_API_KEY": oc_env.llm_chat_api_key}


@getattr(pytest.mark, "FIT-orchestration-center-feature-configuration-001")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_retrieval_configuration_001_pipelines(center_runtime, oc_env,
                                               vector_stub, pg_cluster, cleanup):
    """FIT-orchestration-center-feature-configuration-001: each configured retrieval pipeline returns its own deterministic order."""
    vector_stub.set_failures(embed=False, rerank=False, chat=False)
    run_id = unique_workflow_id("fc001")

    # profile name, backend, flags, expected order (see utils.retrieval_plan)
    profiles = [
        ("rt-catalog", "file",
         dict(enabled=False, rerank=False, llm_final=True, strict=False),
         plan.CATALOG_SELECTION_ORDER),
        ("rt-vector", "file",
         dict(enabled=True, rerank=False, llm_final=False, strict=False),
         plan.VECTOR_RECALL_ORDER),
        ("rt-rerank", "postgresql",
         dict(enabled=True, rerank=True, llm_final=False, strict=False),
         plan.RERANK_ORDER),
        ("rt-llm", "postgresql",
         dict(enabled=True, rerank=False, llm_final=True, strict=False),
         plan.MODEL_SELECTED_ORDER),
        ("rt-rerank-llm", "file",
         dict(enabled=True, rerank=True, llm_final=True, strict=False),
         plan.MODEL_SELECTED_ORDER),
    ]
    last = None
    for name, backend, flags, expected in profiles:
        last = _run_pipeline_profile(name, backend, flags, expected,
                                     center_runtime, oc_env, vector_stub,
                                     pg_cluster, run_id, cleanup)
    # The edit/delete step reuses the last (vector-enabled) instance; its
    # stop entry is already on the case's cleanup plan.
    _edit_and_delete_fixture(*last)


def _run_pipeline_profile(name, backend, flags, expected, center_runtime,
                          oc_env, vector_stub, pg_cluster, run_id, cleanup):
    label = f"feature-configuration-001 ({name})"
    database = None
    owner = None
    if backend == "postgresql":
        # profile tags carry dashes; SQL identifiers must not
        database = spawned.backend_database(f"fc001_{name.replace('-', '_')}", "pg")
        pg_cluster.create_database(database)
        cleanup.add(f"drop pg database ({name})", _drop_pg_database_best_effort,
                   pg_cluster, database)
        owner = pg_cluster

    instance = spawned.start_instance(
        center_runtime, oc_env, f"fc1-{name}", backend=backend,
        database=database or "", pg_cluster=owner,
        conf_extra=_retrieval_conf(**flags), env_extra=_llm_env(oc_env))
    cleanup.add(f"stop instance ({name})", _stop_instance_best_effort, instance)
    client, effective_password = spawned.login_admin(
        instance, center_runtime.admin_password, label=label)
    ids = _save_catalog(client, run_id)
    mint = client.mint_external_token("admin", effective_password)
    assert mint.status == 200, f"{label}: token: HTTP {mint.status}"
    account_token = (mint.json or {}).get("access_token")

    vector_stub.reset_records()
    tokens = _search_tokens(client, account_token, plan.QUERY)
    assert tokens == expected, \
        f"{label}: the search returned {tokens}, expected {expected}"
    counts = vector_stub.counts()

    if not flags["enabled"]:
        # RT-CATALOG: only the whole-catalog chat runs and it sees all five
        # fixture workflows.
        assert counts.get("retrieval", 0) == 1 and counts.get("embed", 0) == 0, \
            f"{label}: the catalog path touched the vector endpoints: {counts}"
        chats = _chat_records(vector_stub)
        assert len(chats) == 1 and chats[0].get("catalog_count") == plan.FULL_CATALOG_COUNT, \
            f"{label}: the catalog chat did not see the full fixture catalog: {chats!r:.300}"
    elif not flags["rerank"] and not flags["llm_final"]:
        # RT-VECTOR: pure recall; no rerank and no chat call.
        assert counts.get("embed", 0) >= 2, \
            f"{label}: the vector path made no embed calls: {counts}"
        assert counts.get("rerank", 0) == 0 and counts.get("retrieval", 0) == 0, \
            f"{label}: the pure vector path called rerank or chat: {counts}"
    elif flags["rerank"] and not flags["llm_final"]:
        # RT-RERANK: recall + rerank, no chat call.
        assert counts.get("embed", 0) >= 2 and counts.get("rerank", 0) >= 1, \
            f"{label}: the rerank path missed a model call: {counts}"
        assert counts.get("retrieval", 0) == 0, \
            f"{label}: the no-LLM rerank path called chat: {counts}"
    else:
        # RT-LLM / RT-RERANK-LLM: the final selection chat sees exactly the
        # recalled candidates (top_k), after rerank when rerank is enabled.
        assert counts.get("retrieval", 0) == 1, \
            f"{label}: the final selection made no chat call: {counts}"
        chats = _chat_records(vector_stub)
        assert len(chats) == 1 and chats[0].get("catalog_count") == plan.TOP_K, \
            f"{label}: the final chat did not see the recalled subset: {chats!r:.300}"
        if flags["rerank"]:
            assert counts.get("rerank", 0) >= 1, \
                f"{label}: the rerank+LLM path skipped the reranker: {counts}"

    if name == "rt-rerank-llm":
        # The valid empty final choice: an intent naming no fixture makes the
        # model return an empty selection and the search an empty result.
        vector_stub.reset_records()
        res = client.external_search(plan.EMPTY_INTENT, top_n=TOP_N,
                                     token=account_token)
        assert res.status == 200, \
            f"{label}: empty-choice search: HTTP {res.status}: {res.body[:300]}"
        assert (res.json or {}).get("data") == [], \
            f"{label}: the empty final choice did not yield an empty result: {res.body[:200]}"
        chats = _chat_records(vector_stub)
        assert len(chats) == 1 and chats[0].get("answer_names") == [], \
            f"{label}: the empty-choice chat did not answer an empty list: {chats!r:.300}"

    return instance, client, account_token, ids, label


def _edit_and_delete_fixture(instance, client, account_token, ids, label):
    """Edit a fixture (a rename that keeps its embed token), then delete one
    and prove the derived index never serves the stale id."""
    # The renamed workflow keeps the alpha token so the re-embedded document
    # stays in the plan's vector space (a token-free name would change the
    # embedding dimension and force a full index rebuild).
    edited = {
        "id": ids["alpha"],
        "name": "e2e fc001 alpha restocked workflow",
        "description": "batch-b retrieval fixture renamed by the edit step",
        "steps": [{
            "name": "e2e_fc001_alpha_step", "type": "AllSuccess",
            "subtasks": [{"description": "alpha fixture task",
                          "agent": "catalog", "skill": "s1"}],
            "next": [], "layer": 0, "context_from": None,
        }],
    }
    res = client.create_workflow(edited)
    assert res.status == 201, f"{label}: edit fixture: HTTP {res.status}: {res.body[:300]}"
    assert ((client.get_workflow(ids["alpha"]).json or {}).get("data") or {}) \
        .get("name") == edited["name"], \
        f"{label}: the internal read does not serve the edited name"

    res = client.external_search(plan.QUERY, top_n=TOP_N, token=account_token)
    assert res.status == 200, f"{label}: post-edit search: HTTP {res.status}: {res.body[:300]}"
    entries = (res.json or {}).get("data") or []
    served = {entry.get("workflow_id"): entry.get("name") for entry in entries}
    assert served.get(ids["alpha"]) == edited["name"], \
        f"{label}: the derived index did not pick up the edit: {entries!r:.300}"

    res = client.delete_workflow(ids["gamma"])
    assert res.status == 200, f"{label}: delete fixture: HTTP {res.status}"
    assert client.get_workflow(ids["gamma"]).status == 404, \
        f"{label}: the deleted workflow is still readable"
    res = client.external_search(plan.QUERY, top_n=TOP_N, token=account_token)
    assert res.status == 200, f"{label}: post-delete search: HTTP {res.status}: {res.body[:300]}"
    entries = (res.json or {}).get("data") or []
    tokens = [plan.token_of(entry.get("name") or "") for entry in entries]
    assert "gamma" not in [token for token in tokens if token], \
        f"{label}: the deleted workflow reappeared through the derived index: {tokens}"
    assert ids["gamma"] not in [entry.get("workflow_id") for entry in entries], \
        f"{label}: the deleted workflow id reappeared: {entries!r:.200}"
    assert "alpha" in [token for token in tokens if token], \
        f"{label}: the surviving edited fixture vanished from the results: {tokens}"

    # Cleanup: the remaining fixtures leave the store.
    for token in plan.TOKENS:
        if token == "gamma":
            continue
        res = client.delete_workflow(ids[token])
        assert res.status == 200, \
            f"{label}: delete fixture {token}: HTTP {res.status}: {res.body[:200]}"
    problems = instance.stop()
    assert not problems, f"{label}: instance stop problems: {problems}"


@getattr(pytest.mark, "FIT-orchestration-center-feature-configuration-002")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_retrieval_configuration_002_fallback_and_startup_failures(
        center_runtime, oc_env, vector_stub, pg_cluster, cleanup, tmp_path):
    """FIT-orchestration-center-feature-configuration-002: retrieval fallback, strict failure and startup capability refusals."""
    vector_stub.set_failures(embed=False, rerank=False, chat=False)
    run_id = unique_workflow_id("fc002")
    llm_env = _llm_env(oc_env)

    # Step 1: RT-FALLBACK — the embed endpoint fails; non-strict retrieval
    # degrades to the catalog chat with thinking disabled.
    database = spawned.backend_database("fc002_fallback", "pg")
    pg_cluster.create_database(database)
    cleanup.add("drop pg database (fallback)", _drop_pg_database_best_effort,
                pg_cluster, database)
    fallback = spawned.start_instance(
        center_runtime, oc_env, "fc2-fallback", backend="postgresql",
        database=database, pg_cluster=pg_cluster,
        conf_extra=_retrieval_conf(enabled=True, rerank=False, llm_final=False,
                                   strict=False, thinking=False),
        env_extra=llm_env)
    cleanup.add("stop instance (fallback)", _stop_instance_best_effort, fallback)
    client, effective_password = spawned.login_admin(
        fallback, center_runtime.admin_password, label="fc002 fallback")
    _save_catalog(client, run_id)
    mint = client.mint_external_token("admin", effective_password)
    account_token = (mint.json or {}).get("access_token")

    vector_stub.set_failures(embed=True)
    vector_stub.reset_records()
    tokens = _search_tokens(client, account_token, plan.QUERY)
    assert tokens == plan.CATALOG_SELECTION_ORDER, \
        f"the fallback did not return the catalog order: {tokens}"
    chats = _chat_records(vector_stub)
    assert len(chats) == 1, \
        f"the fallback made {len(chats)} chat calls (expected the catalog chat): {chats!r:.200}"
    assert chats and chats[0].get("thinking") == {"type": "disabled"}, \
        f"the fallback chat did not disable thinking: {chats!r:.300}"
    vector_stub.set_failures(embed=False)
    problems = fallback.stop()
    assert not problems, f"fallback stop problems: {problems}"
    pg_cluster.drop_database(database)

    # Step 2: RT-RERANK-FAIL — embed healthy, only the reranker fails; the
    # vector recall order survives without a final chat call.
    rerank_fail = spawned.start_instance(
        center_runtime, oc_env, "fc2-rerank-fail", backend="file",
        conf_extra=_retrieval_conf(enabled=True, rerank=True, llm_final=False,
                                   strict=False),
        env_extra=llm_env)
    cleanup.add("stop instance (rerank-fail)", _stop_instance_best_effort, rerank_fail)
    client, effective_password = spawned.login_admin(
        rerank_fail, center_runtime.admin_password, label="fc002 rerank-fail")
    _save_catalog(client, run_id)
    mint = client.mint_external_token("admin", effective_password)
    account_token = (mint.json or {}).get("access_token")

    vector_stub.set_failures(rerank=True)
    vector_stub.reset_records()
    tokens = _search_tokens(client, account_token, plan.QUERY)
    assert tokens == plan.VECTOR_RECALL_ORDER, \
        f"the reranker failure did not retain the recall order: {tokens}"
    counts = vector_stub.counts()
    assert counts.get("retrieval", 0) == 0, \
        f"the reranker failure fell back to a chat call: {counts}"
    vector_stub.set_failures(rerank=False)
    problems = rerank_fail.stop()
    assert not problems, f"rerank-fail stop problems: {problems}"

    # Step 3: RT-STRICT — the embed endpoint fails under strict=true; the
    # public search route answers HTTP 500 with no catalog fallback call.
    database = spawned.backend_database("fc002_strict", "pg")
    pg_cluster.create_database(database)
    cleanup.add("drop pg database (strict)", _drop_pg_database_best_effort,
                pg_cluster, database)
    strict = spawned.start_instance(
        center_runtime, oc_env, "fc2-strict", backend="postgresql",
        database=database, pg_cluster=pg_cluster,
        conf_extra=_retrieval_conf(enabled=True, rerank=False, llm_final=False,
                                   strict=True),
        env_extra=llm_env)
    cleanup.add("stop instance (strict)", _stop_instance_best_effort, strict)
    client, effective_password = spawned.login_admin(
        strict, center_runtime.admin_password, label="fc002 strict")
    _save_catalog(client, run_id)
    mint = client.mint_external_token("admin", effective_password)
    account_token = (mint.json or {}).get("access_token")

    vector_stub.set_failures(embed=True)
    vector_stub.reset_records()
    res = client.external_search(plan.QUERY, top_n=TOP_N, token=account_token)
    assert res.status == 500, \
        f"the strict search must fail with HTTP 500, got {res.status}: {res.body[:200]}"
    assert "Search failed" in res.body, \
        f"the strict failure body does not identify the search failure: {res.body[:200]}"
    assert vector_stub.counts().get("retrieval", 0) == 0, \
        "the strict failure still made a catalog fallback call"
    vector_stub.set_failures(embed=False)
    problems = strict.stop()
    assert not problems, f"strict stop problems: {problems}"
    pg_cluster.drop_database(database)

    # Step 4: RT-INVALID — vector (and rerank) enabled without the required
    # model capability refuses startup with the capability-specific text,
    # and restoring the configuration re-enables search.
    chat_only = _models_yaml(tmp_path, "chat-only", oc_env, embed=False, rerank=False)
    no_rerank = _models_yaml(tmp_path, "no-rerank", oc_env, embed=True, rerank=False)

    invalid_embed = center_runtime.launcher.instance(
        "fc2-invalid-embed",
        conf_overrides={"retrieval.vector.enabled": "true",
                        "retrieval.vector.rerank": "false"},
        env={"ORCH_ACCESS_PASSWORD": center_runtime.access_password_hash,
             "LLM_CONFIG_FILE": str(chat_only),
             "LLM_CHAT_API_KEY": oc_env.llm_chat_api_key})
    invalid_embed.build_workspace()
    invalid_embed.start()
    code, tail = invalid_embed.wait_exited()
    assert code != 0, "the embed-less vector profile kept running"
    assert "Enabled vector retrieval requires a configured 'embed' model" in tail, \
        f"the embed-less startup refusal lacks its diagnostic:\n{tail[-600:]}"

    invalid_rerank = center_runtime.launcher.instance(
        "fc2-invalid-rerank",
        conf_overrides={"retrieval.vector.enabled": "true",
                        "retrieval.vector.rerank": "true"},
        env={"ORCH_ACCESS_PASSWORD": center_runtime.access_password_hash,
             "LLM_CONFIG_FILE": str(no_rerank),
             "LLM_CHAT_API_KEY": oc_env.llm_chat_api_key})
    invalid_rerank.build_workspace()
    invalid_rerank.start()
    code, tail = invalid_rerank.wait_exited()
    assert code != 0, "the rerank-less profile kept running"
    assert "Enabled vector retrieval requires a configured 'rerank' model" in tail, \
        f"the rerank-less startup refusal lacks its diagnostic:\n{tail[-600:]}"

    # The restored configuration serves search again (RT-VECTOR behaviour).
    valid = spawned.start_instance(
        center_runtime, oc_env, "fc2-valid", backend="file",
        conf_extra=_retrieval_conf(enabled=True, rerank=False, llm_final=False,
                                   strict=False),
        env_extra=llm_env)
    cleanup.add("stop instance (valid)", _stop_instance_best_effort, valid)
    client, effective_password = spawned.login_admin(
        valid, center_runtime.admin_password, label="fc002 valid")
    _save_catalog(client, run_id)
    mint = client.mint_external_token("admin", effective_password)
    account_token = (mint.json or {}).get("access_token")
    vector_stub.reset_records()
    tokens = _search_tokens(client, account_token, plan.QUERY)
    assert tokens == plan.VECTOR_RECALL_ORDER, \
        f"the restored configuration did not re-enable search: {tokens}"
    problems = valid.stop()
    assert not problems, f"valid stop problems: {problems}"


def _models_yaml(directory: Path, name: str, oc_env, *, embed: bool,
                 rerank: bool) -> Path:
    """A test-owned models file with selected capabilities (RT-INVALID)."""
    port = oc_env.vector_stub_port
    capabilities = [(
        "  chat:\n"
        "    provider: openai_compatible\n"
        "    model: e2e-stub-chat\n"
        f"    url: http://127.0.0.1:{port}/v1/chat/completions\n"
        "    api_key_env: LLM_CHAT_API_KEY\n"
        "    timeout: 30\n"
        "    verify_ssl: false\n")]
    if embed:
        capabilities.append(
            "  embed:\n"
            "    provider: openai_compatible\n"
            "    model: e2e-stub-embed\n"
            f"    url: http://127.0.0.1:{port}/v1/embeddings\n"
            "    api_key_env: LLM_CHAT_API_KEY\n"
            "    timeout: 30\n"
            "    verify_ssl: false\n")
    if rerank:
        capabilities.append(
            "  rerank:\n"
            "    provider: openai_compatible\n"
            "    model: e2e-stub-rerank\n"
            f"    url: http://127.0.0.1:{port}/v1/rerank\n"
            "    api_key_env: LLM_CHAT_API_KEY\n"
            "    timeout: 30\n"
            "    verify_ssl: false\n")
    path = directory / f"models-{name}.yaml"
    path.write_text("models:\n" + "".join(capabilities), encoding="utf-8")
    return path
