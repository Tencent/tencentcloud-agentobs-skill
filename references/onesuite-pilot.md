# OneSuite-Pilot 接入本机 AI Agent

仅在接入本机 OneSuite 支持的 AI Agent 时读取。DeepSeek Harness 走 `references/deepseek-harness.md` 的原生 DSH 插件流程，不经过 OneSuite。

## 作用

OneSuite-Pilot 以用户级常驻服务运行，向已安装的 AI Agent 注入 Hook，在会话结束等事件中生成 OpenTelemetry GenAI Span，归一化、脱敏并攒批上传到 CLS Trace Topic。

安装前必须先读取 `references/existing-integration.md` 并运行 `scripts/inspect_existing_agent_integration.py`。已有链路可验证或局部修复时，不运行完整安装。

## 版本与校验

OneSuite 发版频繁，Skill 不写死版本和哈希，每次运行时从发布方 manifest 动态读取：

```text
https://onesuite-pilot-1254077820.cos.ap-shanghai.myqcloud.com/onesuite-pilot/manifest.json
```

`scripts/install_onesuite_pilot.py` 依次：

1. 读取 manifest，校验 `version` 格式，以及 `package_url_tar` 必须是同一 COS 下的版本化路径；拒绝重定向和其他主机。
2. 下载安装包，按 `sha256_tar` 校验，不一致即拒绝；安全解压（拒绝越界路径、链接和设备文件）。
3. 下载安装器。manifest 发布 `sha256_installer_sh` 时强制校验；未发布时，计划中展示安装器 SHA-256，执行时用户必须原样确认（`--accept-installer-sha256`）。
4. 执行时安装器使用 `--package-url file://<已校验安装包>` 和 `--version <manifest 版本>`，不再自行联网拉包。
5. 执行时必须传 `--onesuite-version`，且需与计划时的版本一致。计划之后 OneSuite 发布了新版本时，返回 `onesuite_version_changed`，需重新生成计划。

## Agent 选择

Agent 列表以已校验安装包内的探测器 `dist/cli-probe.cjs` 为准（只读），不依赖 Skill 内写死的列表，OneSuite 新增或改名的 Agent 会自动出现。

- **用户未点名 Agent**（`--integration agent`）：返回 `agent_selection_required` 和 `agent_probe.detected_agents`（名称与检测依据）。把列表展示给用户多选，再用 `--agents <id1,id2>` 重新生成计划。不得替用户全选，也不得使用安装器的非交互默认全选。
- **用户点名 Agent**：用 `--integration <Agent>`，或用 `--agents` 传对应 ID；脚本用探测结果校验：
  - `agent_not_detected`：本机未检测到该 Agent，告知用户并询问是否改选；
  - `agent_not_supported_by_onesuite`：当前 OneSuite 版本没有该 Agent；
  - `agent_routed_elsewhere`：该 Agent 不走 OneSuite（见下）。
- **DeepSeek Harness 隐藏**：探测到的 `dsh` 不出现在可选列表中，单独列入 `hidden_agents` 并说明改走 DSH 插件，避免同一会话被两条链路重复上报。
- 安装器始终带显式 `--agents` 执行；不能因为本机装了其他工具就扩大采集范围。计划中的 `additional_enabled_agents` 列出此前已启用、会继续上报到同一 Topic 的 Agent。

常用名称与 ID：CodeBuddy `codebuddy`、WorkBuddy `workbuddy`、Claude Code `claude-code`、Codex `codex`、Cursor `cursor`、Cursor CLI `cursor-cli`、OpenCode `opencode`、Hermes `hermes`、Qwen Code CLI `qwen-code-cli`。以探测结果中的 `id` 为准。

## 凭证

凭证从 `<Skill目录>/.credentials/credentials.env` 或当前进程读取，见 `references/credential-setup.md`。传给安装器的方式由 manifest 决定：

- manifest `capabilities` 包含 `credential-env`：通过子进程环境变量 `ONESUITE_PILOT_CLS_SECRET_ID` / `ONESUITE_PILOT_CLS_SECRET_KEY` 传入，命令行中不出现密钥。
- 不包含（当前版本）：兼容路径，以 `--cls-secret-id` / `--cls-secret-key` 参数传入；计划的 `risks` 中会明确提示，安装子进程存活期间参数可被同机进程观察。

