# CLS Trace 字段参考（OTLP/HTTP 直传）

此参考对应 iWiki 的“方案 0：标准 OTLP/HTTP Exporter 直传”。**字段映射由 OTLP 协议保障，无需手写映射**。
本文档作为验证和分析时的字段速查表：说明 CLS 侧从 OTLP Trace 解析出的顶层字段名、来源、
时间单位及 `attribute`/`resource` 结构，便于编写检索/分析语句。

## 顶层字段

OTLP/HTTP 直传时，CLS 按 OTLP 协议自动解析出以下顶层字段（应用侧无需拼装）：

| CLS 字段 | 来源 | 说明 |
| --- | --- | --- |
| `traceID` | OTel trace ID | 32 位十六进制字符串 |
| `spanID` | OTel span ID | 16 位十六进制字符串 |
| `parentSpanID` | 父 Span ID | 根 Span 为空 |
| `name` | Span name | 原样 |
| `kind` | Span kind | OTLP 语义的 span kind |
| `start` | Span 开始时间 | 纳秒 |
| `end` | Span 结束时间 | 纳秒 |
| `duration` | `end - start` | 纳秒 |
| `statusCode` | Span status code | OTLP status（`UNSET/OK/ERROR`） |
| `statusMessage` | Span status message | 没有则为空 |
| `attribute` | `span.attributes` | Span 属性 |
| `resource` | `span.resource.attributes` | Resource 属性 |

分析时不要默认把 `userId`、`sessionId`、`model` 当成 CLS 顶层字段；这些业务语义在 `attribute` 中。

## 时间规则

- `start`、`end`、`duration` 单位均为**纳秒**（OTLP 协议规定
  `start_time_unix_nano` / `end_time_unix_nano`，duration 由消费端 `end - start` 算出）。
- OTLP 直传由协议和 CLS 侧保证纳秒不被误缩放。展示毫秒耗时时应使用 `duration / 1_000_000`；展示秒时使用 `duration / 1_000_000_000`。

## 错误状态匹配

- OTLP 直传下 `statusCode` 通常为 `UNSET/OK/ERROR`。
- 为兼容历史数据（自定义 Exporter 曾写入数字状态），分析错误时可同时匹配
  `statusCode IN ('2', 'ERROR')`。

## 业务属性兼容

分析前先抽样确认实际属性。常见候选包括：

| 语义 | 候选属性 |
| --- | --- |
| 用户 | `userId`、`user.id`、`langfuse.user.id` |
| 会话 | `sessionId`、`session.id`、`langfuse.session.id` |
| 模型 | `langfuse.observation.model.name`、`gen_ai.request.model`、`llm.model_name` |
| 输入 | `langfuse.observation.input`、`gen_ai.prompt` |
| 输出 | `langfuse.observation.output`、`gen_ai.completion` |
| 输入 Token | `gen_ai.usage.input_tokens`、`llm.token_count.prompt`、Langfuse usage details |
| 输出 Token | `gen_ai.usage.output_tokens`、`llm.token_count.completion`、Langfuse usage details |

`attribute` 与 `resource` 使用 CLS JSON 函数或已配置的 JSON 子字段索引读取，
不要把 `attribute.resourceAttribute` 当成 Resource。

## 可选字段

Span Events 和 Links 为可选能力。OTLP 直传时是否包含由 SDK 采集决定，
分析时按需读取，不影响上述基础字段的含义。
