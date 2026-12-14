# Eino Go SDK 接入

仅在接入方式为 `eino-go` 时读取。该分支面向 CloudWeGo Eino（Go），使用腾讯云 AgentObs SDK `tencentcloud-agentobs-sdk-eino-go` 的回调 Handler，通过 OTLP/HTTP 上报 CLS；不经过 OneSuite、DSH 或 Python/Java SDK。官方文档：[接入 Eino 数据](https://cloud.tencent.com/document/product/614/140838)。

## 用户看到的流程

1. **检查项目**：识别 `go.mod`、Go 版本、Eino 版本、`main` 入口和已有 AgentObs 初始化。
2. **确认接入**：一次展示 CLS 资源、SDK 依赖、将新增的 `agentobs_setup.go`、`func main()` 的改动和内容采集范围。用户回复“确认接入”后才执行。
3. **完成配置**：添加 SDK、全局注册 Handler、在 `main` 开头延迟调用 Shutdown，并用 `go build` 校验；构建失败自动回滚。
4. **测试验证**：用户执行一次无敏感 Agent 请求后，Skill 从目标 Topic 回查真实 Trace。

首轮说明使用：

```text
我会先检查当前 Eino 项目和已有接入，补齐必要信息后请你确认一次接入方案。确认后，我会自动准备 Agent 可观测资源、添加 Eino SDK 并全局注册采集 Handler；构建通过后，再通过一次真实 Agent 请求验证 Trace 是否成功上报。
```

## 前提与识别

- 显式说“Eino”“CloudWeGo Eino”“Eino Go”时直接选择 `eino-go`。
- 自动识别证据：`go.mod` 或 Go 源码中出现 `github.com/cloudwego/eino`。
- 需要 Go 1.23+、`github.com/cloudwego/eino` v0.9.x（低于 v0.9.14 时会被 Go 最小版本选择提升到 v0.9.14，计划中会提示），以及唯一的 `package main` 入口；多个入口时用 `--entry-file` 指定。
- 可选：应用名称、LogsetName；缺省分别使用 `eino-go-observability`、`cls-agent-observability`。
- 模型供应商凭证属于业务应用，不由本 Skill 读取或配置。

## 执行

先运行只读检查与本机预计划：

```bash
python <Skill目录>/scripts/eino_go_integration.py inspect --project-dir <项目路径>
python <Skill目录>/scripts/eino_go_integration.py preplan --project-dir <项目路径> [--entry-file <main 文件>]
```

与不带 `--yes` 的 CLS 资源计划合并展示。用户回复“确认接入”后，先执行资源计划，取得 Endpoint 和 TopicID，再运行：

```bash
python <Skill目录>/scripts/eino_go_integration.py apply \
  --project-dir <项目路径> [--entry-file <main 文件>] \
  --endpoint <CLS Endpoint> --topic-id <Trace TopicID> \
  --service-name <应用名称> [--disable-content-capture] --yes
```

固定安装的 SDK 版本：

```text
github.com/TencentCloud/tencentcloud-agentobs-sdk-eino-go@v0.0.0-20261106122131-f06c2df11343
```

Skill 在 `main` 包目录创建托管文件 `agentobs_setup.go`：

- `init()` 中调用 `agentobs.NewHandler`（只写 Endpoint、TopicID、ServiceName 等非密钥参数），再用 `callbacks.AppendGlobalHandlers` 全局注册，ADK Agent、Graph / Chain / Workflow 无需改调用点；
- 密钥优先读进程环境变量 `CLS_API_KEY`（API Key）或 `TENCENTCLOUD_SECRET_ID/KEY`（AK/SK），未设置时运行时读取 `<Skill目录>/.credentials/credentials.env`（权限需为 0600）；密钥不会写入源码、`go.mod` 或日志；
- 初始化失败只打日志、不影响业务启动。

并在 `func main()` 首行加入 `defer agentobsShutdown()`，退出前刷新待上报数据。`os.Exit`、`log.Fatal` 不执行 defer，计划中会提示在这些路径前显式调用 `agentobsShutdown()`。

已手工引入 AgentObs Eino SDK、或 `agentobs_setup.go` 已存在且不归 Skill 管理时，停止自动修改并输出合并方案，避免重复注册。`go get` 和 `go build` 在去除云凭证的环境中运行。

## 内容采集

默认开启：采集消息、工具参数/结果和检索文档，单值上限 256 KiB。确认计划必须展示采集范围；用户要求时加 `--disable-content-capture`，只保留 Token、耗时和 ID。需要按会话/用户聚合时，可在业务代码中按官方文档使用 `StartTrace` / `EndTrace` 及 `WithSessionID`、`WithUserID`，本 Skill 不自动修改调用点。

## 完成标准

`go build` 成功仅代表配置完成。最终必须在目标 Topic 中找到晚于本次配置时间的真实 Trace，并验证：

- 存在 `agent→step→chat`；有工具调用时包含 `tool`；使用 `StartTrace` 时上层还有 `entry`；
- `gen_ai.agent.type=eino`，`service.name` 与目标应用一致；
- SearchLog 结果未截断，所有父 Span 都存在。

```bash
python <Skill目录>/scripts/verify_agent_traces.py --integration eino-go \
  --topic <TopicID> --region <Region> --expected-agent eino-go \
  --agent-trace eino-go=<traceID> --expected-service <应用名称> --not-before-ms <配置时间毫秒>
```
