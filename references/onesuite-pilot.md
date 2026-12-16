# OneSuite-Pilot 接入本机 AI Agent

仅在接入本机 OneSuite 支持的 AI Agent 时读取。DeepSeek Harness 走 `references/deepseek-harness.md` 的原生 DSH 插件流程，不经过 OneSuite。Agent 运行在 TKE / Kubernetes 容器中时读取 `references/tke-onesuite.md`，不运行本文件的本机安装流程。

## 作用

OneSuite-Pilot 以用户级常驻服务运行，向已安装的 AI Agent 注入 Hook，在会话结束等事件中生成 OpenTelemetry GenAI Span，归一化、脱敏并攒批上传到 CLS Trace Topic。

安装前必须先读取 `references/existing-integration.md` 并运行 `scripts/inspect_existing_agent_integration.py`。已有链路可验证或局部修复时，不重新安装。

## 分工

| 步骤 | 由谁完成 |
| --- | --- |
| 读取 manifest、校验安装包、探测 Agent、选择 Agent、备份配置 | Skill |
| 生成不含密钥的一键安装脚本 | Skill |
| 执行脚本、输入 SecretId/SecretKey | **用户本人，在自己的终端中** |
| 安装后检查配置、Hook、服务，回查真实 Trace | Skill |

Skill 不执行 OneSuite 安装器，不接触安装用的密钥，也不运行任何下载来的代码。

## 版本与校验

OneSuite 发版频繁，Skill 不写死版本和哈希，每次从发布方 manifest 动态读取：

```text
https://onesuite-pilot-1254077820.cos.ap-shanghai.myqcloud.com/onesuite-pilot/manifest.json
```

- `package_url_tar` 必须是同一 COS 下的版本化路径；拒绝重定向和其他主机。
- 安装包按 `sha256_tar` 校验。
- 安装器哈希：manifest 发布 `sha256_installer_sh` 时以其为准；否则使用计划时计算的 SHA-256。
- 生成的脚本会重新下载安装器和安装包，两者 SHA-256 都与计划一致才继续；OneSuite 发布新版本导致不一致时提示用户回到对话重新生成。
- 生成脚本时 `--onesuite-version` 必须等于计划版本，计划之后发布了新版本则返回 `onesuite_version_changed`。

## Agent 选择

Agent 列表来自已校验安装包内 `agents.d/*.json` 的声明式检测规则（路径和命令），由 Skill 用 Python 只读判断，OneSuite 新增或改名的 Agent 会自动出现。OpenClaw 与 OneSuite 官方探测保持一致，只在 CLI 可用时才算检测到。

- **用户未点名 Agent**（`--integration agent`）：返回 `agent_selection_required` 和 `agent_probe.detected_agents`（名称与检测依据）。展示给用户多选，再用 `--agents <id1,id2>` 重新生成计划。不得替用户全选。
- **用户点名 Agent**：`--integration <Agent>` 或 `--agents`；脚本用探测结果校验：
  - `agent_not_detected`：本机未检测到，询问是否改选；
  - `agent_not_supported_by_onesuite`：当前 OneSuite 版本没有该 Agent；
  - `agent_routed_elsewhere`：该 Agent 不走 OneSuite。
- **DeepSeek Harness 隐藏**：探测到的 `dsh` 只列入 `hidden_agents`，并说明改走 DSH 插件，避免重复上报。
- 安装脚本始终带显式 `--agents`。OneSuite 安装器只给配置中尚不存在的 Agent 写入启用状态，已有 Agent 的启用/禁用状态保持不变；`additional_enabled_agents` 列出会继续上报到同一 Topic 的其他 Agent。

常用 ID：CodeBuddy `codebuddy`、WorkBuddy `workbuddy`、Claude Code `claude-code`、Codex `codex`、Cursor `cursor`、Cursor CLI `cursor-cli`、OpenCode `opencode`、Hermes `hermes`、Qwen Code CLI `qwen-code-cli`。以探测结果中的 `id` 为准。

## 流程

```bash
# 1. 计划（只读）
python <Skill目录>/scripts/install_onesuite_pilot.py --integration <Agent或agent> --region <Region> --topic-id <TopicId> [--agents <用户选择>]

# 2. 用户确认后：备份配置并生成安装脚本
python <Skill目录>/scripts/install_onesuite_pilot.py ... --yes --agents <同上> --onesuite-version <计划版本>

# 3. 用户回复“已安装”后：本机检查
python <Skill目录>/scripts/install_onesuite_pilot.py --verify-installation
```

第 1 步展示给用户的计划必须包含：OneSuite 版本、校验状态、所选 Agent、`planned_local_writes`（Agent 配置、`~/.onesuite-pilot`、`~/.local/bin/onesuite-pilot`、macOS LaunchAgent 或 Linux systemd user 服务）和 `risks` 全部条目。

