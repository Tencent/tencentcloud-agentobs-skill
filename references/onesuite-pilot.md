# OneSuite-Pilot 接入本机 AI Agent

仅在接入本机 OneSuite 支持的 AI Agent 时读取。DeepSeek Harness 仍走 `references/deepseek-harness.md` 的官方 DSH 插件流程。

## 作用

OneSuite-Pilot 以用户级常驻服务运行，向已安装的 AI Agent 注入 Hook，在会话结束等事件中生成 OpenTelemetry GenAI Span，归一化、脱敏并攒批上传到 CLS Trace Topic。

安装前必须先读取 `references/existing-integration.md` 并运行 `scripts/inspect_existing_agent_integration.py`。已有链路可验证或局部修复时，不运行完整安装器。

本 Skill 对齐 OneSuite-Pilot `1.2.1`（源码提交 `253adc2`）的 `agents.d`。接入范围必须与用户选择一致：

- 通用 Agent：不传 `--agents`，沿用 OneSuite 官方自动探测所有可用 Agent 的行为；计划中必须明确实际可能启用的范围。
- CodeBuddy：传 `--agents codebuddy`。
- WorkBuddy：传 `--agents workbuddy`。
- CodeBuddy + WorkBuddy：传 `--agents codebuddy,workbuddy`。
- 用户点名其他 Agent：传对应的单个官方 ID，不扩大到本机其他工具。

| 用户说法 | `--integration` / OneSuite ID | OneSuite 接入方式 |
| --- | --- | --- |
| Claude Code / TClaude | `claude-code` / `tclaude` | Hook |
| Codex / TCodex | `codex` / `tcodex` | Hook + transcript |
| Cursor / Cursor CLI | `cursor` / `cursor-cli` | Hook |
| Kiro CLI | `kiro-cli` | Hook + session polling |
| OpenCode / MiMo Code / OpenClaw / Pi Coding Agent | `opencode` / `mimo-code` / `openclaw` / `pi-coding-agent` | 插件注入 |
| Hermes Agent | `hermes-agent` | 目录插件 |
| Qoder / Qoder CN / Qoder Work / Qoder Work CN / Qoder for JetBrains | 对应同名小写 ID | Hook、SQLite、日志或探测（按 OneSuite 定义） |
| Qwen Code CLI | `qwen-code-cli` | Hook |

OneSuite README 还列出 Wukong，但当前安装器的 `cli-probe` 不把它作为可选 `agents.d` 项；因此 Wukong 只允许走通用 `agent` 自动探测，不伪造 `--agents wukong`。`qoder-jetbrains` 是 detection-only：本地探测成功不等于 Trace 成功，仍必须完成 CLS 回查。

不能因为本机同时安装了其他工具，就在用户只选择某一个 Agent 时扩大采集范围。

安装后重新运行持久化 `cli-probe.cjs`。本次目标范围与 `config.agents.*.enabled` 的交集作为 `effective_agents`；已探测但用户此前禁用的目标工具写入 `preserved_disabled_agents`，Skill 不擅自启用。目标范围探测为空时失败；目标工具全部处于禁用状态时返回 `AGENT_ENABLED_STATE_PRESERVED` 并等待用户决定。CodeBuddy/WorkBuddy 的 settings Hook 做结构验证；通用 Agent 自动探测到的其他 Agent 至少验证其已进入 OneSuite 配置。

## 平台与依赖

- macOS/Linux 使用 `installer.sh`；Windows 使用官方 `installer.ps1` 或 `install-onesuite.bat`。
- Node.js 18+。
- Windows 安装写入当前用户目录，并通过 Windows Scheduled Task 启动用户级服务；不要求管理员权限。

## 固定下载源

```text
https://onesuite-pilot-1254077820.cos.ap-shanghai.myqcloud.com/onesuite-pilot/installer.sh
```

Windows PowerShell 安装器：

```text
https://onesuite-pilot-1254077820.cos.ap-shanghai.myqcloud.com/onesuite-pilot/installer.ps1
```

`installer.ps1` 必须先下载到本地文件再用 `& <path> install ...` 执行；`install.ps1` 仅用于无参数引导。当前 Skill 只支持 SecretId/SecretKey 强鉴权；PowerShell 参数使用 `-ClsEndpoint`、`-ClsTopicId`、`-ClsSecretId`、`-ClsSecretKey`，不要传 Linux 风格的 `--cls-*`，也不要使用 `-ClsUin` 弱鉴权参数。

