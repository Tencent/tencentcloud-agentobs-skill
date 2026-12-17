# 各接入方式的执行细节

SKILL.md 路由到具体接入方式后读取本文件对应小节。所有方式都先运行 `inspect`/`preplan` 或计划模式，再按确认边界执行。

## 平台与运行时

- **OneSuite Agent**：Skill 生成带 SHA-256 校验的一键安装脚本（macOS/Linux 为 bash，Windows 为 PowerShell，不修改执行策略），用户在自己的终端执行并输入密钥。版本和哈希每次从 manifest 动态读取。详见 `references/onesuite-pilot.md`。
- **TKE / Kubernetes 容器中的 Agent**：通过 OneSuite-Pilot 接入，支持运行期接入和镜像接入；Skill 只生成文件，构建、部署由用户执行。详见 `references/tke-onesuite.md`。
- **DeepSeek Harness**：专用插件路径支持 DSH CLI（`web`、`headless`、`harness`）和 DSH Desktop（`desktop`）。
- **Python 代码接入**（OpenAI Agents SDK、AgentScope Python、LangChain / LangGraph）：支持 macOS、Linux、Windows。Skill 自动选择项目 Python 与虚拟环境；OpenAI 与 LangChain 内容采集默认 `truncate`，用户明确提出时才改为 `full` 或 `off`。LangChain 初始化必须早于创建 chain、graph 或 agent，且不覆盖已有可观测初始化。
- **AgentScope Java SDK**：Maven 或 Gradle 的 Java 17+ 项目。在唯一识别到的 `ReActAgent.builder()` 上挂载 CLS middleware；已有 middleware 或 Java 可观测初始化时不自动覆盖，给出合并方案。
- **Spring AI Java SDK**：JDK 17+、Spring AI 1.0.x / 2.0.x。在唯一识别到的 Spring Boot 应用中注册 CLS `ObservationHandler`；已有 `ClsObservability`、多个启动类或手工 Registry 时给出合并方案。该 SDK 会采集 prompt、completion 和工具参数，确认前必须展示采集范围。
- **Eino Go SDK**：Go 1.23+、CloudWeGo Eino v0.9.x。在唯一 `main` 包中新增托管文件，全局注册 AgentObs 回调 Handler，并在 `main` 开头延迟 Shutdown；已手工接入时给出合并方案。默认采集消息与工具内容，确认前必须展示采集范围。
- **Python 探针（无侵入）**：Linux、macOS 的 Python 3.10–3.14。不改代码，探针装入项目 Python 后用 `agentobs-instrument` 启动原命令；默认采集对话内容，确认前必须展示采集范围。
- **Langfuse 代码接入**：使用标准 OTLP，仍需按项目运行时完成验证。

所有路径支持 CLS API Key 与 SecretId/SecretKey 二选一鉴权（`--auth api-key` / `--auth secret`，默认推荐 API Key），并可直接解析控制台 AI 接入 prompt 中的 API Key。安装后需新开终端或重启目标 Agent，再执行测试会话。

## 依赖版本

Skill 只安装固定版本，版本定义在脚本中并与下列文档一致：

| 接入方式 | 依赖 | 定义位置 |
| --- | --- | --- |
| Langfuse Python | `langfuse==3.15.0`、`opentelemetry-sdk==1.45.2`、`opentelemetry-exporter-otlp==1.45.2` | `scripts/langfuse_integration.py` |
| Langfuse Node | `@langfuse/*@6.1.1`、`@opentelemetry/sdk-node@0.223.2`、`@opentelemetry/exporter-trace-otlp-proto@0.223.2` | `scripts/langfuse_integration.py` |
| OpenAI Agents / AgentScope / LangChain | `tencentcloud-agentobs-sdk-*`（`0.0.3` / `0.1.6` / `0.0.4`） | `scripts/framework_sdk_integration.py` |
| AgentScope Java / Spring AI Java | Maven 坐标固定版本 | 对应 `*_java_integration.py` |
| Python 探针 | `tencentcloud-agentobs-python-agent==0.1.0b5`（PyPI），或校验 SHA-256 后的 latest 离线包 | `scripts/python_agent_integration.py` |
| Pi Coding Agent SDK / Extension | `tencentcloud-agentobs-sdk-pi@0.1.2`（`pi install` 扩展或 `npm install` 内嵌） | `scripts/pi_sdk_integration.py` |
| Eino Go | `tencentcloud-agentobs-sdk-eino-go@v0.1.1` | `scripts/eino_go_integration.py` |

包管理器子进程使用去除云凭证和 Langfuse 密钥后的环境变量运行，第三方安装脚本无法读取 API Key 或 AK/SK。

## 本机接入步骤

