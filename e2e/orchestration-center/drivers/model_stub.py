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

"""Deterministic OpenAI-compatible model stub for the generation/retrieval cases.

Run with any stdlib Python (the pytest process's interpreter is enough)::

    python model_stub.py --port <p> --records <json> [--api-key <secret>]
                         [--plan <json>]

The orchestration center's ``chat`` model is pointed at this server through
``LLM_CONFIG_FILE`` (see ``fixtures/models-stub.yaml`` and
``fixtures/models-stub-vector.yaml``); ``api_key_env`` names
``LLM_CHAT_API_KEY`` on the center process, and the same value is enforced
here so every recorded call also proves the credential path.

Chat routing is purely structural, mirroring ``orchestrate/core/prompts.py``:

- prompts starting ``Generate a PSOP workflow from the supplied`` are the
  PsopGenerator planning calls. The capability catalog embedded between
  ``## Available capabilities`` and ``## PSOP Format Specification`` carries
  one skill token per skill (``s1``, ``s2``, ...; the real ids are already
  replaced by tokens server-side, the ``name`` labels survive). The answer is
  a two-step AllSuccess draft whose tasks reference catalog tokens, never
  server-owned fields. An intent naming ``capability:<skill name>`` markers
  plans exactly those capabilities, so the generated role workflow binds the
  skills the deployed instance registry serves; without markers the first
  two catalog tokens are planned. When the input text carries the marker
  ``invalid-skill-binding``, the draft instead references a token no catalog
  offers (the rejection fixture).
- prompts starting ``As a senior IT operations expert`` are the retrieval
  calls (whole-catalog selection and the vector final selection). The PSOP
  catalog embedded between ``## Available PSOP Workflows`` and ``## Selection
  Criteria`` is filtered to the names that appear in the ``## User Intent``
  text, ordered by their first occurrence there, and the answer is a fenced
  JSON array of names (empty when nothing matches). With a plan loaded, a
  catalog smaller than ``full_catalog_count`` is the vector final selection:
  the answer then names the candidates in REVERSE prompt order, so the
  model-selected order is assertably different from catalog, vector and
  rerank orders.

The ``--plan`` JSON (written by the retrieval-configuration cases) adds the
deterministic vector/rerank fixtures:

- ``query``/``query_vector``: the embedding call whose input equals ``query``
  returns ``query_vector``; every other embedding input is mapped through the
  ``embed_tokens`` table (first token contained in the text wins).
- ``rerank_scores``: token -> score; the reranker answers every document with
  its score, sorted descending (stable, so the caller's order breaks ties).
- ``full_catalog_count``: see the chat routing above.

Endpoints follow the product's ``openai_compatible`` contracts
(``common/llm/config/model_sources.py``): chat ``choices[0].message.content``,
embed ``data[0].embedding`` (input is the raw prompt string), rerank a
top-level ``results`` array of ``{"index", "relevance_score"}``.

Failure injection (the fallback/strict cases):
``POST /__e2e/failures {"embed": true|false, "rerank": ...}`` makes those
endpoints answer HTTP 500 until toggled back; ``POST /__e2e/reset`` clears
every recorded call and counter.

Introspection: ``GET /__e2e/health``, ``GET /__e2e/records`` (per-call log
plus counters), ``POST /__e2e/shutdown``.
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GENERATION_MARKER = "Generate a PSOP workflow from the supplied"
RETRIEVAL_MARKER = "As a senior IT operations expert"
INVALID_BINDING_MARKER = "invalid-skill-binding"
CAPABILITY_MARKER = "capability:"
CHAT_PATH_SUFFIX = "/chat/completions"
EMBED_PATH_SUFFIX = "/embeddings"
RERANK_PATH_SUFFIX = "/rerank"
DEFAULT_VECTOR = [1.0, 0.0, 0.0, 0.0]

_state = {
    "calls": [],
    "counts": {"generation": 0, "retrieval": 0, "unrouted": 0,
               "auth_rejected": 0, "embed": 0, "rerank": 0, "total": 0},
    "failures": {"embed": False, "rerank": False, "chat": False},
}
_lock = threading.Lock()
_records_path = ""
_expected_key = ""
_plan: dict = {}


def _record(call: dict) -> None:
    with _lock:
        _state["calls"].append(call)
        counts = {key: 0 for key in _state["counts"]}
        for entry in _state["calls"]:
            for kind in entry["kinds"]:
                counts[kind] = counts.get(kind, 0) + 1
            if entry.get("bearer_ok") is False:
                counts["auth_rejected"] += 1
            counts["total"] += 1
        _state["counts"] = counts
    if _records_path:
        try:
            with open(_records_path, "w", encoding="utf-8") as handle:
                json.dump(_state, handle, ensure_ascii=False, indent=1)
        except OSError:
            pass


def _section(prompt: str, start: str, end: str) -> str | None:
    """The text between two ``##`` heading lines, or None when absent."""
    lines = prompt.splitlines()
    try:
        begin = next(i for i, line in enumerate(lines) if line.strip() == start)
        stop = next(i for i in range(begin + 1, len(lines)) if lines[i].strip() == end)
    except StopIteration:
        return None
    return "\n".join(lines[begin + 1:stop]).strip()


