---
任务 ID：insight-stage-a-contracts
日期：2026-10-30
状态：approved（全量回归与真实 GMV、AI 归纳、审计、取消及重放验收通过）
当前负责人：Claude Code（待用户交付审核；未提交、未推送、未合并）
基线分支：2026-10-28-洞察agent
基线提交：a3ad1965629b18441049aabc95fa93b95824183a
---

## 任务单

目标：按已确认设计修复洞察报告阶段二公共契约，并完成可证明的回归与真实环境验收。

非目标：

- 不新增模板/报告数据库表、资产 API、模板编辑器、报告历史或默认模板存储。
- 不改变智能问数 `/api/query`、SSE、会话和页面行为。
- 不改变 `insight_report.enabled`、外部服务地址、密钥或部署配置。
- 不提交、推送、合并或修改 `.gitignore`。

相关背景与代码位置：

- 已确认设计：`docs/superpowers/specs/2026-10-28-insight-report-agent-design.md`
- 实施计划：`docs/superpowers/plans/2026-10-30-insight-stage-a-contracts.md`
- 主要运行时：`app/services/insight_report_service.py`
- 公共领域类型：`app/entities/insight.py`
- 归因与 AI：`app/services/insight_attribution.py`、`app/services/insight_claim_validator.py`、`app/services/insight_narrative_service.py`
- 前端归约：`frontend/src/lib/insightState.ts`、`frontend/src/types/insight.ts`

允许修改范围：仅限实施计划各 Task 列出的文件；发现额外依赖时先反馈，不自行扩张。

禁止修改范围：数据库迁移、共享 Cube/权限/缓存实现、问数图节点、无关前端文件、现有未跟踪文件。

接口与兼容性约束：

- 证据 ID 为报告内 `ev_000001` 序列，事实 ID 为 `fact_000001` 序列。
- 原始及派生证据保存 `query_bindings` 和父证据关系；部分证据不能支持肯定归因。
- AI 只能使用受控事实槽位，服务端渲染文本并校验事实类型和极性。
- 新增分析块事件字段仅为 `display_order`；AI 块内部新增 `data.validation.rejected_count`。
- 保持独立 SSE 终态唯一、取消/重放、权限和 `save_report` 未启用存储行为。
- 不改 `/api/query` 公共协议。

实施步骤及用户确认点：

1. Task 1 唯一证据身份与查询绑定。
2. Task 2 完整结果补零、NULL 与结构/异动对账。
3. Task 3 事实绑定、服务端声明渲染与 AI 校验。
4. Task 4 DAG 调度、查询复用和前端稳定顺序。
5. Task 5 全量回归、文档与真实 GMV 验收。

每个 Task 开始前单独获得用户确认；Codex 交付后由 Claude Code 审查真实 diff 和测试输出，再决定修复或进入下一确认点。

验收标准与验证命令：以实施计划逐 Task 命令为准，阶段末至少执行：

```bash
uv run --frozen --cache-dir .uv-cache pytest -q
uv run --frozen --cache-dir .uv-cache ruff check app tests
uv run --frozen --cache-dir .uv-cache ruff format --check app tests
uv run python -c "import app.agent.graph, app.api.routers.query_router, app.api.routers.insight_report_router, app.services.insight_report_service, app.services.query_service"
cd frontend && pnpm test && pnpm build
```

真实 GMV 验收须另行确认环境操作；外部服务未验证不得声称阶段 A 完整通过。

文档更新要求：Task 5 更新 `docs/learning-record.md`、`docs/frontend-learning-record.md` 及本任务文件；不记录原始大段日志或敏感信息。

回滚方案：保留基线提交；未提交改动仅按经审查的具体文件回退，不使用整仓 reset/clean，不触碰用户或其他任务未跟踪文件。配置、数据库和问数共享行为不在本任务改变范围内。

## Codex 实施方案

Task 1（唯一证据身份与查询绑定）局部实施方案，2026-10-30 经用户确认后执行：

1. 基线记录：先运行计划指定的 4 个测试文件确认基线，再开始任何修改。
2. `app/entities/insight.py`：`Evidence` 的未使用单父级字段 `parent_evidence_id` 替换为 `parent_evidence_ids: tuple[str, ...] = ()`，新增 `complete: bool = True`。
3. 新建 `app/services/insight_evidence.py`：
   - `query_fingerprint(cube_query, principal, metadata_release_version)`：规范化 cube_query 加策略版本、指标/列权限、部门范围、语义版本和时区的 SHA-256。
   - `EvidenceRegistry`：按注册顺序分配报告内 `ev_000001` 序列 ID；`bind()` 合并 `payload["query_fingerprint"]`、`payload["query_bindings"]`、父证据 ID 和完整性；`bind_metric()` 统一创建并注册原始指标证据，从 `decision.cube_query` 提取 `metric_member`、时间维度、绝对时间范围、粒度、维度、过滤和语义版本写入 `query_bindings`，调用方通过 `binding` 合并 `period`、`dimension_path`、`parent_filters` 等上下文，不另设字段名。
4. `app/services/insight_report_service.py` 接线：`_generate_events` 改用 `EvidenceRegistry`；`_ensure_totals`、`_trend_block`、`_get_breakdown` 在 `asyncio.gather` 完成后按本期、基期固定顺序注册原始证据；概览/贡献/下钻派生证据经 `bind()` 记录本期、基期父证据 ID 及对账/截断状态；`_graph_block` 用 `dataclasses.replace` 清空提供器临时 ID 后注册，不原地修改返回对象，图谱证据保持 `verified=False`。删除 `_metric_evidence` 与 `_row_literals`（后者迁入 `insight_evidence`）。
5. 测试：`tests/test_insight_evidence.py` 覆盖序列 ID、父级关系、指纹规范化；`tests/test_insight_report_service.py` 集成断言改为捕获叙事服务收到的证据，校验 `ev_\d{6}` 键、父 ID 存在、15 条注册无覆盖、贡献块与下钻块共享首层原始证据、query_bindings 内容和图谱提供器原对象 ID 不变。
6. 严格 TDD 顺序：基线 → 注册器失败测试 → 最小注册器实现 → 集成断言失败 → 服务接线 → 回归与 lint/format 验证。

## Codex 交付报告

Task 1 已交付，2026-10-30。

实际变更文件：

- 新建 `app/services/insight_evidence.py`（`query_fingerprint`、`EvidenceRegistry.bind/bind_metric`）。
- 修改 `app/entities/insight.py`（`Evidence` 多父级关系与 `complete` 标志）。
- 修改 `app/services/insight_report_service.py`（全部报告证据接入注册器）。
- 新建 `tests/test_insight_evidence.py`（2 个单元测试）。
- 修改 `tests/test_insight_report_service.py`（证据身份集成断言）。

TDD 验证记录（按时间顺序保留原始结果）：

- 基线（改动前）：`pytest tests/test_insight_entities.py tests/test_insight_report_service.py tests/test_insight_report_stream.py tests/test_query_service_sse.py -q` → 29 passed。
- RED 1：`pytest tests/test_insight_evidence.py -q` → `ModuleNotFoundError: No module named 'app.services.insight_evidence'`，符合预期。
- RED 2：服务接线前运行更新后的集成测试 → `test_successful_gmv_report_emits_traceable_blocks` 失败于 `'overview-current'` 不匹配 `^ev_\d{6}$`，符合预期；其余 11 个用例仍通过。
- GREEN（计划 Step 6 命令）：`pytest tests/test_insight_evidence.py tests/test_insight_entities.py tests/test_insight_report_service.py tests/test_insight_report_stream.py tests/test_query_service_sse.py -q` → 31 passed。
- 扩展回归（Evidence 其他消费方）：上述 5 个文件加 `tests/test_insight_claim_validator.py`、`tests/test_insight_narrative_service.py`、`tests/test_insight_graph_evidence_service.py` → 58 passed, 5 subtests passed。
- `ruff check`（5 个 Task 1 文件）→ All checks passed。
- `ruff format --check`（5 个 Task 1 文件）→ 5 files already formatted（基线文件原本格式干净，漂移由本次改动产生，已格式化后复检）。
- 导入检查：`import app.services.insight_evidence, app.services.insight_report_service, app.services.insight_narrative_service, app.services.insight_claim_validator, app.services.insight_graph_evidence_service, app.api.routers.insight_report_router` → 通过。
- 既有失败变化：基线 0 失败，交付后 0 失败，无既有失败归因问题。

与计划的偏差说明：

1. `insight_evidence._json_safe` 在计划骨架基础上增加 `Decimal` 分支（`format(value, "f")`），与原报告服务 `_json_safe` 行为对齐，避免真实 Decimal 行数据退化为科学计数法字符串。
2. `bind_metric` 在计划签名上增加 `binding` 关键字参数，用于合并概览/下钻上下文（`period`、`dimension_path`、`parent_filters`、`truncated`）；`member` 未单独绑定，因为下钻成员已由 `parent_filters` 完整锁定，避免重复口径。
3. `Evidence.complete` 字段已建立并默认 `True`；Task 1 不产生 `complete=False` 的证据，补零/NULL 完整性语义属 Task 2。

未验证项（保留，不声明通过）：

- 真实 GMV 外部服务验收未执行（按计划属 Task 5，须另行确认环境）。
- 全量 `pytest -q`、`frontend` 的 `pnpm test && pnpm build` 未运行（Task 1 不涉及前端文件；全量回归属 Task 5）。
- `/api/query` 共享链路未做真实环境回归，仅通过 `tests/test_query_service_sse.py` 模拟层验证无回归。

Git 状态：未提交、未推送；除上述 5 个文件外未触碰其他已跟踪文件；既有未跟踪文件（`CLAUDE.md`、`artifacts/` 等）和设计文档既有修改均未改动。

## Claude Code 审查意见

结论：changes_requested（2026-10-30，Task 1）。

必须修复：

1. [高] `app/services/insight_report_service.py:534-553`、`:957-977`、`:1049-1071`：概览、贡献和下钻派生证据调用 `EvidenceRegistry.bind()` 时只传入局部 `binding`，没有按实施计划 Step 5 合并继承原始证据的 `query_bindings`。当前概览派生证据缺少时间维度、绝对时间范围、过滤和维度路径；贡献/下钻派生证据缺少指标、期间和绝对时间范围，也均未保存对应来源查询的 `query_fingerprint`。仅依赖父 ID 间接追溯不能满足“每份指标证据至少绑定”的已确认设计契约，也不足以让 Task 3 从事实本身校验周期、过滤和指标。应在 `EvidenceRegistry.bind()` 或统一报告接线中实现明确的父级绑定继承（多父级不得互相覆盖期间等有歧义字段），并补充派生证据的集成断言；不要只断言原始证据。
2. [中] `app/services/insight_report_service.py:1049-1072`、`:1100-1119`：深层下钻的派生证据仅父链到本层两条原始查询，未链接所选父成员的上一层派生证据；`query_bindings` 也没有记录当前展开成员，不能完整表达“总量 → 选中父成员 → 本层成员”的归因链。应保存必要的上游派生证据 ID 及当前成员/父成员绑定，并增加至少两层下钻的父链和成员上下文断言。

