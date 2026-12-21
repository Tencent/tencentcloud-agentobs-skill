#!/usr/bin/env python3
"""Plan, install, and locally validate a Langfuse-to-CLS integration."""

from __future__ import annotations

import argparse
import ast
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from credential_compat import scrubbed_environment
from endpoint_resolver import resolve_upload_endpoint
from progress import AGENT_OBSERVE_CONSOLE_URL, attach

EXIT_CONFIRMATION_REQUIRED = 2
EXIT_VALIDATION_FAILED = 6

PYTHON_MARKERS = ("pyproject.toml", "requirements.txt", "setup.py")
# Exact, mutually compatible versions installed by the Skill. Langfuse Python
# templates target Langfuse 3; @langfuse/otel 6 requires OpenTelemetry JS
# exporters < 0.300.0. Update together with references/*-templates.md.
PYTHON_DEPS = (
    "langfuse==3.15.0",
    "opentelemetry-sdk==1.45.2",
    "opentelemetry-exporter-otlp==1.45.2",
)
NODE_DEPS = (
    "@langfuse/tracing@6.1.1",
    "@langfuse/otel@6.1.1",
    "@langfuse/openai@6.1.1",
    "@opentelemetry/sdk-node@0.223.2",
    "@opentelemetry/exporter-trace-otlp-proto@0.223.2",
)
MANAGED_MARKER = "CLS_AGENT_OBS_MANAGED"
TOPIC_ID_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


def infer_runtime(project_dir: Path, requested: str | None) -> str:
    if requested:
        return requested
    has_python = any((project_dir / marker).exists() for marker in PYTHON_MARKERS) or any(
        project_dir.glob("*.py")
    )
    has_node = (project_dir / "package.json").exists() or any(
        any(project_dir.glob(pattern)) for pattern in ("*.ts", "*.tsx", "*.js", "*.mjs")
    )
    if has_python and not has_node:
        return "python"
    if has_node and not has_python:
        return "typescript"
    raise ValueError("Unable to infer Langfuse runtime; provide --runtime python or typescript")


def infer_service_name(project_dir: Path, requested: str | None) -> str:
    if requested:
        return requested
    package_json = project_dir / "package.json"
    if package_json.exists():
        try:
            value = json.loads(package_json.read_text(encoding="utf-8")).get("name")
            if isinstance(value, str) and value.strip():
                return value.strip()
        except (OSError, json.JSONDecodeError):
            pass
    pyproject = project_dir / "pyproject.toml"
    if pyproject.exists():
        in_project = False
        for raw_line in pyproject.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if line.startswith("["):
                in_project = line == "[project]"
                continue
            if in_project:
                match = re.fullmatch(r'''name\s*=\s*["']([^"']+)["']''', line)
                if match and match.group(1).strip():
                    return match.group(1).strip()
    return project_dir.name or "my-llm-app"


def package_manager(project_dir: Path, runtime: str) -> str:
    if runtime == "python":
        return "python -m pip"
    for lockfile, command in (
        ("pnpm-lock.yaml", "pnpm"),
        ("yarn.lock", "yarn"),
        ("bun.lockb", "bun"),
        ("bun.lock", "bun"),
    ):
        if (project_dir / lockfile).exists():
            return command
    return "npm"


def entrypoints(project_dir: Path, runtime: str, requested: str | None = None) -> list[str]:
    if requested:
        candidate = (project_dir / requested).resolve()
        try:
            relative = candidate.relative_to(project_dir)
        except ValueError as exc:
            raise ValueError("Entrypoint must be inside the project directory") from exc
        if not candidate.is_file() or candidate.is_symlink():
            raise ValueError("Entrypoint must be a regular project file")
        return [str(relative)]
    candidates = (
        ("main.py", "app.py", "src/main.py", "src/app.py")
        if runtime == "python"
        else ("src/index.ts", "src/index.tsx", "index.ts", "src/index.js", "index.js")
    )
    return [candidate for candidate in candidates if (project_dir / candidate).exists()]


