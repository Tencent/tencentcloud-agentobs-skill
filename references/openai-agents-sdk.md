# OpenAI Agents SDK 接入

仅在接入方式为 `openai-agents` 时读取。该分支是 Python SDK 代码接入，不经过 OneSuite 或 DSH。

## 用户看到的流程

1. **检查项目**：识别项目 Python、虚拟环境、启动文件、`openai-agents` 和已有可观测初始化；只询问仍缺少的 Region 或项目路径。
2. **确认接入**：一次展示 CLS 资源、安装包、启动文件和代码改动。用户回复“确认接入”后才执行。
3. **完成配置**：创建或复用 `AccessType=Agent` 应用，安装适配 SDK，加入 `setup()`，再做本地检查。
4. **测试验证**：真实模型调用另行确认；用户完成测试后，从目标 Topic 回查新 Trace。

首轮说明使用：

```text
我会先检查当前项目和已有接入，补齐必要信息后请你确认一次接入方案。确认后，我会自动准备 Agent 可观测资源、安装 SDK 并配置项目，最后通过一次真实 Agent 请求验证 Trace 是否成功上报。
```

## 识别和输入

- 显式说“OpenAI Agents SDK”“OpenAI Agent SDK”时直接选择 `openai-agents`。
- 自动识别证据：Python 依赖 `openai-agents`，或源码存在 `from agents import ...`。
- 必需：项目路径（缺省为当前工作区）、Region。
- 可选：应用名称、LogsetName；缺省分别使用 `openai-agents-observability`、`cls-agent-observability`。
- 不要求用户提供 TopicID；资源脚本自动取得。
- OpenAI API Key 属于业务应用，不由本 Skill 读取或配置。

## 执行

只读检查：

```bash
python <Skill目录>/scripts/framework_sdk_integration.py inspect \
  --integration openai-agents --project-dir <项目路径>
```

先生成不依赖 TopicID 的本机预计划，并与 CLS 资源计划合并展示：

```bash
python <Skill目录>/scripts/framework_sdk_integration.py preplan \
  --integration openai-agents --project-dir <项目路径> \
  --content-mode truncate
```

用户确认接入后，先执行资源计划；取得 Endpoint 和 TopicID 后运行 `apply --yes`，不重复询问。脚本使用识别出的项目 Python执行：

```text
python -m pip install "tencentcloud-agentobs-sdk-openai-agent==0.0.3"
```

脚本在 Agent 创建和 `Runner` 调用之前加载托管初始化模块；已有直接 `setup()` 时不得重复插入，应先给出人工合并方案。托管初始化以 `replace_existing_processors=True` 调用 `setup()`，替换掉 OpenAI Agents 默认的 OpenAI 后端 processor，避免重复上报到 OpenAI 平台（否则进程内有 OpenAI 兼容 API Key 时会触发 401 噪音）。

## 凭证和内容采集

凭证统一从 `<Skill目录>/.credentials/credentials.env` 读取，再在目标进程内映射为 `CLS_API_KEY` 或 `CLS_SECRET_ID/CLS_SECRET_KEY`。Endpoint、TopicID、ServiceName 可写入托管初始化模块，但不得写入密钥。

内容采集默认沿用 SDK 的生产环境默认值：

```text
OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=truncate
```

- `truncate`：生产环境默认，单字段默认截断到 8192 字符。
- `full`：完整内容，适合本地调试。
- `off`：不记录对话和工具内容，适合强合规场景。

用户未提出时不询问，计划中只展示“截断采集（SDK 生产环境默认值，可修改）”。

## 完成标准

本地导入或初始化成功只表示配置完成。最终必须在目标 Topic 中找到晚于本次配置时间的真实 Trace，并验证：

- 存在根 `entry`；
- 调用链包含 `entry→agent→step→chat`，有工具调用时包含 `tool`；
- `service.name` 与目标应用一致；
- SearchLog 结果未截断，父 Span 均存在。
