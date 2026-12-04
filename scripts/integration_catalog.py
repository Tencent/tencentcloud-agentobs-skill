#!/usr/bin/env python3
"""Shared user-facing integration catalog for Tencent Cloud Agent Observability Skill."""

from __future__ import annotations


# User-facing names for OneSuite Agents. The authoritative list is the probe
# shipped in the verified OneSuite package (install_onesuite_pilot.py); IDs
# not listed here can still be selected from probe results. DeepSeek Harness
# intentionally stays on the dedicated DSH route because that flow has its own
# captureContent, restart and Trace identity gates.
ONESUITE_AGENT_INTEGRATIONS = (
    "agent",
    "codebuddy",
    "workbuddy",
    "codebuddy-workbuddy",
    "claude-code",
    "tclaude",
    "codex",
    "tcodex",
    "cursor",
    "cursor-cli",
    "kiro-cli",
    "opencode",
    "mimo-code",
    "openclaw",
    "pi-coding-agent",
    "hermes-agent",
    "qoder",
    "qoder-cn",
    "qoder-jetbrains",
    "qoder-work",
    "qoder-work-cn",
    "qwen-code-cli",
    "grok-build",
)

FRAMEWORK_SDK_INTEGRATIONS = (
    "openai-agents",
    "agentscope",
    "langchain",
    "agentscope-java",
    "springai-java",
    "eino-go",
    "python-agent",
    "pi-sdk",
)

ALL_INTEGRATIONS = (
    "langfuse",
    *FRAMEWORK_SDK_INTEGRATIONS,
    *ONESUITE_AGENT_INTEGRATIONS,
    "dsh",
)

ONESUITE_DISPLAY_NAMES = {
    "agent": "本机已安装的 AI Agent",
    "codebuddy": "CodeBuddy",
    "workbuddy": "WorkBuddy",
    "codebuddy-workbuddy": "CodeBuddy + WorkBuddy",
    "claude-code": "Claude Code",
    "tclaude": "TClaude",
    "codex": "Codex",
    "tcodex": "TCodex",
    "cursor": "Cursor",
    "cursor-cli": "Cursor CLI",
    "kiro-cli": "Kiro CLI",
    "opencode": "OpenCode",
    "mimo-code": "MiMo Code",
    "openclaw": "OpenClaw",
    "pi-coding-agent": "Pi Coding Agent",
    "hermes-agent": "Hermes Agent",
    "qoder": "Qoder",
    "qoder-cn": "Qoder CN",
    "qoder-jetbrains": "Qoder for JetBrains",
    "qoder-work": "Qoder Work",
    "qoder-work-cn": "Qoder Work CN",
    "qwen-code-cli": "Qwen Code CLI",
    "grok-build": "Grok Build",
}