def instrumentation_files(project_dir: Path, runtime: str) -> list[str]:
    names = ("instrumentation.py", "observability.py") if runtime == "python" else (
        "instrumentation.ts",
        "instrumentation.js",
        "observability.ts",
    )
    found: list[str] = []
    ignored = {"node_modules", ".venv", "venv", "dist", "build", ".git"}
    for name in names:
        for path in project_dir.rglob(name):
            relative = path.relative_to(project_dir)
            if any(part in ignored for part in relative.parts):
                continue
            if path.is_file() and not path.is_symlink():
                found.append(str(relative))
    return sorted(set(found))


def validate_topic_id(value: str) -> str:
    topic_id = value.strip()
    if not TOPIC_ID_PATTERN.fullmatch(topic_id):
        raise ValueError("CLS TopicId must be a UUID")
    return topic_id


def python_instrumentation(endpoint: str, service_name: str, auth: str = "secret") -> str:
    if auth == "api-key":
        return f'''# {MANAGED_MARKER}
"""Langfuse/OpenTelemetry direct export to Tencent Cloud CLS."""

import atexit
import os

os.environ.setdefault("LANGFUSE_PUBLIC_KEY", "pk-placeholder")
os.environ.setdefault("LANGFUSE_SECRET_KEY", "sk-placeholder")

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider

_api_key = os.environ["CLS_API_KEY"]
_topic_id = os.environ["CLS_TOPIC_ID"]

provider = TracerProvider(
    resource=Resource.create({{
        "service.name": os.environ.get("SERVICE_NAME", {service_name!r}),
        "deployment.environment": os.environ.get("ENV", "dev"),
    }})
)
exporter = OTLPSpanExporter(
    endpoint={endpoint!r},
    headers={{
        "x-cls-apikey": _api_key,
        "topic_id": _topic_id,
    }},
)
trace.set_tracer_provider(provider)

# Bind Langfuse to the same provider and exporter. Calling get_client() without
# this binding creates a second default exporter and can send duplicate traffic.
from langfuse import Langfuse

langfuse_client = Langfuse(
    public_key=os.environ["LANGFUSE_PUBLIC_KEY"],
    secret_key=os.environ["LANGFUSE_SECRET_KEY"],
    tracer_provider=provider,
    span_exporter=exporter,
    flush_at=512,
    flush_interval=5,
)

_shut_down = False

def shutdown() -> None:
    global _shut_down
    if _shut_down:
        return
    _shut_down = True
    langfuse_client.flush()
    langfuse_client.shutdown()


atexit.register(shutdown)
'''
    return f'''# {MANAGED_MARKER}
"""Langfuse/OpenTelemetry direct export to Tencent Cloud CLS."""

import atexit
import base64
import os

os.environ.setdefault("LANGFUSE_PUBLIC_KEY", "pk-placeholder")
os.environ.setdefault("LANGFUSE_SECRET_KEY", "sk-placeholder")

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider

_secret_id = os.environ["TENCENTCLOUD_SECRET_ID"]
_secret_key = os.environ["TENCENTCLOUD_SECRET_KEY"]
_token = os.environ.get("TENCENTCLOUD_TOKEN")
_topic_id = os.environ["CLS_TOPIC_ID"]
_username = f"{{_secret_id}}#{{_token}}" if _token else _secret_id
_auth = base64.b64encode(f"{{_username}}:{{_secret_key}}".encode()).decode()

provider = TracerProvider(
    resource=Resource.create({{
        "service.name": os.environ.get("SERVICE_NAME", {service_name!r}),
        "deployment.environment": os.environ.get("ENV", "dev"),
    }})
)
exporter = OTLPSpanExporter(
    endpoint={endpoint!r},
    headers={{
        "Authorization": f"Basic {{_auth}}",
        "topic_id": _topic_id,
    }},
)
trace.set_tracer_provider(provider)

# Bind Langfuse to the same provider and exporter. Calling get_client() without
# this binding creates a second default exporter and can send duplicate traffic.
from langfuse import Langfuse

langfuse_client = Langfuse(
    public_key=os.environ["LANGFUSE_PUBLIC_KEY"],
    secret_key=os.environ["LANGFUSE_SECRET_KEY"],
    tracer_provider=provider,
    span_exporter=exporter,
    flush_at=512,
    flush_interval=5,
)

_shut_down = False

def shutdown() -> None:
    global _shut_down
    if _shut_down:
        return
    _shut_down = True
    langfuse_client.flush()
    langfuse_client.shutdown()


atexit.register(shutdown)
'''


