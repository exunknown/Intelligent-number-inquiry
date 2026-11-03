---
任务 ID：insight-narrative-reasoning-budget
日期：2026-11-03
状态：approved（真实 LLM、HTTP 报告与页面验收通过）
当前负责人：Claude Code
基线分支：2026-10-28-洞察agent
基线提交：a3ad1965629b18441049aabc95fa93b95824183a
---

## 任务单

目标：修复洞察归纳在真实 Kimi-K3 上的长推理超时，并保持模型输出符合受控事实槽位、claim_form 与证据契约，使默认 90 秒报告预算内可完成真实归纳。

非目标：

- 不改变 `/api/query`、共享 LLM 配置、权限、预算、事实注册、证据校验、前端协议或降级规则。
- 不延长报告超时掩盖问题，不放宽 `claim_form`、事实 ID、证据引用或极性校验。
- 不提交、推送、合并或修改 `.gitignore`。

实测背景：

- `Kimi-K3` 默认调用：单事实受控请求 70.24 秒；真实 29 事实叙事请求 136.68 秒超时。
- `llm.bind(reasoning_effort="low", max_tokens=1024, response_format={"type":"json_object"})`：单事实请求 10.51 秒返回，但 `claim_form` 仍为非法的 `current_value`；现有校验必须拒绝。
- 512 token 限制曾全部耗在推理上，无有效 JSON，因此不能只截断输出。

允许修改范围：

- `app/services/insight_narrative_service.py`
- `prompts/insight_summary.prompt`
- `tests/test_insight_narrative_service.py`
- `docs/learning-record.md`
- 本任务文件

禁止修改范围：共享 LLM 初始化、报告其他模块、前端、权限、数据库、其他测试与文档。

接口与兼容性约束：

- 低推理预算和有限输出只能绑定洞察归纳调用，不能改变共享模型实例或其他问数节点。
- Prompt 只能暴露既有块摘要、证据状态和事实投影；不得加入原始行或任意数值白名单。
- 保持 `NarrativeResult`、受控 claim_form 枚举、事实槽位渲染与所有拒绝反例。
- 测试替身需兼容局部模型 bind 或所选实现，不得为了绕过校验而弱化真实输出要求。

实施步骤及用户确认点：

1. 用户已确认派发，Codex 为唯一代码修改负责人。
2. 先补失败测试，覆盖低推理/JSON 输出局部绑定及受控枚举提示。
3. 实施最小修改，运行定向与全量后端测试、Ruff 和格式检查。
4. 交付后由 Claude Code 独立审查真实 diff，并执行真实 LLM 与默认预算 GMV 验收。

验收标准与验证命令：

```bash
uv run --frozen --cache-dir .uv-cache pytest -q tests/test_insight_narrative_service.py tests/test_insight_claim_validator.py tests/test_insight_report_service.py
uv run --frozen --cache-dir .uv-cache pytest -q
uv run --frozen --cache-dir .uv-cache ruff check app tests
uv run --frozen --cache-dir .uv-cache ruff format --check app tests
```

文档更新要求：记录根因、局部参数、提示词约束和真实验收未验证项；不写凭据或大段原始输出。

回滚方案：仅回退本任务允许文件的已审查改动，不触碰其他任务文件、用户改动或配置。

## Codex 实施方案

- 先补充失败测试：断言洞察归纳模型调用局部绑定低推理、1024 token 上限与 JSON response format；断言 Prompt 明确合法 `claim_type/claim_form` 对应关系和 `value_kind` 映射。
- 仅在 `InsightNarrativeService.summarize` 的本次调用上执行 `bind`，不修改共享 LLM 实例或其他节点。
- 仅收紧洞察归纳 Prompt 的枚举与事实类型约束，继续只暴露块摘要、证据状态和事实投影。
- 保留 `validate_claims` 与所有既有拒绝反例；单元验证只证明调用契约和提示词约束，真实模型性能与输出合法性另行验收。

