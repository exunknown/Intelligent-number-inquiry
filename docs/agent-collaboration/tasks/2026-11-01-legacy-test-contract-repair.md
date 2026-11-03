---
任务 ID：legacy-test-contract-repair
日期：2026-11-01
状态：approved
当前负责人：Claude Code（复审通过，未提交）
基线分支：2026-10-28-洞察agent
基线提交：a3ad1965629b18441049aabc95fa93b95824183a
---

## 任务单

目标：修复当前全量后端测试中基线旧测试与共享接口的失配，优先只更新过期夹具、调用签名和事件/模型断言，使全量结果可复核。

非目标：

- 不改变 `/api/query`、洞察报告、SSE、权限、认证、数据库、配置或外部服务行为。
- 不改变真实语义模型以迎合旧集合断言；不为通过测试删除或放宽安全校验。
- 不启动真实服务，不提交、推送、合并或修改 `.gitignore`。

背景与证据：

- 当前全量：`21 failed, 276 passed, 163 subtests passed`。
- 失败八个测试文件与基线提交逐字一致，属于旧测试/共享接口失配，不属于洞察 Task 1-4 修改文件。
- 当前洞察实现和前端已另有审查，不得在本任务修改其运行时行为。

允许修改范围：仅限下列测试文件及本任务文件：

- `tests/test_cube_model_contract.py`
- `tests/test_cube_repository.py`
- `tests/test_execute_cube_query.py`
- `tests/test_hybrid_graph.py`
- `tests/test_metric_governance_auth.py`
- `tests/test_metric_query_nodes.py`
- `tests/test_query_audit_repository.py`
- `tests/test_recall_cube_member.py`

禁止修改范围：`app/`、`frontend/`、`cube/`、`prompts/`、其他测试、配置、设计文档和既有未跟踪文件。若确需修改实现或语义模型，停止并报告具体真实缺陷，不自行扩张。

接口与兼容性约束：

- 以当前真实共享接口和已批准安全语义为准更新测试，包括 QueryPrincipal 的 auth/permissions、MetricExecutionService、Cube load 的用户/部门/策略参数、结构化 metrics 事件、当前审计字段和现有公开治理入口。
- 不因测试缺失依赖而给生产代码增加危险默认认证、空权限、SQL fallback 或无校验旁路。
- Cube 模型集合断言需包含当前真实 departments 成员，不能反向删除模型中的部门治理。
- 保持已有安全反例、错误传播和权限边界；仅修正过期调用和期望，不用 mock 掩盖真实行为变化。

实施步骤及用户确认点：

1. 阅读当前实现和测试，逐项解释失配原因并运行八个文件基线。
2. 严格 TDD/最小测试修复：更新夹具与断言，不修改生产实现。
3. 重跑八个文件和全量后端，报告真实结果及任何剩余失败。
4. Claude Code 审查真实 diff，若需生产修复另行向用户提交影响范围。

验收命令：

```bash
uv run --frozen --cache-dir .uv-cache pytest tests/test_cube_model_contract.py tests/test_cube_repository.py tests/test_execute_cube_query.py tests/test_hybrid_graph.py tests/test_metric_governance_auth.py tests/test_metric_query_nodes.py tests/test_query_audit_repository.py tests/test_recall_cube_member.py -q
uv run --frozen --cache-dir .uv-cache pytest -q
uv run --frozen --cache-dir .uv-cache ruff check tests/test_cube_model_contract.py tests/test_cube_repository.py tests/test_execute_cube_query.py tests/test_hybrid_graph.py tests/test_metric_governance_auth.py tests/test_metric_query_nodes.py tests/test_query_audit_repository.py tests/test_recall_cube_member.py
uv run --frozen --cache-dir .uv-cache ruff format --check tests/test_cube_model_contract.py tests/test_cube_repository.py tests/test_execute_cube_query.py tests/test_hybrid_graph.py tests/test_metric_governance_auth.py tests/test_metric_query_nodes.py tests/test_query_audit_repository.py tests/test_recall_cube_member.py
```

文档更新要求：仅在本任务文件记录实际文件、验证结果、偏差和未验证项；不写敏感值或大段日志。

回滚方案：仅按审查后的具体测试文件回退，不使用整仓 reset/clean，不触碰洞察实现和用户其他改动。

## Codex 实施方案

八文件失败基线：`21 failed, 31 passed, 6 subtests passed`。