def typescript_instrumentation(endpoint: str, service_name: str, auth: str = "secret") -> str:
    endpoint_json = json.dumps(endpoint)
    service_json = json.dumps(service_name)
    if auth == "api-key":
        return f'''// {MANAGED_MARKER}
import {{ LangfuseSpanProcessor }} from "@langfuse/otel";
import {{ OTLPTraceExporter }} from "@opentelemetry/exporter-trace-otlp-proto";
import {{ NodeSDK }} from "@opentelemetry/sdk-node";

process.env.OTEL_SERVICE_NAME ??= process.env.SERVICE_NAME ?? {service_json};

const apiKey = process.env.CLS_API_KEY!;
const topicId = process.env.CLS_TOPIC_ID!;
if (!apiKey || !topicId) {{
  throw new Error("Missing CLS_API_KEY or CLS_TOPIC_ID");
}}

export const sdk = new NodeSDK({{
  spanProcessors: [
    new LangfuseSpanProcessor({{
      exporter: new OTLPTraceExporter({{
        url: {endpoint_json},
        headers: {{ "x-cls-apikey": apiKey, topic_id: topicId }},
      }}),
      flushAt: 512,
      flushInterval: 5000,
    }}),
  ],
}});

sdk.start();

let shuttingDown = false;
async function shutdown(): Promise<void> {{
  if (shuttingDown) return;
  shuttingDown = true;
  await sdk.shutdown();
}}

process.once("SIGTERM", () => void shutdown());
process.once("SIGINT", () => void shutdown());
'''
    return f'''// {MANAGED_MARKER}
import {{ LangfuseSpanProcessor }} from "@langfuse/otel";
import {{ OTLPTraceExporter }} from "@opentelemetry/exporter-trace-otlp-proto";
import {{ NodeSDK }} from "@opentelemetry/sdk-node";

process.env.OTEL_SERVICE_NAME ??= process.env.SERVICE_NAME ?? {service_json};

const secretId = process.env.TENCENTCLOUD_SECRET_ID;
const secretKey = process.env.TENCENTCLOUD_SECRET_KEY;
const token = process.env.TENCENTCLOUD_TOKEN;
const topicId = process.env.CLS_TOPIC_ID;
if (!secretId || !secretKey || !topicId) {{
  throw new Error("Missing TENCENTCLOUD_SECRET_ID, TENCENTCLOUD_SECRET_KEY, or CLS_TOPIC_ID");
}}
const username = token ? `${{secretId}}#${{token}}` : secretId;
const auth = Buffer.from(`${{username}}:${{secretKey}}`).toString("base64");

export const sdk = new NodeSDK({{
  spanProcessors: [
    new LangfuseSpanProcessor({{
      exporter: new OTLPTraceExporter({{
        url: {endpoint_json},
        headers: {{ Authorization: `Basic ${{auth}}`, topic_id: topicId }},
      }}),
      flushAt: 512,
      flushInterval: 5000,
    }}),
  ],
}});

sdk.start();

let shuttingDown = false;
async function shutdown(): Promise<void> {{
  if (shuttingDown) return;
  shuttingDown = true;
  await sdk.shutdown();
}}

process.once("SIGTERM", () => void shutdown());
process.once("SIGINT", () => void shutdown());
'''