def _generation_answer(prompt: str) -> str:
    catalog_text = _section(prompt, "## Available capabilities", "## PSOP Format Specification")
    intent_text = _section(prompt, "## User Intent", "## Available capabilities")
    if intent_text is None:
        intent_text = _section(prompt, "## SOP steps", "## Available capabilities") or ""
    if not catalog_text:
        raise ValueError("generation prompt carries no capability catalog")
    catalog = json.loads(catalog_text)
    if not isinstance(catalog, list) or not catalog:
        raise ValueError("capability catalog is not a non-empty list")

    # The catalog's skill "name" fields are the human labels the model sees;
    # the real ids are already replaced by sN tokens server-side. Test intents
    # name the exact capability they want planned (``capability:<name>``), so
    # the generated draft is executable against the deployed instance
    # registry; without markers the first two catalog tokens are planned.
    token_by_name = {}
    ordered_tokens = []
    for entry in catalog:
        for skill in entry.get("skills", []):
            token = skill.get("skill")
            if isinstance(token, str) and token:
                ordered_tokens.append(token)
                name = skill.get("name")
                if isinstance(name, str) and name:
                    token_by_name.setdefault(name, token)
    if not ordered_tokens:
        raise ValueError("capability catalog offers no skill token")

    markers = []
    for chunk in intent_text.split(CAPABILITY_MARKER)[1:]:
        head = chunk.strip().splitlines()[0].strip() if chunk.strip() else ""
        if not head:
            continue
        # Two spellings are accepted: the marker name alone on the line, or
        # the marker name as the first word of a longer sentence (trailing
        # punctuation stripped) -- test intents embed the marker naturally.
        first_word = head.split()[0].rstrip(".,;:!?，。；：！？")
        for name in (head, first_word):
            if name and name in token_by_name and token_by_name[name] not in markers:
                markers.append(token_by_name[name])
                break
    if not markers:
        markers = ordered_tokens[:2]
    while len(markers) < 2:
        markers.append(markers[0])

    draft = {
        "name": "e2e generated draft",
        "description": "deterministic two-step stub draft",
        "steps": [
            {
                "name": "e2e_step_one",
                "type": "AllSuccess",
                "subtasks": [{
                    "description": "stub planned step one",
                    "agent": "catalog",
                    "skill": markers[0],
                }],
                "next": [{"step": "e2e_step_two", "condition": ""}],
                "layer": 0,
                "context_from": None,
            },
            {
                "name": "e2e_step_two",
                "type": "AllSuccess",
                "subtasks": [{
                    "description": "stub planned step two",
                    "agent": "catalog",
                    "skill": markers[1],
                }],
                "next": [],
                "layer": 1,
                "context_from": None,
            },
        ],
    }
    if INVALID_BINDING_MARKER in intent_text:
        # The rejection fixture: a token no catalog offers. Deterministic on
        # every retry because the marker lives in the input, not the suffix.
        draft["steps"][0]["subtasks"][0]["skill"] = "s-bogus-token"
    return json.dumps(draft, ensure_ascii=False)


