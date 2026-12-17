#!/usr/bin/env python3
"""Prepare a verified OneSuite-Pilot installation for the user to run.

Responsibility split (since 1.0.29):

* The Skill reads the publisher manifest, verifies the package SHA-256,
  detects local Agents from the declarative ``agents.d`` rules inside the
  verified package (no downloaded code is executed), lets the user choose
  Agents, backs up affected configuration, and writes a one-line install
  script containing pinned URLs, SHA-256 values and parameters.
* The user runs that script in their own terminal. The script re-downloads
  the installer and package, verifies both SHA-256 values, reads
  SecretId/SecretKey with hidden input, and runs the installer. The Skill
  never downloads-and-executes the installer and never handles the keys
  used for installation.
* After the user reports completion, ``--verify-installation`` performs
  read-only checks (plus tightening ``config.json`` to 0600).

Modes:
  (default)               plan: verify, detect, select Agents
  --yes                   prepare: back up and write the install script
  --verify-installation   post-install checks against the saved plan
"""

from __future__ import annotations

import argparse
import fnmatch
import glob
import hashlib
import io
import json
import os
import platform
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from credential_compat import credential_file_path
from endpoint_resolver import resolve_upload_endpoint
from integration_catalog import ONESUITE_AGENT_INTEGRATIONS, onesuite_agent_ids
from progress import AGENT_OBSERVE_CONSOLE_URL, progress

CONFIRMATION_REQUIRED = 2
INSTALL_FAILED = 10
UNSUPPORTED_PLATFORM = 11
DOWNLOAD_FAILED = 12

INSTALLER_HOST = "onesuite-pilot-1254077820.cos.ap-shanghai.myqcloud.com"
COS_BASE_URL = f"https://{INSTALLER_HOST}/onesuite-pilot"
MANIFEST_URL = f"{COS_BASE_URL}/manifest.json"
INSTALLER_URL = f"{COS_BASE_URL}/installer.sh"
WINDOWS_INSTALLER_URL = f"{COS_BASE_URL}/installer.ps1"
PACKAGE_NAME = "onesuite-pilot"
STATE_DIR_NAME = ".onesuite-pilot-install"

MANIFEST_MAX_BYTES = 64 * 1024
INSTALLER_MAX_BYTES = 2 * 1024 * 1024
PACKAGE_MAX_BYTES = 64 * 1024 * 1024
AGENT_DEF_MAX_BYTES = 256 * 1024

# Manifest capability meaning the installer reads credentials from
# ONESUITE_PILOT_CLS_SECRET_ID / ONESUITE_PILOT_CLS_SECRET_KEY.
CREDENTIAL_ENV_CAPABILITY = "credential-env"

# Agents never offered through OneSuite by this Skill.
HIDDEN_AGENT_IDS = {
    "dsh": "DeepSeek Harness 走 Skill 原生 DSH 插件接入（references/deepseek-harness.md），不经过 OneSuite，避免重复上报。",
}

# Agents whose OneSuite probe additionally requires a resolvable CLI (the
# installer binds to the CLI entry); a config directory alone is not enough.
COMMAND_REQUIRED_AGENTS = {"openclaw"}

VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(?:[-.][0-9A-Za-z.]+)?$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
AGENT_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
REGION_PATTERN = re.compile(r"^[a-z]{2}-[a-z0-9-]+$")
ENDPOINT_PATTERN = re.compile(r"^[a-z]{2}-[a-z0-9-]+\.cls\.(?:tencentcs|tencentyun)\.com$")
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
    "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "TMPDIR",
    "XDG_RUNTIME_DIR", "NVM_DIR", "SYSTEMROOT", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def validate_region(region: str) -> str:
    value = region.strip().lower()
    if not REGION_PATTERN.fullmatch(value):
        raise ValueError("Invalid CLS Region format")
    return value


def validate_topic_id(topic_id: str) -> str:
    value = topic_id.strip()
    if value.startswith("agent-app-"):
        raise ValueError("ApplicationId cannot be used as CLS TopicId")
    if not TOPIC_ID_PATTERN.fullmatch(value):
        raise ValueError("CLS TopicId must be a UUID")
    return value.lower()


def integration_agents(integration: str) -> List[str]:
    return onesuite_agent_ids(integration)


def parse_agent_list(value: Optional[str]) -> List[str]:
    if not value:
        return []
    agents = [item.strip().lower() for item in value.split(",") if item.strip()]
    for agent in agents:
        if not AGENT_ID_PATTERN.fullmatch(agent):
            raise ValueError(f"Invalid Agent ID: {agent}")
    return sorted(dict.fromkeys(agents))


# ---------------------------------------------------------------------------
# Verified downloads (data only; nothing downloaded is executed by the Skill)
# ---------------------------------------------------------------------------


class RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        raise urllib.error.HTTPError(newurl, code, "Redirects are not allowed", headers, fp)


