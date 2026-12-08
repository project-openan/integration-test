"""Build a two-sheet Excel test report from review rows + the input-case JSON files.

Sheet 1 「测试流程」: test overview, the SDK interfaces under test and each case's call order.
Sheet 2 「中间数据对比」: per-API-step expected-vs-actual comparison and the full LLM
intermediate data (step_trace).

The report workbook is built by :func:`build_report` (also called from ``conftest.py`` right
after a test run) and written to ``evidence/a2a-t-sdk/review_<时间戳>.xlsx``.

Usage:
    python generate_report.py            # regenerate review_<时间戳>.xlsx from the latest review CSV
    python generate_report.py <review.csv>  # use a specific review CSV instead of the latest
"""

from __future__ import annotations

import csv
import glob
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

_HERE = Path(__file__).resolve().parent
_RESOURCES_DIR = _HERE / "resources"
_EVIDENCE_DIR = _HERE.parent / "evidence" / "a2a-t-sdk"

_HEADER_FILL = PatternFill("solid", fgColor="D9E1F2")
_HEADER_FONT = Font(bold=True)
_WRAP = Alignment(wrap_text=True, vertical="top")

# SDK 接口清单（从源码总结，供「测试流程」页签展示）
_APIS_INFO: list[tuple[str, str, str, str, str, int]] = [
    ("generate_task_prompt_from_text", "客户端 A2ATClient", "text, template_uri",
     "MetadataContent{template_uri, prompt_text, extension_uri}", "slot 提取", 1),
    ("generate_task_prompt_from_data_with_schema", "客户端 A2ATClient", "data, schema, template_uri",
     "MetadataContent（同上）", "slot 提取", 1),
    ("generate_task_prompt", "客户端 A2ATClient", "user_input",
     "PromptGenerationResult{success, prompt_text, failure}", "场景识别 + slot 提取", 2),
    ("check_task_prompt", "服务端 A2ATServer", "processed_prompt_text",
     "PromptComplianceResult{success, failure}", "场景识别 + slot 提取 + 语义校验", 3),
    ("validate_task_prompt_and_data_filling", "服务端 A2ATServer", "prompt, schema, template_uri",
     "FilledParamData{data, context}", "content 语义校验 + 参数提取", 1),
]


def _latest_review() -> Path | None:
    files = sorted(glob.glob(str(_EVIDENCE_DIR / "review_*.csv")), key=os.path.getmtime)
    return Path(files[-1]) if files else None


def load_cases() -> dict[str, dict]:
    cases: dict[str, dict] = {}
    for scenario_dir in sorted(_RESOURCES_DIR.iterdir()):
        if not scenario_dir.is_dir():
            continue
        for data_file in sorted(scenario_dir.glob("input_case_*.json")):
            for case in json.loads(data_file.read_text(encoding="utf-8")):
                case["_scenario_dir"] = scenario_dir.name
                cases[case["id"]] = case
    return cases


def build_report(review_rows: list[dict], cases: dict[str, dict]) -> Workbook:
    """Build the two-sheet report workbook from parsed review rows + case metadata."""
    wb = Workbook()
    _build_flow_sheet(wb, review_rows, cases)
    _build_data_sheet(wb, review_rows, cases)
    return wb


