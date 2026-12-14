#!/usr/bin/env python3
"""Record and verify manual or user-confirmed assisted DSH restarts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dsh_process import parse_detector_processes, parse_detector_rejected

DETECT_TIMEOUT_SECONDS = 15
SUCCESS_STATUSES = {"restart_confirmed_by_user", "restart_performed_by_skill"}


def parse_detector_output(stdout: str) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for line in stdout.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.startswith("DSH_"):
            result[key] = value
    return result


def run_detector(detector: Path) -> Dict[str, str]:
    if not detector.is_file() or not os.access(detector, os.X_OK):
        raise RuntimeError("DSH detector is missing or not executable")
    completed = subprocess.run(
        [str(detector)],
        check=False,
        capture_output=True,
        text=True,
        timeout=DETECT_TIMEOUT_SECONDS,
        env={
            **{
                key: value
                for key, value in os.environ.items()
                if key in ("HOME", "DSH_HOME", "NVM_DIR", "TMPDIR")
            },
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        },
    )
    detected = parse_detector_output(completed.stdout)
    if detected.get("DSH_STATUS") != "ready" or completed.returncode != 0:
        raise RuntimeError("DSH detector did not return ready")
    detected["DETECTOR_EXIT_CODE"] = str(completed.returncode)
    return detected


def normalize_root_alias(path: Path) -> Path:
    absolute = path.expanduser().absolute()
    parts = absolute.parts
    if len(parts) < 2:
        return absolute
    first = Path(parts[0]) / parts[1]
    if os.path.lexists(first) and stat.S_ISLNK(os.lstat(first).st_mode):
        info = os.lstat(first)
        target = Path(os.readlink(first))
        if info.st_uid == 0:
            if not target.is_absolute():
                target = first.parent / target
            return target.absolute().joinpath(*parts[2:])
    return absolute


def ensure_safe_state_path(path: Path, for_write: bool) -> None:
    path = normalize_root_alias(path)
    parts = path.parts
    current = Path(parts[0])
    for index, part in enumerate(parts[1:], start=1):
        current = current / part
        is_final = index == len(parts) - 1
        if not os.path.lexists(current):
            if for_write and not is_final:
                os.mkdir(current, 0o700)
                continue
            if is_final:
                continue
            raise RuntimeError("State path parent does not exist")
        info = os.lstat(current)
        if stat.S_ISLNK(info.st_mode):
            raise RuntimeError("State path must not contain symbolic links")
        if not is_final and not stat.S_ISDIR(info.st_mode):
            raise RuntimeError("State path parent must be a directory")


def write_state(path: Path, payload: Dict[str, object]) -> None:
    path = normalize_root_alias(path)
    ensure_safe_state_path(path, True)
    if os.path.lexists(path):
        existing = os.lstat(path)
        if (
            not stat.S_ISREG(existing.st_mode)
            or existing.st_uid != os.getuid()
            or existing.st_nlink != 1
        ):
            raise RuntimeError("State file must be an owned single-link regular file")
    encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    temporary = path.with_name(
        f".{path.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp"
    )
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(temporary, flags, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise RuntimeError("Temporary state file must be an owned single-link regular file")
        os.fchmod(descriptor, 0o600)
        offset = 0
        while offset < len(encoded):
            written = os.write(descriptor, encoded[offset:])
            if written <= 0:
                raise RuntimeError("Unable to complete state file write")
            offset += written
        os.fsync(descriptor)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    finally:
        os.close(descriptor)
    os.replace(temporary, path)
    os.chmod(path, 0o600, follow_symlinks=False)
    parent_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)


def read_state(path: Path) -> Dict[str, object]:
    ensure_safe_state_path(path, False)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_size > 64 * 1024
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
        ):
            raise RuntimeError("Restart state file is not a safe owned single-link file")
        if stat.S_IMODE(info.st_mode) != 0o600:
            raise RuntimeError("Restart state file permissions must be 0600")
        raw = os.read(descriptor, 64 * 1024 + 1)
    finally:
        os.close(descriptor)
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError("Restart state file has invalid content")
    return payload


def sha256_state_file(path: Path) -> str:
    path = normalize_root_alias(path)
    ensure_safe_state_path(path, False)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    digest = hashlib.sha256()
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_size > 64 * 1024
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise RuntimeError("State file is not safe for hashing")
        remaining = 64 * 1024 + 1
        while remaining > 0:
            chunk = os.read(descriptor, min(8192, remaining))
            if not chunk:
                break
            digest.update(chunk)
            remaining -= len(chunk)
        if remaining <= 0:
            raise RuntimeError("State file exceeds the hashing limit")
    finally:
        os.close(descriptor)
    return digest.hexdigest()


def detector_processes(detected: Dict[str, str]) -> List[Dict[str, object]]:
    try:
        rejected = parse_detector_rejected(detected)
        if rejected:
            raise RuntimeError(
                "DSH_PROCESS_INVENTORY_INCOMPLETE: one or more DSH candidates could not be verified"
            )
        return parse_detector_processes(detected)
    except (json.JSONDecodeError, RuntimeError) as exc:
        raise RuntimeError("DSH detector did not return a complete process inventory") from exc


def detector_pids(detected: Dict[str, str]) -> List[str]:
    processes = detector_processes(detected)
    return sorted(str(item["pid"]) for item in processes)


def target_processes(
    processes: List[Dict[str, object]], profiles: set[str]
) -> List[Dict[str, object]]:
    return [item for item in processes if str(item.get("profile")) in profiles]


def required_runtime_profiles(
    installed_profiles: set[str], previous_processes: List[Dict[str, object]]
) -> List[str]:
    observed = {
        str(item.get("profile"))
        for item in previous_processes
        if str(item.get("profile")) in installed_profiles
    }
    if observed:
        return sorted(observed)
    if len(installed_profiles) == 1:
        return sorted(installed_profiles)
    return []


def blocked_result(
    *,
    state: Dict[str, object],
    error_code: str,
    diagnosis: str,
    next_action: str,
    current_processes: List[Dict[str, object]],
    previous_pids: set[str],
    confirmed: bool,
    assisted_receipt: Dict[str, object] | None,
) -> Dict[str, object]:
    current_pids = sorted(str(item["pid"]) for item in current_processes)
    return {
        "status": "blocked",
        "error_code": error_code,
        "diagnosis": diagnosis,
        "profiles": state.get("profiles", []),
        "required_runtime_profiles": state.get("required_runtime_profiles", []),
        "installed_at": state.get("installed_at"),
        "previous_pids": sorted(previous_pids),
        "current_pids": current_pids,
        "current_processes": current_processes,
        "current_running": bool(current_processes),
        "restart_confirmed_by_user": confirmed,
        "restart_verified": False,
        "assisted_restart_performed": assisted_receipt is not None,
        "pid_change_observed": bool(
            current_pids and not (previous_pids & set(current_pids))
        ),
        "next_action": next_action,
        "automatic_restart_performed": False,
    }


def record_gate(
    detector: Path,
    state_file: Path,
    profiles: List[str],
    receipt_file: Path | None = None,
) -> Dict[str, object]:
    detected = run_detector(detector)
    now_ms = time.time_ns() // 1_000_000
    installed_profiles = set(profiles)
    all_processes = detector_processes(detected)
    previous_processes = target_processes(all_processes, installed_profiles)
    runtime_profiles = required_runtime_profiles(installed_profiles, previous_processes)
    receipt_path = None
    receipt_sha256 = None
    if receipt_file is not None:
        receipt_file = normalize_root_alias(receipt_file)
        read_state(receipt_file)
        receipt_path = str(receipt_file)
        receipt_sha256 = sha256_state_file(receipt_file)
    payload: Dict[str, object] = {
        "schema_version": 2,
        "installed_at": datetime.now(timezone.utc).isoformat(),
        "installed_at_ms": now_ms,
        "profiles": sorted(installed_profiles),
        "required_runtime_profiles": runtime_profiles,
        "previous_running": bool(previous_processes),
        "previous_processes": previous_processes,
        "previous_pids": sorted(str(item["pid"]) for item in previous_processes),
        "previous_ports": sorted(
            {str(port) for item in previous_processes for port in item.get("ports", [])}
        ),
        "detector": str(detector),
        "receipt_file": receipt_path,
        "receipt_sha256": receipt_sha256,
    }
    write_state(state_file, payload)
    assisted_available = "web" in payload["profiles"]
    return {
        "status": "restart_required",
        "error_code": "DSH_RESTART_REQUIRED",
        "profiles": payload["profiles"],
        "state_file": str(state_file),
        "dsh_running_before_install": payload["previous_running"],
        "next_action": (
            "询问用户选择：确认后由 Skill 协助重启 web，或用户自行重启；完成后新建无敏感测试会话。"
            if assisted_available
            else (
                "请用户退出并重新打开 DSH Desktop，再新建无敏感测试会话。"
                if "desktop" in payload["profiles"]
                else "请用户自行重启 headless/harness 并新建无敏感测试会话。"
            )
        ),
        "automatic_restart_performed": False,
        "assisted_restart_available": assisted_available,
    }


def verify_assisted_restart_receipt(
    state: Dict[str, object],
) -> Dict[str, object] | None:
    receipt_path = state.get("assisted_restart_receipt")
    receipt_sha256 = state.get("assisted_restart_receipt_sha256")
    if receipt_path is None and receipt_sha256 is None:
        return None
    if not isinstance(receipt_path, str) or not isinstance(receipt_sha256, str):
        raise RuntimeError("Restart state has an invalid assisted restart receipt")
    receipt_file = normalize_root_alias(Path(receipt_path))
    receipt = read_state(receipt_file)
    current_hash = sha256_state_file(receipt_file)
    if current_hash != receipt_sha256:
        raise RuntimeError("Assisted restart receipt changed after restart")
    if receipt.get("status") != "restart_performed_by_skill":
        raise RuntimeError("Assisted restart receipt has an invalid status")
    if receipt.get("confirmed_by_user") is not True:
        raise RuntimeError("Assisted restart receipt has no explicit user confirmation")
    installed_profiles = {str(value) for value in state.get("profiles", [])}
    restarted_profiles = {str(value) for value in receipt.get("profiles", [])}
    if not restarted_profiles or not restarted_profiles.issubset(installed_profiles):
        raise RuntimeError("Assisted restart receipt profiles do not match installation")
    return receipt


def check_gate(
    detector: Path,
    state_file: Path,
    user_confirmed_restart: bool = False,
) -> Dict[str, object]:
    state = read_state(state_file)
    receipt_path = state.get("receipt_file")
    receipt_sha256 = state.get("receipt_sha256")
    if receipt_path or receipt_sha256:
        if not isinstance(receipt_path, str) or not isinstance(receipt_sha256, str):
            raise RuntimeError("Restart state has an invalid installation receipt")
        receipt_file = normalize_root_alias(Path(receipt_path))
        read_state(receipt_file)
        current_hash = sha256_state_file(receipt_file)
        if current_hash != receipt_sha256:
            raise RuntimeError("DSH installation receipt changed after installation")
    assisted_receipt = verify_assisted_restart_receipt(state)
    detected = run_detector(detector)
    all_processes = detector_processes(detected)
    installed_profiles = {str(value) for value in state.get("profiles", [])}
    required_profiles = {
        str(value) for value in state.get("required_runtime_profiles", [])
    }
    current_processes = target_processes(all_processes, required_profiles)
    previous_pids = {
        str(value)
        for value in state.get("previous_pids", [])
        if str(value).isdigit()
    }
    restart_confirmed = bool(user_confirmed_restart or assisted_receipt is not None)
    if not restart_confirmed:
        current_pids = sorted(str(item["pid"]) for item in current_processes)
        return {
            "status": "restart_required",
            "error_code": "DSH_RESTART_REQUIRED",
            "profiles": sorted(installed_profiles),
            "required_runtime_profiles": sorted(required_profiles),
            "installed_at": state.get("installed_at"),
            "previous_pids": sorted(previous_pids),
            "current_pids": current_pids,
            "current_processes": current_processes,
            "current_running": bool(current_processes),
            "restart_confirmed_by_user": False,
            "restart_verified": False,
            "assisted_restart_performed": False,
            "assisted_restart_profiles": [],
            "pid_change_observed": bool(
                current_pids and not (previous_pids & set(current_pids))
            ),
            "next_action": "询问用户选择：确认后由 Skill 协助重启，或用户自行重启。",
            "automatic_restart_performed": False,
        }
    if not required_profiles:
        return blocked_result(
            state=state,
            error_code="DSH_TARGET_PROFILE_AMBIGUOUS",
            diagnosis="无法从安装记录确定唯一需要验证的运行中 DSH Profile。",
            next_action="指定并启动一个目标 Profile 后重新安装或重新记录重启门禁。",
            current_processes=current_processes,
            previous_pids=previous_pids,
            confirmed=True,
            assisted_receipt=assisted_receipt,
        )
    installed_at_ms = state.get("installed_at_ms")
    if not isinstance(installed_at_ms, int) or installed_at_ms <= 0:
        return blocked_result(
            state=state,
            error_code="DSH_RESTART_STATE_INCOMPLETE",
            diagnosis="重启状态缺少可信的插件安装时间。",
            next_action="重新执行插件安装以生成新版重启状态。",
            current_processes=current_processes,
            previous_pids=previous_pids,
            confirmed=True,
            assisted_receipt=assisted_receipt,
        )
    verified: List[Dict[str, object]] = []
    for profile in sorted(required_profiles):
        matching = [item for item in current_processes if item.get("profile") == profile]
        if not matching:
            return blocked_result(
                state=state,
                error_code="DSH_TARGET_PROCESS_NOT_FOUND",
                diagnosis=f"未找到目标 DSH Profile 的运行进程：{profile}。",
                next_action=f"启动 {profile} Profile 后重新检查；不得进入 Trace 测试。",
                current_processes=current_processes,
                previous_pids=previous_pids,
                confirmed=True,
                assisted_receipt=assisted_receipt,
            )
        if len(matching) > 1:
            return blocked_result(
                state=state,
                error_code="DSH_PROCESS_AMBIGUOUS",
                diagnosis=f"检测到多个 {profile} Profile 进程，无法安全选择目标。",
                next_action="停止重复的目标 Profile，仅保留一个新进程后重新检查。",
                current_processes=current_processes,
                previous_pids=previous_pids,
                confirmed=True,
                assisted_receipt=assisted_receipt,
            )
        process = matching[0]
        pid = str(process["pid"])
        if pid in previous_pids:
            return blocked_result(
                state=state,
                error_code="DSH_RESTART_NOT_OBSERVED",
                diagnosis=f"{profile} Profile 仍是安装前的进程 PID={pid}。",
                next_action="真正重启目标 Profile，确认产生新 PID 后重新检查。",
                current_processes=current_processes,
                previous_pids=previous_pids,
                confirmed=True,
                assisted_receipt=assisted_receipt,
            )
        started_at_ms = process.get("started_at_ms")
        if not isinstance(started_at_ms, int) or started_at_ms <= installed_at_ms:
            return blocked_result(
                state=state,
                error_code="DSH_PROCESS_PREDATES_INSTALL",
                diagnosis=f"{profile} Profile 的启动时间不晚于插件安装时间。",
                next_action="在插件安装完成后重新启动目标 Profile。",
                current_processes=current_processes,
                previous_pids=previous_pids,
                confirmed=True,
                assisted_receipt=assisted_receipt,
            )
        credential_state = process.get("credential_state")
        if credential_state != "complete":
            error_code = {
                "missing": "DSH_RUNTIME_CREDENTIAL_MISSING",
                "incomplete": "DSH_RUNTIME_CREDENTIAL_INCOMPLETE",
                "uninspectable": "DSH_RUNTIME_ENV_UNINSPECTABLE",
            }.get(str(credential_state), "DSH_RUNTIME_CREDENTIAL_INVALID")
            return blocked_result(
                state=state,
                error_code=error_code,
                diagnosis=(
                    f"{profile} Profile 新进程未继承 CLS_API_KEY 或一组可验证的完整 CLS 凭证；"
                    f"当前状态为 {credential_state or 'unknown'}。"
                ),
                next_action="从具备 CLS_API_KEY，或完整 CLS_* / TENCENTCLOUD_* 凭证对的启动环境重新启动；不得进入 Trace 测试。",
                current_processes=current_processes,
                previous_pids=previous_pids,
                confirmed=True,
                assisted_receipt=assisted_receipt,
            )
        verified.append(process)
    status = (
        "restart_performed_by_skill"
        if assisted_receipt is not None
        else "restart_confirmed_by_user"
    )
    current_pids = sorted(str(item["pid"]) for item in verified)
    return {
        "status": status,
        "error_code": None,
        "profiles": sorted(installed_profiles),
        "required_runtime_profiles": sorted(required_profiles),
        "installed_at": state.get("installed_at"),
        "previous_pids": sorted(previous_pids),
        "current_pids": current_pids,
        "current_processes": verified,
        "current_running": True,
        "restart_confirmed_by_user": True,
        "restart_verified": True,
        "runtime_credentials_verified": True,
        "assisted_restart_performed": assisted_receipt is not None,
        "assisted_restart_profiles": (
            assisted_receipt.get("profiles", []) if assisted_receipt is not None else []
        ),
        "pid_change_observed": True,
        "next_action": "重启和运行时凭证均已验证；取得元数据上传授权后才能创建无敏感测试会话并回查 Trace。",
        "automatic_restart_performed": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Record or check the DSH restart gate")
    parser.add_argument("--mode", choices=("record", "check"), required=True)
    parser.add_argument("--state-file", required=True)
    parser.add_argument(
        "--user-confirmed-restart",
        action="store_true",
        help="Use only after the user explicitly confirms restarting the target profile",
    )
    parser.add_argument(
        "--receipt-file",
        help="Installation receipt generated by install_dsh_plugin.py (record mode)",
    )
    parser.add_argument(
        "--detector",
        default=str(Path(__file__).with_name("detect-dsh.sh")),
    )
    parser.add_argument(
        "--profile",
        action="append",
        choices=("web", "headless", "harness", "desktop"),
    )
    args = parser.parse_args()
    detector = Path(args.detector).expanduser().absolute()
    state_file = Path(args.state_file).expanduser().absolute()
    try:
        if args.mode == "record":
            if not args.profile:
                raise ValueError("record mode requires at least one --profile")
            result = record_gate(
                detector,
                state_file,
                args.profile,
                Path(args.receipt_file).expanduser().absolute()
                if args.receipt_file
                else None,
            )
        else:
            result = check_gate(
                detector,
                state_file,
                user_confirmed_restart=args.user_confirmed_restart,
            )
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        result = {
            "status": "failed",
            "error_code": "DSH_RESTART_GATE_FAILED",
            "diagnosis": str(exc),
            "next_action": "检查 detector 和 state file 后重试；不得绕过用户确认执行协助重启。",
            "automatic_restart_performed": False,
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        raise SystemExit(6)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["status"] == "restart_required":
        raise SystemExit(2)
    if result["status"] not in SUCCESS_STATUSES:
        raise SystemExit(6)


if __name__ == "__main__":
    main()
