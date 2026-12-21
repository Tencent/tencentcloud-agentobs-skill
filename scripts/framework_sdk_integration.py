#!/usr/bin/env python3
"""Plan and apply supported Python framework SDK observability integrations."""

from __future__ import annotations

import argparse
import ast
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
    apply_framework_sdk_environment,
    credential_file_path,
    scrubbed_environment,
)


INTEGRATIONS = ("openai-agents", "agentscope", "langchain")
PACKAGES = {
    "openai-agents": "tencentcloud-agentobs-sdk-openai-agent",
    "agentscope": "tencentcloud-agentobs-sdk-agentscope",
    "langchain": "tencentcloud-agentobs-sdk-langchain",
}
# Exact versions installed by the Skill. Pinning prevents an unreviewed
# release from being pulled into the user's project. Update together with
# references/*-sdk.md when a new adapter version is validated.
PACKAGE_VERSIONS = {
    "openai-agents": "0.0.3",
    "agentscope": "0.1.6",
    "langchain": "0.0.4",
}


def package_spec(integration: str) -> str:
    return f"{PACKAGES[integration]}=={PACKAGE_VERSIONS[integration]}"
IMPORT_PACKAGES = {
    "openai-agents": "tencentcloud_agentobs_sdk_openai_agent",
    "agentscope": "tencentcloud_agentobs_sdk_agentscope",
    "langchain": "tencentcloud_agentobs_sdk_langchain",
}
BOOTSTRAP_MODULE = "_tencentcloud_agentobs_setup"
MANAGED_BEGIN = "# BEGIN Tencent Cloud Agent Observability (managed by cls-agent-obs)"
MANAGED_END = "# END Tencent Cloud Agent Observability (managed by cls-agent-obs)"
IGNORED_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "env", "node_modules",
    "__pycache__", ".tox", ".mypy_cache", ".pytest_cache", "dist", "build",
}


def emit(payload: dict[str, Any], exit_code: int = 0) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if exit_code:
        raise SystemExit(exit_code)


def python_sources(root: Path) -> list[Path]:
    sources: list[Path] = []
    for path in root.rglob("*.py"):
        try:
            relative = path.relative_to(root)
        except ValueError:
            continue
        if any(part in IGNORED_DIRS for part in relative.parts):
            continue
        if len(relative.parts) <= 5 and path.is_file():
            sources.append(path)
    return sorted(sources)[:500]


def read_text(path: Path, limit: int = 256_000) -> str:
    try:
        return path.read_text(encoding="utf-8")[:limit]
    except (OSError, UnicodeError):
        return ""


def read_source_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"无法按 UTF-8 安全读取启动文件：{path}") from exc


def manifest_text(root: Path) -> str:
    names = ("pyproject.toml", "requirements.txt", "requirements-dev.txt", "Pipfile")
    return "\n".join(read_text(root / name) for name in names if (root / name).is_file())


def framework_evidence(root: Path, integration: str) -> list[str]:
    manifest = manifest_text(root).lower()
    sources = python_sources(root)
    combined = "\n".join(read_text(path, 64_000) for path in sources).lower()
    evidence: list[str] = []
    if integration == "openai-agents":
        if "openai-agents" in manifest or "openai_agents" in manifest:
            evidence.append("项目依赖中检测到 openai-agents")
        if re.search(r"(?m)^\s*(?:from\s+agents\s+import|import\s+agents(?:\s|$))", combined):
            evidence.append("Python 源码中检测到 OpenAI Agents SDK 导入")
    elif integration == "agentscope":
        if "agentscope" in manifest:
            evidence.append("项目依赖中检测到 agentscope")
        if re.search(r"(?m)^\s*(?:from\s+agentscope(?:\.|\s)|import\s+agentscope(?:\.|\s|$))", combined):
            evidence.append("Python 源码中检测到 AgentScope 导入")
    else:
        if "langchain" in manifest or "langgraph" in manifest:
            evidence.append("项目依赖中检测到 LangChain 或 LangGraph")
        if re.search(r"(?m)^\s*(?:from\s+langchain(?:_|\.|\s)|import\s+langchain(?:_|\.|\s|$)|from\s+langgraph(?:\.|\s)|import\s+langgraph(?:\.|\s|$))", combined):
            evidence.append("Python 源码中检测到 LangChain 或 LangGraph 导入")
    return evidence