- **Langfuse / 代码项目**：读取 `references/field-contract.md` 和对应语言模板，先运行 `scripts/langfuse_integration.py` 计划模式，确认后修改；不覆盖已有 instrumentation。
- **OpenAI Agents SDK**：读取 `references/openai-agents-sdk.md`。运行 `inspect`、`preplan` 和不带 `--yes` 的资源计划，合并展示资源、依赖和代码改动。用户回复“确认接入”后依次执行资源计划与 `apply --yes`。已有初始化时停止自动插入；初始化必须早于 Agent 创建，不覆盖现有 Trace Provider。API Key 或 AK/SK 从 Skill 凭证文件读取，仅在内存中映射为 `CLS_API_KEY` 或 `CLS_SECRET_ID/CLS_SECRET_KEY`。
- **AgentScope Python SDK**：读取 `references/agentscope-sdk.md`，流程与 OpenAI Agents SDK 相同。
- **AgentScope Java SDK**：读取 `references/agentscope-java-sdk.md`。运行 Java 项目检查、`preplan` 和资源计划，合并展示资源、Maven/Gradle 依赖、辅助类和 middleware 挂载。仅在 JDK 17+、唯一构建文件和唯一 `ReActAgent.builder()` 时自动修改。API Key 或 AK/SK 由辅助类运行时从 Skill 凭证文件读取，绝不写入源码或构建文件。
- **Eino Go SDK**：读取 `references/eino-go-sdk.md`。合并展示资源、SDK 依赖、`agentobs_setup.go`、`main` 改动和内容采集范围；确认后 `apply --yes` 写入并用 `go build` 校验，失败自动回滚。API Key 或 AK/SK 运行时读取，绝不写入源码或 `go.mod`。
- **Spring AI Java SDK**：读取 `references/springai-java-sdk.md`。合并展示资源、依赖、Spring 配置类和内容采集范围。仅在 JDK 17+、唯一构建文件和唯一 Spring Boot 启动类时自动修改；配置类必须注册到 Spring AI 实际使用的同一个 `ObservationRegistry`。API Key 或 AK/SK 运行时读取，绝不写入源码或构建文件。
- **LangChain / LangGraph SDK**：读取 `references/langchain-sdk.md`。在首个 chain、graph 或 agent 创建前加载 `setup()`；已有 SDK 初始化或既有 TracerProvider 时停止自动插入，绝不覆盖现有 Provider。
- **Python 探针（无侵入）**：读取 `references/python-agent.md`。`inspect`、`plan` 后合并展示资源、探针安装、依赖升降级、启动方式和内容采集范围；确认后 `apply --yes` 安装，`local-verify` 检查初始化，再经用户确认用 `run` 启动并测试。
- **Pi Coding Agent SDK / Extension**：读取 `references/pi-sdk.md`。`inspect`、`plan` 后合并展示资源、扩展/依赖安装命令、冲突扩展提示与内容采集范围；确认后 `apply --yes` 安装，可先 `console` 导出 `local-verify`，再通过 `run` 上报 CLS 并用 `verify_agent_traces.py --integration pi-sdk` 回查。
- **OneSuite Agent**：读取 `references/onesuite-pilot.md`。只在新接入、确认迁移或确认修复后运行 `scripts/install_onesuite_pilot.py`。用户点名 Agent 时只装该 Agent；未点名时按已校验安装包里的 `agents.d` 规则列出本机 Agent，让用户多选（DSH 隐藏，走插件）。计划展示版本、校验状态、本机变更和风险；用户确认后生成脚本，用户执行后回复“已安装”，再运行 `--verify-installation` 和 Trace 回查。
- **TKE / Kubernetes 容器中的 Agent**：读取 `references/tke-onesuite.md`。`plan` 后展示版本、接入方式、鉴权、生成文件与风险；确认后 `render --yes` 生成文件，用户部署后运行 `verify` 并回查 Trace。
- **DeepSeek Harness**：读取 `references/deepseek-harness.md`，先运行 `scripts/detect-dsh.sh`。DSH Desktop 需先打开桌面应用并启动 Harness，只对检测到的 `desktop` profile 生成计划。内容采集默认开启，计划必须展示采集范围并允许关闭。插件安装、重启和真实测试分别确认；桌面版只能由用户退出并重新打开应用。

## Trace 结构校验

本地配置完成后只能报告："安装/配置已完成，真实 Trace 尚未验证。"用户完成无敏感测试并回复"测试完成，请验证"后：Langfuse 运行 `scripts/verify_langfuse_trace.py`，Agent、DSH 和框架 SDK（含 Eino Go）运行 `scripts/verify_agent_traces.py`。必须确认 Trace 到达目标 Topic、根 Span 和父子关系完整、Agent/Service 正确、结果未截断，且 Trace 晚于本次安装或配置。


- OpenAI Agents、AgentScope Java、Spring AI Java：`entry→agent→step→chat/tool`
- AgentScope Python：`agent→step→chat/tool`
- LangChain / LangGraph：`entry→agent→step→chain→chat/tool`
- Eino Go：`agent→step→chat/tool`（使用 `StartTrace` 时上层有 `entry`），并验证 `gen_ai.agent.type=eino`
- Pi SDK：`entry→agent→step→chat/tool`
- Python 探针：有 agent 层时 `entry→agent→step→…→chat/tool`（step 下可有 chain 中间层）；只直接调用模型 SDK 时只有 `chat`
- Spring AI 另验证 `gen_ai.agent.type=spring-ai` 及模型、Token 等关键字段。
- DSH 另验证重启门禁、`gen_ai.agent.type` 和基础 Span 结构。
