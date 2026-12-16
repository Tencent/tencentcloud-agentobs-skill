#!/usr/bin/env python3
"""Plan and apply Spring AI Java observability integration without persisting secrets."""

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
    credential_file_path,
    resolve_api_key,
    resolve_credential_pair,
)


INTEGRATION = "springai-java"
GROUP_ID = "com.tencentcloudapi.observability"
ARTIFACT_ID = "tencentcloud-agentobs-sdk-springai-java"
VERSION = "1.0.2"
COORDINATE = f"{GROUP_ID}:{ARTIFACT_ID}:{VERSION}"
CONFIG_CLASS = "ClsAgentObservabilityConfig"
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
        raise ValueError(f"无法按 UTF-8 安全读取文件：{path}") from exc


def java_sources(root: Path) -> list[Path]:
    sources: list[Path] = []
    for path in root.rglob("*.java"):
        try:
            relative = path.relative_to(root)
        except ValueError:
            continue
        if any(part in IGNORED_DIRS for part in relative.parts):
            continue
        if len(relative.parts) <= 14 and path.is_file():
            sources.append(path)
    return sorted(sources)[:800]


def build_files(root: Path) -> list[tuple[str, Path]]:
    candidates = [
        ("maven", root / "pom.xml"),
        ("gradle-kotlin", root / "build.gradle.kts"),
        ("gradle-groovy", root / "build.gradle"),
    ]
    return [(kind, path) for kind, path in candidates if path.is_file()]


def resolve_build(root: Path) -> tuple[str, Path]:
    files = build_files(root)
    if not files:
        raise ValueError("未发现 pom.xml、build.gradle 或 build.gradle.kts；请指定 Spring AI Java 项目根目录")
    if len(files) > 1:
        names = ", ".join(str(path.relative_to(root)) for _, path in files)
        raise ValueError(f"检测到多个 Java 构建文件，无法安全选择：{names}")
    return files[0]


def parse_java_version(root: Path) -> dict[str, Any]:
    try:
        completed = subprocess.run(
            ["java", "-version"], cwd=root, check=False, capture_output=True, text=True, timeout=15
        )
    except (OSError, subprocess.TimeoutExpired):
        return {
            "java_found": False,
            "java_major": None,
            "java_compatible": False,
            "java_version_summary": None,
        }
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
    manifest = "\n".join(
        read_text(root / name)
        for name in ("pom.xml", "build.gradle", "build.gradle.kts")
        if (root / name).is_file()
    ).lower()
    sources = "\n".join(read_text(path, 80_000) for path in java_sources(root)).lower()
    evidence: list[str] = []
    if "org.springframework.ai" in manifest or "spring-ai-" in manifest:
        evidence.append("项目构建文件中检测到 Spring AI 依赖")
    if "org.springframework.ai" in sources or "chatclient" in sources or "chatmodel" in sources:
        evidence.append("Java 源码中检测到 Spring AI ChatClient 或 ChatModel")
    return evidence


def application_candidates(root: Path) -> list[Path]:
    return sorted(
        path
        for path in java_sources(root)
        if re.search(r"@\s*SpringBootApplication\b", read_text(path, 200_000))
    )


def resolve_application(root: Path, explicit: str | None) -> Path | None:
    if explicit:
        candidate = Path(explicit).expanduser()
        path = (candidate if candidate.is_absolute() else root / candidate).resolve()
        if not path.is_file() or path.suffix != ".java":
            raise ValueError("--application-file 必须指向项目中的 Spring Boot Java 启动类")
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise ValueError("--application-file 必须位于项目目录内") from exc
        if not re.search(r"@\s*SpringBootApplication\b", read_text(path, 200_000)):
            raise ValueError("--application-file 未包含 @SpringBootApplication")
        return path
    matches = application_candidates(root)
    return matches[0] if len(matches) == 1 else None


def package_name(text: str) -> str | None:
    match = re.search(r"(?m)^\s*package\s+([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\s*;", text)
    return match.group(1) if match else None


