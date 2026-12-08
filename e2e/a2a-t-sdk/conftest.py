from __future__ import annotations

import csv
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from a2a_t.client import A2ATClient
from a2a_t.client.prompt_generation.prompt_generation_orchestrator_builder import (
    PromptGenerationOrchestratorBuilder,
)
from a2a_t.server import A2ATServer
from a2a_t.server.prompt_compliance.content_validator import build_content_validators
from a2a_t.server.prompt_compliance.prompt_compliance_orchestrator_builder import (
    PromptComplianceOrchestratorBuilder,
)

from mock_llm import MockLLMClient, SLOT_RESULTS

# 会话级 LLM 配置：e2e/.env（mock 测试仍需 A2AT_LLM_* 占位值，因为构造时会校验）
ENV_PATH = HERE.parent / ".env"

# 用例 ID 清单（带连字符，供 -m 过滤与报告追溯）
CASE_IDS = (
    "FIT-a2a-t-sdk-from-text-001",
    "FIT-a2a-t-sdk-from-text-002",
    "FIT-a2a-t-sdk-from-data-001",
    "FIT-a2a-t-sdk-scenario-001",
    "FIT-a2a-t-sdk-compliance-001",
    "FIT-a2a-t-sdk-plc-001",
    "FIT-a2a-t-sdk-ipran-001",
    "FIT-a2a-t-sdk-backup-battery-001",
)

# markers 注册（strict-markers 必需）
MARKER_NAMES = [
    "a2a-t-sdk",
    "26-winter",
    "online",
    "P0",
    "P1",
    "smoke",
    "full",
    "skip-temporarily",
    *CASE_IDS,
]


def pytest_configure(config):
    for name in MARKER_NAMES:
        config.addinivalue_line("markers", f"{name}: a2a-t-sdk test package label")


# ---------------------------------------------------------------------------
# 测试数据（对齐 a2a-t-corpus：from_text / from_data 各一份输入，端到端串联）
# ---------------------------------------------------------------------------

RESOURCES_DIR = HERE / "resources"

# api 名 → (目标对象, 方法名)
_APIS: dict[str, tuple[str, str]] = {
    "generate_task_prompt_from_text": ("client", "generate_task_prompt_from_text"),
    "generate_task_prompt_from_data_with_schema": ("client", "generate_task_prompt_from_data_with_schema"),
    "generate_task_prompt": ("client", "generate_task_prompt"),
    "check_task_prompt": ("server", "check_task_prompt"),
    "validate_task_prompt_and_data_filling": ("server", "validate_task_prompt_and_data_filling"),
}


def load_cases(data_file: str) -> list[dict]:
    """Load every scenario directory's ``data_file``, merged in sorted directory order."""
    cases: list[dict] = []
    for scenario_dir in sorted(RESOURCES_DIR.iterdir()):
        if not scenario_dir.is_dir():
            continue
        case_file = scenario_dir / data_file
        if case_file.exists():
            cases.extend(json.loads(case_file.read_text(encoding="utf-8")))
    return cases


def case_params(data_file: str) -> list:
    """Build parametrize args for one data file, attaching case-id / priority markers."""
    cases = load_cases(data_file)
    params = []
    for case in cases:
        prio = case.get("priority", "P1")
        tag = "smoke" if prio == "P0" else "full"
        marks = [
            getattr(pytest.mark, case["id"]),
            getattr(pytest.mark, "26-winter"),
            getattr(pytest.mark, prio),
            getattr(pytest.mark, tag),
        ]
        params.append(pytest.param(case, marks=marks, id=case["id"]))
    return params


# ---------------------------------------------------------------------------
# 过程数据记录（recorder）
# ---------------------------------------------------------------------------


class CaseRecorder:
    """Collect one workflow case's API steps, intermediate data and assertions."""

    def __init__(self) -> None:
        self.case_desc: str = ""
        self.case_category: str = ""
        self.steps: list[dict[str, object]] = []
        self.assertions: list[dict[str, object]] = []

    def set_case(self, desc: str, category: str) -> None:
        self.case_desc = desc
        self.case_category = category

    def add_step(self, step_no: int, api: str, inputs: dict, output: dict) -> None:
        self.steps.append({"step": step_no, "api": api, "inputs": inputs, "output": output})

    def record_assert(self, desc: str, passed: bool) -> bool:
        self.assertions.append({"desc": desc, "passed": bool(passed)})
        return passed

    def as_dict(self) -> dict[str, object]:
        return {
            "case_desc": self.case_desc,
            "case_category": self.case_category,
            "steps": self.steps,
            "assertions": self.assertions,
        }


@pytest.fixture
def recorder(request) -> CaseRecorder:
    rec = CaseRecorder()
    request.node._a2at_recorder = rec
    return rec


@pytest.fixture
def mock_llm(request) -> MockLLMClient:
    """Canned LLM client; a workflow case may select its slot_result via the mock preset."""
    mock = MockLLMClient()
    request.node._a2at_mock_llm = mock
    return mock


