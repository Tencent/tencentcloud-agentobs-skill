# Changelog

本文件记录 `tencentcloud-agentobs-skill` 的版本变更，格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。

## [1.0.45]

### Changed

- 回滚至 1.0.43 的内容，撤回 1.0.44 的 AgentObs Describe* 查询层和 API Key 查询模式。
- Trace 验证与查询恢复走 SearchLog（`scripts/cls_search.py`）。
- 保留 1.0.44 的 `.gitignore` 改进：忽略 `.credentials/` 下除示例外的全部文件。

## [1.0.44]

### Added

- 查询层改为 AgentObs Describe* 接口：新增 `scripts/agentobs_query.py`（trace-list / trace / span-list / span / session-list / session / check）与 `scripts/agentobs_trace.py`（供验证脚本回查），取代此前的旧查询脚本。支持服务端筛选、排序、时间范围和分页；列表只返回行字段，统计值（耗时、Token、费用、状态、输入输出）通过详情接口按 ID 补齐。
- 新增 **API Key 模式** 查询（仅腾讯内部团队使用）：`scripts/agentobs_apikey_query.py`，走 AgentObs 查询网关 HTTP API（`$AGENTOBS_GATEWAY_URL/<资源>/<动作>`，网关地址由使用者自行填写，不内置默认域名），用 Langfuse API Key 做 HTTP Basic 鉴权；无需 ApplicationId、Region 和日志主题，命令与输出格式与 `agentobs_query.py` 一致。
- `scripts/intake.py` 识别 API Key 模式（用户提到 API Key、API 模式或问「我的 API key 是什么」时），输出 `query_mode=apikey` 并直接 `ready_for_analysis`，不再追问 ApplicationId / Region；`task_mode=analyze` 的判定与显式 Region 处理同步调整。
- `scripts/intake.py` 识别带 owner 前缀的 SkillHub 地址（`/skills/<owner>/<slug>`，如 `/skills/tencent-adm/tencentcloud-cls-agent-obs`）。
- 新增 `references/apikey-query.md`：API Key 模式适用范围、触发规则、key 获取与配置（环境变量优先，其次 Skill 凭证文件）、网关过滤能力边界与报错定位。

### Changed

- 查询网关地址为使用者自填变量 `AGENTOBS_GATEWAY_URL`（环境变量或 `.credentials/gateway.env`），未配置时给出填写指引；脚本自动补 `/api/v1`，不做域名转换，遇到重定向给出明确报错。
- `SKILL.md` 精简：§2 CLS 资源、§3 本机接入、§4 Trace 验证的执行细节移入 `references/application-provisioning.md` 与 `references/integration-paths.md`；API Key 模式说明只保留第 5 节一处指针。第 5 节按 `query_mode` 区分查询脚本（cloud 用 `agentobs_query.py`，apikey 用 `agentobs_apikey_query.py`）。
- 验证脚本 `verify_agent_traces.py`、`verify_langfuse_trace.py` 改用 `agentobs_trace` 回查；`references/query-library.md`、`references/analysis-playbooks.md` 按 Describe* 接口重写，并补充 API Key 模式入口说明。
- API Key 模式网关地址只做补全：缺协议补 `https://`，路径补 `/api/v1`，不做任何域名转换。网络/TLS 失败改为给出定位指引，不再输出 traceback。
- `references/` 与 `scripts/` 中旧检索层的表述统一改为 AgentObs Describe* 查询口径；`check_sdk_capabilities.py` 的查询客户端能力检查改为检测 `DescribeTraces`，输出键改为 `trace_query_client_mode` / `SDK_TRACE_QUERY_CLIENT`。
- 与 1.0.41–1.0.43 合并：保留 TKE / Kubernetes 容器接入、默认 API Key 鉴权、自动复用或创建 CLS API Key、Python 探针与 Pi SDK 等全部接入能力。
- `.gitignore` 改为忽略 `.credentials/` 下除示例外的全部文件，避免 `langfuse.env`、`gateway.env` 被误提交。

