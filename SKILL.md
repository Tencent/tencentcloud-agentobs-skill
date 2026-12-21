---
name: tencentcloud-agentobs-skill
description: 腾讯云 Agent 可观测 Skill 支持 Langfuse SDK、OpenAI Agents SDK、AgentScope SDK（Python、Java）、Spring AI Java SDK、LangChain / LangGraph SDK、Eino Go SDK、Python 探针（无侵入）、DeepSeek Harness，以及 CodeBuddy、WorkBuddy（含双端接入）、Claude Code、TClaude、Codex、TCodex、Cursor、Cursor CLI、Kiro CLI、OpenCode、MiMo Code、OpenClaw、Pi Coding Agent、Hermes Agent、Qoder、Qoder CN、Qoder for JetBrains、Qoder Work、Qoder Work CN、Qwen Code CLI、本机 AI Agent 自动探测接入，以及 TKE / Kubernetes 容器中 AI Agent 的接入。用户可完成环境与凭证检查、资源准备、跨平台接入和真实 Trace 验证，并进一步分析错误、性能、Token、用户和会话质量。
---

# 腾讯云 Agent 可观测 Skill

帮你完成 Agent 可观测的接入、验证和数据分析。你只需选择下面的一个场景。

## 一句话即可开始

### 场景一：接入并验证

```text
帮我检查当前 Agent 是否已接入腾讯云 Agent 可观测；如果没有，帮我完成接入并验证数据上报。
```

#### 接下来会发生什么

1. 先识别 Agent 类型（本机 AI Agent、Python / Java / Go 框架项目或 Langfuse），并检查是否已接入；已接入就直接验证或修复，不重复安装。
2. 未接入时，引导你配置 CLS API Key（默认推荐）或 SecretId/SecretKey 强鉴权凭证，确认资源计划后完成接入。
3. 你执行一次无敏感测试后，Skill 回查 CLS Trace；上报成功且调用链完整后报告接入成功。

#### 你需要做什么

你只需在无法识别时补充信息，按引导配置凭证，并确认必要的操作。

### 场景二：分析数据

```text
分析当前 Agent 最近一小时的错误、慢 Trace 和 Token 消耗。
```

#### 接下来会发生什么

1. 根据你的请求确认 Agent、时间范围和分析目标。
2. 只读查询并脱敏数据，不安装组件、修改配置或创建资源。
3. 输出错误、性能、Token、用户或会话分析，并附上查询范围和 Trace 证据。

#### 你需要做什么

你只需告诉 Skill 要分析哪个 Agent、时间范围和问题。

## 使用前提

OneSuite 在 macOS/Linux 使用 Shell 安装器，在 Windows 使用官方 PowerShell 安装器；DeepSeek Harness 专用插件路径支持 DSH CLI（`web`、`headless`、`harness`）以及 DSH Desktop（`desktop`）。所有接入路径支持 CLS API Key 与 SecretId/SecretKey 二选一鉴权（`--auth api-key` / `--auth secret`，默认推荐 API Key）。安装后需新开终端或重启目标 Agent，并执行测试会话。Langfuse 代码接入可使用标准 OTLP，但仍需按项目运行时完成验证。

OpenAI Agents SDK、AgentScope Python SDK 和 LangChain / LangGraph SDK 属于 Python 代码接入，支持 macOS、Linux 和 Windows。Skill 自动选择项目 Python 与虚拟环境；OpenAI 与 LangChain 内容采集均默认 `truncate`，用户明确提出时才改为 `full` 或 `off`。LangChain 的初始化必须早于创建 chain、graph 或 agent，且不覆盖已有可观测初始化。

Eino Go SDK 支持 macOS、Linux 的 Go 1.23+ 项目（`github.com/cloudwego/eino`）。Skill 通过 `NewHandler` + `callbacks.AppendGlobalHandlers` 全局注册 CLS Handler，生成 `agentobs_setup.go` 托管文件并在入口插入 `defer agentobsShutdown()`；`go build` 失败时自动回滚。凭证从环境变量 `CLS_API_KEY`、`TENCENTCLOUD_SECRET_ID/KEY` 或 Skill 凭证文件读取，不写入源码或 `go.mod`。

