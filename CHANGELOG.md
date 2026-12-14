# Changelog

本文件记录 `tencentcloud-agentobs-skill` 的版本变更，格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。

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
