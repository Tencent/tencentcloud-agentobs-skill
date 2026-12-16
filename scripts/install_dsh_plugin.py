#!/usr/bin/env python3
"""Plan or install the DSH CLS plugin, then require a confirmed restart path."""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dsh_restart_gate
from credential_compat import (
    dsh_runtime_mapping_expressions,
    resolve_api_key,
    resolve_credential_pair,
)
from endpoint_resolver import resolve_upload_endpoint
from progress import AGENT_OBSERVE_CONSOLE_URL, progress

PACKAGE_NAME = "tencentcloud-agentobs-sdk-dsh"
PROFILES = ("web", "headless", "harness", "desktop")
BACKUP_FILES = ("package.json", "pnpm-lock.yaml", "cordis.patch.yml")
INSTALL_TIMEOUT_SECONDS = 300
LEGACY_DSH_RANGE = ">=0.1.0-rc.6 <0.2.0"
DESKTOP_DSH_RANGE = ">=0.2.0-rc.2 <0.3.0"
TOPIC_ID_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
ENDPOINT_PATTERN = re.compile(r"^[a-z]{2}-[a-z0-9-]+\.cls\.(?:tencentcs|tencentyun)\.com$")
MANAGED_BEGIN = "# BEGIN CLS_AGENT_OBS_MANAGED"
MANAGED_END = "# END CLS_AGENT_OBS_MANAGED"


def validate_profile(value: str) -> str:
    profile = value.strip().lower()
    if profile not in PROFILES:
        raise ValueError(f"Unsupported DSH profile: {value}")
    return profile


def validate_endpoint(value: str) -> str:
    endpoint = value.strip().lower().removeprefix("https://").removeprefix("http://")
    if not ENDPOINT_PATTERN.fullmatch(endpoint):
        raise ValueError("Invalid DSH CLS endpoint")
    return endpoint


def validate_topic_id(value: str) -> str:
    topic_id = value.strip().lower()
    if not TOPIC_ID_PATTERN.fullmatch(topic_id):
        raise ValueError("DSH topic ID must be a UUID")
    return topic_id


def validate_service_name(value: str) -> str:
    service = value.strip()
    if not service or len(service) > 64 or any(ord(ch) < 32 for ch in service):
        raise ValueError("Invalid DSH service name")
    return service


def ensure_regular_owned_file(path: Path) -> None:
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise RuntimeError(f"Expected a single-link regular file: {path}")
    if info.st_uid != os.getuid():
        raise RuntimeError(f"File is not owned by the current user: {path}")


def ensure_safe_directory(path: Path, *, create: bool = False) -> Path:
    path = dsh_restart_gate.normalize_root_alias(path.expanduser().absolute())
    current = Path(path.parts[0])
    for part in path.parts[1:]:
        current = current / part
        if not os.path.lexists(current):
            if not create:
                raise RuntimeError(f"Directory does not exist: {current}")
            os.mkdir(current, 0o700)
        info = os.lstat(current)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise RuntimeError(f"Unsafe directory component: {current}")
    return path


