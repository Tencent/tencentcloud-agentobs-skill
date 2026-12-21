# DeepSeek Harness 接入

仅在 `接入方式=DeepSeek Harness|DSH|DSH Desktop` 时读取。该分支规范化为 `integration=dsh`、`AccessType=Agent`，使用 DSH 原生 CLS 插件直传，不经过 OneSuite-Pilot。

支持两种运行形态：DSH CLI 的 `web`、`headless`、`harness` profile，以及 DSH Desktop 的 `desktop` profile。用户点名 DSH Desktop 时，先请其打开桌面应用并启动 Harness；只对检测到的 `desktop` profile 生成计划，不把桌面版回退为全局 npm 安装或其他 profile。

## 只读环境检测

运行随 Skill 打包的检测器：

```bash
<Skill目录>/scripts/detect-dsh.sh
```

检测器来源于 DSH SDK 的 `scripts/detect-dsh.sh`，只发现 DSH_HOME、Node、DSH 入口、版本和运行进程，不执行安装、修改或启动。DSH Desktop 不要求另行全局安装 `@deepseek-ai/dsh`：打开应用并启动 Harness 后，检测器必须从其实际运行进程取得运行时和 DSH_HOME。运行进程通过 `DSH_PROCESSES_JSON` 逐项关联 PID、Profile、监听端口、启动时间与脱敏凭证状态；凭证只返回 `complete/incomplete/missing/uninspectable` 和变量名，不输出真实值。多个同 Profile 进程不得自动选第一个。

只有 `DSH_STATUS=ready` 才继续。后续 DSH 命令使用：

```text
<DSH_NODE_BIN> <DSH_BIN> <参数>
```

不要重新调用 PATH 中的 `dsh`，不要自动修复 profile 共享链接。

## npm 插件安装

正式接入直接通过 DSH plugin manager 从 npm 安装，不 clone、不修改 SDK 源码：

```bash
dsh plugin --profile web add tencentcloud-agentobs-sdk-dsh
dsh plugin --profile headless add tencentcloud-agentobs-sdk-dsh
dsh plugin --profile harness add tencentcloud-agentobs-sdk-dsh
dsh plugin --profile desktop add tencentcloud-agentobs-sdk-dsh
```

只对用户实际运行并确认的 profile 执行对应命令。Skill 不固定安装全部三个 profile。

先运行不带 `--yes` 的计划命令：

```bash
python <Skill目录>/scripts/install_dsh_plugin.py \
  --profile <web|headless|harness|desktop> \
  --region <Region> \
  --topic-id <CLS_TOPIC_ID> \
  --service-name <最终应用名称> \
  [--capture-content <true|false>] \
  [--config-only]
```

计划模式只调用 `detect-dsh.sh` 做只读检测，并展示：

你需要完成：
1. 查看目标 profile、npm 包、Endpoint、内容采集范围、修改文件和重启风险。
2. 确认是否安装插件；请回复：`确认安装 DSH 插件`。

你确认后，我会：安装插件、写入受管配置并生成重启门禁；安装后再请你选择由我协助重启还是你自行重启。

你完成重启和无敏感测试后，请回复：`测试完成，请验证`。我会使用 CLS API 验证 DSH Trace。

预期结果：目标 profile 产生完整的 `entry → agent → step → chat` Trace。

计划模式只读展示：

- npm 包 `tencentcloud-agentobs-sdk-dsh`；
- 目标 profiles；
- 检测到的 Node 和 DSH 入口绝对路径；
- 实际安装参数；
- 内容采集默认开启：采集 Prompt、Response 和 Tool 内容并发送到 CLS；用户可在确认前改为 `--capture-content false`，仅保留 Trace 结构、耗时、Token 等元数据；
- 将修改和备份的 package.json、pnpm-lock.yaml、cordis.patch.yml；
- 安装收据和重启状态文件路径；
- 安装后可由用户确认让 Skill 协助重启，也可由用户自行重启。

用户确认后追加 `--yes`。脚本通过检测器返回的 `<DSH_NODE_BIN> <DSH_BIN>` 执行等价的 `plugin --profile ... add` 命令，不重新从 PATH 猜测 DSH。安装命令不传递 AK/SK。

Skill 在每个目标 profile 的 `cordis.patch.yml` 写入受管配置：Endpoint、TopicID、ServiceName、用户确认的 `captureContent`，以及不含真实值的运行时凭证引用。API Key 模式写入 `apiKey`（引用 `process.env.CLS_API_KEY`）；SecretId/SecretKey 模式写入 `secretId` / `secretKey` 引用。DSH 保留原生字段语义：优先使用 `apiKey`，其次 `CLS_SECRET_ID/CLS_SECRET_KEY`，仅在 `TENCENTCLOUD_SECRET_ID/TENCENTCLOUD_SECRET_KEY` 两项均完整时整体回退；都不完整则插件启动失败，不允许混用半组凭证，也不把真实值写入 YAML。

用户在安装后修改内容采集开关时，追加 `--config-only`。该模式先确认插件已安装，只更新受管配置，不调用 plugin manager、不修改依赖；配置变更仍需用户确认，并在完成后重新走重启门禁。

该映射不会替用户持久化密钥。用户自行重启时，目标进程必须通过终端、IDE Secret、LaunchAgent/systemd 或其他受控 Secret 注入方式继承一组完整变量（`CLS_API_KEY` 或 AK/SK）；由 Skill 协助重启时，API Key 模式会从进程环境或 Skill 凭证文件读取 `CLS_API_KEY` 并注入新进程；Skill 会先校验当前进程中的本地 CLS 与模型凭证，再通过显式白名单传给新 DSH 子进程。因此用户批准重启计划后可由 Skill 自动完成 Web Profile 重启和凭证交接，不要求用户手工重启；但重启会中断会话，仍必须先取得明确确认。