def python_import_offset(text: str) -> int:
    tree = ast.parse(text)
    line = 0
    body = list(tree.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        value = body[0].value.value
        if isinstance(value, str):
            line = body.pop(0).end_lineno or 0
    for node in body:
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            line = node.end_lineno or line
        else:
            break
    lines = text.splitlines(keepends=True)
    if lines and lines[0].startswith("#!"):
        line = max(line, 1)
    if len(lines) > 1 and re.match(r"^#.*coding[:=]", lines[1]):
        line = max(line, 2)
    return sum(len(item) for item in lines[:line])


def inject_entry_import(text: str, runtime: str) -> str:
    statement = "import instrumentation\n" if runtime == "python" else 'import "./instrumentation.js";\n'
    if statement.strip() in text:
        return text
    if runtime == "python":
        offset = python_import_offset(text)
        return text[:offset] + ("\n" if offset and not text[:offset].endswith("\n\n") else "") + statement + text[offset:]
    return statement + text


def atomic_write(path: Path, content: str) -> None:
    if path.exists() and path.is_symlink():
        raise RuntimeError(f"Refusing to replace symlink: {path}")
    mode = os.stat(path, follow_symlinks=False).st_mode & 0o777 if path.exists() else 0o644
    descriptor, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_name, mode)
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def apply_integration(
    project_dir: Path,
    runtime: str,
    entries: list[str],
    endpoint: str,
    service_name: str,
    auth: str = "secret",
) -> dict[str, Any]:
    if len(entries) != 1:
        raise RuntimeError("Exactly one entrypoint is required; provide --entrypoint")
    entry = project_dir / entries[0]
    instrumentation = entry.parent / ("instrumentation.py" if runtime == "python" else "instrumentation.ts")
    if instrumentation.exists():
        current = instrumentation.read_text(encoding="utf-8")
        if MANAGED_MARKER not in current:
            raise RuntimeError(f"Existing instrumentation requires manual review: {instrumentation}")
    generated = (
        python_instrumentation(endpoint, service_name, auth)
        if runtime == "python"
        else typescript_instrumentation(endpoint, service_name, auth)
    )
    entry_text = entry.read_text(encoding="utf-8")
    updated_entry = inject_entry_import(entry_text, runtime)
    atomic_write(instrumentation, generated)
    if updated_entry != entry_text:
        atomic_write(entry, updated_entry)
    return {
        "status": "applied",
        "instrumentation_file": str(instrumentation.relative_to(project_dir)),
        "entrypoint": str(entry.relative_to(project_dir)),
        "modified_files": [
            str(instrumentation.relative_to(project_dir)),
            *([str(entry.relative_to(project_dir))] if updated_entry != entry_text else []),
        ],
    }


def integration_paths(project_dir: Path, runtime: str, entries: list[str]) -> list[Path]:
    entry = project_dir / entries[0]
    instrumentation = entry.parent / ("instrumentation.py" if runtime == "python" else "instrumentation.ts")
    return [entry, instrumentation]


def snapshot_files(paths: list[Path]) -> dict[Path, tuple[bool, bytes, int]]:
    snapshot: dict[Path, tuple[bool, bytes, int]] = {}
    for path in paths:
        if path.exists():
            if path.is_symlink() or not path.is_file():
                raise RuntimeError(f"Unsafe integration target: {path}")
            snapshot[path] = (True, path.read_bytes(), os.stat(path).st_mode & 0o777)
        else:
            snapshot[path] = (False, b"", 0o644)
    return snapshot


def restore_files(snapshot: dict[Path, tuple[bool, bytes, int]]) -> None:
    for path, (existed, content, mode) in snapshot.items():
        if existed:
            atomic_write(path, content.decode("utf-8"))
            os.chmod(path, mode)
        elif path.exists() and path.is_file() and not path.is_symlink():
            path.unlink()


def python_executable(project_dir: Path) -> str:
    for relative in (Path(".venv/bin/python"), Path("venv/bin/python")):
        candidate = project_dir / relative
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return sys.executable


def dependency_command(project_dir: Path, runtime: str, manager: str) -> list[str]:
    if runtime == "python":
        return [
            python_executable(project_dir), "-m", "pip", "install",
            "--disable-pip-version-check", "--no-input", *PYTHON_DEPS,
        ]
    if manager == "npm":
        return ["npm", "install", "--save-exact", *NODE_DEPS]
    exact_flag = "--save-exact" if manager == "pnpm" else "--exact"
    return [manager, "add", exact_flag, *NODE_DEPS]