1. 逐项对照当前 Cube 模型、仓储、节点、图编排、治理入口和审计实体，确认旧测试失配原因。
2. 仅更新八个测试文件中的过期夹具、调用参数和断言，保留安全反例、错误传播与权限边界。
3. 运行八文件及全量 pytest，并对八文件执行 Ruff check 和 format --check；如实记录剩余失败。

## Codex 交付报告

任务 ID：legacy-test-contract-repair
状态：implemented

实际修改文件：任务单列出的八个测试文件及本任务文件，无范围外修改。

逐项失配原因与修复：

- `tests/test_cube_model_contract.py`：旧集合缺少真实 `departments` 立方、Join 和公开成员；按当前模型补齐预期，未修改模型。
- `tests/test_cube_repository.py`：`load` 缺少用户、部门和策略参数；补齐调用并断言 Cube JWT 中排序后的部门与策略声明。
- `tests/test_execute_cube_query.py`：旧 SQL 夹具仍使用普通 DW 仓储和旧结果结构，合并节点缺少权限，指标事件仍断言字符串列表；分别改用专用 SQL fallback 仓储/`SQLExecutionResult`、明确表列权限和结构化指标事件。
- `tests/test_hybrid_graph.py`：图断言缺少会话、意图、图谱、安全门禁和成本估算链路，Cube 执行上下文缺少共享执行服务及身份权限；同步当前节点/边和 `MetricExecutionService`、`auth/permissions`，保留禁止 SQL 降级反例。
- `tests/test_metric_governance_auth.py`：旧共享 governance key 依赖已删除；改为从公开候选查询/审核路由提取当前 Casbin 权限依赖，覆盖授权不可用 503、权限不足 403 和授权通过。
- `tests/test_metric_query_nodes.py`：matched 路径在 route 与 audit 之间新增 metrics 事件；按当前夹具断言事件顺序及空展示集合，并保留原审计断言。
- `tests/test_query_audit_repository.py`：审计实体新增六个身份权限必填字段；补齐夹具并验证持久化映射，保留写失败回滚测试。
- `tests/test_recall_cube_member.py`：召回节点新增权限过滤和 alias 查询；补齐非空指标/列权限、时间/地区维度来源列及 alias 夹具，不过滤规则未绕过。

行为变化：仅测试契约更新，无生产运行时、接口、权限、SSE、语义模型或配置行为变化。

验证命令及结果：

- 八文件基线 pytest：`21 failed, 31 passed, 6 subtests passed`。
- 八文件最终 pytest：`48 passed, 14 subtests passed`。
- 全量 `uv run --frozen --cache-dir .uv-cache pytest -q`：`293 passed, 171 subtests passed`。
- 八文件 Ruff check：`All checks passed!`。
- 八文件 Ruff format --check：`8 files already formatted`。
- 八文件 `git diff --check`：通过，无空白错误。

未验证项与风险：按任务要求未启动真实服务或访问外部依赖，未开展真实 GMV 验证；当前无剩余 pytest 失败。

与任务单的偏差：无范围偏差。为满足格式验收，仅对获准的八个测试文件执行了 Ruff format。

学习记录更新：未修改；本任务限定只更新任务文件，且未产生新的架构或核心链路结论。

建议审查重点：公开治理入口的权限反例、Cube 错误传播禁止 SQL fallback、召回/合并权限夹具，以及实际 diff 不含生产和洞察运行时改动。

## Claude Code 审查意见

结论：approved（2026-11-01）。

必须修复：无。

- 真实 diff 仅限任务允许的八个测试文件及本任务文件；未修改 `app/`、`frontend/`、`cube/`、配置、权限、语义模型或洞察运行时。
- 更新均为当前接口夹具/调用与断言：真实 departments 集合、Cube 用户/部门/策略签名、auth/permissions、共享 MetricExecutionService、SQL fallback 专用仓储与结构化结果、当前 metrics/审计字段、公开 Casbin 治理入口及召回 alias。
- 未引入危险默认认证、空权限、SQL fallback 或校验旁路；Cube 错误禁止 SQL fallback、治理 503/403、写失败回滚等安全反例仍保留并实际通过。

Claude Code 独立验证：

- 全量 `uv run --frozen --cache-dir .uv-cache pytest -q`：`293 passed, 171 subtests passed`。
- 八文件 `ruff check`：All checks passed；`ruff format --check`：8 files already formatted。
- `git diff --check`：无空白错误；未提交、未推送。

是否需要重新运行完整验证：本任务无需重复；后续真实 GMV 验收仍独立执行。

是否允许进入用户合并审核：可交付用户审核，但不代表允许合并。真实环境未启动，阶段 A 的真实 GMV 门禁仍单独保留。