安装器子进程只继承最小环境变量（HOME、PATH、语言等），不继承其他云凭证。输出全部抑制，不回显任何凭证。只支持 SecretId/SecretKey 强鉴权；用户只有 UIN 或要求弱鉴权时，明确告知暂不支持。

OneSuite 注册的用户级服务不继承宿主 Agent 或终端的环境变量。若本地已有 Trace、`flusher_runner.in_entries_total` 增长但 CLS 回查为空，优先判断为后台服务凭证未注入：不要重装 Hook，在用户单独确认后，按 OneSuite 支持的方式修复，再用新 Trace 回查。诊断只报告 `complete/incomplete/missing`。

## 流程与确认

```bash
# 1. 计划（只读：下载到临时目录、校验、探测）
python <Skill目录>/scripts/install_onesuite_pilot.py --integration <Agent或agent> --region <Region> --topic-id <TopicId> [--agents <用户选择>]

# 2. 用户确认后，追加计划输出中的 confirmation_arguments 执行
python <Skill目录>/scripts/install_onesuite_pilot.py ... --yes --agents <同上> --onesuite-version <计划版本> [--accept-installer-sha256 <计划中的哈希>]
```

展示给用户的计划必须包含：OneSuite 版本、安装包与安装器的校验状态、所选 Agent、`planned_local_writes`（Agent 配置、`~/.onesuite-pilot`、`~/.local/bin/onesuite-pilot`、macOS LaunchAgent 或 Linux systemd user 服务）、`risks` 全部条目。

```text
已完成：已下载并校验 OneSuite <版本>，探测到本机 Agent
你需要完成：确认要接入的 Agent 和本机变更，回复“确认安装”
你确认后，我会：备份配置、运行已校验的安装器、检查 Hook 与服务
预期结果：Hook 和服务检查通过；之后还需要你新建会话并执行测试
```

执行前，脚本自动备份目标 Agent 配置、`~/.onesuite-pilot/config.json` 和服务文件到 `~/.onesuite-pilot-backups/<UTC时间>/`。安装失败时报告备份目录，不自动卸载，不执行 `--purge`。

固定约束：不启用 `--auto-update`；不使用 `--system-service`；不传 `--data-dir`；不使用 `--skip-cls-check`；不使用管道执行远程脚本；不运行 `onesuite-pilot info`。

## Windows

Python 编排脚本在 Windows 上不执行 PowerShell，只返回 `powershell_command_template`：先下载 `installer.ps1`，用 `Get-FileHash` 与计划中的 SHA-256 比对，不一致即删除并终止；随后以 `-Version <manifest 版本>` 和用户选择的 `-Agents` 执行。模板不修改执行策略。若用户的执行策略阻止运行脚本，说明原因并由用户决定，不提供绕过命令。

## 安装后检查

- `config.json` 存在并收紧为 `0600`；
- 安装前后各 Agent 的启用/禁用状态不变；目标 Agent 此前被禁用时返回 `target_agents_disabled`，等待用户决定；
- CodeBuddy/WorkBuddy settings 中存在 OneSuite Hook 引用；
- 只运行固定路径的 `onesuite-pilot status`。只有 CLI 返回 0 且包含 `is running`、`logs/runtime.json` 为 `active`、PID 属于当前用户且命令行指向 `~/.onesuite-pilot` 时，才算运行。

## 真实 Trace 验证

本地检查通过仅能证明安装器执行完成、服务可运行、Hook 已配置。真实接入验证还必须：

1. 为 `effective_agents` 中的每个 Agent 新建独立测试会话，执行无敏感测试并结束会话；
2. 等待攒批上报；
3. 运行 `scripts/verify_agent_traces.py`，为每个 Agent 同时传 `--expected-agent <name>` 和 `--agent-trace <name>=<traceID>`；所有 Agent 必须全部通过、TraceID 互不相同且 `same_topic=true`。

回查成功前，状态必须写为“安装配置完成，真实 Trace 未验证”，并分别记录每个 Agent 的 `pending/verified/failed`。查看地址：https://console.cloud.tencent.com/cls/agent/observe
