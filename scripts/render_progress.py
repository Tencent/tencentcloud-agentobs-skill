#!/usr/bin/env python3
"""Render script JSON as a short, user-facing progress card."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable


PHASE_LABELS = {
    "target_discovery": "目标识别",
    "existing_integration_discovery": "已有接入识别",
    "existing_integration_diagnosis": "已有接入检查",
    "analysis_discovery": "分析范围识别",
    "environment_preflight": "接入前检查",
    "credential_validation": "腾讯云身份检查",
    "cls_resource_provisioning": "CLS 资源准备",
    "onesuite_installation": "本机接入",
    "onesuite_agent_selection": "选择接入的 Agent",
    "trace_verification": "真实 Trace 验证",
}


def _items(value: Any) -> list[str]:
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    if isinstance(value, Iterable) and not isinstance(value, (dict, bytes, str)):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _first(*values: Any) -> str | None:
    for value in values:
        items = _items(value)
        if items:
            return items[0]
    return None


def render_result(payload: Dict[str, Any]) -> str:
    progress = payload.get("progress") if isinstance(payload.get("progress"), dict) else {}
    phase = str(progress.get("phase") or payload.get("phase") or "current_task")
    title = PHASE_LABELS.get(phase, phase.replace("_", " "))
    completed = _items(progress.get("completed_steps")) or ["已读取当前状态"]
    status = str(payload.get("status") or progress.get("status") or "处理中")

    user_action = _first(
        payload.get("user_question"),
        payload.get("permission_action"),
        payload.get("user_actions"),
    )
    requires_confirmation = bool(progress.get("requires_user_confirmation"))
    if not user_action:
        user_action = "确认是否继续。" if requires_confirmation else "你无需执行操作。"

    skill_action = _first(
        payload.get("skill_actions_after_confirmation"),
        progress.get("next_action"),
    ) or "继续当前检查并返回结果。"
    expected = str(progress.get("expected_result") or "明确当前状态和下一步。")

    lines = [f"当前阶段：{title}", "", "已完成："]
    lines.extend(f"- {item}" for item in completed)
    lines.extend(
        [
            "",
            f"当前状态：{status}",
            "",
            f"你现在只需要：{user_action}",
            "",
            f"你完成后，我会：{skill_action}",
            "",
            f"完成标准：{expected}",
        ]
    )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Render Tencent Cloud Agent Observability Skill progress JSON")
    parser.add_argument("--input", help="JSON file; stdin is used when omitted")
    args = parser.parse_args()
    raw = Path(args.input).read_text(encoding="utf-8") if args.input else sys.stdin.read()
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise SystemExit("Progress input must be a JSON object")
    print(render_result(payload))


if __name__ == "__main__":
    main()
