# TKE / Kubernetes 中的 AI Agent 接入

适用于在腾讯云 TKE（或其他 Kubernetes 集群）中以容器运行的 AI Agent（例如 OpenCode 服务端），通过 OneSuite-Pilot 采集并上报到 Agent 可观测。官方说明见 [在 TKE 中接入 AI Agent](https://cloud.tencent.com/document/product/614/138187)。

框架 SDK 和 Python 探针在容器中按各自流程接入（改代码或启动命令后重新构建镜像），不走本文件。

## 分工

| Skill 做 | 用户做 |
| --- | --- |
| 校验参数，固定 OneSuite 版本、安装器和安装包的 SHA-256 | 构建并推送镜像 |
| 生成 `onesuite-installer.sh`（已校验的安装器）、`install-onesuite.sh`、`entrypoint.sh`、`Dockerfile.agentobs`、`k8s/agentobs-deployment.yaml`、`create-secret.sh`、`README.agentobs.md` | 运行 `create-secret.sh` 创建凭证 Secret |
| 只读检查已有 Deployment（`inspect`） | `kubectl apply` 部署 |
| Pod 内运行 `onesuite-pilot doctor/status`（`verify`），回查 Trace | 发起一次无敏感测试对话 |

Skill 不向集群写入任何资源，不在本机运行 OneSuite 安装器，生成的文件里没有密钥。

## 两种接入方式

| 方式 | 安装时机 | 启动耗时 | 适用 |
| --- | --- | --- | --- |
| 运行期接入（`--mode runtime`，默认） | 每次容器启动时由 `entrypoint.sh` 调用 `install-onesuite.sh` | 约 90 秒，需要访问 COS | 快速验证；要求 `readOnlyRootFilesystem: false` |
| 镜像接入（`--mode image`） | 构建镜像时 `RUN /install-onesuite.sh` | 秒级 | 生产环境推荐；Pod 无需访问 COS |

两种方式都只在安装时写入占位凭证（`placeholder.cls.tencentcs.com`、全 0 Topic、`--cls-uin 0`）并加 `--skip-cls-check`：占位 Endpoint 无法通过安装器的凭证探测，不加该参数安装会中止。运行期由 Pod 环境变量 `ONESUITE_PILOT_CLS_*` 覆盖占位配置（环境变量优先于 `config.json`）。

## 鉴权

| `--auth` | Pod 环境变量 | 来源 |
| --- | --- | --- |
| `api-key`（默认） | `ONESUITE_PILOT_CLS_API_KEY` | Secret `agentobs-cls-credential` 的 `apiKey`；要求 OneSuite ≥ 1.2.12 |
| `secret` | `ONESUITE_PILOT_CLS_SECRET_ID` / `ONESUITE_PILOT_CLS_SECRET_KEY` | 同一 Secret 的 `secretId` / `secretKey`；建议只授予该 Topic `cls:UploadLog` 权限的子账号 |
| `uin` | `ONESUITE_PILOT_CLS_UIN` | `--uin` 传入的账号 UIN，写入 YAML；日志主题需开启匿名上传，仅建议在可信网络使用 |

鉴权优先级：API Key > SecretId/SecretKey > UIN，因此占位的 `uin=0` 会被真实凭证覆盖。`create-secret.sh` 优先用 Skill 的凭证解析器读取已保存的 API Key，否则在终端隐藏输入；凭证经临时文件以 `--from-file` 传给 `kubectl`，并用 `kubectl apply --server-side` 写入，不进入命令行参数、shell 历史或 `last-applied-configuration` 注解。

## 网络

- 集群与 CLS 同地域：`--network internal`（默认），Endpoint 为 `<region>.cls.tencentyun.com`。
- 跨地域或集群不在腾讯云：`--network public`，Endpoint 为 `<region>.cls.tencentcs.com`。

## 流程

```bash
# 1. 计划（只读）：校验参数、版本与 Agent 支持情况
python <Skill目录>/scripts/tke_onesuite_integration.py plan --agent opencode --region <Region> --topic-id <TopicID> [--mode image] [--auth api-key]

# 2. 用户确认后生成文件（默认输出到 ./agentobs-tke）
python <Skill目录>/scripts/tke_onesuite_integration.py render --yes --agent opencode --region <Region> --topic-id <TopicID> \
  --user-id <业务用户ID> --image <镜像地址> --base-image <现有Agent镜像> [--namespace <ns>] [--name <名称>]

# 可选：只读检查已有 Deployment（root 运行、只读根文件系统、是否已接入）
python <Skill目录>/scripts/tke_onesuite_integration.py inspect --namespace <ns> --name <Deployment>

# 3. 用户构建镜像、创建 Secret、kubectl apply 后：Pod 内自检
python <Skill目录>/scripts/tke_onesuite_integration.py verify --namespace <ns> --selector app=<名称>
```

- 资源准备与本机接入相同：先确保 Agent 应用、日志集和 Trace Topic 存在（`ensure_agent_application.py`）。
- `plan` 返回 `needs_input` 时，补充目标 Agent 在容器中的启动命令（`--start-command`）和端口（`--port`）；只有 OpenCode 内置了容器配置（端口 4096，健康检查用 TCP 探针——opencode 强制 HTTP Basic Auth，K8s `httpGet` 无法携带鉴权）。`render --yes` 还要求 `--user-id`、`--image`、`--base-image`，UIN 鉴权要求 `--uin`，缺少时返回 `needs_input`，不生成带占位符的文件。
- `--base-image` 必须提供 bash、npm 和 Node.js ≥ 18；curl 和 uid 1000 用户由生成的 Dockerfile 按发行版自动补齐。opencode 官方镜像 `ghcr.io/anomalyco/opencode` 是 Alpine、不含 bash/node/npm，需先自建基础镜像，例如 `FROM ghcr.io/anomalyco/opencode:2.0.0` + `RUN apk add --no-cache bash nodejs npm`。
- `plan` 的 `risks` 必须原样展示给用户，用户确认后才运行 `render --yes`。
- 已有 Deployment 时，生成的 YAML 只作为合并参考，不要让用户直接覆盖现有工作负载。Skill 不生成 Service，访问入口由用户自己的 Service/NetworkPolicy 控制。
- 用户要求检查已有 TKE 接入时（intake 返回 `ready_for_existing_diagnosis` 且 `deployment: "tke"`），只运行 `inspect` 和 `verify`，不检查本机 OneSuite 配置。
- `verify` 只选择 Running 状态中最新的 Pod，运行 `onesuite-pilot doctor`（会向 Topic 写入一条探测日志，可加 `--no-write` 跳过）和 `status`。返回 `pipeline_ok` 后，请用户在该 Agent 中完成一次测试对话，再运行 `verify_agent_traces.py --integration <Agent> --topic <TopicID> --region <Region>` 回查。回查需要 SecretId/SecretKey；只有 API Key 时，请用户在控制台「调用链」页查看。

## 安全要求

- 容器以非 root（uid 1000）、`HOME=/home/appuser` 运行，根文件系统可写（`readOnlyRootFilesystem: false`）。YAML 不在 HOME 挂载 emptyDir，避免遮住镜像中已安装的 OneSuite 和插件配置；原镜像 Agent 装在其他用户 HOME 下时需先调整 Dockerfile。
- `ONESUITE_PILOT_AUTO_UPDATE_ENABLED=false`、`ONESUITE_PILOT_ENABLE_STATUS_BAR_APP=false`。
- `entrypoint.sh` 先注册退出处理：收到 SIGTERM 时先停止 Agent，再 `onesuite-pilot restart` 刷出缓冲区并 `stop`；`terminationGracePeriodSeconds: 45`。不使用 preStop，避免采集服务先于 Agent 退出。
- `install-onesuite.sh` 安装后停止安装器拉起的服务并清理 PID 文件，统一由 entrypoint 启动，避免镜像中残留旧 PID。
- 一个 Pod 对应一个业务用户，`ONESUITE_PILOT_USER_ID` 填真实用户 ID。
- 官方安装器没有按版本归档：`render` 时下载并固定 SHA-256，作为 `onesuite-installer.sh` 随镜像分发，容器启动时不再下载安装器；安装包按版本 URL 下载并校验 SHA-256。
- Dockerfile 在构建时检查 bash、npm 和 Node.js ≥ 18，不满足则构建失败；curl 缺失时按发行版自动补装（apt-get / apk），uid 1000 无 passwd 条目时自动创建。
- OpenCode HTTP 接口具备命令执行能力：限制 Service/NetworkPolicy 访问范围，生产环境设置 `OPENCODE_SERVER_PASSWORD`，不要通过 Ingress 暴露。