## Codex 交付报告

- 已按红绿流程新增两个回归用例；实现前定向结果为 2 failed / 8 passed，分别证明局部 bind 缺失与 Prompt 枚举映射缺失。
- 生产最小 diff：新增 `_NARRATIVE_MODEL_PARAMS`，并将洞察归纳链路改为 `llm_client.bind(**_NARRATIVE_MODEL_PARAMS) | JsonOutputParser()`；Prompt 补充合法 `claim_type/claim_form` 对应关系、`value_kind` 到句式的映射及禁止未列枚举的约束。
- 测试替身改为兼容 `RunnableBinding` 的 `respond(prompt, **kwargs)`，继续输出 JSON 并走完整解析与确定性校验。
- 验证结果：定向 60 passed / 75 subtests；全量 299 passed / 171 subtests；`ruff check app tests` 通过；`ruff format --check app tests` 显示 275 个文件已格式化。
- 未验证：Codex 未调用真实 Kimi-K3，也未执行默认 90 秒预算 GMV 端到端验收；不能据此声称真实模型超时或非法 `claim_form` 问题已完成验收。该验收按任务单留给 Claude Code。
- 工作区存在大量任务派发前改动，Git diff 中同文件还包含既有受控事实改造；本任务新增内容以上述生产 diff、测试与文档记录为准。

### Codex 追加修正（task-mw0owx6k-xg0sby）

- 真实验收否决 1024 token：Kimi-K3 29 事实生产叙事仍会在推理阶段耗尽预算；不能批准该参数。
- 用户已切换本地测试环境模型为 `glm-5.3-flash`。追加实测结果：局部 `max_tokens=4096` 下，29 事实生产叙事 27.8 秒成功返回，21 条声明通过确定性校验、9 条被拒绝，事实/证据/极性均合法。
- 最小修正仅为 `_NARRATIVE_MODEL_PARAMS.max_tokens: 1024 → 4096`，同步调整既有测试预期与学习记录；不修改事实校验、共享 LLM 配置或报告总预算。
- `max_tokens` 覆盖推理 token 与最终 JSON 输出 token 的合计上限；本次不是通过延长 90 秒报告总预算掩盖耗时。
- Codex 本轮仅执行后端定向测试与静态检查，不声称默认 HTTP 报告端到端已完成验收。

## Claude Code 审查意见

结论：approved（2026-11-03，真实模型、HTTP 报告和页面终态均已复验）。

- 已审查真实 diff：洞察归纳局部绑定 `reasoning_effort=low`、JSON 输出及 4096 token 上限，Prompt 明确受控枚举；未修改共享 LLM 初始化、报告总预算或确定性事实校验。
- 1024 token 被真实验收否决后，Codex 最小修正为 4096；不是延长 90 秒报告超时，也不放宽 `claim_form`、事实、证据或极性。
- 用户提供的模型网关和密钥仅更新本地 `.env`，未写入代码、测试夹具或任务记录；测试环境模型为 `glm-5.3-flash`。
- 真实短受控请求 5.18 秒返回合法 `trend/metric_value`。真实 29 事实生产叙事在 27.8 秒返回 21 条合法声明，9 条被校验拒绝。
- 默认 90 秒预算的真实 HTTP 报告 `59571580-2b39-42d5-9c85-317d5ed2ab28`：AI 块 success、7 条合法声明、7 条拒绝，终态 `completed`；9 条 Cube 审计全部落库。
- 页面实际显示“报告已完成”，6 个块按 0–5 顺序展示真实数值、AI 文本和证据。全量事件重放归约后块唯一、顺序稳定、终态 completed。
- 全量后端 `299 passed, 171 subtests passed`，Ruff 和格式检查通过。

是否允许进入用户合并审核：允许本任务及阶段 A 进入用户审核；未提交、未推送、未合并，仍由用户决定后续操作。
