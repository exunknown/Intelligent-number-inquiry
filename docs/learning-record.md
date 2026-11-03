# 后端学习记录

## 2026-10-29 洞察报告共享执行底座

- 共享 `MetricExecutionService` 是现有问数节点与后续洞察服务执行 Cube Metric Query 的唯一入口；洞察下钻复用该校验与执行链路，不重复运行自然语言问数图。
- `DataAgentState` 仍只保存 LangGraph 问数业务状态；`AnalysisPlan`、证据和报告上下文不注入 `DataAgentState`，外部执行依赖继续通过上下文传入。
- 自动贡献归因仅支持 `aggregation_type` 为 `sum` 或 `count` 的指标；非可加指标只保留概览、趋势等描述性分析。
- 维度成员缺失时默认按 `missing` 处理，不得默认补零；未完成本期、基期与父级指标对账的证据不得继续下钻。
- `insight_query_planner` 在任何查询前校验完整且等长的周期、上海时区当前日期、指标与维度权限、下钻深度和无环块依赖；所有本期、基期、趋势及下钻查询均通过现有 `validate_metric_query_result` 派生，不另建过滤操作符规则。
- `BuiltinInsightTemplateProvider` 只负责把模板解析为 `AnalysisPlan`：内置 GMV 月度模板锁定 `region_name → category → brand` 下钻路径，通用模板只使用用户显式维度，未选维度时仅生成概览、趋势和 AI 块；`save_report` 不影响分析计划，存储准入由后续报告服务处理。
- `InsightGraphEvidenceService` 统一承载图谱展开、版本过滤、权限闭包和脱敏投影，返回的图谱 `Evidence` 永远为 `verified=false`，异常只降级为空证据；旧 `recall_knowledge_graph` 节点仍负责列、值、业务关键词种子及原有 progress/结果摘要，并调用同一服务，避免洞察与问数出现两套权限规则。
- 图谱业务 `metric` 节点必须通过 `business_key` 匹配 `allowed_metrics`；`fact_order` 表或列范围只用于其他业务节点，不再被当作业务指标权限的替代证明。
- `InsightNarrativeService` 只向 LLM 提供允许分析块及受控 `InsightFact` 槽位，不传 `Evidence.payload`、Cube 原始行或全局数字白名单；每次总结在调用前显式消耗一次 LLM 预算，`await_with_budget` 不再重复计数。模型只能选择事实与句式，服务端使用 `member/value/display/period_label` 槽位渲染声明，`validate_claims` 再校验声明形式、值类型、证据集合、完整性、指标/期间/过滤/成员/来源上下文与方向极性。
- AI 证据与事实映射同时按允许分析块的 `evidence_refs` 裁剪，Prompt 与声明校验使用同一范围。真实 `current + baseline` 比较要求两期来源映射完整且业务上下文一致，派生 `comparison` 事实也须语义一致；图谱只允许无数字、非因果关联，限制声明不渲染数字。
- 排查发现：共享 `await_with_budget` 的通用异常分支目前用 `RuntimeError()` 判断 LLM 失败类型，`httpx` 传输异常会原样传播但不会计入熔断；该旧行为未随洞察 Task 3 修改，后续若修复需单独执行现有问数链路回归。
- `InsightReportService` 直接组合模板计划、共享指标执行、图谱证据和 AI 归纳，不调用 `/api/query`。报告按稳定 Kahn 拓扑执行 DAG：非 AI 块要求依赖全部 `success`，AI 可读取 `partial` 依赖但任何 `error` 依赖均在 Cube/LLM 前阻断；主指标总量失败仍产生整报告唯一错误终态，其他块异常按块降级。`report_result/error` 只在 `generate` 统一去重，报告部分完成记为 `partial`，不计入成功。
- 每次洞察派生查询由 `InsightQueryAuditService` 使用 `root_request_id:sequence` 审计，保存实际 IR、Cube 查询和块/深度/路径上下文，失败仅记录日志。`serialize_sse_event` 是问数与洞察共用帧格式，`QueryService` 原协议字段保持不变；`InsightReportStream` 另行负责报告序号、心跳、持久化和终态去重。
- 贡献与每层下钻都必须生成派生 `Evidence`，在字符串投影前保留变化额、贡献率及百分比展示字面量，供真实 AI 引用校验使用；TopN 的“其他”只要包含缺失成员就整组标记 `missing`，不得补零。审计 `block_id` 使用实际触发查询的分析块，深层下钻的普通异常只降级当前块，截断与对账失败使用不同停止原因。
- 独立报告入口为 `POST /api/insight-reports/generate`，事件重放为 `GET /api/insight-reports/events/{request_id}`；二者使用独立的 `api:insight-report execute` 权限和带部门范围校验的 `QueryPrincipal`，不经过 `/api/query` 或其权限依赖。`insight_report.enabled=false` 时路由在认证和存储依赖前返回 404。
- 即席报告无需数据库报告表即可重放：`InsightReportStream` 在首帧前向 Redis 写入用户、策略版本和部门范围摘要，TTL 与 SSE 帧一致；重放重新构造当前权限快照，非所有者或摘要变化返回 403，不重新执行报告。生成路由复用资源准入和请求体上限，等待事件期间发送心跳，断开时关闭生成器并释放租约。