def _retrieval_answer(prompt: str) -> tuple[str, dict]:
    intent_text = _section(prompt, "## User Intent", "## Available PSOP Workflows") or ""
    catalog_text = _section(prompt, "## Available PSOP Workflows", "## Selection Criteria")
    if not catalog_text:
        raise ValueError("retrieval prompt carries no PSOP catalog")
    catalog = json.loads(catalog_text)
    lowered = intent_text.lower()

    tokens = list((_plan.get("embed_tokens") or {}).keys())
    matched: list[tuple[int, str]] = []
    if tokens:
        # Plan mode: fixture names embed one token each and the intent uses
        # the bare tokens, so match on the token's position in the intent.
        for entry in catalog:
            name = entry.get("name") if isinstance(entry, dict) else None
            if not isinstance(name, str):
                continue
            for token in tokens:
                if token in name and token in lowered:
                    matched.append((lowered.index(token), name))
                    break
    else:
        for entry in catalog:
            name = entry.get("name")
            if isinstance(name, str) and name and name.lower() in lowered:
                matched.append((lowered.index(name.lower()), name))
    matched.sort()
    names = [name for _, name in matched]

    full_count = _plan.get("full_catalog_count")
    if full_count is not None and isinstance(catalog, list) and len(catalog) < int(full_count):
        # The vector final selection: the offered field is narrower than the
        # whole catalog, and this model's stated preference deliberately runs
        # opposite to the prompt order so the profile orders all differ.
        names = list(reversed(names))
    extra = {"catalog_count": len(catalog) if isinstance(catalog, list) else 0,
              "answer_names": list(names)}
    return "```json\n" + json.dumps(names, ensure_ascii=False) + "\n```", extra


def _route(prompt: str) -> tuple[str, str, dict]:
    if prompt.startswith(GENERATION_MARKER):
        answer = _generation_answer(prompt)
        return "generation", answer, {}
    if prompt.startswith(RETRIEVAL_MARKER):
        answer, extra = _retrieval_answer(prompt)
        return "retrieval", answer, extra
    return "unrouted", "[]", {}


def _embed_vector(text: str) -> list[float]:
    if _plan.get("query") is not None and text.strip() == str(_plan["query"]).strip():
        return [float(v) for v in _plan.get("query_vector") or DEFAULT_VECTOR]
    if (_plan.get("empty_intent") is not None
            and text.strip() == str(_plan["empty_intent"]).strip()):
        # The empty-choice intent: recalls fixtures without naming any of
        # them, so the final selection answers an empty list.
        return [float(v) for v in _plan.get("empty_query_vector") or DEFAULT_VECTOR]
    for token, vector in (_plan.get("embed_tokens") or {}).items():
        if token in text:
            return [float(v) for v in vector]
    return DEFAULT_VECTOR


