# API Key 模式查询（网关 HTTP API）

> **适用范围：仅腾讯内部团队使用。** 该模式依赖腾讯内部查询网关与 Langfuse API Key，不对外提供。

当用户说「**通过 API Key 方式查询**」，或提到 **API Key / APIkey / api-key / API 模式** 等类似描述（含「用 API Key 查一下…」「我的 API key 是什么」），说明用户使用的是 API Key 鉴权模式。此时切换到本文档的查询方式：走 AgentObs 查询网关的 HTTP API，用 Langfuse API Key 做鉴权。

## 与默认模式的区别

| | 默认模式（cloud） | API Key 模式（apikey） |
| --- | --- | --- |
| 鉴权 | 腾讯云 SecretId/SecretKey（TC3 签名） | Langfuse API Key → HTTP Basic |
| 入口 | `cls.tencentcloudapi.com` 云 API | `$AGENTOBS_GATEWAY_URL/<资源>/<动作>`（网关地址由使用者填写） |
| 是否需要 ApplicationId | 需要（`--app`） | **不需要**（网关按 key 可见范围决定） |
| 是否需要 Region | 需要（`--region`） | **不需要**（后端部署决定） |
| 日志主题 / Logset | 接入时才涉及 | **不涉及** |
| 脚本 | `scripts/agentobs_query.py` | `scripts/agentobs_apikey_query.py` |
| 命令 / 过滤语法 / 输出 | 相同（trace-list、trace、span-list、span、session-list、session、check） | 相同 |

API Key 模式下**不要询问 ApplicationId、Region 或日志主题**——这些概念在 API Key 模式里不存在。

## 触发与路由

`scripts/intake.py` 会根据用户请求自动判断，`query_mode=apikey` 时 `status` 直接为 `ready_for_analysis`，`region_status=not_required`。

触发词（任出现在请求里即可）：`API Key`、`APIkey`、`api-key`、`api_key`、`API 模式`、`Langfuse ... key`、`public key` / `secret key`，以及「通过 API Key 方式查询」「用 API Key 查一下」「我的 API key 是什么」这类描述。

也可以显式指定：

```bash
python3 <Skill目录>/scripts/intake.py --request '<原始请求>' --current-dir <工作区> --query-mode apikey
```

## API Key 从哪里来

只有 Langfuse 控制台能创建/查看 API Key，脚本不代劳：

1. 打开 Langfuse 控制台（地址由管理员提供，需 iOA 登录）
2. 进入 项目 → **Settings → API Keys**
3. 复制一对 `public key`（`pk-lf-…`）和 `secret key`（`sk-lf-…`）

用户问「我的 API key 是什么」时：
- 先跑 `check`：若已配置，告知当前在用的 public key 前缀（只展示前缀，**不展示 secret**）及来源；
- 若未配置：说明 key 在以上页面获取，并请用户提供（或自己写入凭证文件）；
- 然后**仍按 API Key 模式继续查询**（用户的意图是查数据，不是只问一个问题）。

## 凭证配置（环境变量或 Skill 专属文件，二选一）

`scripts/agentobs_apikey_query.py` 的凭证读取顺序（环境变量优先）：

1. **环境变量** `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`（由使用者的 Shell / 容器 / CI 注入）
2. **Skill 专属文件** `<Skill目录>/.credentials/langfuse.env`（也兼容 `.credentials/credentials.env` 里的同名键）

方式一 · 环境变量（适用于 Shell / CI / 容器）：

```bash
export LANGFUSE_PUBLIC_KEY=pk-lf-...
export LANGFUSE_SECRET_KEY=sk-lf-...
```

方式二 · Skill 专属文件（Agent 收到用户提供的一对 key 后写入，不要回显完整 secret）：

```text
<Skill目录>/.credentials/langfuse.env
```

```dotenv
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
```

权限 `chmod 600`。

**注意**：`LANGFUSE_BASE_URL` 是 Langfuse 实例地址，只用于说明 key 的来源，**不是查询网关地址**。

## 网关地址

查询网关地址由使用者提供，填进 `AGENTOBS_GATEWAY_URL`（只写域名即可，脚本自动补 `https://` 与 `/api/v1`，不做任何域名转换）：

```dotenv
AGENTOBS_GATEWAY_URL=https://<查询网关域名>
```

两种配置方式（二选一）：

1. 环境变量：`AGENTOBS_GATEWAY_URL=https://<查询网关域名>`
2. Skill 专属文件 `<Skill目录>/.credentials/gateway.env`（推荐，一次配置长期生效），权限 `chmod 600`

未配置时 `check` 与查询命令会给出同样的填写指引。地址若返回重定向或 TLS 握手被拒，脚本会给出定位与下一步；**不要做浏览器/SSO 操作，也不需要浏览器登录态。**

