---
任务 ID：insight-audit-concurrent-session
日期：2026-11-03
状态：approved（真实 HTTP/MySQL 复验通过）
当前负责人：Claude Code
基线分支：2026-10-28-洞察agent
基线提交：a3ad1965629b18441049aabc95fa93b95824183a
---

## 任务单

目标：修复真实 GMV 验收发现的审计并发写入失败——`InsightReportService._run_query` 并发 Cube 调用与 `InsightQueryAuditService`/`QueryAuditRepository` 共用请求级 SQLAlchemy Session，触发 `InvalidRequestError: This session is provisioning a new connection; concurrent operations are not permitted`；要求先补失败测试，再最小修改，保持权限、预算、查询复用和失败审计语义。

非目标：

- 不改变 `/api/query`、SSE 协议、权限、预算、查询复用（指纹缓存）、失败审计语义或报告事件行为。
- 不调整表结构、配置、外部服务；不提交、不推送、不合并、不改 `.gitignore`。
- 不重构 `QueryAuditRepository` 的既有映射与缺列降级逻辑。

允许修改范围：

- `app/services/insight_query_audit_service.py`
- `tests/test_insight_query_audit_service.py`
- `tests/test_insight_report_service.py`
- `docs/learning-record.md` 与本任务文件

禁止修改范围：`app/` 其他模块、`frontend/`、配置、`docker/`、其他测试与文档。

接口与兼容性约束：

- `QueryAuditRepository` 与 `get_query_audit_repository` 签名和行为不变；`/api/query` 链路（`QueryService` 直接用仓储）零改动。
- 审计记录字段、`root_request_id:sequence` 规则、失败仅记日志语义不变；非 owner 命中执行缓存仍不重复写审计。

验收标准与验证命令：

- 新增并发审计失败测试先红后绿（观测到修复前失败、修复后通过）。

```bash
uv run --frozen --cache-dir .uv-cache pytest tests/test_insight_query_audit_service.py tests/test_insight_report_service.py tests/test_query_audit_repository.py -q
uv run --frozen --cache-dir .uv-cache pytest -q
uv run --frozen --cache-dir .uv-cache ruff check app/services/insight_query_audit_service.py tests/test_insight_query_audit_service.py tests/test_insight_report_service.py
uv run --frozen --cache-dir .uv-cache ruff format --check app/services/insight_query_audit_service.py tests/test_insight_query_audit_service.py tests/test_insight_report_service.py
```

## Codex 实施方案

根因：`_ensure_totals` 与 `_get_breakdown` 通过 `asyncio.gather` 并发执行本期/基期两个 `_run_query`（指纹不同，均为执行缓存 owner），二者在 `_execute_uncached_query` 末尾各自调用 `InsightQueryAuditService.record` → `QueryAuditRepository.save` → 同一请求级 `AsyncSession` 的 `add`/`commit` 交错，AsyncSession 禁止并发操作而抛 `InvalidRequestError`；`record` 吞异常仅记日志，审计行静默丢失。报告块之间是顺序执行，请求内唯一并发点即上述两处 gather。

1. RED：在 `tests/test_insight_query_audit_service.py` 新增并发 `record` 共享 Session 的测试；在 `tests/test_insight_report_service.py` 新增真实 GMV 模板全量报告审计持久化测试。两处均用忠实模拟 AsyncSession 并发护栏的内存替身（进入提交期间并发 `add`/`commit` 抛同款 `InvalidRequestError`），断言全部审计行落库。
2. GREEN：仅在 `InsightQueryAuditService` 内增加实例级 `asyncio.Lock`，把 `repository.save` 串行化；服务按请求构造，锁与请求级 Session 同生命周期。
3. 验证：运行上述三测试文件与全量 pytest、ruff check/format --check，如实记录结果。

追加（同日真实 HTTP 复验）：复验仍 0 条审计落库。已在正式 HTTP 依赖边界捕获真实异常：`StatementError / TypeError: Object of type UUID is not JSON serializable`。精确路径：`main.py` 中间件 `uuid.uuid4()` 写入 `request_id_ctx_var`，洞察路由把该 UUID 对象作为 `request_id` 传入 `InsightReportService.generate`，`_execute_uncached_query` 把它放进 `insight_context.root_request_id/parent_request_id`，`InsightQueryAuditService._json_safe` 原样透传，最终 `metric_query` JSON 列 `json.dumps` 抛 TypeError，被 `record` 吞掉仅记日志。实例锁保留但不是全部修复；按原范围继续先红后绿：UUID 类型的 request id 在审计 JSON 中必须序列化为字符串，修复后真实 MySQL 报告应 9 条全落库；不改 `/api/query`、事件 ID、权限、预算、缓存或重放；修改最小、不泛化共享仓储。

## Codex 交付报告

任务 ID：insight-audit-concurrent-session
状态：implemented

实际修改文件：

- `app/services/insight_query_audit_service.py`：+4 行（`import asyncio`、实例级 `self._save_lock = asyncio.Lock()` 及中文注释、`repository.save` 包入 `async with self._save_lock`）。
- `tests/test_insight_query_audit_service.py`：新增 `_ConcurrentGuardSession` 替身与 `InsightQueryAuditServiceConcurrencyTest::test_concurrent_records_share_session_without_write_loss`。
- `tests/test_insight_report_service.py`：新增同款 Session 护栏替身与 `test_concurrent_period_audits_persist_on_shared_request_session`（真实 GMV 月度模板全量报告 + 生产同款 `InsightQueryAuditService(QueryAuditRepository(session))` 接线）。
- `docs/learning-record.md`：追加 2026-11-03 排查经验小节；另更新本任务文件。