def load_package_json(path: Path) -> Dict[str, object]:
    ensure_regular_owned_file(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError(f"Invalid package.json: {path}")
    return payload


def parse_bool(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    raise ValueError("Expected true or false")


def supported_dsh_range(profiles: Sequence[str]) -> str:
    """Describe the compatibility boundary shown to the user.

    The 0.2 runtime is supported only through DSH Desktop's dedicated
    ``desktop`` profile.  Keeping the legacy CLI and Desktop bounds separate
    avoids treating every 0.2 CLI profile as verified.
    """
    return DESKTOP_DSH_RANGE if set(profiles) == {"desktop"} else LEGACY_DSH_RANGE


def validate_supported_dsh_version(value: str, profiles: Sequence[str]) -> str:
    normalized = value.strip().lower().removeprefix("v")
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:-rc\.(\d+))?", normalized)
    if not match:
        raise RuntimeError(
            f"DSH_VERSION_UNSUPPORTED: {value}; supported range is "
            f"{supported_dsh_range(profiles)}"
        )
    major, minor, patch = (int(match.group(index)) for index in (1, 2, 3))
    rc_number = int(match.group(4)) if match.group(4) is not None else None
    base = (major, minor, patch)
    legacy_supported = (0, 1, 0) <= base < (0, 2, 0)
    if base == (0, 1, 0) and rc_number is not None:
        legacy_supported = rc_number >= 6
    desktop_supported = (
        set(profiles) == {"desktop"}
        and base == (0, 2, 0)
        and (rc_number is None or rc_number >= 2)
    )
    supported = legacy_supported or desktop_supported
    if not supported:
        raise RuntimeError(
            f"DSH_VERSION_UNSUPPORTED: {value}; supported range is "
            f"{supported_dsh_range(profiles)}"
        )
    return normalized


def render_managed_patch(
    endpoint: str,
    topic_id: str,
    service_name: str,
    capture_content: bool = True,
    auth: str = "secret",
) -> str:
    if auth == "api-key":
        credential_lines = [f"    apiKey: !!js {json.dumps('process.env.CLS_API_KEY')}"]
    else:
        secret_id_expr, secret_key_expr = dsh_runtime_mapping_expressions()
        credential_lines = [
            f"    secretId: !!js {json.dumps(secret_id_expr)}",
            f"    secretKey: !!js {json.dumps(secret_key_expr)}",
        ]
    return "\n".join(
        [
            MANAGED_BEGIN,
            "- id: cls-observability",
            "  config:",
            "    enabled: true",
            f"    endpoint: {json.dumps(endpoint, ensure_ascii=False)}",
            f"    topicId: {json.dumps(topic_id, ensure_ascii=False)}",
            *credential_lines,
            f"    serviceName: {json.dumps(service_name, ensure_ascii=False)}",
            f"    captureContent: {str(capture_content).lower()}",
            MANAGED_END,
        ]
    )


def contains_unmanaged_cls_id(text: str) -> bool:
    if "cls-observability" in text:
        return True
    quoted_values = re.compile(
        r'''(?im)["']?id["']?\s*:\s*("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')'''
    )
    for match in quoted_values.finditer(text):
        literal = match.group(1)
        try:
            value = json.loads(literal) if literal.startswith('"') else ast.literal_eval(literal)
        except (ValueError, SyntaxError, json.JSONDecodeError):
            continue
        if value == "cls-observability":
            return True
    return False


def merge_managed_patch(existing: str, managed: str) -> str:
    pattern = re.compile(
        rf"(?:^|\n){re.escape(MANAGED_BEGIN)}[\s\S]*?{re.escape(MANAGED_END)}(?:\n|$)"
    )
    cleaned = pattern.sub("\n", existing).strip()
    content_lines = [
        line
        for line in cleaned.splitlines()
        if line.strip()
        and not line.lstrip().startswith("#")
        and line.strip() != "---"
    ]
    non_comment_text = "\n".join(content_lines)
    if contains_unmanaged_cls_id(non_comment_text):
        raise RuntimeError(
            "Existing unmanaged cls-observability config must be reviewed before Skill writes it"
        )
    if not content_lines or content_lines == ["[]"]:
        preserved = "\n".join(
            line
            for line in cleaned.splitlines()
            if not line.strip() or line.lstrip().startswith("#") or line.strip() == "---"
        ).strip()
        return ((preserved + "\n\n") if preserved else "") + managed + "\n"
    first_content = content_lines[0].lstrip()
    if not first_content.startswith("-"):
        raise RuntimeError("cordis.patch.yml must contain a top-level YAML sequence")
    return cleaned + "\n\n" + managed + "\n"


def write_profile_patch(
    profile_path: Path,
    endpoint: str,
    topic_id: str,
    service_name: str,
    capture_content: bool,
    auth: str = "secret",
) -> None:
    patch_path = profile_path / "cordis.patch.yml"
    if os.path.lexists(patch_path):
        ensure_regular_owned_file(patch_path)
        existing = patch_path.read_text(encoding="utf-8")
    else:
        existing = "[]\n"
    updated = merge_managed_patch(
        existing,
        render_managed_patch(endpoint, topic_id, service_name, capture_content, auth),
    )
    temp = profile_path / f".cordis.patch.{os.getpid()}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(temp, flags, 0o600)
    try:
        os.write(descriptor, updated.encode("utf-8"))
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    os.replace(temp, patch_path)
    os.chmod(patch_path, 0o600, follow_symlinks=False)


def verify_profile_patch(
    profile_path: Path,
    endpoint: str,
    topic_id: str,
    service_name: str,
    capture_content: bool,
    auth: str = "secret",
) -> None:
    patch = (profile_path / "cordis.patch.yml").read_text(encoding="utf-8")
    expected = render_managed_patch(
        endpoint,
        topic_id,
        service_name,
        capture_content,
        auth,
    )
    if expected not in patch:
        raise RuntimeError(f"Managed DSH CLS config is missing in {profile_path.name}")
    for key in (
        "TENCENTCLOUD_SECRET_ID",
        "TENCENTCLOUD_SECRET_KEY",
        "CLS_SECRET_ID",
        "CLS_SECRET_KEY",
        "CLS_API_KEY",
    ):
        value = os.environ.get(key)
        if value and value in patch:
            raise RuntimeError("A credential value was written to cordis.patch.yml")


def profile_paths(dsh_home: Path, profiles: Sequence[str]) -> Dict[str, Path]:
    profiles_root = ensure_safe_directory(dsh_home / "profiles")
    result: Dict[str, Path] = {}
    for profile in profiles:
        profile_path = ensure_safe_directory(profiles_root / profile)
        package_json = profile_path / "package.json"
        if not package_json.exists():
            raise RuntimeError(f"DSH profile has no package.json: {profile}")
        load_package_json(package_json)
        result[profile] = profile_path
    return result


def write_private_json(path: Path, payload: Dict[str, object]) -> None:
    dsh_restart_gate.write_state(path, payload)


def backup_profiles(
    dsh_home: Path,
    paths: Dict[str, Path],
    stamp: str,
) -> tuple[Path, List[str]]:
    backup_parent = ensure_safe_directory(
        dsh_home / ".cls-agent-obs" / "backups",
        create=True,
    )
    backup_root = backup_parent / stamp
    os.mkdir(backup_root, 0o700)
    backup_root = ensure_safe_directory(backup_root)
    backed_up: List[str] = []
    for profile, profile_path in paths.items():
        destination_root = ensure_safe_directory(backup_root / profile, create=True)
        os.chmod(destination_root, 0o700)
        for name in BACKUP_FILES:
            source = profile_path / name
            if not os.path.lexists(source):
                continue
            ensure_regular_owned_file(source)
            destination = destination_root / name
            shutil.copy2(source, destination, follow_symlinks=False)
            os.chmod(destination, 0o600)
            backed_up.append(f"{profile}/{name}")
    return backup_root, backed_up


def install_command(node_bin: str, dsh_bin: str, profile: str) -> List[str]:
    return [
        node_bin,
        dsh_bin,
        "plugin",
        "--profile",
        profile,
        "add",
        PACKAGE_NAME,
    ]


def resolve_package_manager() -> str:
    candidate = shutil.which("pnpm")
    if not candidate:
        raise RuntimeError(
            "DSH_PACKAGE_MANAGER_NOT_FOUND: pnpm is required by the DSH plugin manager"
        )
    path = Path(candidate).expanduser().absolute()
    try:
        resolved = path.resolve(strict=True)
        info = resolved.stat()
    except OSError as exc:
        raise RuntimeError("DSH_PACKAGE_MANAGER_INVALID: pnpm cannot be resolved") from exc
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise RuntimeError("DSH_PACKAGE_MANAGER_INVALID: pnpm is not executable")
    if info.st_uid not in (0, os.getuid()):
        raise RuntimeError("DSH_PACKAGE_MANAGER_INVALID: pnpm has an unexpected owner")
    return str(path)


def minimal_environment(
    dsh_home: Path,
    node_bin: str,
    pnpm_bin: str,
) -> Dict[str, str]:
    path_entries: List[str] = []
    for entry in (
        str(Path(node_bin).expanduser().absolute().parent),
        str(Path(pnpm_bin).expanduser().absolute().parent),
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ):
        if entry not in path_entries:
            path_entries.append(entry)
    result = {
        "HOME": str(Path.home()),
        "DSH_HOME": str(dsh_home),
        "PATH": os.pathsep.join(path_entries),
    }
    for key in ("TMPDIR", "NPM_CONFIG_REGISTRY", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY"):
        if os.environ.get(key):
            result[key] = os.environ[key]
    return result


def run_install(command: Sequence[str], environment: Dict[str, str]) -> Dict[str, object]:
    completed = subprocess.run(
        list(command),
        check=False,
        capture_output=True,
        text=True,
        timeout=INSTALL_TIMEOUT_SECONDS,
        env=environment,
    )
    combined_output = f"{completed.stdout}\n{completed.stderr}"
    ignored_builds = (
        "ERR_PNPM_IGNORED_BUILDS" in combined_output
        or "Ignored build scripts" in combined_output
    )
    result: Dict[str, object] = {
        "returncode": completed.returncode,
        "stdout_lines": len(completed.stdout.splitlines()),
        "stderr_lines": len(completed.stderr.splitlines()),
        "output_suppressed": True,
    }
    if completed.returncode != 0 and ignored_builds:
        result.update(
            {
                "error_code": "DSH_PNPM_IGNORED_BUILDS",
                "diagnosis": (
                    "pnpm blocked the protobufjs install script required by "
                    "the official DSH plugin."
                ),
                "next_action": (
                    "Review the target profile, then explicitly allow dependency "
                    "build scripts using the official DSH pnpm remediation before retrying."
                ),
            }
        )
    return result


def verify_installed(profile_path: Path) -> str:
    payload = load_package_json(profile_path / "package.json")
    dependencies = payload.get("dependencies")
    if not isinstance(dependencies, dict):
        raise RuntimeError("DSH profile dependencies are missing")
    value = dependencies.get(PACKAGE_NAME)
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError(f"Plugin was not added to {profile_path.name}")
    return value.strip()


def make_plan(
    detector: Path,
    profiles: Sequence[str],
    endpoint: str | None,
    topic_id: str,
    service_name: str,
    region: str | None = None,
    capture_content: bool = True,
    config_only: bool = False,
    auth: str = "secret",
) -> tuple[Dict[str, object], Dict[str, str], Dict[str, Path]]:
    if endpoint:
        if region:
            endpoint_profile = resolve_upload_endpoint(region, "dsh", endpoint)
        else:
            endpoint = validate_endpoint(endpoint)
            endpoint_profile = {
                "selected_host": endpoint,
                "selected_endpoint": endpoint,
                "network": "unknown",
                "selection_reason": "explicit_user_endpoint",
            }
    else:
        if not region:
            raise ValueError("DSH automatic endpoint selection requires --region")
        endpoint_profile = resolve_upload_endpoint(region, "dsh")
    endpoint = validate_endpoint(endpoint_profile["selected_host"])
    topic_id = validate_topic_id(topic_id)
    service_name = validate_service_name(service_name)
    if auth == "api-key":
        _, credential_source = resolve_api_key()
    else:
        _, _, credential_source = resolve_credential_pair("dsh")
    detected = dsh_restart_gate.run_detector(detector)
    dsh_version = validate_supported_dsh_version(detected["DSH_VERSION"], profiles)
    processes = dsh_restart_gate.detector_processes(detected)
    target_processes: List[Dict[str, object]] = []
    for profile in profiles:
        matching = [item for item in processes if item.get("profile") == profile]
        if len(matching) > 1:
            raise RuntimeError(
                f"DSH_PROCESS_AMBIGUOUS: multiple running {profile} processes were detected"
            )
        target_processes.extend(matching)
    runtime_identities = {
        (
            str(item.get("node_bin", "")),
            str(item.get("dsh_bin", "")),
            str(item.get("dsh_home", "")),
        )
        for item in target_processes
    }
    if len(runtime_identities) > 1:
        raise RuntimeError(
            "DSH_RUNTIME_AMBIGUOUS: selected profiles use different DSH runtimes or homes"
        )
    if runtime_identities:
        node_bin, dsh_bin, process_home = next(iter(runtime_identities))
        if not node_bin or not dsh_bin or not process_home:
            raise RuntimeError("DSH_RUNTIME_INCOMPLETE: target process identity is incomplete")
        detected = dict(detected)
        detected["DSH_NODE_BIN"] = node_bin
        detected["DSH_BIN"] = dsh_bin
        detected["DSH_HOME"] = process_home
    dsh_home = Path(detected["DSH_HOME"]).expanduser().absolute()
    paths = profile_paths(dsh_home, profiles)
    if config_only:
        for profile_path in paths.values():
            verify_installed(profile_path)
    managed_patch = render_managed_patch(
        endpoint,
        topic_id,
        service_name,
        capture_content,
        auth,
    )
    for profile_path in paths.values():
        patch_path = profile_path / "cordis.patch.yml"
        if os.path.lexists(patch_path):
            ensure_regular_owned_file(patch_path)
            existing = patch_path.read_text(encoding="utf-8")
        else:
            existing = "[]\n"
        merge_managed_patch(existing, managed_patch)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + f"-{time.time_ns()}"
    state_root = dsh_home / ".cls-agent-obs"
    action_label = "更新 DSH 内容采集配置" if config_only else "安装 DSH 插件"
    plan = {
        "status": "confirmation_required",
        "operation": "configure" if config_only else "install",
        "package": PACKAGE_NAME,
        "package_source": "npm registry resolved by DSH plugin manager",
        "profiles": list(profiles),
        "dsh_home": str(dsh_home),
        "dsh_node_bin": detected["DSH_NODE_BIN"],
        "dsh_bin": detected["DSH_BIN"],
        "dsh_version": dsh_version,
        "supported_dsh_range": supported_dsh_range(profiles),
        "endpoint": endpoint,
        "endpoint_profile": endpoint_profile,
        "region": endpoint_profile.get("region"),
        "topic_id": topic_id,
        "service_name": service_name,
        "capture_content": capture_content,
        "capture_content_default": True,
        "content_capture_notice": (
            "Prompt、Response 和 Tool 内容将发送到 CLS；如不需要，请在确认前选择关闭。"
            if capture_content
            else "仅采集 Trace 结构、耗时、Token 等元数据，不采集 Prompt、Response 和 Tool 内容。"
        ),
        "credential_source": credential_source,
        "credential_mapping": (
            "CLS_API_KEY via process.env.CLS_API_KEY at DSH runtime"
            if auth == "api-key"
            else "CLS_SECRET_ID/KEY preferred; TENCENTCLOUD_SECRET_ID/KEY fallback at DSH runtime"
        ),
        "commands": (
            []
            if config_only
            else [
                install_command(detected["DSH_NODE_BIN"], detected["DSH_BIN"], profile)
                for profile in profiles
            ]
        ),
        "planned_local_writes": [
            str(paths[profile] / name)
            for profile in profiles
            for name in BACKUP_FILES
        ]
        + [
            str(state_root / "backups" / stamp),
            str(state_root / "receipts" / f"{stamp}.json"),
            str(state_root / "restart" / f"{stamp}.json"),
        ],
        "credential_values_used": False,
        "automatic_restart_performed": False,
        "assisted_restart_available": "web" in profiles,
        "next_action": (
            f"确认后{action_label}；完成后再次询问用户，可由 Skill 协助重启运行中的 web，也可由用户自行重启。"
            if "web" in profiles
            else (
                f"确认后{action_label}；完成后退出并重新打开 DSH Desktop，再执行无敏感测试。"
                if "desktop" in profiles
                else f"确认后{action_label}；完成后由用户自行重启 headless/harness，避免重复执行一次性或自定义任务。"
            )
        ),
        "stamp": stamp,
        "console_url": AGENT_OBSERVE_CONSOLE_URL,
        "progress": progress(
            phase="dsh_configuration" if config_only else "dsh_installation",
            status="confirmation_required",
            completed_steps=["识别 Region、Endpoint、DSH profile 和运行时"],
            current_step=f"等待用户确认{action_label}和本机配置变更",
            next_action=f"确认后{action_label}；完成后重启目标 profile，并通过 CLS API 验证 Trace。",
            expected_result="插件配置写入目标 profile，随后在 CLS 中查到完整 DSH Trace",
            requires_user_confirmation=True,
        ),
    }
    return plan, detected, paths


def execute(
    detector: Path,
    profiles: Sequence[str],
    yes: bool,
    endpoint: str | None,
    topic_id: str,
    service_name: str,
    region: str | None = None,
    capture_content: bool = True,
    config_only: bool = False,
    auth: str = "secret",
) -> Dict[str, object]:
    normalized = sorted({validate_profile(profile) for profile in profiles})
    if not normalized:
        raise ValueError("At least one --profile is required")
    plan, detected, paths = make_plan(
        detector,
        normalized,
        endpoint,
        topic_id,
        service_name,
        region=region,
        capture_content=capture_content,
        config_only=config_only,
        auth=auth,
    )
    if not yes:
        return plan

    action_label = (
        "更新 DSH 内容采集配置"
        if config_only
        else "安装 DSH 插件"
    )
    dsh_home = Path(str(plan["dsh_home"]))
    stamp = str(plan["stamp"])
    environment: Dict[str, str] = {}
    if not config_only:
        pnpm_bin = resolve_package_manager()
        environment = minimal_environment(
            dsh_home,
            str(detected["DSH_NODE_BIN"]),
            pnpm_bin,
        )
    backup_root, backed_up = backup_profiles(dsh_home, paths, stamp)
    install_results: Dict[str, object] = {}
    installed_specs: Dict[str, str] = {}
    for profile in normalized:
        if not config_only:
            command = install_command(detected["DSH_NODE_BIN"], detected["DSH_BIN"], profile)
            result = run_install(command, environment)
            install_results[profile] = result
            if result["returncode"] != 0:
                return {
                    **plan,
                    "status": "install_failed",
                    "error_code": result.get(
                        "error_code",
                        "DSH_PLUGIN_INSTALL_FAILED",
                    ),
                    "diagnosis": result.get(
                        "diagnosis",
                        "DSH plugin manager returned a non-zero exit code.",
                    ),
                    "backup_root": str(backup_root),
                    "backed_up": backed_up,
                    "install_results": install_results,
                    "next_action": result.get(
                        "next_action",
                        "根据备份目录检查失败 profile；Skill 不自动删除或回滚个人文件。",
                    ),
                }
        installed_specs[profile] = verify_installed(paths[profile])
        write_profile_patch(
            paths[profile],
            str(plan["endpoint"]),
            str(plan["topic_id"]),
            str(plan["service_name"]),
            bool(plan["capture_content"]),
            auth,
        )
        verify_profile_patch(
            paths[profile],
            str(plan["endpoint"]),
            str(plan["topic_id"]),
            str(plan["service_name"]),
            bool(plan["capture_content"]),
            auth,
        )

    receipt_root = ensure_safe_directory(
        dsh_home / ".cls-agent-obs" / "receipts",
        create=True,
    )
    receipt_file = receipt_root / f"{stamp}.json"
    receipt: Dict[str, object] = {
        "schema_version": 1,
        "operation": plan["operation"],
        "package": PACKAGE_NAME,
        "profiles": normalized,
        "installed_specs": installed_specs,
        "dsh_node_bin": detected["DSH_NODE_BIN"],
        "dsh_bin": detected["DSH_BIN"],
        "installed_at": datetime.now(timezone.utc).isoformat(),
        "installed_at_ms": time.time_ns() // 1_000_000,
        "backup_root": str(backup_root),
        "backed_up": backed_up,
        "endpoint": plan["endpoint"],
        "topic_id": plan["topic_id"],
        "service_name": plan["service_name"],
        "capture_content": plan["capture_content"],
        "credential_source": plan["credential_source"],
        "credential_mapping": plan["credential_mapping"],
        "credential_values_used": False,
        "automatic_restart_performed": False,
    }
    write_private_json(receipt_file, receipt)
    receipt_sha256 = dsh_restart_gate.sha256_state_file(receipt_file)

    restart_root = ensure_safe_directory(
        dsh_home / ".cls-agent-obs" / "restart",
        create=True,
    )
    restart_file = restart_root / f"{stamp}.json"
    gate = dsh_restart_gate.record_gate(
        detector,
        restart_file,
        normalized,
        receipt_file,
    )
    return {
        **plan,
        **gate,
        "package": PACKAGE_NAME,
        "profiles": normalized,
        "backup_root": str(backup_root),
        "backed_up": backed_up,
        "install_results": install_results,
        "installed_specs": installed_specs,
        "receipt_file": str(receipt_file),
        "receipt_sha256": receipt_sha256,
        "restart_state_file": str(restart_file),
        "assisted_restart_plan_command": (
            [
                sys.executable,
                str(Path(__file__).with_name("restart_dsh.py")),
                "--state-file",
                str(restart_file),
                "--profile",
                "web",
            ]
            if "web" in normalized
            else None
        ),
        "assisted_restart_available": "web" in normalized,
        "credential_values_used": False,
        "automatic_restart_performed": False,
        "user_actions": [
            "查看目标 profile、插件、修改文件和重启风险",
            f"确认{action_label}；完成后选择由我协助重启或你自行重启",
            "重启后执行无敏感测试，并回复：测试完成，请验证",
        ],
        "skill_actions_after_confirmation": [
            f"{action_label}并写入受管配置",
            "生成重启门禁；在你确认后协助重启或检查你已完成的重启",
            "使用 CLS API 验证 DSH Trace 结构",
        ],
        "console_url": AGENT_OBSERVE_CONSOLE_URL,
        "progress": progress(
            phase="dsh_configuration" if config_only else "dsh_installation",
            status="pending",
            completed_steps=[f"{action_label}并写入受管配置", "生成重启门禁和操作收据"],
            current_step="等待目标 profile 重启并验证 Trace",
            next_action=f"按重启门禁重启目标 profile，然后通过 CLS API 验证 Trace；控制台查看地址：{AGENT_OBSERVE_CONSOLE_URL}",
            expected_result="CLS 中查到完整 DSH Trace 后，接入完成",
            requires_user_confirmation="web" in normalized,
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Plan or install the official DSH CLS plugin")
    parser.add_argument("--profile", action="append", choices=PROFILES, required=True)
    parser.add_argument(
        "--region",
        help="可选；未提供 --endpoint 时按 Region 自动选择 CLS Endpoint",
    )
    parser.add_argument("--endpoint")
    parser.add_argument("--topic-id", required=True)
    parser.add_argument("--service-name", required=True)
    parser.add_argument("--auth", choices=("secret", "api-key"), default="api-key")
    parser.add_argument("--api-key", help="Prompt-provided CLS API Key; stored to the Skill credential file, never printed")
    parser.add_argument("--api-key-stdin", action="store_true", help="Read the CLS API Key from stdin and store it in the Skill credential file")
    parser.add_argument(
        "--capture-content",
        type=parse_bool,
        default=True,
        metavar="<true|false>",
        help="是否采集 Prompt、Response 和 Tool 内容；默认 true",
    )
    parser.add_argument(
        "--config-only",
        action="store_true",
        help="仅更新已安装插件的受管配置，不重新安装插件",
    )
    parser.add_argument(
        "--detector",
        default=str(Path(__file__).with_name("detect-dsh.sh")),
    )
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args()
    from credential_compat import persist_api_key_from_args

    persist_api_key_from_args(args, parser)
    try:
        result = execute(
            Path(args.detector).expanduser().absolute(),
            args.profile,
            args.yes,
            args.endpoint,
            args.topic_id,
            args.service_name,
            region=args.region,
            capture_content=args.capture_content,
            config_only=args.config_only,
            auth=args.auth,
        )
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError, subprocess.TimeoutExpired) as exc:
        result = {
            "status": "failed",
            "error_code": "DSH_PLUGIN_INSTALL_OR_PLAN_FAILED",
            "diagnosis": str(exc),
            "next_action": "检查 DSH 检测结果和目标 profile 后重试。",
            "credential_values_used": False,
            "automatic_restart_performed": False,
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        raise SystemExit(6)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["status"] in ("confirmation_required", "restart_required"):
        raise SystemExit(2)
    if result["status"] not in ("confirmation_required", "restart_required"):
        raise SystemExit(6)


if __name__ == "__main__":
    main()
