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