Python 探针（无侵入）支持 Linux、macOS 的 Python 3.10–3.14 项目，不修改代码：Skill 把固定版本的 `tencentcloud-agentobs-python-agent` 装入项目 Python（PyPI 或校验 SHA-256 后的离线安装包），再用 `agentobs-instrument` 启动原命令。默认采集对话内容，确认接入前必须展示采集范围。

TKE / Kubernetes 容器中的 AI Agent（如 OpenCode 服务端）通过 OneSuite-Pilot 接入：Skill 只生成安装脚本、entrypoint、Dockerfile、Deployment YAML 和 Secret 创建脚本，构建镜像和 `kubectl apply` 由用户执行；镜像与文件中只有占位凭证，真实 API Key 或 AK/SK 经 Kubernetes Secret 以环境变量注入。

Pi Coding Agent SDK / Extension（`pi-sdk`）支持 Node.js ≥ 22.19.0、Pi（`@earendil-works/pi-coding-agent`）≥ 1.3.0：支持通过 `pi install npm:tencentcloud-agentobs-sdk-pi` 安装为 Pi 扩展，或在自建 Pi 应用中通过 `createAgentObsExtension` 内嵌，直接上报 5 层 Span（`entry → agent → step → chat/tool`）到 CLS 或 OTLP/HTTP。默认采集对话与工具内容，确认接入前必须展示采集范围；请勿与 OneSuite-Pilot 同时启用以免重复上报。

AgentScope Java SDK 支持 Maven 或 Gradle 的 Java 17+ 项目。Skill 会在唯一识别到的 `ReActAgent.builder()` 上挂载 CLS middleware；已有 middleware 或已有 Java 可观测初始化时不自动覆盖，而是给出合并方案。

Spring AI Java SDK 支持 macOS、Linux 和 Windows 上的 JDK 17+、Spring AI 1.0.x / 2.0.x 项目。Skill 会在唯一识别到的 Spring Boot 应用中注册 CLS `ObservationHandler`；已有 `ClsObservability`、多个启动类或手工 Registry 时不重复插入，而是给出合并方案。该 SDK 会采集 prompt、completion 和工具参数，确认接入前必须展示采集范围。

## 交互原则

- 第一轮先做只读识别，只询问仍无法判断的一项信息。
- 先说明当前状态和唯一下一步，再给必要证据。
- 先检查已有接入，再创建资源或安装组件。
- 用用户语言询问目标，不要求用户选择内部枚举。
- 一次对话最多向用户提出一个当前阻塞问题；其他信息自动补全。
- 每轮最多一个主链接和一个备用链接；需要帮助时读取 `references/help-links.md`。
- 配置完成、服务运行、事件产生、Trace 到达和 Trace 可用是不同状态。
- 只有 CLS SearchLog 找到本次真实 Trace，并通过结构、身份和 Topic 校验，才报告"接入完成"。
- 只调用 Skill 包内置脚本；不得在 Skill 目录外创建或执行 `_query_*`、`_verify_*` 等临时 API/验证脚本，也不得现场重写 CLS 查询逻辑。
- Windows 若 Skill 目录或凭证不在当前 workspace，仍按绝对路径调用内置脚本；不得复制脚本到 Downloads 或其他临时目录。若宿主过滤非 workspace 文件，先提示用户打开 Skill 目录或允许脚本路径访问。

## 路由

先运行：

```bash
python <Skill目录>/scripts/intake.py --request '<用户原始请求>' --current-dir <当前工作区> [--skill-url <SkillHub地址>] [--path <用户路径>] [--integration <明确接入方式>] [--region <明确Region>]
```

| 状态 | 下一步 |
| --- | --- |
| `ready_for_analysis` | 直接只读查询，不安装、不创建资源 |
| `ready_for_existing_diagnosis` | 检查已有配置、Hook、服务和 Trace |
| `ready_for_preflight` | 仍先检查 Agent 类已有接入，不存在才新接入 |
| `needs_input` | 只询问 `next_question` |

`task_mode=analyze` 不得自动进入接入。用户说"检查，没有的话接上"时使用 `ensure`：先验证，确认没有接入后再准备新接入。

OneSuite Agent 路径（包括 CodeBuddy、WorkBuddy、Claude Code、Codex、Cursor、OpenCode、MiMo Code、OpenClaw、Pi Coding Agent、Hermes Agent、TClaude、TCodex、Kiro、Qoder、Qwen）先运行：