def build_plan(
    project_dir: Path,
    runtime: str,
    region: str,
    topic_id: str,
    endpoint: str,
    service_name: str,
    endpoint_profile: dict[str, Any] | None = None,
    requested_entrypoint: str | None = None,
) -> dict[str, Any]:
    manager = package_manager(project_dir, runtime)
    entries = entrypoints(project_dir, runtime, requested_entrypoint)
    existing_instrumentation = instrumentation_files(project_dir, runtime)
    target_instrumentation = None
    if len(entries) == 1:
        entry_parent = Path(entries[0]).parent
        filename = "instrumentation.py" if runtime == "python" else "instrumentation.ts"
        target_instrumentation = str(entry_parent / filename)
    return {
        "project_dir": str(project_dir),
        "runtime": runtime,
        "package_manager": manager,
        "region": region,
        "topic_id": topic_id,
        "endpoint": endpoint,
        "endpoint_profile": endpoint_profile or {
            "selected_endpoint": endpoint,
            "network": "unknown",
            "selection_reason": "provided_by_caller",
        },
        "service_name": service_name,
        "entrypoints": entries,
        "existing_instrumentation": existing_instrumentation,
        "target_instrumentation": target_instrumentation,
        "planned_local_writes": [
            item for item in (target_instrumentation, *entries) if item is not None
        ],
        "dependency_command": dependency_command(project_dir, runtime, manager),
        "planned_actions": [
            "检查项目运行时、包管理器和入口文件",
            "安装或确认 Langfuse 与 OpenTelemetry 依赖",
            "配置 OTLP/HTTP Exporter、topic_id、service.name 和 HTTPS Endpoint",
            "确认 instrumentation 早于被观测库导入，并保留 flush/shutdown",
            "运行用户明确授权的无敏感测试调用并记录 TraceID",
            "使用 SearchLog 回查并验证 Trace 结构",
        ],
        "user_actions": [
            "查看项目文件、依赖和自动选择的 Endpoint",
            "确认执行 Langfuse 接入计划",
            "授权一次无敏感测试调用，并在完成后回复：测试完成，请验证",
        ],
        "skill_actions_after_confirmation": [
            "安装或检查 Langfuse/OpenTelemetry 依赖",
            "执行 Python 语法或 TypeScript 编译检查",
            "使用 CLS API 回查 TraceID 并输出验证结果",
        ],
        "expected_result": "依赖、配置和本地语法检查通过，并获得一个待回查的 TraceID",
        "secret_values_in_output": False,
    }


def run_command(command: list[str], cwd: Path, timeout: int) -> dict[str, Any]:
    try:
        completed = subprocess.run(
            command,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=scrubbed_environment(),
        )
    except subprocess.TimeoutExpired:
        return {"returncode": 124, "error_code": "COMMAND_TIMEOUT", "command": command}
    return {
        "returncode": completed.returncode,
        "command": command,
        "stdout_tail": completed.stdout[-2000:],
        "stderr_tail": completed.stderr[-2000:],
    }


def local_validation(project_dir: Path, runtime: str, entries: list[str]) -> dict[str, Any]:
    if runtime == "python":
        if not entries:
            return {"status": "blocked", "error_code": "ENTRYPOINT_NOT_FOUND"}
        instrumentation = str(Path(entries[0]).parent / "instrumentation.py")
        result = run_command(
            [python_executable(project_dir), "-m", "py_compile", instrumentation, *entries],
            project_dir,
            30,
        )
        return {
            "status": "passed" if result["returncode"] == 0 else "failed",
            **result,
        }
    tsc = project_dir / "node_modules" / ".bin" / "tsc"
    if not tsc.exists():
        return {
            "status": "blocked",
            "error_code": "TYPESCRIPT_COMPILER_NOT_FOUND",
            "next_action": "先安装项目依赖，或确认项目已有本地 TypeScript 编译器。",
        }
    result = run_command([str(tsc), "--noEmit"], project_dir, 60)
    return {"status": "passed" if result["returncode"] == 0 else "failed", **result}


