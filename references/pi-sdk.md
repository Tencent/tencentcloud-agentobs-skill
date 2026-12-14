# Pi Coding Agent SDK / Extension 接入指南（`pi-sdk`）

适用于 [Pi coding agent](https://pi.dev)（`@earendil-works/pi-coding-agent` ≥ 1.3.0，Node.js ≥ 22.19.0），使用官方扩展包 `tencentcloud-agentobs-sdk-pi`（固定版本 `0.1.2`）直接订阅 Pi 原生扩展事件并上报 5 层 Span（`entry → agent → step → chat / tool`）到腾讯云 CLS 或 OTLP/HTTP。

## 适用场景与去重

- **Pi CLI 扩展模式（推荐）**：通过 `pi install npm:tencentcloud-agentobs-sdk-pi@0.1.2`（全局 `~/.pi/agent/settings.json`）或 `pi install -l npm:tencentcloud-agentobs-sdk-pi@0.1.2`（项目级 `.pi/settings.json`）安装，修改环境变量后需重启 Pi 或执行 `/reload`。
- **SDK 内嵌模式**：项目直接依赖 `@earendil-works/pi-coding-agent` 时，执行 `npm install tencentcloud-agentobs-sdk-pi@0.1.2`，并在 `DefaultResourceLoader` 中传入 `extensionFactories: [createAgentObsExtension({ serviceName })]`。
- **避免重复上报**：不要与 OneSuite-Pilot（`pi-coding-agent`）或其他可观测扩展同时启用，否则同一次对话会产生重复 Trace。

## 执行流程

1. **环境检查**：
   ```bash
   python3 <Skill目录>/scripts/pi_sdk_integration.py inspect --project-dir <项目目录>
   ```
   确认 Node.js ≥ 22.19.0、Pi CLI ≥ 1.3.0（扩展模式）以及是否存在冲突的可观测扩展。
2. **生成安装与资源计划**：
   ```bash
   python3 <Skill目录>/scripts/pi_sdk_integration.py plan \
     --project-dir <项目目录> --region <Region> --topic-id <TopicID> --service-name <ServiceName>
   ```
   合并展示资源计划、安装命令、目标配置文件与**内容采集范围**（默认 `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true`，会上报 prompt、回复、工具参数与结果、system prompt；如用户要求脱敏则设为 `false`）。
3. **用户确认后安装**：
   ```bash
   python3 <Skill目录>/scripts/pi_sdk_integration.py apply --project-dir <项目目录> --yes
   ```
   安装子进程不继承云凭证。
4. **运行测试与验证**：
   - 本地免上报自检（可选）：`--exporter console --console-file /tmp/pi-spans.jsonl` 后运行 `local-verify`。
   - 真实 CLS 上报：通过 `run` 子命令在内存中映射 `CLS_API_KEY` 或 `CLS_SECRET_ID` / `CLS_SECRET_KEY` 后启动 `pi` 或应用：
     ```bash
     python3 <Skill目录>/scripts/pi_sdk_integration.py run \
       --project-dir <项目目录> --region <Region> --topic-id <TopicID> --service-name <ServiceName> \
       -- pi -p "你好"
     ```
   - 真实 Trace 回查：
     ```bash
     python3 <Skill目录>/scripts/verify_agent_traces.py \
       --integration pi-sdk --region <Region> --topic-id <TopicID> \
       --expected-service <ServiceName> --not-before-ms <started_ms>
     ```
     验证 `entry → agent → step → chat/tool` 五层调用链完整。