@pytest.fixture
def client(mock_llm: MockLLMClient, monkeypatch) -> A2ATClient:
    """A2ATClient whose prompt-generation LLM step is replaced by the mock client."""
    real = _build_client()
    orchestrator = PromptGenerationOrchestratorBuilder().build(
        config=real._config,
        llm_client=mock_llm,
    )
    monkeypatch.setattr(real, "_prompt_generation_orchestrator", orchestrator)
    return real


@pytest.fixture
def server(mock_llm: MockLLMClient, monkeypatch) -> A2ATServer:
    """A2ATServer whose compliance and content-validation LLM steps are replaced by the mock client."""
    real = _build_server()
    orchestrator = PromptComplianceOrchestratorBuilder().build(
        config=real._config,
        llm_client=mock_llm,
    )
    monkeypatch.setattr(real, "_prompt_compliance_orchestrator", orchestrator)
    real._content_validators = build_content_validators(config=real._config, llm_client=mock_llm)
    return real


def _build_client() -> A2ATClient:
    if not ENV_PATH.exists():
        pytest.skip(f"a2a-t-sdk env not found: {ENV_PATH} (copy .env.template to .env, LLM values may be dummy)")
    try:
        return A2ATClient(env_path=ENV_PATH)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"a2a-t-sdk client construction failed (set dummy A2AT_LLM_* in {ENV_PATH}): {exc}")


def _build_server() -> A2ATServer:
    if not ENV_PATH.exists():
        pytest.skip(f"a2a-t-sdk env not found: {ENV_PATH} (copy .env.template to .env, LLM values may be dummy)")
    try:
        return A2ATServer(env_path=ENV_PATH)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"a2a-t-sdk server construction failed (set dummy A2AT_LLM_* in {ENV_PATH}): {exc}")


# ---------------------------------------------------------------------------
# Workflow 执行器：读输入 case 的多步 API 流程，串联执行并断言
# ---------------------------------------------------------------------------


def _apply_mock_preset(mock_llm: MockLLMClient, mock_cfg: dict | None) -> None:
    if not mock_cfg:
        return
    name = mock_cfg.get("slot_result")
    if name in SLOT_RESULTS:
        mock_llm.slot_result = SLOT_RESULTS[name]


def _resolve_args(args: dict, step_results: list) -> dict:
    resolved: dict[str, object] = {}
    for key, value in args.items():
        if isinstance(value, dict) and "$fromStep" in value:
            src = step_results[value["$fromStep"] - 1]
            resolved[key] = getattr(src, value["$field"], None)
        else:
            resolved[key] = value
    return resolved


def _summarize(result: object) -> dict[str, object]:
    out: dict[str, object] = {}
    for field in ("template_uri", "extension_uri", "success", "data", "context"):
        if hasattr(result, field):
            out[field] = getattr(result, field)
    prompt_text = getattr(result, "prompt_text", None)
    if prompt_text is not None:
        out["prompt_text"] = prompt_text
    return out


def _error_code_of(exc: BaseException) -> str:
    code = getattr(exc, "code_str", None)
    if isinstance(code, str):
        return code
    return type(exc).__name__


def _assert_step(
    recorder: CaseRecorder,
    idx: int,
    expected: dict,
    failed: bool,
    result: object,
    output: dict,
) -> None:
    if expected["result"] == "error":
        code = output.get("error_code")
        recorder.record_assert(f"step{idx} 抛出 {expected['error_code']}", failed and code == expected["error_code"])
        return
    if failed:
        recorder.record_assert(f"step{idx} 不应抛异常（实际 {output.get('error_code')}）", False)
        return
    if "template_uri" in expected:
        recorder.record_assert(
            f"step{idx} template_uri == {expected['template_uri']}",
            getattr(result, "template_uri", None) == expected["template_uri"],
        )
    for heading in expected.get("headings", []):
        prompt_text = getattr(result, "prompt_text", None) or ""
        recorder.record_assert(f"step{idx} prompt_text 含 '{heading}'", heading in prompt_text)
    if expected.get("check_extension_uri"):
        recorder.record_assert(f"step{idx} extension_uri 非空", bool(getattr(result, "extension_uri", None)))
    if expected.get("check_success"):
        recorder.record_assert(f"step{idx} success is True", getattr(result, "success", None) is True)
    for key, value in expected.get("data", {}).items():
        data = getattr(result, "data", None) or {}
        recorder.record_assert(f"step{idx} data['{key}'] == {value}", data.get(key) == value)


