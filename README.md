# 腾讯云 Agent 可观测 Skill

`tencentcloud-agentobs-skill` 是一个 Agent Skill，帮助开发者把 AI Agent 的运行数据接入[腾讯云 Agent 可观测](https://console.cloud.tencent.com/cls/agent/observe)，并基于真实 Trace 分析错误、性能、Token 消耗与会话质量。

Skill 由 `SKILL.md`、参考文档（`references/`）和 Python / Shell 辅助脚本（`scripts/`）组成，可在支持 Agent Skill 的客户端（如 WorkBuddy、CodeBuddy、Claude Code、Codex 等）中使用。

## 支持的接入方式

| 类型 | 接入方式 |
| --- | --- |
| 代码 SDK | Langfuse SDK、OpenAI Agents SDK、AgentScope（Python / Java）、Spring AI Java、LangChain / LangGraph、CloudWeGo Eino（Go） |
| Python 探针 | 不改代码：`agentobs-instrument` 启动，覆盖 OpenAI / Anthropic / LiteLLM / Google ADK / Claude Agent SDK / MCP 及主流 Agent 框架 |
| Pi SDK / 扩展 | `tencentcloud-agentobs-sdk-pi`，支持 `pi install` 原生扩展安装与 `createAgentObsExtension` SDK 内嵌，直传 CLS 或 OTLP/HTTP |
| 本机 AI Agent | CodeBuddy、WorkBuddy、Claude Code、Codex、Cursor、OpenCode、Qoder、Qwen Code 等，通过 OneSuite-Pilot 采集；未指定时自动探测本机 Agent 供选择 |
| TKE / Kubernetes 中的 AI Agent | 容器中的 OpenCode 等 Agent 通过 OneSuite-Pilot 采集，支持运行期接入与镜像接入；Skill 生成镜像、Deployment 和 Secret 文件，凭证经 Secret 注入 |
| DeepSeek Harness | 原生 DSH 插件直传 |

## 能做什么

- **接入**：识别项目或本机 Agent，检查凭证与环境，按需创建 CLS Agent 应用和 Trace 主题，给出一次性确认的接入计划，确认后完成依赖与初始化配置。
- **验证**：在目标主题中回查一次真实 Trace，校验调用链结构（如 `entry → agent → step → chat / tool`）、服务名和父子关系，查到才算接入完成。
- **分析**：基于已上报数据分析错误、延迟、Token、用户与会话质量。

## 使用

1. 将本仓库放到客户端的 Skill 目录（例如 `~/.workbuddy/skills/tencentcloud-agentobs-skill`），或从 [SkillHub](https://skillhub.cn/skills/tencentcloud-agentobs-skill) 安装。
2. 在 Agent 中说明需求，例如：
   - “帮我把这个 LangChain 项目接入腾讯云 Agent 可观测，地域广州”
   - “检查我本机的 Claude Code 是否已经接入 Agent 可观测”
   - “分析最近 24 小时 Agent 的错误和 Token 消耗”

### 依赖

- Python 3.9+；调用 CLS API 时按需安装 `tencentcloud-sdk-python-common`、`tencentcloud-sdk-python-cls`、`tencentcloud-sdk-python-sts`。
- 各接入方式的运行时要求（Node.js、JDK 17+、Go 1.23+ 等）见 `references/integration-paths.md`。
- 第三方依赖均在接入时按固定版本安装到用户项目，不随本 Skill 分发。

## 凭证与安全

- 使用 CLS API Key（默认推荐，仅可向当前应用写入数据）或只授予 CLS 必要权限的 CAM 子账号 SecretId / SecretKey，不要在聊天中发送密钥。
- Skill 从 `<Skill目录>/.credentials/credentials.env`（权限 0600，参考 `.credentials/credentials.env.example`）或当前进程环境变量读取凭证；不会写入项目源码、构建文件或日志，也不会读取 Shell 启动文件。
- 包管理器子进程不继承云凭证；所有本机改动在执行前展示计划并备份。
- OneSuite-Pilot 由 Skill 生成内置 SHA-256 校验的安装脚本，用户在自己的终端执行并输入密钥；Skill 不执行安装器、不接触安装用密钥。

详见 `references/credential-setup.md`。

## 目录结构

```text
SKILL.md          Skill 入口：触发条件、前置检查、执行步骤、示例、错误处理
agents/           客户端展示配置
references/       各接入方式与分析场景的参考文档
scripts/          检查、资源准备、接入、Trace 验证与查询脚本
```

## 相关文档

- [Agent 可观测控制台](https://console.cloud.tencent.com/cls/agent/observe)
- [腾讯云日志服务文档](https://cloud.tencent.com/document/product/614)

## 许可证

本项目基于 [Apache License 2.0](LICENSE.txt) 开源。