## [1.0.43]

### Added

- `ensure_agent_application.py` 建/复用应用后自动准备 CLS API Key：先用 `DescribeApiKeys` 列出该应用的 Key，有启用 Key 则用 `DescribeApiKey` 取回明文复用（优先名为 `agentobs-skill` 的 Key），没有才 `CreateApiKey` 新建，并把明文写入 Skill 专属凭证文件（0600、git 忽略），输出只给脱敏指纹。
- 资源计划与确认话术同步说明 API Key 的复用/创建，结果新增 `api_key_fingerprint` 和 `api_key_created` 字段。

### Fixed

- OpenAI Agents SDK 未替换进程内默认 OpenAI backend processor，使用 OpenAI 兼容 Key 时触发 401：托管初始化改为 `setup(CLSConfig(replace_existing_processors=True))`，只保留 `CLSTracingProcessor`。

## [1.0.42]

### Fixed

- OpenAI Agents SDK 的 `service.name` 不跟随 `--service-name`：托管初始化新增 `CLS_AGENT_TYPE`，让服务名与 LangChain / AgentScope 一致写入 Trace。
- 各接入脚本 `--auth` 默认值统一为 `api-key`，与“默认推荐 API Key”对齐（此前多数脚本默认 `secret`，TKE 已是 `api-key`）。

## [1.0.41]

### Added

- TKE / Kubernetes 容器中的 AI Agent 接入（`scripts/tke_onesuite_integration.py`、`references/tke-onesuite.md`）：`plan` 校验参数与 OneSuite 版本，`render --yes` 生成 `install-onesuite.sh`、`entrypoint.sh`、`Dockerfile.agentobs`、Deployment/Service YAML 和 `create-secret.sh`，支持运行期接入与镜像接入，鉴权支持 API Key（默认）、SecretId/SecretKey 和 UIN；`inspect` 只读检查已有 Deployment，`verify` 在 Pod 内运行 `onesuite-pilot doctor/status`。Skill 不向集群写入资源。
- `intake.py` 识别 TKE、Kubernetes、K8s、集群、Pod 等请求，输出 `deployment: "tke"`，并新增 `--deployment` 参数。

### Notes

- 镜像接入在构建阶段使用占位凭证安装，必须加 `--skip-cls-check`，否则占位 Endpoint 无法通过安装器凭证探测而中止安装。
- 官方安装器没有按版本归档：生成文件时下载并固定 SHA-256，随镜像分发；安装包按版本 URL 下载并校验 SHA-256。
- 与官方文档 138187 的差异：不在 HOME 挂载 emptyDir（否则镜像接入安装的文件被遮住）、不生成 Service、不使用 preStop（由 entrypoint 先停 Agent 再刷出采集缓冲区）、构建时检查 bash/npm/Node.js ≥ 18 并按发行版自动补装 curl、创建 uid 1000 用户；opencode 健康检查用 TCP 探针（其 HTTP 接口强制 Basic Auth，K8s `httpGet` 无法携带鉴权）。

## [1.0.40]

### Fixed

- Eino Go：生成的 `agentobs_setup.go` 按鉴权方式只声明实际使用的凭证变量，修复两种鉴权模式下 `go build` 均失败的问题。
- Python 框架 SDK 升级到支持 `CLS_API_KEY` 的版本：OpenAI Agents `0.0.3`、AgentScope `0.1.6`、LangChain `0.0.4`；Pi SDK 升级到 `0.1.2`。
- DeepSeek Harness：重启门禁与重启环境接受单独的 `CLS_API_KEY`，Skill 重启时从凭证文件注入。
- `intake.py` 识别 `https://skillhub.cn/skills/tencentcloud-agentobs-skill`，旧 slug 兼容并返回新地址。
- 框架 SDK 的 `--python` 不再解析 venv 符号链接，避免 SDK 被装到 venv 之外。
- AgentScope `synthetic-verify` 不再调用 SDK 的 `cls_config verify`（该命令未 flush 即报成功），改为强制 flush 并以 CLS 返回的 request_id 判定。

