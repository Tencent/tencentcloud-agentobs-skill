---
name: tencentcloud-agentobs-skill
description: 腾讯云 Agent 可观测 Skill 支持 Langfuse SDK、OpenAI Agents SDK、AgentScope SDK（Python、Java）、Spring AI Java SDK、LangChain / LangGraph SDK、Eino Go SDK、DeepSeek Harness，以及 CodeBuddy、WorkBuddy（含双端接入）、Claude Code、TClaude、Codex、TCodex、Cursor、Cursor CLI、Kiro CLI、OpenCode、MiMo Code、OpenClaw、Pi Coding Agent、Hermes Agent、Qoder、Qoder CN、Qoder for JetBrains、Qoder Work、Qoder Work CN、Qwen Code CLI 和本机 AI Agent 自动探测接入。用户可完成环境与凭证检查、资源准备、跨平台接入和真实 Trace 验证，并进一步分析错误、性能、Token、用户和会话质量。
---

# 腾讯云 Agent 可观测 Skill

帮你完成 Agent 可观测的接入、验证和数据分析。

## 触发条件

- **接入并验证**：用户要检查 Agent 是否已接入腾讯云 Agent 可观测，或要求接入、修复、迁移、验证数据上报。
- **分析数据**：用户要分析某个 Agent 的错误、慢 Trace、Token、用户或会话质量。`task_mode=analyze` 不得自动进入接入；“检查，没有的话接上”使用 `ensure`。

## 前置检查

1. 运行路由：

```bash
python <Skill目录>/scripts/intake.py --request '<用户原始请求>' --current-dir <当前工作区> [--skill-url <SkillHub地址>] [--path <用户路径>] [--integration <明确接入方式>] [--region <明确Region>]
```

| 状态 | 下一步 |
| --- | --- |
| `ready_for_analysis` | 直接只读查询，不安装、不创建资源 |
| `ready_for_existing_diagnosis` | 检查已有配置、Hook、服务和 Trace |
| `ready_for_preflight` | 仍先检查已有接入，不存在才新接入 |
| `needs_input` | 只询问 `next_question` |

2. 运行 `scripts/check_env.py`、`scripts/validate_credentials.py`、`scripts/check_sdk_capabilities.py`。只有 STS 有效且 SDK 兼容才继续云端操作。凭证只从 `<Skill目录>/.credentials/credentials.env` 或当前进程读取；不读取 `~/.zshrc` 或项目 `.env`，不要求用户在聊天中粘贴密钥。凭证能否复用取决于实际上传进程，OneSuite 后台服务与 DSH 进程需单独验证。详见 `references/credential-setup.md`。
3. Region 优先级：用户明确指定 → 已安装 OneSuite Endpoint → 项目 instrumentation/DSH 配置 → 当前进程 Endpoint → `CLS_DEFAULT_REGION` → 询问用户。冲突时只问继续验证还是迁移。

## 执行步骤

### 1. 识别接入方式

- 用户明确说 OpenAI Agents SDK、AgentScope Python/Java、Spring AI Java、LangChain/LangGraph 或 Eino 时，分别路由为 `openai-agents`、`agentscope`、`agentscope-java`、`springai-java`、`langchain`、`eino-go`，不进入 OneSuite、DSH 或通用 Langfuse 分支；项目中的对应 import 线索优先于通用判断。
- 本机 Agent（CodeBuddy、WorkBuddy、Claude Code、Codex、Cursor、OpenCode、Qoder、Qwen 等）走 OneSuite 路径，先运行 `scripts/inspect_existing_agent_integration.py --integration <Agent>`：`verify_existing` 只读回查；`repair_existing` 只修失败层；`new_integration` 进入新接入；`choose_verify_or_migrate` 等待用户选择。详见 `references/existing-integration.md`。

### 2. 准备 CLS 资源

只有 `new_integration` 或确认迁移后，才运行 `scripts/ensure_agent_application.py`；第一次不加 `--yes`，用户确认资源计划后才查询、复用或创建。同名歧义或地域数量上限时停止。详见 `references/application-provisioning.md`。

### 3. 本机接入

