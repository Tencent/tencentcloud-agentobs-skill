#!/usr/bin/env python3
"""Read-only intake for one-sentence Tencent Cloud Agent Observability Skill requests."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from integration_catalog import (
    ALL_INTEGRATIONS,
    INTEGRATION_ALIASES,
    ONESUITE_AGENT_INTEGRATIONS,
    display_name,
)


REGION_RE = re.compile(r"^[a-z]+(?:-[a-z0-9]+)+$")
INTEGRATIONS = set(ALL_INTEGRATIONS)
SKILLHUB_HOST = "skillhub.cn"
SKILLHUB_SLUG = "tencentcloud-agentobs-skill"
LEGACY_SKILLHUB_SLUGS = ("tencentcloud-cls-agent-obs",)
SKILL_PACKAGE_MARKERS = (SKILLHUB_SLUG,) + LEGACY_SKILLHUB_SLUGS
REGION_GUIDE_URL = "https://cloud.tencent.com/document/product/436/6224"
REGION_FALLBACK_GUIDE_URL = "https://cloud.tencent.com/document/product/213/6091"
TASK_MODES = {"integrate", "ensure", "verify", "analyze", "discover"}
DEPLOYMENTS = {"local", "tke"}
TKE_ALIASES = {"tke", "k8s", "kubernetes", "容器", "容器服务", "tke 容器", "tke容器"}
TKE_TEXT_RE = re.compile(
    r"(?<![a-z0-9_-])(?:tke|k8s|kubernetes|pods?|kubectl)(?![a-z0-9_-])|容器服务|容器中|容器里",
    re.IGNORECASE,
)
# OneSuite Agents that can run headless in a container (excludes local auto-detect).
TKE_AGENT_INTEGRATIONS = tuple(
    name for name in ONESUITE_AGENT_INTEGRATIONS if name not in {"agent", "codebuddy-workbuddy"}
)
REQUEST_FIELD_LABELS = (
    "Agent类型",
    "agent type",
    "接入方式",
    "接入类型",
    "integration",
    "地域",
    "region",
    "应用名称",
    "应用名",
    "application name",
    "日志集名称",
    "日志集",
    "logset name",
    "日志主题 ID",
    "日志主题ID",
    "日志主题",
    "topic id",
    "鉴权方式",
    "auth mode",
    "API Key",
    "api key",
)


def read_text(path: Path, limit: int = 256_000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")[:limit]
    except (OSError, UnicodeError):
        return ""


def skill_name(path: Path) -> str | None:
    skill_file = path / "SKILL.md" if path.is_dir() else None
    if not skill_file or not skill_file.is_file():
        return None
    match = re.search(r"(?m)^name:\s*([^\s]+)\s*$", read_text(skill_file, 8_192))
    return match.group(1).strip() if match else None


def classify_path(path: Path) -> str:
    lowered = path.name.lower()
    if path.suffix.lower() == ".zip" and any(marker in lowered for marker in SKILL_PACKAGE_MARKERS):
        return "skill"
    if path.is_dir() and (
        skill_name(path) in {"cls-agent-obs", SKILLHUB_SLUG}
        or any(marker in lowered for marker in SKILL_PACKAGE_MARKERS)
    ):
        return "skill"
    if path.exists():
        return "target"
    return "missing"


def classify_skill_url(value: str | None) -> dict[str, Any]:
    if not value:
        return {"status": "not_provided", "url": None}
    try:
        parsed = urlparse(value.strip())
    except ValueError:
        parsed = None
    if not parsed or parsed.scheme not in {"http", "https"}:
        return {
            "status": "invalid",
            "url": value,
            "question": "请提供完整的 SkillHub 网页地址，例如 https://skillhub.cn/skills/tencentcloud-agentobs-skill。",
        }
    hostname = (parsed.hostname or "").lower()
    path = parsed.path.rstrip("/")
    parts = [part for part in path.split("/") if part]
    # 支持 /skills/<slug> 与 /skills/<owner>/<slug>（如 /skills/tencent-adm/tencentcloud-cls-agent-obs）
    if hostname == SKILLHUB_HOST and len(parts) in {2, 3} and parts[0] == "skills":
        url_slug = parts[-1]
        if url_slug == SKILLHUB_SLUG:
            return {"status": "recognized", "url": value.strip(), "slug": SKILLHUB_SLUG}
        if url_slug in LEGACY_SKILLHUB_SLUGS:
            return {
                "status": "recognized",
                "url": value.strip(),
                "slug": SKILLHUB_SLUG,
                "legacy_slug": url_slug,
                "canonical_url": f"https://{SKILLHUB_HOST}/skills/{SKILLHUB_SLUG}",
            }
    return {
        "status": "unrecognized",
        "url": value.strip(),
        "question": "这个网址不是腾讯云 Agent 可观测 Skill 的 SkillHub 地址。请确认是否要使用 https://skillhub.cn/skills/tencentcloud-agentobs-skill。",
    }


def has_any(root: Path, patterns: tuple[str, ...]) -> bool:
    return any((root / pattern).exists() for pattern in patterns)


def infer_project_integration(root: Path) -> dict[str, Any]:
    if not root.is_dir():
        return {"candidates": [], "evidence": []}

    candidates: list[str] = []
    evidence: list[str] = []
    manifest_paths = (
        "pyproject.toml",
        "requirements.txt",
        "requirements-dev.txt",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "go.mod",
        "package.json",
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
    )
    manifest_text = "\n".join(
        read_text(root / name) for name in manifest_paths if (root / name).is_file()
    ).lower()
    shallow_sources: list[Path] = []
    try:
        children = list(root.iterdir())
    except OSError:
        children = []
    for child in children:
        if child.is_file() and child.suffix.lower() in {".py", ".java", ".go", ".js", ".mjs", ".cjs", ".ts", ".tsx"}:
            shallow_sources.append(child)
        elif child.is_dir() and child.name in {"src", "app", "cmd", "internal", "pkg"}:
            try:
                shallow_sources.extend(
                    item
                    for item in child.rglob("*")
                    if item.is_file()
                    and item.suffix.lower() in {".py", ".java", ".go", ".js", ".mjs", ".cjs", ".ts", ".tsx"}
                )
            except OSError:
                pass
    source_text = "\n".join(read_text(path, 32_000) for path in shallow_sources[:80]).lower()

    openai_agents_detected = (
        "openai-agents" in manifest_text
        or "openai_agents" in manifest_text
        or bool(re.search(r"(?m)^\s*from\s+agents\s+import\s+", source_text))
        or bool(re.search(r"(?m)^\s*import\s+agents(?:\s|$)", source_text))
    )
    agentscope_java_detected = (
        ("<artifactid>agentscope-core</artifactid>" in manifest_text or "io.agentscope" in manifest_text)
        and ("<packaging>jar</packaging>" in manifest_text or any(path.suffix == ".java" for path in shallow_sources))
    )
    springai_java_detected = (
        (
            "org.springframework.ai" in manifest_text
            or "spring-ai-" in manifest_text
            or "org.springframework.ai" in source_text
        )
        and any(path.suffix == ".java" for path in shallow_sources)
    )
    agentscope_detected = (
        "agentscope" in manifest_text
        or bool(re.search(r"(?m)^\s*from\s+agentscope(?:\.|\s)", source_text))
        or bool(re.search(r"(?m)^\s*import\s+agentscope(?:\.|\s|$)", source_text))
    ) and not agentscope_java_detected
    langchain_detected = (
        "langchain" in manifest_text
        or "langgraph" in manifest_text
        or bool(re.search(r"(?m)^\s*(?:from\s+langchain(?:_|\.|\s)|import\s+langchain(?:_|\.|\s|$)|from\s+langgraph(?:\.|\s)|import\s+langgraph(?:\.|\s|$))", source_text))
    )
    if openai_agents_detected:
        candidates.append("openai-agents")
        evidence.append("项目清单或源码中检测到 OpenAI Agents SDK")
    if agentscope_detected:
        candidates.append("agentscope")
        evidence.append("项目清单或源码中检测到 AgentScope SDK")
    if agentscope_java_detected:
        candidates.append("agentscope-java")
        evidence.append("项目构建文件或 Java 源码中检测到 AgentScope Java")
    if springai_java_detected:
        candidates.append("springai-java")
        evidence.append("项目构建文件或 Java 源码中检测到 Spring AI Java")
    eino_go_detected = "github.com/cloudwego/eino" in manifest_text or "github.com/cloudwego/eino" in source_text
    if eino_go_detected:
        candidates.append("eino-go")
        evidence.append("go.mod 或 Go 源码中检测到 CloudWeGo Eino")
    if langchain_detected:
        candidates.append("langchain")
        evidence.append("项目清单或源码中检测到 LangChain 或 LangGraph")
    probe_only_detected = not (
        openai_agents_detected or agentscope_detected or agentscope_java_detected
        or springai_java_detected or langchain_detected or eino_go_detected
    ) and bool(re.search(
        r"(?m)^\s*(?:from|import)\s+(?:anthropic|litellm|claude_agent_sdk|mcp)(?:\s|\.|$)|^\s*from\s+google\.adk",
        source_text,
    ))
    if probe_only_detected:
        candidates.append("python-agent")
        evidence.append("Python 源码使用 Anthropic、LiteLLM、Google ADK、Claude Agent SDK 或 MCP，适合 Python 探针无侵入接入")

    pi_sdk_detected = (
        "@earendil-works/pi-coding-agent" in manifest_text
        or "tencentcloud-agentobs-sdk-pi" in manifest_text
        or "createAgentObsExtension" in source_text
        or "@earendil-works/pi-coding-agent" in source_text
    )
    if pi_sdk_detected:
        candidates.append("pi-sdk")
        evidence.append("项目清单或源码中检测到 @earendil-works/pi-coding-agent / tencentcloud-agentobs-sdk-pi")

    # Framework SDK routes are more specific than the generic Langfuse/OTel
    # code route. A project may already contain Langfuse as another exporter;
    # that must not hide the framework-specific integration requested here.
    if not (openai_agents_detected or agentscope_detected or agentscope_java_detected or springai_java_detected or langchain_detected or eino_go_detected or probe_only_detected or pi_sdk_detected) and (
        "langfuse" in manifest_text or "langfuse" in source_text
    ):
        candidates.append("langfuse")
        evidence.append("项目清单或源码中检测到 Langfuse")
    elif not (openai_agents_detected or agentscope_detected or agentscope_java_detected or springai_java_detected or langchain_detected or eino_go_detected or probe_only_detected or pi_sdk_detected) and any(
        marker in manifest_text or marker in source_text
        for marker in (
            "openai",
            "anthropic",
            "langchain",
            "langgraph",
            "llamaindex",
            "llama_index",
            "@ai-sdk/",
            "crewai",
            "pydantic_ai",
        )
    ):
        candidates.append("langfuse")
        evidence.append("当前目录是 AI 应用项目，适合使用 Langfuse/OTel 代码接入")

    dsh_markers = (
        ".dsh",
        "cordis.patch.yml",
        "dsh.config.json",
    )
    if has_any(root, dsh_markers) or "deepseek harness" in source_text:
        candidates.append("dsh")
        evidence.append("目标路径中检测到 DeepSeek Harness 配置或代码线索")

    return {"candidates": candidates, "evidence": evidence}


def infer_host_integration(env: dict[str, str]) -> dict[str, Any]:
    host = " ".join(
        str(env.get(key, ""))
        for key in ("CODEX_HOME", "CODEBUDDY_HOME", "WORKBUDDY_HOME", "TERM_PROGRAM")
    ).lower()
    if "workbuddy" in host:
        return {"candidate": "workbuddy", "evidence": "当前宿主环境包含 WorkBuddy 线索"}
    if "codebuddy" in host:
        return {"candidate": "codebuddy", "evidence": "当前宿主环境包含 CodeBuddy 线索"}
    return {"candidate": "agent", "evidence": "当前任务指向本机 Agent，会由 OneSuite 自动探测"}


APIKEY_TRIGGER_PATTERNS = (
    r"api[\s_-]?key",
    r"langfuse[^\n]{0,20}key",
    r"(public|secret)\s*key",
    r"api\s*模式",
    r"只读?网关模式",
)


def infer_query_mode(request_text: str | None, explicit_query_mode: str | None = None) -> str:
    """判定查询鉴权模式：apikey（网关 + Langfuse API Key）或 cloud（默认 AK/SK 直连）。

    用户提到 API Key / "我的 API key 是什么" / "API 模式" 时切换到 API Key 模式：
    走网关 HTTP API，不需要 ApplicationId / Region / 日志主题。
    """
    if explicit_query_mode:
        return explicit_query_mode.strip().lower()
    text = (request_text or "").lower()
    if any(re.search(pattern, text) for pattern in APIKEY_TRIGGER_PATTERNS):
        return "apikey"
    return "cloud"


def infer_task_mode(request_text: str | None, explicit_mode: str | None = None) -> dict[str, str]:
    if explicit_mode:
        normalized = explicit_mode.strip().lower()
        if normalized not in TASK_MODES:
            return {"status": "invalid", "value": normalized}
        return {"status": "resolved", "value": normalized, "source": "user"}
    text = (request_text or "").strip().lower()
    if not text:
        return {"status": "resolved", "value": "discover", "source": "default"}
    # 强查询信号：明确的查询/分析动词
    analyze_verbs = ("分析", "统计", "调用链", "根因", "慢 trace", "慢trace")
    analyze_patterns = (r"(?<!检)查", r"(?<!监)看一?下", r"\btop\b", r"最近\s*\d+\s*(天|小时|周|分钟)")
    # 弱信号：查询对象名词（单靠它不算 analyze，避免「验证数据上报」被误判）
    analyze_nouns = ("错误", "token", "成本", "趋势", "会话", "span", "耗时", "明细", "排名")
    verify_markers = ("验证", "检查", "是否生效", "有没有接入", "接入到哪", "到哪一步", "诊断")
    integrate_markers = ("接入", "安装", "配置", "接上")
    has_analyze_verb = any(m in text for m in analyze_verbs) or any(
        re.search(pattern, text) for pattern in analyze_patterns
    )
    has_analyze_noun = any(m in text for m in analyze_nouns) or "trace" in text
    has_verify = any(marker in text for marker in verify_markers)
    has_integrate = any(marker in text for marker in integrate_markers)
    if has_analyze_verb:
        value = "analyze"
    elif has_verify and has_integrate:
        value = "ensure"
    elif has_verify:
        value = "verify"
    elif has_integrate:
        value = "integrate"
    elif has_analyze_noun:
        value = "analyze"
    else:
        value = "discover"
    return {"status": "resolved", "value": value, "source": "request_text"}


def labeled_request_value(text: str, labels: tuple[str, ...]) -> str | None:
    """Return a short value after a user-facing `标签：值` field."""
    label_pattern = "|".join(re.escape(label) for label in labels)
    all_labels_pattern = "|".join(re.escape(label) for label in REQUEST_FIELD_LABELS)
    match = re.search(
        rf"(?:{label_pattern})\s*[:：]\s*(.+?)(?=\s*(?:{all_labels_pattern})\s*[:：]|[\r\n]|$)",
        text,
        flags=re.IGNORECASE,
    )
    return match.group(1).strip(" \t，,。；;") if match else None


def resolve_integration_hint(value: str) -> str | None:
    """Map a user-written integration name without treating generic Agent text as a choice."""
    normalized = value.strip().lower()
    direct = INTEGRATION_ALIASES.get(normalized)
    if direct in INTEGRATIONS:
        return direct

    # Prefer the longest alias: `cursor cli` must win over `cursor`, and a
    # request mentioning the SkillHub slug must never turn into generic agent.
    for alias, integration in sorted(
        INTEGRATION_ALIASES.items(), key=lambda item: len(item[0]), reverse=True
    ):
        if alias == "agent" or integration not in INTEGRATIONS:
            continue
        if re.search(rf"(?<![a-z0-9_-]){re.escape(alias)}(?![a-z0-9_-])", normalized):
            return integration
    return None


def request_hints(request_text: str | None) -> dict[str, str | None]:
    """Extract user-supplied routing hints without echoing the API Key value."""
    text = (request_text or "").strip()
    if not text:
        return {
            "integration": None,
            "region": None,
            "application_name": None,
            "logset_name": None,
            "topic_id": None,
            "auth_mode": None,
            "api_key_present": None,
            "api_key_fingerprint": None,
        }
    integration_value = labeled_request_value(
        text, ("Agent类型", "agent type", "接入方式", "接入类型", "integration")
    )
    integration = resolve_integration_hint(integration_value) if integration_value else None
    if not integration:
        # URLs are Skill discovery inputs, not integration names.
        searchable = re.sub(r"https?://\S+", "", text, flags=re.IGNORECASE)
        integration = resolve_integration_hint(searchable)
    region_value = labeled_request_value(text, ("地域", "region"))
    if not region_value:
        region_match = re.search(r"(?<![a-z0-9-])(ap-[a-z0-9-]+)(?![a-z0-9-])", text.lower())
        region_value = region_match.group(1) if region_match else None
    auth_value = labeled_request_value(text, ("鉴权方式", "auth mode"))
    normalized_auth = auth_value.strip().lower() if auth_value else ""
    if normalized_auth in {"api key", "api-key", "apikey"}:
        auth_mode = "api-key"
    elif normalized_auth in {"secret", "ak/sk", "aksk", "secretid/secretkey"}:
        auth_mode = "secret"
    else:
        auth_mode = None
    api_key_value = labeled_request_value(text, ("API Key", "api key"))
    api_key_present = bool(api_key_value)
    api_key_fingerprint = (
        f"{api_key_value[:8]}…{api_key_value[-4:]}"
        if api_key_value and len(api_key_value) > 12
        else None
    )
    return {
        "integration": integration,
        "region": region_value.lower() if region_value else None,
        "application_name": labeled_request_value(text, ("应用名称", "应用名", "application name")),
        "logset_name": labeled_request_value(text, ("日志集名称", "日志集", "logset name")),
        "topic_id": labeled_request_value(
            text, ("日志主题 ID", "日志主题ID", "日志主题", "topic id")
        ),
        "auth_mode": auth_mode,
        "api_key_present": str(api_key_present) if text else None,
        "api_key_fingerprint": api_key_fingerprint,
    }


def endpoint_regions(root: Path) -> list[str]:
    values: set[str] = set()
    endpoint_re = re.compile(
        r"\b([a-z]+(?:-[a-z0-9]+)+)\.cls\.(?:tencentcs|tencentyun)\.com\b"
    )
    # Never inspect project .env or generic config files during intake: they can
    # contain secrets. Only inspect known instrumentation/DSH configuration
    # files whose purpose is the observability endpoint itself.
    candidates = [
        root / "instrumentation.py",
        root / "instrumentation.ts",
        root / "instrumentation.js",
        root / "src" / "instrumentation.py",
        root / "src" / "instrumentation.ts",
        root / "src" / "instrumentation.js",
        root / "app" / "instrumentation.py",
        root / "app" / "instrumentation.ts",
        root / "app" / "instrumentation.js",
        root / "cordis.patch.yml",
    ]
    for path in candidates:
        if not path.is_file():
            continue
        values.update(endpoint_re.findall(read_text(path, 64_000)))
    return sorted(values)


def onesuite_regions(home: Path | None) -> list[str]:
    if not home:
        return []
    config_path = home / ".onesuite-pilot" / "config.json"
    try:
        if not config_path.is_file() or config_path.is_symlink() or config_path.stat().st_size > 1024 * 1024:
            return []
        payload = json.loads(read_text(config_path, 1024 * 1024))
    except (OSError, json.JSONDecodeError):
        return []
    endpoint_re = re.compile(
        r"\b([a-z]+(?:-[a-z0-9]+)+)\.cls\.(?:tencentcs|tencentyun)\.com\b"
    )
    values: set[str] = set()

    def walk(value: Any, key: str = "") -> None:
        if isinstance(value, dict):
            for child_key, child in value.items():
                walk(child, str(child_key).replace("-", "_").lower())
        elif isinstance(value, list):
            for child in value:
                walk(child, key)
        elif isinstance(value, str) and key.replace("_", "") in {
            "endpoint", "clsendpoint", "uploadhost"
        }:
            values.update(endpoint_re.findall(value.lower()))

    walk(payload)
    return sorted(values)


def infer_region(
    root: Path | None,
    explicit: str | None,
    env: dict[str, str],
    home: Path | None = None,
) -> dict[str, Any]:
    requested = explicit.strip().lower() if explicit else None
    if requested and not REGION_RE.fullmatch(requested):
        return {
            "status": "invalid",
            "candidates": [requested],
            "source": "user",
            "question": "请提供合法的腾讯云 Region，例如 ap-guangzhou。",
            "help": {
                "title": "腾讯云 COS 地域和访问域名",
                "url": REGION_GUIDE_URL,
                "fallback_url": REGION_FALLBACK_GUIDE_URL,
                "why": "Region 决定 CLS 资源创建和数据上报地址。",
            },
        }

    sources: dict[str, set[str]] = {}
    installed = onesuite_regions(home)
    if installed:
        sources["installed_onesuite"] = set(installed)
    env_region = str(env.get("CLS_DEFAULT_REGION", "")).strip()
    if env_region:
        sources.setdefault("environment_default", set()).add(env_region)
    for key in ("CLS_ENDPOINT", "OTEL_EXPORTER_OTLP_ENDPOINT"):
        endpoint_value = str(env.get(key, "")).strip()
        match = re.search(
            r"\b([a-z]+(?:-[a-z0-9]+)+)\.cls\.(?:tencentcs|tencentyun)\.com\b",
            endpoint_value,
        )
        if match:
            sources.setdefault("existing_process_endpoint", set()).add(match.group(1))
    if root:
        found = endpoint_regions(root)
        if found:
            sources.setdefault("project_instrumentation", set()).update(found)

    if requested:
        installed_values = sorted(sources.get("installed_onesuite", set()))
        if installed_values and requested not in installed_values:
            return {
                "status": "decision_required",
                "candidates": sorted(set(installed_values + [requested])),
                "source": {"user": [requested], "installed_onesuite": installed_values},
                "requested_region": requested,
                "installed_region": installed_values[0] if len(installed_values) == 1 else None,
                "question": (
                    f"当前接入正在使用 {'、'.join(installed_values)}，你这次指定的是 {requested}。"
                    "你想先验证并继续使用现有接入，还是迁移到新地域？"
                ),
            }
        return {"status": "resolved", "value": requested, "source": "user"}

    priority = (
        "installed_onesuite",
        "project_instrumentation",
        "existing_process_endpoint",
        "environment_default",
    )
    for source_name in priority:
        values = sorted(value for value in sources.get(source_name, set()) if REGION_RE.fullmatch(value))
        if len(values) == 1:
            ignored = sorted(
                {
                    value
                    for lower_source in priority[priority.index(source_name) + 1 :]
                    for value in sources.get(lower_source, set())
                    if REGION_RE.fullmatch(value) and value != values[0]
                }
            )
            return {
                "status": "resolved",
                "value": values[0],
                "source": source_name,
                "ignored_lower_priority_candidates": ignored,
            }
        if len(values) > 1:
            return {
                "status": "conflict",
                "candidates": values,
                "source": source_name,
                "question": "同一优先级检测到多个 Region，请确认本次使用哪个地域：" + "、".join(values),
            }

    return {
        "status": "missing",
        "candidates": [],
        "question": "要把数据接入哪个腾讯云地域？例如 ap-guangzhou。这个地域决定 CLS 资源和上报地址。",
        "help": {
            "title": "腾讯云 COS 地域和访问域名",
            "url": REGION_GUIDE_URL,
            "fallback_url": REGION_FALLBACK_GUIDE_URL,
            "why": "Region 决定 CLS 资源创建和数据上报地址；请优先选择与业务运行环境相同或最近的地域。",
        },
    }


def integration_question(candidates: list[str]) -> str:
    choices = [
        "当前代码项目里的 Langfuse" if item == "langfuse" else display_name(item)
        for item in candidates
    ]
    if len(choices) == 2:
        rendered = f"{choices[0]}，还是{choices[1]}"
    else:
        rendered = "、".join(choices[:-1]) + f"，还是{choices[-1]}"
    return f"我检测到多个可能的接入目标。你想接入{rendered}？"


def mode_is_analyze(task_mode: dict[str, str]) -> bool:
    return task_mode.get("value") == "analyze"


def intake(
    *,
    supplied_path: str | None,
    current_dir: str,
    explicit_integration: str | None,
    explicit_region: str | None,
    env: dict[str, str],
    skill_url: str | None = None,
    request_text: str | None = None,
    explicit_task_mode: str | None = None,
    explicit_deployment: str | None = None,
    explicit_query_mode: str | None = None,
    home: Path | None = None,
) -> dict[str, Any]:
    cwd = Path(current_dir).expanduser().resolve()
    path = Path(supplied_path).expanduser().resolve() if supplied_path else None
    path_role = classify_path(path) if path else "not_provided"
    skill_source = classify_skill_url(skill_url)
    if skill_source["status"] in {"invalid", "unrecognized"}:
        return {
            "status": "needs_input",
            "phase": "skill_source_discovery",
            "read_only": True,
            "skill_source": skill_source,
            "path_role": path_role,
            "target_path": str(cwd),
            "next_question": skill_source["question"],
            "user_action": "只回答 next_question",
            "skill_next_action": "确认 SkillHub 入口后识别当前目标",
            "writes_performed": [],
            "cloud_calls_performed": [],
        }
    target = cwd if path_role in {"skill", "not_provided", "missing"} else path
    task_mode = infer_task_mode(request_text, explicit_task_mode)
    hints = request_hints(request_text)
    if task_mode["status"] == "invalid":
        return {
            "status": "needs_input",
            "phase": "task_discovery",
            "read_only": True,
            "next_question": "你现在想新接入、验证已有接入，还是分析已有数据？",
            "writes_performed": [],
            "cloud_calls_performed": [],
        }

    query_mode = infer_query_mode(request_text, explicit_query_mode)
    if (
        query_mode == "apikey"
        and task_mode["value"] in {"analyze", "discover"}
        and not explicit_task_mode
        and not explicit_integration
        and not hints["integration"]
    ):
        # API Key 模式：走网关 HTTP API，不需要 ApplicationId / Region / 日志主题
        return {
            "status": "ready_for_analysis",
            "phase": "analysis_discovery",
            "read_only": True,
            "task_mode": "analyze",
            "task_mode_source": "query_mode",
            "query_mode": "apikey",
            "query_script": "scripts/agentobs_apikey_query.py",
            "skill_source": skill_source,
            "supplied_path": str(path) if path else None,
            "path_role": path_role,
            "target_path": str(target),
            "integration": None,
            "region": None,
            "region_status": "not_required",
            "next_question": None,
            "user_action": "无需操作",
            "skill_next_action": "使用 scripts/agentobs_apikey_query.py 只读查询（API Key 模式，无需 ApplicationId / Region / 日志主题）",
            "writes_performed": [],
            "cloud_calls_performed": [],
        }

    candidates: list[str] = []
    evidence: list[str] = []
    selected_integration = explicit_integration or hints["integration"]
    if explicit_integration and explicit_integration.strip().lower() in TKE_ALIASES:
        explicit_deployment, selected_integration = "tke", hints["integration"]
    deployment = (explicit_deployment or "").strip().lower() or (
        "tke" if request_text and TKE_TEXT_RE.search(request_text) else "local"
    )
    if deployment not in DEPLOYMENTS or task_mode["value"] == "analyze":
        deployment = "local"
    if selected_integration:
        normalized = INTEGRATION_ALIASES.get(selected_integration.strip().lower())
        if normalized not in INTEGRATIONS:
            return {
                "status": "needs_input",
                "phase": "target_discovery",
                "path_role": path_role,
                "target_path": str(target),
                "next_question": "我无法识别这个接入方式。你要接入的是当前代码项目，还是本机 Agent 会话？",
                "read_only": True,
            }
        candidates = [normalized]
        evidence.append(
            "用户通过命令参数指定接入方式"
            if explicit_integration
            else "用户在请求中指定接入方式"
        )
    elif mode_is_analyze(task_mode):
        # 只读查询与接入方式无关：跳过项目扫描，避免把查询请求带进入接相关的分支
        candidates = ["agent"]
        evidence.append("只读查询，不涉及接入方式")
    else:
        project = infer_project_integration(target)
        candidates.extend(project["candidates"])
        evidence.extend(project["evidence"])
        if not candidates and deployment == "tke":
            evidence.append("用户要求在 TKE / Kubernetes 容器中接入，不按本机宿主环境推断 Agent")
        elif not candidates:
            host = infer_host_integration(env)
            candidates.append(host["candidate"])
            evidence.append(host["evidence"])

    candidates = list(dict.fromkeys(candidates))
    if deployment == "tke":
        # Local auto-detect targets cannot describe a container; ask for the concrete Agent instead.
        candidates = [item for item in candidates if item not in {"agent", "codebuddy-workbuddy"}]
        if candidates and not any(item in TKE_AGENT_INTEGRATIONS for item in candidates):
            # SDK and probe integrations run unchanged inside containers; only Agent tools use the TKE route.
            deployment = "local"
        else:
            candidates = [item for item in candidates if item in TKE_AGENT_INTEGRATIONS]
    integration = candidates[0] if len(candidates) == 1 else None
    if deployment == "tke":
        # Host OneSuite config and process endpoints describe this machine, not the cluster.
        region = infer_region(None, explicit_region or hints["region"], {}, None)
    else:
        inferred_home = home or (Path(str(env["HOME"])).expanduser() if env.get("HOME") else None)
        region = infer_region(target, explicit_region or hints["region"], env, inferred_home)
    if mode_is_analyze(task_mode) and (explicit_region or hints["region"]) and region["status"] == "decision_required":
        # 只读查询：用户指定的地域优先，不需要和本机安装过哪个地域做取舍
        region = {"status": "resolved", "value": (explicit_region or hints["region"]).strip().lower(), "source": "user"}

    question = None
    if deployment == "tke" and not candidates:
        question = "容器中运行的是哪个 AI Agent？（例如 OpenCode、Claude Code、Codex）"
    elif len(candidates) > 1:
        question = integration_question(candidates)
    elif region["status"] != "resolved":
        question = region["question"]

    status = "ready_for_preflight" if integration and region["status"] == "resolved" else "needs_input"
    mode = task_mode["value"]
    if status == "ready_for_preflight" and mode == "analyze":
        status = "ready_for_analysis"
    elif status == "ready_for_preflight" and mode in {"verify", "ensure"}:
        status = "ready_for_existing_diagnosis"
    phase = "analysis_discovery" if mode == "analyze" else "existing_integration_discovery" if mode in {"verify", "ensure"} else "target_discovery"
    return {
        "status": status,
        "phase": phase,
        "read_only": True,
        "task_mode": mode,
        "task_mode_source": task_mode["source"],
        "query_mode": "cloud",
        "skill_source": skill_source,
        "supplied_path": str(path) if path else None,
        "path_role": path_role,
        "target_path": str(target),
        "integration": integration,
        "integration_candidates": candidates,
        "integration_evidence": evidence,
        "deployment": deployment,
        "resource_hints": {
            "application_name": hints["application_name"],
            "logset_name": hints["logset_name"],
            "topic_id": hints["topic_id"],
            "auth_mode": hints["auth_mode"],
            "api_key_present": hints["api_key_present"],
            "api_key_fingerprint": hints["api_key_fingerprint"],
        },
        "region": region.get("value"),
        "region_status": region["status"],
        "region_source": region.get("source"),
        "region_candidates": region.get("candidates", []),
        "ignored_region_candidates": region.get("ignored_lower_priority_candidates", []),
        "help": region.get("help"),
        "next_question": question,
        "user_action": "无需操作" if status.startswith("ready_for_") else "只回答 next_question",
        "skill_next_action": (
            "直接进入只读数据查询，不运行接入或安装流程"
            if status == "ready_for_analysis"
            else "运行 tke_onesuite_integration.py inspect 和 verify 检查集群中的接入，不检查本机配置"
            if status == "ready_for_existing_diagnosis" and deployment == "tke"
            else "先检查现有配置、Hook、服务和 Trace，再决定是否需要新接入"
            if status == "ready_for_existing_diagnosis"
            else "读取 references/tke-onesuite.md，运行 tke_onesuite_integration.py plan"
            if status == "ready_for_preflight" and deployment == "tke"
            else "继续凭证、SDK 和 Endpoint 预检"
            if status == "ready_for_preflight"
            else "收到当前答案后继续只读识别"
        ),
        "writes_performed": [],
        "cloud_calls_performed": [],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only intake for Tencent Cloud Agent Observability Skill")
    parser.add_argument("--path")
    parser.add_argument("--skill-url")
    parser.add_argument("--current-dir", default=os.getcwd())
    parser.add_argument("--integration")
    parser.add_argument("--region")
    parser.add_argument("--request", help="Original user request used only for task routing")
    parser.add_argument("--task-mode", choices=sorted(TASK_MODES))
    parser.add_argument("--deployment", choices=sorted(DEPLOYMENTS), help="tke: Agent runs in a TKE/Kubernetes container")
    parser.add_argument("--query-mode", choices=["cloud", "apikey"])
    args = parser.parse_args()
    result = intake(
        supplied_path=args.path,
        current_dir=args.current_dir,
        explicit_integration=args.integration,
        explicit_region=args.region,
        env=dict(os.environ),
        skill_url=args.skill_url,
        request_text=args.request,
        explicit_task_mode=args.task_mode,
        explicit_deployment=args.deployment,
        explicit_query_mode=args.query_mode,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["status"] == "needs_input":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
