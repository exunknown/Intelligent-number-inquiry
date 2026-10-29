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
- `InsightNarrativeService` 只向 LLM 提供允许引用的分析块、证据 ID、来源、验证状态和 `number_literals`，不传原始证据 payload；每次总结在调用前显式消耗一次 LLM 预算，`await_with_budget` 不再重复计数。所有模型声明必须经 `validate_claims`：趋势/归因只能引用已验证指标证据，数字必须匹配已验证字面量，图谱不得证明因果，无引用的限制声明可以直接保留。
- AI 证据映射会同时按允许分析块的 `evidence_refs` 裁剪，Prompt 与声明校验使用同一范围；数字字面量优先识别完整 ISO/中文日期，context 的因果拦截覆盖“导致、造成、引起、使得、由于、原因是”等明确措辞，相关/关联/集中在仍可表达。
- 排查发现：共享 `await_with_budget` 的通用异常分支目前用 `RuntimeError()` 判断 LLM 失败类型，`httpx` 传输异常会原样传播但不会计入熔断；该旧行为未随洞察 Task 3 修改，后续若修复需单独执行现有问数链路回归。
- `InsightReportService` 直接组合模板计划、共享指标执行、图谱证据和 AI 归纳，不调用 `/api/query`。概览、趋势和首层归因失败终止；图谱、AI 和后续下钻按块降级；`report_result/error` 只在 `generate` 统一去重。`insight_report` 配置仅控制新入口，报告部分完成记为 `partial`，不计入成功。
- 每次洞察派生查询由 `InsightQueryAuditService` 使用 `root_request_id:sequence` 审计，保存实际 IR、Cube 查询和块/深度/路径上下文，失败仅记录日志。`serialize_sse_event` 是问数与洞察共用帧格式，`QueryService` 原协议字段保持不变；`InsightReportStream` 另行负责报告序号、心跳、持久化和终态去重。
- 贡献与每层下钻都必须生成派生 `Evidence`，在字符串投影前保留变化额、贡献率及百分比展示字面量，供真实 AI 引用校验使用；TopN 的“其他”只要包含缺失成员就整组标记 `missing`，不得补零。审计 `block_id` 使用实际触发查询的分析块，深层下钻的普通异常只降级当前块，截断与对账失败使用不同停止原因。
- 独立报告入口为 `POST /api/insight-reports/generate`，事件重放为 `GET /api/insight-reports/events/{request_id}`；二者使用独立的 `api:insight-report execute` 权限和带部门范围校验的 `QueryPrincipal`，不经过 `/api/query` 或其权限依赖。`insight_report.enabled=false` 时路由在认证和存储依赖前返回 404。
- 即席报告无需数据库报告表即可重放：`InsightReportStream` 在首帧前向 Redis 写入用户、策略版本和部门范围摘要，TTL 与 SSE 帧一致；重放重新构造当前权限快照，非所有者或摘要变化返回 403，不重新执行报告。生成路由复用资源准入和请求体上限，等待事件期间发送心跳，断开时关闭生成器并释放租约。