已核实通过的部分：报告证据统一使用 `ev_000001` 序列；本期、基期在 `gather` 后固定注册；首层贡献与下钻复用同一原始证据；原始证据含规范化查询绑定及权限/语义指纹；图谱注册不修改提供器原对象且保持 `verified=false`。未发现旧 `parent_evidence_id` 消费方或绕过注册器的报告证据写入点。

Claude Code 实际复验（项目根目录）：

- 计划 Step 6 五个测试文件：`31 passed`。
- 加入 claim、narrative、graph evidence 消费方的八个测试文件：`58 passed, 5 subtests passed`。
- 五个 Task 1 文件 `ruff check`：通过；`ruff format --check`：`5 files already formatted`。
- 指定洞察模块及路由导入检查：通过；`git diff --check`：无格式错误。
- 当前真实差异限于任务允许的后端/测试文件及本审查记录；设计文档和既有未跟踪文件未纳入 Task 1 审查，也未被修改。

可选建议：`tests/test_insight_evidence.py` 可补充权限集合、部门范围或时区相关指纹变化的反例，避免只验证语义版本变化。

是否需要重新运行完整验证：修复后重跑上述定向及扩展回归、Ruff、格式和导入检查；全量后端、前端及真实 GMV 验收仍按 Task 5 执行。

是否允许进入用户合并审核：否。先由 Codex 在 Task 1 范围内修复并复验，Claude Code 复审通过后，才可请求用户确认 Task 2；不提交、不合并。

## Codex 修复交付报告（第二轮，2026-10-30）

任务 ID：insight-stage-a-contracts（Task 1 审查问题修复）。

状态：implemented，待 Claude Code 复审。

实际修改文件：

- `app/services/insight_evidence.py`：`EvidenceRegistry.bind()` 在存在父证据时经新增 `_inherited_query_context()` 继承来源查询上下文；只合并携带单数 `query_fingerprint` 的原始查询父级（派生父级仅保留父链），各父级一致字段提升顶层，期间等歧义字段保留在 `query_bindings["period_scopes"]` 与 `query_bindings["time_ranges"]` 集合内（不做覆盖式 update），来源指纹以 `payload["query_fingerprints"]`（按期间键控）保存。
- `app/services/insight_report_service.py`：概览派生 binding 增加 `dimension_path: []`；贡献派生与下钻首层派生的父证据 ID 追加总量派生证据；下钻循环在保持既有注册时序与降级行为的前提下，为每层派生证据记录上一层派生证据 ID 及 `parent_member`（展开父成员）/ `member`（本层选中成员，仅继续展开时）绑定。
- `tests/test_insight_evidence.py`：新增 2 个单元测试（多父级继承与歧义字段期间集合、派生父级只贡献父链不并入查询绑定）。
- `tests/test_insight_report_service.py`：新增 1 个集成测试，直接断言概览/贡献派生证据自身的 metric_member、time_dimension、time_ranges、filters、dimension_path、reconciled/truncated 与来源指纹集合，以及至少两层下钻的父链（含总量派生与上一层派生）和成员上下文；含反例（第二层指纹必须等于本层原始查询指纹，而非第一层）。

行为变化：

- 派生指标证据（概览/贡献/各层下钻）自身保存完整来源查询上下文与来源查询指纹集合，不再仅依赖父 ID 间接追溯；本期/基期歧义字段以期间集合表达，comparison 不覆盖 current。
- 下钻派生证据父链表达"总量派生 → 上一层派生 → 本层原始查询"，绑定展开父成员与本层选中成员；不新增查询、不改变查询行为与注册数量（仍 15 条）、不改变 SSE 公共字段（新增键均在证据 payload 内部）。

验证命令及真实结果（项目根目录）：

- 修复前基线：8 个验收测试文件 `58 passed, 5 subtests passed`。
- RED：新增 3 个测试按预期失败（派生证据缺继承绑定与父链，断言 `!= None` 失败），其余 14 个不受影响。
- GREEN：`uv run --frozen --cache-dir .uv-cache pytest tests/test_insight_evidence.py tests/test_insight_entities.py tests/test_insight_report_service.py tests/test_insight_report_stream.py tests/test_query_service_sse.py tests/test_insight_claim_validator.py tests/test_insight_narrative_service.py tests/test_insight_graph_evidence_service.py -q` → `61 passed, 5 subtests passed`。
- `ruff check`（5 个 Task 1 文件）→ All checks passed。
- `ruff format --check`（5 个 Task 1 文件）→ 5 files already formatted（本轮改动产生的漂移已用 `ruff format` 处理后复检）。
- 导入检查：`import app.services.insight_evidence, app.services.insight_report_service, app.services.insight_narrative_service, app.services.insight_claim_validator, app.services.insight_graph_evidence_service, app.api.routers.insight_report_router` → 通过。
- 既有失败变化：修复前 0 失败，修复后 0 失败。

与任务单的偏差：

- 指纹集合字段命名为 payload 级 `query_fingerprints`（与既有 payload 级单数 `query_fingerprint` 对齐）；期间完整绑定保存于 `query_bindings["period_scopes"]`，`time_ranges` 为明确的时间范围集合投影；均未进入 SSE 公共字段。
- 首层贡献/下钻派生额外链接总量派生证据（依据计划 Step 5"必要的上游证据 ID"），使归因链自总量起完整可追溯。
- 成员上下文字段名为 `parent_member` / `member`（`{"dimension", "value"}` 结构）；末层停止展开时不写 `member`，首层不写 `parent_member`。

未验证项与风险（保留，不声明通过）：

- 真实 GMV 外部服务验收未执行（属 Task 5）。
- 全量 `pytest -q`、前端 `pnpm test && pnpm build` 未运行（本次不涉及前端文件；全量回归属 Task 5）。
- `/api/query` 共享链路仅经 `tests/test_query_service_sse.py` 模拟层验证无回归。

建议审查重点：

- `_inherited_query_context` 合并规则：一致字段提升与 `period_scopes`/`time_ranges`/`query_fingerprints` 集合结构，派生父级按是否携带单数指纹跳过。
- `_drilldown_block` 循环重构的行为等价性（stop_reason/status/attribution_failed 各分支与注册时序不变，集成测试仍断言 15 条注册与共享首层原始证据）。
- 新增绑定字段 `parent_member`/`member` 与 payload 键 `query_fingerprints` 是否满足 Task 3 事实校验对周期、过滤和指标的消费预期。

## Claude Code 第二轮复审意见（2026-10-30）

结论：approved（仅 Task 1）。

必须修复：无。上一轮两项问题均已在真实代码及测试中闭环：

- `app/services/insight_evidence.py:59-131` 从原始查询父级继承绑定；本期/基期上下文通过 `period_scopes`、`time_ranges` 和 `query_fingerprints` 分开保存，未用 comparison 覆盖 current。派生父级只贡献父链，不把上游成员或指纹混入本层来源查询。
- `app/services/insight_report_service.py:961-984`、`:1040-1169` 已连接总量及逐层派生证据，保存 `parent_member` / `member`；下钻停止原因、状态、降级和首层证据复用保持既有行为，注册数量未增加。
- 新增单元和集成测试直接断言派生证据自身的绑定与指纹，并用第二层指纹不得等于第一层指纹的反例防止错误继承，不再只依赖父 ID 间接追溯。

Claude Code 独立复验：

- 八个定向及 Evidence 消费方测试文件：`61 passed, 5 subtests passed`。
- 补跑报告 API、归因、查询计划、模板提供器和查询审计：`58 passed, 2 subtests passed`。
- 五个 Task 1 文件 Ruff lint/format、六个指定模块导入、`git diff --check`：通过。
- 真实文件边界符合 Task 1 与修复任务单；设计文档和其他既有未跟踪文件未纳入本次实现。

可选建议：无阻断建议。Task 3 应直接消费本期/基期明确的期间集合及成员绑定，不要重新引入全局数字集合或无期间区分的单值覆盖。

是否需要重新运行完整验证：Task 1 不需要重复定向验证；阶段末仍须执行全量后端、前端和真实 GMV 验收。

是否允许进入用户合并审核：Task 1 可交付用户审核，但不代表允许合并。是否开始 Task 2、是否提交或合并均由用户另行决定；当前未提交、未推送。

## 用户确认与最终结论

## Claude Code 第三轮审查补充（2026-10-30）

结论：changes_requested；上一轮 `approved` 结论因新验证出的来源键冲突撤回，仅针对 Task 1，不影响其他已确认行为。

必须修复：

1. [高] `app/services/insight_evidence.py:104-114`：`scopes` 与 `fingerprints` 以 `bindings["period"]` 作为唯一键，同期间多个原始父查询会相互覆盖。Claude Code 已用两个 `period="current"`、父过滤分别为 A/B 的原始证据最小复现：派生证据只保留 B 的 `fp-b` 和过滤绑定，A 的来源指纹及上下文丢失。多父级契约不能以期间代替来源身份。应使用稳定且唯一的来源键（例如父证据 ID），或保留独立来源集合并另建期间索引；同时兼容现有 current/comparison 读取方式，避免 Task 3 再次引入歧义。补充同期间、不同父过滤/维度路径的回归测试，以及对应指纹不丢失的反例。

其余上一轮通过项不重复 reopen：下钻父链、成员绑定、注册时序、降级行为和定向回归均已核实。修复范围仍限 Task 1；不得进入 Task 2。

是否需要重新运行完整验证：是，重跑八个定向测试文件、Ruff、格式、导入及相关相邻回归。

是否允许进入用户合并审核：否。先完成第三轮修复及复审，再由用户决定后续 Task 或提交。

## Codex 修复交付报告（第三轮，2026-10-30）

任务 ID：insight-stage-a-contracts（Task 1 第三轮来源键冲突修复）。

状态：implemented，待 Claude Code 复审。

实际修改文件：

- `app/services/insight_evidence.py`：`_inherited_query_context()` 来源集合改以来源证据 ID（父 `evidence_id`）作为稳定唯一键，`scopes`/`fingerprints` 不再以 `bindings["period"]` 为键，同期间多个原始父查询各自保留绑定与指纹。
- `tests/test_insight_evidence.py`：新增 3 个同期间多来源回归测试；更新 2 个既有测试的集合键预期（期间键 → 来源证据 ID 键）。
- `tests/test_insight_report_service.py`：仅兼容调整 4 处 `time_ranges`/`query_fingerprints` 断言的键预期（期间键 → 来源证据 ID 键），不断言内容弱化。

来源键与兼容结构（均为证据 payload 内部键，未进入 SSE 公共字段）：