RED 证据（修复前）：两个新测试均失败且原因符合预期——报告级测试 `9 != 5`，序列 2/5/7/9 的审计写入被并发护栏拒绝并被 `record` 吞掉仅记日志，与验收现场一致；其余 31 项既有测试通过。

GREEN 证据（修复后）：

- 三文件 pytest：`35 passed, 10 subtests passed`。
- 全量 `uv run --frozen --cache-dir .uv-cache pytest -q`：`295 passed, 171 subtests passed`（基线 293 + 新增 2）。
- 三文件 `ruff check`：All checks passed；`ruff format --check`：3 files already formatted。
- 导入冒烟：`app.services.insight_query_audit_service / insight_report_service / app.api.dependencies / app.services.query_service` 正常。
- 三文件行尾修复为与改动前一致的 CRLF（apply_patch 曾引入 LF 造成 mixed），`git diff` 只含真实内容改动。

语义保持：

- 权限：审计记录仍由 `principal` 快照构造，字段与 `root_request_id:sequence` 规则不变。
- 预算：`consume_query`/`consume_members` 仍在审计写入之前，锁不新增预算消耗；非 owner 命中执行缓存仍不写审计。
- 查询复用：`_NumericState.execution_cache` 指纹逻辑未触碰。
- 失败审计：异常分支仍写 `outcome="error"` 审计；审计写失败仍吞掉仅记日志。
- `/api/query`：`QueryService` 直连 `QueryAuditRepository`，不经过 `InsightQueryAuditService`，零改动。

未验证项与风险：未启动真实服务、未连真实 MySQL/Cube 复跑真实 GMV 验收（需外部服务与 LLM Key）；并发护栏由测试替身模拟，行为与 SQLAlchemy 报错文案一致，但真实环境回归仍需在验收环境执行。

与任务单的偏差：无。

## Codex 交付报告（追加：UUID 序列化第二层修复）

任务 ID：insight-audit-concurrent-session
状态：implemented（待真实 HTTP 复验确认）

背景：首次交付后真实 HTTP 复验仍 0 条审计；在正式 HTTP 依赖边界捕获 `StatementError / TypeError: Object of type UUID is not JSON serializable`，精确路径为 `metric_query.insight_context.root_request_id/parent_request_id`（源自 `main.py` 中间件 `uuid.uuid4()` 写入 `request_id_ctx_var`，经洞察路由原样传入报告服务）。

实际修改文件：

- `app/services/insight_query_audit_service.py`：`_json_safe` 新增 `UUID` → `str` 分支（+2 行及 `from uuid import UUID` 导入）；先前实例锁原样保留。生产侧合计 +9 行，未触碰共享 `QueryAuditRepository`、`/api/query` 或其他模块。
- `tests/test_insight_query_audit_service.py`：新增 `test_uuid_root_request_id_is_stored_as_string_in_audit_json`——真实 `uuid.uuid4()` 入参断言审计 JSON 中两个 request id 字段为字符串、`json.dumps` 可通过、上下文 request id 为 `<uuid>:2`。
- `tests/test_insight_report_service.py`：`_ConcurrentGuardSession.commit` 增加 JSON 列真实 `json.dumps` 校验（忠实模拟 SQLAlchemy JSON 列 flush 行为）；新增 `test_uuid_request_id_audits_persist_with_serializable_json`——UUID request id 跑真实 GMV 模板全量报告，断言 9 条全落库、`request_id` 为 `<uuid>:<seq>`、审计 JSON 中 request id 均为字符串。

RED 证据（修复前）：两个新测试均失败且原因符合预期——报告级 `9 != 0`（9 条审计全部因 UUID 不可序列化被吞，与真实复验 0 条一致），服务级断言 UUID 未转字符串。

GREEN 证据（修复后）：

- 三文件 pytest：`37 passed, 10 subtests passed`。
- 全量 `uv run --frozen --cache-dir .uv-cache pytest -q`：`297 passed, 171 subtests passed`（基线 295 + 新增 2）。
- 三文件 `ruff check`：All checks passed；`ruff format --check`：3 files already formatted。
- 三文件行尾已恢复为与改动前一致的 CRLF，`git diff` 只含真实内容改动。

语义保持：实例锁、`root_request_id:sequence` 规则、失败审计与吞错记日志、权限快照、预算、指纹执行缓存均不变；事件 ID、SSE 帧、`/api/query`、重放链路零改动；修复只影响洞察审计 JSON 中 UUID 的字符串化。

未验证项与风险：本环境无真实 MySQL/Cube/LLM，"真实 MySQL 报告 9 条全落库" 由 JSON 严格替身模拟验证；不声称真实验收已修复，需在验收环境重跑真实 HTTP 复验确认审计行完整落库。

与任务单的偏差：无。

## Claude Code 审查意见

结论：approved（2026-11-03，限本审计缺陷修复）。

- 已审查真实 diff：生产实现仅 `app/services/insight_query_audit_service.py`，实例锁串行化请求级 Session 写入，`_json_safe` 对 UUID 转字符串；未修改 `/api/query`、事件 ID、权限、预算或缓存。测试含并发护栏及 UUID 序列化回归。
- 初次锁修复后真实 HTTP 仍 0 条审计，继续定位出 UUID 不可序列化，未将模拟测试作为完成证据。第二层修复后真实报告请求 `ae350db9-a14b-4d28-b1fc-860d6dd549ea` 的 9 条审计全部写入 MySQL，序列 1–9 连续，`outcome=success`，审计 JSON 的 `root_request_id` 为字符串。
- Claude Code 独立复验三文件 `37 passed, 10 subtests passed`；全量后端 `297 passed, 171 subtests passed`。
- 本结论不代表 Task 5 / 阶段 A 完整通过；真实 LLM 仍按请求预算降级，另由主任务保留未通过项。

## 用户确认与最终结论
