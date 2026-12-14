# AgentScope SDK 接入

仅在接入方式为 `agentscope` 时读取。该分支支持 AgentScope Python v1/v2，是 Python SDK 代码接入，不经过 OneSuite 或 DSH。Java 项目读取 `references/agentscope-java-sdk.md`。

## 用户看到的流程

1. **检查项目**：识别项目 Python、AgentScope 版本、启动文件及已有 `init()`。
2. **确认接入**：一次展示 CLS 资源、安装包和代码修改；用户回复“确认接入”后才执行。
3. **完成配置**：创建或复用应用、安装适配 SDK、在 Agent 创建前初始化并完成本地检查。
4. **测试验证**：合成上报只作为预检；真实 Agent 请求另行确认，完成后回查 CLS Trace。

首轮说明使用：

```text
我会先检查当前项目和已有接入，补齐必要信息后请你确认一次接入方案。确认后，我会自动准备 Agent 可观测资源、安装 SDK 并配置项目，最后通过一次真实 Agent 请求验证 Trace 是否成功上报。
```

## 识别和输入

- 显式说“AgentScope SDK”“AgentScope 接入”时直接选择 `agentscope`。
- 自动识别证据：Python 依赖或源码导入 `agentscope`。
- 必需：项目路径（缺省为当前工作区）、Region。
- 可选：应用名称、LogsetName；缺省分别使用 `agentscope-observability`、`cls-agent-observability`。
- v1/v2 由已安装依赖和项目代码自动识别，不让用户选择内部实现。

## 执行

先运行：

```bash
python <Skill目录>/scripts/framework_sdk_integration.py inspect \
  --integration agentscope --project-dir <项目路径>
```

先运行 `preplan`，与不带 `--yes` 的 CLS 资源计划合并展示：

```bash
python <Skill目录>/scripts/framework_sdk_integration.py preplan \
  --integration agentscope --project-dir <项目路径>
```

用户回复“确认接入”后，先执行资源计划，取得 Endpoint 和 TopicID，再运行 `apply --yes`；中间不重复确认。

安装包：

```text
tencentcloud-agentobs-sdk-agentscope
```

托管初始化模块调用 `init()`，必须在创建 AgentScope Agent 之前加载。已有 `init()` 时停止自动插入并给出合并方案。保持 `suppress_native_tracing=False`，复用已有 TracerProvider，不关闭用户已有 Langfuse、Phoenix、ARMS 或 AgentScope tracing。

## 凭证和验证

API Key 或 AK/SK 从 `<Skill目录>/.credentials/credentials.env` 读取，并仅在目标进程内映射为 `CLS_API_KEY` 或 `CLS_SECRET_ID/CLS_SECRET_KEY`。不运行会把密钥写到其他目录的交互式配置命令，也不读取项目 `.env`。

可以在用户确认后通过 Skill 脚本运行，确保使用同一项目 Python 和 Skill 凭证映射：

```bash
python <Skill目录>/scripts/framework_sdk_integration.py synthetic-verify \
  --integration agentscope --project-dir <项目路径> \
  --endpoint <CLS Endpoint> --topic-id <Trace TopicID> \
  --service-name <应用名称> --yes
```

它只能证明配置、SDK、网络和合成 Span 上传链路，结果必须报告为“合成检查通过，真实 Trace 尚未验证”。

最终必须回查晚于本次配置时间的真实 Trace，并验证：

- 至少包含 `agent→step→chat`；有工具调用时包含 `tool`；
- 父子关系完整；
- `service.name` 与目标应用一致；
- 结果未截断且来自目标 Topic。