### Changed

- prompt 中的 CLS API Key 在用户确认后保存到 Skill 专属凭证文件（0600、git 忽略），长期运行的应用可直接读取；新增 `--api-key-stdin`，避免 Key 出现在进程参数中。
- Java（Spring AI / AgentScope Java）优先读取环境变量 `CLS_API_KEY`，其次 Skill 凭证文件。
- `check_env.py` 在 API Key 模式下单独输出 `CLOUD_API_CREDENTIALS`，只有 API Key 时提示跳过建资源、回读需补 AK/SK；缺 Key 时引导到 Agent 可观测控制台。
- OneSuite API Key 模式校验 onesuite-pilot ≥ 1.2.12，优先读取已保存的 Key，并在 `risks` 中提示参数可见性。
- Python 探针公网模式清除继承的 `CLS_NETWORK`。
- Langfuse 模板文档以 API Key 为默认；同步 Java、Eino、Pi、Go 版本号文档。

### Verified

- 广州地域真实 Topic 上，以 API Key 上报并用 SearchLog 回读：LangChain、OpenAI Agents、AgentScope Python、AgentScope Java、Spring AI、Eino、Python 探针、Langfuse Python/TypeScript、Pi SDK；错误 Key 返回 401。

## [1.0.39]

### Added

- 所有接入路径支持 CLS API Key 鉴权（`--auth api-key`，与 `--auth secret` 二选一，默认推荐 API Key），不再仅限 Python 探针：
  - OneSuite Agent（`--cls-api-key` / `-ClsApiKey`）、DeepSeek Harness（`CLS_API_KEY` 与 `cordis.patch.yml` 的 `apiKey`）、OpenAI Agents / AgentScope Python / LangChain-LangGraph（`CLS_API_KEY`）、AgentScope Java / Spring AI（`CLS_API_KEY`）、Eino Go（`Config.APIKey`）、Langfuse（`CLS_API_KEY` + `x-cls-apikey` header）、Pi SDK（`CLS_API_KEY`）。
  - `credential_compat.py` 的 `apply_framework_sdk_environment` 支持 `auth` / `api_key`；`intake.py` 放开非探针路径的 API Key 路由；`check_env.py` 对 API Key 做统一可见性检查。
- Java SDK 依赖版本升级：Spring AI `1.0.1 → 1.0.2`、AgentScope Java `0.0.4 → 0.0.6`；Eino Go SDK 对齐 `v0.1.1`。
- Python 探针新增接入网络选择（`--network public|intranet`），内网映射为 `CLS_NETWORK=intranet`。

## [1.0.38]

### Added

- 控制台 AI 接入 prompt 可直接携带 `Agent类型`、`日志主题 ID`、`鉴权方式` 和 `API Key`；`intake.py` 解析这些字段并只回显 API Key 是否存在与脱敏指纹。
- Python 探针的 `local-verify` / `run` 支持 `--api-key`，prompt 中的 CLS API Key 只在运行时映射为探针进程环境，不写入凭证文件、Shell 配置或项目代码；`check_env.py` 同步支持该运行时凭证来源。
- 非 Python 探针收到 API Key 时明确要求改用 SecretId/SecretKey，避免误宣称 DeepSeek Harness 等路径支持 API Key。

## [1.0.37]

### Added

- Python 探针（`python-agent`）新增 CLS API Key 鉴权：`scripts/python_agent_integration.py` 的 `local-verify` / `run` 增加 `--auth secret|api-key`，`api-key` 把 `CLS_API_KEY` 从进程环境或 Skill 凭证文件映射到探针进程，`secret`（默认）仍映射 `CLS_SECRET_ID/CLS_SECRET_KEY`；`check_env.py` 同步支持 `--auth api-key` 的凭证可见性检查。