def _rerank_result(documents: list) -> list[dict]:
    scores = _plan.get("rerank_scores") or {}
    entries = []
    for index, document in enumerate(documents):
        text = document if isinstance(document, str) else json.dumps(document, ensure_ascii=False)
        score = 0.0
        for token, value in scores.items():
            if token in text:
                score = float(value)
                break
        entries.append({"index": index, "relevance_score": score})
    entries.sort(key=lambda item: (-item["relevance_score"], item["index"]))
    return entries


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003 - quiet stdlib logging
        pass

    # ---- introspection ---------------------------------------------------

    def _json(self, status: int, payload) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    def _bearer_ok(self) -> bool:
        if not _expected_key:
            return True
        header = self.headers.get("Authorization") or ""
        return header == f"Bearer {_expected_key}"

    def do_GET(self):
        if self.path == "/__e2e/health":
            self._json(200, {"ok": True})
            return
        if self.path == "/__e2e/records":
            with _lock:
                snapshot = json.loads(json.dumps(_state))
            self._json(200, snapshot)
            return
        self._json(404, {"error": "not found"})

    def do_POST(self):
        if self.path == "/__e2e/shutdown":
            self._json(200, {"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        if self.path == "/__e2e/failures":
            payload = self._body()
            with _lock:
                for key in ("embed", "rerank", "chat"):
                    if key in payload:
                        _state["failures"][key] = bool(payload[key])
                snapshot = dict(_state["failures"])
            self._json(200, {"failures": snapshot})
            return
        if self.path == "/__e2e/reset":
            with _lock:
                _state["calls"].clear()
                for key in _state["counts"]:
                    _state["counts"][key] = 0
            self._json(200, {"ok": True})
            return

        with _lock:
            failures = dict(_state["failures"])

        try:
            payload = self._body()
        except ValueError as exc:
            self._json(400, {"error": {"message": f"malformed request: {exc}",
                                        "type": "invalid_request_error"}})
            return
        if not self._bearer_ok():
            _record({"ts": time.time(), "path": self.path, "kinds": ["auth_rejected"],
                     "bearer_ok": False, "prompt_head": ""})
            self._json(401, {"error": {"message": "invalid api key",
                                       "type": "invalid_request_error"}})
            return

        try:
            if EMBED_PATH_SUFFIX in self.path:
                if failures.get("embed"):
                    self._json(500, {"error": {"message": "injected embed failure",
                                               "type": "server_error"}})
                    return
                text = payload.get("input")
                if not isinstance(text, str):
                    text = " ".join(str(item) for item in (text or []))
                vector = _embed_vector(text)
                _record({"ts": time.time(), "path": self.path, "kinds": ["embed"],
                         "bearer_ok": True, "input_head": text[:160]})
                self._json(200, {
                    "object": "embedding.list",
                    "model": payload.get("model") or "e2e-stub-embed",
                    "data": [{"object": "embedding", "index": 0, "embedding": vector}],
                    "usage": {"prompt_tokens": 0, "total_tokens": 0},
                })
                return
            if RERANK_PATH_SUFFIX in self.path:
                if failures.get("rerank"):
                    self._json(500, {"error": {"message": "injected rerank failure",
                                               "type": "server_error"}})
                    return
                documents = payload.get("documents")
                if not isinstance(documents, list):
                    raise ValueError("rerank request carries no documents list")
                results = _rerank_result(documents)
                _record({"ts": time.time(), "path": self.path, "kinds": ["rerank"],
                         "bearer_ok": True, "query_head": str(payload.get("query"))[:160],
                         "doc_count": len(documents)})
                self._json(200, {"model": payload.get("model") or "e2e-stub-rerank",
                                 "results": results})
                return
            if CHAT_PATH_SUFFIX in self.path:
                if failures.get("chat"):
                    self._json(500, {"error": {"message": "injected chat failure",
                                               "type": "server_error"}})
                    return
                prompt = (payload.get("messages") or [{}])[0].get("content") or ""
                kind, answer, extra = _route(prompt)
            else:
                self._json(404, {"error": {"message": f"unknown path {self.path}"}})
                return
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            self._json(400, {"error": {"message": f"malformed chat request: {exc}",
                                       "type": "invalid_request_error"}})
            return
        record = {"ts": time.time(), "path": self.path, "kinds": [kind],
                  "bearer_ok": True, "prompt_head": prompt[:160],
                  "thinking": (payload.get("thinking") or None)}
        record.update(extra)
        _record(record)
        self._json(200, {
            "id": "chatcmpl-e2e-stub",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": payload.get("model") or "e2e-stub-chat",
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": answer},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        })


def main() -> int:
    global _records_path, _expected_key, _plan
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18993)
    parser.add_argument("--records", required=True)
    parser.add_argument("--api-key", default="")
    parser.add_argument("--plan", default="", help="JSON file with the vector/rerank fixtures")
    args = parser.parse_args()
    _records_path = args.records
    _expected_key = args.api_key
    if args.plan:
        with open(args.plan, encoding="utf-8") as handle:
            _plan = json.load(handle)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.serve_forever(poll_interval=0.25)
    server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