第 2 步输出 `status=user_action_required` 和 `run_command`，例如：

```bash
bash ~/.onesuite-pilot-install/install-1.2.10.sh
```

脚本和计划快照写在 `~/.onesuite-pilot-install/`（0700，不含密钥）；备份写在 `~/.onesuite-pilot-backups/<UTC时间>/`。向用户说明：

```text
已完成：已校验 OneSuite <版本>、确定接入 Agent，并备份了相关配置
你需要完成：在你自己的终端执行下面这一行命令，按提示输入 SecretId/SecretKey（输入时不显示，不要发到聊天中）
  bash ~/.onesuite-pilot-install/install-<版本>.sh
  安装器若询问 userId，直接回车跳过；若提示覆盖配置，确认差异后再输入 y
你完成后，回复“已安装”，我会：检查配置、Hook 和服务，再回查真实 Trace
```

不要在 Agent 宿主中代用户执行该脚本：脚本要求交互式终端，密钥只应由用户本人输入。

## 凭证

- 安装用密钥由用户在脚本中以隐藏输入读取，只存在于该终端进程的变量中，结束时清除，不写入文件或 shell 历史。
- SecretId/SecretKey 模式：manifest `capabilities` 包含 `credential-env` 时，脚本通过 `ONESUITE_PILOT_CLS_SECRET_ID` / `ONESUITE_PILOT_CLS_SECRET_KEY` 传给安装器；否则以 `--cls-secret-id` / `--cls-secret-key` 参数传入，安装器运行期间参数可被同机进程观察，计划 `risks` 中会提示。
- CLS API Key 模式：需 onesuite-pilot ≥ 1.2.12（计划阶段校验 manifest 版本）。macOS/Linux 脚本优先读取 Skill 凭证文件中已保存的 `CLS_API_KEY`，没有时再隐藏输入；随后以 `--cls-api-key`（Windows 为 `-ClsApiKey`）参数传入安装器，不回显。安装器运行期间该参数可被同机进程观察，计划 `risks` 中会提示。
- Skill 自身调用 CLS API（资源准备、Trace 回查）时，仍从 `<Skill目录>/.credentials/credentials.env` 或当前进程读取，见 `references/credential-setup.md`。
- 支持 CLS API Key 与 SecretId/SecretKey 二选一；用户只有 UIN 或要求弱鉴权时，明确告知暂不支持。

OneSuite 用户级服务不继承终端环境变量。若本地已有 Trace 但 CLS 回查为空，优先判断为后台服务凭证问题：不要重装 Hook，引导用户重新执行安装脚本或按 OneSuite 方式修复，再用新 Trace 回查。

## Windows

第 2 步生成 `install-<版本>.ps1`，执行命令为 `powershell -NoProfile -File <路径>`。脚本先用 `Get-FileHash` 校验安装器，以 `Read-Host -AsSecureString` 读取密钥，不修改执行策略。当前 manifest 未发布 zip 安装包的 SHA-256，Windows 安装器会按 `-Version` 自行下载安装包，计划 `risks` 中会提示。若用户的执行策略阻止运行脚本，说明原因由用户决定，不提供绕过命令。

## 安装后检查（`--verify-installation`）

按计划快照检查：

- 已安装版本等于计划版本；
- `config.json` 存在并收紧为 `0600`；
- 配置中的 Endpoint、Topic 与计划一致，凭证完整；
- 安装前已配置的 Agent 启用状态未变化；目标 Agent 此前被禁用时返回 `target_agents_disabled`，等待用户决定；
- CodeBuddy/WorkBuddy settings 中存在 OneSuite Hook 引用；
- 只运行固定路径的 `onesuite-pilot status`；CLI 返回 0 且包含 `is running`、`runtime.json` 为 `active`、PID 属于当前用户且指向 `~/.onesuite-pilot` 时，才算运行。

失败时说明失败层并给出备份目录，不自动卸载，不执行 `--purge`。

## 真实 Trace 验证

本地检查通过仅能证明安装完成、服务运行、Hook 已配置。真实接入验证还必须：

1. 为 `effective_agents` 中每个 Agent 新建独立测试会话，执行无敏感测试并结束会话；
2. 等待攒批上报；
3. 运行 `scripts/verify_agent_traces.py`，为每个 Agent 同时传 `--expected-agent <name>` 和 `--agent-trace <name>=<traceID>`；所有 Agent 必须全部通过、TraceID 互不相同且 `same_topic=true`。

回查成功前，状态必须写为“安装配置完成，真实 Trace 未验证”，并分别记录每个 Agent 的 `pending/verified/failed`。查看地址：https://console.cloud.tencent.com/cls/agent/observe
