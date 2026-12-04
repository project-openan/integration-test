"""Mock LLM client for a2a-t-sdk interface-flow tests.

Implements the ``LLMClient`` protocol's ``structured`` method without touching a
real LLM endpoint: it inspects the ``json_schema.required`` to tell the four LLM
steps apart and returns a canned result for each. Tests only assert the
interface flow (structure, error codes, non-empty fields), never model text.

Every call is recorded with its resolved ``call_type`` and the canned ``result``
returned to the caller step, so the pytest recorder can export the per-step
intermediate data (slots, scenario_code, semantic verdict, params) into the
review CSV.
"""

from __future__ import annotations

import json
from typing import Any

from a2a_t.llm.models import LLMResponse

#: Scenario code recognized by scenario resolution (from the scenario catalog).
SCENARIO_CODE = "ran-energy-saving"

#: Call-type labels recorded per LLM call.
CALL_SLOT_EXTRACTION = "slot_extraction"
CALL_SCENARIO_RECOGNITION = "scenario_recognition"
CALL_CONTENT_SEMANTIC_VALIDATION = "content_semantic_validation"
CALL_SLOT_SEMANTIC_VALIDATION = "slot_semantic_validation"

#: Canned scenario-recognition result ({"matched", "scenario_code", "error_message"}).
DEFAULT_SCENARIO_RESULT: dict[str, Any] = {
    "matched": True,
    "scenario_code": SCENARIO_CODE,
    "error_message": None,
}

#: Canned slot-extraction result for a legal input — every required slot filled.
DEFAULT_SLOT_RESULT: dict[str, Any] = {
    "slots": {
        "operation_type": "Create",
        "task_description": (
            "Based on [Task Object](#task-object) and [Task Context](#task-context), output a "
            "wireless network energy saving plan that achieves the wireless network energy saving "
            "goal defined in [Task Target](#task-target), and return the wireless network energy "
            "saving result in the format defined in [Expected Output](#expected-output)."
        ),
        "task_object": "A2ATestRegion",
        "task_target": None,
        "task_context": 'Energy saving time range: start time "00:00:00", end time "22:00:00"',
        "expected_output": None,
    },
    "slot_errors": [],
}

#: Canned slot-extraction result for an invalid input — reports a constraint violation.
INVALID_SLOT_RESULT: dict[str, Any] = {
    "slots": {
        "operation_type": "Create",
        "task_description": None,
        "task_object": "A2ATestRegion",
        "task_target": None,
        "task_context": None,
        "expected_output": None,
    },
    "slot_errors": [
        {
            "slot_name": "task_context",
            "code": "slot.constraint_violated",
            "facts": {"slot_label": "Cell RAT", "actual": "3G"},
        },
    ],
}

#: Canned semantic-validation result for the slot validator (check_task_prompt) — {"passed", "errors"}.
DEFAULT_SEMANTIC_RESULT: dict[str, Any] = {
    "passed": True,
    "errors": [],
}

#: Canned semantic-validation result for the content validator
#: (validate_task_prompt_and_data_filling) — {"semantic_verdict", "errors", "params"}.
DEFAULT_CONTENT_SEMANTIC_RESULT: dict[str, Any] = {
    "semantic_verdict": True,
    "errors": [],
    "params": {"area": "A2ATestRegion"},
}


class MockLLMClient:
    """Fake LLM client returning canned results per LLM step (no real endpoint)."""

    def __init__(
        self,
        *,
        slot_result: dict[str, Any] | None = None,
        scenario_result: dict[str, Any] | None = None,
        semantic_result: dict[str, Any] | None = None,
        content_semantic_result: dict[str, Any] | None = None,
    ) -> None:
        self.slot_result = slot_result if slot_result is not None else DEFAULT_SLOT_RESULT
        self.scenario_result = scenario_result if scenario_result is not None else DEFAULT_SCENARIO_RESULT
        self.semantic_result = semantic_result if semantic_result is not None else DEFAULT_SEMANTIC_RESULT
        self.content_semantic_result = (
            content_semantic_result if content_semantic_result is not None else DEFAULT_CONTENT_SEMANTIC_RESULT
        )
        self.calls: list[dict[str, Any]] = []

    @staticmethod
    def _call_type(json_schema: dict[str, Any]) -> str:
        """Resolve the LLM step label from the output contract's required keys."""
        required = json_schema.get("required", [])
        if "slots" in required:
            return CALL_SLOT_EXTRACTION
        if "matched" in required:
            return CALL_SCENARIO_RECOGNITION
        if "semantic_verdict" in required:
            return CALL_CONTENT_SEMANTIC_VALIDATION
        return CALL_SLOT_SEMANTIC_VALIDATION

    def structured(
        self,
        *,
        messages: list[dict[str, str]],
        json_schema: dict[str, Any],
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """Return a canned result, chosen by the json_schema's required keys."""
        call_type = self._call_type(json_schema)
        if call_type == CALL_SLOT_EXTRACTION:
            result = self.slot_result
        elif call_type == CALL_SCENARIO_RECOGNITION:
            result = self.scenario_result
        elif call_type == CALL_CONTENT_SEMANTIC_VALIDATION:
            result = self.content_semantic_result
        else:
            result = self.semantic_result
        self.calls.append(
            {
                "call_type": call_type,
                "messages": messages,
                "json_schema": json_schema,
                "result": result,
            }
        )
        return LLMResponse(
            content=json.dumps(result),
            model="mock-model",
            usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            metadata={},
        )

    def calls_of_type(self, call_type: str) -> list[dict[str, Any]]:
        """Return every recorded call of the given ``call_type``."""
        return [call for call in self.calls if call["call_type"] == call_type]

    def last_result_of_type(self, call_type: str) -> dict[str, Any] | None:
        """Return the canned result of the last call of the given ``call_type``, or ``None``."""
        calls = self.calls_of_type(call_type)
        return calls[-1]["result"] if calls else None