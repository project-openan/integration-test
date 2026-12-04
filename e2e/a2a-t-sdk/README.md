# a2a-t-sdk 任务模板渲染接口集成测试

> 特性目录：`e2e/a2a-t-sdk/`
> 测试对象：`a2a-t-sdk`（Python A2A SDK for Telecom Scenarios）
> 测试方式：方式 B —— 数据驱动 workflow，直接调用 `A2ATClient` / `A2ATServer` 开放接口，LLM 步骤全部 mock
> 目标场景：`Task-T/network-layer/ran-energy-saving/v1`（场景识别 code `ran-energy-saving`）

---

## 1. 目标与范围

**目标**：端到端验证 Task-T 模板渲染链路的接口流程正确性——从用户输入 → slot 提取 → 校验 → 模板渲染 → 返回结果，以及服务端的合规校验与参数填充。

**范围**：
- 客户端：`generate_task_prompt_from_text`、`generate_task_prompt_from_data_with_schema`、`generate_task_prompt`（场景识别式）
- 服务端：`check_task_prompt`、`validate_task_prompt_and_data_filling`

**范围外**：LLM 生成文本的语义质量（mock 掉，只断言结构/错误码/字段）。

---

## 2. 目录结构

```
e2e/a2a-t-sdk/
├── conftest.py                          # fixtures + workflow 执行器 + review.csv 记录器
├── mock_llm.py                          # MockLLMClient：替换 LLM，记录每次调用 type/input/result
├── resources/ran-energy-saving-create/   # ★ 测试输入数据（单一事实来源）
│   ├── input_case_from_text.json        #   from_text 用例（正常 + 异常）
│   ├── input_case_from_data.json        #   from_data 用例
│   ├── input_case_scenario.json         #   场景识别式补充用例
│   └── input_case_compliance.json       #   合规校验补充用例
├── test_task_t_from_text_workflow.py    # from_text 端到端 workflow（渲染 → 参数填充）
├── test_task_t_from_data_workflow.py    # from_data 端到端 workflow（渲染 → 参数填充）
├── test_task_prompt_scenario.py         # 场景识别式补充用例
├── test_task_prompt_compliance.py       # 合规校验补充用例
├── sync_testcases.py                    # 从 JSON 生成/校验 16 列用例登记表 CSV
└── review_inspect.py                    # 审阅 review.csv 的校验工具
```

---

## 3. 测试数据（单一事实来源）

所有测试输入放在 `resources/ran-energy-saving-create/*.json`，**JSON 是唯一事实来源**：

- 每个 case 声明多步 API 流程（`input`），第 2 步通过 `{"$fromStep":1,"$field":"prompt_text"}` 引用第 1 步渲染出的 `prompt_text`，实现**端到端串联**。
- `expected` 声明每步断言（`result`/`template_uri`/`headings`/`data`/`check_success`/`error_code`）。
- `mock` 声明该 case 使用哪个 LLM 预设（如 `INVALID_SLOT_RESULT` 触发异常分支）。

`conftest.case_params()` 加载 JSON 并附加 marker，`run_workflow_case()` 执行多步流程并断言。

## 4. 用例登记表生成工具 `sync_testcases.py`

`docs/plans/26-winter/a2a-t-sdk-testcases.csv`（16 列用例登记表）**不手写**，由 `sync_testcases.py` 从 JSON 自动生成，保证两边随时对齐：

```powershell
cd e2e/a2a-t-sdk

# 从 JSON 重新生成 CSV（补充用例后必跑）
python sync_testcases.py

# 校验现有 CSV 与 JSON 是否一致（CI 用，不一致退出非零）
python sync_testcases.py --check
```

- **可推导列**（Case ID / Case Name / Case Type / Priority / Steps / Expected Result / Automated Test / Notes）从 JSON 的 `id`/`case_name`/`caseCategory`/`priority`/`input`/`expected` 生成。
- **固定列**（Milestone / Module / Component Deps / Requirement Link / Precondition / Automatable / Owner）由脚本常量补齐。

**补充用例三步**：① 在 `resources/*.json` 加 case（含 `id`/`case_name`/`priority`/`input`/`expected`）→ ② `python sync_testcases.py` 重写 CSV → ③ `pytest a2a-t-sdk/` 全绿。

## 5. 执行与观测

```powershell
cd integration-test/e2e

# 全量 5 个用例
python -m pytest a2a-t-sdk/

# 按优先级
python -m pytest a2a-t-sdk/ -m smoke    # P0
python -m pytest a2a-t-sdk/ -m full     # P1
```

每次运行在 `evidence/a2a-t-sdk/` 下生成 `review_<时间戳>.csv`（11 列），用 `review_inspect.py` 展开观测：

```powershell
cd a2a-t-sdk && python review_inspect.py
```

`review.csv` 关键列：`steps`（每步 API 的 `in`/`out`，可见端到端串联）＋ `step_trace`（每次 LLM 调用的 `type`/`input`/`result`，即 slots/scenario_code/params 等中间数据）＋ `assertions`（逐条 `desc`/`passed`）。

## 6. 关键注意事项

1. **mock 而非 live**：LLM 步骤由 `MockLLMClient` 返回固定预设，不依赖真实端点；`.env` 仍需 `A2AT_LLM_*` 占位值（构造时校验）。
2. **断言策略**：只断言结构（段落标题、template_uri、错误码、字段非空、填充参数），不断言 LLM 精确文本。
3. **错误码断言**：用 `code_str` 断言稳定机器码（`slot.constraint_violated` 等）。
4. **密钥红线**：只提交 `.env.template`，真实 LLM api key 绝不提交。
