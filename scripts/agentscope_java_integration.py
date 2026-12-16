#!/usr/bin/env python3
"""Plan and apply AgentScope Java observability integration without persisting secrets."""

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
)


INTEGRATION = "agentscope-java"
GROUP_ID = "com.tencentcloudapi.observability"
ARTIFACT_ID = "tencentcloud-agentobs-sdk-agentscope-java"
VERSION = "0.0.6"
COORDINATE = f"{GROUP_ID}:{ARTIFACT_ID}:{VERSION}"
HELPER_NAME = "AgentObservability"
MANAGED_BEGIN = "// BEGIN Tencent Cloud Agent Observability (managed by cls-agent-obs)"
MANAGED_END = "// END Tencent Cloud Agent Observability (managed by cls-agent-obs)"
IGNORED_DIRS = {".git", ".gradle", ".idea", "target", "build", "out", ".mvn"}


def emit(payload: dict[str, Any], exit_code: int = 0) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if exit_code:
        raise SystemExit(exit_code)


def read_text(path: Path, limit: int = 512_000) -> str:
    try:
        return path.read_text(encoding="utf-8")[:limit]
    except (OSError, UnicodeError):
        return ""


def read_source(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"无法按 UTF-8 安全读取 Java 文件：{path}") from exc


def java_sources(root: Path) -> list[Path]:
    sources: list[Path] = []
    for path in root.rglob("*.java"):
        try:
            relative = path.relative_to(root)
        except ValueError:
            continue
        if any(part in IGNORED_DIRS for part in relative.parts):
            continue
        if len(relative.parts) <= 10 and path.is_file():
            sources.append(path)
    return sorted(sources)[:500]


def build_files(root: Path) -> list[tuple[str, Path]]:
    candidates = [("maven", root / "pom.xml")]
    candidates.extend(("gradle-kotlin", root / name) for name in ("build.gradle.kts", "settings.gradle.kts"))
    candidates.extend(("gradle-groovy", root / name) for name in ("build.gradle", "settings.gradle"))
    return [
        (kind, path)
        for kind, path in candidates
        if path.is_file() and (path.name == "pom.xml" or path.name.startswith("build.gradle"))
    ]


def resolve_build(root: Path) -> tuple[str, Path]:
    files = build_files(root)
    if not files:
        raise ValueError("未发现 pom.xml、build.gradle 或 build.gradle.kts；请先指定 Java 构建文件")
    if len(files) > 1:
        names = ", ".join(str(path.relative_to(root)) for _, path in files)
        raise ValueError(f"检测到多个 Java 构建文件，无法安全选择：{names}")
    return files[0]


def parse_java_version(root: Path) -> dict[str, Any]:
    completed = subprocess.run(["java", "-version"], cwd=root, check=False, capture_output=True, text=True)
    output = (completed.stderr or completed.stdout).strip()
    match = re.search(r'(?:version\s+")?(\d+)(?:\.\d+)?', output)
    major = int(match.group(1)) if match else None
    return {
        "java_found": completed.returncode == 0 and major is not None,
        "java_major": major,
        "java_compatible": bool(major is not None and major >= 17),
        "java_version_summary": output.splitlines()[0] if output else None,
    }


def framework_evidence(root: Path) -> list[str]:
    manifest = "\n".join(read_text(root / name) for name in ("pom.xml", "build.gradle", "build.gradle.kts") if (root / name).is_file()).lower()
    sources = "\n".join(read_text(path, 80_000) for path in java_sources(root)).lower()
    evidence: list[str] = []
    if "agentscope" in manifest:
        evidence.append("项目构建文件中检测到 AgentScope Java 依赖")
    if "io.agentscope" in sources or "reactagent" in sources:
        evidence.append("Java 源码中检测到 AgentScope 或 ReActAgent")
    return evidence


def entry_candidates(root: Path) -> list[Path]:
    matches = [path for path in java_sources(root) if re.search(r"\bReActAgent\s*\.\s*builder\s*\(", read_text(path, 200_000))]
    return sorted(matches)


