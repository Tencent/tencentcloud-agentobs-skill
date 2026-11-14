#!/usr/bin/env python3
"""Inspect an existing OneSuite Agent integration without changing it."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import install_onesuite_pilot as onesuite
from integration_catalog import ONESUITE_AGENT_INTEGRATIONS, display_name
from progress import AGENT_OBSERVE_CONSOLE_URL, attach


REGION_PATTERN = re.compile(r"^[a-z]{2}-[a-z0-9-]+$")
ENDPOINT_PATTERN = re.compile(
    r"^(?P<region>[a-z]{2}-[a-z0-9-]+)\.cls\.(?:tencentcs|tencentyun)\.com$",
    re.IGNORECASE,
)
TOPIC_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
ENDPOINT_KEYS = {
    "endpoint",
    "clsendpoint",
    "cls_endpoint",
    "uploadhost",
    "upload_host",
}
TOPIC_KEYS = {"topicid", "topic_id", "clstopicid", "cls_topic_id"}
SECRET_ID_KEYS = {"secretid", "secret_id", "clssecretid", "cls_secret_id"}
SECRET_KEY_KEYS = {"secretkey", "secret_key", "clssecretkey", "cls_secret_key"}


def _walk_named_values(value: Any, keys: set[str]) -> Iterable[str]:
    if isinstance(value, dict):
        for key, child in value.items():
            normalized = str(key).replace("-", "_").lower()
            compact = normalized.replace("_", "")
            if normalized in keys or compact in keys:
                if isinstance(child, str):
                    yield child.strip()
            yield from _walk_named_values(child, keys)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_named_values(child, keys)


def _credential_configuration(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Report only credential presence; never return secret values."""
    secret_ids = [value for value in _walk_named_values(payload, SECRET_ID_KEYS) if value]
    secret_keys = [value for value in _walk_named_values(payload, SECRET_KEY_KEYS) if value]
    if secret_ids and secret_keys:
        state = "complete"
    elif secret_ids or secret_keys:
        state = "incomplete"
    else:
        state = "missing"
    return {
        "state": state,
        "values_exposed": False,
        "scope": "onesuite_config_only",
    }
def _safe_config(home: Path) -> Dict[str, Any]:
    path = home / ".onesuite-pilot" / "config.json"
    result: Dict[str, Any] = {
        "path": str(path),
        "status": "not_installed",
        "mode": None,
        "endpoint": None,
        "region": None,
        "topic_id": None,
        "permission_status": "not_applicable",
        "credential_configuration": {
            "state": "unknown",
            "values_exposed": False,
            "scope": "onesuite_config_only",
        },
    }
    try:
        onesuite.ensure_safe_path(home, path)
    except RuntimeError:
        return {**result, "status": "unsafe_path", "permission_status": "unsafe"}
    if not os.path.lexists(path):
        return result
    try:
        mode = os.lstat(path).st_mode
        if not stat.S_ISREG(mode):
            return {**result, "status": "unsafe_path", "permission_status": "unsafe"}
        file_mode = stat.S_IMODE(mode)
        result["mode"] = format(file_mode, "04o")
        result["permission_status"] = "private" if file_mode in (0o400, 0o600) else "too_open"
        if os.lstat(path).st_size > 1024 * 1024:
            return {**result, "status": "invalid"}
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {**result, "status": "unreadable"}
    if not isinstance(payload, dict):
        return {**result, "status": "invalid"}

    endpoints = []
    for candidate in _walk_named_values(payload, ENDPOINT_KEYS):
        value = candidate.lower().removeprefix("https://").removeprefix("http://")
        value = value.split("/", 1)[0].split(":", 1)[0]
        if ENDPOINT_PATTERN.fullmatch(value):
            endpoints.append(value)
    topics = [value for value in _walk_named_values(payload, TOPIC_KEYS) if TOPIC_PATTERN.fullmatch(value)]
    endpoints = sorted(set(endpoints))
    topics = sorted(set(topics))
    if len(endpoints) > 1 or len(topics) > 1:
        return {**result, "status": "ambiguous"}
    endpoint = endpoints[0] if endpoints else None
    topic_id = topics[0] if topics else None
    region_match = ENDPOINT_PATTERN.fullmatch(endpoint or "")
    return {
        **result,
        "status": "read",
        "endpoint": endpoint,
        "region": region_match.group("region").lower() if region_match else None,
        "topic_id": topic_id,
        "credential_configuration": _credential_configuration(payload),
    }


