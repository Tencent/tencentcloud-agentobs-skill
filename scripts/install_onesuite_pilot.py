#!/usr/bin/env python3
"""Plan and execute a verified OneSuite-Pilot installation.

Supply-chain rules (1.0.29):

* Version and hashes come from the publisher manifest at run time, so new
  OneSuite releases need no Skill change. Nothing is hard-coded per version.
* The package is downloaded by the Skill, verified against ``sha256_tar`` and
  handed to the installer as a local ``file://`` URL; the installer never
  fetches an unverified package.
* The installer script is verified against ``sha256_installer_sh`` when the
  manifest publishes it. Until then the user must confirm the exact SHA-256
  shown in the plan (legacy path, reported as a risk).
* Credentials go through environment variables when the manifest advertises
  the ``credential-env`` capability. Until then the legacy command-line path
  is used and reported as a risk.
* Agents are detected with the probe shipped inside the verified package. The
  installer is always called with an explicit ``--agents`` list chosen by the
  user; DeepSeek Harness is hidden because it uses the native DSH plugin.
"""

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
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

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

INSTALLER_HOST = "onesuite-pilot-1254077820.cos.ap-shanghai.myqcloud.com"
COS_BASE_URL = f"https://{INSTALLER_HOST}/onesuite-pilot"
MANIFEST_URL = f"{COS_BASE_URL}/manifest.json"
INSTALLER_URL = f"{COS_BASE_URL}/installer.sh"
WINDOWS_INSTALLER_URL = f"{COS_BASE_URL}/installer.ps1"
PACKAGE_NAME = "onesuite-pilot"

MANIFEST_MAX_BYTES = 64 * 1024
INSTALLER_MAX_BYTES = 2 * 1024 * 1024
PACKAGE_MAX_BYTES = 64 * 1024 * 1024
PACKAGE_MAX_MEMBERS = 20000

# Manifest capability that means the installer reads credentials from
# ONESUITE_PILOT_CLS_SECRET_ID / ONESUITE_PILOT_CLS_SECRET_KEY.
CREDENTIAL_ENV_CAPABILITY = "credential-env"
CREDENTIAL_ENV_KEYS = ("ONESUITE_PILOT_CLS_SECRET_ID", "ONESUITE_PILOT_CLS_SECRET_KEY")

# Legacy fallbacks for OneSuite releases that do not yet publish installer
# hashes or the credential-env capability. Set both to False once every
# supported OneSuite release provides them.
LEGACY_UNVERIFIED_INSTALLER_ALLOWED = True
LEGACY_ARGV_CREDENTIALS_ALLOWED = True

# Agents never offered through OneSuite by this Skill.
HIDDEN_AGENT_IDS = {
    "dsh": "DeepSeek Harness 走 Skill 原生 DSH 插件接入（references/deepseek-harness.md），不经过 OneSuite，避免重复上报。",
}

VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(?:[-.][0-9A-Za-z.]+)?$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
AGENT_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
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
    "SYSTEMROOT",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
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
    return value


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
# Verified downloads
# ---------------------------------------------------------------------------


class RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        raise urllib.error.HTTPError(newurl, code, "Redirects are not allowed", headers, fp)