def _read_review(path: Path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    for row in rows:
        for key in ("steps", "assertions", "step_trace"):
            row[key] = json.loads(row[key])
        row["llm_call_count"] = int(row["llm_call_count"])
    return rows


def _j(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def _scenario_of(case: dict) -> str:
    """Extract the business-scenario name: template_uri segment first, else the scenario directory."""
    for step in case.get("input", []):
        uri = step.get("args", {}).get("template_uri")
        if isinstance(uri, str):
            parts = uri.rstrip("/").split("/")
            if len(parts) >= 2:
                return parts[-2]
    directory = case.get("_scenario_dir", "")
    if directory.endswith("-create"):
        directory = directory[: -len("-create")]
    return directory


def _style_header(ws, row: int, ncols: int) -> None:
    for col in range(1, ncols + 1):
        cell = ws.cell(row=row, column=col)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(wrap_text=True, vertical="center")


def _build_flow_sheet(wb: Workbook, review_rows: list[dict], cases: dict[str, dict]) -> None:
    ws = wb.active
    ws.title = "测试流程"

    # --- 概述 ---
    ws.cell(row=1, column=1, value="a2a-t-sdk 任务模板渲染集成测试报告").font = Font(bold=True, size=14)
    overview = [
        ("测试对象", "a2a-t-sdk（Python，v1.2.1）"),
        ("测试方式", "方式 B：直接调用 A2ATClient / A2ATServer 开放接口，LLM 步骤全部 mock"),
        ("目标场景", "Task-T/network-layer/ran-energy-saving/v1（场景识别 code ran-energy-saving）"),
        ("用例总数", str(len(review_rows))),
        ("通过数", str(sum(1 for r in review_rows if r["result"] == "success"))),
        ("review 数据", str(_latest_review())),
    ]
    row = 3
    for key, value in overview:
        ws.cell(row=row, column=1, value=key).font = Font(bold=True)
        ws.cell(row=row, column=2, value=value).alignment = _WRAP
        row += 1

    # --- 接口清单 ---
    row += 1
    ws.cell(row=row, column=1, value="一、被测 SDK 接口").font = Font(bold=True, size=12)
    row += 1
    headers = ["接口", "归属", "入参", "出参", "内部 LLM 环节", "LLM 次数"]
    for col, h in enumerate(headers, start=1):
        ws.cell(row=row, column=col, value=h)
    _style_header(ws, row, len(headers))
    row += 1
    for info in _APIS_INFO:
        for col, value in enumerate(info, start=1):
            ws.cell(row=row, column=col, value=value).alignment = _WRAP
        row += 1
    for col, width in enumerate([38, 18, 34, 44, 34, 10], start=1):
        ws.column_dimensions[get_column_letter(col)].width = width

    # --- 用例调用顺序 ---
    row += 1
    ws.cell(row=row, column=1, value="二、用例接口调用顺序").font = Font(bold=True, size=12)
    row += 1
    headers = ["用例 ID", "用例名", "优先级", "分类", "接口调用顺序", "结果"]
    for col, h in enumerate(headers, start=1):
        ws.cell(row=row, column=col, value=h)
    _style_header(ws, row, len(headers))
    row += 1
    for r in review_rows:
        case = cases.get(r["case_id"], {})
        chain = " → ".join(f"{s['api']}" for s in r["steps"])
        values = [
            r["case_id"],
            case.get("case_name", r["case_name"]),
            case.get("priority", ""),
            r["case_category"],
            chain,
            r["result"],
        ]
        for col, value in enumerate(values, start=1):
            ws.cell(row=row, column=col, value=value).alignment = _WRAP
        row += 1


_CENTER_WRAP = Alignment(wrap_text=True, vertical="center")


def _merge_case_cells(ws, start_row: int, end_row: int, ncols: int) -> None:
    """Vertically merge the per-case columns (case_id / 场景 / 用例名) across a case's rows."""
    if end_row <= start_row:
        return
    for col in range(1, ncols + 1):
        ws.merge_cells(start_row=start_row, start_column=col, end_row=end_row, end_column=col)
        ws.cell(row=start_row, column=col).alignment = _CENTER_WRAP


def _build_data_sheet(wb: Workbook, review_rows: list[dict], cases: dict[str, dict]) -> None:
    ws = wb.create_sheet("中间数据对比")

    # --- 表一：接口步骤 expected vs 实际 ---
    row = 1
    ws.cell(row=row, column=1, value="一、接口步骤：expected vs 实际数据").font = Font(bold=True, size=12)
    row += 1
    headers = ["用例 ID", "业务场景", "用例名", "步骤", "接口", "输入参数", "expected", "实际输出", "断言明细", "断言结果"]
    for col, h in enumerate(headers, start=1):
        ws.cell(row=row, column=col, value=h)
    _style_header(ws, row, len(headers))
    row += 1

    for r in review_rows:
        case = cases.get(r["case_id"], {})
        scenario = _scenario_of(case)
        case_name = case.get("case_name", r["case_name"])
        expected_list = case.get("expected", [])
        assertions = r["assertions"]
        start_row = row
        for idx, step in enumerate(r["steps"]):
            step_no = step["step"]
            expected = expected_list[step_no - 1] if step_no - 1 < len(expected_list) else {}
            step_asserts = [a for a in assertions if a["desc"].startswith(f"step{step_no} ")]
            passed = sum(1 for a in step_asserts if a["passed"])
            assert_text = "\n".join(
                f"[{'ok' if a['passed'] else 'X '}] {a['desc']}" for a in step_asserts
            )
            values = [
                r["case_id"] if idx == 0 else None,
                scenario if idx == 0 else None,
                case_name if idx == 0 else None,
                f"step{step_no}",
                step["api"],
                _j(step["inputs"]),
                _j(expected),
                _j(step["output"]),
                assert_text,
                f"{passed}/{len(step_asserts)}",
            ]
            for col, value in enumerate(values, start=1):
                if value is not None:
                    ws.cell(row=row, column=col, value=value).alignment = _WRAP
            row += 1
        _merge_case_cells(ws, start_row, row - 1, 3)

    # --- 表二：LLM 中间数据 ---
    row += 1
    ws.cell(row=row, column=1, value="二、LLM 中间数据（step_trace）").font = Font(bold=True, size=12)
    row += 1
    headers = ["用例 ID", "业务场景", "用例名", "LLM 步骤", "调用类型", "输入(摘要)", "schema_required", "LLM 返回(result)"]
    for col, h in enumerate(headers, start=1):
        ws.cell(row=row, column=col, value=h)
    _style_header(ws, row, len(headers))
    row += 1

    for r in review_rows:
        case = cases.get(r["case_id"], {})
        scenario = _scenario_of(case)
        case_name = case.get("case_name", r["case_name"])
        start_row = row
        for idx, trace in enumerate(r["step_trace"]):
            values = [
                r["case_id"] if idx == 0 else None,
                scenario if idx == 0 else None,
                case_name if idx == 0 else None,
                f"llm{trace['step']}",
                trace["type"],
                _j(trace["input"]),
                _j(trace["schema_required"]),
                _j(trace["result"]),
            ]
            for col, value in enumerate(values, start=1):
                if value is not None:
                    ws.cell(row=row, column=col, value=value).alignment = _WRAP
            row += 1
        _merge_case_cells(ws, start_row, row - 1, 3)

    for col, width in enumerate([26, 26, 30, 10, 28, 46, 40, 44, 60, 24], start=1):
        ws.column_dimensions[get_column_letter(col)].width = width


def main(argv: list[str]) -> int:
    review_path = Path(argv[1]) if len(argv) > 1 else _latest_review()
    if review_path is None:
        print("未找到 review_*.csv（请先运行 pytest a2a-t-sdk/）")
        return 1
    cases = load_cases()
    review_rows = _read_review(review_path)

    wb = build_report(review_rows, cases)

    _EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    out = _EVIDENCE_DIR / f"review_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    wb.save(out)
    print(f"[generate_report] 已生成 {out}（{len(review_rows)} 个用例）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))