def _default_service_probe(home: Path) -> Dict[str, Any]:
    command = onesuite.find_status_command(home)
    if not command:
        return {
            "status": "not_installed",
            "error_code": "ONESUITE_CLI_NOT_FOUND",
            "next_action": "确认 OneSuite-Pilot 是否已安装。",
            "output_suppressed": True,
        }
    try:
        return onesuite.run_service_status(
            [command, "status"], onesuite.minimal_child_env(home), home
        )
    except (OSError, RuntimeError) as exc:
        return {
            "status": "unverified",
            "error_code": "SERVICE_STATUS_UNAVAILABLE",
            "next_action": "重新执行只读服务检查。",
            "output_suppressed": True,
            "diagnostic_type": type(exc).__name__,
        }


def inspect_existing_integration(
    *,
    home: Path,
    requested_region: Optional[str] = None,
    environment_region: Optional[str] = None,
    requested_integration: str = "agent",
    service_probe: Optional[Callable[[Path], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Return a six-layer, read-only status for an existing Agent integration."""
    home = home.expanduser().resolve()
    config = _safe_config(home)
    configured_agents = onesuite.existing_enabled_agents(home)
    enabled_agents = list(configured_agents.get("enabled_agents", []))
    target_agents = onesuite.integration_agents(requested_integration)
    target_agents_enabled = (
        bool(enabled_agents)
        if not target_agents
        else set(target_agents).issubset(set(enabled_agents))
    )
    hook_scope = set(target_agents) if target_agents else set(enabled_agents)
    known_hook_agents = [
        agent for agent in enabled_agents
        if agent in ("codebuddy", "workbuddy") and agent in hook_scope
    ]
    hooks = (
        onesuite.verify_agent_hooks(home, known_hook_agents)
        if known_hook_agents
        else {"verified": None, "agents": {}, "scope": "no_known_settings_hook"}
    )
    service = (service_probe or _default_service_probe)(home)

    installed_region = config.get("region")
    requested = requested_region.strip().lower() if requested_region else None
    environment = environment_region.strip().lower() if environment_region else None
    invalid_requested = bool(requested and not REGION_PATTERN.fullmatch(requested))
    region_conflict = bool(requested and installed_region and requested != installed_region)

    if invalid_requested:
        status = "blocked"
        route = "correct_region"
        error_code = "INVALID_REGION"
        user_question = "请提供合法的腾讯云地域，例如 ap-guangzhou。"
    elif config["status"] == "not_installed":
        status = "not_connected"
        route = "new_integration"
        error_code = "NO_EXISTING_INTEGRATION"
        user_question = None
    elif config["status"] != "read":
        status = "needs_attention"
        route = "repair_existing"
        error_code = "ONESUITE_CONFIG_UNREADABLE"
        user_question = None
    elif region_conflict:
        status = "needs_user_choice"
        route = "choose_verify_or_migrate"
        error_code = "EXISTING_REGION_CONFLICT"
        user_question = (
            f"当前接入正在使用 {installed_region}，你这次指定的是 {requested}。"
            "你想先验证并继续使用现有接入，还是迁移到新地域？"
        )
    else:
        local_ready = (
            bool(enabled_agents)
            and target_agents_enabled
            and hooks.get("verified") is not False
            and service.get("status") == "running"
            and bool(config.get("topic_id"))
        )
        status = "existing_connection_found" if local_ready else "needs_attention"
        route = "verify_existing" if local_ready else "repair_existing"
        error_code = None if local_ready else "EXISTING_INTEGRATION_INCOMPLETE"
        user_question = None

    permission_action = None
    if config.get("permission_status") == "too_open":
        permission_action = (
            f"配置文件权限为 {config.get('mode')}。如你确认，我会只执行 chmod 600 并读回验证。"
        )

    ignored_environment_region = (
        environment
        if installed_region and environment and environment != installed_region and not requested
        else None
    )
    selected_region = requested or installed_region or environment
    local_complete = status == "existing_connection_found"
    credential_configuration = config.get("credential_configuration", {})
    credential_state = (
        credential_configuration.get("state")
        if isinstance(credential_configuration, dict)
        else "unknown"
    )
    runtime_credential_warning = None
    if credential_state in ("missing", "incomplete"):
        runtime_credential_warning = (
            "OneSuite 配置未包含完整上传凭证；后台服务也不会自动继承当前终端变量。"
            "先回查真实 Trace；若未到达，只修复后台服务的凭证注入，不要重装 Hook。"
        )
    next_action = {
        "new_integration": "继续凭证和环境预检，再生成新的接入计划。",
        "verify_existing": (
            "只读查询 Topic 归属和最近 Trace；若未到达，检查 OneSuite 后台服务凭证；"
            "不要创建新应用或重复安装。"
            if runtime_credential_warning
            else "只读查询 Topic 归属和最近 Trace；不要创建新应用或重复安装。"
        ),
        "repair_existing": "只处理未通过的本地层；不要创建新应用或重复安装。",
        "choose_verify_or_migrate": "等待用户选择验证现有接入或迁移到新地域。",
        "correct_region": "等待用户提供合法地域。",
    }[route]

    return attach(
        {
            "status": status,
            "route": route,
            "read_only": True,
            "selected_region": selected_region,
            "installed_region": installed_region,
            "requested_region": requested,
            "ignored_environment_region": ignored_environment_region,
            "endpoint": config.get("endpoint"),
            "topic_id": config.get("topic_id"),
            "enabled_agents": enabled_agents,
            "disabled_agents": list(configured_agents.get("disabled_agents", [])),
            "requested_integration": requested_integration,
            "requested_display_name": display_name(requested_integration),
            "target_agents": target_agents or ["onesuite-auto-detect"],
            "target_agents_enabled": target_agents_enabled,
            "user_question": user_question,
            "permission_action": permission_action,
            "runtime_credential_warning": runtime_credential_warning,
            "layers": {
                "configuration": config,
                "local_component": {"status": configured_agents.get("status")},
                "hooks": hooks,
                "service": service,
                "runtime_credentials": {
                    "status": credential_state,
                    "source_checked": "onesuite_config_only",
                    "values_exposed": False,
                },
                "cls_resource_ownership": {"status": "pending_readback" if config.get("topic_id") else "unknown"},
                "recent_trace": {"status": "pending_readback" if local_complete else "not_checked"},
            },
            "writes_performed": [],
            "cloud_calls_performed": [],
            "console_url": AGENT_OBSERVE_CONSOLE_URL,
        },
        phase="existing_integration_diagnosis",
        status=(
            "completed"
            if local_complete and not permission_action
            else "blocked"
            if status == "blocked"
            else "pending"
        ),
        completed_steps=["检查 OneSuite 配置", "检查已启用 Agent", "检查 Hook 和服务状态"],
        current_step=("等待用户选择" if region_conflict else "判断是否复用现有接入"),
        next_action=next_action,
        expected_result="明确复用、修复或新接入路径，并避免重复创建资源。",
        requires_user_confirmation=region_conflict or bool(permission_action),
        error_code=error_code,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only diagnosis of an existing OneSuite integration")
    parser.add_argument("--region", help="Region explicitly requested by the user")
    parser.add_argument(
        "--integration",
        choices=ONESUITE_AGENT_INTEGRATIONS,
        default="agent",
        help="User-selected OneSuite Agent; defaults to auto-detect",
    )
    args = parser.parse_args()
    result = inspect_existing_integration(
        home=Path.home(),
        requested_region=args.region,
        environment_region=os.environ.get("CLS_DEFAULT_REGION"),
        requested_integration=args.integration,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["status"] in {"blocked", "needs_user_choice"}:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