def https_get(url: str, max_bytes: int, timeout: float = 30.0) -> bytes:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != INSTALLER_HOST or parsed.port not in (None, 443):
        raise RuntimeError(f"Refusing non-approved URL: {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "tencentcloud-agentobs-skill/1.0.29"})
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


def download_verified_package(manifest: Dict[str, object], destination: Path) -> str:
    content = https_get(str(manifest["package_url_tar"]), PACKAGE_MAX_BYTES, timeout=120.0)
    digest = hashlib.sha256(content).hexdigest()
    if digest != manifest["sha256_tar"]:
        raise RuntimeError("OneSuite package SHA-256 does not match the manifest")
    destination.write_bytes(content)
    destination.chmod(0o600)
    return digest


def safe_extract_package(archive: Path, destination: Path) -> Path:
    destination = destination.resolve()
    with tarfile.open(archive, "r:gz") as bundle:
        members = bundle.getmembers()
        if len(members) > PACKAGE_MAX_MEMBERS:
            raise RuntimeError("OneSuite package has too many entries")
        for member in members:
            target = (destination / member.name).resolve()
            if target != destination and destination not in target.parents:
                raise RuntimeError(f"OneSuite package entry escapes the extraction directory: {member.name}")
            if member.isdev() or member.isfifo():
                raise RuntimeError(f"OneSuite package contains a device entry: {member.name}")
            if member.issym() or member.islnk():
                link_target = (target.parent / member.linkname).resolve()
                if destination not in link_target.parents:
                    raise RuntimeError(f"OneSuite package link escapes the extraction directory: {member.name}")
        if sys.version_info >= (3, 12):
            bundle.extractall(destination, filter="data")
        else:
            bundle.extractall(destination)  # members validated above
    root = destination / PACKAGE_NAME
    if not (root / "package.json").is_file():
        raise RuntimeError("OneSuite package structure is unexpected")
    return root


def download_installer(manifest: Dict[str, object], destination: Path) -> Dict[str, object]:
    content = https_get(INSTALLER_URL, INSTALLER_MAX_BYTES, timeout=30.0)
    if b"\x00" in content or not content.startswith(b"#!"):
        raise RuntimeError("Downloaded installer is not a plain shebang script")
    digest = hashlib.sha256(content).hexdigest()
    published = manifest.get("sha256_installer_sh")
    if published and digest != published:
        raise RuntimeError("OneSuite installer SHA-256 does not match the manifest")
    destination.write_bytes(content)
    destination.chmod(0o700)
    return {
        "sha256": digest,
        "verification": "manifest" if published else "unverified_user_confirmation_required",
    }


def windows_installer_hash(manifest: Dict[str, object]) -> Dict[str, object]:
    published = manifest.get("sha256_installer_ps1")
    if published:
        return {"sha256": published, "verification": "manifest"}
    digest = hashlib.sha256(
        https_get(WINDOWS_INSTALLER_URL, INSTALLER_MAX_BYTES, timeout=30.0)
    ).hexdigest()
    return {"sha256": digest, "verification": "unverified_user_confirmation_required"}


# ---------------------------------------------------------------------------
# Runtime and probing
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
        [str(resolved), "--version"],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
        env={"PATH": os.pathsep.join(["/usr/bin", "/bin"]) if os.name != "nt" else os.environ.get("PATH", "")},
    )
    match = re.fullmatch(r"v(\d+)\.\d+\.\d+\s*", completed.stdout)
    if completed.returncode != 0 or not match or int(match.group(1)) < 18:
        raise RuntimeError("Node.js 18+ is required")
    if os.name == "nt":
        return os.environ.get("PATH", ""), completed.stdout.strip()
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
    """Child environment without any credentials."""
    child = {key: os.environ[key] for key in SAFE_ENV_KEYS if os.environ.get(key)}
    runtime_path, _ = trusted_runtime_path(home)
    child["HOME"] = str(home)
    child["PATH"] = runtime_path
    return child


