# LangChain / LangGraph SDK 接入

仅在接入方式为 `langchain` 时读取。该分支是 Python 代码接入，不经过 Langfuse、OneSuite 或 DSH；适用于 LangChain、LangGraph 和基于它们的 Deep Agents。

## 用户看到的流程

1. **检查项目**：识别项目 Python、虚拟环境、启动文件、LangChain / LangGraph 依赖和已有可观测初始化。
2. **确认接入**：一次展示 CLS 资源、安装包、启动文件和代码改动；用户回复“确认接入”后才执行。
3. **完成配置**：创建或复用应用、安装 SDK，并在首个 chain、graph 或 agent 创建前启用 `setup()`。
4. **测试验证**：真实模型调用另行确认；用户完成测试后，从目标 Topic 回查新的完整 Trace。

首轮说明使用：

```text
我会先检查当前 LangChain / LangGraph 项目和已有接入，补齐必要信息后请你确认一次接入方案。确认后，我会自动准备 Agent 可观测资源、安装 SDK 并配置项目，最后通过一次真实 Agent 请求验证 Trace 是否成功上报。
```

## 识别和输入

- 显式说“LangChain”“LangGraph”或“LangChain SDK 接入”时直接选择 `langchain`。
- 自动识别证据：项目依赖或源码导入 `langchain`、`langchain_core`、`langgraph`。
- 必需：项目路径（缺省为当前工作区）、Region。
- 可选：应用名称、LogsetName；缺省分别使用 `langchain-observability`、`cls-agent-observability`。
- 不要求用户提供 TopicID；资源脚本自动取得。
- 模型供应商 API Key 属于业务应用，不由本 Skill 读取或配置。

## 执行

先运行只读检查与本机预计划：

```bash
python <Skill目录>/scripts/framework_sdk_integration.py inspect \
  --integration langchain --project-dir <项目路径>

python <Skill目录>/scripts/framework_sdk_integration.py preplan \
  --integration langchain --project-dir <项目路径> \
  --content-mode truncate
```

与不带 `--yes` 的 CLS 资源计划合并展示。用户回复“确认接入”后，先执行资源计划，取得 Endpoint 和 TopicID，再运行 `apply --yes`；中间不重复确认。

安装包：

```text
tencentcloud-agentobs-sdk-langchain
```

Skill 创建一个不含密钥的托管初始化模块：从 Skill 凭证文件读取 API Key 或 AK/SK，仅在目标进程内映射为 `CLS_API_KEY` 或 `CLS_SECRET_ID/CLS_SECRET_KEY`，然后设置 Endpoint、Topic 和 ServiceName 并调用 `setup()`。初始化模块必须先于第一个 `ChatOpenAI`、chain、`create_react_agent()` 或其他 graph/agent 创建被导入。

若检测到已有 `tencentcloud_agentobs_sdk_langchain` 的 `setup()`，或已有手工 TracerProvider / exporter 初始化，停止自动插入并给出合并方案；不得覆盖、替换或关闭已有 Provider。

## 内容与本地文件

SDK 原生默认 `full`，本 Skill 为生产安全默认设置：

```text
OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=truncate
```

- `truncate`：默认；记录内容并标记超长字段截断。
- `full`：仅用户明确要求时使用，适合本地调试。
- `off`：仅保留 Token、耗时和状态，适合强合规场景。

SDK 会在应用工作目录产生轮转日志 `cls_sdk.log`；这是运行日志，不是凭证文件。`local_dump` 默认关闭，Skill 不会主动开启，因为它会将 Span 内容写为本地 JSONL。

## 完成标准

本地导入或初始化成功只表示配置完成。最终必须在目标 Topic 中找到晚于本次配置时间的真实 Trace，并验证：

- 存在 `entry→agent→step→chain→chat`；有工具调用时包含 `tool`；
- `service.name` 与目标应用一致；
- SearchLog 结果未截断，所有父 Span 都存在；
- 若用户使用 `LangGraph create_react_agent()`，至少有一个 `react round` step 与其下的模型 chat Span。