def https_get(url: str, max_bytes: int, timeout: float = 30.0) -> bytes:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != INSTALLER_HOST or parsed.port not in (None, 443):
        raise RuntimeError(f"Refusing non-approved URL: {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "tencentcloud-agentobs-skill/1.0.41"})
    opener = urllib.request.build_opener(RejectRedirects())
    try:
        with opener.open(request, timeout=timeout) as response:
            if response.geturl() != url:
                raise RuntimeError("Download final URL differs from the approved URL")
            content = response.read(max_bytes + 1)
    except (OSError, urllib.error.URLError, urllib.error.HTTPError) as exc:
        raise RuntimeError(f"Download failed: {url}: {exc}") from exc
    if len(content) > max_bytes:
        raise RuntimeError(f"Download exceeds the {max_bytes} byte safety limit: {url}")
    return content


def _optional_sha256(manifest: Dict[str, object], key: str) -> Optional[str]:
    value = manifest.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not SHA256_PATTERN.fullmatch(value.lower()):
        raise RuntimeError(f"Manifest field {key} is not a SHA-256 hex digest")
    return value.lower()


def parse_manifest(raw: bytes) -> Dict[str, object]:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("OneSuite manifest is not valid JSON") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("OneSuite manifest must be a JSON object")
    version = payload.get("version")
    if not isinstance(version, str) or not VERSION_PATTERN.fullmatch(version):
        raise RuntimeError("OneSuite manifest version is invalid")
    expected_package_url = f"{COS_BASE_URL}/{version}/{PACKAGE_NAME}.tar.gz"
    if payload.get("package_url_tar") != expected_package_url:
        raise RuntimeError("OneSuite manifest package URL is not the approved versioned COS path")
    package_sha256 = _optional_sha256(payload, "sha256_tar")
    if not package_sha256:
        raise RuntimeError("OneSuite manifest does not publish sha256_tar")
    capabilities = payload.get("capabilities") or []
    if not isinstance(capabilities, list) or not all(isinstance(item, str) for item in capabilities):
        raise RuntimeError("OneSuite manifest capabilities must be a list of strings")
    return {
        "version": version,
        "git_commit": payload.get("git_commit") if isinstance(payload.get("git_commit"), str) else None,
        "released_at": payload.get("released_at") if isinstance(payload.get("released_at"), str) else None,
        "package_url_tar": expected_package_url,
        "sha256_tar": package_sha256,
        "sha256_installer_sh": _optional_sha256(payload, "sha256_installer_sh"),
        "sha256_installer_ps1": _optional_sha256(payload, "sha256_installer_ps1"),
        "capabilities": sorted(set(capabilities)),
    }


def fetch_manifest() -> Dict[str, object]:
    return parse_manifest(https_get(MANIFEST_URL, MANIFEST_MAX_BYTES, timeout=15.0))


def fetch_verified_package(manifest: Dict[str, object]) -> bytes:
    content = https_get(str(manifest["package_url_tar"]), PACKAGE_MAX_BYTES, timeout=120.0)
    if hashlib.sha256(content).hexdigest() != manifest["sha256_tar"]:
        raise RuntimeError("OneSuite package SHA-256 does not match the manifest")
    return content


def installer_digest(manifest: Dict[str, object], windows: bool) -> Dict[str, object]:
    """Hash the current installer in memory; it is never saved or run by the Skill."""
    url = WINDOWS_INSTALLER_URL if windows else INSTALLER_URL
    published = manifest.get("sha256_installer_ps1" if windows else "sha256_installer_sh")
    content = https_get(url, INSTALLER_MAX_BYTES, timeout=30.0)
    if b"\x00" in content or (not windows and not content.startswith(b"#!")):
        raise RuntimeError("Downloaded installer is not a plain text script")
    digest = hashlib.sha256(content).hexdigest()
    if published and digest != published:
        raise RuntimeError("OneSuite installer SHA-256 does not match the manifest")
    return {
        "url": url,
        "sha256": digest,
        "verification": "manifest" if published else "pinned_at_plan_time",
    }


def read_agent_definitions(package: bytes) -> List[Dict[str, object]]:
    """Read declarative agents.d/*.json from the verified tarball without extracting."""
    definitions: List[Dict[str, object]] = []
    with tarfile.open(fileobj=io.BytesIO(package), mode="r:gz") as bundle:
        for member in bundle.getmembers():
            if not member.isfile() or member.size > AGENT_DEF_MAX_BYTES:
                continue
            if not fnmatch.fnmatch(member.name, f"{PACKAGE_NAME}/agents.d/*.json"):
                continue
            handle = bundle.extractfile(member)
            if handle is None:
                continue
            try:
                payload = json.loads(handle.read().decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if isinstance(payload, dict):
                definitions.append(payload)
    if not definitions:
        raise RuntimeError("OneSuite package does not contain agents.d definitions")
    return definitions


# ---------------------------------------------------------------------------
# Agent detection (pure Python, read-only)
# ---------------------------------------------------------------------------


def _expand_detect_path(raw: str, home: Path) -> Optional[str]:
    value = raw.strip()
    if value.startswith("~"):
        value = str(home) + value[1:]
    value = os.path.expandvars(value)
    if "$" in value or "%" in value or not value:
        return None  # unresolved variable such as an unset $HERMES_HOME
    return value


def detect_agents(
    definitions: Sequence[Dict[str, object]],
    home: Path,
    search_path: Optional[str] = None,
) -> Dict[str, object]:
    found: Dict[str, Dict[str, object]] = {}
    for definition in definitions:
        raw_id = str(definition.get("id", ""))
        agent_id = AGENT_KEY_MAP.get(raw_id, raw_id)
        if not AGENT_ID_PATTERN.fullmatch(agent_id):
            continue
        rules = definition.get("detect") or definition.get("detection") or {}
        if not isinstance(rules, dict):
            rules = {}
        evidence = None
        path_rules = [] if agent_id in COMMAND_REQUIRED_AGENTS else (rules.get("paths") or [])
        for raw_path in path_rules:
            if not isinstance(raw_path, str):
                continue
            expanded = _expand_detect_path(raw_path, home)
            if not expanded:
                continue
            matches = glob.glob(expanded) if any(ch in expanded for ch in "*?[") else (
                [expanded] if os.path.exists(expanded) else []
            )
            if matches:
                evidence = matches[0]
                break
        if evidence is None:
            for command in rules.get("commands") or []:
                if isinstance(command, str) and re.fullmatch(r"[A-Za-z0-9._-]+", command):
                    if shutil.which(command, path=search_path):
                        evidence = f"command: {command}"
                        break
        entry = found.setdefault(
            agent_id,
            {
                "id": agent_id,
                "display_name": str(definition.get("displayName") or agent_id),
                "detected": False,
                "detection_evidence": None,
            },
        )
        if evidence and not entry["detected"]:
            entry["detected"] = True
            entry["detection_evidence"] = evidence[:200]
    hidden = [
        {"id": agent_id, "display_name": found[agent_id]["display_name"], "reason": reason}
        for agent_id, reason in HIDDEN_AGENT_IDS.items()
        if agent_id in found and found[agent_id]["detected"]
    ]
    detected = [
        entry for agent_id, entry in sorted(found.items())
        if entry["detected"] and agent_id not in HIDDEN_AGENT_IDS
    ]
    return {"status": "detected", "definitions": sorted(found), "detected": detected, "hidden": hidden}


def resolve_target_agents(
    integration: str, explicit_agents: Sequence[str], probe: Dict[str, object]
) -> Dict[str, object]:
    requested = list(explicit_agents) or integration_agents(integration)
    detected_ids = {str(item["id"]) for item in probe.get("detected", [])}  # type: ignore[index]
    definitions = set(probe.get("definitions", []))  # type: ignore[arg-type]
    if not requested:
        if not detected_ids:
            return {"status": "no_agents_detected", "selected_agents": []}
        return {"status": "agent_selection_required", "selected_agents": []}
    hidden = sorted(set(requested) & set(HIDDEN_AGENT_IDS))
    unknown = sorted(set(requested) - definitions - set(HIDDEN_AGENT_IDS))
    not_detected = sorted(set(requested) - detected_ids - set(unknown) - set(hidden))
    if hidden:
        return {"status": "agent_routed_elsewhere", "selected_agents": [], "hidden_agents": hidden}
    if unknown:
        return {"status": "agent_not_supported_by_onesuite", "selected_agents": [], "unknown_agents": unknown}
    if not_detected:
        return {"status": "agent_not_detected", "selected_agents": [], "not_detected_agents": not_detected}
    return {"status": "selected", "selected_agents": sorted(requested)}


# ---------------------------------------------------------------------------
# Local state helpers (also used by inspect_existing_agent_integration.py)
# ---------------------------------------------------------------------------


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
        if stat.S_ISLNK(os.lstat(current).st_mode):
            raise RuntimeError(f"Refusing path with symbolic-link component: {current}")


def trusted_runtime_path(home: Path) -> Tuple[str, str]:
    node = shutil.which("node")
    if not node:
        raise RuntimeError("Node.js 18+ is required")
    node_path = Path(node).expanduser().absolute()
    if os.name != "nt" and str(node_path).startswith(str(home) + os.sep):
        ensure_safe_path(home, node_path)
    resolved = node_path.resolve()
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise RuntimeError("Node.js executable is not a trusted regular file")
    completed = subprocess.run(
        [str(resolved), "--version"], check=False, capture_output=True, text=True, timeout=10,
        env={"PATH": "/usr/bin:/bin"} if os.name != "nt" else None,
    )
    match = re.fullmatch(r"v(\d+)\.\d+\.\d+\s*", completed.stdout)
    if completed.returncode != 0 or not match or int(match.group(1)) < 18:
        raise RuntimeError("Node.js 18+ is required")
    if os.name == "nt":
        return os.environ.get("PATH", ""), completed.stdout.strip()
    directories = [str(node_path.parent), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    return ":".join(dict.fromkeys(directories)), completed.stdout.strip()


def minimal_child_env(home: Path) -> Dict[str, str]:
    """Child environment without any credentials (used for status checks)."""
    child = {key: os.environ[key] for key in SAFE_ENV_KEYS if os.environ.get(key)}
    child["HOME"] = str(home)
    child["PATH"] = trusted_runtime_path(home)[0]
    return child


def target_settings(home: Path, agents: Sequence[str]) -> List[Path]:
    relative_paths = {path for agent in agents for path in AGENT_CONFIG_PATHS.get(agent, ())}
    return [home / path for path in sorted(relative_paths)]


def planned_paths(home: Path, agents: Sequence[str], system: str) -> List[str]:
    paths = [
        str(home / ".onesuite-pilot"),
        str(home / ".local" / "bin" / "onesuite-pilot"),
        *(str(path) for path in target_settings(home, agents)),
    ]
    if system == "Darwin":
        paths.append(str(home / "Library" / "LaunchAgents" / "com.onesuite-pilot.plist"))
    elif system == "Linux":
        paths.append(str(home / ".config" / "systemd" / "user" / "onesuite-pilot.service"))
    return paths


def read_onesuite_config(home: Path) -> Optional[Dict[str, object]]:
    config_path = home / ".onesuite-pilot" / "config.json"
    ensure_safe_path(home, config_path)
    if not config_path.is_file():
        return None
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def existing_enabled_agents(home: Path) -> Dict[str, object]:
    empty = {"status": "not_installed", "enabled_agents": [], "disabled_agents": [], "configured_agent_states": {}}
    if not (home / ".onesuite-pilot" / "config.json").exists():
        return empty
    payload = read_onesuite_config(home)
    if payload is None:
        return {**empty, "status": "unreadable"}
    agents = payload.get("agents")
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


def configured_upload_target(home: Path) -> Dict[str, Optional[str]]:
    payload = read_onesuite_config(home) or {}
    flushers = payload.get("flushers") if isinstance(payload.get("flushers"), dict) else {}
    cls = flushers.get("cls") if isinstance(flushers, dict) and isinstance(flushers.get("cls"), dict) else payload.get("cls")
    cls = cls if isinstance(cls, dict) else {}
    endpoint = cls.get("endpoint")
    topic_id = cls.get("topicId")
    return {
        "endpoint": endpoint.lower() if isinstance(endpoint, str) else None,
        "topic_id": topic_id.lower() if isinstance(topic_id, str) else None,
        "credentials": "complete" if cls.get("secretId") and cls.get("secretKey") else "missing",
    }


def backup_candidates(home: Path, agents: Sequence[str]) -> List[Path]:
    return [
        *target_settings(home, agents),
        home / ".onesuite-pilot" / "config.json",
        home / "Library" / "LaunchAgents" / "com.onesuite-pilot.plist",
        home / ".config" / "systemd" / "user" / "onesuite-pilot.service",
    ]


def make_backup(home: Path, agents: Sequence[str]) -> Dict[str, object]:
    backup_base = home / ".onesuite-pilot-backups"
    ensure_safe_path(home, backup_base)
    os.makedirs(backup_base, mode=0o700, exist_ok=True)
    os.chmod(backup_base, 0o700)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    backup_root = Path(tempfile.mkdtemp(prefix=f"{timestamp}-{secrets.token_hex(4)}-", dir=backup_base))
    os.chmod(backup_root, 0o700)
    copied: List[str] = []
    for source in backup_candidates(home, agents):
        ensure_safe_path(home, source)
        if not os.path.lexists(source):
            continue
        if not stat.S_ISREG(os.lstat(source).st_mode):
            raise RuntimeError(f"Refusing to back up non-regular file: {source}")
        destination = backup_root / source.relative_to(home)
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        destination.parent.chmod(0o700)
        shutil.copy2(source, destination)
        destination.chmod(0o600)
        copied.append(str(source))
    if not copied:
        backup_root.rmdir()
    return {"backup_dir": str(backup_root) if copied else None, "backed_up_files": copied}


def secure_config(config_path: Path, home: Optional[Path] = None) -> Dict[str, object]:
    if home is not None:
        ensure_safe_path(home, config_path)
    if not os.path.lexists(config_path):
        return {"status": "absent", "mode": None}
    if not stat.S_ISREG(os.lstat(config_path).st_mode):
        return {"status": "unsafe_non_regular", "mode": None}
    os.chmod(config_path, 0o600, follow_symlinks=False)
    final_mode = stat.S_IMODE(os.lstat(config_path).st_mode)
    return {"status": "secured" if final_mode == 0o600 else "permission_mismatch", "mode": format(final_mode, "04o")}


def hook_entry_has_marker(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    command = entry.get("command")
    if isinstance(command, str) and ".onesuite-pilot" in command:
        return True
    nested = entry.get("hooks")
    if isinstance(nested, list):
        return any(
            isinstance(item, dict) and isinstance(item.get("command"), str) and ".onesuite-pilot" in item["command"]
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
        details[agent] = {"verified": verified, "reason": "onesuite_reference_found" if verified else "hook_not_found"}
        all_verified = all_verified and verified
    return {"verified": all_verified, "agents": details}


# ---------------------------------------------------------------------------
# Service status (read-only)
# ---------------------------------------------------------------------------


def process_exists(pid: int) -> bool:
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)  # signal 0: existence probe only
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _pgrep_matches_onesuite(pid: int, home: Path) -> bool:
    """Fallback when /bin/ps is unavailable (e.g. blocked inside an Agent sandbox)."""
    for pgrep in ("/usr/bin/pgrep", "/bin/pgrep"):
        if not os.access(pgrep, os.X_OK):
            continue
        try:
            completed = subprocess.run(
                [pgrep, "-U", str(os.geteuid()), "-f", str(home / ".onesuite-pilot")],
                check=False, capture_output=True, text=True, timeout=5, env={"PATH": "/usr/bin:/bin"},
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if completed.returncode in (0, 1):
            return str(pid) in completed.stdout.split()
    return False


def process_matches_onesuite(pid: int, home: Path) -> bool:
    if not process_exists(pid):
        return False
    try:
        completed = subprocess.run(
            ["/bin/ps", "-p", str(pid), "-o", "uid=", "-o", "command="],
            check=False, capture_output=True, text=True, timeout=5, env={"PATH": "/usr/bin:/bin"},
        )
    except (OSError, subprocess.SubprocessError):
        return _pgrep_matches_onesuite(pid, home)
    if completed.returncode != 0 or not completed.stdout.strip():
        return _pgrep_matches_onesuite(pid, home)
    parts = completed.stdout.strip().split(None, 1)
    if len(parts) != 2 or not parts[0].isdigit() or int(parts[0]) != os.geteuid():
        return False
    return "onesuite-pilot" in parts[1].lower() and str(home / ".onesuite-pilot") in parts[1]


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
    return {"status": payload.get("status"), "pid": payload.get("pid"), "source": "runtime.json"}


def parse_service_status(
    stdout: str, stderr: str, returncode: int, runtime: Dict[str, object], pid_checker=process_exists
) -> Dict[str, object]:
    text = "\n".join((stdout, stderr)).strip().lower()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    service_lines = [line for line in lines if "onesuite-pilot" in line]
    service_text = "\n".join(service_lines) if service_lines else text
    negative_marker = any(marker in service_text for marker in ("not running", "stopped", "inactive", "failed"))
    positive_marker = "is running" in service_text and not negative_marker
    runtime_status = str(runtime.get("status") or "").lower()
    pid_value = runtime.get("pid")
    pid = pid_value if type(pid_value) is int and pid_value > 0 else None
    pid_alive = bool(pid and pid_checker(pid))
    if returncode == 0 and positive_marker and runtime_status == "active" and pid_alive:
        status, error_code, next_action = "running", None, None
    elif negative_marker or returncode != 0 or runtime_status in ("stopped", "inactive"):
        status, error_code = "stopped", "SERVICE_NOT_RUNNING"
        next_action = "请在终端运行 onesuite-pilot start 启动服务，然后重新检查。"
    else:
        status, error_code = "unverified", "SERVICE_STATUS_UNVERIFIED"
        next_action = "执行只读服务诊断，确认 CLI、runtime.json 与 PID 状态。"
    return {
        "status": status, "pid": pid, "pid_alive": pid_alive, "runtime_status": runtime_status or None,
        "cli_returncode": returncode, "cli_running_marker": positive_marker, "autostart": "unknown",
        "error_code": error_code, "next_action": next_action, "output_suppressed": True,
    }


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
        try:
            resolved.relative_to((home / ".onesuite-pilot").resolve())
        except ValueError:
            return None
        if resolved.is_file() and os.access(resolved, os.X_OK):
            return str(resolved)
    return None


def run_service_status(
    command: Sequence[str], child_env: Dict[str, str], home: Path,
    process_checker: Optional[Callable[[int, Path], bool]] = None,
) -> Dict[str, object]:
    if list(command[1:]) != ["status"]:
        raise RuntimeError("Only the read-only 'status' subcommand is allowed")
    completed = subprocess.run(list(command), check=False, capture_output=True, text=True, timeout=15, env=child_env)
    checker = process_checker or process_matches_onesuite
    return parse_service_status(
        completed.stdout, completed.stderr, completed.returncode, read_runtime_status(home),
        pid_checker=lambda pid: checker(pid, home),
    )


def installed_version(home: Path) -> Optional[str]:
    current = home / ".onesuite-pilot" / "current"
    ensure_safe_path(home, current)
    if not current.is_file():
        return None
    value = current.read_text(encoding="utf-8").strip()
    return value.split("_", 1)[0] if re.fullmatch(r"[A-Za-z0-9._-]+", value) else None


# ---------------------------------------------------------------------------
# Install script rendering
# ---------------------------------------------------------------------------


API_KEY_MIN_ONESUITE = (1, 2, 12)


def _version_tuple(version: str) -> tuple:
    return tuple(int(part) for part in re.findall(r"\d+", version)[:3])


def credential_transport(manifest: Dict[str, object]) -> str:
    return "env" if CREDENTIAL_ENV_CAPABILITY in (manifest.get("capabilities") or []) else "argv"


def render_posix_script(plan: Dict[str, object]) -> str:
    q = shlex.quote
    o = plan["onesuite"]  # type: ignore[index]
    auth = str(plan.get("auth", "secret"))
    if auth == "api-key":
        credential_unset = "unset OS_APIKEY || true"
        credential_file = q(str(credential_file_path()))
        credential_read = f"""OS_APIKEY=""
CRED_FILE={credential_file}
if [ -f "$CRED_FILE" ] && [ ! -L "$CRED_FILE" ]; then
  OS_APIKEY="$(awk 'index($0, "CLS_API_KEY=") == 1 {{ value = substr($0, 13) }} END {{ print value }}' "$CRED_FILE" | tr -d '\\r')"
fi
if [ -n "$OS_APIKEY" ]; then
  echo "已从 Skill 凭证文件读取 CLS API Key（不显示）"
else
  echo "请输入腾讯云 CLS API Key（输入时不显示，不会保存到文件或 shell 历史）"
  printf 'API Key: ';  IFS= read -rs OS_APIKEY;  echo
fi
if [ -z "$OS_APIKEY" ]; then
  echo "❌ API Key 不能为空" >&2
  exit 1
fi"""
        credential_invoke = 'bash "$WORK/installer.sh" "${ARGS[@]}" --cls-api-key "$OS_APIKEY"'
    else:
        credential_unset = "unset OS_SID OS_SKEY || true"
        credential_read = """echo "请输入腾讯云 SecretId / SecretKey（输入时不显示，不会保存到文件或 shell 历史）"
printf 'SecretId: ';  IFS= read -rs OS_SID;  echo
printf 'SecretKey: '; IFS= read -rs OS_SKEY; echo
if [ -z "$OS_SID" ] || [ -z "$OS_SKEY" ]; then
  echo "❌ SecretId 和 SecretKey 不能为空" >&2
  exit 1
fi"""
        credential_invoke = """if [ "$CREDENTIAL_TRANSPORT" = "env" ]; then
  ONESUITE_PILOT_CLS_SECRET_ID="$OS_SID" ONESUITE_PILOT_CLS_SECRET_KEY="$OS_SKEY" \\
    bash "$WORK/installer.sh" "${ARGS[@]}"
else
  bash "$WORK/installer.sh" "${ARGS[@]}" --cls-secret-id "$OS_SID" --cls-secret-key "$OS_SKEY"
fi"""
    return f"""#!/usr/bin/env bash
# Generated by tencentcloud-agentobs-skill for OneSuite-Pilot {o['version']}.
# This file contains no credentials. Run it in your own terminal:
#   bash {q(str(plan['script_path']))}
set -euo pipefail
umask 077

VERSION={q(str(o['version']))}
INSTALLER_URL={q(str(o['installer_url']))}
INSTALLER_SHA256={q(str(o['installer_sha256']))}
PACKAGE_URL={q(str(o['package_url']))}
PACKAGE_SHA256={q(str(o['package_sha256']))}
CLS_ENDPOINT={q(str(plan['endpoint']))}
CLS_TOPIC_ID={q(str(plan['topic_id']))}
AGENTS={q(','.join(plan['selected_agents']))}
CREDENTIAL_TRANSPORT={q(str(o['credential_transport']))}

if [ ! -t 0 ]; then
  echo "请在交互式终端中运行本脚本（需要隐藏输入密钥）。" >&2
  exit 1
fi

WORK="$(mktemp -d)"
cleanup() {{
  {credential_unset}
  rm -rf "$WORK"
}}
trap cleanup EXIT INT TERM

sha256_of() {{
  if command -v shasum >/dev/null 2>&1; then shasum -a 256 "$1" | awk '{{print $1}}'
  else sha256sum "$1" | awk '{{print $1}}'; fi
}}

echo "==> 下载 OneSuite-Pilot $VERSION 安装器和安装包"
curl -fsSL --proto '=https' --max-redirs 0 -o "$WORK/installer.sh" "$INSTALLER_URL"
curl -fsSL --proto '=https' --max-redirs 0 -o "$WORK/onesuite-pilot.tar.gz" "$PACKAGE_URL"

if [ "$(sha256_of "$WORK/installer.sh")" != "$INSTALLER_SHA256" ] || \\
   [ "$(sha256_of "$WORK/onesuite-pilot.tar.gz")" != "$PACKAGE_SHA256" ]; then
  echo "❌ SHA-256 校验失败：OneSuite 可能已发布新版本。请回到对话，让 Skill 重新生成安装命令。" >&2
  exit 1
fi
echo "✅ 安装器和安装包 SHA-256 校验通过"
echo
{credential_read}
echo
echo "提示：安装器可能询问 userId（直接回车跳过）；若提示覆盖配置，确认差异后再输入 y。"
echo

ARGS=(install --version "$VERSION" --package-url "file://$WORK/onesuite-pilot.tar.gz"
      --cls-endpoint "$CLS_ENDPOINT" --cls-topic-id "$CLS_TOPIC_ID" --agents "$AGENTS")
{credential_invoke}

echo
echo "✅ OneSuite-Pilot 安装命令已执行完成。请回到对话回复：已安装"
"""


def render_windows_script(plan: Dict[str, object]) -> str:
    o = plan["onesuite"]  # type: ignore[index]
    agents = ",".join(plan["selected_agents"])  # type: ignore[arg-type]
    auth = str(plan.get("auth", "secret"))
    env_mode = o["credential_transport"] == "env"
    if auth == "api-key":
        install_call = (
            f"& $installer install -Version '{o['version']}' -ClsEndpoint '{plan['endpoint']}' "
            f"-ClsTopicId '{plan['topic_id']}' -ClsApiKey $apikey -Agents '{agents}'"
        )
        credential_read = """  $apikeySecure = Read-Host 'API Key' -AsSecureString
  $apikey = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($apikeySecure))"""
        credential_cleanup = """  Remove-Variable apikey -ErrorAction SilentlyContinue
  Remove-Item Env:ONESUITE_PILOT_CLS_API_KEY -ErrorAction SilentlyContinue"""
    else:
        install_call = (
            "$env:ONESUITE_PILOT_CLS_SECRET_ID = $sid; $env:ONESUITE_PILOT_CLS_SECRET_KEY = $skey\n"
            f"& $installer install -Version '{o['version']}' -ClsEndpoint '{plan['endpoint']}' "
            f"-ClsTopicId '{plan['topic_id']}' -Agents '{agents}'"
            if env_mode else
            f"& $installer install -Version '{o['version']}' -ClsEndpoint '{plan['endpoint']}' "
            f"-ClsTopicId '{plan['topic_id']}' -ClsSecretId $sid -ClsSecretKey $skey -Agents '{agents}'"
        )
        credential_read = """  $sidSecure = Read-Host 'SecretId' -AsSecureString
  $skeySecure = Read-Host 'SecretKey' -AsSecureString
  $sid = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sidSecure))
  $skey = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($skeySecure))"""
        credential_cleanup = """  Remove-Variable sid, skey -ErrorAction SilentlyContinue
  Remove-Item Env:ONESUITE_PILOT_CLS_SECRET_ID, Env:ONESUITE_PILOT_CLS_SECRET_KEY -ErrorAction SilentlyContinue"""
    return f"""# Generated by tencentcloud-agentobs-skill for OneSuite-Pilot {o['version']}.
# This file contains no credentials. It does not change the execution policy.
$ErrorActionPreference = 'Stop'
$work = Join-Path $env:TEMP ("onesuite-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $work | Out-Null
try {{
  $installer = Join-Path $work 'installer.ps1'
  Invoke-WebRequest -UseBasicParsing -MaximumRedirection 0 '{o['installer_url']}' -OutFile $installer
  if ((Get-FileHash -Algorithm SHA256 $installer).Hash.ToLower() -ne '{o['installer_sha256']}') {{
    throw 'SHA-256 校验失败：请回到对话让 Skill 重新生成安装命令。'
  }}
  Write-Host '安装器 SHA-256 校验通过'
{credential_read}
  {install_call}
  Write-Host '安装命令已执行完成。请回到对话回复：已安装'
}} finally {{
{credential_cleanup}
  Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
}}
"""


def write_private_file(path: Path, content: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    temp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
    os.replace(temp, path)
    os.chmod(path, mode)


# ---------------------------------------------------------------------------
# Plan / prepare / verify
# ---------------------------------------------------------------------------


def _risks(installer: Dict[str, object], transport: str, additional_enabled: Sequence[str], windows: bool = False, auth: str = "secret") -> List[str]:
    risks = ["安装器会运行 npm 安装，修改所选 Agent 的 Hook/插件配置，并注册用户级自启动服务"]
    if installer.get("verification") != "manifest":
        risks.append("OneSuite manifest 未发布安装器 SHA-256；安装脚本会校验与本计划一致的安装器哈希，安装器更新后需重新生成")
    if windows:
        risks.append("Windows 安装器会按 -Version 自行下载 zip 安装包；manifest 未发布 zip 的 SHA-256，Skill 无法预先校验")
    if transport != "env":
        if auth != "api-key":
            risks.append("当前 OneSuite 版本只支持命令行参数传入凭证；安装器运行期间参数中含 SecretId/SecretKey（密钥由你在终端输入，Skill 不接触）")
    if auth == "api-key":
        risks.append("API Key 以 --cls-api-key / -ClsApiKey 参数传给安装器；安装器运行期间同机其他进程可通过进程列表看到该参数")
    if additional_enabled:
        risks.append("以下已启用 Agent 会继续上报到同一 Topic：" + ",".join(additional_enabled))
    return risks


def build_plan(
    *,
    integration: str,
    region: str,
    topic_id: str,
    endpoint: Optional[str],
    agents: Sequence[str] = (),
    auth: str = "secret",
    home_override: Optional[Path] = None,
    system_override: Optional[str] = None,
    manifest_override: Optional[Dict[str, object]] = None,
    package_override: Optional[bytes] = None,
) -> Dict[str, object]:
    region = validate_region(region)
    endpoint_profile = resolve_upload_endpoint(region, integration, endpoint)
    endpoint = str(endpoint_profile["selected_host"]).lower()
    if not ENDPOINT_PATTERN.fullmatch(endpoint):
        raise ValueError("CLS Endpoint is invalid")
    topic_id = validate_topic_id(topic_id)
    system = system_override or platform.system()
    home = (home_override or Path.home()).expanduser().resolve()
    if system not in ("Darwin", "Linux", "Windows"):
        return {"status": "unsupported_platform", "platform": system}
    try:
        node_version: Optional[str] = trusted_runtime_path(home)[1]
    except RuntimeError:
        node_version = None

    manifest = manifest_override or fetch_manifest()
    package = package_override if package_override is not None else fetch_verified_package(manifest)
    probe = detect_agents(read_agent_definitions(package), home, os.environ.get("PATH"))
    installer = installer_digest(manifest, windows=(system == "Windows"))
    transport = credential_transport(manifest)
    enabled_summary = existing_enabled_agents(home)
    selection = resolve_target_agents(integration, agents, probe)
    selected = list(selection["selected_agents"])
    additional_enabled = sorted(set(enabled_summary["enabled_agents"]) - set(selected)) if selected else []

    if auth == "api-key" and _version_tuple(str(manifest["version"])) < API_KEY_MIN_ONESUITE:
        raise ValueError(
            f"OneSuite-Pilot {manifest['version']} 不支持 API Key；需要 >= "
            + ".".join(map(str, API_KEY_MIN_ONESUITE))
        )

    plan: Dict[str, object] = {
        "integration": integration,
        "platform": system,
        "region": region,
        "endpoint": endpoint,
        "endpoint_profile": endpoint_profile,
        "topic_id": topic_id,
        "auth": auth,
        "onesuite": {
            "version": manifest["version"],
            "git_commit": manifest.get("git_commit"),
            "released_at": manifest.get("released_at"),
            "package_url": manifest["package_url_tar"],
            "package_url_zip": f"{COS_BASE_URL}/{manifest['version']}/{PACKAGE_NAME}.zip",
            "package_sha256": manifest["sha256_tar"],
            "package_verification": "manifest",
            "installer_url": installer["url"],
            "installer_sha256": installer["sha256"],
            "installer_verification": installer["verification"],
            "credential_transport": transport,
        },
        "agent_probe": {
            "status": probe["status"],
            "method": "agents.d declarative rules read from the verified package; no downloaded code executed",
            "detected_agents": probe["detected"],
            "hidden_agents": probe["hidden"],
        },
        "agent_selection": selection,
        "selected_agents": selected,
        "existing_agent_state": enabled_summary,
        "additional_enabled_agents": additional_enabled,
        "node_version": node_version,
        "installation_runner": "user_terminal",
        "skill_handles_install_credentials": False,
        "planned_local_writes": planned_paths(home, selected, system),
        "automatic_update": False,
        "system_service": False,
        "risks": _risks(installer, transport, additional_enabled, system == "Windows", auth),
        "secret_values_in_output": False,
    }
    if node_version is None and system != "Windows":
        return {**plan, "status": "prerequisite_failed", "error": "Node.js 18+ is required"}
    if selection["status"] == "agent_selection_required":
        return {
            **plan,
            "status": "agent_selection_required",
            "progress": progress(
                phase="onesuite_agent_selection", status="confirmation_required",
                completed_steps=["校验 OneSuite 安装包", "探测本机 Agent"],
                current_step="等待你选择要接入的 Agent",
                next_action="从检测到的 Agent 中选择一个或多个，Skill 会用 --agents 重新生成计划。",
                expected_result="得到只包含所选 Agent 的安装计划",
                requires_user_confirmation=True,
            ),
        }
    if selection["status"] != "selected":
        return {**plan, "status": selection["status"]}
    plan["confirmation_arguments"] = f"--yes --agents {','.join(selected)} --onesuite-version {manifest['version']}"
    return {
        **plan,
        "status": "confirmation_required",
        "progress": progress(
            phase="onesuite_installation", status="confirmation_required",
            completed_steps=["校验 OneSuite 安装包", "探测本机 Agent", "生成安装计划"],
            current_step="等待你确认 OneSuite 本机安装计划",
            next_action="确认后 Skill 备份配置并生成安装脚本；你在自己的终端执行一行命令并输入密钥。",
            expected_result="安装脚本就绪，可由你在终端执行",
            requires_user_confirmation=True,
        ),
    }


def prepare_install(plan: Dict[str, object], onesuite_version: Optional[str], home: Path) -> Dict[str, object]:
    if plan.get("status") != "confirmation_required":
        return plan
    version = str(plan["onesuite"]["version"])  # type: ignore[index]
    if onesuite_version != version:
        return {
            **plan,
            "status": "onesuite_version_changed",
            "next_action": "OneSuite 已发布新版本或未传 --onesuite-version；请重新生成计划并确认。",
        }
    selected = list(plan["selected_agents"])  # type: ignore[arg-type]
    backup = make_backup(home, selected)
    state_dir = home / STATE_DIR_NAME
    ensure_safe_path(home, state_dir)
    windows = plan["platform"] == "Windows"
    script_path = state_dir / f"install-{version}.{'ps1' if windows else 'sh'}"
    plan_path = state_dir / f"plan-{version}.json"
    plan = {**plan, "script_path": str(script_path)}
    script = render_windows_script(plan) if windows else render_posix_script(plan)
    write_private_file(script_path, script, 0o600 if windows else 0o700)
    snapshot = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "onesuite_version": version,
        "endpoint": plan["endpoint"],
        "topic_id": plan["topic_id"],
        "selected_agents": selected,
        "pre_install_agent_state": plan["existing_agent_state"],
        "backup": backup,
        "script_path": str(script_path),
        "script_sha256": hashlib.sha256(script.encode("utf-8")).hexdigest(),
    }
    write_private_file(plan_path, json.dumps(snapshot, ensure_ascii=False, indent=2), 0o600)
    run_command = (
        f'powershell -NoProfile -File "{script_path}"' if windows else f"bash {shlex.quote(str(script_path))}"
    )
    return {
        **plan,
        **backup,
        "status": "user_action_required",
        "plan_file": str(plan_path),
        "run_command": run_command,
        "script_sha256": snapshot["script_sha256"],
        "next_action": f"请在你自己的终端执行：{run_command}，按提示输入 SecretId/SecretKey；完成后回复“已安装”。",
        "progress": progress(
            phase="onesuite_installation", status="pending",
            completed_steps=["校验 OneSuite 安装包", "探测并选择 Agent", "备份配置", "生成安装脚本"],
            current_step="等待你在终端执行安装命令",
            next_action=f"执行：{run_command}；完成后回复“已安装”，我会检查配置、Hook 和服务并回查 Trace。",
            expected_result="安装完成后通过本机检查和真实 Trace 验证",
            requires_user_confirmation=True,
        ),
    }


def verify_installation(
    home: Path, onesuite_version: Optional[str] = None,
    process_checker: Optional[Callable[[int, Path], bool]] = None,
) -> Dict[str, object]:
    state_dir = home / STATE_DIR_NAME
    ensure_safe_path(home, state_dir)
    candidates = sorted(state_dir.glob("plan-*.json"), key=lambda p: p.stat().st_mtime) if state_dir.is_dir() else []
    if onesuite_version:
        candidates = [state_dir / f"plan-{onesuite_version}.json"]
    if not candidates or not candidates[-1].is_file():
        return {"status": "plan_not_found", "next_action": "未找到安装计划；请先生成并执行安装脚本。"}
    snapshot = json.loads(candidates[-1].read_text(encoding="utf-8"))
    selected = list(snapshot["selected_agents"])
    checks: Dict[str, object] = {"plan_file": str(candidates[-1]), "selected_agents": selected}

    version = installed_version(home)
    checks["installed_version"] = version
    if version != snapshot["onesuite_version"]:
        return {**checks, "status": "not_installed_or_version_mismatch",
                "expected_version": snapshot["onesuite_version"],
                "next_action": "安装脚本可能未执行或未成功；请查看终端输出后重试。"}

    config_security = secure_config(home / ".onesuite-pilot" / "config.json", home)
    checks["config_security"] = config_security
    if config_security["status"] != "secured":
        return {**checks, "status": "config_security_failed"}

    target = configured_upload_target(home)
    checks["upload_target"] = {**target, "matches_plan": target["endpoint"] == snapshot["endpoint"] and target["topic_id"] == snapshot["topic_id"]}
    if not checks["upload_target"]["matches_plan"]:  # type: ignore[index]
        return {**checks, "status": "upload_target_mismatch"}
    if target["credentials"] != "complete":
        return {**checks, "status": "credentials_missing_in_config"}

    before = snapshot.get("pre_install_agent_state") or {}
    after = existing_enabled_agents(home)
    before_states = before.get("configured_agent_states", {}) if isinstance(before, dict) else {}
    after_states = after.get("configured_agent_states", {})
    changed = {
        agent: {"before": state, "after": after_states.get(agent)}
        for agent, state in before_states.items()
        if after_states.get(agent) is not state
    }
    checks["agent_state_changes"] = changed
    if changed:
        return {**checks, "status": "agent_enabled_state_changed",
                "next_action": "安装前已配置的 Agent 启用状态发生变化；可用备份目录恢复，或由你确认保留。"}
    disabled_targets = sorted(set(selected) - set(after.get("enabled_agents", [])))
    if disabled_targets:
        return {**checks, "status": "target_agents_disabled", "preserved_disabled_agents": disabled_targets,
                "next_action": "目标 Agent 此前被禁用，安装器保留了该状态；等待你决定是否启用。"}

    hook_agents = [agent for agent in selected if agent in ("codebuddy", "workbuddy")]
    hooks = verify_agent_hooks(home, hook_agents) if hook_agents else {"verified": True, "agents": {}}
    checks["hook_verification"] = hooks
    if not hooks["verified"]:
        return {**checks, "status": "hook_verification_failed"}

    status_command = find_status_command(home)
    service = (
        run_service_status([status_command, "status"], minimal_child_env(home), home, process_checker)
        if status_command else {"status": "unverified", "error_code": "SERVICE_STATUS_UNVERIFIED"}
    )
    checks["service_status"] = service
    return {
        **checks,
        "status": "installed" if service["status"] == "running" else "installed_service_not_running",
        "effective_agents": selected,
        "trace_verification": {
            "status": "pending_new_agent_session_and_trace_query",
            "topic_id": snapshot["topic_id"],
            "agents": {agent: "pending" for agent in selected},
            "same_topic_required": len(selected) > 1,
        },
        "console_url": AGENT_OBSERVE_CONSOLE_URL,
        "secret_values_in_output": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare a verified OneSuite-Pilot installation for the user to run")
    parser.add_argument("--integration", choices=ONESUITE_AGENT_INTEGRATIONS)
    parser.add_argument("--region")
    parser.add_argument("--topic-id")
    parser.add_argument("--endpoint", help="可选；未提供时按 Region 自动选择 CLS Endpoint")
    parser.add_argument("--agents", help="用户从探测结果中选择的 OneSuite Agent ID，逗号分隔")
    parser.add_argument("--onesuite-version", help="--yes 时必须等于计划中的 OneSuite 版本")
    parser.add_argument("--auth", choices=("secret", "api-key"), default="api-key")
    parser.add_argument("--api-key", help="Prompt-provided CLS API Key; stored to the Skill credential file, never printed")
    parser.add_argument("--api-key-stdin", action="store_true", help="Read the CLS API Key from stdin and store it in the Skill credential file")
    parser.add_argument("--yes", action="store_true", help="用户确认后：备份配置并生成安装脚本")
    parser.add_argument("--verify-installation", action="store_true", help="用户执行安装脚本后的本机检查")
    args = parser.parse_args()
    from credential_compat import persist_api_key_from_args

    persist_api_key_from_args(args, parser)

    try:
        if args.verify_installation:
            result = verify_installation(Path.home().resolve(), args.onesuite_version)
        else:
            if not (args.integration and args.region and args.topic_id):
                parser.error("--integration, --region and --topic-id are required")
            plan = build_plan(
                integration=args.integration, region=args.region, topic_id=args.topic_id,
                endpoint=args.endpoint, agents=parse_agent_list(args.agents), auth=args.auth,
            )
            result = prepare_install(plan, args.onesuite_version, Path.home().resolve()) if args.yes else plan
    except (ValueError, RuntimeError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc), "secret_values_in_output": False}, ensure_ascii=False, indent=2))
        raise SystemExit(DOWNLOAD_FAILED if "Download" in str(exc) or "SHA-256" in str(exc) else INSTALL_FAILED) from exc

    print(json.dumps(result, ensure_ascii=False, indent=2))
    status = result["status"]
    if status in ("confirmation_required", "agent_selection_required", "onesuite_version_changed", "user_action_required"):
        raise SystemExit(0 if status == "user_action_required" else CONFIRMATION_REQUIRED)
    if status == "unsupported_platform":
        raise SystemExit(UNSUPPORTED_PLATFORM)
    if status != "installed":
        raise SystemExit(INSTALL_FAILED)


if __name__ == "__main__":
    main()