```bash
python <Skill目录>/scripts/inspect_existing_agent_integration.py --integration <识别出的Agent或agent> [--region <用户明确Region>]
```

- `verify_existing`：复用现有 Region/Topic，只读回查。
- `repair_existing`：只修失败层，不从头重装。
- `new_integration`：进入新接入。
- `choose_verify_or_migrate`：等待用户选择；确认迁移前不建资源、不改配置。

Region 优先级：用户明确指定 → 已安装 OneSuite Endpoint → 项目 instrumentation/DSH 配置 → 当前进程 Endpoint → `CLS_DEFAULT_REGION` → 询问用户。显式 Region 与现有运行配置冲突时，只问继续验证现有接入还是迁移；迁移后重新展示云端和本机计划并分别确认。

详细规则读取 `references/existing-integration.md` 和 `references/onesuite-pilot.md`。

用户明确说 OpenAI Agents SDK、AgentScope Python、AgentScope Java、Spring AI Java、LangChain / LangGraph 或 Eino 时，分别路由为 `openai-agents`、`agentscope`、`agentscope-java`、`springai-java`、`langchain` 或 `eino-go`，不进入 OneSuite、DSH 或通用 Langfuse 分支。未明确时，项目中 `openai-agents`/`from agents import ...`、Python `agentscope`、Java `io.agentscope`、Java `org.springframework.ai`、`langchain`/`langgraph` 或 Go `github.com/cloudwego/eino` 线索的识别优先于通用 AI 项目判断。Python 分支先运行 `scripts/framework_sdk_integration.py` 的 `inspect` 和 `preplan`；AgentScope Java 运行 `scripts/agentscope_java_integration.py`；Spring AI Java 运行 `scripts/springai_java_integration.py`；Eino Go 运行 `scripts/eino_go_integration.py` 的 `inspect` 和 `preplan`。用户提到探针、无侵入、不改代码或 `agentobs-instrument`，或项目直接使用 OpenAI SDK、Anthropic、LiteLLM、Google ADK、Claude Agent SDK、MCP 时，路由为 `python-agent`，运行 `scripts/python_agent_integration.py` 的 `inspect` 和 `plan`，详细规则读取 `references/python-agent.md`。详细规则只读取对应的 `references/openai-agents-sdk.md`、`references/agentscope-sdk.md`、`references/agentscope-java-sdk.md`、`references/springai-java-sdk.md`、`references/langchain-sdk.md` 或 `references/eino-go-sdk.md`。

用户明确说 Pi SDK、Pi 扩展、`tencentcloud-agentobs-sdk-pi` 或项目依赖 `@earendil-works/pi-coding-agent` 时，路由为 `pi-sdk`，运行 `scripts/pi_sdk_integration.py` 的 `inspect` 和 `plan`，详细规则读取 `references/pi-sdk.md`。

intake 返回 `deployment: "tke"`（用户提到 TKE、Kubernetes、K8s、集群、Pod 或容器中运行的 Agent）时，不运行本机 `inspect_existing_agent_integration.py` 和 `install_onesuite_pilot.py`，改为运行 `scripts/tke_onesuite_integration.py` 的 `plan`，详细规则读取 `references/tke-onesuite.md`。未指明容器中的 Agent 时只问是哪个 Agent，不按本机宿主环境推断。

## 面向用户的进度

内部 JSON 不直接贴给用户。运行 `scripts/render_progress.py`，或按以下结构表达：

```text
当前阶段：<阶段>
已完成：<检查结果>
当前状态：<用户能理解的状态>
你现在只需要：<一项动作；没有则写"你无需执行操作">
你完成后，我会：<下一步自动动作>
完成标准：<本阶段完成条件>
```

首屏不展示完整资源 ID、内部枚举、原始 JSON 或未来阶段命令。详细话术读取 `references/user-journey.md`。

## 执行流程

### 1. 凭证与环境

