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

"""The deterministic retrieval fixture plan for the batch-B pipeline cases.

``feature-configuration-001`` needs a saved PSOP catalog whose catalog,
vector, rerank and model-selected orders all differ while the query and
top_n stay constant. This module is the single source of truth both for the
stub (``--plan``) and for the case's expectations:

- five fixture workflows named after the greek tokens below; every embed
  request carrying a token maps to that token's basis vector;
- the fixed query mentions ``alpha``, ``beta`` and ``gamma`` in this order
  (the catalog-selection order) while ``delta``/``epsilon`` stay unmentioned;
- the query vector's weights define the vector recall order
  (alpha > epsilon > gamma > others), so with ``top_k=3`` the recalled
  candidates are alpha, epsilon, gamma;
- the rerank scores flip that order (gamma > epsilon > alpha);
- the model's final selection among a *recalled subset* deliberately runs
  opposite to the prompt's intent order (the stub reverses it when the
  offered catalog is smaller than ``full_catalog_count``), selecting
  [alpha, gamma];
- the empty-choice intent names no fixture, so the final selection answers
  an empty list and the search returns no results.

The same plan drives ``feature-configuration-002``'s fallback/strict
profiles: they reuse ``QUERY`` (the embed endpoint is made to fail, so the
vector side never completes and the expected result comes from the catalog
or the refusal).
"""

from __future__ import annotations

QUERY = "maintain the e2e alpha then beta then gamma workload"
EMPTY_INTENT = "an unrelated archival question with no fixture overlap"
# The empty-choice query vector: equal weight on every basis dimension, so
# the vector path stays dimension-consistent and recalls fixtures while the
# intent names none of them (the final selection answers an empty list).
EMPTY_QUERY_VECTOR = [0.1, 0.1, 0.1, 0.1, 0.1]
TOP_K = 3
FULL_CATALOG_COUNT = 5

TOKENS = ("alpha", "beta", "gamma", "delta", "epsilon")
DISPLAY = {
    "alpha": "e2e fc001 alpha inventory workflow",
    "beta": "e2e fc001 beta reporting workflow",
    "gamma": "e2e fc001 gamma capacity workflow",
    "delta": "e2e fc001 delta audit workflow",
    "epsilon": "e2e fc001 epsilon billing workflow",
}

# Query vector = weighted sum of the recalled basis vectors (weights chosen
# so the cosine order over orthogonal basis vectors is exactly WEIGHTS).
WEIGHTS = {"alpha": 0.8, "epsilon": 0.6, "gamma": 0.55}
BASIS = {token: [1.0 if index == offset else 0.0 for index in range(len(TOKENS))]
         for offset, token in enumerate(TOKENS)}

RERANK_SCORES = {"gamma": 0.9, "epsilon": 0.8, "alpha": 0.4, "beta": 0.3, "delta": 0.1}

VECTOR_RECALL_ORDER = ["alpha", "epsilon", "gamma"]
RERANK_ORDER = ["gamma", "epsilon", "alpha"]
CATALOG_SELECTION_ORDER = ["alpha", "beta", "gamma"]
# The final selection among a recalled subset returns the intent-matched
# names REVERSED (the stub's narrow-catalog branch), and the query names
# alpha before gamma, so the model-selected order is [gamma, alpha].
MODEL_SELECTED_ORDER = ["gamma", "alpha"]


def stub_plan() -> dict:
    """The JSON handed to ``drivers/model_stub.py --plan``."""
    return {
        "query": QUERY,
        "query_vector": [WEIGHTS.get(token, 0.0) for token in TOKENS],
        "empty_intent": EMPTY_INTENT,
        "empty_query_vector": EMPTY_QUERY_VECTOR,
        "embed_tokens": BASIS,
        "rerank_scores": RERANK_SCORES,
        "full_catalog_count": FULL_CATALOG_COUNT,
    }


def catalog_psops(workflow_id_factory) -> list[dict]:
    """The five saveable PSOPs, one per token, in catalog order."""
    psops = []
    for token in TOKENS:
        psops.append({
            "id": workflow_id_factory(f"fc001-{token}"),
            "name": DISPLAY[token],
            "description": f"batch-b retrieval fixture for the {token} profile",
            "steps": [{
                "name": f"e2e_fc001_{token}_step",
                "type": "AllSuccess",
                "subtasks": [{"description": f"{token} fixture task",
                              "agent": "catalog", "skill": "s1"}],
                "next": [], "layer": 0, "context_from": None,
            }],
        })
    return psops


def token_of(name: str) -> str | None:
    for token in TOKENS:
        if token in name:
            return token
    return None