def resolve_entry(root: Path, explicit: str | None) -> Path:
    if explicit:
        candidate = Path(explicit).expanduser()
        path = (candidate if candidate.is_absolute() else root / candidate).resolve()
        if not path.is_file() or path.suffix != ".java":
            raise ValueError("--entry-file 必须指向项目中的 Java 文件")
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise ValueError("--entry-file 必须位于项目目录内") from exc
        return path
    matches = entry_candidates(root)
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ValueError("未识别到 ReActAgent.builder()；请通过 --entry-file 指定需要挂载 middleware 的 Java 文件")
    rendered = ", ".join(str(path.relative_to(root)) for path in matches[:8])
    raise ValueError(f"检测到多个 ReActAgent 构建文件，请通过 --entry-file 指定：{rendered}")


def package_name(text: str) -> str | None:
    match = re.search(r"(?m)^\s*package\s+([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\s*;", text)
    return match.group(1) if match else None


def existing_state(root: Path) -> dict[str, Any]:
    managed: list[str] = []
    direct: list[str] = []
    for path in java_sources(root):
        text = read_text(path)
        relative = str(path.relative_to(root))
        if MANAGED_BEGIN in text or path.stem == HELPER_NAME and "ClsObservability" in text:
            managed.append(relative)
        if ("ClsObservability.install" in text or "ClsTracingMiddleware" in text) and path.stem != HELPER_NAME:
            direct.append(relative)
    status = "managed" if managed else "manual_existing" if direct else "not_configured"
    return {"status": status, "managed": sorted(set(managed)), "direct": sorted(set(direct))}


def builder_range(text: str) -> tuple[int, int] | None:
    start_match = re.search(r"\bReActAgent\s*\.\s*builder\s*\(", text)
    if not start_match:
        return None
    end_match = re.search(r"\.\s*build\s*\(\s*\)\s*;", text[start_match.end():])
    if not end_match:
        return None
    return start_match.start(), start_match.end() + end_match.end()


def can_inject_entry(text: str) -> tuple[bool, str | None]:
    span = builder_range(text)
    if span is None:
        return False, "未找到完整的 ReActAgent.builder() … .build() 调用链"
    chain = text[span[0]:span[1]]
    if re.search(r"\.\s*middlewares\s*\(", chain):
        return False, "目标 ReActAgent 已配置 middleware，Skill 不会覆盖或合并该列表"
    if "AgentObservability.tracingMiddleware" in chain:
        return False, "目标 ReActAgent 已挂载腾讯云可观测 middleware"
    return True, None


def maven_dependency(text: str) -> str:
    if ARTIFACT_ID in text:
        return text
    match = re.search(r"(?s)<dependencies>(.*?)</dependencies>", text)
    if not match:
        raise ValueError("pom.xml 未找到 <dependencies> 节点；请先人工合并 Maven 依赖")
    dependency = f'''\n    <dependency>\n      <groupId>{GROUP_ID}</groupId>\n      <artifactId>{ARTIFACT_ID}</artifactId>\n      <version>{VERSION}</version>\n    </dependency>'''
    return text[:match.end() - len("</dependencies>")] + dependency + "\n  " + text[match.end() - len("</dependencies>"):]


def gradle_dependency(text: str, kind: str) -> str:
    if ARTIFACT_ID in text:
        return text
    match = re.search(r"(?m)^\s*dependencies\s*\{", text)
    if not match:
        raise ValueError("构建文件未找到 dependencies { }；请先人工合并 Gradle 依赖")
    line = f'    implementation("{COORDINATE}")\n' if kind == "gradle-kotlin" else f"    implementation '{COORDINATE}'\n"
    return text[:match.end()] + "\n" + line + text[match.end():]


def updated_entry(text: str) -> str:
    allowed, reason = can_inject_entry(text)
    if not allowed:
        raise ValueError(reason or "无法安全修改 AgentScope Java 启动文件")
    span = builder_range(text)
    assert span is not None
    chain = text[span[0]:span[1]]
    build_match = re.search(r"\.\s*build\s*\(\s*\)\s*;", chain)
    assert build_match is not None
    injected_chain = chain[:build_match.start()] + ".middlewares(java.util.List.of(AgentObservability.tracingMiddleware()))\n        " + chain[build_match.start():]
    statement_start = span[0]
    return text[:statement_start] + injected_chain + text[span[1]:]


