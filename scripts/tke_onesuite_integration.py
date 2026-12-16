#!/usr/bin/env python3
"""Generate and verify OneSuite-Pilot integration for AI Agents running in TKE.

The Skill never writes credentials into generated files and never applies
anything to the cluster. It produces an entrypoint, Dockerfile, Kubernetes
manifest and a Secret helper script; the user builds, applies and runs them.

Subcommands:
  plan     validate inputs and pin the OneSuite version (read-only)
  render   write the deployment files (requires --yes)
  inspect  read an existing Deployment with kubectl (read-only)
  verify   run onesuite-pilot doctor/status inside a Pod with kubectl exec
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from install_onesuite_pilot import (
    API_KEY_MIN_ONESUITE,
    AGENT_ID_PATTERN,
    _version_tuple,
    fetch_manifest,
    fetch_verified_package,
    https_get,
    INSTALLER_MAX_BYTES,
    INSTALLER_URL,
    read_agent_definitions,
    validate_region,
    validate_topic_id,
)
from progress import AGENT_OBSERVE_CONSOLE_URL, attach

SECRET_NAME = "agentobs-cls-credential"
DATA_DIR = "/home/appuser/.onesuite-pilot"
NAME_PATTERN = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")
HEALTH_PATTERN = re.compile(r"^/[A-Za-z0-9._~/-]*$")
IMAGE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}$")
UIN_PATTERN = re.compile(r"^[0-9]{5,20}$")
INSTALLER_FILE = "onesuite-installer.sh"

# Agent-specific container defaults. Agents without a profile need the user's
# start command and port; everything else is shared.
AGENT_PROFILES: Dict[str, Dict[str, Any]] = {
    "opencode": {
        "port": 4096,
        # opencode 强制 HTTP Basic Auth，K8s httpGet 探针无法携带鉴权，因此使用 TCP 探针。
        "health_path": None,
        "start_command": 'opencode serve --port "${AGENT_PORT}" --hostname 0.0.0.0',
        "prepare": [
            'mkdir -p "${HOME}/.config/opencode"',
            '[ -f "${HOME}/.config/opencode/opencode.json" ] || echo \'{}\' > "${HOME}/.config/opencode/opencode.json"',
        ],
        "image_check": 'grep -q "onesuite-pilot/plugins/opencode" "$HOME/.config/opencode/opencode.json"',
    },
}


def endpoint_for(region: str, network: str) -> str:
    suffix = "tencentyun" if network == "internal" else "tencentcs"
    return f"{region}.cls.{suffix}.com"


def build_plan(args: argparse.Namespace) -> Tuple[Dict[str, Any], bytes]:
    region = validate_region(args.region)
    topic_id = validate_topic_id(args.topic_id)
    agent = args.agent.strip().lower()
    if not AGENT_ID_PATTERN.fullmatch(agent):
        raise ValueError("Invalid OneSuite Agent ID")
    if not NAME_PATTERN.fullmatch(args.name) or not NAME_PATTERN.fullmatch(args.namespace):
        raise ValueError("--name and --namespace must be valid Kubernetes names")

    profile = AGENT_PROFILES.get(agent, {})
    port = args.port or profile.get("port")
    health_path = args.health_path if args.health_path is not None else profile.get("health_path")
    start_command = args.start_command or profile.get("start_command")
    missing: List[str] = []
    if not start_command:
        missing.append("start_command")
    if not port:
        missing.append("port")
    if start_command and ("\n" in start_command or "\r" in start_command):
        raise ValueError("--start-command must be a single line")
    if health_path and not HEALTH_PATTERN.fullmatch(health_path):
        raise ValueError("--health-path must be an absolute URL path")
    if port and not 1 <= int(port) <= 65535:
        raise ValueError("--port must be between 1 and 65535")
    for flag, value in (("--image", args.image), ("--base-image", args.base_image)):
        if value and not IMAGE_PATTERN.fullmatch(value):
            raise ValueError(f"{flag} must be an image reference without spaces or newlines")
    if args.uin and not UIN_PATTERN.fullmatch(args.uin):
        raise ValueError("--uin must be a numeric account UIN")
    if getattr(args, "yes", False):
        required = {"user_id": args.user_id, "image": args.image, "base_image": args.base_image}
        if args.auth == "uin":
            required["uin"] = args.uin
        missing.extend(name for name, value in required.items() if not value)

    manifest = fetch_manifest()
    version = str(manifest["version"])
    if args.auth == "api-key" and _version_tuple(version) < API_KEY_MIN_ONESUITE:
        raise RuntimeError("OneSuite-Pilot in the manifest does not support API Key (needs >= 1.2.12)")
    package = fetch_verified_package(manifest)
    agent_ids = sorted(
        str(item.get("id")) for item in read_agent_definitions(package) if isinstance(item.get("id"), str)
    )
    if agent not in agent_ids:
        raise ValueError(f"OneSuite {version} does not support Agent '{agent}'. Supported: {', '.join(agent_ids)}")
    installer = https_get(INSTALLER_URL, INSTALLER_MAX_BYTES, timeout=30.0)
    if not installer.startswith(b"#!") or b"\x00" in installer:
        raise RuntimeError("Downloaded installer is not a plain text script")
    installer_sha256 = hashlib.sha256(installer).hexdigest()
    published = manifest.get("sha256_installer_sh")
    if published and published != installer_sha256:
        raise RuntimeError("OneSuite installer SHA-256 does not match the manifest")

    risks = [
        "Skill 只生成文件，不访问集群写入；构建镜像、创建 Secret、kubectl apply 由你执行。",
        "凭证只经 Kubernetes Secret 以环境变量注入；镜像、entrypoint 和配置文件中只有占位凭证（--cls-uin 0）。",
        "Dockerfile 以 uid 1000、HOME=/home/appuser 运行 Agent，要求 readOnlyRootFilesystem: false；若原镜像的 Agent 二进制或配置在其他用户 HOME 下，请先调整。",
        "镜像中需要 bash、curl、npm 和 Node.js >= 18（OneSuite 安装器依赖），构建时会检查，缺失 curl/uid 1000 用户时按发行版自动补齐，不满足则构建失败。",
        "运行期接入在每次容器启动时下载 OneSuite 安装包（约 90 秒，需要访问 COS）；镜像接入在构建时完成，生产环境推荐镜像接入。",
        "安装器在生成文件时下载并固定 SHA-256，随镜像分发；安装包按版本 URL 下载并校验 SHA-256。",
        "verify 会在 Pod 内运行 onesuite-pilot doctor，向目标 Topic 写入一条探测日志。",
    ]
    if args.auth == "uin":
        risks.append("UIN 弱鉴权需在日志主题开启匿名上传，仅建议在可信网络中使用。")
    if agent == "opencode":
        risks.append("OpenCode HTTP 接口具备命令执行能力：Skill 不生成 Service，请在你自己的 Service/NetworkPolicy 中限制访问，生产环境设置 OPENCODE_SERVER_PASSWORD，不要通过 Ingress 暴露。")
    if agent not in AGENT_PROFILES:
        risks.append(f"{agent} 没有内置容器配置：启动命令、端口和健康检查由你提供，生成后请核对 entrypoint.sh 中的预置步骤。")

    return {
        "integration": "tke",
        "agent": agent,
        "mode": args.mode,
        "auth": args.auth,
        "region": region,
        "topic_id": topic_id,
        "network": args.network,
        "endpoint": endpoint_for(region, args.network),
        "namespace": args.namespace,
        "name": args.name,
        "image": args.image or "<AGENT_IMAGE>",
        "base_image": args.base_image or "<YOUR_AGENT_BASE_IMAGE>",
        "user_id": args.user_id or "<USER_ID>",
        "uin": args.uin or "<CLS_UIN>",
        "port": port,
        "health_path": health_path,
        "start_command": start_command,
        "missing": missing,
        "onesuite": {
            "version": version,
            "package_url": manifest["package_url_tar"],
            "package_sha256": manifest["sha256_tar"],
            "installer_url": INSTALLER_URL,
            "installer_sha256": installer_sha256,
            "installer_verification": "manifest" if published else "pinned_at_render_time",
        },
        "secret_name": SECRET_NAME if args.auth != "uin" else None,
        "risks": risks,
    }, installer


PLACEHOLDER_TOPIC = "00000000-0000-0000-0000-000000000000"


def render_install_script(plan: Dict[str, Any]) -> str:
    o = plan["onesuite"]
    q = shlex.quote
    prepare = "\n".join(AGENT_PROFILES.get(plan["agent"], {}).get("prepare", ["# 如目标 Agent 需要预置配置文件，在这里创建"]))
    return f"""#!/usr/bin/env bash
