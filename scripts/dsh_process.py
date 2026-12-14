#!/usr/bin/env python3
"""Inspect running DSH processes without exposing environment-variable values."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Sequence

PROFILES = ("web", "headless", "harness", "desktop")
CREDENTIAL_PAIRS = (
    ("CLS_SECRET_ID", "CLS_SECRET_KEY", "CLS_SECRET_ID/CLS_SECRET_KEY"),
    (
        "TENCENTCLOUD_SECRET_ID",
        "TENCENTCLOUD_SECRET_KEY",
        "TENCENTCLOUD_SECRET_ID/TENCENTCLOUD_SECRET_KEY",
    ),
)
API_KEY_CREDENTIAL = "CLS_API_KEY"
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def credential_state_from_environment(
    environment: Mapping[str, str],
) -> tuple[str, str | None, List[str]]:
    visible = sorted(
        key
        for key in [k for pair in CREDENTIAL_PAIRS for k in pair[:2]] + [API_KEY_CREDENTIAL]
        if environment.get(key)
    )
    if environment.get(API_KEY_CREDENTIAL):
        return "complete", API_KEY_CREDENTIAL, visible
    states = []
    for secret_id, secret_key, source in CREDENTIAL_PAIRS:
        first = bool(environment.get(secret_id))
        second = bool(environment.get(secret_key))
        if first and second:
            return "complete", source, visible
        states.append(first or second)
    return ("incomplete" if any(states) else "missing"), None, visible


def selected_environment(items: Iterable[bytes]) -> Dict[str, str]:
    allowed = {
        key for pair in CREDENTIAL_PAIRS for key in pair[:2]
    } | {"DSH_HOME", API_KEY_CREDENTIAL}
    result: Dict[str, str] = {}
    for item in items:
        key, separator, value = item.partition(b"=")
        if not separator:
            continue
        decoded_key = key.decode("utf-8", errors="strict")
        if decoded_key in allowed and value:
            result[decoded_key] = value.decode("utf-8", errors="strict")
    return result


def linux_process_payload(pid: int) -> tuple[List[str], Dict[str, str]] | None:
    cmdline = Path("/proc") / str(pid) / "cmdline"
    environ = Path("/proc") / str(pid) / "environ"
    if not cmdline.is_file() or not environ.is_file():
        return None
    try:
        argv = [
            item.decode("utf-8", errors="strict")
            for item in cmdline.read_bytes().split(b"\0")
            if item
        ]
        environment = selected_environment(environ.read_bytes().split(b"\0"))
    except (OSError, UnicodeDecodeError):
        return None
    return argv, environment


def macos_process_payload(pid: int) -> tuple[List[str], Dict[str, str]] | None:
    if sys.platform != "darwin":
        return None
    libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2, pid
    size = ctypes.c_size_t(0)
    if libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0 or size.value <= 4:
        return None
    buffer = ctypes.create_string_buffer(size.value)
    if libc.sysctl(mib, 3, buffer, ctypes.byref(size), None, 0) != 0:
        return None
    raw = buffer.raw[: size.value]
    argc = struct.unpack_from("=i", raw, 0)[0]
    if argc <= 0 or argc > 4096:
        return None
    cursor = 4
    executable_end = raw.find(b"\0", cursor)
    if executable_end < 0:
        return None
    cursor = executable_end
    while cursor < len(raw) and raw[cursor] == 0:
        cursor += 1
    argv: List[str] = []
    try:
        while len(argv) < argc and cursor < len(raw):
            end = raw.find(b"\0", cursor)
            if end < 0:
                return None
            argv.append(raw[cursor:end].decode("utf-8", errors="strict"))
            cursor = end + 1
        while cursor < len(raw) and raw[cursor] == 0:
            cursor += 1
        environment = selected_environment(raw[cursor:].split(b"\0"))
    except UnicodeDecodeError:
        return None
    return argv, environment


def process_payload(pid: int) -> tuple[List[str], Dict[str, str]]:
    payload = linux_process_payload(pid) or macos_process_payload(pid)
    if payload is None:
        raise RuntimeError("DSH process argv/environment is uninspectable")
    return payload


def process_environment(
    environment: Mapping[str, str],
) -> tuple[str, str | None, List[str]]:
    return credential_state_from_environment(environment)


def parse_profile(argv: Sequence[str]) -> str | None:
    if len(argv) < 3:
        return None
    arguments = list(argv[2:])
    if arguments[0] in PROFILES:
        profile = arguments[0]
        trailing = arguments[1:]
        return profile if "--profile" not in trailing else None
    if arguments[0] != "--profile" or len(arguments) < 2:
        return None
    profile = arguments[1]
    if profile not in PROFILES:
        return None
    return profile if "--profile" not in arguments[2:] else None


def resolve_dsh_entry(value: str) -> str | None:
    path = Path(value).expanduser()
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        return None
    normalized = str(resolved)
    if normalized.endswith("/@deepseek-ai/dsh/lib/bin.js"):
        return normalized
    return None


def process_executable(pid: int) -> Path | None:
    candidates = ("/usr/sbin/lsof", "/usr/bin/lsof")
    lsof = next((value for value in candidates if Path(value).is_file()), None)
    if not lsof:
        return None
    completed = subprocess.run(
        [lsof, "-a", "-p", str(pid), "-d", "txt", "-Fn"],
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
        env={"PATH": SYSTEM_PATH},
    )
    for line in completed.stdout.splitlines():
        if not line.startswith("n"):
            continue
        path = Path(line[1:]).expanduser()
        if path.name.startswith("node") and path.is_file() and os.access(path, os.X_OK):
            return path.resolve()
    return None


def resolve_node_executable(value: str, pid: int) -> Path | None:
    path = Path(value).expanduser()
    if path.is_absolute() and path.is_file() and os.access(path, os.X_OK):
        return path.resolve()
    return process_executable(pid)


def parse_start_time(value: str) -> int | None:
    normalized = " ".join(value.split())
    try:
        parsed = datetime.strptime(normalized, "%a %b %d %H:%M:%S %Y")
    except ValueError:
        return None
    return int(parsed.timestamp() * 1000)


def run_ps(pid: int, field: str) -> str:
    completed = subprocess.run(
        ["/bin/ps", "-ww", "-p", str(pid), "-o", f"{field}="],
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
        env={"PATH": SYSTEM_PATH},
    )
    if completed.returncode != 0 or not completed.stdout.strip():
        raise RuntimeError(f"Unable to inspect DSH process {pid}")
    return completed.stdout.strip()


def ports_of_pid(pid: int) -> List[int]:
    candidates = ("/usr/sbin/lsof", "/usr/bin/lsof")
    lsof = next((value for value in candidates if Path(value).is_file()), None)
    if not lsof:
        return []
    completed = subprocess.run(
        [lsof, "-nP", "-iTCP", "-sTCP:LISTEN", "-a", "-p", str(pid), "-Fn"],
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
        env={"PATH": SYSTEM_PATH},
    )
    ports = set()
    for line in completed.stdout.splitlines():
        if not line.startswith("n"):
            continue
        local_address = line[1:].split("->", 1)[0]
        match = re.search(r":(\d+)$", local_address)
        if match:
            ports.add(int(match.group(1)))
    return sorted(ports)


def inspect_process(pid: int) -> Dict[str, object]:
    if pid <= 1:
        raise RuntimeError("Invalid DSH process ID")
    uid = run_ps(pid, "uid")
    if not uid.isdigit() or int(uid) != os.getuid():
        raise RuntimeError("DSH process is not owned by the current user")
    argv, environment = process_payload(pid)
    if len(argv) < 3:
        raise RuntimeError("DSH process command is incomplete")
    node_bin = resolve_node_executable(argv[0], pid)
    if node_bin is None:
        raise RuntimeError("DSH process Node executable is unavailable")
    dsh_bin = resolve_dsh_entry(argv[1])
    if not dsh_bin:
        raise RuntimeError("Process does not use a recognized DSH entry")
    profile = parse_profile(argv)
    if not profile:
        raise RuntimeError("DSH process profile is ambiguous")
    started_at = " ".join(run_ps(pid, "lstart").split())
    started_at_ms = parse_start_time(started_at)
    if started_at_ms is None:
        raise RuntimeError("Unable to parse DSH process start time")
    credential_state, credential_source, visible_keys = process_environment(environment)
    dsh_home = environment.get("DSH_HOME") or str(Path.home() / ".dsh")
    canonical_identity = [str(node_bin.resolve()), dsh_bin, profile, dsh_home]
    return {
        "pid": pid,
        "profile": profile,
        "node_bin": str(node_bin.resolve()),
        "dsh_bin": dsh_bin,
        "dsh_home": dsh_home,
        "started_at": started_at,
        "started_at_ms": started_at_ms,
        "ports": ports_of_pid(pid),
        "credential_state": credential_state,
        "credential_source": credential_source,
        "credential_keys": visible_keys,
        "command_sha256": hashlib.sha256(
            json.dumps(canonical_identity, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
    }


def inspect_processes(pids: Iterable[int]) -> tuple[List[Dict[str, object]], List[Dict[str, object]]]:
    processes: List[Dict[str, object]] = []
    rejected: List[Dict[str, object]] = []
    for pid in sorted(set(pids)):
        try:
            processes.append(inspect_process(pid))
        except RuntimeError as exc:
            rejected.append({"pid": pid, "reason": str(exc)})
    return processes, rejected


def parse_detector_rejected(detected: Mapping[str, str]) -> List[Dict[str, object]]:
    raw = detected.get("DSH_REJECTED_PROCESSES_JSON", "[]")
    payload = json.loads(raw)
    if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
        raise RuntimeError("DSH detector rejected-process inventory is invalid")
    return [dict(item) for item in payload]


def parse_detector_processes(detected: Mapping[str, str]) -> List[Dict[str, object]]:
    raw = detected.get("DSH_PROCESSES_JSON", "")
    if not raw:
        return []
    payload = json.loads(raw)
    if not isinstance(payload, list):
        raise RuntimeError("DSH detector process inventory is invalid")
    result: List[Dict[str, object]] = []
    for item in payload:
        if not isinstance(item, dict):
            raise RuntimeError("DSH detector process record is invalid")
        pid = item.get("pid")
        profile = item.get("profile")
        if not isinstance(pid, int) or pid <= 1 or profile not in PROFILES:
            raise RuntimeError("DSH detector process identity is invalid")
        result.append(dict(item))
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect running DSH processes safely")
    parser.add_argument("--pid", action="append", type=int, default=[])
    parser.add_argument("--detector-lines", action="store_true")
    args = parser.parse_args()
    processes, rejected = inspect_processes(args.pid)
    if args.detector_lines:
        pids = " ".join(str(item["pid"]) for item in processes)
        ports = " ".join(
            str(port) for item in processes for port in item.get("ports", [])
        )
        print(f"DSH_RUNNING={'yes' if processes else 'no'}")
        if processes:
            print(f"DSH_RUN_PID={processes[0]['pid']}")
            print(f"DSH_RUN_PIDS={pids}")
            if ports:
                print(f"DSH_RUN_PORTS={ports}")
            print(f"DSH_RUNTIME_NODE_BIN={processes[0]['node_bin']}")
            print(f"DSH_RUNTIME_DSH_BIN={processes[0]['dsh_bin']}")
        print(f"DSH_PROCESS_COUNT={len(processes)}")
        print("DSH_PROCESSES_JSON=" + json.dumps(processes, separators=(",", ":")))
        print("DSH_REJECTED_PROCESSES_JSON=" + json.dumps(rejected, separators=(",", ":")))
        return
    print(json.dumps({"processes": processes, "rejected": rejected}, indent=2))


if __name__ == "__main__":
    main()