def java_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def helper_text(
    package: str | None,
    endpoint: str,
    topic_id: str,
    service_name: str,
    auth: str = "secret",
) -> str:
    declaration = f"package {package};\n\n" if package else ""
    credentials = java_string(str(credential_file_path()))
    credential_chain = (
        '.apiKey(required(credentials, "CLS_API_KEY", "CLS_API_KEY"))'
        if auth == "api-key"
        else (
            '.secretId(required(credentials, "TENCENTCLOUD_SECRET_ID", "CLS_SECRET_ID"))\n'
            '                        .secretKey(required(credentials, "TENCENTCLOUD_SECRET_KEY", "CLS_SECRET_KEY"))'
        )
    )
    return f'''{declaration}{MANAGED_BEGIN}
import com.tencentcloudapi.observability.agentscope.ClsConfig;
import com.tencentcloudapi.observability.agentscope.ClsObservability;
import io.agentscope.core.middleware.MiddlewareBase;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.Map;

final class {HELPER_NAME} {{
    private static volatile ClsObservability instance;

    private {HELPER_NAME}() {{}}

    static MiddlewareBase tracingMiddleware() {{
        return (MiddlewareBase) install().newTracingMiddleware();
    }}

    static ClsObservability install() {{
        if (instance != null) return instance;
        synchronized ({HELPER_NAME}.class) {{
            if (instance == null) {{
                Map<String, String> credentials = readCredentials();
                ClsConfig config = ClsConfig.builder()
                        .endpoint({java_string(endpoint)})
                        .topicId({java_string(topic_id)})
                        {credential_chain}
                        .serviceName({java_string(service_name)})
                        .build();
                instance = ClsObservability.install(config);
            }}
            return instance;
        }}
    }}

    private static Map<String, String> readCredentials() {{
        Path path = Path.of({credentials});
        Map<String, String> values = new HashMap<>();
        if (!Files.isRegularFile(path)) return values;
        try {{
            for (String line : Files.readAllLines(path)) {{
                int delimiter = line.indexOf('=');
                if (delimiter > 0 && !line.stripLeading().startsWith("#")) {{
                    values.put(line.substring(0, delimiter).trim(), line.substring(delimiter + 1).trim());
                }}
            }}
        }} catch (IOException error) {{
            throw new IllegalStateException("无法读取腾讯云 Agent 可观测 Skill 凭证文件", error);
        }}
        return values;
    }}

    private static String required(Map<String, String> values, String primary, String fallback) {{
        String value = System.getenv(primary);
        if (value == null || value.isBlank()) value = System.getenv(fallback);
        if (value == null || value.isBlank()) value = values.getOrDefault(primary, values.get(fallback));
        if (value == null || value.isBlank()) {{
            throw new IllegalStateException("环境变量和 Skill 凭证文件都缺少 " + primary);
        }}
        return value;
    }}
}}
{MANAGED_END}
'''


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
    temporary.replace(path)


def inspect(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.project_dir).expanduser().resolve()
    if not root.is_dir():
        raise ValueError("项目目录不存在")
    build_kind, build_file = resolve_build(root)
    entries = [str(path.relative_to(root)) for path in entry_candidates(root)]
    return {
        "status": "inspected",
        "read_only": True,
        "integration": INTEGRATION,
        "project_dir": str(root),
        "build_system": build_kind,
        "build_file": str(build_file),
        "java": parse_java_version(root),
        "framework_evidence": framework_evidence(root),
        "entry_candidates": entries,
        "existing_integration": existing_state(root),
        "credential_file": str(credential_file_path()),
        "writes_performed": [],
    }