# Generated by tencentcloud-agentobs-skill. Installs OneSuite-Pilot {o['version']} for {plan['agent']}.
# Only placeholder credentials are written; at runtime the ONESUITE_PILOT_CLS_* environment
# variables from the Kubernetes Secret override them. --skip-cls-check is required because the
# placeholder endpoint cannot pass the installer's credential probe.
set -euo pipefail
: "${{HOME:=/home/appuser}}"
: "${{ONESUITE_PILOT_DATA_DIR:=${{HOME}}/.onesuite-pilot}}"
INSTALLER="$(dirname "$0")/{INSTALLER_FILE}"
INSTALLER_SHA256={q(o['installer_sha256'])}
PACKAGE_URL={q(o['package_url'])}
PACKAGE_SHA256={q(o['package_sha256'])}

sha256_of() {{
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | awk '{{print $1}}'
  else shasum -a 256 "$1" | awk '{{print $1}}'; fi
}}

# Agent 预置配置（插件注入要求配置文件已存在）
{prepare}

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
curl -fsSL --retry 3 --max-time 180 --proto '=https' -o "$work/onesuite-pilot.tar.gz" "$PACKAGE_URL"
if [ "$(sha256_of "$INSTALLER")" != "$INSTALLER_SHA256" ] ||
   [ "$(sha256_of "$work/onesuite-pilot.tar.gz")" != "$PACKAGE_SHA256" ]; then
  echo "[install-onesuite] SHA-256 mismatch" >&2
  exit 1