- `payload["query_fingerprints"]`：`{来源证据 ID: query_fingerprint}`，每个原始来源一份，同期间不覆盖。
- `query_bindings["source_scopes"]`：`{来源证据 ID: 完整 query_bindings}`，替代原 `period_scopes`（键含义变化，旧名不再使用）。
- `query_bindings["time_ranges"]`：`{来源证据 ID: time_range}` 的明确投影，与来源集合同键。
- `query_bindings["period_index"]`：`{period: [来源证据 ID, ...]}`，current/comparison 便捷读取经期间索引定位来源键，再取绑定与指纹；同期间多来源以列表并列表达，不做单值覆盖。
- 顶层提升规则不变：仅各来源一致字段提升，歧义字段只保留在来源集合内。

行为变化：

- 两个 `period="current"`、`parent_filters` 分别为 A/B 的原始父证据绑定到同一派生证据时，fp-a 与 fp-b 及各自过滤绑定均保留（第三轮复现案例已转为回归测试）。
- 查询、注册 ID、注册数量、下钻父链、成员绑定与降级行为不变；未新增 SSE 公共字段。

TDD 验证记录（项目根目录，按时间顺序）：

- 修复前基线：8 个验收测试文件 `61 passed, 5 subtests passed`。
- RED：先写测试并运行 `pytest tests/test_insight_evidence.py tests/test_insight_report_service.py -q` → `6 failed, 14 passed`；失败为 3 个新增同期间用例（覆盖 current/current + 不同 parent_filters、current/current + 不同 dimension_path、同期间成组 + comparison 便捷读取）与 3 个更新到来源键契约的既有断言，其余用例不受影响。
- GREEN：`uv run --frozen --cache-dir .uv-cache pytest tests/test_insight_evidence.py tests/test_insight_entities.py tests/test_insight_report_service.py tests/test_insight_report_stream.py tests/test_query_service_sse.py tests/test_insight_claim_validator.py tests/test_insight_narrative_service.py tests/test_insight_graph_evidence_service.py -q` → `64 passed, 5 subtests passed`。
- `ruff check`（5 个指定文件）→ All checks passed。
- `ruff format --check`（5 个指定文件）→ 5 files already formatted（本轮改动产生的漂移已用 `ruff format` 处理后复检，仅触及本轮编辑块）。
- 导入检查：`import app.services.insight_evidence, app.services.insight_report_service, app.services.insight_narrative_service, app.services.insight_claim_validator, app.services.insight_graph_evidence_service, app.api.routers.insight_report_router` → 通过。
- 既有失败变化：修复前 0 失败，修复后 0 失败；现有 current/comparison、派生父级只贡献父链和深层下钻测试全部保留并通过。

与任务单的偏差：

- 期间集合字段由 `period_scopes` 更名为 `source_scopes`（键由期间改为来源证据 ID，旧名会误导键语义）；`time_ranges` 同步改为来源证据 ID 键。Task 3 尚未消费这些键，无其他代码消费方，影响仅限两个测试文件的键预期。
- `period_index` 采用"期间 → 来源键列表"的一致类型，同期间多来源不降级为单值，避免 Task 3 再次引入歧义。

未验证项与风险（保留，不声明通过）：

- 真实 GMV 外部服务验收未执行（属 Task 5）。
- 全量 `pytest -q`、前端 `pnpm test && pnpm build` 未运行（本次不涉及前端文件；全量回归属 Task 5）。
- `/api/query` 共享链路仅经 `tests/test_query_service_sse.py` 模拟层验证无回归。
- 集合键结构（`source_scopes`/`period_index`/来源键化的 `time_ranges` 与 `query_fingerprints`）系第二轮起在实现中引入，设计文档与实施计划均未逐字描述这些键；按任务边界本轮未改动设计文档，文档统一留待 Task 5。

建议审查重点：

- `_inherited_query_context` 新键结构：`source_scopes`/`time_ranges` 以来源证据 ID 为键、`period_index` 期间索引的构造与顺序（按 `parent_evidence_ids` 传入顺序）。
- 新增 3 个同期间回归测试是否覆盖第三轮复现案例及指纹不丢失反例；既有断言更新是否仅为键迁移、未削弱多父级契约。

## Claude Code 第三轮复审结论（2026-10-30）

结论：approved（仅 Task 1）。

必须修复：无。第三轮指出的同期间来源覆盖已闭环：

- `app/services/insight_evidence.py:96-138` 以父证据 ID 键控 `source_scopes`、`time_ranges` 和 `query_fingerprints`；`period_index` 以“期间 → 来源 ID 列表”保留同期间全部来源，不再以期间覆盖来源身份。
- 只有各来源一致的字段提升顶层；不同过滤或维度路径仅保留在来源集合，不产生误导性的单值上下文。
- 新增同期间不同过滤、不同维度路径及 current/comparison 混合索引测试；既有断言只做键结构迁移，未削弱父链和指纹要求。

Claude Code 独立复验：

- 八个定向及 Evidence 消费方测试文件：`64 passed, 5 subtests passed`。
- 报告 API、归因、查询计划、模板提供器和查询审计：`58 passed, 2 subtests passed`。
- 原 current/current、过滤 A/B 最小案例：两个来源的绑定、指纹和期间索引均独立保留。
- 五个 Task 1 文件 Ruff lint/format、六个指定模块导入、`git diff --check`：通过。
- 文件范围符合第三轮任务单，未修改服务实体逻辑、设计文档或其他既有未跟踪文件。

可选建议：Task 3 消费期间上下文时必须通过 `period_index` 定位来源 ID，再读取 `source_scopes` / `query_fingerprints`；不得把期间键直接当来源键，也不得取列表首项代表全部来源。

是否需要重新运行完整验证：Task 1 不需要重复定向验证；阶段末仍须执行全量后端、前端和真实 GMV 验收。

是否允许进入用户合并审核：Task 1 可交付用户审核，但不代表允许合并。是否开始 Task 2、是否提交或合并由用户另行决定；当前未提交、未推送。

## Codex 交付报告（Task 2，2026-10-30）

任务 ID：insight-stage-a-contracts（Task 2：完整结果补零、NULL 与结构/异动对账）。

状态：implemented，待 Claude Code 复审。

实际修改文件：

- `app/services/insight_attribution.py`：`AttributionResult` 增加 `current_reconciled`/`baseline_reconciled`；`calculate_additive_attribution` 新增 `current_complete`/`baseline_complete`（默认 `False`，安全拒绝）；新增 `StructureAttributionResult` 与 `calculate_structure_contribution`；`show_structure` 补入未映射值非负条件。
- `app/services/insight_report_service.py`：新增 `_required_total` 主指标门禁与 `_refresh_completeness` 原始证据完整性登记；`_member_values` 返回 `(mapped, unmapped, has_null_metric)`，`None` 指标值不再经 `_decimal` 补零；`_get_breakdown` 支持 `include_baseline=False`（结构块只查本期）并在调用归因前计算两期完整性；`_contribution_block` 结构分支使用 `calculate_structure_contribution`；`_execute_numeric_blocks` 对贡献块做最小错误隔离；`_project_rows` 结构“其他”不再因 `baseline=None` 误判缺失。
- `tests/test_insight_attribution.py`：既有用例显式传入完整性标志；新增 5 个用例（完整两期补零、不完整不补零、分期对账标志、结构只用本期、结构不完整/负数参与值抑制占比）。
- `tests/test_insight_report_service.py`：新增 5 个集成用例（主指标无行、主指标 NULL、无概览块时门禁穿透隔离、完整两期新增成员对账、基期分组失败隔离）；更新结构块查询次数（4→3）与 TopN“其他”场景（改由基期 NULL 触发缺失并断言证据 `complete=False`）。

行为变化：

- 完整两期（未截断、无 NULL、父级值可得）且 `empty_member_policy="missing"` 时，单边缺失成员按零参与补集并标 `new`/`lost`；任一期间不完整时保留 `missing` 且 `reconciled=false`。
- `reconciled = current_reconciled and baseline_reconciled`，两期分别校验成员合计加未映射值与父级值；`calculate_additive_attribution` 默认不完整即拒绝补零。
- 结构块只执行本期分组查询（常态计划减少 1 次查询），只派生本期原始证据与一条派生证据，不虚构基期证据或指纹；`data.reconciled` 与派生绑定取 `current_reconciled`。
- 主指标本期/基期总量无行或指标值为 NULL 时抛出 `QueryExecutionError("insight_metric_value_missing", "主指标结果缺失，无法建立洞察证据", False)`，整报告失败终态，不产生成功概览；该错误码与预算耗尽穿透贡献块隔离。
- 贡献块（结构/异动）查询失败降级为 `status="error"` 块并继续其他独立分支；异动块失败置 `attribution_failed` 停止下钻；结构块失败不影响下钻链（下钻由异动脉络驱动）。
- 原始分组证据在截断或含 NULL 指标值时登记 `complete=False`；贡献/下钻派生证据 `complete` 取对账结果。下钻、趋势、概览行为及注册数量（15 条）不变；未改 SSE 公共字段。

TDD 验证记录（项目根目录，按时间顺序）：

- Task 2 基线：`pytest tests/test_insight_attribution.py tests/test_insight_evidence.py tests/test_insight_report_service.py tests/test_insight_query_planner.py -q` → `53 passed`。
- RED：归因文件 `ImportError: cannot import name 'calculate_structure_contribution'`（收集失败）；报告文件 `6 failed, 11 passed`（两个门禁用例、完整两期 new/lost、基期失败隔离、结构查询次数、TopN 证据完整性均按预期失败）。
- GREEN（归因层）：`pytest tests/test_insight_attribution.py -q` → `12 passed`。
- GREEN（服务接线）：两个定向文件 → `29 passed`。
- 审查自查发现两处偏差并修正：结构占比按设计 5.3 改为全局抑制（任一成员或未映射值为负、父级本期<=0 均不展示），补 `test_structure_hides_share_for_negative_participants`；`insight_metric_value_missing` 穿透贡献块隔离（主指标缺失必须整报告失败），补 `test_missing_main_metric_fails_even_without_overview_block`。
- 验收命令 1：`uv run --frozen --cache-dir .uv-cache pytest tests/test_insight_attribution.py tests/test_insight_evidence.py tests/test_insight_report_service.py tests/test_insight_query_planner.py -q` → `64 passed`。
- 验收命令 2（13 个文件）：`uv run --frozen --cache-dir .uv-cache pytest tests/test_insight_evidence.py tests/test_insight_entities.py tests/test_insight_report_service.py tests/test_insight_report_stream.py tests/test_query_service_sse.py tests/test_insight_claim_validator.py tests/test_insight_narrative_service.py tests/test_insight_graph_evidence_service.py tests/test_insight_report_api.py tests/test_insight_attribution.py tests/test_insight_query_planner.py tests/test_insight_template_provider.py tests/test_insight_query_audit_service.py -q` → `133 passed, 7 subtests passed`。
- `ruff check`（5 个指定文件）→ All checks passed。
- `ruff format --check`（5 个指定文件）→ 5 files already formatted（改动产生的漂移已用 `ruff format` 处理后复检）。
- 导入检查：`import app.services.insight_attribution, app.services.insight_evidence, app.services.insight_report_service, app.api.routers.insight_report_router` → 通过。
- 既有失败变化：修复前 0 失败，修复后 0 失败。

