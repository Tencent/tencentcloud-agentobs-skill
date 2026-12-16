#!/usr/bin/env python3
"""Plan and apply CloudWeGo Eino (Go) observability integration without persisting secrets.

The Skill adds the Tencent Cloud AgentObs Eino SDK at a pinned version, writes a
managed bootstrap file into the target ``main`` package that registers the SDK
callback handler globally, and inserts ``defer agentobsShutdown()`` into
``func main()`` so spans are flushed before exit. Secrets are never written to
source or go.mod: the bootstrap reads TENCENTCLOUD_SECRET_ID/KEY from the
process environment, falling back to the Skill credential file at run time.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from credential_compat import (  # noqa: E402
    CredentialConfigurationError,
    credential_file_path,
    resolve_api_key,
    resolve_credential_pair,
    scrubbed_environment,
)

INTEGRATION = "eino-go"
SDK_MODULE = "github.com/TencentCloud/tencentcloud-agentobs-sdk-eino-go"
# Exact version installed by the Skill (the module has no tags yet). Update
# together with references/eino-go-sdk.md after validating a newer release.
SDK_VERSION = "v0.1.1"
EINO_MODULE = "github.com/cloudwego/eino"
EINO_MIN_PATCH = (0, 9, 14)
MIN_GO = (1, 23)
BOOTSTRAP_NAME = "agentobs_setup.go"
SHUTDOWN_CALL = "defer agentobsShutdown() // managed by cls-agent-obs"
MANAGED_BEGIN = "// BEGIN Tencent Cloud Agent Observability (managed by cls-agent-obs)"
MANAGED_END = "// END Tencent Cloud Agent Observability (managed by cls-agent-obs)"
IGNORED_DIRS = {".git", "vendor", "testdata", "node_modules", ".idea", "bin", "dist"}
TOPIC_PATTERN = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
HOST_PATTERN = re.compile(r"^[a-z]{2}-[a-z0-9-]+\.cls\.(?:tencentcs|tencentyun)\.com$")
SERVICE_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def emit(payload: dict[str, Any], exit_code: int = 0) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if exit_code:
        raise SystemExit(exit_code)


def read_text(path: Path, limit: int = 1_000_000) -> str:
    try:
        return path.read_text(encoding="utf-8")[:limit]
    except (OSError, UnicodeError):
        return ""


def read_source(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"无法按 UTF-8 安全读取文件：{path}") from exc


# ---------------------------------------------------------------------------
# Project inspection (read-only)
# ---------------------------------------------------------------------------


def find_go_mod(root: Path) -> Path:
    candidate = root / "go.mod"
    if candidate.is_file():
        return candidate
    raise ValueError("项目根目录没有 go.mod；请把 --project-dir 指向 Go 模块根目录")


def parse_version(text: str) -> tuple[int, ...] | None:
    match = re.match(r"v?(\d+)\.(\d+)(?:\.(\d+))?", text.strip())
    if not match:
        return None
    return tuple(int(part) for part in match.groups(default="0"))


def parse_go_mod(go_mod: Path) -> dict[str, Any]:
    text = read_source(go_mod)
    module = re.search(r"(?m)^module\s+(\S+)", text)
    go_directive = re.search(r"(?m)^go\s+(\S+)", text)
    eino = re.search(rf"(?m)^\s*(?:require\s+)?{re.escape(EINO_MODULE)}\s+(v\S+)", text)
    sdk = re.search(rf"(?m)^\s*(?:require\s+)?{re.escape(SDK_MODULE)}\s+(v\S+)", text)
    replaced = bool(re.search(rf"(?m)^\s*(?:replace\s+)?{re.escape(EINO_MODULE)}(?:\s+v\S+)?\s+=>", text))
    return {
        "module": module.group(1) if module else None,
        "go_directive": go_directive.group(1) if go_directive else None,
        "eino_version": eino.group(1) if eino else None,
        "eino_replaced": replaced,
        "sdk_version": sdk.group(1) if sdk else None,
    }


def eino_compatibility(version: str | None) -> dict[str, Any]:
    parsed = parse_version(version or "")
    if not parsed:
        return {"compatible": False, "reason": "go.mod 中未找到 github.com/cloudwego/eino 依赖"}
    if parsed[:2] != (0, 9):
        return {"compatible": False, "reason": f"Eino SDK 支持 v0.9.x，当前为 {version}"}
    upgrade = parsed < EINO_MIN_PATCH
    return {
        "compatible": True,
        "will_upgrade_to": "v%d.%d.%d" % EINO_MIN_PATCH if upgrade else None,
        "reason": None,
    }


def go_toolchain() -> dict[str, Any]:
    go = shutil.which("go")
    if not go:
        return {"available": False, "path": None, "version": None, "compatible": False}
    try:
        completed = subprocess.run(
            [go, "env", "GOVERSION"], check=False, capture_output=True, text=True, timeout=20,
            env=scrubbed_environment(),
        )
    except (OSError, subprocess.SubprocessError):
        return {"available": False, "path": go, "version": None, "compatible": False}
    version = completed.stdout.strip().removeprefix("go")
    parsed = parse_version(version)
    return {
        "available": completed.returncode == 0,
        "path": go,
        "version": version or None,
        "compatible": bool(parsed and parsed[:2] >= MIN_GO),
    }


def go_sources(root: Path) -> list[Path]:
    sources: list[Path] = []
    for path in root.rglob("*.go"):
        try:
            relative = path.relative_to(root)
        except ValueError:
            continue
        if any(part in IGNORED_DIRS or part.startswith(".") for part in relative.parts[:-1]):
            continue
        if path.name.endswith("_test.go"):
            continue
        sources.append(path)
    return sorted(sources)


def main_entries(root: Path) -> list[Path]:
    entries = []
    for path in go_sources(root):
        text = read_text(path, 400_000)
        if re.search(r"(?m)^package\s+main\b", text) and re.search(r"(?m)^func\s+main\s*\(\s*\)\s*\{", text):
            entries.append(path)
    return entries


def framework_evidence(root: Path) -> list[str]:
    evidence = []
    for path in go_sources(root)[:400]:
        text = read_text(path, 200_000)
        for marker, label in (
            ("github.com/cloudwego/eino/adk", "ADK"),
            ("github.com/cloudwego/eino/compose", "Graph/Chain/Workflow"),
            ("github.com/cloudwego/eino/flow/agent", "flow/agent"),
            ("github.com/cloudwego/eino/components/model", "ChatModel"),
        ):
            if marker in text and label not in evidence:
                evidence.append(label)
    return evidence


def existing_state(root: Path) -> dict[str, Any]:
    managed: list[str] = []
    manual: list[str] = []
    for path in go_sources(root):
        text = read_text(path, 400_000)
        if SDK_MODULE not in text and "AppendGlobalHandlers" not in text:
            continue
        relative = str(path.relative_to(root))
        if MANAGED_BEGIN in text:
            managed.append(relative)
        elif SDK_MODULE in text:
            manual.append(relative)
    if manual:
        return {"status": "manual_existing", "managed_files": managed, "manual_files": manual}
    if managed:
        return {"status": "managed", "managed_files": managed, "manual_files": []}
    return {"status": "absent", "managed_files": [], "manual_files": []}


def resolve_entry(root: Path, explicit: str | None) -> Path:
    if explicit:
        entry = (root / explicit).resolve() if not Path(explicit).is_absolute() else Path(explicit).resolve()
        try:
            entry.relative_to(root)
        except ValueError as exc:
            raise ValueError("--entry-file 必须位于项目目录内") from exc
        if entry not in main_entries(root):
            raise ValueError(f"--entry-file 不是包含 func main() 的 package main 文件：{entry}")
        return entry
    entries = main_entries(root)
    if not entries:
        raise ValueError("没有找到包含 func main() 的 package main 文件；请用 --entry-file 指定启动文件")
    if len(entries) > 1:
        names = ", ".join(str(path.relative_to(root)) for path in entries[:8])
        raise ValueError(f"找到多个 main 入口（{names}）；请用 --entry-file 指定要接入的那个")
    return entries[0]


# ---------------------------------------------------------------------------
# Code generation
# ---------------------------------------------------------------------------


def go_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def bootstrap_text(
    endpoint_host: str,
    topic_id: str,
    service_name: str,
    capture_content: bool,
    auth: str = "secret",
) -> str:
    credentials = go_string(str(credential_file_path()))
    disable = "false" if capture_content else "true"
    if auth == "api-key":
        credential_vars = "apiKey, _, _"
        credential_fields = "\t\tAPIKey:                apiKey,"
    else:
        credential_vars = "_, secretID, secretKey"
        credential_fields = "\t\tSecretID:              secretID,\n\t\tSecretKey:             secretKey,"
    return f'''// Code generated by tencentcloud-agentobs-skill. DO NOT EDIT.
{MANAGED_BEGIN}

package main

import (
\t"bufio"
\t"context"
\t"log"
\t"os"
\t"runtime"
\t"strings"
\t"time"

\tagentobs "{SDK_MODULE}"
\t"github.com/cloudwego/eino/callbacks"
)

// agentobsCredentialFile is the Tencent Cloud Agent Observability Skill
// credential file. It is read only when TENCENTCLOUD_SECRET_ID/KEY are unset.
const agentobsCredentialFile = {credentials}

var agentobsHandler *agentobs.Handler

func init() {{
\t{credential_vars} := agentobsCredentials()
\thandler, err := agentobs.NewHandler(context.Background(), &agentobs.Config{{
\t\tEndpoint:              {go_string("https://" + endpoint_host)},
\t\tTopicID:               {go_string(topic_id)},
\t\tServiceName:           {go_string(service_name)},
\t\t{credential_fields}
\t\tDisableContentCapture: {disable},
\t}})
\tif err != nil {{
\t\tlog.Printf("agentobs: tracing disabled: %v", err)
\t\treturn
\t}}
\tagentobsHandler = handler
\tcallbacks.AppendGlobalHandlers(handler)
}}

// agentobsShutdown flushes pending spans. main() defers it; os.Exit and
// log.Fatal skip deferred calls, so call it explicitly before those.
func agentobsShutdown() {{
\tif agentobsHandler == nil {{
\t\treturn
\t}}
\tctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
\tdefer cancel()
\tif err := agentobsHandler.Shutdown(ctx); err != nil {{
\t\tlog.Printf("agentobs: shutdown: %v", err)
\t}}
}}

// agentobsCredentials returns empty values when the process environment
// already provides CLS_API_KEY or TENCENTCLOUD_SECRET_ID/KEY (the SDK reads
// them itself).
func agentobsCredentials() (string, string, string) {{
\tif os.Getenv("CLS_API_KEY") != "" {{
\t\treturn os.Getenv("CLS_API_KEY"), "", ""
\t}}
\tif os.Getenv("TENCENTCLOUD_SECRET_ID") != "" && os.Getenv("TENCENTCLOUD_SECRET_KEY") != "" {{
\t\treturn "", "", ""
\t}}
\tinfo, err := os.Stat(agentobsCredentialFile)
\tif err != nil || !info.Mode().IsRegular() {{
\t\treturn "", "", ""
\t}}
\tif runtime.GOOS != "windows" && info.Mode().Perm()&0o077 != 0 {{
\t\tlog.Printf("agentobs: credential file permissions are too open; expected 0600")
\t\treturn "", "", ""
\t}}
\tfile, err := os.Open(agentobsCredentialFile)
\tif err != nil {{
\t\treturn "", "", ""
\t}}
\tdefer file.Close()
\tvalues := map[string]string{{}}
\tscanner := bufio.NewScanner(file)
\tfor scanner.Scan() {{
\t\tline := strings.TrimSpace(scanner.Text())
\t\tif line == "" || strings.HasPrefix(line, "#") {{
\t\t\tcontinue
\t\t}}
\t\tline = strings.TrimPrefix(line, "export ")
\t\tkey, value, ok := strings.Cut(line, "=")
\t\tif !ok {{
\t\t\tcontinue
\t\t}}
\t\tvalues[strings.TrimSpace(key)] = strings.Trim(strings.TrimSpace(value), "\\"'")
\t}}
\tpick := func(primary, fallback string) string {{
\t\tif value := values[primary]; value != "" {{
\t\t\treturn value
\t\t}}
\t\treturn values[fallback]
\t}}
\treturn pick("CLS_API_KEY", "CLS_API_KEY"), pick("TENCENTCLOUD_SECRET_ID", "CLS_SECRET_ID"), pick("TENCENTCLOUD_SECRET_KEY", "CLS_SECRET_KEY")
}}

{MANAGED_END}
'''


def entry_with_shutdown(text: str) -> tuple[str, bool]:
    if SHUTDOWN_CALL in text or re.search(r"(?m)^\s*defer\s+agentobsShutdown\(\)", text):
        return text, False
    match = re.search(r"(?m)^func\s+main\s*\(\s*\)\s*\{[ \t]*\n", text)
    if not match:
        raise ValueError("无法定位 func main() { 的起始行；请手动在 main 开头加入 defer agentobsShutdown()")
    return text[: match.end()] + f"\t{SHUTDOWN_CALL}\n" + text[match.end():], True


def exits_without_defer(text: str) -> list[str]:
    hits = []
    for marker in ("os.Exit(", "log.Fatal", "log.Panic"):
        if marker in text:
            hits.append(marker.rstrip("("))
    return hits


# ---------------------------------------------------------------------------
# Plan / apply
# ---------------------------------------------------------------------------


def validate_target(endpoint: str, topic_id: str, service_name: str) -> str:
    host = endpoint.strip().lower().removeprefix("https://").removeprefix("http://").split("/", 1)[0]
    if not HOST_PATTERN.fullmatch(host):
        raise ValueError("--endpoint 必须是 CLS 公网或内网域名，例如 ap-guangzhou.cls.tencentcs.com")
    if not TOPIC_PATTERN.fullmatch(topic_id.strip()):
        raise ValueError("--topic-id 必须是 Trace 日志主题 ID（UUID），不能填 AgentObs 应用 ID")
    if not SERVICE_PATTERN.fullmatch(service_name.strip()):
        raise ValueError("--service-name 只能包含字母、数字、点、下划线和连字符")
    return host


def inspect(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.project_dir).expanduser().resolve()
    if not root.is_dir():
        raise ValueError("项目目录不存在")
    go_mod = find_go_mod(root)
    module = parse_go_mod(go_mod)
    return {
        "status": "inspected",
        "read_only": True,
        "integration": INTEGRATION,
        "project_dir": str(root),
        "go_mod": str(go_mod),
        "module": module,
        "eino": eino_compatibility(module["eino_version"]),
        "go": go_toolchain(),
        "framework_evidence": framework_evidence(root),
        "entry_candidates": [str(path.relative_to(root)) for path in main_entries(root)],
        "existing_integration": existing_state(root),
        "credential_file": str(credential_file_path()),
        "writes_performed": [],
    }


def make_plan(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.project_dir).expanduser().resolve()
    go_mod = find_go_mod(root)
    module = parse_go_mod(go_mod)
    eino = eino_compatibility(module["eino_version"])
    go = go_toolchain()
    state = existing_state(root)
    blockers: list[str] = []
    if not go["available"]:
        blockers.append("未找到 go 命令；请安装 Go 1.23+")
    elif not go["compatible"]:
        blockers.append(f"Eino SDK 需要 Go 1.23+，当前为 {go['version']}")
    if not eino["compatible"]:
        blockers.append(str(eino["reason"]))
    if module["eino_replaced"]:
        blockers.append("go.mod 对 cloudwego/eino 使用了 replace；请人工确认兼容性后再接入")
    entry = None
    try:
        entry = resolve_entry(root, getattr(args, "entry_file", None))
    except ValueError as exc:
        blockers.append(str(exc))
    capture = not getattr(args, "disable_content_capture", False)
    base = {
        "integration": INTEGRATION,
        "project_dir": str(root),
        "go_mod": str(go_mod),
        "module": module,
        "go": go,
        "eino": eino,
        "sdk": f"{SDK_MODULE}@{SDK_VERSION}",
        "existing_integration": state,
        "credential_file": str(credential_file_path()),
        "content_capture": "on（消息、工具参数/结果、检索文档；单值上限 256 KiB）" if capture else "off（仅保留 Token、耗时和 ID）",
        "writes_performed": [],
    }
    if blockers:
        return {**base, "status": "blocked", "blockers": blockers, "planned_actions": [],
                "next_action": "先解决 blockers 后重新生成计划。"}
    assert entry is not None
    bootstrap = entry.parent / BOOTSTRAP_NAME
    entry_text = read_source(entry)
    if state["status"] == "manual_existing":
        return {**base, "status": "manual_merge_required", "entry_file": str(entry),
                "planned_actions": [],
                "next_action": "项目已手工引入 AgentObs Eino SDK；不自动重复注册，请确认是否改由 Skill 托管。"}
    if bootstrap.exists() and MANAGED_BEGIN not in read_text(bootstrap):
        return {**base, "status": "manual_merge_required", "entry_file": str(entry),
                "planned_actions": [], "next_action": f"{bootstrap} 已存在且不归 Skill 管理。"}
    _, needs_defer = entry_with_shutdown(entry_text)
    actions = []
    if module["sdk_version"] != SDK_VERSION:
        actions.append(f"go get {SDK_MODULE}@{SDK_VERSION}（写入 go.mod / go.sum）")
    if eino.get("will_upgrade_to"):
        actions.append(f"Go 最小版本选择会把 {EINO_MODULE} 从 {module['eino_version']} 提升到 {eino['will_upgrade_to']}")
    actions.append(f"创建/更新 {bootstrap.relative_to(root)}：init() 中 NewHandler + callbacks.AppendGlobalHandlers（只写非密钥参数）")
    if needs_defer:
        actions.append(f"在 {entry.relative_to(root)} 的 func main() 首行加入 defer agentobsShutdown()")
    package_dir = "." if entry.parent == root else "./" + entry.parent.relative_to(root).as_posix()
    actions.append(f"运行 go build {package_dir} 校验；失败则自动回滚")
    warnings = []
    exits = exits_without_defer(entry_text)
    if exits:
        warnings.append(f"main 文件中有 {', '.join(sorted(set(exits)))}：这些路径不会执行 defer，退出前请显式调用 agentobsShutdown()")
    return {
        **base,
        "status": "confirmation_required",
        "entry_file": str(entry),
        "bootstrap_file": str(bootstrap),
        "registration": "global (callbacks.AppendGlobalHandlers)",
        "planned_actions": actions,
        "warnings": warnings,
        "next_action": "与 CLS 资源计划合并展示；用户回复“确认接入”后执行 apply --yes。",
    }


def backup(path: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = path.with_name(path.name + f".agentobs.{stamp}.bak")
    shutil.copy2(path, target)
    return target


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode if path.exists() else None
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        handle.write(content)
        temporary = Path(handle.name)
    if mode is not None:
        os.chmod(temporary, mode)
    else:
        os.chmod(temporary, 0o644)
    temporary.replace(path)


def run_go(args: list[str], cwd: Path, timeout: int = 600) -> dict[str, Any]:
    env = scrubbed_environment()
    env.setdefault("GOFLAGS", "-mod=mod")
    try:
        completed = subprocess.run(args, cwd=cwd, check=False, capture_output=True, text=True,
                                   timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return {"returncode": 124, "command": args, "stderr_tail": "timeout"}
    return {"returncode": completed.returncode, "command": args,
            "stderr_tail": completed.stderr[-2000:]}


def apply(args: argparse.Namespace) -> dict[str, Any]:
    plan = make_plan(args)
    if not args.yes:
        emit(plan, 2)
    if plan["status"] != "confirmation_required":
        emit(plan, 3)
    host = validate_target(args.endpoint, args.topic_id, args.service_name)
    if getattr(args, "auth", "secret") == "api-key":
        resolve_api_key()
    else:
        resolve_credential_pair(INTEGRATION)
    root = Path(plan["project_dir"])
    go_mod = Path(plan["go_mod"])
    go_sum = root / "go.sum"
    entry = Path(plan["entry_file"])
    bootstrap = Path(plan["bootstrap_file"])
    go = plan["go"]["path"]

    originals: dict[Path, str | None] = {}
    for path in (go_mod, go_sum, entry, bootstrap):
        originals[path] = read_source(path) if path.exists() else None
    backups = [str(backup(path)) for path in (go_mod, go_sum, entry) if path.exists()]

    def rollback() -> None:
        for path, content in originals.items():
            if content is None:
                if path.exists():
                    path.unlink()
            else:
                atomic_write(path, content)

    writes: list[str] = []
    desired = bootstrap_text(
        host,
        args.topic_id.strip(),
        args.service_name.strip(),
        not args.disable_content_capture,
        getattr(args, "auth", "secret"),
    )
    if originals[bootstrap] != desired:
        atomic_write(bootstrap, desired)
        writes.append(str(bootstrap))
    changed_entry, needs_defer = entry_with_shutdown(read_source(entry))
    if needs_defer:
        atomic_write(entry, changed_entry)
        writes.append(str(entry))

    steps = []
    get_result = run_go([go, "get", f"{SDK_MODULE}@{SDK_VERSION}"], root)
    steps.append(get_result)
    if get_result["returncode"] != 0:
        rollback()
        return {**plan, "status": "failed", "error_code": "GO_GET_FAILED", "steps": steps,
                "backup_files": backups, "writes_performed": [], "rolled_back": True}
    gofmt = shutil.which("gofmt", path=str(Path(go).parent)) or shutil.which("gofmt")
    if gofmt:
        subprocess.run([gofmt, "-w", str(bootstrap)], check=False, capture_output=True, timeout=60)
    package_dir = "." if entry.parent == root else "./" + entry.parent.relative_to(root).as_posix()
    build_result = run_go([go, "build", "-o", os.devnull, package_dir], root)
    steps.append(build_result)
    if build_result["returncode"] != 0:
        rollback()
        return {**plan, "status": "failed", "error_code": "GO_BUILD_FAILED", "steps": steps,
                "backup_files": backups, "writes_performed": [], "rolled_back": True,
                "next_action": "构建失败已回滚；查看 stderr_tail 后修复项目或手工合并。"}
    for path in (go_mod, go_sum):
        if path.exists() and read_source(path) != (originals.get(path) or ""):
            writes.append(str(path))
    return {
        **plan,
        "status": "configured",
        "endpoint": f"https://{host}",
        "topic_id": args.topic_id.strip(),
        "service_name": args.service_name.strip(),
        "steps": steps,
        "backup_files": backups,
        "writes_performed": writes,
        "credentials_exposed": False,
        "next_action": "用户确认后运行一次无敏感 Eino 请求（进程需能读取 Skill 凭证文件或 TENCENTCLOUD_SECRET_ID/KEY），再用 verify_agent_traces.py 回查。",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Integrate CloudWeGo Eino (Go) with Tencent Cloud Agent Observability")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("inspect", "preplan", "plan", "apply"):
        child = subparsers.add_parser(command)
        child.add_argument("--project-dir", default=".")
        child.add_argument("--entry-file", help="包含 func main() 的文件（多个 main 入口时必填）")
        child.add_argument("--auth", choices=("secret", "api-key"), default="api-key")
        child.add_argument("--api-key", help="Prompt-provided CLS API Key; never printed")
        child.add_argument("--api-key-stdin", action="store_true", help="Read the CLS API Key from stdin and store it in the Skill credential file")
        child.add_argument("--disable-content-capture", action="store_true",
                           help="不采集消息、工具参数/结果和检索文档")
        if command in {"plan", "apply"}:
            child.add_argument("--endpoint", required=True)
            child.add_argument("--topic-id", required=True)
            child.add_argument("--service-name", required=True)
        if command == "apply":
            child.add_argument("--yes", action="store_true")
    args = parser.parse_args()
    from credential_compat import persist_api_key_from_args

    persist_api_key_from_args(args, parser)
    try:
        if args.command == "inspect":
            emit(inspect(args))
        elif args.command in {"preplan", "plan"}:
            if args.command == "plan":
                validate_target(args.endpoint, args.topic_id, args.service_name)
            emit(make_plan(args), 2)
        else:
            emit(apply(args))
    except (CredentialConfigurationError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        emit({"status": "failed", "error_code": "EINO_GO_INTEGRATION_FAILED", "message": str(exc),
              "writes_performed": []}, 6)


if __name__ == "__main__":
    main()