def interpreter_candidates(root: Path) -> list[Path]:
    relative = (
        Path(".venv/Scripts/python.exe") if os.name == "nt" else Path(".venv/bin/python"),
        Path("venv/Scripts/python.exe") if os.name == "nt" else Path("venv/bin/python"),
        Path("env/Scripts/python.exe") if os.name == "nt" else Path("env/bin/python"),
    )
    candidates = [root / item for item in relative]
    virtual_env = os.environ.get("VIRTUAL_ENV")
    if virtual_env:
        candidates.insert(
            0,
            Path(virtual_env) / ("Scripts/python.exe" if os.name == "nt" else "bin/python"),
        )
    candidates.append(Path(sys.executable))
    return candidates


def resolve_python(root: Path, explicit: str | None) -> Path:
    candidates = [Path(explicit).expanduser()] if explicit else interpreter_candidates(root)
    for candidate in candidates:
        try:
            resolved = candidate.absolute()
        except OSError:
            continue
        if resolved.is_file():
            return resolved
    raise ValueError("未找到可执行的 Python；请通过 --python 指定项目 Python")


def python_version(python: Path, root: Path) -> str:
    completed = subprocess.run(
        [str(python), "-c", "import platform;print(platform.python_version())"],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
    )
    value = completed.stdout.strip() if completed.returncode == 0 else ""
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:.*)?", value)
    if not match:
        raise ValueError(f"无法读取项目 Python 版本：{python}")
    if tuple(int(part) for part in match.groups()) < (3, 9, 0):
        raise ValueError(f"Python Agent 适配 SDK 均要求 Python 3.9+；当前为 {value}")
    return value


def entry_candidates(root: Path, integration: str) -> list[Path]:
    preferred = ("main.py", "app.py", "agent.py", "run.py", "src/main.py", "src/app.py")
    ordered: list[Path] = [root / name for name in preferred if (root / name).is_file()]
    if integration == "openai-agents":
        marker = re.compile(r"(?m)^\s*(?:from\s+agents\s+import|import\s+agents(?:\s|$))")
    elif integration == "agentscope":
        marker = re.compile(r"(?m)^\s*(?:from\s+agentscope(?:\.|\s)|import\s+agentscope(?:\.|\s|$))")
    else:
        marker = re.compile(r"(?m)^\s*(?:from\s+langchain(?:_|\.|\s)|import\s+langchain(?:_|\.|\s|$)|from\s+langgraph(?:\.|\s)|import\s+langgraph(?:\.|\s|$))")
    for path in python_sources(root):
        if path not in ordered and marker.search(read_text(path, 128_000)):
            ordered.append(path)
    return ordered


def resolve_entry(root: Path, integration: str, explicit: str | None) -> Path:
    if explicit:
        value = Path(explicit).expanduser()
        path = value if value.is_absolute() else root / value
        path = path.resolve()
        if not path.is_file() or path.suffix.lower() != ".py":
            raise ValueError("--entry-file 必须指向项目中的 Python 文件")
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise ValueError("--entry-file 必须位于项目目录内") from exc
        return path
    candidates = entry_candidates(root, integration)
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise ValueError("未识别到 Agent 启动文件；请通过 --entry-file 指定")
    rendered = ", ".join(str(path.relative_to(root)) for path in candidates[:8])
    raise ValueError(f"检测到多个可能的启动文件，请通过 --entry-file 指定：{rendered}")


def existing_state(root: Path, integration: str) -> dict[str, Any]:
    managed_entries: list[str] = []
    direct_entries: list[str] = []
    managed_import = re.compile(rf"(?m)^\s*(?:from\s+\.\s+import\s+|import\s+){BOOTSTRAP_MODULE}\b")
    direct_import = IMPORT_PACKAGES[integration]
    direct_call = re.compile(r"\bsetup\s*\(") if integration in {"openai-agents", "langchain"} else re.compile(r"\binit\s*\(")
    for path in python_sources(root):
        text = read_text(path)
        relative = str(path.relative_to(root))
        if managed_import.search(text) or MANAGED_BEGIN in text:
            managed_entries.append(relative)
        if direct_import in text and direct_call.search(text) and path.stem != BOOTSTRAP_MODULE:
            direct_entries.append(relative)
    return {
        "managed": sorted(set(managed_entries)),
        "direct": sorted(set(direct_entries)),
        "status": "managed" if managed_entries else "manual_existing" if direct_entries else "not_configured",
    }


