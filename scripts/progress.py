#!/usr/bin/env python3
"""Shared progress contract for Tencent Cloud Agent Observability Skill workflows."""

from __future__ import annotations

from typing import Any, Iterable, Mapping

CONTRACT_VERSION = "1.0"
AGENT_OBSERVE_CONSOLE_URL = "https://console.cloud.tencent.com/cls/agent/observe"


def progress(
    *,
    phase: str,
    status: str,
    completed_steps: Iterable[str] = (),
    current_step: str | None = None,
    next_action: str | None = None,
    expected_result: str | None = None,
    requires_user_confirmation: bool = False,
    error_code: str | None = None,
) -> dict[str, Any]:
    """Build the common machine-readable and user-readable progress object."""
    return {
        "contract_version": CONTRACT_VERSION,
        "phase": phase,
        "status": status,
        "completed_steps": list(completed_steps),
        "current_step": current_step,
        "next_action": next_action,
        "expected_result": expected_result,
        "requires_user_confirmation": requires_user_confirmation,
        "error_code": error_code,
    }


def attach(payload: Mapping[str, Any], **kwargs: Any) -> dict[str, Any]:
    """Return a payload with the shared progress object attached."""
    result = dict(payload)
    result["progress"] = progress(**kwargs)
    return result