与任务单/计划的偏差：

- 结构占比展示条件采用设计 5.3 的全局抑制口径（任一参与成员或未映射值为负、父级本期<=0 时全部不展示），而非计划示例的逐成员判断；与异动 `show_structure` 现有行为一致。
- 未修改 `app/services/insight_evidence.py`：原始证据 `complete=False` 通过注册后以 `dataclasses.replace` 更新注册表条目实现（证据 ID 不变），避免扩张文件范围；Task 1 来源键结构（`source_scopes`/`period_index`/`query_fingerprints`）未动。
- `_get_breakdown` 缓存键加入 `include_baseline`，结构块与异动/下钻不再共享缓存条目；同一计划同时含结构与异动块时本期分组查询会各执行一次（查询复用属 Task 4）。
- 贡献块隔离仅豁免 `insight_query_budget_exhausted` 与 `insight_metric_value_missing`（维持整报告失败语义）；趋势、概览失败仍终止报告，与现状一致；`depends_on` 感知的错误传播属 Task 4 DAG 范围，未实施。
- `attribution_failed` 仅由异动块部分/失败置位（原为任意贡献块），结构块降级不再阻断下钻；下钻自身仍以首层异动脉络对账为准。

未验证项与风险（保留，不声明通过）：

- 真实 GMV 外部服务验收未执行（属 Task 5）。
- 全量 `pytest -q`、前端 `pnpm test && pnpm build` 未运行（本次不涉及前端文件；全量回归属 Task 5）。
- `/api/query` 共享链路仅经 `tests/test_query_service_sse.py` 模拟层验证无回归。
- 结构块在含趋势/AI 的完整模板中的展示效果仅经自定义计划集成测试覆盖，未做真实前端验收。

建议审查重点：

- `_get_breakdown` 两期完整性计算与 `include_baseline=False` 分支的证据注册（单本期原始证据、父链含总量派生、`period_index` 只含 current）。
- 贡献块隔离的豁免集合与降级文案；基期失败场景下结构成功、异动 error、下钻抑制、唯一 `report_result partial` 的端到端断言。
- `_required_total` 双期间门禁与 `_decimal` 补零边界的划分（趋势序列值仍走 `_decimal`，未纳入本 Task）。
- `_refresh_completeness` 注册后更新的做法是否接受，或应在 Task 3 一并评估是否给 `bind_metric` 增加 `complete` 参数。

## Claude Code 审查意见（Task 2，2026-10-30）

结论：changes_requested。

必须修复：

1. [高] `app/services/insight_report_service.py:920-934`、`:946-959`：结构块投影为“其他”和“未映射”单独重算 `structure_share`，绕过了 `calculate_structure_contribution()` 的完整性和负数参与者全局抑制规则。Claude Code 已做两个最小复现：`complete=False` 且未映射值为 20 时，原始成员占比均为 `None`，但投影的“未映射”错误输出 `0.2`；本期含负数成员时，原始成员占比均被抑制，但 Top N 余量“其他”仍错误输出 `0.1`。这使部分/不可用于结构归因的证据产生看似有效的占比，违反设计 5.3。应在投影层沿用同一全局准入条件（完整、对账通过、父级本期>0、全部成员及未映射值非负），或传递统一的展示许可，不得分别为“其他/未映射”重算一套较宽松规则。补充不完整/未映射、负数成员触发 Top N“其他”以及合法“其他/未映射”仍可展示的集成测试。

已核实通过：完整两期补零与分期对账、NULL 主指标门禁、结构只本期查询及证据父链、基期失败隔离、Task 1 来源键与下钻行为。独立复验计划四文件 `64 passed`；扩展十三文件 `133 passed, 7 subtests passed`；Ruff、格式、导入及 `git diff --check` 通过。上述投影边界未被这些测试覆盖。

是否需要重新运行完整验证：修复后重跑 Task 2 计划及扩展回归、Ruff、格式和导入检查。

是否允许进入用户合并审核：否。先在 Task 2 范围内修复并复审，不进入 Task 3，不提交、不合并。

## Codex 修复交付报告（Task 2 结构投影抑制，2026-11-01）

状态：in_review；当前负责人：Claude Code。

实际修改文件：

- `app/services/insight_report_service.py`：`_project_rows` 在 Top N 展示截断前，基于全部原始成员计算一次 `show_structure_share`，并同时用于原始成员、余量“其他”和“未映射”的 `structure_share` 投影。
- `tests/test_insight_report_service.py`：新增本期区域行夹具入口和 3 个报告服务集成用例，覆盖不完整未映射、负数成员触发 Top N“其他”、合法完整“其他/未映射”。
- 本任务文件：仅更新 Task 2 修复状态、负责人和本交付报告。

修复规则：

- 结构占比准入统一为 `current_reconciled`、父级本期值大于零、全部原始成员本期值非空且非负、未映射值非负；`current_reconciled` 已包含完整性与本期对账条件。任一条件不满足时，原始成员、“其他”和“未映射”的占比全部为 `None`。
- 全局准入在 Top N 截断前对全量成员求值；Top N 仍只做展示截断。“其他”的 Decimal 合计与状态、缺失成员不进入合计、未映射行生成条件均未改；异动与下钻分支未改。

TDD 与真实验证输出（项目根目录）：

- 修复前基线：Task 2 四文件命令 → `64 passed`。
- RED：先新增集成测试并运行三个定向用例 → `2 failed, 1 passed, 18 deselected`；不完整场景“未映射”实际为 `0.2` 而非 `None`，负数成员 Top N 场景“其他”实际为 `0.1` 而非 `None`，合法完整对照通过。
- GREEN：最小实现后同三个定向用例 → `3 passed, 18 deselected`。
- 四文件验收命令 → `67 passed`。
- 任务单十三文件扩展回归命令 → `136 passed, 7 subtests passed`。
- 五文件 `ruff check` → `All checks passed!`；初次 `ruff format --check` 报告两个本轮编辑文件需格式化，仅格式化这两个相关文件后复检 → `5 files already formatted`。
- 指定模块导入 `app.services.insight_attribution, app.services.insight_evidence, app.services.insight_report_service, app.api.routers.insight_report_router` → 退出码 0。
- `git diff --check` 无格式错误；既有设计文档仅出现行尾转换提示，本轮未修改该文件。

与任务单的偏差：无范围或行为偏差。合法完整用例在 RED 阶段作为通过对照，两个缺陷用例均先按预期失败后再转绿。

未验证项与风险：

- 未运行全量 `pytest -q`，未运行前端测试或构建；本报告仅声明上述定向与十三文件扩展回归结果。
- 真实 GMV 外部服务验收未执行，仍属 Task 5；未声称阶段 A 或真实 GMV 全量通过。
- `/api/query` 未做真实环境回归，仅由十三文件中的 `tests/test_query_service_sse.py` 模拟层覆盖。
- 未进入 Task 3，未修改 EvidenceRegistry 来源键、公共接口、权限、配置、数据库、前端、设计文档、备份或 artifacts；未提交、推送或合并。

## Claude Code 复审结论（Task 2 结构投影修复，2026-11-01）

结论：approved（仅 Task 2；Task 1 已批准结论不变）。

必须修复：无。上一轮结构投影缺口已闭环：

- `app/services/insight_report_service.py:854-978` 在 Top N 截断前对全部原始成员求值，统一 `show_structure_share`；原始成员、“其他”和“未映射”共用同一准入，包含 `current_reconciled`、父级本期大于零、全部成员非空且非负、未映射值非负。
- 新增集成测试覆盖不完整未映射、负数成员触发 Top N“其他”及合法完整“其他/未映射”；合法结果仍为 `0.5 / 0.3 / 0.2`，没有以全面隐藏占比代替修复。

Claude Code 独立复验：

- Task 2 四文件：`67 passed`。
- 十三文件扩展回归：`136 passed, 7 subtests passed`。
- 五个相关文件 Ruff lint/format、指定模块导入、`git diff --check`：通过。
- 原两个最小错误案例均已抑制；合法正例仍正确，已由独立最小复验确认。
- 文件边界符合 Task 2 修复任务，未修改 EvidenceRegistry 来源键、公共协议、前端或既有设计文档。

可选建议：无阻断建议。Task 3 注册结构事实时应继续只使用完整且对账通过的行，不复用本 Task 之前的宽松投影逻辑。

是否需要重新运行完整验证：Task 2 不需要重复定向验证；阶段末仍须执行全量后端、前端和真实 GMV 验收。

是否允许进入用户合并审核：Task 2 可交付用户审核，但不代表允许合并。是否开始 Task 3、是否提交或合并由用户另行决定；当前未提交、未推送。

## Codex 交付报告（Task 3，2026-11-01）

任务 ID：insight-stage-a-contracts（Task 3：事实绑定、服务端声明渲染与 AI 校验）。

状态：in_review，待 Claude Code 审查。

实际修改文件：

- 新建 `app/services/insight_fact_registry.py`：`FactRegistry`、`evidence_period_sources`、`percentage_display`。
- 修改 `app/entities/insight.py`：新增 `InsightFact`、`NarrativeResult`，扩展 `InsightClaim` 的 `claim_form`、`fact_ids`、`text_template`。
- 修改 `app/services/insight_claim_validator.py`：改为 `validate_claims(claims, evidence, facts)`，服务端渲染并执行事实、证据、类型、极性和措辞校验。
- 修改 `app/services/insight_narrative_service.py`：接收事实映射，返回 `NarrativeResult`，只解析受控字段并计算 `rejected_count`。
- 修改 `app/services/insight_report_service.py`：同一报告创建并传递 `FactRegistry`，注册概览、趋势、结构、异动及下钻事实，AI 成功块写入拒绝计数。
- 修改 `prompts/insight_summary.prompt`：要求模型只选择事实和受控句式。
- 新建 `tests/test_insight_fact_registry.py`；修改 `tests/test_insight_claim_validator.py`、`tests/test_insight_narrative_service.py`、`tests/test_insight_report_service.py`。
- 本任务文件：更新 Task 3 状态、负责人和交付报告。

事实、渲染与校验行为：

