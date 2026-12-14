# Python 探针（无侵入）接入

`python-agent` 使用腾讯云 AgentObs Python 探针 `tencentcloud-agentobs-python-agent`，**不改项目代码**：把探针装进项目 Python 环境，再用 `agentobs-instrument` 启动原命令。

## 何时使用

- 用户提到“探针”“无侵入”“不改代码”或 `agentobs-instrument`。
- 项目直接使用 OpenAI SDK、Anthropic SDK、LiteLLM、Google ADK、Claude Agent SDK 或 MCP（没有专用 SDK 路由）。
- OpenAI Agents SDK、LangChain / LangGraph、AgentScope 项目默认仍走对应 SDK 接入；用户明确要求探针时才改走本路径，且不与 SDK 初始化同时启用。

## 支持范围

- Linux、macOS；Python 3.10–3.14。Windows 不支持，改走对应 SDK 接入。
- 框架：OpenAI Agents SDK ≥ 0.3.3、LangChain / LangGraph（langchain-core ≥ 0.2.3，langgraph ≥ 1.0.3）、AgentScope 1.x ≥ 1.0.8 / 2.x ≥ 2.0.8、OpenAI SDK ≥ 1.26、MCP ≥ 1.19、Anthropic ≥ 0.51、LiteLLM ≥ 1.53.1（不含 Proxy）、Google ADK ≥ 1.23、Claude Agent SDK ≥ 0.1.48。
- Trace 主题须已关联 AgentObs 应用（由 `scripts/ensure_agent_application.py` 准备）。

## 安装来源

| 来源 | 说明 |
| --- | --- |
| PyPI（默认） | `pip install tencentcloud-agentobs-python-agent==<固定版本>`，版本固定在 `scripts/python_agent_integration.py` 的 `PACKAGE_VERSION` |
| 离线安装包 | `https://onesuite-pilot-1254139626.cos.ap-shanghai.myqcloud.com/agentobs-python-agent/latest/tencentcloud-agentobs-python-agent.tar.gz`，始终是最新版；Skill 先按同目录 `.sha256` 校验，再用 `pip --find-links wheels` 安装，**不执行包内 `install.sh`** |

PyPI 不可达或用户要求离线安装时使用 `--source offline`。第三方依赖（protobuf、wrapt、requests 等）仍从用户的 pip 源获取。

## 流程

1. `inspect`：只读检查 Python 版本、已识别框架、是否已安装探针。
2. `plan [--source pypi|offline]`：`pip --dry-run --report` 列出会被升级/降级的已有依赖（如 wrapt 2.x 会被降级），不写入任何文件。
3. 与 CLS 资源计划合并展示：安装目标、依赖变动、**无代码改动**、启动方式、内容采集范围。用户回复“确认接入”后执行资源计划与 `apply --yes`。
4. `local-verify`：用探针启动空脚本，读取 `AGENTOBS_STATUS_FILE` 确认探针可初始化。
5. 经用户确认后用 `run` 启动应用并执行一次无敏感测试，记录输出中的 `not_before_ms` 和 `instrumented_plugins`。
6. 按服务名查到 TraceID 后运行 `scripts/verify_agent_traces.py --integration python-agent`。

```bash
python <Skill目录>/scripts/python_agent_integration.py inspect --project-dir <项目>
python <Skill目录>/scripts/python_agent_integration.py plan  --project-dir <项目> [--source offline]
python <Skill目录>/scripts/python_agent_integration.py apply --project-dir <项目> [--source offline] --yes
python <Skill目录>/scripts/python_agent_integration.py local-verify --project-dir <项目> --region <Region> --topic-id <TopicID> --service-name <应用名> [--auth secret|api-key]
python <Skill目录>/scripts/python_agent_integration.py run --project-dir <项目> --region <Region> --topic-id <TopicID> --service-name <应用名> [--auth secret|api-key] [--api-key-stdin] [--network public|intranet] [--content-mode off] -- python app.py
```

## 凭证与配置

- 探针认 `CLS_REGION`、`CLS_TRACE_TOPIC_ID`、`OTEL_SERVICE_NAME`，鉴权用 `CLS_SECRET_ID/KEY` 或 `CLS_API_KEY`（二选一）。`run` 在内存中把 Skill 凭证映射为探针变量，不写入任何文件。
- 鉴权由 `--auth` 选择：`secret`（默认）把 `TENCENTCLOUD_SECRET_ID/KEY` 或 Skill 凭证文件映射为 `CLS_SECRET_ID/KEY`；`api-key` 从进程环境或 Skill 凭证文件读入 `CLS_API_KEY`，再写入探针进程，同时移除 SecretId/SecretKey。控制台生成的 AI 接入 prompt 携带 `鉴权方式：API Key` 与 `API Key` 时，先用 `--api-key-stdin` 保存到 Skill 凭证文件（0600）；不要把 API Key 写入项目代码、Shell 启动文件或日志。选择公网时会清除继承的 `CLS_NETWORK`。
- 用户自行长期运行（服务、容器、CI）时，在其部署环境中设置上述变量并用 `agentobs-instrument <原命令>` 启动；建议使用只有 `cls:PushLog` 权限的子账号。直接运行 `agentobs-instrument` 而不设置这些变量时，探针不启动并在 stderr 提示缺少哪一项。
- `api-key` 鉴权不做 STS 校验，真实可用性以 `local-verify` 和 `run` 后的 Trace 回读为准。
- macOS 上 `run` 默认设置 `no_proxy='*'`（gunicorn fork 兼容）；pip 子进程不继承云凭证。

## 内容采集

默认采集提示词、模型输出、工具参数与结果（`SPAN_ONLY`，单字段最多 32768 字符）。确认前必须展示采集范围；用户要求关闭时使用 `--content-mode off`（`NO_CONTENT`）。

## Trace 验证

- 有 agent 层（OpenAI Agents、LangGraph、AgentScope、Google ADK 等）：`entry → agent → step(react round_N) → …→ chat/tool`，step 下允许有 `chain` 等中间层。
- 只直接调用模型 SDK（OpenAI、Anthropic、LiteLLM）：只有 `chat` span，属正常结果。
- 必须匹配服务名并晚于本次 `run` 的 `not_before_ms`。

## 排查

- 诊断日志：`~/.agentobs/logs/agentobs-python-<进程号>.log`（可用 `AGENTOBS_LOG_DIR` 修改），启动摘要的 `plugins:` 一节列出各插件是否生效及原因；日志中的密钥显示为 `***`。
- 多进程服务器（gunicorn、uvicorn workers）、容器与 K8s 场景按探针用户文档设置；gevent 应用设置 `GEVENT_ENABLE=true`。
- 临时停用无需卸载：`AGENTOBS_ENABLED=false`。
