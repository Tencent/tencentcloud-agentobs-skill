# Agent 可观测查询库

查询入口是 `scripts/agentobs_query.py`，走 AgentObs 的六个查询接口：`DescribeTraces` / `DescribeTrace` / `DescribeSpans` / `DescribeSpan` / `DescribeSessions` / `DescribeSession`。

> 如果用户提到 API Key / API 模式（如「我的 API key 是什么」），改用 `scripts/agentobs_apikey_query.py`（网关 HTTP API + Langfuse API Key 鉴权，无需 ApplicationId / Region），命令同名同参，详见 `references/apikey-query.md`。

```bash
S=<Skill目录>/scripts/agentobs_query.py
APP=<ApplicationId>       # agent-app-xxxxxxxx-xxxx-...
```

## 查询前：先自检

```bash
python3 $S check --app $APP
```

依次检查凭证、接口连通性、应用是否有数据，失败时给出分层定位与下一步。

## 命令速查

| 命令 | 接口 | 用途 |
| --- | --- | --- |
| `trace-list` | `DescribeTraces` | 查 Trace 列表（一行一次调用） |
| `trace` | `DescribeTrace` | 按 ID 取 Trace 统计值（耗时/Token/费用/状态/输入输出） |
| `span-list` | `DescribeSpans` | 查 Span 列表（一行一个节点） |
| `span` | `DescribeSpan` | 按 ID 取 Span 详情；`--raw-span` 读 SpanJson 原文 |
| `session-list` | `DescribeSessions` | 查会话列表 |
| `session` | `DescribeSession` | 按 ID 取会话详情 |
| `check` | — | 环境自检（凭证 / 连通性 / 应用数据） |

**核心模型**：列表接口只返回「这一行本来就有的字段」，统计值（耗时、Token、费用、状态、输入输出）要用详情接口按 ID 补齐。所以查一个列表页是**两次请求**：先列表拿 ID，再详情补值。

## 常用命令

```bash
# 看最近有哪些 Trace
python3 $S trace-list --app $APP --from "2h ago" --limit 20

# 只看报错的，按耗时降序
python3 $S trace-list --app $APP --from "24h ago" --filter "StatusCode=ERROR" --order-by Duration

# 某条 Trace 的统计值（耗时、Token、费用、输入输出）
python3 $S trace --app $APP --ids "<trace-id>"

# 展开这条 Trace 的调用树
python3 $S span-list --app $APP --filter "TraceId=<trace-id>" --limit 100 --order-by StartTime --order Asc

# 某个 Span 的详情；加 --raw-span 看原始日志
python3 $S span --app $APP --ids "<span-id>"
python3 $S span --app $APP --ids "<span-id>" --raw-span

# 会话
python3 $S session-list --app $APP --from "24h ago" --order-by TraceCount
python3 $S session --app $APP --ids "<session-id>"

# 翻页取完 / 原始 JSON
python3 $S trace-list --app $APP --from "7d ago" --limit 100 --fetch-all
python3 $S trace-list --app $APP --from "2h ago" --json
```

## 场景速查

| 想做什么 | 怎么做 |
| --- | --- |
| 看最近有哪些调用 | `trace-list --from "1h ago"` |
| 看某条 Trace 的完整调用链 | `span-list --filter "TraceId=<trace-id>"` |
| 按错误筛 Trace | `trace-list --filter "StatusCode=ERROR"` |
| 按对话内容找调用 | `trace-list --filter "Input~退款"` / `--filter "Output~抱歉"` |
| 慢请求（根级 Span） | `span-list --filter "SpanKind=entry" --order-by Duration` |
| Token 消耗最高的 Trace | `trace-list --order-by TotalTokens --limit 20` |
| 某个用户的全部请求 | `trace-list --filter "UserId=<user-id>"` |
| 报错的工具调用 | `span-list --filter "SpanKind=tool" --filter "StatusCode=ERROR"` |
| 某条 Trace 的统计值 | `trace --ids "<trace-id>"` |

## 按输入输出筛选

`Input` / `Output` 是语义字段，可按对话内容检索调用：

```bash
python3 $S trace-list --app $APP --from "7d ago" --filter "Input~退款"
python3 $S span-list --app $APP --from "7d ago" --filter "Input~退款" --filter "SpanKind=tool"
```

规则：

- `Input` / `Output` 只能用 `~`（PREFIX），它**实为「包含」语义**——关键词出现在句中任意位置都能命中，不要求开头。
- 大小写不敏感。
- `LIKE` / `EQ` / `NE` 都会报 `operator XXX is not supported by filter key Input`。
- Trace 级筛根 Span 的输入输出（首轮问、最终答）；Span 级筛该条 Span 自己的输入输出。
- 输入输出默认截断 200 字符（`--max-io` 调，`--raw-span` 不截断），但**筛选是对完整内容做的**，不受截断影响。
- `session-list` 不支持 `Input` / `Output` 筛选。

## 参数

| 参数 | 说明 |
| --- | --- |
| `--app` | ApplicationId；除 `check` 外必填 |
| `--region` | 应用所在 Region，默认 `ap-beijing` |
| `--from` / `--to` | 时间范围，支持 `2h ago`、`7d ago`、毫秒时间戳、`2026-12-14 10:00`；默认 1 小时前到现在 |
| `--filter` | 过滤条件，可多次，之间是 AND，语法见下 |
| `--order-by` / `--order` | 排序字段 / `Asc`\|`Desc`（默认 Desc） |
| `--limit` / `--offset` | 分页，单页最大 100 |
| `--ids` | 详情接口的 ID 列表，逗号分隔，每批最多 10 个 |
| `--max-io` | 展示时输入输出截断长度，1~200，默认 200；`--raw-span` 不截断 |
| `--fetch-all` | 列表自动翻页取完 |
| `--raw-span` | span 命令直接打印 SpanJson 原文 |
| `--json` | 输出原始 JSON |

**过滤语法**：

```bash
--filter "StatusCode=ERROR"           # 等于
--filter "Duration>=1000"             # 大于等于（毫秒）
--filter "Input~退款"                  # 包含（Input/Output 唯一可用的运算符）
--filter "UserName^ops"               # 前缀
--filter "Metadata.channel=wechat"    # Metadata 字段
```

运算符：`=` `!=` `~` `^` `>` `>=` `<` `<=`。范围用两个 filter 表达。**Input/Output 只接受 `~`。**

## 字段语义

完整字段表见 `references/field-contract.md`。
关键点：Span 的原始日志在 `SpanJson` 里（`attribute` 是双层 JSON 字符串，要解两次）；
`duration` 接口层是**毫秒**，`SpanJson` 里是**纳秒**。**性能统计只用根级 Span**（`ParentSpanId` 为空；近似用 `SpanKind=entry`）。

## 降级与限制

- 端点固定为 `cls.tencentcloudapi.com`。个别地域的 AgentObs 服务尚未发布时会报后端路由错误（`rpc name ... invalid`），换已发布地域或等发布。
- 时间窗过大偶发 `InternalError`，缩小窗口或重试即可。
- 能力边界：没有检索式全文搜索（只能用 `Input/Output` 的 `PREFIX`）、没有 SQL 聚合、没有跨 Trace 的关联查询（除 SessionId）。