- 事实 ID 按注册顺序使用 `fact_000001` 序列。派生证据期间读取经 `period_index` 定位来源 ID，再读取 `source_scopes` 和 `query_fingerprints`；需要单一来源的数值口径遇到同期间多来源会明确拒绝，不以期间为来源键或取首项代替。
- 概览注册本期、基期、变化额和可计算的变化率；趋势只注册实际返回且指标值非 NULL 的时间桶；结构仅注册完整对账行的 `structure_share`；异动及下钻按展示行注册本期、基期、变化额和可计算的净变化贡献率。百分比由服务端从 `Decimal` 生成，派生事实保存 `source_fact_ids`。
- 合成“其他”使用 `其他（Top N 余量）`，合成“未映射”使用 `未映射（空维度成员）`，并在维度路径保存 `synthetic` 标记；真实同名成员仍按普通成员处理。部分、未对账或截断证据不注册肯定归因事实。
- 数值声明只从 `member/value/display/period_label` 事实槽位渲染，模型 `text` 和证据全局 `number_literals` 不参与校验。未知占位符、残留括号或数字、非受控数值措辞、缺失值、未知事实、无证据、非精确证据集合、未验证/不完整证据均拒绝。
- `claim_type/claim_form/value_kind` 严格匹配，正/负/零变化分别校验增长、下降、持平。指标、周期和成员改写反例（包括注册表之外的别名/成员）均不能进入结果。图谱只允许无数字、非因果的 `graph_relation`；`incomplete_data/unsupported_cause` 只允许无事实、无数字的限制声明。

Prompt 与 AI 协议：

- Prompt 仅包含允许块的 ID、类型、状态、证据引用和警告，证据的 `source/verified/complete` 状态，以及允许事实的 `fact_id/evidence_id/value_kind/display_literals/period_label/member/dimension_path`。
- 不投影 `Evidence.payload`、完整块 `data`、Cube 行、原始大结果或全局 `number_literals`；允许块之外的事实和证据同时从 Prompt 与校验范围剔除。
- `_parse_claims` 只读取 `claim_type/claim_form/fact_ids/text_template/evidence_refs`；`rejected_count = len(parsed) - len(valid)`，全部无效仍抛 `insight_llm_validation_failed`。预算和熔断调用路径未改。
- AI 成功块仅新增 `data.validation.rejected_count`；声明仍只输出既有 `text/claim_type/evidence_refs`。失败降级块保持原结构，未新增其他 SSE 公共字段。

TDD 与真实验证输出（项目根目录）：

- 基线：十三文件扩展回归 → `136 passed, 7 subtests passed`。
- RED 1：事实/校验测试 → 缺少 `app.services.insight_fact_registry` 和 `InsightFact`，符合预期。
- RED 2：实体和注册器后，校验测试因旧两参数 `validate_claims` 失败，百分比 `25.00%` 与预期 `25%` 不符；实现后两文件 → `18 passed, 39 subtests passed`。
- RED 3：叙事测试 `8 failed`，均为 `summarize()` 尚未接收 `facts`；实现后三文件 → `26 passed, 39 subtests passed`。
- RED 4：报告集成 `8 failed, 15 passed`，失败为服务尚未创建/传递事实表；接线后报告文件 → `23 passed`。
- 自审补充 RED：注册表之外成员/指标别名的 2 个子用例失败；`value=None` 但有展示值的定向用例失败。收紧后三文件 → `27 passed, 41 subtests passed`。
- 最终 Task 3 四文件验收命令（任务单原命令）→ `50 passed, 41 subtests passed`。
- 最终十四文件扩展回归命令（任务单原命令）→ `144 passed, 43 subtests passed`。
- 九文件 `ruff check` → `All checks passed!`；`ruff format --check` → `9 files already formatted`。
- 指定模块导入命令（含 `insight_fact_registry`、校验、叙事、报告服务和报告路由）→ 退出码 0。
- `git diff --check` → 无格式错误；仅有 Git 的既有行尾转换提示。

与计划的实现说明：

- 在新事实模块中增加 `EvidencePeriodSource/evidence_period_sources` 和 `percentage_display` 辅助，用于显式执行 Task 1 来源键读取与服务端百分比展示，未修改 `EvidenceRegistry` 或其来源键结构。
- 为防止模型用未注册别名或成员改写同值事实，数值模板在“无数字/括号”之外还限制为受控业务连接词和标点；图谱与限制声明保留其受控自由文本，不套用该数值词表。
- 结构块按“只注册 `structure_share`”约束，不登记行级本期事实；其 `source_fact_ids` 指向概览本期父值事实。变化和净变化贡献事实分别指向行级本期/基期/变化及父级变化事实。

未验证项与风险：

- 未运行全量 `pytest -q`，未运行前端测试或构建；本报告只声明上述四文件和十四文件定向回归。
- 真实 GMV 外部服务验收未执行，仍属 Task 5；未声称阶段 A、真实 GMV 或真实 LLM 全量通过。
- `/api/query` 未做真实环境回归，仅由 `tests/test_query_service_sse.py` 模拟层覆盖。
- 未进入 Task 4，未实现 DAG、查询复用或 `display_order`；未改公共接口、权限、配置、数据库、前端、设计文档、备份或 artifacts；未提交、推送或合并。

学习记录更新：未修改，按任务边界留待 Task 5。

建议审查重点：

- `evidence_period_sources` 与 `_single_period_source` 是否完整遵守同期间多来源约束。
- 数值模板受控措辞、缺失值拒绝和上下文改写反例是否覆盖预期攻击面。
- 各数值块事实注册范围、`source_fact_ids`、合成成员标记及部分证据门禁是否与 Task 1/2 口径一致。
- Prompt 投影是否无原始数据泄漏，AI 块是否仅新增 `data.validation.rejected_count`。

## Claude Code 审查意见（Task 3，2026-11-01）

结论：changes_requested。不得进入 Task 4，先完成事实契约修复。

必须修复：

1. [高] `app/services/insight_report_service.py:176-177`、`:203-311`、`:752-810`、`:860-881`：事实注册没有完整保留来源查询绑定。`_fact_filters()` 只读取 `filters`，而下钻的选中父成员在 `parent_filters`；`source_scopes` / `time_ranges` / `query_fingerprints` 也只用于取期间文本，未进入 `InsightFact`。因此下钻事实可以显示成员，却丢失锁定该成员的父过滤，也无法从事实自身还原对应来源查询/时间范围。违反“事实绑定实际父过滤、指标、周期、成员”和证据可追溯契约。应在不改变已批准 `InsightFact` 公共字段的前提下，将完整继承过滤（基础 filters + parent_filters，不重复）、明确期间/时间范围及来源证据绑定写入事实；`evidence_period_sources` 返回的来源 ID 不应被无意义丢弃。补充下钻事实的父过滤、时间范围和来源查询映射断言，不能只检查数值与成员。
2. [高] `app/services/insight_claim_validator.py:160-195`：声明只校验全部事实 `value_kind` 与证据集合，没有校验事实之间的指标、期间、过滤、维度路径和成员上下文一致。Claude Code 已最小复现：同一 `evidence_id` 上 current=2026-08/100 与 baseline=2026-07/80 可在一条 `trend/metric_value` 声明中同时渲染，输出“2026-08为100，2026-07为80”，形成错误趋势上下文。应按 `claim_form` 定义合法事实组合：单值/归因/占比声明不得拼接不同期间、指标、过滤、成员或来源上下文的事实；需要比较时只能使用明确允许且带同一比较上下文的事实组合，不能靠同 evidence_id 或数值类型放行。补充同证据不同期间、不同过滤/成员、不同指标的反例，以及合法单事实和合法比较上下文正例。
3. [中] `app/services/insight_claim_validator.py:206-233`：`graph_relation` 和 `limitation` 分支只调用 `_causal_claim`（图谱）或不调用数字检查（限制），未落实计划要求的“图谱数字均失败、限制声明不渲染数字”。`_number_literals` 虽保留但未用于这两类渲染文本。请补充图谱含数字、限制含数字（包括日期/百分比）的拒绝测试，并确保合法非因果图谱关系与无数字限制声明仍可渲染。

已核实通过：四文件 `50 passed, 41 subtests passed`；十四文件扩展回归 `144 passed, 43 subtests passed`；九文件 Ruff lint/format、指定模块导入和 `git diff --check` 通过。Prompt 未投影原始 Evidence.payload，AI 仅新增 `data.validation.rejected_count`，Task 1 来源键和 Task 2 完整性口径未见回归；上述语义边界未被现有测试充分覆盖。

是否需要重新运行完整验证：修复后重跑 Task 3 四文件、十四文件扩展回归、Ruff、格式和导入检查，并执行上述最小反例复验。

是否允许进入用户合并审核：否。先在 Task 3 范围内修复并复审；用户关于“完成后开始 Task 4”的指示只有在 Task 3 审查通过后才执行。

## Codex 修复交付报告（Task 3 事实来源与声明绑定，2026-11-01）

状态：in_review，待 Claude Code 复审。

实际修改文件：

- `app/services/insight_fact_registry.py`：新增 `source_period_metadata`，按 raw 证据 ID 保存来源查询映射。
- `app/services/insight_report_service.py`：合并事实过滤并保留绝对期间、来源集合、时间范围和查询指纹。
- `app/services/insight_claim_validator.py`：增加多事实上下文组合校验与措辞/数值极性校验。
- `tests/test_insight_claim_validator.py`：新增不同期间、过滤、成员、指标、维度路径、来源、方向措辞反例及合法比较正例；扩充图谱/限制数字反例。
- `tests/test_insight_report_service.py`：新增两层下钻事实的父过滤、绝对期间、raw 来源映射及派生证据 ID 集成断言。
- 本任务文件：更新修复状态、负责人和交付报告。

来源绑定行为：

- `_fact_filters` 按实际查询顺序合并基础 `filters` 与 `parent_filters`，仅去除完全重复项，不去掉语义不同的过滤。下钻父过滤即使已在 Cube `filters` 中出现，也只保留一份。
- 现有 `InsightFact.period` 内保存 `source_scopes/time_ranges/query_fingerprints`，键均为 raw 证据 ID；未新增或修改 `InsightFact` 公共字段。单期事实含绝对 `start/end`，比较事实顶层保留本期绝对范围，并在 `current/baseline` 中保留两期完整范围。
- 概览、趋势桶、结构、异动及下钻事实均保留对应来源映射。事实 `evidence_id` 仍指向保存该数值的原始或派生证据，下钻集成明确断言仍为本层派生证据；未改 `evidence_refs` 或 SSE。

事实组合与极性规则：

- 单事实声明沿用既有类型、证据和槽位规则。多事实仅允许 `metric_value`、成员变化、`change_rate`、`net_change_share` 等明确比较形式，并要求所有事实具有 `period.kind=comparison`。
- 多事实必须具有相同 `metric_member`、完整 `period`（含 raw 来源集合和指纹）、语义化过滤集合、有序 `dimension_path` 与 `member`。同一 `evidence_id` 不再能放行不同期间、过滤、成员、指标或来源；不同成员槽位拼接和 `structure_share` 多事实拼接均拒绝。
- 共享明确比较上下文且其余绑定完全一致的 current/baseline 合法比较仍可渲染。
- `增长/拉动` 要求数值大于零，`下降/拖累` 要求小于零，`持平` 要求等于零；同一模板出现冲突方向拒绝。`metric_value` 和 `structure_share` 不允许方向措辞，变化率、变化额和净变化贡献率不能借措辞改变符号方向。
- 图谱仍只允许图谱证据、非因果文本；两类限制仍只允许 limitation、无事实文本。既有残余数字门禁已覆盖普通数字、百分比、ISO/中文日期，本轮补充回归测试，未重复增加另一套数字白名单。