def existing_state(root: Path) -> dict[str, Any]:
    managed: list[str] = []
    direct: list[str] = []
    for path in java_sources(root):
        text = read_text(path)
        relative = str(path.relative_to(root))
        if MANAGED_BEGIN in text:
            managed.append(relative)
        elif "ClsObservability.install" in text or "registerOn(" in text and "ClsObservability" in text:
            direct.append(relative)
    manifests = [path for _, path in build_files(root)]
    dependency_present = any(ARTIFACT_ID in read_text(path) for path in manifests)
    status = "managed" if managed else "manual_existing" if direct else "dependency_only" if dependency_present else "not_configured"
    return {
        "status": status,
        "managed": sorted(set(managed)),
        "direct": sorted(set(direct)),
        "dependency_present": dependency_present,
    }


def maven_dependency(text: str) -> str:
    if ARTIFACT_ID in text:
        return text
    match = re.search(r"(?s)<dependencies>(.*?)</dependencies>", text)
    if not match:
        raise ValueError("pom.xml 未找到 <dependencies> 节点；请人工合并 Maven 依赖")
    dependency = f'''\n    <dependency>\n      <groupId>{GROUP_ID}</groupId>\n      <artifactId>{ARTIFACT_ID}</artifactId>\n      <version>{VERSION}</version>\n    </dependency>'''
    close = match.end() - len("</dependencies>")
    return text[:close] + dependency + "\n  " + text[close:]


def gradle_dependency(text: str, kind: str) -> str:
    if ARTIFACT_ID in text:
        return text
    match = re.search(r"(?m)^\s*dependencies\s*\{", text)
    if not match:
        raise ValueError("构建文件未找到 dependencies { }；请人工合并 Gradle 依赖")
    line = f'    implementation("{COORDINATE}")\n' if kind == "gradle-kotlin" else f"    implementation '{COORDINATE}'\n"
    return text[:match.end()] + "\n" + line + text[match.end():]