强鉴权：

```powershell
$installer = "$env:TEMP\onesuite-installer.ps1"
Invoke-WebRequest -UseBasicParsing "https://onesuite-pilot-1254077820.cos.ap-shanghai.myqcloud.com/onesuite-pilot/installer.ps1" -OutFile $installer
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
& $installer install -ClsEndpoint "<region>.cls.tencentyun.com" -ClsTopicId "<topic-id>" -ClsSecretId "<SecretId>" -ClsSecretKey "<SecretKey>" -Agents "<agent-id>"
```

安装计划需标明鉴权方式和将修改的用户目录；不得把 SecretId/SecretKey 拼进日志或聊天。`installer.ps1` 会先做 CLS canary 写入校验，除非用户明确确认离线安装，否则不使用 `-SkipClsCheck`。

如果用户只有 UIN 或请求弱鉴权，明确告知当前 Skill 暂不支持该方式，不生成安装命令，也不改用临时脚本绕过限制。

COS 只承载安装器、安装包和更新清单；COS 的上海地域不等于用户的 CLS Region。
编排脚本拒绝通过 `--package-url` 或环境变量切换未知安装源，并拒绝跨主机重定向。

## CLS Endpoint

候选域名：

```text
内网：<region>.cls.tencentyun.com
公网：<region>.cls.tencentcs.com
```

运行 `scripts/select_cls_endpoint.py` 做无凭证 DNS/TLS/TCP 探测：

- 仅一端可达：选择可达端。
- 两端均可达：选择内网。
- 两端均不可达：停止。

## 默认用户路径

固定程序路径：

```text
$HOME/.onesuite-pilot/versions/
$HOME/.onesuite-pilot/current
$HOME/.onesuite-pilot/previous
$HOME/.onesuite-pilot/bin/
$HOME/.local/bin/onesuite-pilot
```

默认数据路径：

```text
$HOME/.onesuite-pilot/config.json
$HOME/.onesuite-pilot/hooks/
$HOME/.onesuite-pilot/node-bin
```

Agent 配置可能包括：

```text
$HOME/.workbuddy/settings.json
$HOME/.codebuddy/settings.json
$HOME/.claude/settings.json
$HOME/.codex/hooks.json
$HOME/.tcodex/hooks.json
$HOME/.cursor/hooks.json
$HOME/.config/opencode/*.json*
$HOME/.config/mimocode/*.json*
$HOME/.openclaw/*.json
$HOME/.pi/agent/settings.json
```

服务配置可能包括：

```text
macOS: $HOME/Library/LaunchAgents/com.onesuite-pilot.plist
Linux: $HOME/.config/systemd/user/onesuite-pilot.service
```

本 Skill 不传 `--data-dir`，避免程序固定目录和数据目录分离后增加卸载与恢复复杂度。

## 安装前备份

编排脚本在临时执行前备份：

- 目标 Agent 的 Hook 或插件配置文件（存在时）；多端接入同时备份全部目标配置；
- 已有 `$HOME/.onesuite-pilot/config.json`（存在时）。

备份目录：

```text
$HOME/.onesuite-pilot-backups/<UTC时间>/
```

安装失败时报告备份目录，不自动执行远程卸载器或 `--purge`。

## 你需要完成什么 / 我会做什么

安装计划和执行结果必须把你的动作与我的自动动作分开说明：

```text
已完成：已识别 Region、Endpoint、本机 Agent、Node.js 和现有配置
你需要完成：查看本机变更并回复“确认安装”
你确认后，我会：备份 settings、下载并校验安装器、部署 Hook、启动或检查用户级服务
预期结果：Hook 和服务检查通过；之后还需要你创建新会话并执行测试
```

只读预检阶段要明确写“你无需执行操作”。如果需要你创建测试会话，必须明确给出测试内容和回复语句：

```text
你需要完成：新建一个 Agent 会话，执行无敏感测试，然后回复“测试完成，请验证”
你完成后，我会：调用 CLS API 回查目标 Topic，验证 Trace 是否到达且结构完整
```

安装计划和执行结果必须按以下顺序向你说明：

1. **已完成**：已识别 Region、自动选择 CLS Endpoint、检查 Node.js、凭证来源和本机 Agent 状态。
2. **当前步骤**：等待用户确认本机安装计划，或正在执行备份、安装器、Hook 和用户级服务检查。
3. **接下来**：安装成功后，创建新的 Agent 会话并执行无敏感测试；再由 Skill 调用 CLS API 验证 Trace。
4. **预期结果**：目标 Topic 中查到完整 Trace；只有 Trace 验证通过才算接入完成。
5. **查看地址**：https://console.cloud.tencent.com/cls/agent/observe