## 2026-11-01 洞察报告阶段二公共契约

- `EvidenceRegistry` 与 `FactRegistry` 分别分配报告内 `ev_000001`、`fact_000001` 序列，不再用块名或深度作为身份。派生证据的 `source_scopes/time_ranges/query_fingerprints` 均以原始来源证据 ID 为键，同期间多来源不覆盖；事实保留实际父过滤、绝对期间与来源映射，父证据链只承担关系追溯，不替代来源键。
- 只有本期、基期都未截断、无 `NULL` 指标、父级值齐全并满足对账时，单边缺失成员才按零补集；不完整期间保留 `missing`，`NULL` 永不转零。结构占比只使用本期完整性，异动贡献要求两期完整，未对账或部分证据不得生成肯定归因事实。
- 单报告 `_NumericState.execution_cache` 使用规范化 Cube 查询、权限主体和语义版本的 `query_fingerprint`，键中不含块 ID；同指纹并发共享一次实际执行，命中返回同一结果且不重复消耗查询/成员预算或写 Cube 审计，失败与取消不缓存。证据仍按块独立绑定，缓存不合并各块的展示投影。

## 2026-11-03 洞察归纳低推理预算

- `InsightNarrativeService` 的 LLM 归纳是独立短输出调用，不能把 `reasoning_effort/max_tokens/response_format` 绑定到共享 `llm` 实例上影响问数节点；仅在 `summarize` 内用 `llm_client.bind(**_NARRATIVE_MODEL_PARAMS) | JsonOutputParser()`，参数固定为低推理、4096 token 与 JSON object。
- Kimi-K3 默认长推理导致真实请求超时，且实测模型可能发明未注册 `claim_form`；Prompt 必须显式列出与 `validate_claims` 一致的 `claim_type/claim_form` 对应关系，并说明 `current/baseline → metric_value`、`change → member_*` 极性句式、`change_rate/structure_share/net_change_share → 同名 claim_form`。确定性校验仍保持最终拒绝权。
- 追加真实验收否决了 1024 token：Kimi-K3 在 29 事实生产叙事中仍会把推理预算耗尽；用户切换到 `glm-5.3-flash` 后，局部 `max_tokens=4096` 的 29 事实生产叙事 27.8 秒返回，21 条声明通过、9 条被确定性校验拒绝，事实/证据/极性合法。该上限覆盖模型推理与 JSON 输出的合计预算，不是延长报告 90 秒总预算。
- 局部 bind 会被 LangChain `RunnableBinding` 传入测试替身，替身函数需接受 `**kwargs`；这证明的是调用契约，不能替代真实模型下的默认 90 秒预算 HTTP GMV 端到端验收。

## 2026-11-03 洞察审计并发写入修复

- 真实 GMV 验收暴露：`_ensure_totals` 与 `_get_breakdown` 的 `asyncio.gather` 让本期/基期两个缓存 owner 并发走到审计写入，而 `InsightQueryAuditService`/`QueryAuditRepository` 共用请求级 `AsyncSession`（`get_meta_session`），并发 `add`/`commit` 触发 `InvalidRequestError: This session is provisioning a new connection; concurrent operations are not permitted`；`record` 吞异常仅记日志，表现为报告成功但审计行静默丢失（验收中 9 条派生查询只落库 5 条）。
- 修复收敛在洞察侧：`InsightQueryAuditService` 持有实例级 `asyncio.Lock`，仅把 `repository.save` 串行化；服务由 DI 按请求组装，锁与请求级 Session 同生命周期。权限快照、查询/成员预算、指纹执行缓存（非 owner 不写审计）、失败审计与吞错记日志语义均不变；`/api/query` 的 `QueryService` 直连 `QueryAuditRepository`，不经过该服务，行为零改动。
- 同日真实 HTTP 复验发现锁只是第一层：修复并发后仍 0 条审计。第二层根因是 `main.py` 中间件把 `uuid.uuid4()` 的 UUID 对象写入 `request_id_ctx_var`，洞察路由原样传给 `InsightReportService`，`_execute_uncached_query` 把它放进 `insight_context.root_request_id/parent_request_id`，`_json_safe` 原样透传，`metric_query` JSON 列 `json.dumps` 抛 `TypeError: Object of type UUID is not JSON serializable`（SQLAlchemy 包成 `StatementError`），每条审计写都失败并被吞掉。修复仍收敛在洞察审计服务：`_json_safe` 递归时把 `UUID` 转 `str`；`record` 内 f-string 拼的 `root_request_id:sequence` 本来就是字符串，不受影响。注意单元测试若只传字符串 request id 永远测不到这一层，审计替身需对 JSON 列做真实 `json.dumps` 校验才有保真度。