def inspect_project(root: Path, integration: str, explicit_python: str | None) -> dict[str, Any]:
    if not root.is_dir():
        raise ValueError("项目目录不存在")
    python = resolve_python(root, explicit_python)
    version = python_version(python, root)
    entries = [str(path.relative_to(root)) for path in entry_candidates(root, integration)]
    return {
        "status": "inspected",
        "read_only": True,
        "integration": integration,
        "project_dir": str(root),
        "platform": sys.platform,
        "python": str(python),
        "python_version": version,
        "framework_evidence": framework_evidence(root, integration),
        "entry_candidates": entries,
        "existing_integration": existing_state(root, integration),
        "credential_file": str(credential_file_path()),
        "writes_performed": [],
    }


def validate_content_mode(integration: str, content_mode: str) -> str:
    if integration not in {"openai-agents", "langchain"} and content_mode != "truncate":
        raise ValueError("--content-mode 仅适用于 OpenAI Agents SDK 或 LangChain / LangGraph SDK")
    if content_mode not in {"full", "truncate", "off"}:
        raise ValueError("内容采集模式必须是 full、truncate 或 off")
    return content_mode


def import_statement(entry: Path) -> str:
    if (entry.parent / "__init__.py").is_file():
        return f"from . import {BOOTSTRAP_MODULE} as {BOOTSTRAP_MODULE}"
    return f"import {BOOTSTRAP_MODULE}"


def bootstrap_text(
    integration: str,
    endpoint: str,
    topic_id: str,
    service_name: str,
    content_mode: str,
    auth: str = "secret",
) -> str:
    skill_scripts = str(Path(__file__).resolve().parent)
    common = f'''{MANAGED_BEGIN}
import os as _agentobs_os
import sys as _agentobs_sys
from pathlib import Path as _AgentObsPath

_AGENTOBS_SKILL_SCRIPTS = _AgentObsPath({skill_scripts!r})
if not _AGENTOBS_SKILL_SCRIPTS.is_dir():
    raise RuntimeError("腾讯云 Agent 可观测 Skill 已移动或删除，请重新运行接入修复")
if str(_AGENTOBS_SKILL_SCRIPTS) not in _agentobs_sys.path:
    _agentobs_sys.path.insert(0, str(_AGENTOBS_SKILL_SCRIPTS))

from credential_compat import apply_framework_sdk_environment as _apply_agentobs_credentials

_apply_agentobs_credentials({integration!r}, auth={auth!r})
_agentobs_os.environ["CLS_ENDPOINT"] = {endpoint!r}
_agentobs_os.environ["CLS_TOPIC_ID"] = {topic_id!r}
_agentobs_os.environ["CLS_SERVICE_NAME"] = {service_name!r}
'''
    if integration == "openai-agents":
        body = f'''_agentobs_os.environ["CLS_AGENT_TYPE"] = {service_name!r}
_agentobs_os.environ.setdefault(
    "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", {content_mode!r}
)
from tencentcloud_agentobs_sdk_openai_agent import CLSConfig as _AgentObsCLSConfig
from tencentcloud_agentobs_sdk_openai_agent import setup as _setup_agentobs

_setup_agentobs(_AgentObsCLSConfig(replace_existing_processors=True))
'''
    elif integration == "langchain":
        body = f'''_agentobs_os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = {content_mode!r}
from tencentcloud_agentobs_sdk_langchain import setup as _setup_agentobs

_setup_agentobs()
'''
    else:
        body = '''from tencentcloud_agentobs_sdk_agentscope import init as _init_agentobs

_init_agentobs()
'''
    return common + body + MANAGED_END + "\n"


