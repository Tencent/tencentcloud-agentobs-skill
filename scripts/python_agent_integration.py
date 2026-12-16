#!/usr/bin/env python3
"""Zero-code Tencent Cloud AgentObs Python probe integration.

The probe is installed into the project's Python environment (PyPI or the
published offline bundle) and the application is started through
`agentobs-instrument`. The Skill never edits project source code and never
runs the bundle's install.sh; pip runs with cloud credentials scrubbed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from credential_compat import (  # noqa: E402
    CredentialConfigurationError,
    apply_python_probe_environment,
    credential_file_path,
    scrubbed_environment,
)

INTEGRATION = "python-agent"
PACKAGE = "tencentcloud-agentobs-python-agent"
# Pinned PyPI version. Update together with references/python-agent.md after
# the new release has been validated end to end.
PACKAGE_VERSION = "0.1.0b5"
OFFLINE_BUNDLE_URL = (
    "https://onesuite-pilot-1254139626.cos.ap-shanghai.myqcloud.com/"
    "agentobs-python-agent/latest/tencentcloud-agentobs-python-agent.tar.gz"
)
OFFLINE_SHA256_URL = OFFLINE_BUNDLE_URL + ".sha256"
DISTRO_MODULE = "tencentcloud.agentobs.distro"
MIN_PYTHON = (3, 10)
MAX_PYTHON_MINOR = 14
CONTENT_MODES = {"on": "SPAN_ONLY", "off": "NO_CONTENT"}
AUTH_MODES = ("secret", "api-key")
SUPPORTED_FRAMEWORKS = {
    "openai-agents": ("openai-agents", r"(?m)^\s*(?:from\s+agents\s+import|import\s+agents(?:\s|$))"),
    "langchain": ("langchain", r"(?m)^\s*(?:from|import)\s+lang(?:chain|graph)"),
    "agentscope": ("agentscope", r"(?m)^\s*(?:from|import)\s+agentscope"),
    "openai": ("openai", r"(?m)^\s*(?:from|import)\s+openai(?:\s|\.|$)"),
    "anthropic": ("anthropic", r"(?m)^\s*(?:from|import)\s+anthropic"),
    "litellm": ("litellm", r"(?m)^\s*(?:from|import)\s+litellm"),
    "mcp": ("mcp", r"(?m)^\s*(?:from|import)\s+mcp(?:\s|\.|$)"),
    "google-adk": ("google-adk", r"(?m)^\s*from\s+google\.adk"),
    "claude-agent-sdk": ("claude-agent-sdk", r"(?m)^\s*(?:from|import)\s+claude_agent_sdk"),
}
IGNORED_DIRS = {
    ".git", ".venv", "venv", "env", "node_modules", "__pycache__",
    ".tox", ".mypy_cache", ".pytest_cache", "dist", "build",
}


def emit(payload: dict[str, Any], exit_code: int = 0) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if exit_code:
        raise SystemExit(exit_code)


def read_text(path: Path, limit: int = 128_000) -> str:
    try:
        return path.read_text(encoding="utf-8")[:limit]
    except (OSError, UnicodeError):
        return ""


def resolve_python(root: Path, explicit: str | None) -> Path:
    if explicit:
        candidates = [Path(explicit).expanduser()]
    else:
        sub = Path("Scripts/python.exe") if os.name == "nt" else Path("bin/python")
        candidates = [root / name / sub for name in (".venv", "venv", "env")]
        if os.environ.get("VIRTUAL_ENV"):
            candidates.insert(0, Path(os.environ["VIRTUAL_ENV"]) / sub)
        candidates.append(Path(sys.executable))
    for candidate in candidates:
        if candidate.is_file():
            return candidate.absolute()
    raise ValueError("未找到可执行的 Python；请通过 --python 指定项目 Python")


def python_version(python: Path) -> tuple[int, int, int]:
    completed = subprocess.run(
        [str(python), "-c", "import sys;print('%d.%d.%d'%sys.version_info[:3])"],
        check=False, capture_output=True, text=True,
    )
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", completed.stdout.strip())
    if not match:
        raise ValueError(f"无法读取 Python 版本：{python}")
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def python_compatibility(version: tuple[int, int, int]) -> str | None:
    if sys.platform.startswith("win"):
        return "Python 探针当前仅支持 Linux 和 macOS"
    if version[:2] < MIN_PYTHON or version[0] != 3 or version[1] > MAX_PYTHON_MINOR:
        return "Python 探针要求 Python 3.10–3.14，当前为 %d.%d.%d" % version
    return None


def detect_frameworks(root: Path) -> list[str]:
    manifest = "\n".join(
        read_text(root / name)
        for name in ("pyproject.toml", "requirements.txt", "Pipfile", "setup.py")
        if (root / name).is_file()
    ).lower()
    sources: list[str] = []
    for path in root.rglob("*.py"):
        relative = path.relative_to(root)
        if any(part in IGNORED_DIRS for part in relative.parts) or len(relative.parts) > 5:
            continue
        sources.append(read_text(path, 32_000))
        if len(sources) >= 300:
            break
    source_text = "\n".join(sources)
    found = []
    for name, (manifest_marker, pattern) in SUPPORTED_FRAMEWORKS.items():
        if manifest_marker in manifest or re.search(pattern, source_text):
            found.append(name)
    return found


def installed_version(python: Path) -> str | None:
    completed = subprocess.run(
        [str(python), "-c",
         "import importlib.metadata as m;print(m.version(%r))" % PACKAGE],
        check=False, capture_output=True, text=True, env=scrubbed_environment(),
    )
    return completed.stdout.strip() or None if completed.returncode == 0 else None


def instrument_command(python: Path) -> Path:
    name = "agentobs-instrument.exe" if os.name == "nt" else "agentobs-instrument"
    return python.parent / name


def inspect(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.project_dir).expanduser().resolve()
    if not root.is_dir():
        raise ValueError("项目目录不存在")
    python = resolve_python(root, args.python)
    version = python_version(python)
    blocker = python_compatibility(version)
    current = installed_version(python)
    return {
        "status": "blocked" if blocker else "inspected",
        "read_only": True,
        "integration": INTEGRATION,
        "project_dir": str(root),
        "platform": sys.platform,
        "python": str(python),
        "python_version": "%d.%d.%d" % version,
        "blocker": blocker,
        "frameworks_detected": detect_frameworks(root),
        "probe_installed_version": current,
        "probe_target_version": PACKAGE_VERSION,
        "credential_file": str(credential_file_path()),
        "auth": getattr(args, "auth", "secret"),
        "writes_performed": [],
    }


def fetch(url: str, target: Path) -> None:
    with urllib.request.urlopen(url, timeout=120) as response, target.open("wb") as handle:  # noqa: S310
        shutil.copyfileobj(response, handle)


def prepare_offline_bundle(workdir: Path) -> dict[str, Any]:
    archive = workdir / "bundle.tar.gz"
    digest_file = workdir / "bundle.sha256"
    fetch(OFFLINE_BUNDLE_URL, archive)
    fetch(OFFLINE_SHA256_URL, digest_file)
    expected = digest_file.read_text(encoding="utf-8").split()[0].lower()
    actual = hashlib.sha256(archive.read_bytes()).hexdigest()
    if not re.fullmatch(r"[0-9a-f]{64}", expected) or actual != expected:
        raise RuntimeError("离线安装包 SHA-256 校验失败，已停止")
    extract = workdir / "bundle"
    with tarfile.open(archive) as bundle:
        for member in bundle.getmembers():
            target = (extract / member.name).resolve()
            if not str(target).startswith(str(extract.resolve())) or member.issym() or member.islnk():
                raise RuntimeError("离线安装包包含不安全路径，已停止")
        bundle.extractall(extract)  # noqa: S202
    roots = [item for item in extract.iterdir() if item.is_dir()]
    if len(roots) != 1 or not (roots[0] / "wheels").is_dir():
        raise RuntimeError("离线安装包结构不符合预期")
    version = read_text(roots[0] / "VERSION").strip()
    if not re.fullmatch(r"[0-9][0-9A-Za-z.+-]*", version):
        raise RuntimeError("离线安装包缺少有效 VERSION")
    return {"wheels": roots[0] / "wheels", "version": version, "sha256": actual}


def pip_args(source: str, bundle: dict[str, Any] | None) -> list[str]:
    if source == "offline":
        assert bundle is not None
        return ["--find-links", str(bundle["wheels"]), f"{PACKAGE}=={bundle['version']}"]
    return [f"{PACKAGE}=={PACKAGE_VERSION}"]


def dependency_changes(python: Path, root: Path, install_args: list[str]) -> list[dict[str, str]]:
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "report.json"
        completed = subprocess.run(
            [str(python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
             "--no-input", "--dry-run", "--report", str(report), *install_args],
            cwd=root, env=scrubbed_environment(), check=False, capture_output=True, text=True,
        )
        if completed.returncode != 0 or not report.is_file():
            raise RuntimeError("pip 依赖预检失败（需要 pip 23+）：" + completed.stderr.strip()[-600:])
        planned = json.loads(report.read_text(encoding="utf-8")).get("install", [])
    listing = subprocess.run(
        [str(python), "-m", "pip", "list", "--format=json", "--disable-pip-version-check"],
        cwd=root, env=scrubbed_environment(), check=False, capture_output=True, text=True,
    )
    try:
        installed = {
            item["name"].lower().replace("_", "-"): item["version"]
            for item in json.loads(listing.stdout or "[]")
        }
    except json.JSONDecodeError:
        installed = {}
    changes = []
    for item in planned:
        name = item["metadata"]["name"].lower().replace("_", "-")
        new = item["metadata"]["version"]
        old = installed.get(name)
        if old is None or old == new or name.startswith("tencentcloud-agentobs-"):
            continue
        changes.append({"package": name, "from": old, "to": new})
    return changes


def build_plan(args: argparse.Namespace, workdir: Path) -> dict[str, Any]:
    info = inspect(args)
    if info["blocker"]:
        return {**info, "status": "blocked", "next_action": info["blocker"]}
    root = Path(info["project_dir"])
    python = Path(info["python"])
    bundle = prepare_offline_bundle(workdir) if args.source == "offline" else None
    target_version = bundle["version"] if bundle else PACKAGE_VERSION
    if info["probe_installed_version"] == target_version:
        status = "already_installed"
        changes: list[dict[str, str]] = []
    else:
        status = "confirmation_required"
        changes = dependency_changes(python, root, pip_args(args.source, bundle))
    return {
        **info,
        "status": status,
        "read_only": True,
        "source": args.source,
        "install_target": f"{PACKAGE}=={target_version}",
        "offline_bundle_sha256": bundle["sha256"] if bundle else None,
        "dependency_changes": changes,
        "code_changes": [],
        "content_capture": "默认采集提示词、模型输出、工具参数与结果（单字段最多 32768 字符）；可用 --content-mode off 关闭",
        "start_command": f"{instrument_command(python)} <原启动命令>",
        "next_action": (
            "直接用 run 子命令启动应用并执行无敏感测试。"
            if status == "already_installed"
            else "与 CLS 资源计划合并展示（含依赖变动）；用户回复“确认接入”后执行 apply --yes。"
        ),
        "writes_performed": [],
    }


def apply(args: argparse.Namespace) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        plan = build_plan(args, Path(tmp))
        if plan["status"] == "blocked":
            emit(plan, 3)
        if not args.yes:
            emit(plan, 2)
        if plan["status"] == "already_installed":
            return plan
        python = Path(plan["python"])
        (Path(tmp) / "apply").mkdir(exist_ok=True)
        bundle = prepare_offline_bundle(Path(tmp) / "apply") if args.source == "offline" else None
        if bundle and bundle["sha256"] != plan["offline_bundle_sha256"]:
            raise RuntimeError("离线安装包在计划与执行之间发生变化，请重新生成计划")
        subprocess.run(
            [str(python), "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
             *pip_args(args.source, bundle)],
            cwd=plan["project_dir"], env=scrubbed_environment(), check=True,
        )
    version = installed_version(python)
    if not version or not instrument_command(python).is_file():
        raise RuntimeError("安装结束后未找到探针或 agentobs-instrument 命令")
    return {
        **plan,
        "status": "installed",
        "read_only": False,
        "probe_installed_version": version,
        "writes_performed": [f"{python} 环境中安装 {PACKAGE}=={version}"],
        "next_action": "运行 local-verify；随后经用户确认用 run 子命令启动应用并执行一次无敏感测试。",
    }


def runtime_environment(args: argparse.Namespace, status_file: Path | None) -> tuple[dict[str, str], str]:
    environment = dict(os.environ)
    source = apply_python_probe_environment(
        getattr(args, "auth", "secret"),
        environment,
        api_key=getattr(args, "api_key", None),
    )
    environment.update({
        "CLS_REGION": args.region,
        "CLS_TRACE_TOPIC_ID": args.topic_id,
        "OTEL_SERVICE_NAME": args.service_name,
        "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": CONTENT_MODES[args.content_mode],
    })
    if getattr(args, "network", "public") == "intranet":
        environment["CLS_NETWORK"] = "intranet"
    else:
        environment.pop("CLS_NETWORK", None)
    if sys.platform == "darwin":
        environment.setdefault("no_proxy", "*")
    if status_file:
        environment["AGENTOBS_STATUS_FILE"] = str(status_file)
    return environment, source


def local_verify(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.project_dir).expanduser().resolve()
    python = resolve_python(root, args.python)
    with tempfile.TemporaryDirectory() as tmp:
        status_file = Path(tmp) / "status.json"
        environment, source = runtime_environment(args, status_file)
        completed = subprocess.run(
            [str(instrument_command(python)), str(python), "-c", "pass"],
            cwd=root, env=environment, check=False, capture_output=True, text=True, timeout=120,
        )
        status = json.loads(status_file.read_text(encoding="utf-8")) if status_file.is_file() else {}
    ok = completed.returncode == 0 and bool(status.get("initialized"))
    payload = {
        "status": "local_check_passed" if ok else "failed",
        "integration": INTEGRATION,
        "python": str(python),
        "auth": getattr(args, "auth", "secret"),
        "probe_version": status.get("version"),
        "probe_initialized": bool(status.get("initialized")),
        "probe_error": status.get("error"),
        "credential_source": source,
        "credentials_exposed": False,
        "real_trace_verified": False,
        "note": "空脚本未加载框架，插件生效情况以真实启动后的 run 输出为准。",
        "diagnosis": None if ok else (completed.stderr.strip()[-800:] or "探针未初始化"),
        "next_action": "经用户确认后用 run 子命令启动应用并执行无敏感测试。" if ok else "根据 diagnosis 修复后重试。",
    }
    emit(payload, 0 if ok else 4)
    return payload


def run(args: argparse.Namespace) -> None:
    command = list(args.command_args)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        raise ValueError("请在 -- 之后提供原启动命令，例如：-- python app.py")
    root = Path(args.project_dir).expanduser().resolve()
    python = resolve_python(root, args.python)
    status_dir = Path(tempfile.gettempdir()) / "agentobs-python-agent"
    status_dir.mkdir(parents=True, exist_ok=True)
    status_file = status_dir / f"status-{int(time.time())}.json"
    environment, source = runtime_environment(args, status_file)
    started_ms = int(time.time() * 1000)
    print(json.dumps({
        "status": "starting",
        "integration": INTEGRATION,
        "auth": getattr(args, "auth", "secret"),
        "not_before_ms": started_ms,
        "service_name": args.service_name,
        "status_file": str(status_file),
        "credential_source": source,
        "credentials_exposed": False,
    }, ensure_ascii=False), file=sys.stderr)
    completed = subprocess.run([str(instrument_command(python)), *command], cwd=root, env=environment, check=False)
    status = json.loads(status_file.read_text(encoding="utf-8")) if status_file.is_file() else {}
    print(json.dumps({
        "status": "finished",
        "exit_code": completed.returncode,
        "probe_initialized": bool(status.get("initialized")),
        "instrumented_plugins": status.get("instrumented", []),
        "probe_error": status.get("error"),
        "not_before_ms": started_ms,
        "next_action": "用 verify_agent_traces.py --integration python-agent 回查本次 Trace。",
    }, ensure_ascii=False), file=sys.stderr)
    raise SystemExit(completed.returncode)


def main() -> None:
    parser = argparse.ArgumentParser(description="Tencent Cloud AgentObs Python probe (zero-code) integration")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--project-dir", default=".")
        p.add_argument("--python")
        p.add_argument("--auth", choices=AUTH_MODES, default="api-key")
        p.add_argument("--api-key", help="Prompt-provided CLS API Key; never printed")
        p.add_argument("--api-key-stdin", action="store_true", help="Read the CLS API Key from stdin and store it in the Skill credential file")

    def runtime(p: argparse.ArgumentParser) -> None:
        common(p)
        p.add_argument("--region", required=True)
        p.add_argument("--topic-id", required=True)
        p.add_argument("--service-name", required=True)
        p.add_argument("--content-mode", choices=tuple(CONTENT_MODES), default="on")
        p.add_argument("--network", choices=("public", "intranet"), default="public")

    common(sub.add_parser("inspect"))
    for name in ("plan", "apply"):
        p = sub.add_parser(name)
        common(p)
        p.add_argument("--source", choices=("pypi", "offline"), default="pypi")
        if name == "apply":
            p.add_argument("--yes", action="store_true")
    runtime(sub.add_parser("local-verify"))
    run_parser = sub.add_parser("run")
    runtime(run_parser)
    run_parser.add_argument("command_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    from credential_compat import persist_api_key_from_args

    persist_api_key_from_args(args, parser)
    if args.api_key and args.auth != "api-key":
        parser.error("--api-key is only valid when --auth=api-key")
    try:
        if args.command == "inspect":
            emit(inspect(args))
        elif args.command == "plan":
            with tempfile.TemporaryDirectory() as tmp:
                emit(build_plan(args, Path(tmp)), 2)
        elif args.command == "apply":
            emit(apply(args))
        elif args.command == "local-verify":
            local_verify(args)
        else:
            run(args)
    except (CredentialConfigurationError, ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        emit({
            "status": "failed",
            "error_code": "PYTHON_AGENT_INTEGRATION_FAILED",
            "message": str(exc),
        }, 6)


if __name__ == "__main__":
    main()
