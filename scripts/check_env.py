#!/usr/bin/env python3
"""Report CLS environment-variable presence without exposing values."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from credential_compat import (
    CredentialConfigurationError,
    credential_file_path,
    resolve_api_key,
    resolve_credential_pair,
)
from integration_catalog import (
    ALL_INTEGRATIONS,
    FRAMEWORK_SDK_INTEGRATIONS,
    ONESUITE_AGENT_INTEGRATIONS,
    display_name,
)

CREDENTIAL_KEYS = ("TENCENTCLOUD_SECRET_ID", "TENCENTCLOUD_SECRET_KEY")
INCOMPLETE_CREDENTIALS = 3
MISSING_CREDENTIALS = 4
MISSING_CONFIGURATION = 8
REGION_PATTERN = re.compile(r"^[a-z]{2}-[a-z0-9-]+$")

CREDENTIAL_GUIDE_URL = "https://console.cloud.tencent.com/cam/capi"
CREDENTIAL_DOC_URL = "https://cloud.tencent.com/document/product/598/40488"

RELOAD_ACTIONS = {
    "terminal": "在启动 Skill 的同一终端设置完整凭证后重新运行 Skill；不要在另一个 Terminal 设置后回到已运行的桌面 Agent。",
    "ide": "在本机创建或修正 Skill 专属凭证文件后直接重新运行检查；不需要把凭证写入 Shell 启动文件或重启桌面 Agent。",
    "container": "使用已配置变量重新创建容器，然后在新容器进程中复检。",
    "ci": "重新运行已注入这些 Secrets 的 CI Job。",
    "unknown": "在本机创建 Skill 专属凭证文件，或确认 Skill 由已注入凭证的同一终端启动后重新检查。",
}


def pyproject_name(path: Path) -> Optional[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    section = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            continue
        if section in ("project", "tool.poetry"):
            match = re.match(r'''name\s*=\s*["']([^"']+)["']''', line)
            if match:
                return match.group(1).strip()
    return None


def infer_runtime(project_dir: Path) -> Optional[str]:
    python_markers = any(
        (project_dir / name).exists()
        for name in ("pyproject.toml", "requirements.txt", "setup.py")
    ) or any(project_dir.glob("*.py"))
    typescript_markers = (project_dir / "package.json").exists() or any(
        any(project_dir.glob(pattern))
        for pattern in ("*.ts", "*.tsx", "*.js", "*.mjs")
    )
    if python_markers and not typescript_markers:
        return "python"
    if typescript_markers and not python_markers:
        return "typescript"
    return None


def infer_service_name(project_dir: Path) -> str:
    package_json = project_dir / "package.json"
    if package_json.exists():
        try:
            name = json.loads(package_json.read_text(encoding="utf-8")).get("name")
            if isinstance(name, str) and name.strip():
                return name.strip()
        except (OSError, json.JSONDecodeError):
            pass

    pyproject = project_dir / "pyproject.toml"
    name = pyproject_name(pyproject) if pyproject.exists() else None
    if name:
        return name
    return project_dir.name or "my-llm-app"


def resolve_region(prompt_region: str, env_region: Optional[str]) -> str:
    prompt_region = prompt_region.strip().lower()
    if not REGION_PATTERN.fullmatch(prompt_region):
        raise ValueError("Invalid CLS Region format")
    return prompt_region


API_KEY_GUIDE_URL = "https://console.cloud.tencent.com/cls/agent/observe"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Check CLS process environment without displaying values"
    )
    parser.add_argument(
        "--integration",
        choices=ALL_INTEGRATIONS,
        required=True,
    )
    parser.add_argument("--region", required=True, help="Region from the user prompt")
    parser.add_argument("--project-dir", default=".")
    parser.add_argument("--runtime", choices=("python", "typescript"))
    parser.add_argument("--temporary-credential", action="store_true")
    parser.add_argument("--auth", choices=("secret", "api-key"), default="api-key")
    parser.add_argument("--api-key", help="Prompt-provided CLS API Key; never printed")
    parser.add_argument("--api-key-stdin", action="store_true", help="Read the CLS API Key from stdin and store it in the Skill credential file")
    parser.add_argument("--configured-recheck", action="store_true")
    parser.add_argument(
        "--host-mode",
        choices=("terminal", "ide", "container", "ci", "unknown"),
        default="unknown",
    )
    args = parser.parse_args()
    from credential_compat import persist_api_key_from_args

    persist_api_key_from_args(args, parser)

    if args.integration != "langfuse" and args.runtime:
        parser.error("--runtime is only valid when --integration=langfuse")
    if args.api_key and args.auth != "api-key":
        parser.error("--api-key is only valid when --auth=api-key")

    project_dir = Path(args.project_dir).expanduser().resolve()
    if args.integration == "langfuse" and not args.runtime:
        args.runtime = infer_runtime(project_dir)
        if not args.runtime:
            parser.error(
                "Unable to infer Langfuse runtime; provide --runtime python or typescript"
            )

    try:
        region = resolve_region(args.region, os.environ.get("CLS_DEFAULT_REGION"))
    except ValueError as exc:
        print(f"CLS_CONFIGURATION: invalid ({exc})")
        raise SystemExit(MISSING_CONFIGURATION)

    resolved_secret_id = ""
    resolved_secret_key = ""
    resolved_api_key = ""
    try:
        if args.auth == "api-key":
            if args.api_key:
                credential_source = "request-provided API Key"
                resolved_api_key = args.api_key
            else:
                resolved_api_key, credential_source = resolve_api_key()
        else:
            resolved_secret_id, resolved_secret_key, credential_source = resolve_credential_pair(args.integration)
        credentials_ready = True
        credential_error = None
    except CredentialConfigurationError as exc:
        credential_source = "invalid or missing"
        credentials_ready = False
        credential_error = str(exc)

    print(f"CLS_INTEGRATION: {args.integration}")
    print(f"CLS_REGION_SOURCE: prompt ({region})")
    print(f"PYTHON_EXECUTABLE: {sys.executable}")
    try:
        from check_sdk_capabilities import inspect_capabilities

        sdk_capabilities = inspect_capabilities()
        print(f"SDK_CAPABILITY_STATUS: {sdk_capabilities['status']}")
        print(f"SDK_RESOURCE_CLIENT: {sdk_capabilities['resource_client_mode']}")
        print(f"SDK_TRACE_QUERY_CLIENT: {sdk_capabilities['trace_query_client_mode']}")
    except ImportError:
        print("SDK_CAPABILITY_STATUS: unavailable")
    env_region = os.environ.get("CLS_DEFAULT_REGION", "").strip().lower()
    if env_region and env_region != region:
        print(f"CLS_ENV_REGION_IGNORED: {env_region}")
    if args.integration == "langfuse":
        print(f"CLS_RUNTIME: {args.runtime}")
        configured_service = os.environ.get("SERVICE_NAME", "").strip()
        if configured_service:
            print(f"SERVICE_NAME: configured ({configured_service})")
        else:
            print(f"SERVICE_NAME: auto ({infer_service_name(project_dir)})")
    elif args.integration == "dsh":
        print("CLS_RUNTIME: deepseek-harness")
        print("TARGET_AGENT: deepseek-harness")
        print("DSH_DETECTOR: scripts/detect-dsh.sh")
    elif args.integration in FRAMEWORK_SDK_INTEGRATIONS:
        print("CLS_RUNTIME: java-framework-sdk" if args.integration in {"agentscope-java", "springai-java"} else "CLS_RUNTIME: go-framework-sdk" if args.integration == "eino-go" else "CLS_RUNTIME: python-agent-probe" if args.integration == "python-agent" else "CLS_RUNTIME: node-pi-sdk" if args.integration == "pi-sdk" else "CLS_RUNTIME: python-framework-sdk")
        print(f"TARGET_AGENT: {args.integration}")
        print(f"TARGET_AGENT_DISPLAY: {display_name(args.integration)}")
        sdk_mapping = (
            "CLS_API_KEY -> CLS_API_KEY"
            if args.auth == "api-key"
            else (
                "TENCENTCLOUD_SECRET_ID/KEY or Skill credential file -> Config.SecretID/SecretKey"
                if args.integration == "eino-go"
                else "Skill credential file -> CLS_SECRET_ID/KEY"
                if args.integration in {"agentscope-java", "springai-java"}
                else "TENCENTCLOUD_SECRET_ID/KEY -> CLS_SECRET_ID/KEY"
            )
        )
        print(f"SDK_CREDENTIAL_MAPPING: {sdk_mapping}")
    else:
        print("CLS_RUNTIME: onesuite-pilot")
        if args.integration == "agent":
            print("TARGET_AGENT: onesuite-auto-detect-all")
            print("AGENT_SELECTION_POLICY: preserve-existing-enabled-state")
        elif args.integration in ONESUITE_AGENT_INTEGRATIONS:
            print(f"TARGET_AGENT: {args.integration}")
            print(f"TARGET_AGENT_DISPLAY: {display_name(args.integration)}")
            print("AGENT_SELECTION_POLICY: explicit-target-preserve-others")

    if args.auth == "api-key":
        visible_keys = ("CLS_API_KEY",)
    elif args.integration == "dsh":
        visible_keys = CREDENTIAL_KEYS + ("CLS_SECRET_ID", "CLS_SECRET_KEY")
    else:
        visible_keys = CREDENTIAL_KEYS
    resolved_presence = {
        "TENCENTCLOUD_SECRET_ID": bool(resolved_secret_id),
        "TENCENTCLOUD_SECRET_KEY": bool(resolved_secret_key),
        "CLS_API_KEY": bool(resolved_api_key),
    }
    for key in visible_keys:
        configured = resolved_presence.get(key, bool(os.environ.get(key)))
        print(f"{key}: {'configured' if configured else 'missing'}")

    if args.temporary_credential:
        print(
            "TENCENTCLOUD_TOKEN: "
            f"{'configured' if os.environ.get('TENCENTCLOUD_TOKEN') else 'missing'}"
        )

    if not credentials_ready:
        api_key_auth = args.auth == "api-key"
        print(f"CLS_CREDENTIAL_SOURCE: {credential_source}")
        print(f"CLS_CREDENTIAL_FILE: {credential_file_path()}")
        if api_key_auth:
            print(f"CLS_CREDENTIAL_GUIDE_URL: {API_KEY_GUIDE_URL}")
            print(
                "CLS_CREDENTIAL_GUIDE: "
                f"[打开 Agent 可观测控制台，在已有应用「系统设置 → API Key」中创建或复制 Key]({API_KEY_GUIDE_URL})"
            )
            print(
                "CLS_CREDENTIAL_NOTE: API Key 只用于数据上报；若还没有 Agent 应用/Trace Topic，"
                "需先用 SecretId/SecretKey 建资源，或从控制台 AI 接入 prompt 获取日志主题 ID 跳过建资源。"
            )
        else:
            print(f"CLS_CREDENTIAL_GUIDE_URL: {CREDENTIAL_GUIDE_URL}")
            print(f"CLS_CREDENTIAL_DOC_URL: {CREDENTIAL_DOC_URL}")
            print(
                "CLS_CREDENTIAL_GUIDE: "
                f"[打开腾讯云 API 密钥管理（CAM）]({CREDENTIAL_GUIDE_URL})"
            )
        print("CLS_PROGRESS_COMPLETED: 已识别接入方式和 Region")
        print("CLS_PROGRESS_COMPLETED: 已检查当前进程和 Skill 专属凭证文件")
        print(
            "CLS_PROGRESS_BLOCKED: 尚未进行凭证有效性校验，也未执行 CLS 资源操作或本机接入安装"
        )
        print("CLS_USER_ACTIONS:")
        print(
            "1. 打开上方 Agent 可观测控制台链接，获取 CLS API Key；也可以直接在对话中提供，Skill 会保存到专属凭证文件。"
            if api_key_auth
            else "1. 打开上方 CAM 链接并获取 SecretId、SecretKey。"
        )
        permission_hint = (
            "并将 ACL 限制为当前用户、SYSTEM 和 Administrators"
            if os.name == "nt"
            else "并设置权限为 0600 或 0400"
        )
        print(
            f"2. 创建 {credential_file_path()}，填写一行 CLS_API_KEY，{permission_hint}。"
            if api_key_auth
            else f"2. 创建 {credential_file_path()}，填写下面两项凭证，{permission_hint}。"
        )
        print("3. 完成后回复：已完成凭证配置，请重新检查")
        print("CLS_AFTER_USER_ACTIONS:")
        print(
            "1. 我会重新读取凭证文件，并通过 SDK/探针初始化校验 API Key。"
            if api_key_auth
            else "1. 我会重新读取凭证文件并执行 STS 身份校验。"
        )
        print("2. 校验通过后，我会生成 CLS 资源计划并等待你的确认。")
        if api_key_auth:
            print("CLS_CREDENTIAL_TEMPLATE: CLS_API_KEY=<你的 CLS API Key>")
        else:
            print(f"CLS_CREDENTIAL_TEMPLATE: TENCENTCLOUD_SECRET_ID=<你的 SecretId>")
            print(f"CLS_CREDENTIAL_TEMPLATE: TENCENTCLOUD_SECRET_KEY=<你的 SecretKey>")
            if args.integration not in ONESUITE_AGENT_INTEGRATIONS and args.integration != "agent":
                print("CLS_CREDENTIAL_TEMPLATE: CLS_API_KEY=<你的 CLS API Key>（与 SecretId/SecretKey 二选一）")
        print("CLS_NEXT_STEPS:")
        print(
            "1. 在 AgentObs / CLS 控制台获取 CLS API Key。"
            if api_key_auth
            else "1. 打开上方 CAM 链接，查看或创建 SecretId、SecretKey。"
        )
        print(
            f"2. 在本机创建 {credential_file_path()} 并填写一行 CLS_API_KEY。"
            if api_key_auth
            else f"2. 在本机创建 {credential_file_path()} 并填写两项 TENCENTCLOUD 凭证。"
        )
        print(
            "3. "
            + (
                "将文件 ACL 限制为当前用户、SYSTEM 和 Administrators"
                if os.name == "nt"
                else "将文件权限设置为 0600 或 0400"
            )
            + "，不要把真实值发送到聊天中。"
        )
        print("4. 完成后回复：已完成凭证配置，请重新检查")
        if args.configured_recheck:
            print("CLS_ENV_STATUS: ENV_NOT_VISIBLE")
            print(
                "CLS_ENV_DIAGNOSIS: 当前进程没有读取到一组完整凭证；"
                "这不代表 AK/SK 已经过校验或密钥错误。"
            )
            print(f"CLS_ENV_NEXT_ACTION: {RELOAD_ACTIONS[args.host_mode]}")
        print(f"CLS_CREDENTIAL_DIAGNOSIS: {credential_error}")
        raise SystemExit(MISSING_CREDENTIALS)
    if args.temporary_credential and not os.environ.get("TENCENTCLOUD_TOKEN"):
        print("CLS_CREDENTIAL_SOURCE: invalid missing temporary token")
        raise SystemExit(INCOMPLETE_CREDENTIALS)

    print(f"CLS_CREDENTIAL_SOURCE: {credential_source}")
    print("CLS_CONFIGURATION: complete")
    print("CLS_ENV_STATUS: READY")
    print("CLS_PROGRESS_COMPLETED: 已完成接入方式、Region 和凭证可见性检查")
    if args.auth == "api-key":
        try:
            resolve_credential_pair(args.integration if args.integration == "dsh" else None)
            cloud_api_ready = True
        except CredentialConfigurationError:
            cloud_api_ready = False
        print(f"CLOUD_API_CREDENTIALS: {'configured' if cloud_api_ready else 'missing'}")
        if cloud_api_ready:
            print("CLS_PROGRESS_NEXT: 使用 SecretId/SecretKey 完成 STS 校验与资源计划；上报使用 API Key")
            print("CLS_PROGRESS_EXPECTED_RESULT: 生成待确认资源计划，接入后用 Trace 回读确认上报")
        else:
            print(
                "CLS_CLOUD_API_NOTE: 只有 API Key：API Key 只能上报数据。请使用 prompt 中已有的日志主题 ID，"
                "跳过建资源和 STS 校验；Trace 回读需要 SecretId/SecretKey，缺少时改为本地上报检查并请用户在控制台查看调用链。"
            )
            print("CLS_PROGRESS_NEXT: 确认 prompt 中已提供日志主题 ID，然后直接进入接入计划")
            print("CLS_PROGRESS_EXPECTED_RESULT: 生成接入计划；上报结果由控制台调用链确认")
    else:
        print("CLS_PROGRESS_NEXT: 进行 STS 有效性校验，然后展示 CLS 资源计划")
        print("CLS_PROGRESS_EXPECTED_RESULT: 获得 valid 的 STS 结果并生成待确认资源计划")


if __name__ == "__main__":
    main()
