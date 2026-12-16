#!/usr/bin/env python3
"""Inspect, plan, install, run, and locally verify tencentcloud-agentobs-sdk-pi."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from credential_compat import apply_framework_sdk_environment
from endpoint_resolver import resolve_upload_endpoint

INTEGRATION = "pi-sdk"
PACKAGE = "tencentcloud-agentobs-sdk-pi"
PACKAGE_VERSION = "0.1.2"
MIN_NODE_VERSION = (22, 19, 0)
MIN_PI_VERSION = (1, 3, 0)
DEFAULT_SERVICE_NAME = "pi-coding-agent"

CREDENTIAL_ENV_PREFIXES = ("TENCENTCLOUD_", "CLS_")
CREDENTIAL_ENV_NAMES = {
    "TENCENTCLOUD_SECRET_ID",
    "TENCENTCLOUD_SECRET_KEY",
    "TENCENTCLOUD_TOKEN",
    "CLS_SECRET_ID",
    "CLS_SECRET_KEY",
    "CLS_TOKEN",
    "CLS_API_KEY",
}


def stripped_env() -> Dict[str, str]:
    """Return process env without cloud credentials for package managers."""
    return {
        key: value
        for key, value in os.environ.items()
        if key not in CREDENTIAL_ENV_NAMES
        and not any(key.startswith(prefix) for prefix in CREDENTIAL_ENV_PREFIXES)
    }


def parse_semver(text: str) -> Optional[Tuple[int, int, int]]:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def run_version(cmd: List[str]) -> Tuple[Optional[str], Optional[Tuple[int, int, int]]]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
            env=stripped_env(),
        )
    except OSError:
        return None, None
    out = (proc.stdout or proc.stderr or "").strip()
    return (out or None), parse_semver(out)


def read_json_file(path: Path) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def has_pi_sdk_package(settings: Optional[Dict[str, Any]]) -> bool:
    if not settings:
        return False
    packages = settings.get("packages")
    if isinstance(packages, list):
        for item in packages:
            if PACKAGE in str(item):
                return True
    elif isinstance(packages, dict):
        for key, val in packages.items():
            if PACKAGE in str(key) or PACKAGE in str(val):
                return True
    extensions = settings.get("extensions")
    if isinstance(extensions, list):
        for item in extensions:
            if PACKAGE in str(item):
                return True
    return False


def detect_other_obs_extensions(settings: Optional[Dict[str, Any]]) -> List[str]:
    if not settings:
        return []
    hits: List[str] = []
    for field in ("packages", "extensions"):
        val = settings.get(field)
        items = list(val) if isinstance(val, list) else list(val.keys()) if isinstance(val, dict) else []
        for item in items:
            text = str(item)
            low = text.lower()
            if PACKAGE in low:
                continue
            if any(k in low for k in ("onesuite", "agentobs", "observability", "otel", "pilot")):
                hits.append(text)
    return hits


def inspect_project(project_dir: Path) -> Dict[str, Any]:
    node_bin = shutil.which("node")
    pi_bin = shutil.which("pi")
    npm_bin = shutil.which("npm")

    node_raw, node_ver = run_version([node_bin, "--version"]) if node_bin else (None, None)
    pi_raw, pi_ver = run_version([pi_bin, "--version"]) if pi_bin else (None, None)

    node_ok = bool(node_ver and node_ver >= MIN_NODE_VERSION)
    pi_ok = bool(pi_ver and pi_ver >= MIN_PI_VERSION)

    global_settings_path = Path.home() / ".pi" / "agent" / "settings.json"
    project_settings_path = project_dir / ".pi" / "settings.json"
    pkg_json_path = project_dir / "package.json"

    global_settings = read_json_file(global_settings_path)
    project_settings = read_json_file(project_settings_path)
    pkg_json = read_json_file(pkg_json_path)

    pkg_deps: Dict[str, Any] = {}
    if pkg_json:
        for section in ("dependencies", "devDependencies", "peerDependencies"):
            if isinstance(pkg_json.get(section), dict):
                pkg_deps.update(pkg_json[section])

    has_pi_dep = "@earendil-works/pi-coding-agent" in pkg_deps
    has_sdk_dep = PACKAGE in pkg_deps
    installed_global = has_pi_sdk_package(global_settings)
    installed_project = has_pi_sdk_package(project_settings)
    other_obs = detect_other_obs_extensions(global_settings) + detect_other_obs_extensions(project_settings)

    recommended_mode = "sdk" if has_pi_dep else "extension"
    warnings: List[str] = []
    if not node_ok:
        warnings.append(
            f"Node.js 需要 >= {'.'.join(map(str, MIN_NODE_VERSION))}，当前检测到 {node_raw or '未安装'}。"
        )
    if recommended_mode == "extension" and not pi_bin:
        warnings.append("未在 PATH 中找到 `pi` CLI；如为 SDK 内嵌项目请显式指定 `--mode sdk`。")
    elif pi_ver and not pi_ok:
        warnings.append(
            f"Pi CLI 需要 >= {'.'.join(map(str, MIN_PI_VERSION))}，当前检测到 {pi_raw}。"
        )
    if other_obs:
        warnings.append(
            "检测到其他可观测扩展配置，请勿与 tencentcloud-agentobs-sdk-pi 同时启用以免重复上报："
            + ", ".join(other_obs)
        )

    return {
        "integration": INTEGRATION,
        "package": f"{PACKAGE}@{PACKAGE_VERSION}",
        "project_dir": str(project_dir),
        "node": {"bin": node_bin, "version": node_raw, "supported": node_ok},
        "pi_cli": {"bin": pi_bin, "version": pi_raw, "supported": pi_ok},
        "npm_bin": npm_bin,
        "recommended_mode": recommended_mode,
        "installed": {
            "global_extension": installed_global,
            "project_extension": installed_project,
            "npm_dependency": has_sdk_dep,
        },
        "files": {
            "global_settings": str(global_settings_path),
            "project_settings": str(project_settings_path),
            "package_json": str(pkg_json_path) if pkg_json else None,
        },
        "other_observability_extensions": other_obs,
        "warnings": warnings,
    }


def build_plan(
    project_dir: Path,
    mode: str,
    scope: str,
    region: Optional[str],
    topic_id: Optional[str],
    service_name: str,
    endpoint: Optional[str],
    capture_content: bool,
) -> Dict[str, Any]:
    info = inspect_project(project_dir)
    effective_mode = info["recommended_mode"] if mode == "auto" else mode
    ep_profile = resolve_upload_endpoint(region, INTEGRATION, endpoint) if region else None

    if effective_mode == "sdk":
        install_cmd = ["npm", "install", f"{PACKAGE}@{PACKAGE_VERSION}"]
        config_target = str(project_dir / "package.json")
    else:
        if scope == "project":
            install_cmd = ["pi", "install", "-l", f"npm:{PACKAGE}@{PACKAGE_VERSION}"]
            config_target = str(project_dir / ".pi" / "settings.json")
        else:
            install_cmd = ["pi", "install", f"npm:{PACKAGE}@{PACKAGE_VERSION}"]
            config_target = str(Path.home() / ".pi" / "agent" / "settings.json")

    return {
        "integration": INTEGRATION,
        "mode": effective_mode,
        "scope": scope if effective_mode == "extension" else "project",
        "package": f"{PACKAGE}@{PACKAGE_VERSION}",
        "install_command": install_cmd,
        "config_target": config_target,
        "service_name": service_name,
        "region": region,
        "topic_id": topic_id,
        "cls_endpoint": ep_profile["selected_endpoint"] if ep_profile else endpoint,
        "capture_content": capture_content,
        "capture_content_notice": (
            "默认开启内容采集（上报用户 prompt、模型回复、工具参数与结果、system prompt）；"
            "如需关闭可设置 OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=false。"
        ),
        "credential_policy": "安装子进程不继承云凭证；运行时通过 run 子命令在内存中映射为 CLS_API_KEY 或 CLS_SECRET_ID / CLS_SECRET_KEY，不落盘到代码或 settings.json。",
        "sdk_snippet": (
            'import { createAgentObsExtension } from "tencentcloud-agentobs-sdk-pi";\n'
            f'// extensionFactories: [createAgentObsExtension({{ serviceName: "{service_name}" }})]'
        )
        if effective_mode == "sdk"
        else None,
        "warnings": info["warnings"],
    }


def apply_install(project_dir: Path, mode: str, scope: str, yes: bool) -> Dict[str, Any]:
    if not yes:
        raise SystemExit("Refusing to install without --yes. Run `plan` first and get user confirmation.")
    info = inspect_project(project_dir)
    effective_mode = info["recommended_mode"] if mode == "auto" else mode

    if effective_mode == "sdk":
        npm_bin = info["npm_bin"]
        if not npm_bin:
            raise SystemExit("npm not found in PATH")
        cmd = [npm_bin, "install", f"{PACKAGE}@{PACKAGE_VERSION}"]
    else:
        pi_bin = info["pi_cli"]["bin"]
        if not pi_bin:
            raise SystemExit("pi CLI not found in PATH")
        cmd = (
            [pi_bin, "install", "-l", f"npm:{PACKAGE}@{PACKAGE_VERSION}"]
            if scope == "project"
            else [pi_bin, "install", f"npm:{PACKAGE}@{PACKAGE_VERSION}"]
        )

    proc = subprocess.run(
        cmd,
        cwd=str(project_dir),
        env=stripped_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(
            f"Install failed (exit={proc.returncode}): {(proc.stderr or proc.stdout).strip()}"
        )

    return {
        "integration": INTEGRATION,
        "mode": effective_mode,
        "command": cmd,
        "status": "installed",
        "stdout_tail": (proc.stdout or "").strip()[-800:],
        "next_action": "安装/配置已完成，真实 Trace 尚未验证。请重启 Pi 或通过 `run` 子命令运行一次无敏感测试后，再调用 verify_agent_traces.py --integration pi-sdk 回查。",
    }


def run_with_env(
    project_dir: Path,
    region: str,
    topic_id: str,
    service_name: str,
    endpoint: Optional[str],
    exporter: str,
    console_file: Optional[str],
    capture_content: bool,
    command: List[str],
    auth: str = "secret",
    api_key: Optional[str] = None,
) -> int:
    if not command:
        raise SystemExit("Provide a command after `--`, e.g. `-- pi -p 'hello'`")
    if command[0] == "--":
        command = command[1:]
    if not command:
        raise SystemExit("Provide a command after `--`")

    env = dict(os.environ)
    env["CLS_SERVICE_NAME"] = service_name
    env["OTEL_SERVICE_NAME"] = service_name
    env["AGENTOBS_EXPORTER"] = exporter
    env["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = (
        "true" if capture_content else "false"
    )
    if console_file:
        env["AGENTOBS_CONSOLE_FILE"] = console_file

    if exporter == "cls":
        ep_profile = resolve_upload_endpoint(region, INTEGRATION, endpoint)
        env["CLS_ENDPOINT"] = ep_profile["selected_endpoint"]
        env["CLS_TOPIC_ID"] = topic_id
        apply_framework_sdk_environment(INTEGRATION, env, auth=auth, api_key=api_key)

    started_ms = int(time.time() * 1000)
    proc = subprocess.run(command, cwd=str(project_dir), env=env, check=False)
    print(
        json.dumps(
            {
                "integration": INTEGRATION,
                "exit_code": proc.returncode,
                "started_ms": started_ms,
                "service_name": service_name,
                "exporter": exporter,
                "console_file": console_file,
                "next_action": (
                    "用 verify_agent_traces.py --integration pi-sdk 回查本次 Trace。"
                    if exporter == "cls"
                    else f"用 local-verify --console-file {console_file} 检查本地 Span 结构。"
                ),
            },
            ensure_ascii=False,
        )
    )
    return proc.returncode


def local_verify(console_file: Path) -> Dict[str, Any]:
    if not console_file.is_file():
        raise SystemExit(f"Console span file not found: {console_file}")
    spans: List[Dict[str, Any]] = []
    for line in console_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                spans.append(obj)
        except ValueError:
            continue

    kinds = set()
    for sp in spans:
        attrs = sp.get("attribute") or sp.get("attributes") or {}
        kind = attrs.get("gen_ai.span.kind") or sp.get("gen_ai.span.kind")
        if kind:
            kinds.add(str(kind))
    required = {"entry", "agent", "step", "chat"}
    missing = sorted(required - kinds)
    return {
        "integration": INTEGRATION,
        "console_file": str(console_file),
        "span_count": len(spans),
        "span_kinds": sorted(kinds),
        "missing_kinds": missing,
        "passed": len(spans) > 0 and not missing,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage tencentcloud-agentobs-sdk-pi integration.")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_inspect = sub.add_parser("inspect")
    p_inspect.add_argument("--project-dir", default=".")

    p_plan = sub.add_parser("plan")
    p_plan.add_argument("--project-dir", default=".")
    p_plan.add_argument("--mode", choices=("auto", "extension", "sdk"), default="auto")
    p_plan.add_argument("--scope", choices=("global", "project"), default="global")
    p_plan.add_argument("--region")
    p_plan.add_argument("--topic-id")
    p_plan.add_argument("--endpoint")
    p_plan.add_argument("--service-name", default=DEFAULT_SERVICE_NAME)
    p_plan.add_argument("--no-capture-content", action="store_true")

    p_apply = sub.add_parser("apply")
    p_apply.add_argument("--project-dir", default=".")
    p_apply.add_argument("--mode", choices=("auto", "extension", "sdk"), default="auto")
    p_apply.add_argument("--scope", choices=("global", "project"), default="global")
    p_apply.add_argument("--yes", action="store_true")

    p_run = sub.add_parser("run")
    p_run.add_argument("--project-dir", default=".")
    p_run.add_argument("--region", default="ap-guangzhou")
    p_run.add_argument("--topic-id", default="")
    p_run.add_argument("--endpoint")
    p_run.add_argument("--service-name", default=DEFAULT_SERVICE_NAME)
    p_run.add_argument("--exporter", choices=("cls", "console", "otlp"), default="cls")
    p_run.add_argument("--console-file")
    p_run.add_argument("--no-capture-content", action="store_true")
    p_run.add_argument("--auth", choices=("secret", "api-key"), default="api-key")
    p_run.add_argument("--api-key", help="Prompt-provided CLS API Key; never printed")
    p_run.add_argument("--api-key-stdin", action="store_true", help="Read the CLS API Key from stdin and store it in the Skill credential file")
    p_run.add_argument("command", nargs=argparse.REMAINDER)

    p_verify = sub.add_parser("local-verify")
    p_verify.add_argument("--console-file", required=True)

    args = parser.parse_args()

    from credential_compat import persist_api_key_from_args


    persist_api_key_from_args(args, parser)
    if args.subcommand == "inspect":
        print(json.dumps(inspect_project(Path(args.project_dir).resolve()), ensure_ascii=False, indent=2))
    elif args.subcommand == "plan":
        print(
            json.dumps(
                build_plan(
                    Path(args.project_dir).resolve(),
                    args.mode,
                    args.scope,
                    args.region,
                    args.topic_id,
                    args.service_name,
                    args.endpoint,
                    not args.no_capture_content,
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
    elif args.subcommand == "apply":
        print(
            json.dumps(
                apply_install(Path(args.project_dir).resolve(), args.mode, args.scope, args.yes),
                ensure_ascii=False,
                indent=2,
            )
        )
    elif args.subcommand == "run":
        code = run_with_env(
            Path(args.project_dir).resolve(),
            args.region,
            args.topic_id,
            args.service_name,
            args.endpoint,
            args.exporter,
            args.console_file,
            not args.no_capture_content,
            args.command,
            args.auth,
            getattr(args, "api_key", None),
        )
        raise SystemExit(code)
    elif args.subcommand == "local-verify":
        print(json.dumps(local_verify(Path(args.console_file)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
