# Agent 可观测分析流程（Describe* 版）

分析入口是 `scripts/agentobs_query.py`（走 AgentObs 的 Describe* 接口）。命令见 `references/query-library.md`。 API Key 模式下入口是 `scripts/agentobs_apikey_query.py`（网关 HTTP API，无需 ApplicationId / Region），命令相同，见 `references/apikey-query.md`。

## 目录

- 查询前检查
- 错误诊断
- 性能分析
- Token 成本
- 用户与会话
- 趋势与报告

## 查询前检查

1. 确认 TopicId（会自动反查成 ApplicationId）、地域（应用所在 Region）和时间范围。
2. 先跑小窗口（如 `--limit 5 --from "1h ago"`）看有没有数据，再上分析。
3. 确认单位：接口层 `Duration` 是**毫秒**；`SpanJson` 里的 `start/end/duration` 是**纳秒**。
4. 确认 `StatusCode` 实际取值（`UNSET` / `OK` / `ERROR`）——没有 `2` 这种旧枚举。
5. 从样本里确认 user / session / model / token 分别落在 `attribute` 的哪些键上。
6. 记住能力边界：**没有 SQL 聚合**，统计要在本地算。

## 错误诊断

1. 用 `trace-list --filter "StatusCode=ERROR"` 筛，拿到错误 Trace 列表。
2. 判断错误是持续出现还是集中突发（对比不同时间窗的 `TotalCount`）。
3. 选高频错误的 TraceId，用 `span-list --filter "TraceId=<id>" --order-by StartTime --order Asc` 取全部 Span，还原调用链。
4. 找调用链里**第一个** ERROR Span，区分根因和后续级联错误。
5. 输出错误类型、影响范围、证据 TraceId、可能根因和修复建议。

## 性能分析

1. 只用根级 Span（`ParentSpanId` 为空 / `SpanKind` 为 `entry` / `gateway` / `agent`）统计 P50/P90/P99，
   避免子 Span 重复计数。
2. `span-list --order-by Duration` 列出慢请求，再下钻子 Span 定位耗时来源。
3. 按 `ModelOrTool` 比较调用量、平均耗时和 P90。
4. 明确展示值已从纳秒换算为毫秒。

## Token 成本

1. 从 Span 的 `InputTokens` / `OutputTokens` / `TotalTokens` 取（接口已算好，无需解析 attribute）。
2. 按模型、按 Trace 聚合，列出高消耗 TraceId（`trace-list --order-by TotalTokens`）。
3. 费用直接用接口返回的 `TotalCost`（按应用「成本估算」配置算的）——**为 0 时先确认是没配价格还是真免费**。
4. 没有单价信息时只报告 Token，不虚构金额。

## 用户与会话

1. `UserId` / `SessionId` 是接口的顶层字段，可直接按 `UserId=` 筛选 Trace。
2. 用户画像：用 `trace-list --filter "UserId=<id>"` 筛，数请求数、错误数。
3. 会话：`session-list` 列表 → `session --ids <id>` 详情（TraceCount、耗时、Token、费用）。
4. 会话内的 Trace 不在 `session` 返回里，用 `trace-list --filter "SessionId=<id>"` 筛。

## 趋势与报告

报告包含：

1. 数据范围：ApplicationId、地域、时间段。
2. 请求量、错误率、P50/P90/P99、活跃用户等核心指标。
3. 主要异常及其 TraceId 证据。
4. 与上一周期的变化（对比两个时间窗的 `TotalCount`）。
5. 按影响和可执行性排序的建议。

区分以下状态：

- 已验证：Describe API 返回了支持结论的数据。
- 部分验证：有数据，但缺字段（如 Tags / ReasoningTokens 映射不上）或采样不足。
- 未验证：API 未执行、查询失败或时间范围无数据。