运行 `scripts/check_env.py`、`scripts/validate_credentials.py` 和 `scripts/check_sdk_capabilities.py`。只有 STS 有效且 SDK 兼容才继续云端操作。使用 `--auth api-key` 时，上报凭证由 SDK/探针初始化（`local-verify`）与真实 Trace 回读校验；`check_env` 另行输出 `CLOUD_API_CREDENTIALS`。API Key 只能上报数据：`CLOUD_API_CREDENTIALS: missing` 时直接使用 prompt 中的日志主题 ID、跳过建资源和 STS，Trace 回读需补 SecretId/SecretKey，否则改为本地上报检查并请用户在控制台查看调用链，不得宣称已回读成功。

凭证能否复用取决于**实际上传进程**是否已继承变量；OneSuite 后台服务与 DSH 进程都要单独验证。默认凭证文件为 `<Skill目录>/.credentials/credentials.env`；只在新文件不存在时兼容旧路径。Skill 不主动读取或执行 `~/.zshrc`，不读取项目 `.env`，也不要求用户在聊天中粘贴密钥。控制台生成的 AI 接入 prompt 携带 `CLS_API_KEY` 时，Skill 在用户确认接入后把它保存到 Skill 专属凭证文件（`<Skill目录>/.credentials/credentials.env`，权限 0600，已被 git 忽略，不进入项目仓库），之后各接入路径和长期运行的应用都从这里读取。保存时优先用 stdin：`printf '%s\n' '<API Key>' | python <Skill目录>/scripts/check_env.py --integration <接入方式> --region <Region> --auth api-key --api-key-stdin`，避免 Key 出现在进程参数里；`--api-key <Key>` 仍兼容但同机进程可见。intake 和所有脚本只回显脱敏指纹，不输出明文。详细引导读取 `references/credential-setup.md`。

### 2. CLS 资源

只有 `new_integration` 或确认迁移后，才运行 `scripts/ensure_agent_application.py`。第一次不加 `--yes`；用户确认资源计划后才查询、复用或创建。应用、Logset 和 Topic 必须精确匹配；同名歧义或地域数量上限时停止，不自动删除或复用无关资源。应用确认后，脚本用 AK/SK 为该应用复用或创建 CLS API Key（`DescribeApiKeys`→有则 `DescribeApiKey` 取明文复用，无则 `CreateApiKey`）并存入 Skill 专属凭证文件，只输出脱敏指纹。读取 `references/application-provisioning.md`。

### 3. 本机接入