def insertion_line(text: str) -> int:
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        raise ValueError(f"启动文件存在 Python 语法错误：{exc}") from exc
    line = 0
    for index, node in enumerate(tree.body):
        if index == 0 and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            line = int(getattr(node, "end_lineno", node.lineno))
            continue
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            line = int(getattr(node, "end_lineno", node.lineno))
            continue
        break
    return line


def with_bootstrap_import(entry: Path, text: str) -> str:
    statement = import_statement(entry)
    if re.search(rf"(?m)^\s*(?:from\s+\.\s+import\s+|import\s+){BOOTSTRAP_MODULE}\b", text):
        return text
    lines = text.splitlines(keepends=True)
    index = insertion_line(text)
    block = f"\n{MANAGED_BEGIN}\n{statement}\n{MANAGED_END}\n"
    lines.insert(index, block)
    return "".join(lines)


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode = path.stat().st_mode if path.exists() else None
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        handle.write(content)
        temporary = Path(handle.name)
    if existing_mode is not None:
        os.chmod(temporary, existing_mode)
    temporary.replace(path)


def backup(path: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = path.with_name(path.name + f".agentobs.{stamp}.bak")
    shutil.copy2(path, destination)
    return destination


def build_preplan(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.project_dir).expanduser().resolve()
    python = resolve_python(root, args.python)
    version = python_version(python, root)
    entry = resolve_entry(root, args.integration, args.entry_file)
    state = existing_state(root, args.integration)
    content_mode = validate_content_mode(args.integration, args.content_mode)
    if state["status"] == "manual_existing":
        status = "manual_merge_required"
        actions: list[str] = []
        next_action = "检测到已有 SDK 初始化；先确认合并方式，不重复插入。"
    else:
        status = "confirmation_required"
        actions = [
            f"使用 {python} 检查或安装 {package_spec(args.integration)}",
            f"在 {entry.relative_to(root)} 的 Agent 创建前加载托管初始化",
            "资源创建后把 Endpoint、Trace Topic 和应用名称写入非密钥配置",
        ]
        next_action = "与 CLS 资源计划合并展示；用户回复“确认接入”后执行。"
    return {
        "status": status,
        "integration": args.integration,
        "project_dir": str(root),
        "platform": sys.platform,
        "python": str(python),
        "python_version": version,
        "entry_file": str(entry),
        "package": PACKAGES[args.integration],
        "package_version": PACKAGE_VERSIONS[args.integration],
        "content_mode": content_mode if args.integration in {"openai-agents", "langchain"} else None,
        "content_mode_source": "Skill production default" if args.integration == "langchain" else "SDK production default" if args.integration == "openai-agents" else None,
        "credential_file": str(credential_file_path()),
        "existing_integration": state,
        "planned_actions": actions,
        "next_action": next_action,
        "writes_performed": [],
    }


def build_plan(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.project_dir).expanduser().resolve()
    python = resolve_python(root, args.python)
    python_version(python, root)
    entry = resolve_entry(root, args.integration, args.entry_file)
    state = existing_state(root, args.integration)
    content_mode = validate_content_mode(args.integration, args.content_mode)
    bootstrap = entry.parent / f"{BOOTSTRAP_MODULE}.py"
    desired_bootstrap = bootstrap_text(
        args.integration,
        args.endpoint,
        args.topic_id,
        args.service_name,
        content_mode,
        getattr(args, "auth", "secret"),
    )
    if state["status"] == "manual_existing":
        status = "manual_merge_required"
        next_action = "检测到已有 SDK 初始化；请先确认如何合并，Skill 不会重复插入。"
        actions: list[str] = []
    elif state["status"] == "managed":
        if bootstrap.is_file() and read_text(bootstrap) == desired_bootstrap:
            status = "already_configured"
            next_action = "直接执行本地检查和真实 Trace 验证。"
            actions = []
        else:
            status = "confirmation_required"
            next_action = "确认接入后，Skill 更新现有托管配置并保留项目其他代码。"
            actions = [
                f"使用 {python} 检查或安装 {package_spec(args.integration)}",
                f"更新 {bootstrap.relative_to(root)} 中的 Endpoint、Topic 和应用标识",
            ]
    else:
        status = "confirmation_required"
        next_action = "确认接入后，Skill 执行资源绑定、依赖安装和代码配置。"
        actions = [
            f"使用 {python} 安装 {package_spec(args.integration)}",
            f"创建 {bootstrap.relative_to(root)}（不包含明文密钥）",
            f"修改 {entry.relative_to(root)}，在创建 Agent 前加载可观测初始化",
        ]
    return {
        "status": status,
        "integration": args.integration,
        "project_dir": str(root),
        "platform": sys.platform,
        "python": str(python),
        "entry_file": str(entry),
        "bootstrap_file": str(bootstrap),
        "package": PACKAGES[args.integration],
        "package_version": PACKAGE_VERSIONS[args.integration],
        "endpoint": args.endpoint,
        "topic_id": args.topic_id,
        "service_name": args.service_name,
        "content_mode": content_mode if args.integration in {"openai-agents", "langchain"} else None,
        "content_mode_source": "Skill production default" if args.integration == "langchain" else "SDK production default" if args.integration == "openai-agents" else None,
        "credential_file": str(credential_file_path()),
        "existing_integration": state,
        "planned_actions": actions,
        "next_action": next_action,
        "writes_performed": [],
    }


def package_installed(python: Path, import_package: str, cwd: Path) -> bool:
    command = [
        str(python), "-c",
        f"import importlib.util,sys;sys.exit(0 if importlib.util.find_spec({import_package!r}) else 1)",
    ]
    return subprocess.run(command, cwd=cwd, check=False).returncode == 0


def apply_plan(args: argparse.Namespace) -> dict[str, Any]:
    plan = build_plan(args)
    if not args.yes:
        emit(plan, 2)
    if plan["status"] == "manual_merge_required":
        emit(plan, 3)
    if plan["status"] == "already_configured":
        return plan
    root = Path(plan["project_dir"])
    python = Path(plan["python"])
    entry = Path(plan["entry_file"])
    bootstrap = Path(plan["bootstrap_file"])
    writes: list[str] = []
    if bootstrap.exists() and MANAGED_BEGIN not in read_text(bootstrap):
        raise RuntimeError(f"目标文件已存在且不归 Skill 管理：{bootstrap}")
    entry_text = read_source_text(entry)
    desired_bootstrap = bootstrap_text(
        args.integration,
        args.endpoint,
        args.topic_id,
        args.service_name,
        args.content_mode,
        getattr(args, "auth", "secret"),
    )
    updated_entry = with_bootstrap_import(entry, entry_text)

    installed = package_installed(python, IMPORT_PACKAGES[args.integration], root)
    if not installed and not args.skip_install:
        subprocess.run(
            [
                str(python), "-m", "pip", "install",
                "--disable-pip-version-check", "--no-input",
                package_spec(args.integration),
            ],
            cwd=root,
            env=scrubbed_environment(),
            check=True,
        )
        installed = package_installed(python, IMPORT_PACKAGES[args.integration], root)
        if not installed:
            raise RuntimeError("依赖安装命令结束后仍无法导入 SDK")
    elif not installed and args.skip_install:
        raise RuntimeError("--skip-install 仅能在适配 SDK 已安装时使用")

    backup_files: list[str] = []
    if bootstrap.exists() and read_text(bootstrap) != desired_bootstrap:
        backup_files.append(str(backup(bootstrap)))
    if updated_entry != entry_text:
        backup_files.append(str(backup(entry)))
    atomic_write(
        bootstrap,
        desired_bootstrap,
    )
    writes.append(str(bootstrap))
    if updated_entry != entry_text:
        atomic_write(entry, updated_entry)
        writes.append(str(entry))
    return {
        **plan,
        "status": "configured",
        "dependency_installed": installed,
        "backup_files": backup_files,
        "writes_performed": writes,
        "next_action": "执行本地检查；随后经用户确认运行一次真实 Agent 请求。",
    }


def local_verify(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.project_dir).expanduser().resolve()
    python = resolve_python(root, args.python)
    python_version(python, root)
    child_environment = dict(os.environ)
    try:
        source = apply_framework_sdk_environment(
            args.integration,
            child_environment,
            auth=args.auth,
            api_key=getattr(args, "api_key", None),
        )
    except CredentialConfigurationError as exc:
        raise SystemExit(str(exc)) from exc
    child_environment["CLS_ENDPOINT"] = args.endpoint
    child_environment["CLS_TOPIC_ID"] = args.topic_id
    child_environment["CLS_SERVICE_NAME"] = args.service_name
    if args.integration in {"openai-agents", "langchain"}:
        child_environment.setdefault(
            "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", args.content_mode
        )
    module_name = IMPORT_PACKAGES[args.integration]
    callable_name = "setup" if args.integration in {"openai-agents", "langchain"} else "init"
    check = (
        "import importlib,json;"
        f"m=importlib.import_module({module_name!r});"
        f"print(json.dumps({{'valid':callable(getattr(m,{callable_name!r},None))}}))"
    )
    completed = subprocess.run(
        [str(python), "-c", check],
        cwd=root,
        env=child_environment,
        check=False,
        capture_output=True,
        text=True,
    )
    valid = False
    if completed.returncode == 0:
        try:
            valid = bool(json.loads(completed.stdout.strip()).get("valid"))
        except (json.JSONDecodeError, AttributeError):
            valid = False
    payload = {
        "status": "local_check_passed" if valid else "failed",
        "integration": args.integration,
        "python": str(python),
        "sdk_module": module_name,
        "initialization_callable": callable_name,
        "credential_source": source,
        "content_mode": args.content_mode if args.integration in {"openai-agents", "langchain"} else None,
        "credentials_exposed": False,
        "real_trace_verified": False,
        "diagnosis": None if valid else (completed.stderr.strip()[-1000:] or "SDK import check failed"),
        "next_action": "经用户确认后运行真实 Agent 请求，再使用 SearchLog 回查。" if valid else "重新安装适配 SDK。",
    }
    emit(payload, 0 if valid else 4)
    return payload


# The SDK's own ``cls_config verify`` buffers the span and reports success
# without flushing, so the Skill drives the exporter and records the real
# put_log_raw outcome instead.
AGENTSCOPE_SYNTHETIC_CHECK = r"""
import json, time
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from tencentcloud_agentobs_sdk_agentscope.cls_cloud_exporter import CLSCloudExporter

memory = InMemorySpanExporter()
provider = TracerProvider()
provider.add_span_processor(SimpleSpanProcessor(memory))
with provider.get_tracer("agentobs-skill-verify").start_as_current_span(
    "agentobs-verify-test",
    attributes={
        "gen_ai.span.kind": "agent",
        "gen_ai.system": "agentscope",
        "gen_ai.operation.name": "verify",
        "sessionID": f"verify-{int(time.time())}",
        "verify": "true",
    },
):
    pass
exporter = CLSCloudExporter()
result = {"uploaded": 0, "error": None, "request_id": None}
original = exporter._raw_client.put_log_raw

def tracked(*args, **kwargs):
    try:
        response = original(*args, **kwargs)
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
        raise
    result["uploaded"] += 1
    result["request_id"] = getattr(response, "get_request_id", lambda: None)()
    return response

exporter._raw_client.put_log_raw = tracked
exporter.export(memory.get_finished_spans())
exporter.shutdown()
print(json.dumps(result))
"""


def synthetic_verify(args: argparse.Namespace) -> dict[str, Any]:
    if args.integration != "agentscope":
        raise ValueError("合成上报检查仅适用于 AgentScope SDK")
    if not args.yes:
        emit({
            "status": "confirmation_required",
            "integration": args.integration,
            "planned_action": "向目标 Topic 发送一条 AgentScope 合成测试 Span",
            "real_trace_verified": False,
            "next_action": "用户确认合成测试后追加 --yes。",
        }, 2)
    root = Path(args.project_dir).expanduser().resolve()
    python = resolve_python(root, args.python)
    python_version(python, root)
    child_environment = dict(os.environ)
    source = apply_framework_sdk_environment(
        args.integration,
        child_environment,
        auth=args.auth,
        api_key=getattr(args, "api_key", None),
    )
    child_environment.update(
        {
            "CLS_ENDPOINT": args.endpoint,
            "CLS_TOPIC_ID": args.topic_id,
            "CLS_SERVICE_NAME": args.service_name,
        }
    )
    completed = subprocess.run(
        [str(python), "-c", AGENTSCOPE_SYNTHETIC_CHECK],
        cwd=root,
        env=child_environment,
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    try:
        upload = json.loads(completed.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        upload = {"uploaded": 0, "error": None}
    passed = completed.returncode == 0 and upload.get("uploaded", 0) > 0 and not upload.get("error")
    failure_output = upload.get("error") or completed.stderr.strip()[-1000:] or completed.stdout.strip()[-1000:]
    payload = {
        "status": "synthetic_check_passed" if passed else "failed",
        "integration": args.integration,
        "python": str(python),
        "credential_source": source,
        "synthetic_trace_sent": passed,
        "cls_request_id": upload.get("request_id") if passed else None,
        "real_trace_verified": False,
        "credentials_exposed": False,
        "diagnosis": None if passed else re.sub(r"cls_ik_[A-Za-z0-9_\-.]+", "cls_ik_***", failure_output),
        "next_action": (
            "合成 Span 已被 CLS 接收；仍需经用户确认运行真实 Agent 请求并回查。"
            if passed
            else "根据 CLS 返回检查 Endpoint、Topic、凭证或网络后重试。"
        ),
    }
    emit(payload, 0 if passed else 5)
    return payload


def add_common(parser: argparse.ArgumentParser, *, resources: bool) -> None:
    parser.add_argument("--integration", choices=INTEGRATIONS, required=True)
    parser.add_argument("--project-dir", default=".")
    parser.add_argument("--python")
    parser.add_argument("--auth", choices=("secret", "api-key"), default="api-key")
    parser.add_argument("--api-key", help="Prompt-provided CLS API Key; never printed")
    parser.add_argument("--api-key-stdin", action="store_true", help="Read the CLS API Key from stdin and store it in the Skill credential file")
    if resources:
        parser.add_argument("--endpoint", required=True)
        parser.add_argument("--topic-id", required=True)
        parser.add_argument("--service-name", required=True)
        parser.add_argument("--content-mode", default="truncate", choices=("full", "truncate", "off"))


def add_preplan(parser: argparse.ArgumentParser) -> None:
    add_common(parser, resources=False)
    parser.add_argument("--entry-file")
    parser.add_argument("--content-mode", default="truncate", choices=("full", "truncate", "off"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Integrate supported Python Agent SDKs with Tencent Cloud Agent Observability")
    subparsers = parser.add_subparsers(dest="command", required=True)
    inspect_parser = subparsers.add_parser("inspect")
    add_common(inspect_parser, resources=False)
    preplan_parser = subparsers.add_parser("preplan")
    add_preplan(preplan_parser)
    for command in ("plan", "apply"):
        command_parser = subparsers.add_parser(command)
        add_common(command_parser, resources=True)
        command_parser.add_argument("--entry-file")
        if command == "apply":
            command_parser.add_argument("--yes", action="store_true")
            command_parser.add_argument("--skip-install", action="store_true")
    verify_parser = subparsers.add_parser("local-verify")
    add_common(verify_parser, resources=True)
    synthetic_parser = subparsers.add_parser("synthetic-verify")
    add_common(synthetic_parser, resources=True)
    synthetic_parser.add_argument("--yes", action="store_true")
    args = parser.parse_args()
    from credential_compat import persist_api_key_from_args

    persist_api_key_from_args(args, parser)
    try:
        if args.command == "inspect":
            root = Path(args.project_dir).expanduser().resolve()
            emit(inspect_project(root, args.integration, args.python))
        elif args.command == "preplan":
            emit(build_preplan(args), 2)
        elif args.command == "plan":
            emit(build_plan(args), 2)
        elif args.command == "apply":
            emit(apply_plan(args))
        elif args.command == "local-verify":
            local_verify(args)
        else:
            synthetic_verify(args)
    except (
        CredentialConfigurationError,
        ValueError,
        RuntimeError,
        subprocess.SubprocessError,
    ) as exc:
        emit({
            "status": "failed",
            "error_code": "FRAMEWORK_SDK_INTEGRATION_FAILED",
            "message": str(exc),
            "writes_performed": [],
        }, 6)


if __name__ == "__main__":
    main()