TDD 与真实验证输出（项目根目录）：

- 修复前基线：四文件 `50 passed, 41 subtests passed`。
- 来源 RED：下钻集成 `1 failed`，变化事实缺少 `period["start"]`（`KeyError: 'start'`）；最小实现后来源定向测试 `1 passed`，事实注册器文件 `3 passed`。
- 组合/极性 RED：校验文件 `18 failed, 18 passed, 48 subtests passed`，覆盖不同上下文、多成员拼接及方向措辞绕过；图谱和限制新增数字反例作为现有防护的通过对照。
- 组合/极性 GREEN：校验文件 `19 passed, 65 subtests passed`。
- 最终四文件验收命令（任务单原命令）→ `53 passed, 65 subtests passed`。
- 最终十四文件扩展回归命令（任务单原命令）→ `147 passed, 67 subtests passed`。
- 九文件 `ruff check` → `All checks passed!`；`ruff format --check` → `9 files already formatted`。
- 指定模块导入命令 → 退出码 0；`git diff --check` → 无格式错误，仅有 Git 行尾转换提示。

与任务单的实现说明：

- 来源信息放在已批准的 `period` 字典内，复用 Task 1 的 `source_scopes/time_ranges/query_fingerprints` 名称和 raw 来源键，没有虚构实体字段或公共协议字段。
- 多事实合法比较仅限上述明确形式；结构占比保持单事实。普通单值和结构占比不使用方向词，避免把点值或占比误解为变化方向。
- 未修改 `tests/test_insight_narrative_service.py`、Prompt 或叙事服务；Prompt 仍只投影 `period_label`，不会泄漏新增来源映射或原始 payload。

未验证项与风险：

- 未运行全量 `pytest -q`、前端测试或构建；仅声明上述四文件与十四文件定向回归。
- 真实 GMV、真实 LLM 和外部服务验收未执行；`/api/query` 仅由模拟 SSE 测试覆盖。
- 未进入 Task 4，未改权限、配置、数据库、前端、Task 1 来源键或 Task 2 完整性口径；未提交、推送或合并。

建议审查重点：

- `period` 内 raw 来源映射与两期绝对范围是否完整，下钻过滤合并且不重复是否符合实际 Cube 查询。
- 多事实比较白名单与完整上下文键是否覆盖来源、指标、期间、过滤、维度路径和成员，合法比较是否仍可用。
- 方向措辞与数值符号、声明形式的组合是否既阻断绕过又保留合法正例。

## Claude Code 复审结论（Task 3 修复，2026-11-01）

结论：approved（仅 Task 3；Task 1/2 已批准结论不变）。

必须修复：无。审查问题已闭环：

- `app/services/insight_fact_registry.py:16-30` 与 `app/services/insight_report_service.py:154-196` 以来源证据 ID 保存 `source_scopes/time_ranges/query_fingerprints`，事实过滤合并基础 filters 与 parent_filters，单期含绝对 start/end，比较期保留两期范围；事实 evidence_id 仍指向保存数值的派生证据。
- `app/services/insight_claim_validator.py:174-268` 对多事实要求明确比较形式与完整一致的 metric/period/filter/dimension_path/member 上下文，普通单事实仍可用；增长/拉动、下降/拖累、持平与数值符号一致，方向冲突及非方向形式的方向措辞拒绝。
- 图谱和限制声明的普通数字、百分比、ISO/中文日期拒绝；合法非因果图谱与无数字限制声明保留。

Claude Code 独立复验：

- Task 3 四文件：`53 passed, 65 subtests passed`。
- 十四文件扩展回归：`147 passed, 67 subtests passed`。
- 九文件 Ruff lint/format、指定模块导入、`git diff --check`：通过。
- 原 current/baseline 混合声明、负贡献写“增长”、图谱/限制含数字的最小反例均被拒绝。
- 文件边界符合 Task 3 修复任务，Prompt 未新增来源原始数据投影，SSE 仅保留已批准 `data.validation.rejected_count`。

可选建议：Task 4 调度必须将同一 `facts` 映射与 evidence 一起传递，不得在块级重建事实或丢失来源映射。

是否需要重新运行完整验证：Task 3 不需要重复定向验证；阶段末仍须执行全量后端、前端和真实 GMV 验收。

是否允许进入用户合并审核：Task 3 可交付用户审核，但不代表允许合并。用户已明确指示完成后开始 Task 4，现按该指示启动；当前未提交、未推送。

## Claude Code Task 3 复审补充（2026-11-01，Task 4 实施期间发现）

结论：Task 3 合法比较组合仍需修复；此前 Task 3 `approved` 结论撤回。Task 4 继续由 Codex 单独实施，Claude Code 不并行修改代码；Task 4 交付后先处理本问题，再决定是否进入 Task 5。

必须修复：

1. [高] `app/services/insight_claim_validator.py:194-203`：多事实组合要求每个事实 `period.kind="comparison"`，而真实报告在 `app/services/insight_report_service.py:752-810`、`:240-245` 将原始本期/基期事实分别登记为 `current/baseline`。Claude Code 已最小复现：指标、过滤、成员、维度路径及来源绑定一致的真实 current=100 与 baseline=80，在 `trend/metric_value` 合法比较中被错误拒绝。现有人工正例把两个原始事实都设为 comparison，未覆盖真实注册产物。应允许明确的 current + baseline 合法比较，并校验共享指标、过滤、成员、维度路径及两期来源映射；仍拒绝不同指标、过滤、成员、来源与 value_kind 的错误组合，补充真实报告事实集成正例和反例，不能只调整人工夹具使其变绿。

验证记录：Task 3 四文件 `53 passed, 65 subtests passed`、十四文件 `147 passed, 67 subtests passed` 仍通过，说明该缺口未被现有测试覆盖；其他已批准 Task 3 来源绑定、极性和数字规则不重复 reopen。

## Codex 交付报告（Task 4，2026-11-01）

状态：in_review，待 Claude Code 审查；未进入 Task 5。

实际修改文件：

- 新建 `app/services/insight_plan_scheduler.py`：纯 Kahn 拓扑排序，按 `(display_order, original_index, block_id)` 稳定选择可执行项，明确拒绝重复块 ID、未知依赖、重复依赖和成环。
- 修改 `app/entities/insight.py`：`BlockDefinition` 与 `AnalysisBlock` 增加可选 `display_order`，分析块事件支持输出该字段。
- 修改 `app/services/insight_report_service.py`：统一单块 DAG 编排、依赖状态门禁、块级降级、保存排序及单报告查询结果缓存。
- 修改 `frontend/src/types/insight.ts`、`frontend/src/lib/insightState.ts`：事件类型增加数字 `display_order`，块按 ID 去重、原位替换并稳定按序号排序。
- 新建 `tests/test_insight_plan_scheduler.py`；修改 `tests/test_insight_report_service.py`、`frontend/tests/insightState.test.mjs`。
- 本任务文件：记录 Task 4 交付并将状态/负责人移交给 Claude Code。

DAG、降级与保存行为：

- 报告不再固定执行“数值 → 图谱 → AI”；拓扑循环只分派现有单块函数，同一 `EvidenceRegistry`、`FactRegistry` 与 `_NumericState` 贯穿整份报告。
- 任一依赖缺失或为 `error` 时依赖块返回 `error`，不触发 Cube、图谱或 LLM；非 AI 依赖必须全部 `success`，AI 可读取 `partial` 依赖，既有事实注册和声明校验继续禁止部分证据形成肯定归因。
- 主指标总量建立期间的异常仍穿透为整报告唯一错误终态，包括无显式概览块但贡献块需先建立总量的情况；其他块异常转为 `partial/error` 块，不单独终止报告。
- `None` 只保留无可执行下钻分支。保存块按实际 `display_order` 稳定排序，图谱版本从实际完成的图谱块读取；取消、终态去重、`save_report`、权限和 `/api/query` 代码未改。

查询复用行为：

- `_NumericState.execution_cache` 以 Task 1 的 `query_fingerprint(decision.cube_query, principal, snapshot.release_version)` 为键，不含块 ID；命中返回同一 `MetricExecutionResult`，不重复消耗查询/成员预算或写 Cube 审计。
- 每状态锁与 Future 保证本期/基期 `gather` 内同指纹调用也只执行一次；owner 失败或取消时移除缓存并唤醒等待者，不缓存失败结果。未命中路径保留原预算、信号量、审计和错误处理。
- 结构与异动同维度查询只执行一次，但各自注册独立证据绑定并生成结构/异动投影；既有证据来源键、完整性和事实校验实现未改。

前端行为：

- 乱序到达的块按 `display_order` 升序归约；同序号保持首次接收顺序。重放同 `block_id` 在原位置替换，不新增重复项，也不移动同序号并列块。
- 未修改桌面展示组件、其他问数协议或移动端文件。

TDD RED/GREEN 与真实输出：

- 改动前基线：后端指定回归 `72 passed, 2 subtests passed`；前端 `7 passed`。
- RED：调度器测试因 `ModuleNotFoundError: app.services.insight_plan_scheduler` 收集失败；报告测试 `8 failed, 20 passed`，命中依赖门禁、块级预算降级、图谱 DAG 位置、缓存和 `display_order` 缺失；前端新增乱序测试 `1 failed, 7 passed`。
- GREEN：调度器 `4 passed`，既有实体 `3 passed`；调度器与报告服务 `32 passed`；前端 `8 passed`。格式化后调度器、报告和实体合计 `35 passed`。
- 第一组验收命令：`81 passed, 2 subtests passed`；第二组十五文件扩展回归：`156 passed, 67 subtests passed`。
- `ruff check app tests/test_insight_plan_scheduler.py tests/test_insight_report_service.py`：All checks passed。
- `ruff format --check app tests/test_insight_plan_scheduler.py tests/test_insight_report_service.py`：`236 files already formatted`。
- `pnpm test`：`8 passed`；`pnpm build`：TypeScript 与 Vite 构建退出码 0。构建输出含 Browserslist 数据年龄和大 chunk 提示，本 Task 未改构建配置。
- `git diff --check`：无空白错误，仅有 Git 行尾转换提示。

实现说明与偏差：

- `AnalysisBlock.to_event()` 在 `display_order=None` 时保留既有独立领域对象的序列化兼容；报告服务在发出每个实际块事件前始终补齐配置序号或模板原始下标，因此报告 SSE 的 `analysis_block` 均输出数字 `display_order`。
- `_NumericState.loading_totals` 只用于识别主指标总量建立失败并维持整报告错误语义，不改变其他块的降级规则。
- 既有预算耗尽测试按 Task 4 契约从趋势块终止整报告调整为块级降级、最终唯一 `partial` 结果；审计错误码与实际块 ID 断言保留。

