#!/usr/bin/env python3
"""Resolve Tencent Cloud credentials from process env or a private env file."""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Mapping, MutableMapping, Tuple

TENCENT_KEYS = ("TENCENTCLOUD_SECRET_ID", "TENCENTCLOUD_SECRET_KEY")
DSH_KEYS = ("CLS_SECRET_ID", "CLS_SECRET_KEY")
TOKEN_KEY = "TENCENTCLOUD_TOKEN"
API_KEY_KEY = "CLS_API_KEY"
SKILL_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CREDENTIAL_FILE = SKILL_ROOT / ".credentials" / "credentials.env"
LEGACY_CREDENTIAL_FILE = Path("~/.config/tencentcloud-cls-agent-obs/credentials.env")
_ALLOWED_FILE_KEYS = set(TENCENT_KEYS + DSH_KEYS + (TOKEN_KEY, API_KEY_KEY))
_ENV_KEY_PATTERN = re.compile(r"^[A-Z_][A-Z0-9_]*$")
_MAX_CREDENTIAL_FILE_BYTES = 16 * 1024


class CredentialConfigurationError(ValueError):
    pass


def credential_file_path() -> Path:
    """Return the Skill-local credential-file location."""
    return DEFAULT_CREDENTIAL_FILE.expanduser()


def _selected_credential_file(explicit: Path | None = None) -> Path:
    if explicit is not None:
        return explicit.expanduser()
    preferred = credential_file_path()
    if preferred.exists():
        return preferred
    legacy = LEGACY_CREDENTIAL_FILE.expanduser()
    return legacy if legacy.exists() else preferred


def _validate_windows_acl(path: Path) -> None:
    """Reject Windows files readable by identities other than owner/system/admin."""
    shell = shutil.which("powershell.exe") or shutil.which("powershell") or shutil.which("pwsh")
    if not shell:
        raise CredentialConfigurationError(
            "Unable to validate credential file ACL because PowerShell is unavailable"
        )
    script = r"""
$ErrorActionPreference = 'Stop'
$acl = Get-Acl -LiteralPath $args[0]
$current = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$allowed = @($current, 'S-1-5-18', 'S-1-5-32-544')
$bad = @()
foreach ($rule in $acl.Access) {
  if ($rule.AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow) { continue }
  try { $sid = $rule.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value }
  catch { $sid = $rule.IdentityReference.Value }
  if ($allowed -notcontains $sid) { $bad += $sid }
}
$ownerSid = $acl.Owner
try { $ownerSid = ([System.Security.Principal.NTAccount]$acl.Owner).Translate([System.Security.Principal.SecurityIdentifier]).Value }
catch {}
[pscustomobject]@{ owner = $ownerSid; current = $current; disallowed = @($bad | Select-Object -Unique) } | ConvertTo-Json -Compress
"""
    try:
        completed = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", script, str(path)],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
        payload = json.loads(completed.stdout.strip())
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise CredentialConfigurationError(
            f"Unable to validate credential file ACL: {path}"
        ) from exc
    if payload.get("owner") not in {
        payload.get("current"),
        "S-1-5-18",
        "S-1-5-32-544",
    }:
        raise CredentialConfigurationError(
            f"Credential file must be owned by the current user: {path}"
        )
    disallowed = payload.get("disallowed") or []
    if isinstance(disallowed, str):
        disallowed = [disallowed]
    if disallowed:
        raise CredentialConfigurationError(
            "Credential file ACL grants access to other identities: "
            + ", ".join(str(value) for value in disallowed)
        )


def _parse_value(raw: str, line_number: int) -> str:
    value = raw.strip()
    if not value:
        return ""
    if value[0] in ("'", '"'):
        try:
            parsed = ast.literal_eval(value)
        except (SyntaxError, ValueError) as exc:
            raise CredentialConfigurationError(
                f"Credential file has invalid quoting on line {line_number}"
            ) from exc
        if not isinstance(parsed, str):
            raise CredentialConfigurationError(
                f"Credential file value must be text on line {line_number}"
            )
        return parsed
    if value.endswith(("'", '"')):
        raise CredentialConfigurationError(
            f"Credential file has mismatched quotes on line {line_number}"
        )
    return value


