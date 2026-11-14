#!/usr/bin/env python3
"""Safely orchestrate OneSuite-Pilot installation for WorkBuddy or CodeBuddy."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
from credential_compat import CredentialConfigurationError, resolve_credential_pair
from endpoint_resolver import resolve_upload_endpoint
from integration_catalog import ONESUITE_AGENT_INTEGRATIONS, onesuite_agent_ids
from progress import AGENT_OBSERVE_CONSOLE_URL, progress

CONFIRMATION_REQUIRED = 2
MISSING_CREDENTIALS = 4
INSTALL_FAILED = 10
UNSUPPORTED_PLATFORM = 11
DOWNLOAD_FAILED = 12

INSTALLER_URL = (
    "https://onesuite-pilot-1254077820.cos.ap-shanghai.myqcloud.com/"
    "onesuite-pilot/installer.sh"
)
WINDOWS_INSTALLER_URL = (
    "https://onesuite-pilot-1254077820.cos.ap-shanghai.myqcloud.com/"
    "onesuite-pilot/installer.ps1"
)
INSTALLER_HOST = "onesuite-pilot-1254077820.cos.ap-shanghai.myqcloud.com"
REGION_PATTERN = re.compile(r"^[a-z]{2}-[a-z0-9-]+$")
TOPIC_ID_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
AGENT_KEY_MAP = {
    "workbuddy-hook": "workbuddy",
    "workbuddy-session": "workbuddy",
    "codebuddy-hook": "codebuddy",
    "codebuddy-session": "codebuddy",
    "codebuddy-gui": "codebuddy",
}

AGENT_CONFIG_PATHS = {
    "codebuddy": (".codebuddy/settings.json",),
    "workbuddy": (".workbuddy/settings.json",),
    "claude-code": (".claude/settings.json",),
    "tclaude": (".tclaude/settings.json",),
    "codex": (".codex/hooks.json", ".codex/config.toml"),
    "tcodex": (".tcodex/hooks.json", ".tcodex/config.toml"),
    "cursor": (".cursor/hooks.json",),
    "cursor-cli": (".cursor/hooks.json",),
    "kiro-cli": (".kiro/agents/pilot-kiro.json",),
    "opencode": (
        ".config/opencode/opencode.jsonc",
        ".config/opencode/opencode.json",
        ".config/opencode/config.json",
    ),
    "mimo-code": (
        ".config/mimocode/mimocode.jsonc",
        ".config/mimocode/mimocode.json",
    ),
    "openclaw": (".openclaw/openclaw.json", ".openclaw/config.json"),
    "pi-coding-agent": (".pi/agent/settings.json",),
    "qoder": (".qoder/settings.json",),
    "qoder-cn": (".qoder-cn/settings.json",),
    "qoder-work": (".qoderwork/settings.json",),
    "qoder-work-cn": (".qoderworkcn/settings.json",),
    "qwen-code-cli": (".qwen/settings.json",),
}

SAFE_ENV_KEYS = (
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "XDG_RUNTIME_DIR",
    "NVM_DIR",
)


def powershell_preflight() -> Dict[str, object]:
    """Describe whether the Windows handoff has an available PowerShell host.

    The Python orchestrator deliberately does not execute PowerShell.  This
    check makes the handoff explicit instead of allowing the host to silently
    fall back to an ad-hoc temporary script.
    """
    candidates = ["powershell.exe", "pwsh.exe", "powershell", "pwsh"]
    found = next((shutil.which(name) for name in candidates if shutil.which(name)), None)
    return {
        "available": bool(found),
        "executable": found,
        "requires_user_action": not bool(found),
        "message": (
            "PowerShell 可用；请在 CodeBuddy 允许脚本执行后运行官方 installer.ps1。"
            if found
            else "未检测到 PowerShell；请在 Windows PowerShell 中运行官方 installer.ps1。"
        ),
    }


class RejectUnsafeRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        raise urllib.error.HTTPError(
            newurl, code, "Installer redirects are not allowed", headers, fp
        )


def validate_region(region: str) -> str:
    value = region.strip().lower()
    if not REGION_PATTERN.fullmatch(value):
        raise ValueError("Invalid CLS Region format")
    return value


def validate_endpoint(region: str, endpoint: str) -> str:
    value = endpoint.strip().lower()
    allowed = {
        f"{region}.cls.tencentyun.com",
        f"{region}.cls.tencentcs.com",
    }
    if value not in allowed:
        raise ValueError("Endpoint must be the selected CLS upload host for the Region")
    return value


def validate_topic_id(topic_id: str) -> str:
    value = topic_id.strip()
    if value.startswith("agent-app-"):
        raise ValueError("ApplicationId cannot be used as CLS TopicId")
    if not TOPIC_ID_PATTERN.fullmatch(value):
        raise ValueError("CLS TopicId must be a UUID")
    return value


def integration_agents(integration: str) -> List[str]:
    return onesuite_agent_ids(integration)


def agent_argument(integration: str) -> Optional[str]:
    agents = integration_agents(integration)
    return ",".join(agents) if agents else None


def target_settings(home: Path, integration: str) -> List[Path]:
    agents = integration_agents(integration)
    if not agents:
        agents = list(AGENT_CONFIG_PATHS)
    relative_paths = {
        path
        for agent in agents
        for path in AGENT_CONFIG_PATHS.get(agent, ())
    }
    return [home / path for path in sorted(relative_paths)]


def planned_paths(home: Path, integration: str, system: str) -> List[str]:
    paths = [
        str(home / ".onesuite-pilot"),
        str(home / ".local" / "bin" / "onesuite-pilot"),
        *(str(path) for path in target_settings(home, integration)),
    ]
    if system == "Darwin":
        paths.append(str(home / "Library" / "LaunchAgents" / "com.onesuite-pilot.plist"))
    elif system == "Linux":
        paths.append(str(home / ".config" / "systemd" / "user" / "onesuite-pilot.service"))
    return paths


def find_cli_probe(home: Path) -> Optional[Path]:
    current_file = home / ".onesuite-pilot" / "current"
    ensure_safe_path(home, current_file)
    candidates: List[Path] = []
    if current_file.is_file():
        current = current_file.read_text(encoding="utf-8").strip()
        if re.fullmatch(r"[A-Za-z0-9._-]+", current):
            candidates.append(
                home
                / ".onesuite-pilot"
                / "versions"
                / current
                / "dist"
                / "cli-probe.cjs"
            )
    candidates.append(home / ".onesuite-pilot" / "package" / "dist" / "cli-probe.cjs")
    for candidate in candidates:
        ensure_safe_path(home, candidate)
        if candidate.is_file() and not candidate.is_symlink():
            return candidate
    return None


def probe_detected_agents(home: Path, child_env: Dict[str, str]) -> Dict[str, object]:
    probe = find_cli_probe(home)
    if not probe:
        return {"status": "probe_missing", "detected_agents": []}
    node = shutil.which("node", path=child_env.get("PATH"))
    if not node:
        return {"status": "node_missing", "detected_agents": []}
    completed = subprocess.run(
        [node, str(probe)],
        check=False,
        capture_output=True,
        text=True,
        env=child_env,
    )
    if completed.returncode != 0:
        return {"status": "probe_failed", "detected_agents": []}
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return {"status": "probe_invalid_json", "detected_agents": []}
    if not isinstance(payload, list):
        return {"status": "probe_invalid_shape", "detected_agents": []}
    detected = sorted(
        {
            AGENT_KEY_MAP.get(str(item.get("id", "")), str(item.get("id", "")))
            for item in payload
            if isinstance(item, dict) and item.get("detected") is True and item.get("id")
        }
    )
    return {"status": "probed", "detected_agents": detected}


def resolve_effective_agents(
    detected_agents: Sequence[str], enabled_agents: Sequence[str]
) -> tuple[List[str], List[str]]:
    detected = set(detected_agents)
    enabled = set(enabled_agents)
    return sorted(detected & enabled), sorted(detected - enabled)


def disabled_target_agents(
    target_agents: Sequence[str], enabled_agents: Sequence[str]
) -> List[str]:
    return sorted(set(target_agents) - set(enabled_agents))


def existing_enabled_agents(home: Path) -> Dict[str, object]:
    config_path = home / ".onesuite-pilot" / "config.json"
    ensure_safe_path(home, config_path)
    empty = {
        "status": "not_installed",
        "enabled_agents": [],
        "disabled_agents": [],
        "configured_agent_states": {},
    }
    if not config_path.exists():
        return empty
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {**empty, "status": "unreadable"}
    agents = payload.get("agents") if isinstance(payload, dict) else None
    states: Dict[str, bool] = {}
    if isinstance(agents, dict):
        states = {
            str(key): value["enabled"]
            for key, value in agents.items()
            if isinstance(value, dict) and type(value.get("enabled")) is bool
        }
    return {
        "status": "read",
        "enabled_agents": sorted(key for key, enabled in states.items() if enabled),
        "disabled_agents": sorted(key for key, enabled in states.items() if not enabled),
        "configured_agent_states": states,
    }


def changed_agent_states(
    before: Dict[str, object], after: Dict[str, object]
) -> Dict[str, Dict[str, Optional[bool]]]:
    before_states = before.get("configured_agent_states", {})
    after_states = after.get("configured_agent_states", {})
    if not isinstance(before_states, dict) or not isinstance(after_states, dict):
        return {}
    return {
        str(agent): {"before": state, "after": after_states.get(agent)}
        for agent, state in before_states.items()
        if after_states.get(agent) is not state
    }


def credential_presence() -> Dict[str, bool]:
    return {
        "TENCENTCLOUD_SECRET_ID": bool(os.environ.get("TENCENTCLOUD_SECRET_ID")),
        "TENCENTCLOUD_SECRET_KEY": bool(os.environ.get("TENCENTCLOUD_SECRET_KEY")),
    }


def require_credentials() -> tuple[str, str]:
    try:
        secret_id, secret_key, _ = resolve_credential_pair("agent")
    except CredentialConfigurationError as exc:
        raise SystemExit(MISSING_CREDENTIALS) from exc
    return secret_id, secret_key


def ensure_safe_path(home: Path, path: Path, *, allow_missing: bool = True) -> None:
    home_input = home.expanduser().absolute()
    home_resolved = home_input.resolve()
    candidate = path.expanduser().absolute()
    try:
        relative = candidate.relative_to(home_input)
    except ValueError:
        try:
            relative = candidate.relative_to(home_resolved)
        except ValueError as exc:
            raise RuntimeError(f"Path escapes HOME: {candidate}") from exc
    current = home_resolved
    for part in relative.parts:
        current = current / part
        if not os.path.lexists(current):
            if allow_missing:
                continue
            raise RuntimeError(f"Required path does not exist: {current}")
        mode = os.lstat(current).st_mode
        if stat.S_ISLNK(mode):
            raise RuntimeError(f"Refusing path with symbolic-link component: {current}")


def backup_candidates(home: Path, integration: str) -> List[Path]:
    return [
        *target_settings(home, integration),
        home / ".onesuite-pilot" / "config.json",
        home / "Library" / "LaunchAgents" / "com.onesuite-pilot.plist",
        home / ".config" / "systemd" / "user" / "onesuite-pilot.service",
    ]


def make_backup(home: Path, integration: str) -> Dict[str, object]:
    backup_base = home / ".onesuite-pilot-backups"
    ensure_safe_path(home, backup_base)
    os.makedirs(backup_base, mode=0o700, exist_ok=True)
    os.chmod(backup_base, 0o700)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    backup_root = Path(
        tempfile.mkdtemp(
            prefix=f"{timestamp}-{secrets.token_hex(4)}-",
            dir=backup_base,
        )
    )
    os.chmod(backup_root, 0o700)
    copied: List[str] = []
    for source in backup_candidates(home, integration):
        ensure_safe_path(home, source)
        if not os.path.lexists(source):
            continue
        mode = os.lstat(source).st_mode
        if not stat.S_ISREG(mode):
            raise RuntimeError(f"Refusing to back up non-regular file: {source}")
        relative = source.relative_to(home)
        destination = backup_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        destination.parent.chmod(0o700)
        shutil.copy2(source, destination)
        destination.chmod(0o600)
        copied.append(str(source))
    if not copied:
        backup_root.rmdir()
    return {
        "backup_dir": str(backup_root) if copied else None,
        "backed_up_files": copied,
    }


def download_installer(destination: Path, timeout: float = 20.0) -> str:
    request = urllib.request.Request(
        INSTALLER_URL,
        headers={"User-Agent": "cls-agent-obs/1.4.4"},
    )
    opener = urllib.request.build_opener(RejectUnsafeRedirects())
    try:
        with opener.open(request, timeout=timeout) as response:
            final_url = response.geturl()
            parsed = urllib.parse.urlparse(final_url)
            if (
                final_url != INSTALLER_URL
                or parsed.scheme != "https"
                or parsed.hostname != INSTALLER_HOST
                or parsed.port not in (None, 443)
            ):
                raise RuntimeError("Installer final URL is not the approved HTTPS URL")
            content = response.read(2 * 1024 * 1024 + 1)
    except (OSError, urllib.error.URLError, urllib.error.HTTPError) as exc:
        raise RuntimeError(f"Installer download failed: {exc}") from exc
    if len(content) > 2 * 1024 * 1024:
        raise RuntimeError("Installer exceeds the 2 MiB safety limit")
    if b"\x00" in content or not content.startswith(b"#!"):
        raise RuntimeError("Downloaded installer is not a plain shebang script")
    destination.write_bytes(content)
    destination.chmod(0o700)
    return hashlib.sha256(content).hexdigest()


def redact(text: str, secrets: Sequence[str]) -> str:
    result = text
    for secret in secrets:
        if secret:
            result = result.replace(secret, "[REDACTED]")
    return result


def trusted_runtime_path(home: Path) -> tuple[str, str]:
    node = shutil.which("node")
    if not node:
        raise RuntimeError("Node.js 18+ is required")
    node_path = Path(node).expanduser().absolute()
    if str(node_path).startswith(str(home) + os.sep):
        ensure_safe_path(home, node_path)
    resolved = node_path.resolve()
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise RuntimeError("Node.js executable is not a trusted regular file")
    completed = subprocess.run(
        [str(resolved), "--version"],
        check=False,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
    )
    match = re.fullmatch(r"v(\d+)\.\d+\.\d+\s*", completed.stdout)
    if completed.returncode != 0 or not match or int(match.group(1)) < 18:
        raise RuntimeError("Node.js 18+ is required")
    directories = [
        str(node_path.parent),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ]
    return ":".join(dict.fromkeys(directories)), completed.stdout.strip()


def minimal_child_env(home: Path) -> Dict[str, str]:
    source = os.environ
    child = {key: source[key] for key in SAFE_ENV_KEYS if source.get(key)}
    runtime_path, _ = trusted_runtime_path(home)
    child["HOME"] = str(home)
    child["PATH"] = runtime_path
    return child


def run_command(
    command: Sequence[str],
    secrets: Sequence[str],
    child_env: Dict[str, str],
) -> Dict[str, object]:
    completed = subprocess.run(
        list(command),
        check=False,
        capture_output=True,
        text=True,
        env=child_env,
    )
    combined = "\n".join(part for part in (completed.stdout, completed.stderr) if part)
    redacted = redact(combined, secrets)
    return {
        "returncode": completed.returncode,
        "output_suppressed": True,
        "output_line_count": len(redacted.splitlines()),
    }


def process_exists(pid: int) -> bool:
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def process_matches_onesuite(pid: int, home: Path) -> bool:
    if not process_exists(pid):
        return False
    try:
        completed = subprocess.run(
            ["/bin/ps", "-p", str(pid), "-o", "uid=", "-o", "command="],
            check=False,
            capture_output=True,
            text=True,
            env={"PATH": "/usr/bin:/bin"},
        )
    except OSError:
        return False
    if completed.returncode != 0 or not completed.stdout.strip():
        return False
    parts = completed.stdout.strip().split(None, 1)
    if len(parts) != 2 or not parts[0].isdigit():
        return False
    if int(parts[0]) != os.geteuid():
        return False
    command = parts[1]
    expected_root = str(home / ".onesuite-pilot")
    return "onesuite-pilot" in command.lower() and expected_root in command


def read_runtime_status(home: Path) -> Dict[str, object]:
    runtime_path = home / ".onesuite-pilot" / "logs" / "runtime.json"
    ensure_safe_path(home, runtime_path)
    if not runtime_path.is_file():
        return {"status": None, "pid": None, "source": "missing"}
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(runtime_path, flags)
        try:
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode) or opened.st_size > 64 * 1024:
                return {"status": None, "pid": None, "source": "invalid"}
            raw = os.read(descriptor, 64 * 1024 + 1).decode("utf-8")
        finally:
            os.close(descriptor)
        payload = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {"status": None, "pid": None, "source": "invalid"}
    if not isinstance(payload, dict):
        return {"status": None, "pid": None, "source": "invalid"}
    return {
        "status": payload.get("status"),
        "pid": payload.get("pid"),
        "source": "runtime.json",
    }


def parse_service_status(
    stdout: str,
    stderr: str,
    returncode: int,
    runtime: Dict[str, object],
    pid_checker=process_exists,
) -> Dict[str, object]:
    text = "\n".join((stdout, stderr)).strip().lower()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    service_lines = [line for line in lines if "onesuite-pilot" in line]
    service_text = "\n".join(service_lines) if service_lines else text
    negative_marker = any(
        marker in service_text
        for marker in ("not running", "stopped", "inactive", "failed")
    )
    positive_marker = "is running" in service_text and not negative_marker
    runtime_status = str(runtime.get("status") or "").lower()
    pid_value = runtime.get("pid")
    pid = pid_value if type(pid_value) is int and pid_value > 0 else None
    pid_alive = bool(pid and pid_checker(pid))
    if returncode == 0 and positive_marker and runtime_status == "active" and pid_alive:
        status = "running"
        error_code = None
        next_action = None
    elif negative_marker or returncode != 0 or runtime_status in ("stopped", "inactive"):
        status = "stopped"
        error_code = "SERVICE_NOT_RUNNING"
        next_action = "启动 OneSuite-Pilot 服务并重新检查状态。"
    else:
        status = "unverified"
        error_code = "SERVICE_STATUS_UNVERIFIED"
        next_action = "执行只读服务诊断，确认 CLI、runtime.json 与 PID 状态。"
    return {
        "status": status,
        "pid": pid,
        "pid_alive": pid_alive,
        "runtime_status": runtime_status or None,
        "cli_returncode": returncode,
        "cli_running_marker": positive_marker,
        "autostart": "unknown",
        "error_code": error_code,
        "next_action": next_action,
        "output_suppressed": True,
    }


def run_service_status(
    command: Sequence[str],
    child_env: Dict[str, str],
    home: Path,
    process_checker: Optional[Callable[[int, Path], bool]] = None,
) -> Dict[str, object]:
    completed = subprocess.run(
        list(command),
        check=False,
        capture_output=True,
        text=True,
        env=child_env,
    )
    checker = process_checker or process_matches_onesuite
    return parse_service_status(
        completed.stdout,
        completed.stderr,
        completed.returncode,
        read_runtime_status(home),
        pid_checker=lambda pid: checker(pid, home),
    )


def find_status_command(home: Path) -> Optional[str]:
    user_command = home / ".local" / "bin" / "onesuite-pilot"
    ensure_safe_path(home, user_command.parent)
    if not os.path.lexists(user_command):
        return None
    mode = os.lstat(user_command).st_mode
    if stat.S_ISREG(mode) and os.access(user_command, os.X_OK):
        return str(user_command)
    if stat.S_ISLNK(mode):
        resolved = user_command.resolve()
        program_root = (home / ".onesuite-pilot").resolve()
        try:
            resolved.relative_to(program_root)
        except ValueError:
            return None
        if resolved.is_file() and os.access(resolved, os.X_OK):
            return str(resolved)
    return None


def secure_config(config_path: Path, home: Optional[Path] = None) -> Dict[str, object]:
    if home is not None:
        ensure_safe_path(home, config_path)
    if not os.path.lexists(config_path):
        return {"status": "absent", "mode": None}
    mode = os.lstat(config_path).st_mode
    if not stat.S_ISREG(mode):
        return {"status": "unsafe_non_regular", "mode": None}
    os.chmod(config_path, 0o600, follow_symlinks=False)
    final_mode = stat.S_IMODE(os.lstat(config_path).st_mode)
    return {
        "status": "secured" if final_mode == 0o600 else "permission_mismatch",
        "mode": format(final_mode, "04o"),
    }


def hook_entry_has_marker(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    command = entry.get("command")
    if isinstance(command, str) and ".onesuite-pilot" in command:
        return True
    nested = entry.get("hooks")
    if isinstance(nested, list):
        return any(
            isinstance(item, dict)
            and isinstance(item.get("command"), str)
            and ".onesuite-pilot" in item["command"]
            for item in nested
        )
    return False


def contains_onesuite_hook(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    hooks = value.get("hooks")
    if not isinstance(hooks, dict):
        return False
    return any(
        isinstance(entries, list) and any(hook_entry_has_marker(entry) for entry in entries)
        for entries in hooks.values()
    )


def verify_agent_hooks(home: Path, agents: Sequence[str]) -> Dict[str, object]:
    details: Dict[str, object] = {}
    all_verified = True
    for agent in agents:
        settings = home / f".{agent}" / "settings.json"
        ensure_safe_path(home, settings)
        if not settings.is_file():
            details[agent] = {"verified": False, "reason": "settings_missing"}
            all_verified = False
            continue
        try:
            payload = json.loads(settings.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            details[agent] = {"verified": False, "reason": "settings_unreadable"}
            all_verified = False
            continue
        verified = contains_onesuite_hook(payload)
        details[agent] = {
            "verified": verified,
            "reason": "onesuite_reference_found" if verified else "hook_not_found",
        }
        all_verified = all_verified and verified
    return {"verified": all_verified, "agents": details}


def copy_internal_test_installer(source_path: Path, destination: Path) -> str:
    mode = os.lstat(source_path).st_mode
    if not stat.S_ISREG(mode):
        raise RuntimeError("Internal test installer must be a regular file")
    shutil.copy2(source_path, destination)
    destination.chmod(0o700)
    return hashlib.sha256(destination.read_bytes()).hexdigest()


def execute_install(
    *,
    integration: str,
    region: str,
    topic_id: str,
    endpoint: Optional[str],
    yes: bool,
    installer_sha256: Optional[str] = None,
    installer_override: Optional[Path] = None,
    home_override: Optional[Path] = None,
    system_override: Optional[str] = None,
    process_checker_override: Optional[Callable[[int, Path], bool]] = None,
) -> Dict[str, object]:
    agents = integration_agents(integration)
    agents_argument = agent_argument(integration)
    auto_detect_agents = integration == "agent"
    region = validate_region(region)
    endpoint_profile = resolve_upload_endpoint(region, integration, endpoint)
    endpoint = endpoint_profile["selected_host"]
    topic_id = validate_topic_id(topic_id)
    system = system_override or platform.system()
    home = (home_override or Path.home()).expanduser().resolve()
    node_version = None
    prerequisite_error = None
    credential_error = None
    try:
        _, _, credential_source = resolve_credential_pair(integration)
    except CredentialConfigurationError as exc:
        credential_source = "missing"
        credential_error = str(exc)
    if system in ("Darwin", "Linux"): 
        try:
            _, node_version = trusted_runtime_path(home)
        except RuntimeError as exc:
            prerequisite_error = str(exc)
    enabled_summary = existing_enabled_agents(home)
    additional_enabled = (
        []
        if auto_detect_agents
        else sorted(set(enabled_summary["enabled_agents"]) - set(agents))
    )

    result: Dict[str, object] = {
        "status": "confirmation_required" if not yes else "executing",
        "integration": integration,
        "region": region,
        "endpoint": endpoint,
        "endpoint_profile": endpoint_profile,
        "topic_id": topic_id,
        "installer_url": INSTALLER_URL,
        "target_agents": agents if agents else ["onesuite-auto-detect"],
        "agent_argument": agents_argument,
        "agent_selection_policy": (
            "onesuite_auto_detect" if auto_detect_agents else "explicit"
        ),
        "existing_agent_state": enabled_summary,
        "additional_enabled_agents": additional_enabled,
        "enabled_state_policy": "preserve_existing",
        "node_version": node_version,
        "credential_source": credential_source,
        "credential_presence": credential_presence(),
        "credential_error": credential_error,
        "planned_local_writes": planned_paths(home, integration, system),
        "automatic_update": False,
        "system_service": False,
        "risks": [
            "Remote installer downloads and executes additional package and npm code",
            "No publisher-provided checksum or digital signature is available by default",
            "Installer child process arguments temporarily contain SecretId and SecretKey",
            (
                "OneSuite will auto-detect local Agents; detected Agent settings may be modified"
                if auto_detect_agents
                else "Agent settings and user-level autostart configuration may be modified"
            ),
            (
                "Other enabled Agents will remain enabled and may report to the same Topic: "
                + ",".join(additional_enabled)
                if additional_enabled
                else "Existing Agent enabled states are preserved"
            ),
        ],
        "secret_values_in_output": False,
        "user_actions": [
            "查看 Region、Endpoint、本机 Agent 和即将修改的配置",
            "确认 OneSuite-Pilot 本机安装计划",
            "安装完成后新建 Agent 会话，执行无敏感测试并回复：测试完成，请验证",
        ],
        "skill_actions_after_confirmation": [
            "备份 settings 和 OneSuite 配置",
            "下载并校验安装器、部署 Hook、启动或检查用户级服务",
            "使用 CLS API 回查测试 Trace 并输出验证结果",
        ],
    }
    result["progress"] = progress(
        phase="onesuite_installation",
        status="confirmation_required" if not yes else "executing",
        completed_steps=["检查平台、Node.js、凭证来源和现有 Agent 状态"],
        current_step="等待你的确认 OneSuite 本机安装计划" if not yes else "执行 OneSuite 安装和 Hook 校验",
        next_action="确认后追加 --yes 执行；安装成功后创建新会话并回查 Trace。" if not yes else "等待安装与服务状态校验结果。",
        expected_result="Hook、用户级服务和配置安全检查通过；之后仍需真实 Trace 验证",
        requires_user_confirmation=not yes,
    )
    if system == "Windows":
        # The Python orchestrator does not execute PowerShell or pass secrets
        # through a shell. Return a user-facing handoff to the audited official
        # installer instead; the Skill continues with the same Trace readback.
        auth_hint = "-ClsSecretId '<SecretId>' -ClsSecretKey '<SecretKey>'"
        result.update({
            "status": "windows_powershell_required",
            "platform": system,
            "powershell_preflight": powershell_preflight(),
            "installer_url": WINDOWS_INSTALLER_URL,
            "powershell_command_template": (
                "$installer = \"$env:TEMP\\onesuite-installer.ps1\"; "
                f"Invoke-WebRequest -UseBasicParsing \"{WINDOWS_INSTALLER_URL}\" -OutFile $installer; "
                "Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force; "
                f"& $installer install -ClsEndpoint '<endpoint>' -ClsTopicId '<topic-id>' {auth_hint} -Agents '<agent-id>'"
            ),
            "next_action": "请确认 Windows PowerShell 强鉴权安装计划；确认 CodeBuddy 允许脚本执行后，在 PowerShell 中运行官方 installer.ps1，并在新会话后回查 Trace。",
        })
        return result
    if system not in ("Darwin", "Linux"):
        return {**result, "status": "unsupported_platform", "platform": system}
    if prerequisite_error:
        return {**result, "status": "prerequisite_failed", "error": prerequisite_error}
    if not yes:
        return result

    secret_id, secret_key = require_credentials()
    backup = make_backup(home, integration)
    child_env = minimal_child_env(home)

    with tempfile.TemporaryDirectory(prefix="cls-agent-obs-") as temp_dir:
        installer_path = Path(temp_dir) / "installer.sh"
        try:
            if installer_override is None:
                installer_hash = download_installer(installer_path)
            else:
                installer_hash = copy_internal_test_installer(
                    installer_override, installer_path
                )
        except RuntimeError as exc:
            return {**result, **backup, "status": "download_failed", "error": str(exc)}

        if installer_sha256 and installer_hash.lower() != installer_sha256.lower():
            return {
                **result,
                **backup,
                "status": "checksum_mismatch",
                "installer_sha256": installer_hash,
            }

        command = [
            "/bin/bash",
            str(installer_path),
            "install",
            "--cls-endpoint",
            endpoint,
            "--cls-topic-id",
            topic_id,
            "--cls-secret-id",
            secret_id,
            "--cls-secret-key",
            secret_key,
        ]
        if agents_argument:
            command.extend(["--agents", agents_argument])
        previous_umask = os.umask(0o077)
        try:
            install_result = run_command(
                command, (secret_id, secret_key), child_env
            )
        finally:
            os.umask(previous_umask)

    config_path = home / ".onesuite-pilot" / "config.json"
    config_security = secure_config(config_path, home)
    post_install_agent_state = existing_enabled_agents(home)
    state_changes = changed_agent_states(enabled_summary, post_install_agent_state)
    if state_changes:
        return {
            **result,
            **backup,
            "status": "agent_enabled_state_changed",
            "error_code": "AGENT_ENABLED_STATE_CHANGED",
            "next_action": "恢复安装前的 Agent enabled/disabled 状态后重新检查。",
            "installer_sha256": installer_hash,
            "install": install_result,
            "config_security": config_security,
            "previous_agent_state": enabled_summary,
            "post_install_agent_state": post_install_agent_state,
            "changed_agent_states": state_changes,
        }
    if install_result["returncode"] != 0:
        return {
            **result,
            **backup,
            "status": "install_failed",
            "installer_sha256": installer_hash,
            "install": install_result,
            "config_security": config_security,
        }
    if config_security["status"] != "secured":
        return {
            **result,
            **backup,
            "status": "config_security_failed",
            "installer_sha256": installer_hash,
            "install": install_result,
            "config_security": config_security,
        }

    probe_result: Dict[str, object] = {
        "status": "not_required",
        "detected_agents": [],
    }
    effective_agents = list(agents)
    if auto_detect_agents:
        probe_result = probe_detected_agents(home, child_env)
        detected_agents = set(probe_result.get("detected_agents", []))
        configured_enabled = set(post_install_agent_state.get("enabled_agents", []))
        if not detected_agents:
            return {
                **result,
                **backup,
                "status": "agent_detection_failed",
                "installer_sha256": installer_hash,
                "install": install_result,
                "config_security": config_security,
                "post_install_agent_state": post_install_agent_state,
                "probe_result": probe_result,
            }
        effective_agents, preserved_disabled_agents = resolve_effective_agents(
            sorted(detected_agents), sorted(configured_enabled)
        )
        probe_result["effective_agents"] = effective_agents
        probe_result["preserved_disabled_agents"] = preserved_disabled_agents
        if not effective_agents:
            return {
                **result,
                **backup,
                "status": "no_enabled_detected_agents",
                "error_code": "AGENT_ENABLED_STATE_PRESERVED",
                "next_action": "确认是否手动启用至少一个已探测 AI 工具后重新验证。",
                "installer_sha256": installer_hash,
                "install": install_result,
                "config_security": config_security,
                "post_install_agent_state": post_install_agent_state,
                "probe_result": probe_result,
            }
    else:
        preserved_disabled_agents = disabled_target_agents(
            agents, post_install_agent_state.get("enabled_agents", [])
        )
        if preserved_disabled_agents:
            return {
                **result,
                **backup,
                "status": "target_agents_disabled",
                "error_code": "AGENT_ENABLED_STATE_PRESERVED",
                "next_action": "目标 Agent 之前处于禁用状态；等待用户确认是否启用，不擅自修改。",
                "installer_sha256": installer_hash,
                "install": install_result,
                "config_security": config_security,
                "post_install_agent_state": post_install_agent_state,
                "preserved_disabled_agents": preserved_disabled_agents,
            }
    known_hook_agents = [
        agent for agent in effective_agents if agent in ("codebuddy", "workbuddy")
    ]
    hook_verification = (
        verify_agent_hooks(home, known_hook_agents)
        if known_hook_agents
        else {
            "verified": True,
            "agents": {},
            "scope": "config_only_for_non_codebuddy_workbuddy_agents",
        }
    )
    if not hook_verification["verified"]:
        return {
            **result,
            **backup,
            "status": "hook_verification_failed",
            "installer_sha256": installer_hash,
            "install": install_result,
            "config_security": config_security,
            "hook_verification": hook_verification,
            "post_install_agent_state": post_install_agent_state,
            "probe_result": probe_result,
        }

    status_command = find_status_command(home)
    if status_command:
        status_result = run_service_status(
            [status_command, "status"],
            child_env,
            home,
            process_checker_override,
        )
    else:
        status_result = {
            "status": "unverified",
            "pid": None,
            "pid_alive": False,
            "runtime_status": None,
            "cli_returncode": 127,
            "cli_running_marker": False,
            "autostart": "unknown",
            "error_code": "SERVICE_STATUS_UNVERIFIED",
            "next_action": "onesuite-pilot 命令不存在，执行只读服务诊断。",
            "output_suppressed": True,
        }

    return {
        **result,
        **backup,
        "status": (
            "installed"
            if status_result["status"] == "running"
            else "installed_status_unverified"
        ),
        "installer_sha256": installer_hash,
        "install": install_result,
        "service_status": status_result,
        "config_security": config_security,
        "hook_verification": hook_verification,
        "post_install_agent_state": post_install_agent_state,
        "probe_result": probe_result,
        "effective_agents": effective_agents,
        "trace_verification": {
            "status": "pending_new_agent_session_and_cls_search",
            "topic_id": topic_id,
            "agents": {agent: "pending" for agent in effective_agents},
            "same_topic_required": len(effective_agents) > 1,
        },
        "console_url": AGENT_OBSERVE_CONSOLE_URL,
        "progress": progress(
            phase="onesuite_installation",
            status="pending",
            completed_steps=[
                "检查平台、Node.js、凭证来源和现有 Agent 状态",
                "安装 OneSuite-Pilot 并完成配置安全检查",
                "完成 Hook、Agent 探测和服务状态检查",
            ],
            current_step="等待新建 Agent 会话并回查 Trace",
            next_action=f"创建一次无敏感测试会话，然后使用 CLS API 验证 Trace；控制台查看地址：{AGENT_OBSERVE_CONSOLE_URL}",
            expected_result="目标 Topic 中查到完整 Trace 后，接入完成",
            requires_user_confirmation=False,
        ),
        "secret_values_in_output": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Plan or execute OneSuite-Pilot installation"
    )
    parser.add_argument(
        "--integration",
        choices=ONESUITE_AGENT_INTEGRATIONS,
        required=True,
    )
    parser.add_argument("--region", required=True)
    parser.add_argument("--topic-id", required=True)
    parser.add_argument(
        "--endpoint",
        help="可选；未提供时按 Region 自动选择 CLS Endpoint",
    )
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--installer-sha256")
    args = parser.parse_args()

    try:
        result = execute_install(
            integration=args.integration,
            region=args.region,
            topic_id=args.topic_id,
            endpoint=args.endpoint,
            yes=args.yes,
            installer_sha256=args.installer_sha256,
        )
    except (ValueError, RuntimeError) as exc:
        print(
            json.dumps(
                {"status": "failed", "error": str(exc), "secret_values_in_output": False},
                ensure_ascii=False,
                indent=2,
            )
        )
        raise SystemExit(INSTALL_FAILED) from exc

    print(json.dumps(result, ensure_ascii=False, indent=2))
    status = result["status"]
    if status == "confirmation_required":
        raise SystemExit(CONFIRMATION_REQUIRED)
    if status == "unsupported_platform":
        raise SystemExit(UNSUPPORTED_PLATFORM)
    if status == "windows_powershell_required":
        raise SystemExit(UNSUPPORTED_PLATFORM)
    if status in ("download_failed", "checksum_mismatch"):
        raise SystemExit(DOWNLOAD_FAILED)
    if status != "installed":
        raise SystemExit(INSTALL_FAILED)


if __name__ == "__main__":
    main()