未验证项与风险：

- 未运行全量 `pytest -q`，本报告只声明上述两组定向回归，不声称全量后端通过。
- 未执行真实 GMV、真实 LLM、Keycloak、Cube、Redis、图谱或浏览器端到端验收；`/api/query` 仅由模拟 SSE 测试覆盖。
- Claude Code 在 Task 4 实施期间新增的 Task 3 合法 `current + baseline` 比较组合问题仍独立待闭环；本 Task 未修改被禁止的 `insight_claim_validator.py`，上述回归通过不代表该问题已修复。
- 未进入 Task 5，未修改学习记录、权限、配置、数据库、设计文档、备份、artifacts 或 `tests/test_temporal_scope.py`；未提交、推送、合并、reset 或 clean。

建议审查重点：

- DAG 依赖门禁是否在任何 Cube/图谱/LLM 调用前生效，主指标失败穿透与局部块降级是否保持终态唯一。
- Future 缓存的并发、取消和异常清理是否避免重复预算/审计及错误缓存，跨块证据与事实是否仍独立绑定。
- `display_order` 的服务补齐、保存排序和前端同序号稳定性是否满足协议，且未新增其他公共字段。

## Codex 修复交付报告（Task 3 合法比较组合，2026-11-01）

状态：in_review，待 Claude Code 审查；Task 4 仍为待复审，未进入 Task 5。

实际修改文件：

- `app/services/insight_claim_validator.py`：增加真实 `current + baseline` 两期组合校验及原始来源核验。
- `tests/test_insight_report_service.py`：增加真实报告概览原始事实的合法比较正例及十类篡改反例。
- 本任务文件：记录修复交付并移交审查。
- 未修改 `insight_fact_registry.py`、`insight_report_service.py` 的生产逻辑；现有来源元数据已足够，无需补齐公共字段或注册结构。

合法比较规则：

- 仅 `metric_value` 的两事实比较可进入原始 `current + baseline` 分支；期间和 `value_kind` 必须分别一一对应，`current/current`、重复期间、混合 `comparison` 或错误值类型仍拒绝。
- 两事实必须共享 `metric_member`、规范化 `filters`、有序 `dimension_path` 和 `member`。原始本期/基期各要求唯一完整来源，`source_scopes/time_ranges/query_fingerprints` 键集合一致，并与实际原始证据的绑定、指纹和时间范围完全一致。
- 本期来源期间必须为 `current`，基期原始查询期间必须为 `comparison`；事实绝对 `start/end` 必须匹配各自时间范围。两期来源去掉期间与时间范围后，其余指标、过滤、维度等上下文必须一致；相同来源 ID 不允许合并为两期，避免映射冲突。
- 已派生 `comparison` 事实继续沿用原有完整上下文相等规则；`change/member_* /change_rate/net_change_share` 的 `value_kind`、声明形式、方向极性和证据校验未放宽。图谱、限制声明数字校验及单事实规则未改。

真实集成与 TDD：

- 修复前四文件基线：`58 passed, 65 subtests passed`。
- RED：新增真实报告测试直接取概览 `current=100`、`baseline=80` 原始事实组成 `trend/metric_value`，修复前合法渲染结果为 `[]`，单测按预期失败。
- GREEN：同一真实测试现为 `1 passed, 10 subtests passed`，合法文本由服务端渲染；指标、过滤、成员、维度路径、值类型、期间类型、期间起点、来源指纹、时间范围和来源期间篡改均拒绝。
- 既有校验器文件：`19 passed, 65 subtests passed`，人工派生 `comparison` 正例与既有反例保持通过。
- 第一组验收：`59 passed, 75 subtests passed`；第二组十五文件扩展回归：`157 passed, 77 subtests passed`。
- 指定九文件 `ruff check`：All checks passed；`ruff format --check`：`9 files already formatted`。
- 指定事实注册、校验、叙事、报告服务及报告路由导入命令：退出码 0。

与任务单的偏差：无。未修改可选的事实注册器或报告服务生产文件，未新增公共字段。

未验证项与风险：

- 未运行全量 `pytest -q`，未执行真实 GMV、真实 LLM 或其他外部服务验收；`/api/query` 仍仅由模拟 SSE 测试覆盖。
- Task 4 的 DAG、`display_order` 和缓存代码未改，仅通过上述扩展回归验证无行为回归，仍等待独立复审。
- 未进入 Task 5，未修改前端、权限、配置、数据库、设计文档、备份、artifacts 或 `tests/test_temporal_scope.py`；未提交、推送、合并、reset 或 clean。

建议审查重点：真实原始两期来源与证据的一致性、派生 `comparison` 分支兼容性，以及不同指标/过滤/成员/来源组合是否仍全部被拒绝。

## Claude Code 复审结论（Task 3 合法比较与 Task 4，2026-11-01）

结论：approved（Task 3 合法比较组合修复及 Task 4；Task 1/2 已批准结论不变）。

必须修复：无。复审问题已闭环：

- `app/services/insight_claim_validator.py:215-313` 对真实 `current + baseline` 原始事实核验唯一来源、原始证据绑定、来源指纹、绝对期间、指标/过滤/成员/维度路径及两期上下文；真实报告合法比较可渲染，十类篡改反例保持拒绝。派生 comparison、方向极性和数字规则未放宽。
- `app/services/insight_plan_scheduler.py` 使用稳定 Kahn 排序；报告 DAG 在任何 Cube/图谱/LLM 前执行依赖门禁，主指标失败仍整报告错误，其他块按依赖及异常降级，保存与事件均使用 display_order。
- `_run_query` 的 Future 缓存按完整权限/语义指纹复用，命中不重复预算或审计；失败/取消清理缓存，未改变既有证据和事实注册。前端按 ID 原位去重并稳定按 display_order 排序。

Claude Code 独立复验：

- Task 4 后端定向：`82 passed, 12 subtests passed`。
- Task 3/4 十五文件扩展回归：`157 passed, 77 subtests passed`。
- 全 app Ruff lint/format：`All checks passed`、`236 files already formatted`。
- 前端：`8 passed`；`pnpm build` 的 TypeScript/Vite 构建成功。仅有 Browserslist 数据年龄与大 chunk 提示，本任务未改构建配置。
- `git diff --check` 通过；未出现未授权实现文件，设计文档和其他既有未跟踪文件未纳入本次实现。
- 首次前端命令误在仓库根目录执行而未运行测试，随后已用 `pnpm --dir frontend test/build` 完整重跑并以上述实际结果为准。

可选建议：Task 5 真实验收应额外核对同维度结构/异动只执行一次 Cube 查询，以及 AI 合法两期比较与依赖降级后的实际页面顺序。

是否需要重新运行完整验证：需要执行 Task 5 全量后端、前端和真实 GMV 验收；当前结果不替代全量或真实环境验证。

是否允许进入用户合并审核：Task 1-4 可交付用户审核，但不代表允许合并或阶段 A 已完成。Task 5 的验收范围和真实环境操作须由用户确认；当前未提交、未推送。

## Codex 交付报告（Task 5 非真实环境部分，2026-11-01）

状态：in_review，待 Claude Code 审查。全量后端测试存在失败，真实 GMV 验收未完成，不标记 `approved`。

实际修改文件：

- `docs/learning-record.md`：更新事实槽位与服务端渲染、上下文/极性校验、DAG 依赖门禁，补充 `ev_/fact_` 序列与 raw 来源 ID 绑定、完整两期才补零且 `NULL` 不转零、单报告 fingerprint 查询复用；移除旧 `number_literals` 校验和固定失败链路描述。
- `docs/frontend-learning-record.md`：补充 `display_order` 与历史到达顺序无关、同 `block_id` 原位去重及同序号首次接收顺序。
- 本任务文件：记录 Task 5 非真实环境验证、失败摘要、文档更新和真实环境未完成项。
- 本 Task 未修改 `app/`、`frontend/src/`、`prompts/` 或 `tests/`，未通过改代码/测试消除失败。

工作区与设计文档边界：

- 开始时已执行 `git status --short`、`git diff --check`、`git diff --stat`。`git diff --check` 无空白错误，只有 Git 行尾转换提示。
- 设计文档 `docs/superpowers/specs/2026-10-28-insight-report-agent-design.md` 的既有修改为 `408` 行新增、`229` 行删除，单独列示；本 Task 未读取敏感配置、未修改该设计文档，也未将其混入实现行为说明。
- 既有备份、`artifacts/`、`tests/test_temporal_scope.py` 和其他未跟踪项保持原状；未提交、推送、合并、reset 或 clean。

指定命令的真实结果：

1. `uv run --frozen --cache-dir .uv-cache pytest -q`：`21 failed, 276 passed, 163 subtests passed`。失败为 17 个测试项及 4 个子用例，非全绿。
2. `uv run --frozen --cache-dir .uv-cache ruff check app tests`：`All checks passed!`。
3. `uv run --frozen --cache-dir .uv-cache ruff format --check app tests`：`275 files already formatted`。
4. `uv run python -c "import app.agent.graph, app.api.routers.query_router, app.api.routers.insight_report_router, app.services.insight_report_service, app.services.query_service"`：退出码 0，无输出。
5. `pnpm --dir frontend test`：`8 passed, 0 failed`。
6. `pnpm --dir frontend build`：TypeScript/Vite 构建退出码 0，`3083 modules transformed`；输出含 Browserslist 数据年龄和大 chunk 提示，本 Task 未改构建配置。

全量后端失败摘要：

- `tests/test_cube_model_contract.py`：2 项，当前 Cube 模型额外包含 `departments` / `orders.departments`，与旧集合断言不一致。
- `tests/test_cube_repository.py`：1 项，`CubeRepository.load()` 现要求 `user_id`、`department_ids`、`policy_version`，旧调用未传入。
- `tests/test_execute_cube_query.py`：4 项，涉及 `sql_security_not_ready`、`metrics` 事件由字符串列表变为结构化对象，以及运行时 `permissions` 缺失。
- `tests/test_hybrid_graph.py`：1 个图边集合断言失败；另有 4 个子用例因执行上下文缺少 `auth` 失败。
- `tests/test_metric_governance_auth.py`：3 项，均无法从 `app.api.dependencies` 导入 `require_metric_governance_key`。
- `tests/test_metric_query_nodes.py`：1 项，预期第二个事件为 `audit`，实际为 `metrics`。
- `tests/test_query_audit_repository.py`：2 项，`QueryAuditRecord` 现要求六个认证/授权字段，旧构造参数未补齐。
- `tests/test_recall_cube_member.py`：3 项，均为运行时上下文缺少 `permissions`。

上述失败文件不在 Task 1-4 的已审查洞察改动范围内，对应问数/Cube/权限/审计实现也未由本 Task 修改；它们与此前十五文件洞察扩展回归 `157 passed, 77 subtests passed` 分开记录。未切换基线或 reset 复跑，因此仅将其作为当前全量工作区的未闭环失败交 Claude Code 判断，不声称由本阶段引入，也不声称已修复。