按接入方式读取 `references/integration-paths.md` 对应小节，先出计划、确认后执行。OneSuite 读取 `references/onesuite-pilot.md`：`scripts/install_onesuite_pilot.py` 按 manifest 动态校验，列出本机 Agent（未点名时让用户选择，DSH 不在列表中），确认后生成一键安装脚本，由用户在自己的终端执行并输入密钥；用户回复“已安装”后运行 `--verify-installation`。DSH 读取 `references/deepseek-harness.md`。

### 4. 真实 Trace 验证

配置完成后只能报告“安装/配置已完成，真实 Trace 尚未验证”。用户完成无敏感测试并回复“测试完成，请验证”后，Langfuse 运行 `scripts/verify_langfuse_trace.py`，其他方式运行 `scripts/verify_agent_traces.py`。必须确认 Trace 到达目标 Topic、父子关系完整、Agent/Service 正确、结果未截断且晚于本次配置。服务运行、本地 TraceID 或 HTTP 成功不能代替 CLS SearchLog 回查。

### 5. 只读分析

读取 `references/field-contract.md`、`references/analysis-playbooks.md`、`references/query-library.md`，用 `scripts/cls_search.py` 先识别字段方言再分析。默认隐藏 Prompt、Completion 和工具输入输出；用户明确要求并确认风险后才用 `--include-sensitive-content`。结论附时间范围、查询口径和 TraceID 证据。

## 示例

```text
帮我检查当前 Agent 是否已接入腾讯云 Agent 可观测；如果没有，帮我完成接入并验证数据上报。
```

```text
分析当前 Agent 最近一小时的错误、慢 Trace 和 Token 消耗。
```

阶段进度用 `scripts/render_progress.py` 或以下结构表达，不直接贴内部 JSON（话术见 `references/user-journey.md`）：

```text
当前阶段：<阶段>
已完成：<检查结果>
当前状态：<用户能理解的状态>
你现在只需要：<一项动作；没有则写“你无需执行操作”>
你完成后，我会：<下一步自动动作>
完成标准：<本阶段完成条件>
```

最终结果先给结论再给证据：

```text
接入结果：<已验证 | 部分验证 | 未验证>
接入对象：<对象>    Region：<实际运行Region>
当前状态：<配置、Hook、服务、事件、CLS Trace>
已完成：<真实完成项>
待完成：<唯一下一步；无则写“无”>
查看控制台：https://console.cloud.tencent.com/cls/agent/observe
```

首屏不展示完整资源 ID、内部枚举、原始 JSON 或未来阶段命令。验证成功后，可继续分析错误和慢 Trace、Token、单条 Trace 根因、用户与会话趋势。

## 错误处理

- 凭证缺失或 STS 失败：按 `references/credential-setup.md` 引导；权限不足时展示 API、错误码和 RequestId，并给 `references/help-links.md` 中的权限链接。
- 已有接入不完整：只修复失败层，不重装、不新建资源。
- 已有初始化、多个启动类或手工 Registry：停止自动插入，给出合并方案。
- Trace 未到达：区分配置、服务、事件、Trace 到达和可用五种状态；OneSuite 后台服务凭证缺失时只引导用户修复服务凭证。
- 同名资源歧义或地域上限：停止，不自动删除或复用无关资源。

## 交互与确认边界

- 先只读识别，一次只问一个阻塞问题，用用户语言提问，不要求用户选择内部枚举；每轮最多一个主链接和一个备用链接。
- 只调用 Skill 内置脚本；不在 Skill 目录外创建或执行临时查询、验证脚本，不现场重写 CLS 查询逻辑。Windows 下按绝对路径调用内置脚本，不复制到其他目录。
- 框架 SDK 可将已完整展示的资源、依赖和代码修改合并为一次“确认接入”。修改额外权限、运行 Java 构建、重启 Agent/DSH、运行真实模型测试、查看未脱敏内容仍分别确认。
- Skill 不执行 OneSuite 安装器、不接触安装用密钥、不运行下载来的代码；安装脚本内置 SHA-256 校验。其他依赖只装固定版本，包管理器子进程不继承云凭证。
- 只读诊断、SDK 本地检查和脱敏查询可直接执行。用户选择“验证现有接入”不授权迁移、重装或创建资源。