## 查询

```bash
G=<Skill目录>/scripts/agentobs_apikey_query.py

python3 $G check                                                   # 自检：key / 连通性 / 可见数据量
python3 $G trace-list --from "30d ago" --limit 20                  # 最近 Trace
python3 $G trace-list --from "24h ago" --filter "StatusCode=ERROR" --order-by Duration
python3 $G trace --ids "<trace-id>"                                # 统计值（耗时/Token/费用/输入输出）
python3 $G span-list --filter "TraceId=<trace-id>"                 # 展开调用树
python3 $G span --ids "<span-id>" [--raw-span]
python3 $G session-list --from "7d ago" --order-by TraceCount
python3 $G session --ids "<session-id>"
python3 $G trace-list --from "7d ago" --limit 100 --fetch-all      # 翻页取完
python3 $G trace-list --from "2h ago" --json                       # 原始 JSON
```

命令与默认模式的 `agentobs_query.py` 完全同名同参，只是**没有 `--app` / `--region`**。时间、过滤、排序、分页参数含义一致（`--from "2h ago"`、`--filter "Key=Val"`、`--order-by`、`--limit`、`--offset`、`--max-io`、`--json`、`--raw-span`、`--fetch-all`）。

## 网关层能力边界（与直连 Describe* 不同）

网关支持的过滤条件如下，**报错 10001 时按此调整过滤条件**：

| 列表接口 | 网关支持的过滤 |
| --- | --- |
| `trace-list` | `TraceId` / `SessionId` / `UserId` / `StatusCode` / `Model` 用 `=`；`Duration` 用 `>` `>=` `<` `<=`；`UserName` 用前缀 `^`；`Input` / `Output` 用 `~`（包含） |
| `span-list` | `TraceId` / `SessionId` / `UserId` / `StatusCode` / `SpanKind` / `ModelOrTool` 用 `=`；`Input` / `Output` 用 `~`（包含） |
| `session-list` | `SessionId` / `UserId` 用 `=` |

网关**不支持**：`Tags`、`Metadata.*`、`Environment` / `Release` / `Version`（仅 Langfuse 模板可用）、`Name`、`SpanKind` 在 trace-list 上、`NE`（`!=`）、`LIKE`（`~` 仅限 Input/Output）。不支持时返回 HTTP 200 + `Response.Error`（`FailedOperation type:business, code:10001`），脚本会给出可用的过滤组合提示。

其他限制：

- `Limit` 最大 100（默认 20），超过报 `InvalidParameter 参数无效 ... 最大支持 100`。
- 列表接口必须同时传 `From` 和 `To`（缺一报 `InvalidParameter 缺少参数 From`）；脚本默认 `--from "1h ago"`。
- 详情接口 `--ids` 每批最多 10 个（超过报参数无效）；`trace` / `session` 详情支持 `--max-io`。
- 时间范围字段是毫秒；单次窗口建议 ≤30 天。
- 返回的 `RequestId` 为 `"NO_API_REQUEST"` 或空数据，表示当前身份在该范围无可见数据（不是错误）。
- 数据范围由 **API Key 所属 Langfuse 项目**决定：不同项目的 key 看到的 Trace / Span 数量不同。这是预期行为，不是数据丢失。

## 常见报错定位

| 报文 | 含义 | 下一步 |
| --- | --- | --- |
| `[HTTP 401] unauthorized: missing or invalid credentials` | API Key 无效、不完整或被删除/轮换 | 到 Langfuse 控制台 → 项目 → Settings → API Keys 核对或重新生成 |
| `code:10001 ... operator EQ is not supported by filter key UserName` | 该字段/运算符未被网关开放 | 按上表换支持的组合（如 UserName 用 `^` 前缀） |
| `filter key Tags/Metadata.* is not supported` | 网关未支持该过滤字段 | 改用 TraceId / StatusCode 等先收窄，再在本地过滤 |
| `InvalidParameter ... 最大支持 100` | Limit 超限 | `--limit` 降到 ≤100，用 `--offset` / `--fetch-all` |
| `InvalidParameter ... 超过最大限制 10 个` | 详情 IDs 超限 | 分批传 `--ids`，每批 ≤10 |
| `InvalidParameter 缺少参数 From/To` | 列表缺时间 | 补 `--from` / `--to` |
| `[HTTP 401]` 之外的 HTTP 4xx/5xx | 网关或网络问题 | 保留 Endpoint/RequestId 报障 |

## 相关文档

- 命令速查：`references/query-library.md`
- 字段语义：`references/field-contract.md`
- 分析流程：`references/analysis-playbooks.md`