真实环境未完成项：

- 按用户授权边界，未启动或改变真实 MySQL、Keycloak、Cube、Redis、图谱、LLM，未读取或输出令牌、密钥、连接串，未启动开发服务器。
- 未执行真实浏览器 GMV 验收，因此默认模板、合法周期、概览/趋势/归因/下钻、数字与证据、图谱/LLM 降级、取消、一次重放及真实 `/api/query` 均无真实环境通过结论，也没有真实请求 ID 可记录。
- 全量后端未全绿且真实 GMV 未完成，阶段 A 不得标记完整通过或允许直接合并。

建议审查重点：

- 核对上述 21 个失败的当前基线归属和后续修复负责人，避免与已批准的 Task 1-4 洞察契约混淆。
- 复核两份学习记录是否准确反映当前实现，设计文档既有修改是否继续独立处理。
- 真实环境验收需另行明确授权后执行；在此之前保持 `in_review`，不得进入资产阶段或声称阶段 A 完成。

## Claude Code Task 5 非真实环境审查（2026-11-01）

结论：Task 1-4 已批准的实现范围未发现新增回归；Task 5 不能标记阶段 A `approved`。全量后端未全绿，真实 GMV 验收未完成。

全量失败根因核对：

- Claude Code 独立重跑 `uv run --frozen --cache-dir .uv-cache pytest -q`，稳定复现 `21 failed, 276 passed, 163 subtests passed`（17 个测试项及 4 个子用例）。
- 失败八个测试文件与基线提交 `a3ad196` 逐字一致，`git diff a3ad196 -- <这些测试文件>` 无输出；对应共享 Cube/权限/审计实现不在 Task 1-5 修改范围。测试自仓库发布提交后未随共享接口演进更新，属于基线已有测试/接口失配，不声称由本阶段引入，也不声称已修复。
- 曾将基线测试导出到独立临时目录复跑，出现额外 `repo_root/docker` 资源缺失错误；该次快照运行不作为失败归属依据，归属结论以当前测试与基线逐字一致及实际接口/提交历史核对为准。未修改工作区来制造基线。

其他独立复核：

- 前端 `8 passed`，TypeScript/Vite 构建成功；Ruff、全量格式和指定导入由 Codex 实际运行并记录，Claude Code 核对交付输出。
- `docs/learning-record.md` 与 `docs/frontend-learning-record.md` 更新符合当前实现，覆盖来源 ID、完整补零、事实槽位/组合校验、DAG 和 fingerprint 缓存及前端稳定顺序。
- 全量失败需要单独的旧测试/共享接口修复任务及用户批准，不在本洞察阶段顺手修改问数、Cube、权限或审计实现，也不通过删除旧测试使全量变绿。

后续门禁：真实 GMV 环境启动/变更和浏览器验收仍未获单独授权，未执行；在真实 GMV 完成及全量失败有明确处理结论前，阶段 A 保持 `in_review`，不进入资产阶段、不提交或合并。

## Claude Code Task 5 后续验收记录（2026-11-01）

- 独立任务 `legacy-test-contract-repair` 已复审 `approved`：仅更新八个旧测试文件及任务文件，未改生产实现。Claude Code 独立全量后端复验为 `293 passed, 171 subtests passed`，八文件 Ruff/format 通过；此前 21 个基线失败已闭环。
- 真实环境只读检查：`127.0.0.1:8000` 后端、`:3000` 前端、`:4000` Cube、`:8180` Keycloak 均未监听；Docker API 不可用。当前没有可用真实 GMV 运行环境。
- 用户已授权浏览器启动，但尚未授权启动或改变 MySQL、Keycloak、Cube、Redis、图谱等外部服务；因此未启动开发服务器或浏览器，未执行真实 GMV 验收，不能用模拟测试冒充真实通过。
- 阶段 A 继续保持 `in_review`。若需继续，需用户明确授权启动现有 Docker Compose 外部服务，或提供已就绪的真实环境；随后才能按既有方式启动后端/前端和桌面浏览器完成 GMV、取消、重放及 `/api/query` 验收。

## Claude Code Task 5 真实环境验收记录（2026-11-02）

### 已完成的恢复与验证

- 用户已确认测试环境允许数据变更，并确认按正式语义发布流程恢复完整快照。通过真实 Keycloak 会话、既有权限和幂等键，将历史已核实的 7 个 Cube、16 个成员原样复制为新版本 `semantic-20261102T230000Z-snapshot-recovery`，完成草稿、校验、审核和发布。草稿 ID：`7dc35a3b-bc2a-4483-b5e4-1272f14ed6bb`；发布操作 ID：`36463cf9-7b1f-49ce-a585-43a7bca2b115`。
- 曾尝试回滚 `semantic-20261002T055518Z-f31809a2`。语义回滚 API 激活成功，但该路径只重建 Cube 检索集合，旧 manifest 的另外三类绑定不变；完整元数据回滚又在物理集合预检发现旧 Cube 集合缺失而停止。后续曾发布 `semantic-20261102T224500Z-alias-consistency` 恢复 alias 一致性，再以上述完整快照发布替代。没有手工补库、伪造集合或修改权限来制造通过。
- 当前 `/health/ready` 返回 `ready`，激活版本为 `semantic-20261102T230000Z-snapshot-recovery`，四类 alias 一致性检查通过。
- 真实 `/api/metrics?member_type=all` 后续按已确认的测试账号授权恢复全部 16 项。最初仅有 `ecommerce.gmv`、`ecommerce.order_date` 两项，直接授权前曾错误使用未限定指标名，已通过正式管理 API 撤销并替换为 `ecommerce.*` 全限定成员权限。
- 真实订单数据仅覆盖 2025 年 1 至 3 月。`/api/query` 查询“2025年3月销售额”成功，请求 ID：`d394ea0e-ab73-437f-944a-3d8775346494`；结果为 `ecommerce.gmv=68953`、`source=metric`、`verified=true`。此前查询 2026 年 10 月返回 `null`，不作为有效 GMV 报告期间。

### 真实报告阻塞与未验证项

- 初始报告请求返回 404，根因为本地验收进程默认 `INSIGHT_REPORT_ENABLED=false`。仅为验收进程设置 `INSIGHT_REPORT_ENABLED=true` 并重启，未修改仓库或部署配置。
- 开关启用后，真实报告请求进入权限层并返回 403。只读数据库核实 `api:insight-report` 策略为空，仓库已有幂等迁移 `docker/mysql/migrations/20261028_17_insight_report_authz.sql` 未应用；当前账号应用角色表也为空，尽管 Keycloak 中存在管理角色。未绕过 Keycloak、Casbin、部门范围或权限校验。
- 用户明确要求后已执行仓库已有授权迁移 `docker/mysql/migrations/20261028_17_insight_report_authz.sql`：容器 root 凭据被拒绝后，使用应用现有数据库账号成功执行。策略表已有 `analyst`、`platform_admin` 的报告执行规则。后续经用户确认的测试环境数据变更，通过正式授权 API 为当前账号补齐已发布快照成员与部门只读权限，并保留审计；未绕过 Casbin。
- 2026-11-03 真实报告请求 `02708319-bd73-4f96-b68f-44ca03008aed` 已取得概览、趋势、变化归因、三级下钻和图谱块；页面按 `display_order=0–4` 渲染，证据 ID 连续且数值与 Cube 对账一致。本期 `81882`、基期 `88516`、变化 `-6634`，采用等长的 2025-03-01 至 03-28 与 2025-02-01 至 02-28。
- 真实结构贡献通过生产服务与真实 Cube 验证：华北 `0.3929435…`、华东 `0.3880950…`、华中 `0.1347915…`、华南 `0.0458464…`、西南 `0.0383234…`，合计 1，`reconciled=true`。结构与变化同维度只执行一次本期 Cube 查询；首层变化/下钻复用原始证据，完整 GMV 模板只有 9 条实际 Cube 审计。
- 真实取消返回 `AbortError`，已接收的 `overview` 与完整数值保留，`replay_attempts=0`。真实 `Last-Event-ID` 重放通过权限校验：游标 `:12` 只返回 `summary` 与 `report_result` 两帧，前端归约块唯一、`display_order=5`，未重新执行报告。
- 审计修复由独立任务 `insight-audit-concurrent-session` 完成并复审 approved；真实请求 `ae350db9-a14b-4d28-b1fc-860d6dd549ea` 的 9 条审计全部落库。
- 全量后端最终为 `299 passed, 171 subtests passed`；前端 `8 passed` 且 TypeScript/Vite 构建成功。
- 旧 Kimi-K3 真实归纳超时已由独立任务 `insight-narrative-reasoning-budget` 修复：局部低推理、JSON 输出和适配复杂事实的 token 上限，保留全部事实校验；用户另行切换本地测试环境模型为 `glm-5.3-flash`，未改部署配置或记录凭据。
- 最终默认 90 秒预算真实报告 `59571580-2b39-42d5-9c85-317d5ed2ab28` 的 AI 块 success、终态 `completed`，7 条合法声明、7 条被拒绝，事实 ID/证据引用和方向正确；9 条 Cube 审计全部成功。页面显示“报告已完成”，6 个块按 0–5 展示。全量重放归约后无重复、顺序稳定、终态 completed。
- 原“真实 LLM 未通过”阻塞已闭环；阶段 A 审查结论为 `approved`，允许进入用户交付审核，但不代表已提交、推送或合并。

## 用户确认与最终结论

- 2026-10-30：用户确认修订后的总体设计，并同意继续编写实施计划。
- 2026-10-30：用户确认开始 Task 1；任务进入 `in_progress`，Codex 为唯一代码修改负责人。
- 2026-10-30：用户确认任务完成通知缺陷的整改采用方案 A（派发后分段等待 + 完成后 result 拉取），放弃 hook 注入方案；`CLAUDE.md` 通信协议已同步新增"5. 后台任务的等待与完成确认"。后续 Claude Code 改在仓库根目录 `Intelligent-number-inquiry` 下运行，新会话自本任务文件接续。
- 2026-10-30：用户确认开始 Task 2；任务进入 `in_progress`，Codex 为唯一代码修改负责人，按 Task 2 计划执行 TDD、验证和交付审查。
- 2026-11-01：用户确认开始 Task 3；任务进入 `in_progress`，Codex 为唯一代码修改负责人，按 Task 3 计划执行事实注册、声明渲染、AI 校验及交付审查。
- 2026-11-01：Task 3 修复复审通过；按用户此前“完成后进行 Task 4”的确认启动 Task 4，Codex 为唯一代码修改负责人。
- 2026-11-01：用户确认开始 Task 5；先执行全量后端/前端验证和文档整理。真实 MySQL、Keycloak、Cube、Redis、图谱、LLM 环境启动或变更以及浏览器真实 GMV 验收仍须单独确认，不得据本次确认直接执行。