如果安装已完成但 Trace 尚未验证，必须明确写“安装配置已完成，真实 Trace 尚未验证”，不能直接报告接入成功。

## 凭证来源

当前 Agent 宿主的进程环境不可见时，Skill 从 `<Skill目录>/.credentials/credentials.env` 显式读取一组完整的 `TENCENTCLOUD_SECRET_ID` / `TENCENTCLOUD_SECRET_KEY`，并仅在当前安装子进程中临时注入。macOS/Linux 文件必须为当前用户所有且权限为 `0600` 或 `0400`；Windows 使用 ACL 校验。不得使用项目 `.env` 或 Shell 启动文件替代。OneSuite 注册的独立用户级服务不会自动继承宿主 Agent 的环境；安装器必须按自身运行时配置约定处理凭证，不能假设宿主环境会传递给 LaunchAgent/systemd user service。

已有安装必须额外检查**上传进程的凭证来源**。当前终端能调用 CLS API，不代表 macOS LaunchAgent 或 systemd user service 也能上传。若本地已有 Trace、`flusher_runner.in_entries_total` 增长但 CLS 回查为空，优先判断为后台服务凭证未注入：不要重装 Hook；在取得用户对凭证配置/进程重启的单独确认后，按 OneSuite 官方支持的 `ONESUITE_PILOT_CLS_SECRET_ID` / `ONESUITE_PILOT_CLS_SECRET_KEY` 或私有 `config.json` 方式修复，再用新 Trace 回查。诊断输出只报告 `complete/incomplete/missing`，不得输出凭证值。

## 安全限制

OneSuite-Pilot 当前安装链路属于 P1 需关注：

1. 远程安装器会继续下载 tar 包并执行其中的 Node/Shell 文件。
2. 安装包没有已知 SHA-256 或数字签名校验。
3. 安装过程会运行 npm 安装和生命周期脚本。
4. 会修改 Agent Hook、注册用户级常驻服务和自启动项。
5. 安装器要求以命令行参数接收 SecretId/SecretKey；编排脚本不打印这些参数，但它们可能在安装子进程存活期间被同机高权限进程观察。
6. 配置中的凭证保护由 OneSuite-Pilot 实现，不等同于系统密钥链。

因此必须：

- 先运行不带 `--yes` 的计划模式，并展示当前已启用 Agent 摘要；若有超出本次选择的 Agent，明确说明它们会保持启用并可能上报到同一 Topic；
- 获得用户明确确认后才执行；
- 不使用 `curl | bash`，先下载到临时文件；
- 使用参数数组执行，不拼接 shell 字符串；
- 不启用 `--auto-update`；
- 不使用 `--system-service`；
- 不运行 `onesuite-pilot info`；
- 不自动卸载或执行 `--purge`；
- 安装后要求 config.json 存在并收紧为 `0600`；逐个验证目标 Agent settings 中存在 OneSuite Hook 引用；只运行固定路径的 `onesuite-pilot status`。
- 服务只有在 CLI 返回 0 且明确包含 `is running`、`logs/runtime.json` 为 `active`、PID 为非布尔正整数、进程属于当前用户、命令行指向 `~/.onesuite-pilot` 且进程存活时才算运行；`exit 0 + not running` 不得判成功。
- macOS 计划只展示 LaunchAgent，Linux 计划只展示 systemd user 路径。

## 安装验证

本地安装完成仅能证明：

- 安装器执行完成；
- OneSuite-Pilot 服务可运行；
- 对应 Agent Hook 已配置。

真实接入验证还必须：

1. 不按 Prompt 的接入方式标签选择测试客户端，而是为安装结果中的每个 `effective_agents` 新建独立测试会话；
2. 执行无敏感测试任务并结束会话；
3. 等待攒批上报；
4. 为每个 effective Agent 同时传 `--expected-agent <name>` 和 `--agent-trace <name>=<traceID>`。验证目标 Topic 中的完整父子关系；所有 effective Agents 必须全部通过、TraceID 互不相同且 `same_topic=true`。

在回查成功前，状态必须写为“安装配置完成，真实 Trace 未验证”，并分别记录每个目标 Agent 的 `pending/verified/failed` 状态。
