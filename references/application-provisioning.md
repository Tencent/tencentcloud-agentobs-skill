# Agent 应用自动配置

## 何时运行

只有 `new_integration` 或确认迁移后，才运行 `scripts/ensure_agent_application.py`。第一次不加 `--yes`；用户确认资源计划后才查询、复用或创建。应用、Logset 和 Topic 必须精确匹配；同名歧义或地域数量上限时停止，不自动删除或复用无关资源。

本流程同时支持：

- `AccessType=Langfuse`：Langfuse/OTLP 代码接入。
- `AccessType=Agent`：OpenAI Agents SDK、AgentScope SDK（Python、Java）、LangChain / LangGraph SDK、通用 Agent、WorkBuddy、CodeBuddy 等 OneSuite 接入，以及 DeepSeek Harness 的 DSH 插件直传。

默认不要要求用户进入控制台创建应用，也不要要求用户手工复制 TopicID。

## 输入参数

用户 Prompt 必须明确：

- Region
- 接入方式：Langfuse、OpenAI Agents SDK、AgentScope SDK（Python、Java）、LangChain / LangGraph SDK、通用 Agent、OneSuite 支持的具体 Agent、CodeBuddy + WorkBuddy、DeepSeek Harness（DSH）

应用名称和 LogsetName 可选。应用名称缺省时按接入方式自动生成；LogsetName 缺省时使用 `cls-agent-observability`。控制台已选择日志集时，Prompt 应同时携带 LogsetId 与 LogsetName；二者必须交叉验证。

接入方式映射：

```text
Langfuse             -> AccessType=Langfuse
OpenAI Agents SDK    -> AccessType=Agent
AgentScope SDK       -> AccessType=Agent
AgentScope Java SDK  -> AccessType=Agent
LangChain / LangGraph SDK -> AccessType=Agent
Agent                 -> AccessType=Agent
CodeBuddy             -> AccessType=Agent
WorkBuddy             -> AccessType=Agent
CodeBuddy + WorkBuddy -> AccessType=Agent
DeepSeek Harness / DSH -> AccessType=Agent
```

`CreateAgentApplication` 接受 `ApplicationName`、`AccessType` 和 `LogsetId`，返回 ApplicationId、Trace Topic 与指标 Topic。

## 计划优先

先运行不带 `--yes` 的计划命令：

```bash
python <Skill目录>/scripts/ensure_agent_application.py \
  --integration <langfuse|openai-agents|agentscope|agentscope-java|springai-java|langchain|eino-go|agent|具体OneSuite-Agent-ID|codebuddy-workbuddy|dsh> \
  --region <Region> \
  [--project-dir <Langfuse项目路径>] \
  [--application-name <覆盖名称>] \
  [--logset-id <控制台已选日志集 ID>] \
  [--logset-name <覆盖名称>]
```

该模式：

- 不构造云客户端；
- 不访问 CLS；
- 不产生云端或本地写入；
- 返回 `status=confirmation_required` 和完整计划；
- 退出码为 2。

你需要完成：
1. 查看 Region、Endpoint、应用名称、AccessType、日志集名称以及复用/创建动作。
2. 确认是否执行云端资源操作；请回复：`确认执行 CLS 资源计划`。

你确认后，我会：
1. 按精确匹配规则查询目标资源。
2. 复用唯一匹配资源，或创建缺失资源。
3. 获取并校验 Agent 应用、日志集和 Trace Topic 的绑定关系。
4. 为该应用复用或创建 CLS API Key，并存入 Skill 专属凭证文件（只返回脱敏指纹，不打印明文）。

预期结果：返回可供本机接入使用的 `CLS_AGENT_APPLICATION_ID`、`CLS_LOGSET_ID` 和 `CLS_TOPIC_ID`，并确保该应用已有可复用的 CLS API Key。资源准备完成后，我会继续展示对应的本机接入计划。

## 精确匹配规则

1. 应用默认按 `ApplicationName + AccessType` 精确匹配。
2. 如果环境中存在 `CLS_AGENT_APPLICATION_ID`，优先按 ID 查询，并校验返回对象的 ApplicationName 和 AccessType；不匹配时停止。
3. 未指定 LogsetId 时，按用户输入的 LogsetName 精确查找日志集；不存在才创建同名日志集。
4. 指定 `--logset-id` 时，必须同时校验该 ID 对应的实际 LogsetName 与用户请求一致；不一致时停止，不回退为同名日志集。
5. 同名应用或日志集有多个精确匹配时停止，让用户明确指定 ID。
6. 已有应用若返回 LogsetId，必须反查并校验其实际 LogsetName；与用户请求不一致时停止。控制台路径显式提供 LogsetId 时，若应用响应未提供 LogsetId，则停止，不能返回复用成功；文档最简路径可返回 `logset_name_verified=null`，但必须明确绑定关系未验证。
7. 不在创建失败后自动复用无关应用或 Topic。
8. `agent-app-` 前缀是 ApplicationId，不是 TopicID。