def probe_package_agents(package_root: Path, child_env: Dict[str, str]) -> Dict[str, object]:
    """Run the read-only probe shipped in the verified package."""
    probe = package_root / "dist" / "cli-probe.cjs"
    if not probe.is_file() or probe.is_symlink():
        return {"status": "probe_missing", "definitions": [], "detected": [], "hidden": []}
    node = shutil.which("node", path=child_env.get("PATH"))
    if not node:
        return {"status": "node_missing", "definitions": [], "detected": [], "hidden": []}
    completed = subprocess.run(
        [node, str(probe), "--installer"],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
        env=child_env,
        cwd=str(package_root),
    )
    if completed.returncode != 0:
        return {"status": "probe_failed", "definitions": [], "detected": [], "hidden": []}
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return {"status": "probe_invalid_json", "definitions": [], "detected": [], "hidden": []}
    if not isinstance(payload, list):
        return {"status": "probe_invalid_shape", "definitions": [], "detected": [], "hidden": []}
    definitions: Dict[str, Dict[str, object]] = {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        raw_id = str(item.get("id", ""))
        agent_id = AGENT_KEY_MAP.get(raw_id, raw_id)
        if not AGENT_ID_PATTERN.fullmatch(agent_id):
            continue
        entry = definitions.setdefault(
            agent_id,
            {
                "id": agent_id,
                "display_name": str(item.get("displayName") or agent_id),
                "detected": False,
                "detection_evidence": None,
            },
        )
        if item.get("detected") is True:
            entry["detected"] = True
            entry["detection_evidence"] = str(item.get("reason") or "")[:200]
    hidden = [
        {"id": agent_id, "display_name": definitions[agent_id]["display_name"], "reason": reason}
        for agent_id, reason in HIDDEN_AGENT_IDS.items()
        if agent_id in definitions and definitions[agent_id]["detected"]
    ]
    detected = [
        entry
        for agent_id, entry in sorted(definitions.items())
        if entry["detected"] and agent_id not in HIDDEN_AGENT_IDS
    ]
    return {
        "status": "probed",
        "definitions": sorted(definitions),
        "detected": detected,
        "hidden": hidden,
    }


def resolve_target_agents(
    integration: str,
    explicit_agents: Sequence[str],
    probe: Dict[str, object],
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


def process_matches_onesuite(pid: int, home: Path) -> bool:
    if not process_exists(pid):
        return False
    try:
        completed = subprocess.run(
            ["/bin/ps", "-p", str(pid), "-o", "uid=", "-o", "command="],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
            env={"PATH": "/usr/bin:/bin"},
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if completed.returncode != 0 or not completed.stdout.strip():
        return False
    parts = completed.stdout.strip().split(None, 1)
    if len(parts) != 2 or not parts[0].isdigit() or int(parts[0]) != os.geteuid():
        return False
    command = parts[1]
    return "onesuite-pilot" in command.lower() and str(home / ".onesuite-pilot") in command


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
        marker in service_text for marker in ("not running", "stopped", "inactive", "failed")
    )
    positive_marker = "is running" in service_text and not negative_marker
    runtime_status = str(runtime.get("status") or "").lower()
    pid_value = runtime.get("pid")
    pid = pid_value if type(pid_value) is int and pid_value > 0 else None
    pid_alive = bool(pid and pid_checker(pid))
    if returncode == 0 and positive_marker and runtime_status == "active" and pid_alive:
        status, error_code, next_action = "running", None, None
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
    command: Sequence[str],
    child_env: Dict[str, str],
    home: Path,
    process_checker: Optional[Callable[[int, Path], bool]] = None,
) -> Dict[str, object]:
    if list(command[1:]) != ["status"]:
        raise RuntimeError("Only the read-only 'status' subcommand is allowed")
    completed = subprocess.run(
        list(command), check=False, capture_output=True, text=True, timeout=15, env=child_env
    )
    checker = process_checker or process_matches_onesuite
    return parse_service_status(
        completed.stdout,
        completed.stderr,
        completed.returncode,
        read_runtime_status(home),
        pid_checker=lambda pid: checker(pid, home),
    )


# ---------------------------------------------------------------------------
# Install command
# ---------------------------------------------------------------------------


def credential_transport(manifest: Dict[str, object]) -> str:
    capabilities = manifest.get("capabilities") or []
    return "env" if CREDENTIAL_ENV_CAPABILITY in capabilities else "argv_legacy"


def build_install_command(
    *,
    installer_path: Path,
    version: str,
    package_path: Path,
    endpoint: str,
    topic_id: str,
    agents: Sequence[str],
    transport: str,
    secret_id: str,
    secret_key: str,
) -> Tuple[List[str], Dict[str, str]]:
    """Return (argv, extra_env). With transport=env, argv carries no secret."""
    command = [
        "/bin/bash",
        str(installer_path),
        "install",
        "--version",
        version,
        "--package-url",
        package_path.resolve().as_uri(),
        "--cls-endpoint",
        endpoint,
        "--cls-topic-id",
        topic_id,
        "--agents",
        ",".join(agents),
    ]
    if transport == "env":
        return command, {CREDENTIAL_ENV_KEYS[0]: secret_id, CREDENTIAL_ENV_KEYS[1]: secret_key}
    return command + ["--cls-secret-id", secret_id, "--cls-secret-key", secret_key], {}


def run_install(command: Sequence[str], child_env: Dict[str, str]) -> Dict[str, object]:
    completed = subprocess.run(
        list(command), check=False, capture_output=True, text=True, timeout=900, env=child_env
    )
    output = "\n".join(part for part in (completed.stdout, completed.stderr) if part)
    return {
        "returncode": completed.returncode,
        "output_suppressed": True,
        "output_line_count": len(output.splitlines()),
    }


def windows_command_template(
    manifest: Dict[str, object], installer: Dict[str, object], agents: Sequence[str], transport: str
) -> str:
    credential_part = (
        "# 先在当前 PowerShell 会话设置 $env:ONESUITE_PILOT_CLS_SECRET_ID / $env:ONESUITE_PILOT_CLS_SECRET_KEY（不要写入脚本或聊天）\n"
        if transport == "env"
        else ""
    )
    credential_args = "" if transport == "env" else " -ClsSecretId '<SecretId>' -ClsSecretKey '<SecretKey>'"
    return (
        f"{credential_part}"
        f"$installer = \"$env:TEMP\\onesuite-installer-{manifest['version']}.ps1\"\n"
        f"Invoke-WebRequest -UseBasicParsing \"{WINDOWS_INSTALLER_URL}\" -OutFile $installer\n"
        f"if ((Get-FileHash -Algorithm SHA256 $installer).Hash.ToLower() -ne '{installer['sha256']}') "
        "{ Remove-Item $installer; throw 'OneSuite installer SHA-256 mismatch' }\n"
        f"& $installer install -Version '{manifest['version']}' -ClsEndpoint '<endpoint>' "
        f"-ClsTopicId '<topic-id>'{credential_args} -Agents '{','.join(agents)}'"
    )


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def _risks(installer: Dict[str, object], transport: str, additional_enabled: Sequence[str]) -> List[str]:
    risks = [
        "安装器会运行 npm 安装，并修改所选 Agent 的 Hook/插件配置、注册用户级自启动服务",
    ]
    if installer.get("verification") != "manifest":
        risks.append(
            "当前 OneSuite 版本未在 manifest 发布安装器 SHA-256；需你确认本计划展示的安装器 SHA-256"
        )
    if transport != "env":
        risks.append(
            "当前 OneSuite 版本不支持环境变量传入凭证；安装子进程存活期间命令行参数含 SecretId/SecretKey"
        )
    if additional_enabled:
        risks.append("以下已启用 Agent 会继续上报到同一 Topic：" + ",".join(additional_enabled))
    return risks


def execute_install(
    *,
    integration: str,
    region: str,
    topic_id: str,
    endpoint: Optional[str],
    yes: bool,
    agents: Sequence[str] = (),
    onesuite_version: Optional[str] = None,
    accept_installer_sha256: Optional[str] = None,
    home_override: Optional[Path] = None,
    system_override: Optional[str] = None,
    process_checker_override: Optional[Callable[[int, Path], bool]] = None,
    manifest_override: Optional[Dict[str, object]] = None,
) -> Dict[str, object]:
    region = validate_region(region)
    endpoint_profile = resolve_upload_endpoint(region, integration, endpoint)
    endpoint = endpoint_profile["selected_host"]
    topic_id = validate_topic_id(topic_id)
    system = system_override or platform.system()
    home = (home_override or Path.home()).expanduser().resolve()

    if system not in ("Darwin", "Linux", "Windows"):
        return {"status": "unsupported_platform", "platform": system}

    try:
        _, _, credential_source = resolve_credential_pair(integration)
        credential_error = None
    except CredentialConfigurationError as exc:
        credential_source, credential_error = "missing", str(exc)

    try:
        child_env = minimal_child_env(home)
        node_version = trusted_runtime_path(home)[1]
    except RuntimeError as exc:
        return {"status": "prerequisite_failed", "error": str(exc)}

    manifest = manifest_override or fetch_manifest()
    transport = credential_transport(manifest)
    enabled_summary = existing_enabled_agents(home)

    with tempfile.TemporaryDirectory(prefix="tencentcloud-agentobs-onesuite-") as temp_dir:
        work = Path(temp_dir)
        package_path = work / f"{PACKAGE_NAME}-{manifest['version']}.tar.gz"
        try:
            package_sha256 = download_verified_package(manifest, package_path)
            package_root = safe_extract_package(package_path, work / "package")
        except RuntimeError as exc:
            return {"status": "download_failed", "error": str(exc)}

        # PATH is not secret; keep the user's PATH so CLI-only Agents are detected.
        probe_env = {**child_env, "PATH": os.pathsep.join(filter(None, [child_env.get("PATH"), os.environ.get("PATH")]))}
        probe = probe_package_agents(package_root, probe_env)
        selection = resolve_target_agents(integration, agents, probe)
        selected = list(selection["selected_agents"])
        additional_enabled = (
            sorted(set(enabled_summary["enabled_agents"]) - set(selected)) if selected else []
        )

        if system == "Windows":
            installer = windows_installer_hash(manifest)
        else:
            installer_path = work / "installer.sh"
            try:
                installer = download_installer(manifest, installer_path)
            except RuntimeError as exc:
                return {"status": "download_failed", "error": str(exc)}

        base: Dict[str, object] = {
            "integration": integration,
            "platform": system,
            "region": region,
            "endpoint": endpoint,
            "endpoint_profile": endpoint_profile,
            "topic_id": topic_id,
            "onesuite": {
                "version": manifest["version"],
                "git_commit": manifest.get("git_commit"),
                "released_at": manifest.get("released_at"),
                "package_sha256": package_sha256,
                "package_verification": "manifest",
                "installer_sha256": installer["sha256"],
                "installer_verification": installer["verification"],
                "credential_transport": transport,
            },
            "agent_probe": {
                "status": probe["status"],
                "detected_agents": probe["detected"],
                "hidden_agents": probe["hidden"],
            },
            "agent_selection": selection,
            "existing_agent_state": enabled_summary,
            "additional_enabled_agents": additional_enabled,
            "node_version": node_version,
            "credential_source": credential_source,
            "credential_error": credential_error,
            "planned_local_writes": planned_paths(home, selected, system),
            "automatic_update": False,
            "system_service": False,
            "risks": _risks(installer, transport, additional_enabled),
            "secret_values_in_output": False,
        }

        if probe["status"] != "probed":
            return {**base, "status": "agent_probe_failed"}
        if selection["status"] == "agent_selection_required":
            return {
                **base,
                "status": "agent_selection_required",
                "progress": progress(
                    phase="onesuite_agent_selection",
                    status="confirmation_required",
                    completed_steps=["下载并校验 OneSuite 安装包", "探测本机 Agent"],
                    current_step="等待你选择要接入的 Agent",
                    next_action="从检测到的 Agent 中选择一个或多个，Skill 会用 --agents 重新生成计划。",
                    expected_result="得到只包含所选 Agent 的安装计划",
                    requires_user_confirmation=True,
                ),
            }
        if selection["status"] != "selected":
            return {**base, "status": selection["status"]}

        installer_confirmation_needed = installer["verification"] != "manifest"
        if installer_confirmation_needed and not LEGACY_UNVERIFIED_INSTALLER_ALLOWED:
            return {**base, "status": "installer_hash_not_published"}
        if transport != "env" and not LEGACY_ARGV_CREDENTIALS_ALLOWED:
            return {**base, "status": "credential_env_not_supported"}

        confirm_args = [
            "--yes",
            f"--agents {','.join(selected)}",
            f"--onesuite-version {manifest['version']}",
        ]
        if installer_confirmation_needed:
            confirm_args.append(f"--accept-installer-sha256 {installer['sha256']}")
        base["confirmation_arguments"] = " ".join(confirm_args)

        if system == "Windows":
            return {
                **base,
                "status": "windows_powershell_required",
                "powershell_command_template": windows_command_template(
                    manifest, installer, selected, transport
                ),
                "next_action": "请在 PowerShell 中执行模板；脚本会先校验安装器 SHA-256，且不修改执行策略。",
            }

        if not yes:
            return {
                **base,
                "status": "confirmation_required",
                "progress": progress(
                    phase="onesuite_installation",
                    status="confirmation_required",
                    completed_steps=["下载并校验 OneSuite 安装包", "探测本机 Agent", "生成安装计划"],
                    current_step="等待你确认 OneSuite 本机安装计划",
                    next_action="确认后追加 confirmation_arguments 执行；安装成功后创建新会话并回查 Trace。",
                    expected_result="Hook、用户级服务和配置安全检查通过；之后仍需真实 Trace 验证",
                    requires_user_confirmation=True,
                ),
            }

        if onesuite_version != manifest["version"]:
            return {
                **base,
                "status": "onesuite_version_changed",
                "next_action": "OneSuite 已发布新版本或未传 --onesuite-version；请重新生成计划并确认。",
            }
        if installer_confirmation_needed and (accept_installer_sha256 or "").lower() != installer["sha256"]:
            return {**base, "status": "installer_confirmation_required"}

        try:
            secret_id, secret_key, _ = resolve_credential_pair(integration)
        except CredentialConfigurationError as exc:
            raise SystemExit(MISSING_CREDENTIALS) from exc

        backup = make_backup(home, selected)
        command, extra_env = build_install_command(
            installer_path=installer_path,
            version=str(manifest["version"]),
            package_path=package_path,
            endpoint=endpoint,
            topic_id=topic_id,
            agents=selected,
            transport=transport,
            secret_id=secret_id,
            secret_key=secret_key,
        )
        previous_umask = os.umask(0o077)
        try:
            install_result = run_install(command, {**child_env, **extra_env})
        finally:
            os.umask(previous_umask)

    config_security = secure_config(home / ".onesuite-pilot" / "config.json", home)
    post_state = existing_enabled_agents(home)
    result = {**base, **backup, "install": install_result, "config_security": config_security}

    state_changes = changed_agent_states(enabled_summary, post_state)
    if state_changes:
        return {
            **result,
            "status": "agent_enabled_state_changed",
            "error_code": "AGENT_ENABLED_STATE_CHANGED",
            "changed_agent_states": state_changes,
            "next_action": "恢复安装前的 Agent enabled/disabled 状态后重新检查。",
        }
    if install_result["returncode"] != 0:
        return {**result, "status": "install_failed"}
    if config_security["status"] != "secured":
        return {**result, "status": "config_security_failed"}

    disabled_targets = sorted(set(selected) - set(post_state.get("enabled_agents", [])))
    if disabled_targets:
        return {
            **result,
            "status": "target_agents_disabled",
            "error_code": "AGENT_ENABLED_STATE_PRESERVED",
            "preserved_disabled_agents": disabled_targets,
            "next_action": "目标 Agent 之前处于禁用状态；等待用户确认是否启用，不擅自修改。",
        }

    hook_agents = [agent for agent in selected if agent in ("codebuddy", "workbuddy")]
    hook_verification = (
        verify_agent_hooks(home, hook_agents)
        if hook_agents
        else {"verified": True, "agents": {}, "scope": "config_only_for_non_codebuddy_workbuddy_agents"}
    )
    if not hook_verification["verified"]:
        return {**result, "status": "hook_verification_failed", "hook_verification": hook_verification}

    status_command = find_status_command(home)
    if status_command:
        service = run_service_status(
            [status_command, "status"], minimal_child_env(home), home, process_checker_override
        )
    else:
        service = {
            "status": "unverified",
            "error_code": "SERVICE_STATUS_UNVERIFIED",
            "next_action": "onesuite-pilot 命令不存在，执行只读服务诊断。",
            "output_suppressed": True,
        }

    return {
        **result,
        "status": "installed" if service["status"] == "running" else "installed_status_unverified",
        "service_status": service,
        "hook_verification": hook_verification,
        "effective_agents": selected,
        "trace_verification": {
            "status": "pending_new_agent_session_and_cls_search",
            "topic_id": topic_id,
            "agents": {agent: "pending" for agent in selected},
            "same_topic_required": len(selected) > 1,
        },
        "console_url": AGENT_OBSERVE_CONSOLE_URL,
        "progress": progress(
            phase="onesuite_installation",
            status="pending",
            completed_steps=[
                "下载并校验 OneSuite 安装包和安装器",
                "安装 OneSuite-Pilot 并完成配置安全检查",
                "完成 Hook 和服务状态检查",
            ],
            current_step="等待新建 Agent 会话并回查 Trace",
            next_action=f"为每个已接入 Agent 创建一次无敏感测试会话，然后回查 Trace；控制台：{AGENT_OBSERVE_CONSOLE_URL}",
            expected_result="目标 Topic 中查到每个 Agent 的完整 Trace 后，接入完成",
            requires_user_confirmation=False,
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Plan or execute a verified OneSuite-Pilot installation")
    parser.add_argument("--integration", choices=ONESUITE_AGENT_INTEGRATIONS, required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--topic-id", required=True)
    parser.add_argument("--endpoint", help="可选；未提供时按 Region 自动选择 CLS Endpoint")
    parser.add_argument("--agents", help="用户从探测结果中选择的 OneSuite Agent ID，逗号分隔")
    parser.add_argument("--onesuite-version", help="执行时必须等于计划中的 OneSuite 版本")
    parser.add_argument("--accept-installer-sha256", help="manifest 未发布安装器哈希时，用户确认的安装器 SHA-256")
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args()

    try:
        result = execute_install(
            integration=args.integration,
            region=args.region,
            topic_id=args.topic_id,
            endpoint=args.endpoint,
            yes=args.yes,
            agents=parse_agent_list(args.agents),
            onesuite_version=args.onesuite_version,
            accept_installer_sha256=args.accept_installer_sha256,
        )
    except (ValueError, RuntimeError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc), "secret_values_in_output": False}, ensure_ascii=False, indent=2))
        raise SystemExit(INSTALL_FAILED) from exc

    print(json.dumps(result, ensure_ascii=False, indent=2))
    status = result["status"]
    if status in ("confirmation_required", "agent_selection_required", "installer_confirmation_required", "onesuite_version_changed"):
        raise SystemExit(CONFIRMATION_REQUIRED)
    if status in ("unsupported_platform", "windows_powershell_required"):
        raise SystemExit(UNSUPPORTED_PLATFORM)
    if status == "download_failed":
        raise SystemExit(DOWNLOAD_FAILED)
    if status != "installed":
        raise SystemExit(INSTALL_FAILED)


if __name__ == "__main__":
    main()
