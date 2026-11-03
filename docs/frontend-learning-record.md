# 前端学习记录

## 2026-10-29 独立洞察报告工作台

- `/insight-report` 与智能问数是独立工作模式。`App` 只切换页面，报告状态不进入 `ChatMessage`、`AgentEvent` 或问数会话；顶部模式切换在任一生成任务运行时会阻止离开，浏览器后退同样受约束。
- `insightApi.ts` 单独消费 `/api/metrics`、`POST /api/insight-reports/generate` 和 `GET /api/insight-reports/events/{request_id}`。SSE 帧沿用标准 `id` 和手写分帧，游标保存请求 ID 与 `Last-Event-ID`，网络中断最多重放一次，主动取消不重放。
- `insightState.ts` 负责纯状态归约、默认完整自然月、日期校验和重放游标；`insightSse.ts` 负责协议解析。`frontend/tests/insightState.test.mjs` 使用 Node 22 内置 test runner 和类型擦除运行，无需新增测试依赖，命令为 `pnpm test`。
- `analysis_block` 归约按 `display_order` 升序展示，与块的历史到达顺序无关；同一 `block_id` 在原位置替换去重，重放不新增重复项。相同 `display_order` 保持首次接收顺序，替换不会把并列块移到末尾。
- 通用模板只使用用户显式下钻维度；内置 GMV 月度模板固定 `region_name → category → brand`，表单不得把用户维度与该路径混合。报告请求本阶段始终 `save_report=false`，不展示保存入口。
- 报告块直接消费后端 `series`、`rows`、`levels`、`claims` 和图谱节点/关系。缺失数值显示 `—`，不得补零；`partial/error` 标题下保留警告，趋势同时提供可访问表格，AI 声明和块底部显示证据 ID，图谱只表达关联。
- 排查经验：运行中“停止生成”若在点击回调里直接切换为 submit 类型的“生成报告”，浏览器可能继续执行本次点击的默认提交，造成第二次生成。停止按钮必须先 `event.preventDefault()` 再中止流；验收同时断言生成调用次数仍为 1。
- 桌面浏览器使用临时认证适配器与模拟 SSE 验收过 1440×900、1280×720：指标/模板/过滤编辑、渐进块渲染、部分完成、非法日期、取消、切换拦截、一次重放和无页面横向溢出。临时 QA 文件不进入版本库；真实 Keycloak、Cube、Redis 与 LLM 端到端结果未在本轮验证。