- **Langfuse/代码项目**：读取 `references/field-contract.md` 和对应语言模板，先运行 `scripts/langfuse_integration.py` 计划模式，确认后修改；不覆盖已有 instrumentation。
- **OpenAI Agents SDK**：读取 `references/openai-agents-sdk.md`，先运行 `inspect`、`preplan` 和不带 `--yes` 的资源计划，再将资源、依赖和代码改动合并展示。用户回复"确认接入"后依次执行资源计划与 `apply --yes`，中间不重复确认。已有初始化时停止自动插入并给出合并方案；初始化必须早于 Agent 创建，且不覆盖现有 Trace Provider。API Key 或 AK/SK 从 Skill 凭证文件读取并仅在内存中映射为 `CLS_API_KEY` 或 `CLS_SECRET_ID/CLS_SECRET_KEY`。内容采集默认 `truncate`，仅在用户明确提出时改为 `full` 或 `off`。
- **AgentScope Python SDK**：读取 `references/agentscope-sdk.md`，流程同 OpenAI Agents SDK；API Key 或 AK/SK 从 Skill 凭证文件读取并仅在内存中映射为 `CLS_API_KEY` 或 `CLS_SECRET_ID/CLS_SECRET_KEY`。
- **AgentScope Java SDK**：读取 `references/agentscope-java-sdk.md`，先运行 Java 项目检查、`preplan` 和不带 `--yes` 的资源计划，再将资源、Maven/Gradle 依赖、辅助类和 middleware 挂载改动合并展示。用户回复"确认接入"后依次执行资源计划与 `apply --yes`，中间不重复确认。仅在 JDK 17+、唯一构建文件和唯一 `ReActAgent.builder()` 条件满足时自动修改；已有 `.middlewares(...)`、`ClsObservability` 或其他 Java 可观测初始化时停止自动插入并给出合并方案。API Key 或 AK/SK 由辅助类在运行时从 Skill 凭证文件读取，绝不写入 Java 源码或构建文件。
- **Spring AI Java SDK**：读取 `references/springai-java-sdk.md`，先运行 Java 项目检查、`preplan` 和不带 `--yes` 的资源计划，再将资源、Maven/Gradle 依赖、Spring 配置类和内容采集范围合并展示。用户回复"确认接入"后依次执行资源计划与 `apply --yes`，中间不重复确认。仅在 JDK 17+、唯一构建文件和唯一 Spring Boot 启动类条件满足时自动修改；已有 `ClsObservability`、多个启动类或手工 `ObservationRegistry` 接入时停止自动插入并给出合并方案。配置类必须注册到 Spring AI 实际使用的同一个 `ObservationRegistry`。API Key 或 AK/SK 在运行时从 Skill 凭证文件读取，绝不写入 Java 源码或构建文件。
- **LangChain / LangGraph SDK**：读取 `references/langchain-sdk.md`，先运行 `inspect`、`preplan` 和不带 `--yes` 的资源计划，再将资源、依赖和代码改动合并展示。用户回复"确认接入"后依次执行资源计划与 `apply --yes`，中间不重复确认。Skill 在首个 chain、graph 或 agent 创建前加载 `setup()`；已有 SDK 初始化或既有 TracerProvider 时停止自动插入并给出合并方案，绝不覆盖现有 Provider。API Key 或 AK/SK 从 Skill 凭证文件读取并仅在内存中映射为 `CLS_API_KEY` 或 `CLS_SECRET_ID/CLS_SECRET_KEY`。内容采集默认 `truncate`，仅在用户明确提出时改为 `full` 或 `off`。
- **Eino Go SDK**：读取 `references/eino-go-sdk.md`，先运行 `inspect` 和 `preplan`，再展示资源、`go get` 依赖与代码改动（`agentobs_setup.go`、入口 `defer agentobsShutdown()`）。用户回复"确认接入"后依次执行资源计划与 `apply --yes`，中间不重复确认。已有全局 callback Handler 或可观测初始化时停止自动插入并给出合并方案。`go build` 失败时自动回滚本次改动。API Key 或 AK/SK 从环境变量 `CLS_API_KEY`、`TENCENTCLOUD_SECRET_ID/KEY` 或 Skill 凭证文件读取，不写入源码或 `go.mod`。
- **Python 探针（无侵入）**：读取 `references/python-agent.md`，先运行 `inspect` 和 `plan`（列出依赖升降级），再将资源、探针安装、启动方式（`agentobs-instrument <原命令>`）、鉴权方式（`--auth secret` 用 AK/SK，`--auth api-key` 用已保存到 Skill 凭证文件的 prompt API Key 或 `CLS_API_KEY`）、接入网络（公网/内网）和内容采集范围合并展示。用户回复"确认接入"后依次执行资源计划与 `apply --yes`，中间不重复确认。不修改项目代码，不执行离线包内的 `install.sh`；凭证只在 `local-verify/run` 时于内存中映射为 `CLS_SECRET_ID/CLS_SECRET_KEY` 或 `CLS_API_KEY`。
- **Pi Coding Agent SDK / Extension（`pi-sdk`）**：读取 `references/pi-sdk.md`，先运行 `inspect` 和 `plan`，合并展示资源、扩展/依赖安装命令、冲突扩展提示和内容采集范围（默认开启）。用户回复"确认接入"后依次执行资源计划与 `apply --yes`，安装子进程不继承云凭证；API Key 或 AK/SK 只在 `run` 时于内存中映射为 `CLS_API_KEY` 或 `CLS_SECRET_ID/CLS_SECRET_KEY`。
- **OneSuite Agent**：读取 `references/onesuite-pilot.md`，只在新接入、确认迁移或确认修复后运行 `scripts/install_onesuite_pilot.py`；用户点名某个 Agent 时只选择该 Agent，未点名时才让 OneSuite 自动探测，并先展示安装、Hook/插件、服务和权限影响。Windows 只生成官方 PowerShell 命令，并先检查 PowerShell 是否可执行。
- **TKE / Kubernetes 容器中的 Agent**：读取 `references/tke-onesuite.md`，先准备资源，再运行 `plan` 并展示 OneSuite 版本、接入方式（运行期/镜像）、鉴权、生成文件和 `risks`。用户回复"确认接入"后运行 `render --yes` 生成文件；用户构建镜像、创建 Secret 并 `kubectl apply` 后，运行 `verify` 在 Pod 内自检，再请用户发起测试对话并回查 Trace。Skill 不向集群写入资源。
- **DeepSeek Harness**：读取 `references/deepseek-harness.md`，先运行 `scripts/detect-dsh.sh`；若用户使用 DSH Desktop，先要求打开桌面应用并启动 Harness，再仅对检测到的 `desktop` profile 生成计划。内容采集默认开启，但安装计划必须展示采集范围并允许用户关闭。插件安装、重启和真实测试分别确认；桌面版只能由用户退出并重新打开应用，Skill 不会终止或拉起 Electron 进程。