INTEGRATION_ALIASES = {
    **{name: name for name in ALL_INTEGRATIONS},
    "codebuddy + workbuddy": "codebuddy-workbuddy",
    "codebuddy+workbuddy": "codebuddy-workbuddy",
    "workbuddy-hook": "workbuddy",
    "claude": "claude-code",
    "claude code": "claude-code",
    "t claude": "tclaude",
    "t-claude": "tclaude",
    "t codex": "tcodex",
    "t-codex": "tcodex",
    "cursor cli": "cursor-cli",
    "kiro": "kiro-cli",
    "kiro cli": "kiro-cli",
    "open code": "opencode",
    "mimo": "mimo-code",
    "mimo code": "mimo-code",
    "mimocode": "mimo-code",
    "open claw": "openclaw",
    "pi": "pi-coding-agent",
    "pi coding agent": "pi-coding-agent",
    "hermes": "hermes-agent",
    "qoder cn": "qoder-cn",
    "qodercn": "qoder-cn",
    "qoder jetbrains": "qoder-jetbrains",
    "qoder for jetbrains": "qoder-jetbrains",
    "qoder work": "qoder-work",
    "qoderwork": "qoder-work",
    "qoder work cn": "qoder-work-cn",
    "qoderwork cn": "qoder-work-cn",
    "qwen": "qwen-code-cli",
    "qwen code": "qwen-code-cli",
    "qwen code cli": "qwen-code-cli",
    "grok": "grok-build",
    "grok build": "grok-build",
    "deepseek harness": "dsh",
    "dsh desktop": "dsh",
    "deepseek harness desktop": "dsh",
    "openai agent": "openai-agents",
    "openai agents": "openai-agents",
    "openai agent sdk": "openai-agents",
    "openai agents sdk": "openai-agents",
    "openai sdk": "python-agent",
    "python-agent": "python-agent",
    "python agent": "python-agent",
    "python 探针": "python-agent",
    "python探针": "python-agent",
    "探针": "python-agent",
    "无侵入": "python-agent",
    "不改代码": "python-agent",
    "agentobs-instrument": "python-agent",
    "tencentcloud-agentobs-python-agent": "python-agent",
    "pi-sdk": "pi-sdk",
    "pi sdk": "pi-sdk",
    "pi extension": "pi-sdk",
    "pi 扩展": "pi-sdk",
    "tencentcloud-agentobs-sdk-pi": "pi-sdk",
    "createagentobsextension": "pi-sdk",
    "agentscope sdk": "agentscope",
    "agent scope": "agentscope",
    "agentscope java": "agentscope-java",
    "agentscope java sdk": "agentscope-java",
    "agent scope java": "agentscope-java",
    "spring ai": "springai-java",
    "spring ai java": "springai-java",
    "spring ai sdk": "springai-java",
    "spring ai java sdk": "springai-java",
    "springai": "springai-java",
    "springai java": "springai-java",
    "springai sdk": "springai-java",
    "eino": "eino-go",
    "eino go": "eino-go",
    "eino-go": "eino-go",
    "eino sdk": "eino-go",
    "cloudwego eino": "eino-go",
    "cloudwego/eino": "eino-go",
    "langchain sdk": "langchain",
    "langchain": "langchain",
    "langgraph": "langchain",
    "langgraph sdk": "langchain",
}


# Skill integration name -> OneSuite agents.d ID, where they differ.
ONESUITE_ID_OVERRIDES = {"hermes-agent": "hermes"}


def onesuite_agent_ids(integration: str) -> list[str]:
    """Return the exact OneSuite --agents values for an integration."""
    if integration == "agent":
        return []
    if integration == "codebuddy-workbuddy":
        return ["codebuddy", "workbuddy"]
    if integration in ONESUITE_AGENT_INTEGRATIONS:
        return [ONESUITE_ID_OVERRIDES.get(integration, integration)]
    raise ValueError("Unsupported OneSuite integration")


def display_name(integration: str) -> str:
    if integration == "langfuse":
        return "Langfuse"
    if integration == "openai-agents":
        return "OpenAI Agents SDK"
    if integration == "agentscope":
        return "AgentScope SDK"
    if integration == "agentscope-java":
        return "AgentScope Java SDK"
    if integration == "springai-java":
        return "Spring AI Java SDK"
    if integration == "eino-go":
        return "Eino Go SDK"
    if integration == "langchain":
        return "LangChain / LangGraph SDK"
    if integration == "python-agent":
        return "Python 探针（无侵入）"
    if integration == "pi-sdk":
        return "Pi Coding Agent SDK / Extension"
    if integration == "dsh":
        return "DeepSeek Harness"
    return ONESUITE_DISPLAY_NAMES.get(integration, integration)


def default_application_name(integration: str) -> str:
    if integration == "openai-agents":
        return "openai-agents-observability"
    if integration == "agentscope":
        return "agentscope-observability"
    if integration == "agentscope-java":
        return "agentscope-java-observability"
    if integration == "springai-java":
        return "springai-java-observability"
    if integration == "eino-go":
        return "eino-go-observability"
    if integration == "langchain":
        return "langchain-observability"
    if integration == "python-agent":
        return "python-agent-observability"
    if integration == "pi-sdk":
        return "pi-sdk-observability"
    if integration == "dsh":
        return "deepseek-harness-agent-observability"
    if integration in ONESUITE_AGENT_INTEGRATIONS:
        if integration == "agent":
            return "agent-observability"
        if integration.endswith("-agent"):
            return f"{integration}-observability"
        return f"{integration}-agent-observability"
    raise ValueError("Integration has no fixed Agent application name")