def read_credential_file(path: Path | None = None) -> dict[str, str]:
    """Read a strict, owner-only env file without evaluating shell syntax."""
    credential_path = _selected_credential_file(path)
    if not credential_path.exists():
        return {}
    try:
        file_stat = credential_path.lstat()
    except OSError as exc:
        raise CredentialConfigurationError(
            f"Unable to inspect credential file: {credential_path}"
        ) from exc
    if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
        raise CredentialConfigurationError(
            f"Credential file must be a regular non-symlink file: {credential_path}"
        )
    if getattr(file_stat, "st_nlink", 1) != 1:
        raise CredentialConfigurationError(
            f"Credential file must not have hard links: {credential_path}"
        )
    if os.name == "nt":
        _validate_windows_acl(credential_path)
    else:
        if hasattr(os, "getuid") and file_stat.st_uid != os.getuid():
            raise CredentialConfigurationError(
                f"Credential file must belong to the current user: {credential_path}"
            )
        if stat.S_IMODE(file_stat.st_mode) & 0o077 or not stat.S_IMODE(file_stat.st_mode) & 0o400:
            raise CredentialConfigurationError(
                f"Credential file permissions must be owner-only (0600 or 0400): {credential_path}"
            )
    if file_stat.st_size > _MAX_CREDENTIAL_FILE_BYTES:
        raise CredentialConfigurationError("Credential file exceeds the safety limit")
    try:
        lines = credential_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise CredentialConfigurationError(
            f"Unable to read credential file: {credential_path}"
        ) from exc

    values: dict[str, str] = {}
    for line_number, raw_line in enumerate(lines, 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            raise CredentialConfigurationError(
                f"Credential file must contain KEY=VALUE on line {line_number}"
            )
        key, raw_value = line.split("=", 1)
        key = key.strip()
        if key not in _ALLOWED_FILE_KEYS or not _ENV_KEY_PATTERN.fullmatch(key):
            raise CredentialConfigurationError(
                f"Credential file contains an unsupported key on line {line_number}"
            )
        values[key] = _parse_value(raw_value, line_number)
    return values


def pair_state(environment: Mapping[str, str], keys: Tuple[str, str]) -> str:
    first = bool(environment.get(keys[0]))
    second = bool(environment.get(keys[1]))
    if first and second:
        return "complete"
    if first or second:
        return "incomplete"
    return "missing"


def _pair_from_source(
    environment: Mapping[str, str],
    file_values: Mapping[str, str],
    keys: Tuple[str, str],
    process_source: str,
    file_source: str,
) -> tuple[str, str, str] | None:
    current_state = pair_state(environment, keys)
    if current_state == "complete":
        return environment[keys[0]], environment[keys[1]], process_source
    if current_state == "incomplete":
        raise CredentialConfigurationError(
            f"{keys[0]} and {keys[1]} must be configured together"
        )
    file_state = pair_state(file_values, keys)
    if file_state == "complete":
        return file_values[keys[0]], file_values[keys[1]], file_source
    if file_state == "incomplete":
        raise CredentialConfigurationError(
            f"Credential file requires {keys[0]} and {keys[1]} together"
        )
    return None


def _apply_file_values_to_process(file_values: Mapping[str, str], pair: tuple[str, str]) -> None:
    """Make file-backed credentials visible to the current child process only."""
    os.environ.update({key: file_values[key] for key in pair})
    if file_values.get(TOKEN_KEY) and not os.environ.get(TOKEN_KEY):
        os.environ[TOKEN_KEY] = file_values[TOKEN_KEY]


# Keys that must never reach third-party package managers (pip/npm/pnpm/yarn),
# whose install hooks run arbitrary package code.
SENSITIVE_ENV_KEYS = frozenset(
    TENCENT_KEYS
    + DSH_KEYS
    + (
        TOKEN_KEY,
        API_KEY_KEY,
        "LANGFUSE_SECRET_KEY",
        "LANGFUSE_PUBLIC_KEY",
        "ONESUITE_PILOT_CLS_SECRET_ID",
        "ONESUITE_PILOT_CLS_SECRET_KEY",
    )
)


def scrubbed_environment(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a copy of the environment without any cloud or tracing secrets."""
    source = os.environ if base is None else base
    return {
        key: value
        for key, value in source.items()
        if key not in SENSITIVE_ENV_KEYS
        and not key.upper().endswith(("_SECRET_KEY", "_SECRET_ID", "_SECRETKEY", "_SECRETID"))
    }


def resolve_credential_pair(
    integration: str | None = None,
    environment: Mapping[str, str] | None = None,
    credential_file: Path | None = None,
) -> tuple[str, str, str]:
    process_environment = environment if environment is not None else os.environ
    if environment is None:
        needs_file = (
            pair_state(process_environment, DSH_KEYS) == "missing"
            and pair_state(process_environment, TENCENT_KEYS) == "missing"
            if integration == "dsh"
            else pair_state(process_environment, TENCENT_KEYS) == "missing"
        )
        file_values = read_credential_file(credential_file) if needs_file else {}
    else:
        file_values = {}
    selected_file = _selected_credential_file(credential_file)
    file_source = f"credential file: {selected_file}"

    if integration == "dsh":
        dsh_state = pair_state(process_environment, DSH_KEYS)
        tencent_state = pair_state(process_environment, TENCENT_KEYS)
        if dsh_state == "complete":
            return process_environment[DSH_KEYS[0]], process_environment[DSH_KEYS[1]], "CLS_SECRET_ID/CLS_SECRET_KEY"
        if tencent_state == "complete":
            return (
                process_environment[TENCENT_KEYS[0]],
                process_environment[TENCENT_KEYS[1]],
                "TENCENTCLOUD_SECRET_ID/TENCENTCLOUD_SECRET_KEY mapped for DSH",
            )
        if dsh_state == "incomplete" or tencent_state == "incomplete":
            raise CredentialConfigurationError(
                "DSH credentials require one complete pair: CLS_SECRET_ID/CLS_SECRET_KEY "
                "or TENCENTCLOUD_SECRET_ID/TENCENTCLOUD_SECRET_KEY"
            )
        file_dsh_state = pair_state(file_values, DSH_KEYS)
        file_tencent_state = pair_state(file_values, TENCENT_KEYS)
        if file_dsh_state == "complete":
            _apply_file_values_to_process(file_values, DSH_KEYS)
            return file_values[DSH_KEYS[0]], file_values[DSH_KEYS[1]], file_source
        if file_tencent_state == "complete":
            _apply_file_values_to_process(file_values, TENCENT_KEYS)
            return file_values[TENCENT_KEYS[0]], file_values[TENCENT_KEYS[1]], file_source + " (mapped for DSH)"
        if file_dsh_state == "incomplete" or file_tencent_state == "incomplete":
            raise CredentialConfigurationError(
                "Credential file requires one complete DSH pair: "
                "CLS_SECRET_ID/CLS_SECRET_KEY or TENCENTCLOUD_SECRET_ID/TENCENTCLOUD_SECRET_KEY"
            )
        raise CredentialConfigurationError(
            "No complete DSH credential pair is visible in the process environment "
            f"or {credential_file or credential_file_path()}"
        )

    pair = _pair_from_source(
        process_environment,
        file_values,
        TENCENT_KEYS,
        "process environment",
        file_source,
    )
    if pair is not None:
        if pair[2].startswith("credential file"):
            _apply_file_values_to_process(file_values, TENCENT_KEYS)
            return pair[0], pair[1], file_source
        return pair
    raise CredentialConfigurationError(
        "Missing TENCENTCLOUD_SECRET_ID and TENCENTCLOUD_SECRET_KEY in the process "
        f"environment or {credential_file or credential_file_path()}"
    )


def apply_framework_sdk_environment(
    integration: str,
    target: MutableMapping[str, str] | None = None,
    auth: str = "secret",
    api_key: str | None = None,
) -> str:
    """Map the Skill's canonical credentials to the Python/Node SDKs in memory.

    ``auth="secret"`` maps SecretId/SecretKey to ``CLS_SECRET_ID/CLS_SECRET_KEY``;
    ``auth="api-key"`` maps a request-provided CLS API Key or the stored API Key
    to ``CLS_API_KEY`` and removes the pair.
    """
    if integration not in {"openai-agents", "agentscope", "langchain", "python-agent", "pi-sdk"}:
        raise CredentialConfigurationError(
            "Framework SDK credential mapping supports openai-agents, agentscope, langchain, python-agent, or pi-sdk"
        )
    environment = target if target is not None else os.environ
    if auth == "api-key":
        if api_key:
            source = "request-provided API Key"
        else:
            api_key, source = resolve_api_key()
        environment[API_KEY_KEY] = api_key
        environment.pop("CLS_SECRET_ID", None)
        environment.pop("CLS_SECRET_KEY", None)
        return source
    if auth == "secret":
        secret_id, secret_key, source = resolve_credential_pair(integration)
        environment["CLS_SECRET_ID"] = secret_id
        environment["CLS_SECRET_KEY"] = secret_key
        environment.pop(API_KEY_KEY, None)
        return source
    raise CredentialConfigurationError(
        f"Framework SDK auth must be 'secret' or 'api-key', got {auth!r}"
    )


def resolve_api_key(
    environment: Mapping[str, str] | None = None,
    credential_file: Path | None = None,
) -> tuple[str, str]:
    """Resolve a CLS API Key from the process env or the private credential file."""
    process_environment = environment if environment is not None else os.environ
    api_key = process_environment.get(API_KEY_KEY)
    if api_key:
        return api_key, "process environment"
    file_values = read_credential_file(credential_file) if environment is None else {}
    if file_values.get(API_KEY_KEY):
        return (
            file_values[API_KEY_KEY],
            f"credential file: {_selected_credential_file(credential_file)}",
        )
    raise CredentialConfigurationError(
        f"Missing {API_KEY_KEY} in the process environment or "
        f"{credential_file or credential_file_path()}"
    )


_API_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_\-.]{16,512}$")


def api_key_fingerprint(api_key: str) -> str:
    return f"{api_key[:7]}…{api_key[-4:]}" if len(api_key) > 12 else "***"


def store_api_key(api_key: str, credential_file: Path | None = None) -> Path:
    """Persist a user-provided CLS API Key to the owner-only Skill credential file.

    Other keys already in the file are preserved; the write is atomic and the
    resulting file is 0600 so long-running applications can read it later.
    """
    value = api_key.strip()
    if not _API_KEY_PATTERN.fullmatch(value):
        raise CredentialConfigurationError("CLS API Key format is invalid")
    path = (credential_file or credential_file_path()).expanduser()
    existing = read_credential_file(path) if path.exists() else {}
    existing[API_KEY_KEY] = value
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(path.parent, 0o700)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write("# Managed by tencentcloud-agentobs-skill. Do not commit.\n")
            for key in sorted(existing):
                handle.write(f"{key}={existing[key]}\n")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()
    if os.name != "nt":
        os.chmod(path, 0o600)
    return path


def persist_request_api_key(api_key: str | None, from_stdin: bool = False) -> str | None:
    """Store a prompt-provided API Key (argv or stdin) and return its fingerprint."""
    if from_stdin:
        import sys

        api_key = sys.stdin.readline().strip()
        if not api_key:
            raise CredentialConfigurationError("No CLS API Key received on stdin")
    if not api_key:
        return None
    store_api_key(api_key)
    return api_key_fingerprint(api_key.strip())


def persist_api_key_from_args(args, parser) -> None:
    """Store ``--api-key`` / ``--api-key-stdin`` input before the script continues."""
    import sys

    from_stdin = bool(getattr(args, "api_key_stdin", False))
    value = getattr(args, "api_key", None)
    if (value or from_stdin) and getattr(args, "auth", "api-key") != "api-key":
        parser.error("--api-key/--api-key-stdin require --auth api-key")
    try:
        fingerprint = persist_request_api_key(value, from_stdin=from_stdin)
    except CredentialConfigurationError as exc:
        parser.error(str(exc))
    if fingerprint:
        print(
            f"CLS_API_KEY_STORED: {fingerprint} -> {credential_file_path()} (0600)",
            file=sys.stderr,
        )
    if hasattr(args, "api_key"):
        args.api_key = None


def apply_python_probe_environment(
    auth: str = "secret",
    target: MutableMapping[str, str] | None = None,
    api_key: str | None = None,
) -> str:
    """Map the Skill's credentials to the Python probe runtime env in memory.

    ``auth="secret"`` maps SecretId/SecretKey to ``CLS_SECRET_ID/CLS_SECRET_KEY``;
    ``auth="api-key"`` maps a request-provided CLS API Key or the stored API Key
    to ``CLS_API_KEY`` and removes the pair.
    """
    if auth == "api-key":
        if api_key:
            source = "request-provided API Key"
        else:
            api_key, source = resolve_api_key()
        environment = target if target is not None else os.environ
        environment[API_KEY_KEY] = api_key
        environment.pop("CLS_SECRET_ID", None)
        environment.pop("CLS_SECRET_KEY", None)
        return source
    if auth == "secret":
        secret_id, secret_key, source = resolve_credential_pair("python-agent")
        environment = target if target is not None else os.environ
        environment["CLS_SECRET_ID"] = secret_id
        environment["CLS_SECRET_KEY"] = secret_key
        environment.pop(API_KEY_KEY, None)
        return source
    raise CredentialConfigurationError(
        f"Python probe auth must be 'secret' or 'api-key', got {auth!r}"
    )


def dsh_runtime_mapping_expressions() -> tuple[str, str]:
    cls_complete = "process.env.CLS_SECRET_ID && process.env.CLS_SECRET_KEY"
    tencent_complete = (
        "process.env.TENCENTCLOUD_SECRET_ID && process.env.TENCENTCLOUD_SECRET_KEY"
    )
    secret_id = (
        f"{cls_complete} ? process.env.CLS_SECRET_ID : "
        f"({tencent_complete} ? process.env.TENCENTCLOUD_SECRET_ID : undefined)"
    )
    secret_key = (
        f"{cls_complete} ? process.env.CLS_SECRET_KEY : "
        f"({tencent_complete} ? process.env.TENCENTCLOUD_SECRET_KEY : undefined)"
    )
    return secret_id, secret_key