## 返回环境

成功复用或创建后，脚本返回：

```text
CLS_AGENT_APPLICATION_ID
CLS_LOGSET_ID
CLS_TOPIC_ID
SERVICE_NAME（仅 Langfuse，值与最终应用名称一致）
CLS_API_KEY（存入 <Skill目录>/.credentials/credentials.env，输出只给脱敏指纹）
```

这些值只合并到当前任务的业务调用和 Trace 查询子进程环境；不会传给 OneSuite 安装脚本或 pip/npm 等包管理器，不写入 `.env`、Shell 配置或项目文件。

## CLS API Key 自动创建与复用

应用创建或复用成功后，脚本用 AK/SK 调用以下接口为该应用准备一个可用的 API Key，并把明文写入 Skill 专属凭证文件（0600、git 忽略；只输出脱敏指纹，不打印明文）：

1. `DescribeApiKeys`：按 `ApplicationId` 分页列出该应用的 Key（返回 `ApiKeys`，其中 `ApiKey` 为掩码）。
2. 有启用中的 Key 时：优先复用名为 `agentobs-skill` 的 Key，否则复用第一个启用中的 Key，再用 `DescribeApiKey`（`ApplicationId` + `ApiKeyId`）取回明文。
3. 没有启用中的 Key 时：调用 `CreateApiKey`（`ApplicationId` + `ApiKeyName=agentobs-skill`）新建，并记录到 `cloud_writes`。

重复接入时默认复用已有 Key，不重复新建；只有在没有可用 Key 时才新建。这三个接口当前不在旧版生成式 SDK 中，脚本通过 Common Client 直接发起，与 Agent 应用/日志集接口共用同一套 AK/SK 鉴权。

## SDK 兼容策略

STS 校验完成后、展示资源计划前，运行 `python -B scripts/check_sdk_capabilities.py --region <Region>`。脚本在导入前设置 `sys.dont_write_bytecode=True`，避免能力检查生成 `__pycache__`。该检查只做本地导入和符号检查，输出 Python 绝对路径、资源 Client 模式与 Trace 查询 Client 模式，不访问云端、不产生写入。

优先使用当前环境中生成式 `ClsClient` 的 Agent API。若旧版 SDK（例如 3.0.1056）没有生成 `CreateAgentApplication` 或 `DescribeAgentApplications`，自动回退到从 3.0.396 起提供的 Common Client，使用相同的 `cls` 产品、`2020-10-16` 版本和 Action 名发起请求。不要仅因为生成式方法缺失就升级系统 SDK、影响其他工具，或要求用户创建隔离环境。

仅当 `tencentcloud-sdk-python-common` 不存在、Common Client 也不可用时，才报告依赖缺失并等待用户确认安装。

## 权限与错误

凭证至少需要：查询/创建 Agent 应用、查询/创建日志集、写入 Trace Topic 和查询 Trace（DescribeTraces / DescribeSpans / DescribeSessions）所需权限。

错误必须按 API 和错误码报告：

- `AuthFailure.SecretIdNotFound`：SecretId 不存在或无效。
- `AuthFailure.SignatureFailure`：SecretKey 错误、密钥对不匹配、空白字符或本机时间异常。
- `UnauthorizedOperation`：身份有效但权限不足。
- `UnsupportedOperation`：地域或产品能力不支持。
- 网络、限频或服务错误：保留 API、错误码和 RequestId。

不要因任意错误要求用户重置密钥，也不要静默切换地域、应用或 Topic。

### Agent 应用数量上限

遇到 `OperationDenied` 或等价的每地域 Agent 应用数量上限错误时：

1. 报告本次 Region 和错误码。
2. 报告 `cloud_writes`，明确本次失败前是否创建过日志集或其他资源。
3. 只把 Topic 归属、AccessType 和用户目标都明确匹配的应用列为复用候选。
4. 给用户三个选项：复用明确候选、改选 Region、进入控制台人工清理。
5. 不自动删除，不按“看起来相似”的名称复用，不静默切换 Region。