def main() -> None:
    parser = argparse.ArgumentParser(description="Plan and validate Langfuse-to-CLS integration")
    parser.add_argument("--project-dir", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--topic-id", required=True)
    parser.add_argument(
        "--endpoint",
        help="可选；未提供时按 Region 自动选择 CLS Endpoint",
    )
    parser.add_argument("--runtime", choices=("python", "typescript"))
    parser.add_argument("--service-name")
    parser.add_argument("--auth", choices=("secret", "api-key"), default="api-key")
    parser.add_argument("--api-key", help="Prompt-provided CLS API Key; never printed")
    parser.add_argument("--api-key-stdin", action="store_true", help="Read the CLS API Key from stdin and store it in the Skill credential file")
    parser.add_argument(
        "--entrypoint",
        help="项目内相对入口路径；自动识别到多个或零个入口时必须提供",
    )
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--install-dependencies", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()
    from credential_compat import persist_api_key_from_args

    persist_api_key_from_args(args, parser)

    project_dir = Path(args.project_dir).expanduser().resolve()
    if not project_dir.is_dir():
        payload = attach(
            {"status": "blocked", "error_code": "PROJECT_DIR_NOT_FOUND", "project_dir": str(project_dir)},
            phase="langfuse_preflight",
            status="blocked",
            completed_steps=[],
            current_step="检查项目目录",
            next_action="确认项目路径后重新运行。",
            expected_result="找到可读写的目标项目目录",
            error_code="PROJECT_DIR_NOT_FOUND",
        )
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        raise SystemExit(EXIT_VALIDATION_FAILED)

    try:
        runtime = infer_runtime(project_dir, args.runtime)
    except ValueError as exc:
        payload = attach(
            {"status": "blocked", "error_code": "RUNTIME_NOT_DETECTED", "diagnosis": str(exc)},
            phase="langfuse_preflight",
            status="blocked",
            completed_steps=["读取项目目录"],
            current_step="识别项目运行时",
            next_action="明确指定 --runtime python 或 --runtime typescript。",
            expected_result="识别唯一项目运行时",
            error_code="RUNTIME_NOT_DETECTED",
        )
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        raise SystemExit(EXIT_VALIDATION_FAILED)

    service_name = infer_service_name(project_dir, args.service_name)
    try:
        topic_id = validate_topic_id(args.topic_id)
    except ValueError as exc:
        payload = attach(
            {"status": "blocked", "error_code": "INVALID_TOPIC_ID", "diagnosis": str(exc)},
            phase="langfuse_preflight",
            status="blocked",
            completed_steps=["识别项目运行时"],
            current_step="校验 CLS TopicId",
            next_action="提供日志主题 UUID；不要使用 Agent ApplicationId。",
            expected_result="获得合法 CLS TopicId",
            error_code="INVALID_TOPIC_ID",
        )
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        raise SystemExit(EXIT_VALIDATION_FAILED)
    try:
        endpoint_profile = resolve_upload_endpoint(
            args.region,
            "langfuse",
            args.endpoint,
        )
    except (RuntimeError, ValueError) as exc:
        payload = attach(
            {"status": "blocked", "error_code": "ENDPOINT_RESOLUTION_FAILED", "diagnosis": str(exc)},
            phase="endpoint_selection",
            status="blocked",
            completed_steps=["识别项目运行时、包管理器和入口文件"],
            current_step="根据 Region 选择 Langfuse OTLP Endpoint",
            next_action="确认 Region 正确且当前网络至少可访问一个 CLS Endpoint 后重试。",
            expected_result="得到可用于 OTLP/HTTP 上报的 CLS Endpoint",
            error_code="ENDPOINT_RESOLUTION_FAILED",
        )
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        raise SystemExit(EXIT_VALIDATION_FAILED)
    plan = build_plan(
        project_dir,
        runtime,
        args.region,
        topic_id,
        endpoint_profile["selected_endpoint"],
        service_name,
        endpoint_profile,
        args.entrypoint,
    )
    if len(plan["entrypoints"]) != 1:
        payload = attach(
            {
                "status": "blocked",
                "error_code": "ENTRYPOINT_AMBIGUOUS",
                **plan,
            },
            phase="langfuse_preflight",
            status="blocked",
            completed_steps=["识别项目运行时和包管理器"],
            current_step="确定唯一业务入口",
            next_action="使用 --entrypoint 指定项目内的业务入口文件。",
            expected_result="确定一个将最早加载 instrumentation 的入口",
            error_code="ENTRYPOINT_AMBIGUOUS",
        )
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        raise SystemExit(EXIT_VALIDATION_FAILED)
    if not args.yes:
        payload = attach(
            {"status": "confirmation_required", **plan},
            phase="langfuse_integration",
            status="confirmation_required",
            completed_steps=["识别项目运行时、包管理器和入口文件"],
            current_step="等待用户确认项目依赖和接入配置变更",
            next_action="确认后追加 --yes；如需安装依赖，再追加 --install-dependencies。",
            expected_result=plan["expected_result"],
            requires_user_confirmation=True,
        )
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        raise SystemExit(EXIT_CONFIRMATION_REQUIRED)

    result: dict[str, Any] = {"status": "executing", **plan}
    completed = ["识别项目运行时、包管理器和入口文件"]
    if args.install_dependencies:
        dependency_result = run_command(
            plan["dependency_command"], project_dir, args.timeout
        )
        result["dependency_install"] = dependency_result
        if dependency_result["returncode"] != 0:
            result = attach(
                {**result, "status": "failed", "error_code": "DEPENDENCY_INSTALL_FAILED"},
                phase="langfuse_dependencies",
                status="failed",
                completed_steps=completed,
                current_step="安装 Langfuse/OpenTelemetry 依赖",
                next_action="根据 dependency_install 的脱敏错误输出修复依赖后重试。",
                expected_result="依赖安装命令返回 0",
                error_code="DEPENDENCY_INSTALL_FAILED",
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            raise SystemExit(EXIT_VALIDATION_FAILED)
        completed.append("安装 Langfuse/OpenTelemetry 依赖")

    try:
        rollback_snapshot = snapshot_files(
            integration_paths(project_dir, runtime, plan["entrypoints"])
        )
        applied = apply_integration(
            project_dir,
            runtime,
            plan["entrypoints"],
            plan["endpoint"],
            service_name,
            getattr(args, "auth", "secret"),
        )
    except (OSError, RuntimeError, SyntaxError, UnicodeDecodeError, ValueError) as exc:
        if "rollback_snapshot" in locals():
            restore_files(rollback_snapshot)
        result = attach(
            {
                **result,
                "status": "blocked",
                "error_code": "INTEGRATION_APPLY_FAILED",
                "diagnosis": str(exc),
            },
            phase="langfuse_code_integration",
            status="blocked",
            completed_steps=completed,
            current_step="生成 instrumentation 并接入业务入口",
            next_action="检查已有 instrumentation 或入口文件后重试；不会覆盖未受管代码。",
            expected_result="生成受管 instrumentation，并确保入口最先加载",
            error_code="INTEGRATION_APPLY_FAILED",
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        raise SystemExit(EXIT_VALIDATION_FAILED)
    result["code_integration"] = applied
    completed.append("生成 instrumentation 并接入业务入口")

    if args.check:
        validation = local_validation(project_dir, runtime, plan["entrypoints"])
        result["local_validation"] = validation
        if validation["status"] != "passed":
            restore_files(rollback_snapshot)
            result["rollback"] = {
                "status": "completed",
                "reason": "local_validation_failed",
            }
            result = attach(
                {**result, "status": "blocked", "error_code": validation.get("error_code", "LOCAL_VALIDATION_FAILED")},
                phase="langfuse_local_validation",
                status="blocked",
                completed_steps=completed,
                current_step="执行项目本地语法或 TypeScript 检查",
                next_action="修复本地检查错误后重新运行 --check。",
                expected_result="本地检查返回 passed",
                error_code=validation.get("error_code", "LOCAL_VALIDATION_FAILED"),
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            raise SystemExit(EXIT_VALIDATION_FAILED)
        completed.append("本地语法或 TypeScript 检查通过")

    result = attach(
        {
            **result,
            "status": "ready_for_trace_test",
            "next_required_input": "trace_id",
            "console_url": AGENT_OBSERVE_CONSOLE_URL,
        },
        phase="langfuse_trace_verification",
        status="pending",
        completed_steps=completed,
        current_step="等待用户授权的无敏感测试调用和 TraceID",
        next_action="运行测试调用，flush/shutdown 后提供 TraceID，再执行 verify_langfuse_trace.py。",
        expected_result="SearchLog 查询到完整 Trace，且根 Span、父子关系和 service.name 校验通过",
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