def make_plan(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.project_dir).expanduser().resolve()
    build_kind, build_file = resolve_build(root)
    entry = resolve_entry(root, args.entry_file)
    entry_text = read_source(entry)
    package = package_name(entry_text)
    helper = entry.parent / f"{HELPER_NAME}.java"
    state = existing_state(root)
    safe, reason = can_inject_entry(entry_text)
    if state["status"] == "manual_existing" or not safe:
        status = "manual_merge_required"
        actions: list[str] = []
        next_action = reason or "检测到已有 Java 可观测初始化；先确认合并方式，不重复插入。"
    else:
        status = "confirmation_required"
        actions = [
            f"向 {build_file.relative_to(root)} 声明 Maven Central 依赖 {COORDINATE}",
            f"创建 {helper.relative_to(root)}（只保存非密钥 CLS 参数）",
            f"修改 {entry.relative_to(root)}，在 ReActAgent 构建链中挂载 ClsTracingMiddleware",
        ]
        next_action = "与 CLS 资源计划合并展示；用户回复“确认接入”后执行。"
    return {
        "status": status,
        "integration": INTEGRATION,
        "project_dir": str(root),
        "build_system": build_kind,
        "build_file": str(build_file),
        "entry_file": str(entry),
        "helper_file": str(helper),
        "java": parse_java_version(root),
        "package": COORDINATE,
        "credential_file": str(credential_file_path()),
        "existing_integration": state,
        "planned_actions": actions,
        "next_action": next_action,
        "writes_performed": [],
    }


def apply(args: argparse.Namespace) -> dict[str, Any]:
    plan = make_plan(args)
    if not args.yes:
        emit(plan, 2)
    if plan["status"] == "manual_merge_required":
        emit(plan, 3)
    java = plan["java"]
    if not java["java_compatible"]:
        raise ValueError("AgentScope Java SDK 需要 JDK 17+；请安装或选择兼容 JDK 后重试")
    if getattr(args, "auth", "secret") == "api-key":
        resolve_api_key()
    else:
        resolve_credential_pair(INTEGRATION)
    root = Path(plan["project_dir"])
    build_file = Path(plan["build_file"])
    entry = Path(plan["entry_file"])
    helper = Path(plan["helper_file"])
    endpoint, topic_id, service_name = args.endpoint, args.topic_id, args.service_name
    build_text = read_source(build_file)
    if plan["build_system"] == "maven":
        changed_build = maven_dependency(build_text)
    else:
        changed_build = gradle_dependency(build_text, plan["build_system"])
    entry_text = read_source(entry)
    changed_entry = updated_entry(entry_text)
    desired_helper = helper_text(
        package_name(entry_text),
        endpoint,
        topic_id,
        service_name,
        getattr(args, "auth", "secret"),
    )
    if helper.exists() and MANAGED_BEGIN not in read_text(helper):
        raise RuntimeError(f"目标辅助类已存在且不归 Skill 管理：{helper}")
    backups: list[str] = []
    writes: list[str] = []
    for path, before, after in ((build_file, build_text, changed_build), (entry, entry_text, changed_entry), (helper, read_text(helper) if helper.exists() else "", desired_helper)):
        if before != after:
            if path.exists():
                backups.append(str(backup(path)))
            atomic_write(path, after)
            writes.append(str(path))
    return {
        **plan,
        "status": "configured",
        "backup_files": backups,
        "writes_performed": writes,
        "credentials_exposed": False,
        "next_action": "先由用户确认执行项目构建；构建成功后运行一次无敏感 AgentScope Java 请求并回查 CLS Trace。",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Integrate AgentScope Java with Tencent Cloud Agent Observability")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("inspect", "preplan", "plan", "apply"):
        child = subparsers.add_parser(command)
        child.add_argument("--project-dir", default=".")
        child.add_argument("--entry-file")
        child.add_argument("--auth", choices=("secret", "api-key"), default="api-key")
        child.add_argument("--api-key", help="Prompt-provided CLS API Key; never printed")
        child.add_argument("--api-key-stdin", action="store_true", help="Read the CLS API Key from stdin and store it in the Skill credential file")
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
        elif args.command == "preplan":
            emit(make_plan(args), 2)
        elif args.command == "plan":
            emit(make_plan(args), 2)
        else:
            emit(apply(args))
    except (CredentialConfigurationError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        emit({"status": "failed", "error_code": "AGENTSCOPE_JAVA_INTEGRATION_FAILED", "message": str(exc), "writes_performed": []}, 6)


if __name__ == "__main__":
    main()
