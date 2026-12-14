#!/usr/bin/env python3
"""Plan or perform a user-confirmed restart of exact running DSH profiles."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import shlex
import signal
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dsh_process
import dsh_restart_gate
from credential_compat import (
    CredentialConfigurationError,
    resolve_api_key,
    resolve_credential_pair,
)

PS_BIN = Path("/bin/ps")
LSOF_BIN = Path("/usr/sbin/lsof")
STOP_TIMEOUT_SECONDS = 15
START_OBSERVE_SECONDS = 3
ALLOWED_PROFILES = ("web", "headless", "harness")
ASSISTED_RESTART_PROFILES = ("web",)
RESTART_ENV_KEYS = {
    "HOME",
    "SHELL",
    "USER",
    "LOGNAME",
    "LANG",
    "TMPDIR",
    "TERM",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
}
RESTART_ENV_PREFIXES = (
    "LC_",
    "CLS_",
    "TENCENTCLOUD_",
    "OPENAI_",
    "ANTHROPIC_",
    "DEEPSEEK_",
    "AZURE_OPENAI_",
    "GOOGLE_",
    "GEMINI_",
    "AWS_",
    "OLLAMA_",
    "OPENROUTER_",
    "MINIMAX_",
    "MOONSHOT_",
    "ZHIPU_",
    "VOLCENGINE_",
    "ARK_",
    "HUNYUAN_",
    "DASHSCOPE_",
)


def canonical_web_argv(raw_argv: Sequence[str], detected: Dict[str, str]) -> List[str]:
    if len(raw_argv) < 3:
        raise RuntimeError("DSH process command is incomplete")
    node_bin = Path(detected["DSH_NODE_BIN"])
    dsh_bin = Path(detected["DSH_BIN"])
    try:
        node_matches = os.path.samefile(raw_argv[0], node_bin)
        dsh_matches = os.path.samefile(raw_argv[1], dsh_bin)
    except OSError as exc:
        raise RuntimeError("Unable to verify DSH process executable") from exc
    if not node_matches or not dsh_matches:
        raise RuntimeError("Process does not use the detected DSH Node and entry")
    arguments = list(raw_argv[2:])
    if arguments[0] == "web":
        remaining = arguments[1:]
    elif len(arguments) >= 2 and arguments[:2] == ["--profile", "web"]:
        remaining = arguments[2:]
    else:
        raise RuntimeError("Assisted restart only accepts an unambiguous web profile")
    if "--profile" in remaining or "web" in remaining:
        raise RuntimeError("Conflicting or duplicate DSH profile arguments are not restartable")
    canonical = [str(node_bin), str(dsh_bin), "web"]
    seen = set()
    index = 0
    while index < len(remaining):
        option = remaining[index]
        if option not in ("--host", "--port") or option in seen:
            raise RuntimeError("DSH web arguments are outside the assisted restart allowlist")
        if index + 1 >= len(remaining):
            raise RuntimeError(f"DSH web option {option} has no value")
        value = remaining[index + 1]
        if option == "--port":
            if not value.isdigit() or not 0 <= int(value) <= 65535:
                raise RuntimeError("DSH web port is invalid")
        elif (
            len(value) > 255
            or not re.fullmatch(r"[A-Za-z0-9._:\[\]-]+", value)
        ):
            raise RuntimeError("DSH web host is invalid")
        canonical.extend([option, value])
        seen.add(option)
        index += 2
    return canonical


def process_start_time(pid: str) -> str:
    completed = subprocess.run(
        [str(PS_BIN), "-p", pid, "-o", "lstart="],
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
        env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
    )
    value = " ".join(completed.stdout.split())
    if completed.returncode != 0 or not value:
        raise RuntimeError("Unable to determine DSH process start time")
    return value


def process_snapshot(pid: str, detected: Dict[str, str]) -> Dict[str, object]:
    if not pid.isdigit() or int(pid) <= 1:
        raise RuntimeError("Invalid DSH process ID")
    uid_text = dsh_process.run_ps(int(pid), "uid")
    if not uid_text.isdigit() or int(uid_text) != os.getuid():
        raise RuntimeError("DSH process is not owned by the current user")
    raw_argv, _ = dsh_process.process_payload(int(pid))
    argv = canonical_web_argv(raw_argv, detected)
    cwd = process_cwd(pid)
    cwd_info = os.stat(cwd, follow_symlinks=False)
    started_at = process_start_time(pid)
    return {
        "pid": int(pid),
        "profile": "web",
        "argv": argv,
        "node_bin": str(Path(detected["DSH_NODE_BIN"]).resolve()),
        "dsh_bin": str(Path(detected["DSH_BIN"]).resolve()),
        "dsh_home": str(Path(detected["DSH_HOME"]).expanduser().absolute()),
        "cwd": cwd,
        "cwd_device": cwd_info.st_dev,
        "cwd_inode": cwd_info.st_ino,
        "started_at": started_at,
        "command_sha256": hashlib.sha256(
            json.dumps(argv, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
    }


def process_cwd(pid: str) -> str:
    proc_cwd = Path("/proc") / pid / "cwd"
    if proc_cwd.is_symlink():
        cwd = Path(os.readlink(proc_cwd)).expanduser().absolute()
        if not cwd.is_dir():
            raise RuntimeError("DSH process working directory no longer exists")
        return str(cwd)
    lsof = trusted_tool(str(LSOF_BIN), "/usr/bin/lsof")
    completed = subprocess.run(
        [lsof, "-a", "-p", pid, "-d", "cwd", "-Fn"],
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
        env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
    )
    values = [line[1:] for line in completed.stdout.splitlines() if line.startswith("n")]
    if completed.returncode != 0 or len(values) != 1:
        raise RuntimeError("Unable to determine DSH process working directory")
    cwd = Path(values[0]).expanduser().absolute()
    if not cwd.is_dir():
        raise RuntimeError("DSH process working directory no longer exists")
    return str(cwd)


def verify_receipt_binding(state: Dict[str, object]) -> None:
    receipt_path = state.get("receipt_file")
    receipt_sha256 = state.get("receipt_sha256")
    if not isinstance(receipt_path, str) or not isinstance(receipt_sha256, str):
        raise RuntimeError("Restart state is not bound to an installation receipt")
    receipt_file = dsh_restart_gate.normalize_root_alias(Path(receipt_path))
    dsh_restart_gate.read_state(receipt_file)
    if dsh_restart_gate.sha256_state_file(receipt_file) != receipt_sha256:
        raise RuntimeError("DSH installation receipt changed after installation")


def trusted_tool(*candidates: str) -> str:
    for candidate in candidates:
        path = Path(candidate)
        if not path.is_file() or not os.access(path, os.X_OK):
            continue
        info = os.stat(path, follow_symlinks=True)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0
            or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        ):
            continue
        return candidate
    raise RuntimeError("Required root-owned system tool is unavailable")


def system_dsh_pids() -> List[str]:
    pgrep = trusted_tool("/usr/bin/pgrep", "/bin/pgrep")
    completed = subprocess.run(
        [pgrep, "-f", "@deepseek-ai/dsh/lib/bin.js"],
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
        env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
    )
    if completed.returncode not in (0, 1):
        raise RuntimeError("Unable to enumerate running DSH processes")
    return sorted({line.strip() for line in completed.stdout.splitlines() if line.strip().isdigit()})


def confirmation_token_for(
    state_file: Path,
    state: Dict[str, object],
    snapshots: Sequence[Dict[str, object]],
) -> str:
    payload = {
        "state_file": str(dsh_restart_gate.normalize_root_alias(state_file)),
        "installation_receipt_sha256": state.get("receipt_sha256"),
        "processes": [
            {
                "pid": item["pid"],
                "profile": item["profile"],
                "started_at": item["started_at"],
                "cwd": item["cwd"],
                "cwd_device": item["cwd_device"],
                "cwd_inode": item["cwd_inode"],
                "command_sha256": item["command_sha256"],
            }
            for item in snapshots
        ],
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()


def make_plan(
    detector: Path,
    state_file: Path,
    requested_profiles: Sequence[str] | None = None,
) -> tuple[Dict[str, object], List[Dict[str, object]]]:
    state = dsh_restart_gate.read_state(state_file)
    verify_receipt_binding(state)
    detected = dsh_restart_gate.run_detector(detector)
    installed_profiles = sorted(
        {
            str(value)
            for value in state.get("profiles", [])
            if str(value) in ALLOWED_PROFILES
        }
    )
    if not installed_profiles:
        raise RuntimeError("Restart state has no supported target profiles")
    requested = sorted({value.strip().lower() for value in requested_profiles or []})
    if len(requested) > 1:
        raise RuntimeError("Assisted restart handles one profile per explicit confirmation")
    unsupported = [value for value in requested if value not in installed_profiles]
    if unsupported:
        raise RuntimeError(
            "Requested profile was not changed by this installation: " + ", ".join(unsupported)
        )
    unsafe_profiles = [value for value in requested if value not in ASSISTED_RESTART_PROFILES]
    if unsafe_profiles:
        raise RuntimeError(
            "Assisted restart supports only the long-running web profile; restart one-shot or custom profiles manually"
        )
    inventory = dsh_restart_gate.detector_processes(detected)
    snapshots: List[Dict[str, object]] = []
    for process in inventory:
        if (
            process.get("profile") not in installed_profiles
            or process.get("profile") not in ASSISTED_RESTART_PROFILES
        ):
            continue
        process_detected = dict(detected)
        process_detected["DSH_NODE_BIN"] = str(process.get("node_bin", ""))
        process_detected["DSH_BIN"] = str(process.get("dsh_bin", ""))
        process_detected["DSH_HOME"] = str(process.get("dsh_home", ""))
        if not all(
            process_detected.get(key)
            for key in ("DSH_NODE_BIN", "DSH_BIN", "DSH_HOME")
        ):
            raise RuntimeError("DSH process runtime identity is incomplete")
        snapshots.append(process_snapshot(str(process["pid"]), process_detected))
    target_profiles = requested or sorted(
        {str(item["profile"]) for item in snapshots}
    )
    if len(target_profiles) > 1:
        raise RuntimeError("Specify exactly one running profile for assisted restart")
    if not target_profiles:
        raise RuntimeError("No running DSH process matches the installed profiles")
    by_profile: Dict[str, List[Dict[str, object]]] = {
        profile: [item for item in snapshots if item["profile"] == profile]
        for profile in target_profiles
    }
    missing = [profile for profile, items in by_profile.items() if not items]
    ambiguous = [profile for profile, items in by_profile.items() if len(items) > 1]
    if missing:
        raise RuntimeError(
            "No running DSH process found for profile(s): " + ", ".join(missing)
        )
    if ambiguous:
        raise RuntimeError(
            "Multiple running DSH processes found for profile(s): " + ", ".join(ambiguous)
        )
    selected = [by_profile[profile][0] for profile in target_profiles]
    confirmation_token = confirmation_token_for(state_file, state, selected)
    plan = {
        "status": "confirmation_required",
        "error_code": "DSH_RESTART_CONFIRMATION_REQUIRED",
        "profiles": target_profiles,
        "processes": [
            {
                "profile": item["profile"],
                "pid": item["pid"],
                "cwd": item["cwd"],
                "started_at": item["started_at"],
                "command_sha256": item["command_sha256"],
            }
            for item in selected
        ],
        "confirmation_token": confirmation_token,
        "stop_signal": "SIGTERM",
        "force_kill_allowed": False,
        "restart_environment": "explicit DSH/CLS/model environment allowlist from current Skill process",
        "warning": "重启会中断目标 DSH profile 的当前会话；必须先获得用户明确确认。",
        "next_action": "用户确认后使用同一命令追加 --yes 和本计划的 --confirmation-token；未确认不得停止或启动进程。",
        "restart_performed": False,
    }
    return plan, selected


def wait_for_exit(pid: int, timeout_seconds: int = STOP_TIMEOUT_SECONDS) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


def restart_environment(dsh_home: str, node_bin: str) -> Dict[str, str]:
    try:
        api_key: str | None = resolve_api_key()[0]
    except CredentialConfigurationError:
        api_key = None
    if api_key is None:
        resolve_credential_pair("dsh")
    environment = {
        key: value
        for key, value in os.environ.items()
        if key in RESTART_ENV_KEYS or key.startswith(RESTART_ENV_PREFIXES)
    }
    environment["HOME"] = os.environ.get("HOME", str(Path.home()))
    node_directory = str(Path(node_bin).expanduser().absolute().parent)
    environment["PATH"] = ":".join(
        dict.fromkeys([node_directory, "/usr/bin", "/bin", "/usr/sbin", "/sbin"])
    )
    environment["DSH_HOME"] = dsh_home
    if api_key:
        environment["CLS_API_KEY"] = api_key
    return environment


def execute(
    detector: Path,
    state_file: Path,
    yes: bool,
    requested_profiles: Sequence[str] | None = None,
    confirmation_token: str | None = None,
) -> Dict[str, object]:
    plan, snapshots = make_plan(detector, state_file, requested_profiles)
    if not yes:
        return plan
    if (
        not confirmation_token
        or not re.fullmatch(r"[0-9a-f]{64}", confirmation_token)
        or not hmac.compare_digest(confirmation_token, str(plan["confirmation_token"]))
    ):
        raise RuntimeError("Confirmation token does not match the current restart plan")
    state = dsh_restart_gate.read_state(state_file)
    detected = dsh_restart_gate.run_detector(detector)
    dsh_restart_gate.detector_processes(detected)
    current_by_profile: Dict[str, Dict[str, object]] = {}
    for item in snapshots:
        process_detected = dict(detected)
        process_detected["DSH_NODE_BIN"] = str(item["node_bin"])
        process_detected["DSH_BIN"] = str(item["dsh_bin"])
        process_detected["DSH_HOME"] = str(item["dsh_home"])
        current = process_snapshot(str(item["pid"]), process_detected)
        if (
            current["profile"] != item["profile"]
            or current["command_sha256"] != item["command_sha256"]
            or current["cwd"] != item["cwd"]
            or current["cwd_device"] != item["cwd_device"]
            or current["cwd_inode"] != item["cwd_inode"]
            or current["started_at"] != item["started_at"]
        ):
            raise RuntimeError("DSH process changed after the restart plan was generated")
        current_by_profile[str(item["profile"])] = current

    # Validate every restart environment before stopping any running profile.
    # A missing credential or invalid environment must not turn a safe restart
    # request into an avoidable outage.
    environments_by_profile: Dict[str, Dict[str, str]] = {}
    for profile in plan["profiles"]:
        item = current_by_profile[str(profile)]
        environments_by_profile[str(profile)] = restart_environment(
            str(item["dsh_home"]), str(item["node_bin"])
        )

    for profile in plan["profiles"]:
        item = current_by_profile[str(profile)]
        os.kill(int(item["pid"]), signal.SIGTERM)
    for profile in plan["profiles"]:
        item = current_by_profile[str(profile)]
        if not wait_for_exit(int(item["pid"])):
            raise RuntimeError(
                f"DSH profile {profile} did not stop after SIGTERM; no force kill was attempted"
            )

    restarted: List[Dict[str, object]] = []
    for profile in plan["profiles"]:
        item = current_by_profile[str(profile)]
        environment = environments_by_profile[str(profile)]
        process_detected = dict(detected)
        process_detected["DSH_NODE_BIN"] = str(item["node_bin"])
        process_detected["DSH_BIN"] = str(item["dsh_bin"])
        process_detected["DSH_HOME"] = str(item["dsh_home"])
        process = subprocess.Popen(
            list(item["argv"]),
            cwd=str(item["cwd"]),
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        deadline = time.monotonic() + START_OBSERVE_SECONDS
        while time.monotonic() < deadline and process.poll() is None:
            time.sleep(0.1)
        if process.poll() is not None:
            raise RuntimeError(
                f"DSH profile {profile} exited during startup; start it manually to inspect output"
            )
        new_snapshot = process_snapshot(str(process.pid), process_detected)
        if (
            new_snapshot["profile"] != profile
            or new_snapshot["command_sha256"] != item["command_sha256"]
            or new_snapshot["cwd"] != item["cwd"]
            or new_snapshot["cwd_device"] != item["cwd_device"]
            or new_snapshot["cwd_inode"] != item["cwd_inode"]
            or new_snapshot["started_at"] == item["started_at"]
        ):
            raise RuntimeError("Restarted DSH process failed the identity verification")
        restarted.append(
            {
                "profile": profile,
                "previous_pid": item["pid"],
                "previous_started_at": item["started_at"],
                "new_pid": process.pid,
                "new_started_at": new_snapshot["started_at"],
                "cwd": item["cwd"],
                "command_sha256": item["command_sha256"],
            }
        )

    restart_receipt = state_file.with_name(state_file.stem + "-assisted.json")
    receipt = {
        "schema_version": 1,
        "status": "restart_performed_by_skill",
        "confirmed_by_user": True,
        "performed_at": datetime.now(timezone.utc).isoformat(),
        "performed_at_ms": time.time_ns() // 1_000_000,
        "profiles": plan["profiles"],
        "processes": restarted,
        "signal": "SIGTERM",
        "force_kill_performed": False,
        "environment_source": "explicit DSH/CLS/model allowlist from current Skill process",
        "credential_values_recorded": False,
    }
    dsh_restart_gate.write_state(restart_receipt, receipt)
    state["assisted_restart_receipt"] = str(restart_receipt)
    state["assisted_restart_receipt_sha256"] = (
        dsh_restart_gate.sha256_state_file(restart_receipt)
    )
    state["assisted_restart_performed_at_ms"] = receipt["performed_at_ms"]
    dsh_restart_gate.write_state(state_file, state)
    return {
        "status": "restart_performed_by_skill",
        "error_code": None,
        "profiles": plan["profiles"],
        "processes": restarted,
        "restart_receipt": str(restart_receipt),
        "restart_performed": True,
        "force_kill_performed": False,
        "next_action": "请新建无敏感 DSH 测试会话，然后验证安装时间之后生成的 Trace。",
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Plan or perform a user-confirmed DSH profile restart"
    )
    parser.add_argument("--state-file", required=True)
    parser.add_argument(
        "--profile",
        choices=ASSISTED_RESTART_PROFILES,
        help="Restart the installed and currently running web profile",
    )
    parser.add_argument(
        "--detector",
        default=str(Path(__file__).with_name("detect-dsh.sh")),
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Use only after the user explicitly confirms interrupting and restarting profiles",
    )
    parser.add_argument(
        "--confirmation-token",
        help="Exact token returned by the plan the user reviewed; required with --yes",
    )
    args = parser.parse_args()
    try:
        result = execute(
            Path(args.detector).expanduser().absolute(),
            Path(args.state_file).expanduser().absolute(),
            args.yes,
            [args.profile] if args.profile else None,
            args.confirmation_token,
        )
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError, subprocess.TimeoutExpired) as exc:
        result = {
            "status": "failed",
            "error_code": "DSH_ASSISTED_RESTART_FAILED",
            "diagnosis": str(exc),
            "next_action": "保持当前状态并让用户决定是否手动启动；Skill 不会使用 SIGKILL。",
            "restart_performed": False,
            "force_kill_performed": False,
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        raise SystemExit(6)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["status"] == "confirmation_required":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