def run_workflow_case(
    case: dict,
    client: A2ATClient,
    server: A2ATServer,
    mock_llm: MockLLMClient,
    recorder: CaseRecorder,
) -> None:
    """Execute one input case's multi-step API flow (aligned with a2a-t-corpus run_case)."""
    recorder.set_case(case.get("caseDesc", ""), case.get("caseCategory", ""))
    _apply_mock_preset(mock_llm, case.get("mock"))
    step_results: list[object] = []
    for idx, step in enumerate(case["input"], start=1):
        target_name, method_name = _APIS[step["api"]]
        target = client if target_name == "client" else server
        method = getattr(target, method_name)
        args = _resolve_args(step["args"], step_results)
        try:
            result = method(**args)
            failed = False
            output = _summarize(result)
        except Exception as exc:  # noqa: BLE001 - business errors are expected outcomes
            result = exc
            failed = True
            output = {"error_code": _error_code_of(exc)}
        step_results.append(result)
        recorder.add_step(idx, step["api"], args, output)
        _assert_step(recorder, idx, case["expected"][idx - 1], failed, result, output)


# ---------------------------------------------------------------------------
# 测试过程数据记录：session 结束时写入 review_<时间戳>.csv
# ---------------------------------------------------------------------------

EVIDENCE_DIR = HERE.parent / "evidence" / "a2a-t-sdk"
CSV_FIELDS = [
    "case_id",
    "case_name",
    "case_desc",
    "case_category",
    "result",
    "duration_ms",
    "steps",
    "assertions",
    "llm_call_count",
    "llm_calls",
    "step_trace",
]

_INPUT_SECTION_RE = re.compile(r"\[input\]\n(.*?)(?=\n\n\[|\Z)", re.DOTALL)
_MAX_INLINE_LEN = 500


def _case_id_of(item) -> str:
    for marker in item.iter_markers():
        if marker.name in CASE_IDS:
            return marker.name
    return ""


def _json_dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _llm_call_types(mock_llm: MockLLMClient | None) -> list[str]:
    if mock_llm is None:
        return []
    return [call["call_type"] for call in mock_llm.calls]


def _extract_input_section(user_content: str) -> str:
    if not isinstance(user_content, str):
        return ""
    match = _INPUT_SECTION_RE.search(user_content)
    value = match.group(1).strip() if match else user_content.strip()
    if len(value) > _MAX_INLINE_LEN:
        return value[:_MAX_INLINE_LEN] + "…"
    return value


def _step_trace(mock_llm: MockLLMClient | None) -> list[dict[str, object]]:
    if mock_llm is None:
        return []
    steps: list[dict[str, object]] = []
    for index, call in enumerate(mock_llm.calls, start=1):
        user_content = ""
        for message in call.get("messages", []):
            if message.get("role") == "user":
                user_content = message.get("content", "")
                break
        steps.append(
            {
                "step": index,
                "type": call["call_type"],
                "input": _extract_input_section(user_content),
                "schema_required": call["json_schema"].get("required", []),
                "result": call["result"],
            }
        )
    return steps


def _record_rows(session) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for item in session.items:
        rep_call = getattr(item, "rep_call", None)
        if rep_call is None:
            continue
        mock_llm = getattr(item, "_a2at_mock_llm", None)
        recorder: CaseRecorder | None = getattr(item, "_a2at_recorder", None)
        if rep_call.passed:
            result = "success"
        elif rep_call.failed:
            result = "failure"
        else:
            result = "skipped"
        rec = recorder.as_dict() if recorder is not None else {}
        rows.append(
            {
                "case_id": _case_id_of(item),
                "case_name": item.name,
                "case_desc": rec.get("case_desc", ""),
                "case_category": rec.get("case_category", ""),
                "result": result,
                "duration_ms": int(rep_call.duration * 1000),
                "steps": rec.get("steps", []),
                "assertions": rec.get("assertions", []),
                "llm_call_count": len(mock_llm.calls) if mock_llm else 0,
                "llm_calls": ";".join(_llm_call_types(mock_llm)),
                "step_trace": _step_trace(mock_llm),
            }
        )
    return rows


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    setattr(item, f"rep_{report.when}", report)


def pytest_sessionfinish(session, exitstatus):
    rows = _record_rows(session)
    if not rows:
        return
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")

    # 1. 过程缓存 CSV（JSON 列宽表，保留旧格式）
    csv_out = EVIDENCE_DIR / f"review_{ts}.csv"
    with open(csv_out, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for row in rows:
            csv_row = dict(row)
            for key in ("steps", "assertions", "step_trace"):
                csv_row[key] = _json_dump(row[key])
            writer.writerow(csv_row)
    print(f"\n[a2a-t-sdk recorder] 测试过程数据已写入: {csv_out}")

    # 2. 测试报告 XLSX（两个页签：测试流程 + 中间数据对比）
    try:
        import generate_report

        cases = generate_report.load_cases()
        wb = generate_report.build_report(rows, cases)
        xlsx_out = EVIDENCE_DIR / f"review_{ts}.xlsx"
        wb.save(xlsx_out)
        print(f"[a2a-t-sdk recorder] 测试报告已写入: {xlsx_out}")
    except Exception as exc:  # noqa: BLE001 - 报告生成失败不得影响测试结果
        print(f"[a2a-t-sdk recorder] 生成 xlsx 报告失败（不影响测试结果）: {exc}")
