"""Inspect the latest a2a-t-sdk review CSV and verify the recorded test-process data.

Usage:
    python review_inspect.py            # 校验最新一个 review_*.csv
    python review_inspect.py <path>     # 校验指定的 CSV

For every case it prints the description, the LLM call sequence, every API step's
request/response, each recorded assertion outcome and the key intermediate data
of every LLM step, then a final PASS/FAIL line.
"""

from __future__ import annotations

import csv
import glob
import json
import os
import sys
from pathlib import Path

_EVIDENCE_DIR = Path(__file__).resolve().parent.parent / "evidence" / "a2a-t-sdk"


def _latest_review() -> Path | None:
    files = sorted(glob.glob(str(_EVIDENCE_DIR / "review_*.csv")), key=os.path.getmtime)
    return Path(files[-1]) if files else None


def _key_values(result: dict, keys: tuple[str, ...]) -> str:
    parts = [f"{key}={result.get(key)}" for key in keys if key in result]
    if "slots" in result:
        slots = result["slots"]
        if isinstance(slots, dict):
            parts.append(f"slots_keys={list(slots)}")
    return ", ".join(parts)


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else _latest_review()
    if path is None:
        print("未找到 review_*.csv（请先运行 pytest a2a-t-sdk/）")
        return 1
    print(f"== 读取: {path} ==\n")

    ok = True
    with open(path, encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            assertions = json.loads(row["assertions"])
            passed = sum(1 for a in assertions if a["passed"])
            all_pass = all(a["passed"] for a in assertions)
            row_ok = row["result"] == "success" and all_pass
            ok = ok and row_ok

            print(f"[{row['result']}] {row['case_id']}  {row['case_category']}  ({row['duration_ms']}ms)")
            print(f"  desc : {row['case_desc']}")
            print(f"  llm  : {row['llm_calls']}  (count={row['llm_call_count']})")
            for step in json.loads(row["steps"]):
                print(f"  step{step['step']} [{step['api']}]")
                print(f"      in : {json.dumps(step['inputs'], ensure_ascii=False)}")
                print(f"      out: {json.dumps(step['output'], ensure_ascii=False)}")
            print(f"  断言 : {passed}/{len(assertions)} 通过")
            for a in assertions:
                mark = "[ok]" if a["passed"] else "[X ]"
                print(f"    {mark} {a['desc']}")
            for step in json.loads(row["step_trace"]):
                detail = _key_values(step["result"], ("scenario_code", "matched", "passed", "semantic_verdict", "params"))
                print(f"    llm-step{step['step']} [{step['type']}] {detail}")
            print()

    verdict = "PASS（全部 success 且断言通过）" if ok else "FAIL（存在失败断言或失败用例）"
    print(f"== 数据校验: {verdict} ==")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