## [1.0.34]

### Added

- 支持 Pi Coding Agent 官方扩展与 SDK（`pi-sdk`，`tencentcloud-agentobs-sdk-pi@0.1.0`）：新增 `scripts/pi_sdk_integration.py`（`inspect` / `plan` / `apply --yes` / `run` / `local-verify`）与 `references/pi-sdk.md`，支持 `pi install` 扩展模式与 `createAgentObsExtension` 内嵌模式、冲突扩展提醒、内容采集范围提示及内存中 AK/SK 映射。
- 路由与 Trace 验证支持 `pi-sdk`，校验 `entry→agent→step→chat/tool` 五层调用链。

## [1.0.32]

### Added

- 支持 Python 探针无侵入接入（`python-agent`）：固定安装 `tencentcloud-agentobs-python-agent`（PyPI，或按 SHA-256 校验的 latest 离线安装包），安装前用 `pip --dry-run` 列出依赖升降级；用 `agentobs-instrument` 启动原命令，不修改项目代码，AK/SK 仅在运行时映射为 `CLS_SECRET_ID/KEY`。
- 路由新增探针关键词（探针、无侵入、不改代码、`agentobs-instrument`）；项目直接使用 Anthropic、LiteLLM、Google ADK、Claude Agent SDK 或 MCP 时识别为 `python-agent`。
- Trace 验证支持 Python 探针：有 agent 层时校验 `entry→agent→step→…→chat/tool`，仅模型 SDK 调用时校验 `chat`。

### Fixed

- 别名 `openai sdk` 不再误指向 OpenAI Agents SDK，改为 Python 探针。

## [1.0.31]

### Changed

- SKILL.md 概述改为场景驱动结构：「一句话即可开始」→「使用前提」→「交互原则」→「路由」→「执行流程」→「示例」，与线上 `tencentcloud-cls-agent-obs` 保持一致。
- 补充 Eino Go SDK 在使用前提、路由、本机接入和 Trace 验证各节的完整描述。

## [1.0.30]

### Added

- 支持 CloudWeGo Eino（Go）接入（`eino-go`）：识别 `go.mod` 中的 `github.com/cloudwego/eino`，固定安装 `tencentcloud-agentobs-sdk-eino-go`，在 `main` 包生成托管初始化文件并全局注册采集 Handler，`go build` 校验失败自动回滚；支持关闭内容采集。
- 新增 `LICENSE.txt`（Apache-2.0）、`README.md` 与 `CHANGELOG.md`。

### Fixed

- Trace 验证兼容只在 `gen_ai.span.kind` 属性中携带 Span 类型的数据，Eino 等 SDK 的调用链结构可正确校验。

## [1.0.29]

### Changed

- OneSuite-Pilot 接入改为“Skill 校验、用户执行”：按发布方 manifest 动态读取版本并校验安装包 SHA-256，生成内置校验的一键安装脚本，由用户在自己的终端执行并输入密钥；Skill 不再执行安装器、不接触安装用密钥。
- 本机 Agent 改为读取安装包内 `agents.d` 规则自动探测；未指定时由用户选择接入的 Agent，DeepSeek Harness 改走原生插件。
- 依赖固定版本（langfuse 3.15.0、OpenTelemetry 1.45.2、@langfuse/* 6.1.1、tencentcloud-agentobs-sdk-* 等）；pip / npm / pnpm 子进程不再继承云凭证。
- `SKILL.md` 按触发条件、前置检查、执行步骤、示例、错误处理重构，接入细节移至 `references/integration-paths.md`。

### Added

- 安装后检查 `--verify-installation`：版本、配置权限、上报目标、Agent 启用状态、Hook 与服务状态。
- 支持 Grok Build。

### Fixed

- 修正 Hermes Agent 的 OneSuite ID（`hermes`）。
- 修复沙箱环境下服务状态误判。
- Windows 安装脚本不再修改 PowerShell 执行策略。