def java_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def config_text(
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
            '                .secretKey(required(credentials, "TENCENTCLOUD_SECRET_KEY", "CLS_SECRET_KEY"))'
        )
    )
    return f'''{declaration}{MANAGED_BEGIN}
import com.tencentcloudapi.observability.springai.ClsConfig;
import com.tencentcloudapi.observability.springai.ClsObservability;
import io.micrometer.observation.ObservationRegistry;
import org.springframework.boot.autoconfigure.condition.ConditionalOnMissingBean;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.Map;

@Configuration
public class {CONFIG_CLASS} {{
    @Bean
    @ConditionalOnMissingBean
    public ObservationRegistry observationRegistry() {{
        return ObservationRegistry.create();
    }}

    @Bean(destroyMethod = "shutdown")
    public ClsObservability clsObservability(ObservationRegistry observationRegistry) {{
        Map<String, String> credentials = readCredentials();
        ClsConfig config = ClsConfig.builder()
                .endpoint({java_string(endpoint)})
                .topicId({java_string(topic_id)})
                {credential_chain}
                .serviceName({java_string(service_name)})
                .build();
        ClsObservability observability = ClsObservability.install(config);
        observability.registerOn(observationRegistry);
        return observability;
    }}

    private static Map<String, String> readCredentials() {{
        Path path = Path.of({credentials});
        Map<String, String> values = new HashMap<>();
        if (!Files.isRegularFile(path)) return values;
        try {{
            for (String rawLine : Files.readAllLines(path)) {{
                String line = rawLine.trim();
                if (line.startsWith("export ")) line = line.substring(7).trim();
                int delimiter = line.indexOf('=');
                if (delimiter <= 0 || line.startsWith("#")) continue;
                String value = line.substring(delimiter + 1).trim();
                if (value.length() >= 2 && ((value.startsWith("\\\"") && value.endsWith("\\\""))
                        || (value.startsWith("'") && value.endsWith("'")))) {{
                    value = value.substring(1, value.length() - 1);
                }}
                values.put(line.substring(0, delimiter).trim(), value);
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
    applications = [str(path.relative_to(root)) for path in application_candidates(root)]
    return {
        "status": "inspected",
        "read_only": True,
        "integration": INTEGRATION,
        "project_dir": str(root),
        "build_system": build_kind,
        "build_file": str(build_file),
        "java": parse_java_version(root),
        "framework_evidence": framework_evidence(root),
        "application_candidates": applications,
        "existing_integration": existing_state(root),
        "credential_file": str(credential_file_path()),
        "content_capture": "prompt、completion 和 tool 参数；单字段最多 8000 字符",
        "writes_performed": [],
    }


def make_plan(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.project_dir).expanduser().resolve()
    build_kind, build_file = resolve_build(root)
    applications = application_candidates(root)
    application = resolve_application(root, args.application_file)
    state = existing_state(root)
    evidence = framework_evidence(root)
    config_file = application.parent / f"{CONFIG_CLASS}.java" if application else None

    if not evidence:
        status = "framework_not_detected"
        actions: list[str] = []
        next_action = "未检测到 Spring AI 依赖或源码线索；请确认项目路径。"
    elif state["status"] == "managed":
        status = "already_configured"
        actions = []
        next_action = "先验证现有 Spring AI 接入，不重复修改。"
    elif state["status"] == "manual_existing":
        status = "manual_merge_required"
        actions = []
        next_action = "检测到已有 ClsObservability 初始化；先给出合并方案，不重复注册 ObservationHandler。"
    elif application is None:
        status = "manual_merge_required"
        actions = []
        next_action = (
            "未识别到 @SpringBootApplication；请指定启动类。"
            if not applications
            else "检测到多个 Spring Boot 启动类；请指定本次运行的启动类。"
        )
    else:
        status = "confirmation_required"
        actions = [
            f"向 {build_file.relative_to(root)} 声明依赖 {COORDINATE}",
            f"创建 {config_file.relative_to(root)}，把 SDK 注册到 Spring AI 使用的 ObservationRegistry",
            "运行时从 Skill 凭证文件读取 AK/SK，不写入 Java 源码或构建文件",
            "采集 prompt、completion 和 tool 参数，单字段最多 8000 字符",
        ]
        next_action = "与 CLS 资源计划合并展示；用户回复“确认接入”后执行。"

    return {
        "status": status,
        "integration": INTEGRATION,
        "project_dir": str(root),
        "build_system": build_kind,
        "build_file": str(build_file),
        "application_file": str(application) if application else None,
        "config_file": str(config_file) if config_file else None,
        "java": parse_java_version(root),
        "package": COORDINATE,
        "credential_file": str(credential_file_path()),
        "existing_integration": state,
        "content_capture": "prompt、completion 和 tool 参数；单字段最多 8000 字符",
        "planned_actions": actions,
        "next_action": next_action,
        "writes_performed": [],
    }


def apply(args: argparse.Namespace) -> dict[str, Any]:
    plan = make_plan(args)
    if not args.yes:
        emit(plan, 2)
    if plan["status"] != "confirmation_required":
        emit(plan, 3)
    if not plan["java"]["java_compatible"]:
        raise ValueError("Spring AI Java SDK 需要 JDK 17+；请安装或选择兼容 JDK 后重试")
    if getattr(args, "auth", "secret") == "api-key":
        resolve_api_key()
    else:
        resolve_credential_pair(INTEGRATION)

    root = Path(plan["project_dir"])
    build_file = Path(plan["build_file"])
    application = Path(plan["application_file"])
    config_file = Path(plan["config_file"])
    build_text = read_source(build_file)
    changed_build = maven_dependency(build_text) if plan["build_system"] == "maven" else gradle_dependency(build_text, plan["build_system"])
    application_text = read_source(application)
    desired_config = config_text(
        package_name(application_text),
        args.endpoint,
        args.topic_id,
        args.service_name,
        getattr(args, "auth", "secret"),
    )
    if config_file.exists() and MANAGED_BEGIN not in read_text(config_file):
        raise RuntimeError(f"目标配置类已存在且不归 Skill 管理：{config_file}")

    backups: list[str] = []
    writes: list[str] = []
    for path, before, after in (
        (build_file, build_text, changed_build),
        (config_file, read_text(config_file) if config_file.exists() else "", desired_config),
    ):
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
        "next_action": "先由用户确认执行项目构建；构建成功后运行一次无敏感 Spring AI 请求并回查 CLS Trace。",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Integrate Spring AI Java with Tencent Cloud Agent Observability")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("inspect", "preplan", "plan", "apply"):
        child = subparsers.add_parser(command)
        child.add_argument("--project-dir", default=".")
        child.add_argument("--application-file")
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
        result = inspect(args) if args.command == "inspect" else apply(args) if args.command == "apply" else make_plan(args)
    except (ValueError, RuntimeError) as exc:
        emit(
            {
                "status": "blocked",
                "integration": INTEGRATION,
                "error": str(exc),
                "writes_performed": [],
                "credentials_exposed": False,
            },
            1,
        )
        return
    emit(result)


if __name__ == "__main__":
    main()