安装成功后脚本会：

1. 验证目标 profile 的 package.json 已包含 npm 插件依赖；
2. 验证受管配置、凭证映射和用户确认的 `captureContent`；
3. 保存权限为 `0600` 的安装收据；
4. 自动建立重启门禁状态；
5. 返回 `restart_required / DSH_RESTART_REQUIRED`。

安装前必须验证版本与目标 profile 的组合：CLI 的 `web`、`headless`、`harness` 支持 `>=0.1.0-rc.6 <0.2.0`；DSH Desktop 的 `desktop` profile 支持 `>=0.2.0-rc.2 <0.3.0`。桌面版不因缺少全局 npm 安装而判定失败。本 Skill 继续要求实际运行的 Node.js 22+，这是 Skill 运行与检测约束，不等同于插件自身声明的 Node.js 18+。

若安装命中 `ERR_PNPM_IGNORED_BUILDS`，返回 `DSH_PNPM_IGNORED_BUILDS`，说明 pnpm 阻止了 `protobufjs` 构建脚本。只展示官方修复方向，不自动修改 `.npmrc`、批准依赖脚本或重试；这些动作需要新的本机变更确认。

安装后必须再次让用户选择重启方式。

### Skill 协助重启

先运行计划模式：

```bash
python <Skill目录>/scripts/restart_dsh.py \
  --state-file <restart_state_file> \
  --profile web
```

该命令只读识别本次安装涉及且当前正在运行的 web，展示 PID、进程启动时间、工作目录、命令摘要、`confirmation_token`、`SIGTERM` 和会话中断风险。未经用户明确确认，不得执行应用模式。

用户确认后执行：

```bash
python <Skill目录>/scripts/restart_dsh.py \
  --state-file <restart_state_file> \
  --profile web \
  --confirmation-token <计划返回的confirmation_token> \
  --yes
```

安全边界：

- 协助重启仅支持 DSH 官方定义为长期运行服务的 `web`；`headless` 是一次性任务，`harness` 可能是自定义 profile，均要求用户自行重启，避免重复执行任务；
- DSH Desktop 的 `desktop` profile 由 Electron 宿主负责生命周期。安装后只能提示用户退出并重新打开 DSH Desktop；Skill 不杀进程、不直接启动 Electron，也不尝试用 CLI 替代桌面版；
- `confirmation_token` 绑定安装收据、PID、启动时间、工作目录 inode 和命令摘要；计划后任一项变化都必须重新确认；
- 仅处理当前用户拥有、Node/DSH 绝对路径、启动时间、argv 摘要和工作目录均匹配的 web 进程；
- 仅允许规范化的 `web [--host <host>] [--port <port>]`，重复/冲突 profile、未知参数或 `--trusted-host` 均转手动重启；
- 没有运行中的 web 或存在多个 web 进程时失败，不猜测；
- CLS 凭证和显式环境变量白名单在发送信号前校验；不传递 WorkBuddy 会话 Token 或 `NODE_OPTIONS`；PATH 固定为检测到的 Node 目录加系统目录；
- 仅发送 `SIGTERM`，绝不使用 `SIGKILL`；未在 15 秒内退出则停止，不启动替代进程；
- 使用规范化 argv 和原工作目录启动，启动后再次校验新 PID、启动时间、命令摘要和 cwd inode；
- 标准输出和错误输出丢弃，不额外保存会话内容；重启收据权限为 `0600` 且不记录凭证值；
- 成功返回 `restart_performed_by_skill`。

随后运行门禁，不追加手动确认参数：

```bash
python <Skill目录>/scripts/dsh_restart_gate.py \
  --mode check \
  --state-file <restart_state_file>
```

门禁必须校验安装收据和协助重启收据，返回 `restart_performed_by_skill`。

### 用户自行重启

用户回复"已重启并测试"后运行：

```bash
python <Skill目录>/scripts/dsh_restart_gate.py \
  --mode check \
  --state-file <restart_state_file> \
  --user-confirmed-restart
```

只有用户明确确认已重启目标 profile 时才能追加 `--user-confirmed-restart`。门禁不能仅凭该确认放行：它还必须从结构化进程清单中确认目标 Profile 唯一、新 PID 不属于安装前 PID 集合、启动时间晚于插件安装时间，并且新进程继承了一组完整 `CLS_API_KEY`、`CLS_SECRET_ID/CLS_SECRET_KEY` 或 `TENCENTCLOUD_SECRET_ID/TENCENTCLOUD_SECRET_KEY`。任一条件不满足时返回 `blocked` 和具体错误码，并以非零状态退出；只有全部满足才返回 `restart_confirmed_by_user`。执行 `verify_agent_traces.py --integration dsh` 时必须同时传入 `--restart-state-file`，脚本会在发起 SearchLog 前再次执行同一门禁，并校验 `--not-before-ms` 与安装状态完全一致。两条路径均只接受安装时间之后产生的测试 Trace。

## Trace 验证

```bash
python <Skill目录>/scripts/verify_agent_traces.py \
  --integration dsh \
  --topic <CLS_TOPIC_ID> \
  --region <Prompt Region> \
  --agent-trace dsh=<TraceID> \
  --expected-service <最终应用名称> \
  --not-before-ms <安装收据中的installed_at_ms>
```

成功必须同时满足：

- 完整根 Span 与父子关系；
- `gen_ai.agent.type=deepseek-harness`；
- 每个目标 Span 的 `service` 或 `service.name` 等于最终应用名称；
- 包含 entry、agent、step、chat；tool 按测试是否调用工具而可选；
- SearchLog 结果未截断。

只有这些条件全部满足才能返回 `verified`。