### 4. 真实 Trace 验证

本地配置完成后只能报告："安装/配置已完成，真实 Trace 尚未验证。"

用户完成无敏感测试并回复"测试完成，请验证"后：Langfuse 运行 `scripts/verify_langfuse_trace.py`，Agent、DSH、框架 SDK（含 Eino Go）和 Python 探针运行 `scripts/verify_agent_traces.py`。必须确认 Trace 到达目标 Topic、根 Span 和父子关系完整、Agent/Service 正确、结果未截断，且 Trace 晚于本次安装或配置。OpenAI Agents、AgentScope Java 与 Spring AI Java 验证 `entry→agent→step→chat/tool`，AgentScope Python 与 Eino Go 验证 `agent→step(react round_N)→chat/tool`，LangChain / LangGraph 验证 `entry→agent→step→chain→chat/tool`；Python 探针有 agent 层时验证 `entry→agent→step→…→chat/tool`，只直接调用模型 SDK 时验证 `chat`；Eino Go 还要验证 `gen_ai.agent.type=eino`；Spring AI 还应验证 `gen_ai.agent.type=spring-ai` 及模型、Token 等关键字段，DSH 还要验证重启门禁、`gen_ai.agent.type` 和基础 Span 结构。

不能用服务运行、本地产生 TraceID 或 HTTP 成功代替 CLS SearchLog 回查。

### 5. 只读分析

读取 `references/field-contract.md`、`references/analysis-playbooks.md` 和 `references/query-library.md`，用 `scripts/cls_search.py` 先识别字段方言再分析。默认隐藏 Prompt、Completion 和工具输入输出；用户明确要求并确认风险后才用 `--include-sensitive-content`。结论附时间范围、查询口径和 TraceID 证据。

## 错误处理

- 凭证缺失或 STS 失败：按 `references/credential-setup.md` 引导；权限不足时展示 API、错误码和 RequestId，并给 `references/help-links.md` 中的权限链接。
- 已有接入不完整：只修复失败层，不重装、不新建资源。
- 已有初始化、多个启动类或手工 Registry：停止自动插入，给出合并方案。
- Trace 未到达：区分配置、服务、事件、Trace 到达和可用五种状态；OneSuite 后台服务凭证缺失时只引导用户修复服务凭证。
- 同名资源歧义或地域上限：停止，不自动删除或复用无关资源。

## 交互与确认边界

- 只读诊断、SDK 本地检查和脱敏查询可直接执行。用户选择"验证现有接入"不授权迁移、重装或创建资源。
- 框架 SDK 可将已完整展示的资源、依赖和代码修改合并为一次"确认接入"。修改额外权限、运行 Java/Go 构建、重启 Agent/DSH、运行真实模型测试、查看未脱敏内容仍分别确认。
- Skill 不执行 OneSuite 安装器、不接触安装用密钥、不运行下载来的代码；安装脚本内置 SHA-256 校验。其他依赖只装固定版本，包管理器子进程不继承云凭证。

## 示例

```text
帮我检查当前 Agent 是否已接入腾讯云 Agent 可观测；如果没有，帮我完成接入并验证数据上报。
```

```text
分析当前 Agent 最近一小时的错误、慢 Trace 和 Token 消耗。
```

最终结果先给结论再给证据：

```text
接入结果：<已验证 | 部分验证 | 未验证>
接入对象：<对象>    Region：<实际运行Region>
当前状态：<配置、Hook、服务、事件、CLS Trace>
已完成：<真实完成项>
待完成：<唯一下一步；无则写"无">
查看控制台：https://console.cloud.tencent.com/cls/agent/observe
```