fi
bash "$INSTALLER" install --version {q(o['version'])} \\
  --package-url "file://$work/onesuite-pilot.tar.gz" \\
  --cls-endpoint placeholder.cls.tencentcs.com \\
  --cls-topic-id {PLACEHOLDER_TOPIC} \\
  --cls-uin 0 --skip-cls-check \\
  --user-id placeholder \\
  --data-dir "$ONESUITE_PILOT_DATA_DIR" \\
  --agents {q(plan['agent'])} --lang en 2>&1 | tail -20
test -x "$HOME/.local/bin/onesuite-pilot"
# 停止安装器拉起的服务并清理 PID 文件，由 entrypoint 统一启动（避免镜像中残留旧 PID）
"$HOME/.local/bin/onesuite-pilot" stop >/dev/null 2>&1 || true
rm -f "$ONESUITE_PILOT_DATA_DIR"/*.pid
"""


def render_entrypoint(plan: Dict[str, Any]) -> str:
    return f"""#!/usr/bin/env bash
# Generated by tencentcloud-agentobs-skill: {plan['agent']} with OneSuite-Pilot in TKE. No credentials inside.
set -uo pipefail
log() {{ echo "[entrypoint] $*"; }}

: "${{HOME:=/home/appuser}}"
: "${{ONESUITE_PILOT_DATA_DIR:=${{HOME}}/.onesuite-pilot}}"
: "${{AGENT_PORT:={plan['port'] or ''}}}"
export HOME ONESUITE_PILOT_DATA_DIR AGENT_PORT
PILOT_BIN="${{HOME}}/.local/bin/onesuite-pilot"

# 1) 退出时先停 Agent，再刷出并停止采集服务
shutdown() {{
  if [ -n "${{AGENT_PID:-}}" ]; then
    kill -TERM "${{AGENT_PID}}" 2>/dev/null
    wait "${{AGENT_PID}}" 2>/dev/null
  fi
  if [ -x "${{PILOT_BIN}}" ]; then
    "${{PILOT_BIN}}" restart >/dev/null 2>&1
    sleep 3
    "${{PILOT_BIN}}" stop >/dev/null 2>&1
  fi
  exit 0
}}
trap shutdown SIGTERM SIGINT

# 2) 镜像内未安装时运行期安装；失败不阻断 Agent 启动
if [ ! -x "${{PILOT_BIN}}" ]; then
  /install-onesuite.sh || log "onesuite-pilot install failed; agent starts without observability"
fi
if [ -x "${{PILOT_BIN}}" ]; then
  "${{PILOT_BIN}}" start
  "${{PILOT_BIN}}" doctor --no-write 2>&1 | tail -10
fi

# 3) 启动 Agent
log "starting {plan['agent']}"
{plan['start_command'] or '<START_COMMAND>'} &
AGENT_PID=$!
wait "${{AGENT_PID}}"
"""


def render_dockerfile(plan: Dict[str, Any]) -> str:
    body = f"""# Generated by tencentcloud-agentobs-skill ({plan['mode']} mode). No credentials inside.
FROM {plan['base_image']}

USER root
# curl 缺失时按发行版补装（Debian: apt-get / Alpine: apk）
RUN if command -v curl >/dev/null; then :; \\
   elif command -v apt-get >/dev/null; then \\
     apt-get update && apt-get install -y --no-install-recommends curl ca-certificates && rm -rf /var/lib/apt/lists/*; \\
   elif command -v apk >/dev/null; then \\
     apk add --no-cache curl ca-certificates; \\
   else \\
     echo "OneSuite-Pilot requires curl; install it in the base image" >&2; exit 1; \\
   fi
# 保证 uid 1000 有 passwd 条目（安装器会调用 whoami）
RUN if ! getent passwd 1000 >/dev/null; then \\
     if command -v adduser >/dev/null; then adduser -D -u 1000 appuser; \\
     elif command -v useradd >/dev/null; then useradd -m -u 1000 -d /home/appuser appuser; \\
     else echo "base image needs a uid-1000 user or adduser/useradd" >&2; exit 1; fi; \\
   fi; \\
   mkdir -p /home/appuser && chown -R 1000:1000 /home/appuser
# OneSuite 安装器依赖 bash、npm 和 Node.js >= 18
RUN command -v bash >/dev/null && command -v node >/dev/null && command -v npm >/dev/null \\
 && node -e 'process.exit(Number(process.versions.node.split(".")[0]) >= 18 ? 0 : 1)' \\
 || (echo "OneSuite-Pilot requires bash, npm, and Node.js >= 18 in the base image" >&2 && exit 1)
COPY --chown=1000:1000 {INSTALLER_FILE} /{INSTALLER_FILE}
COPY --chown=1000:1000 install-onesuite.sh /install-onesuite.sh
COPY --chown=1000:1000 entrypoint.sh /entrypoint.sh
RUN chmod +x /install-onesuite.sh /entrypoint.sh
USER 1000
ENV HOME=/home/appuser ONESUITE_PILOT_DATA_DIR={DATA_DIR}
WORKDIR /home/appuser
"""
    if plan["mode"] == "image":
        body += "\n# 构建阶段安装并注入插件，只写入占位凭证\nRUN /install-onesuite.sh\n"
        check = AGENT_PROFILES.get(plan["agent"], {}).get("image_check")
        if check:
            body += f"RUN {check}\n"
    return body + '\nENTRYPOINT ["/entrypoint.sh"]\n'


def yaml_str(value: Any) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def credential_env(plan: Dict[str, Any]) -> str:
    if plan["auth"] == "api-key":
        return f"""            - name: ONESUITE_PILOT_CLS_API_KEY
              valueFrom:
                secretKeyRef: {{ name: {SECRET_NAME}, key: apiKey }}"""
    if plan["auth"] == "secret":
        return f"""            - name: ONESUITE_PILOT_CLS_SECRET_ID
              valueFrom:
                secretKeyRef: {{ name: {SECRET_NAME}, key: secretId }}
            - name: ONESUITE_PILOT_CLS_SECRET_KEY
              valueFrom:
                secretKeyRef: {{ name: {SECRET_NAME}, key: secretKey }}"""
    return f"""            - name: ONESUITE_PILOT_CLS_UIN
              value: {yaml_str(plan['uin'])}"""


def render_manifest(plan: Dict[str, Any]) -> str:
    name = f"{plan['name']}"
    port = plan["port"]
    if plan["health_path"]:
        probe = f"httpGet: {{ path: {plan['health_path']}, port: {port} }}"
    else:
        probe = f"tcpSocket: {{ port: {port} }}"
    delay = 20 if plan["mode"] == "runtime" else 5
    return f"""# Generated by tencentcloud-agentobs-skill. Merge into your existing workload if one exists.
# One Pod per user is assumed; ONESUITE_PILOT_USER_ID must be the real business user ID.
# No Service is generated: expose the Agent with your own Service/NetworkPolicy.
# HOME is not mounted as emptyDir so files installed into the image stay visible.
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {name}
  namespace: {plan['namespace']}
  labels: {{ app: {name} }}
spec:
  replicas: 1
  selector:
    matchLabels: {{ app: {name} }}
  template:
    metadata:
      labels: {{ app: {name} }}
    spec:
      securityContext: {{ runAsUser: 1000, runAsGroup: 1000, fsGroup: 1000 }}
      terminationGracePeriodSeconds: 45
      containers:
        - name: agent
          image: {yaml_str(plan['image'])}
          securityContext: {{ readOnlyRootFilesystem: false, allowPrivilegeEscalation: false }}
          ports:
            - containerPort: {port}
          env:
            - name: HOME
              value: /home/appuser
            - name: ONESUITE_PILOT_DATA_DIR
              value: {DATA_DIR}
            - name: AGENT_PORT
              value: {yaml_str(port)}
            - name: ONESUITE_PILOT_USER_ID
              value: {yaml_str(plan['user_id'])}
            - name: ONESUITE_PILOT_SERVICE_NAME
              value: {yaml_str(plan['agent'])}
            - name: ONESUITE_PILOT_CLS_ENDPOINT
              value: {yaml_str(plan['endpoint'])}
            - name: ONESUITE_PILOT_CLS_TOPIC_ID
              value: {yaml_str(plan['topic_id'])}
{credential_env(plan)}
            - name: ONESUITE_PILOT_AUTO_UPDATE_ENABLED
              value: "false"
            - name: ONESUITE_PILOT_ENABLE_STATUS_BAR_APP
              value: "false"
          readinessProbe:
            {probe}
            initialDelaySeconds: {delay}
            periodSeconds: 10
            failureThreshold: 15
          resources:
            requests: {{ cpu: 300m, memory: 768Mi }}
            limits: {{ cpu: "2", memory: 2Gi }}
"""


def render_secret_script(plan: Dict[str, Any]) -> Optional[str]:
    if plan["auth"] == "uin":
        return None
    q = shlex.quote
    if plan["auth"] == "api-key":
        read = f"""SKILL_SCRIPTS={q(str(Path(__file__).resolve().parent))}
if command -v python3 >/dev/null && [ -f "$SKILL_SCRIPTS/credential_compat.py" ]; then
  python3 - "$SKILL_SCRIPTS" "$WORK/apiKey" <<'PY' || true
import sys
sys.path.insert(0, sys.argv[1])
from credential_compat import read_credential_file
value = read_credential_file().get("CLS_API_KEY", "").strip()
if value:
    open(sys.argv[2], "w").write(value)
PY
fi
if [ -s "$WORK/apiKey" ]; then
  echo "已从 Skill 凭证文件读取 CLS API Key（不显示）"
else
  printf 'CLS API Key（输入不显示）: '; IFS= read -rs VALUE; echo
  [ -n "$VALUE" ] || {{ echo "❌ API Key 不能为空" >&2; exit 1; }}
  printf '%s' "$VALUE" > "$WORK/apiKey"; unset VALUE
fi
FROM_FILES=(--from-file=apiKey="$WORK/apiKey")"""
    else:
        read = """echo "请输入仅有该日志主题 cls:UploadLog 权限的子账号密钥（输入不显示）"
printf 'SecretId: ';  IFS= read -rs SID;  echo
printf 'SecretKey: '; IFS= read -rs SKEY; echo
[ -n "$SID" ] && [ -n "$SKEY" ] || { echo "❌ SecretId 和 SecretKey 不能为空" >&2; exit 1; }
printf '%s' "$SID" > "$WORK/secretId"; printf '%s' "$SKEY" > "$WORK/secretKey"; unset SID SKEY
FROM_FILES=(--from-file=secretId="$WORK/secretId" --from-file=secretKey="$WORK/secretKey")"""
    return f"""#!/usr/bin/env bash
# Generated by tencentcloud-agentobs-skill. Creates/updates Secret {SECRET_NAME} without
# putting credentials in command-line arguments, files in this directory, or shell history.
# Usage: bash create-secret.sh [namespace]   (uses the current kubectl context)
set -euo pipefail
umask 077
NAMESPACE="${{1:-{plan['namespace']}}}"
[ -t 0 ] || {{ echo "请在交互式终端中运行" >&2; exit 1; }}
command -v kubectl >/dev/null || {{ echo "❌ 未找到 kubectl" >&2; exit 1; }}
echo "kubectl context: $(kubectl config current-context)   namespace: $NAMESPACE"
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT INT TERM
{read}
kubectl -n "$NAMESPACE" create secret generic {SECRET_NAME} "${{FROM_FILES[@]}}" \\
  --dry-run=client -o yaml | kubectl apply --server-side --force-conflicts --field-manager=agentobs-skill -f -
echo "✅ Secret {SECRET_NAME} 已创建/更新。请回到对话继续。"
"""


def render_readme(plan: Dict[str, Any], files: List[str]) -> str:
    image_step = (
        f"1. 用 `Dockerfile.agentobs` 构建镜像（构建阶段运行 `install-onesuite.sh` 完成安装，容器秒级启动），推送到 YAML 中的镜像地址 `{plan['image']}`。"
        if plan["mode"] == "image"
        else f"1. 用 `Dockerfile.agentobs` 在现有镜像上加入 `entrypoint.sh`、`install-onesuite.sh` 和已固定哈希的 `onesuite-installer.sh`（容器启动时安装 OneSuite，约 90 秒），推送到 YAML 中的镜像地址 `{plan['image']}`。"
    )
    secret_step = (
        "2. 运行 `bash create-secret.sh` 创建凭证 Secret（API Key/密钥只在你的终端输入或从 Skill 凭证文件读取）。"
        if plan["auth"] != "uin"
        else "2. 在日志主题开启匿名上传（YAML 中已填入 UIN）。"
    )
    return f"""# TKE 接入 Agent 可观测（{plan['agent']}，{'镜像接入' if plan['mode'] == 'image' else '运行期接入'}）

- OneSuite-Pilot：{plan['onesuite']['version']}（安装器与安装包 SHA-256 已固定）
- 上报：`{plan['endpoint']}` → Topic `{plan['topic_id']}`，鉴权：{plan['auth']}
- 生成文件：{', '.join(f'`{item}`' for item in files)}

{image_step}
{secret_step}
3. 已有工作负载时把 YAML 中的 env、securityContext 等合并进去；没有时检查 `ONESUITE_PILOT_USER_ID`、端口和健康检查后执行 `kubectl apply -f k8s/agentobs-deployment.yaml`。Skill 不生成 Service，访问入口请用你自己的 Service/NetworkPolicy 并限制范围。
4. Pod 就绪后回到对话，Skill 用 `kubectl exec` 运行 `onesuite-pilot doctor` 和 `status` 自检，再请你发起一次测试对话并回查 Trace。

所有文件都不含密钥；镜像内只写入占位凭证，运行期由 Secret 环境变量覆盖。
"""


def write_files(plan: Dict[str, Any], installer: bytes, out_dir: Path, force: bool) -> List[str]:
    files: Dict[str, str] = {
        INSTALLER_FILE: installer.decode("utf-8"),
        "install-onesuite.sh": render_install_script(plan),
        "entrypoint.sh": render_entrypoint(plan),
        "Dockerfile.agentobs": render_dockerfile(plan),
        "k8s/agentobs-deployment.yaml": render_manifest(plan),
    }
    secret = render_secret_script(plan)
    if secret:
        files["create-secret.sh"] = secret
    files["README.agentobs.md"] = render_readme(plan, sorted(files))
    conflicts = [name for name, body in files.items() if (out_dir / name).exists() and (out_dir / name).read_text() != body]
    if conflicts and not force:
        raise FileExistsError(f"Refusing to overwrite: {', '.join(conflicts)} (use --force)")
    for name, body in files.items():
        path = out_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755 if name.endswith(".sh") else 0o644)
    return sorted(files)


def kubectl(args: List[str], timeout: float = 60.0) -> subprocess.CompletedProcess:
    if not shutil.which("kubectl"):
        raise RuntimeError("kubectl not found")
    return subprocess.run(["kubectl", *args], capture_output=True, text=True, timeout=timeout)


def inspect_workload(namespace: str, name: str) -> Dict[str, Any]:
    result = kubectl(["-n", namespace, "get", "deployment", name, "-o", "json"])
    if result.returncode != 0:
        return {"status": "not_found", "error": result.stderr.strip()[:300]}
    try:
        spec = json.loads(result.stdout)["spec"]["template"]["spec"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        return {"status": "unreadable", "error": f"unexpected kubectl output: {exc}"}
    pod_sc = spec.get("securityContext") or {}
    containers = []
    for item in spec.get("containers", []):
        sc = item.get("securityContext") or {}
        env_names = sorted(e.get("name") for e in item.get("env", []) if str(e.get("name", "")).startswith("ONESUITE_PILOT_"))
        containers.append({
            "name": item.get("name"),
            "image": item.get("image"),
            "run_as_user": sc.get("runAsUser", pod_sc.get("runAsUser")),
            "read_only_root_fs": bool(sc.get("readOnlyRootFilesystem")),
            "onesuite_env": env_names,
            "already_integrated": bool(env_names),
        })
    findings = []
    for item in containers:
        if item["run_as_user"] in (None, 0):
            findings.append(f"{item['name']}: 未确认以非 root 运行")
        if item["read_only_root_fs"]:
            findings.append(f"{item['name']}: readOnlyRootFilesystem=true，运行期接入不可用，请改用镜像接入并挂载可写数据目录")
    return {"status": "found", "containers": containers, "findings": findings}


def parse_checks(text: str) -> Dict[str, List[str]]:
    passed = [line.strip() for line in text.splitlines() if line.strip().startswith("✅")]
    failed = [line.strip() for line in text.splitlines() if line.strip().startswith("❌")]
    return {"passed": passed, "failed": failed}


def verify_pod(namespace: str, pod: Optional[str], selector: Optional[str], container: Optional[str], no_write: bool) -> Dict[str, Any]:
    if not pod:
        found = kubectl(["-n", namespace, "get", "pod", "-l", selector or "", "--field-selector=status.phase=Running",
                         "--sort-by=.metadata.creationTimestamp", "-o", "jsonpath={.items[-1:].metadata.name}"])
        pod = found.stdout.strip()
        if found.returncode != 0 or not pod:
            return {"status": "pod_not_found", "error": found.stderr.strip()[:300]}
    base = ["-n", namespace, "exec", pod] + (["-c", container] if container else []) + ["--", "bash", "-c"]
    doctor_cmd = '$HOME/.local/bin/onesuite-pilot doctor' + (" --no-write" if no_write else "")
    doctor = kubectl(base + [doctor_cmd], timeout=120)
    status = kubectl(base + ['$HOME/.local/bin/onesuite-pilot status'], timeout=60)
    doctor_checks = parse_checks(doctor.stdout + doctor.stderr)
    running = "is running" in status.stdout
    ok = doctor.returncode == 0 and not doctor_checks["failed"] and running
    return {
        "status": "pipeline_ok" if ok else "pipeline_failed",
        "pod": pod,
        "doctor": doctor_checks,
        "service_running": running,
        "status_summary": [line.strip() for line in status.stdout.splitlines() if line.strip()][:8],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "render"):
        p = sub.add_parser(name)
        p.add_argument("--agent", required=True, help="OneSuite Agent ID, e.g. opencode")
        p.add_argument("--mode", choices=("runtime", "image"), default="runtime")
        p.add_argument("--auth", choices=("api-key", "secret", "uin"), default="api-key")
        p.add_argument("--region", required=True)
        p.add_argument("--topic-id", required=True)
        p.add_argument("--network", choices=("internal", "public"), default="internal")
        p.add_argument("--namespace", default="default")
        p.add_argument("--name", default="ai-agent")
        p.add_argument("--image")
        p.add_argument("--base-image")
        p.add_argument("--user-id")
        p.add_argument("--uin", help="Account UIN, only for --auth uin")
        p.add_argument("--port", type=int)
        p.add_argument("--health-path")
        p.add_argument("--start-command")
        if name == "render":
            p.add_argument("--output-dir", default="agentobs-tke")
            p.add_argument("--yes", action="store_true")
            p.add_argument("--force", action="store_true")
    p = sub.add_parser("inspect")
    p.add_argument("--namespace", required=True)
    p.add_argument("--name", required=True)
    p = sub.add_parser("verify")
    p.add_argument("--namespace", required=True)
    p.add_argument("--pod")
    p.add_argument("--selector")
    p.add_argument("--container")
    p.add_argument("--no-write", action="store_true")
    args = parser.parse_args()

    try:
        if args.command in ("plan", "render"):
            plan, installer = build_plan(args)
            if plan["missing"]:
                result = attach({"status": "needs_input", "plan": plan}, phase="tke_plan", status="needs_input",
                                next_action="补充 " + "、".join(plan["missing"]) + "（容器启动命令、端口、业务用户 ID、镜像地址或 UIN）")
            elif args.command == "plan" or not args.yes:
                result = attach({"status": "plan_ready", "plan": plan}, phase="tke_plan", status="awaiting_confirmation",
                                requires_user_confirmation=True,
                                next_action="展示版本、鉴权、生成文件和 risks，用户确认后运行 render --yes")
            else:
                out_dir = Path(args.output_dir).expanduser().resolve()
                files = write_files(plan, installer, out_dir, args.force)
                result = attach({"status": "user_action_required", "output_dir": str(out_dir), "files": files, "plan": plan},
                                phase="tke_render", status="user_action_required",
                                next_action="用户按 README.agentobs.md 构建镜像、创建 Secret 并 kubectl apply，完成后运行 verify",
                                expected_result="Pod 就绪且 onesuite-pilot doctor 全部通过")
        elif args.command == "inspect":
            result = inspect_workload(args.namespace, args.name)
        else:
            if not args.pod and not args.selector:
                raise ValueError("verify needs --pod or --selector")
            result = verify_pod(args.namespace, args.pod, args.selector, args.container, args.no_write)
            if result["status"] == "pipeline_ok":
                result["next_action"] = "请在该 Agent 中完成一次无敏感测试对话，再用 verify_agent_traces.py 回查 Trace"
                result["console"] = AGENT_OBSERVE_CONSOLE_URL
    except (ValueError, RuntimeError, FileExistsError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False, indent=2))
        sys.exit(2)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
