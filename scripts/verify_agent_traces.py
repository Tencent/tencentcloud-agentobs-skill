#!/usr/bin/env python3
"""Verify per-Agent trace IDs in one CLS Topic without printing log content."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agentobs_trace
import dsh_restart_gate
from progress import AGENT_OBSERVE_CONSOLE_URL, attach
from integration_catalog import (
    FRAMEWORK_SDK_INTEGRATIONS,
    ONESUITE_AGENT_INTEGRATIONS,
    onesuite_agent_ids,
)

TRACE_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$", re.IGNORECASE)


def parse_agent_trace(value: str) -> tuple[str, str]:
    if "=" not in value:
        raise ValueError("--agent-trace must use agent=traceID")
    agent, trace_id = (part.strip().lower() for part in value.split("=", 1))
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", agent):
        raise ValueError("Agent name contains unsupported characters")
    if not TRACE_ID_PATTERN.fullmatch(trace_id):
        raise ValueError("TraceID must be 32 hexadecimal characters")
    return agent, trace_id


def validate_agent_trace_set(
    integration: str,
    pairs: Dict[str, str],
    expected_agent_names: List[str] | None = None,
) -> None:
    if integration not in (*FRAMEWORK_SDK_INTEGRATIONS, *ONESUITE_AGENT_INTEGRATIONS, "dsh"):
        raise ValueError("Unsupported integration")
    inferred = (
        ["dsh"]
        if integration == "dsh"
        else [integration]
        if integration in FRAMEWORK_SDK_INTEGRATIONS
        else onesuite_agent_ids(integration)
    )
    expected = set(expected_agent_names or inferred)
    if not expected:
        raise ValueError(
            "Every Agent-class integration requires --expected-agent for each effective Agent"
        )
    provided = set(pairs)
    if provided != expected:
        missing = sorted(expected - provided)
        extra = sorted(provided - expected)
        raise ValueError(
            f"Trace inputs do not match effective Agents; missing={missing}, extra={extra}"
        )
    if len(set(pairs.values())) != len(pairs):
        raise ValueError("Each Agent must use a distinct TraceID")


def evaluate_trace_results(trace_id: str, results: List[Dict[str, Any]]) -> Dict[str, Any]:
    matching = [row for row in results if str(row.get("traceID", "")).lower() == trace_id]
    span_ids = {str(row.get("spanID", "")) for row in matching if row.get("spanID")}
    roots = [row for row in matching if not row.get("parentSpanID")]
    missing_parents = sorted(
        {
            str(row.get("parentSpanID"))
            for row in matching
            if row.get("parentSpanID") and str(row.get("parentSpanID")) not in span_ids
        }
    )
    verified = bool(matching and roots and not missing_parents)
    if not matching:
        error_code = "TRACE_NOT_ARRIVED"
        next_action = "检查 Flusher 和失败队列后重试。"
    elif missing_parents or not roots:
        error_code = "TRACE_PARENT_MISSING"
        next_action = "检查缺失父 Span，不能将不完整 Trace 判定为成功。"
    else:
        error_code = None
        next_action = None
    return {
        "verified": verified,
        "trace_id": trace_id,
        "span_count": len(matching),
        "root_span_count": len(roots),
        "missing_parent_span_ids": missing_parents,
        "error_code": error_code,
        "next_action": next_action,
    }


def attribute_value(row: Dict[str, Any], key: str) -> str | None:
    for container_key in ("attribute", "resource"):
        container = row.get(container_key)
        if isinstance(container, dict) and container.get(key) is not None:
            return str(container[key])
    return None


def span_kind(row: Dict[str, Any]) -> str:
    """CLS span kind; SDKs without a top-level spanKind column (e.g. Eino)
    only carry it as attribute gen_ai.span.kind."""
    value = row.get("spanKind") or attribute_value(row, "gen_ai.span.kind") or ""
    return str(value).lower()


def evaluate_dsh_identity(
    trace_id: str,
    rows: List[Dict[str, Any]],
    expected_service: str,
) -> Dict[str, Any]:
    matching = [row for row in rows if str(row.get("traceID", "")).lower() == trace_id]
    agent_rows = [
        row for row in matching if span_kind(row) == "agent"
    ]
    all_agent_type_values = [
        value
        for row in matching
        if (value := attribute_value(row, "gen_ai.agent.type")) is not None
    ]
    agent_type_match = bool(agent_rows) and all(
        attribute_value(row, "gen_ai.agent.type") == "deepseek-harness"
        for row in agent_rows
    ) and all(value == "deepseek-harness" for value in all_agent_type_values)

    service_mismatches: List[str] = []
    for row in matching:
        candidates = [
            str(value)
            for value in (
                row.get("service"),
                attribute_value(row, "service.name"),
            )
            if value not in (None, "")
        ]
        if not candidates or any(value != expected_service for value in candidates):
            service_mismatches.append(str(row.get("spanID") or "unknown"))

    span_kinds = {span_kind(row) for row in matching}
    required_kinds = {"entry", "agent", "step", "chat"}
    missing_kinds = sorted(required_kinds - span_kinds)
    children: Dict[str, List[Dict[str, Any]]] = {}
    for row in matching:
        children.setdefault(str(row.get("parentSpanID") or ""), []).append(row)
    structure_match = False
    for entry in matching:
        if span_kind(entry) != "entry" or entry.get("parentSpanID"):
            continue
        for agent in children.get(str(entry.get("spanID")), []):
            if span_kind(agent) != "agent":
                continue
            for step in children.get(str(agent.get("spanID")), []):
                if span_kind(step) != "step":
                    continue
                if any(
                    span_kind(chat) == "chat"
                    for chat in children.get(str(step.get("spanID")), [])
                ):
                    structure_match = True
                    break
            if structure_match:
                break
        if structure_match:
            break

    base = {
        "agent_type_match": agent_type_match,
        "service_match": not service_mismatches,
        "structure_match": structure_match,
        "service_mismatch_span_ids": service_mismatches,
        "missing_span_kinds": missing_kinds,
    }
    if not agent_type_match:
        return {
            **base,
            "verified": False,
            "error_code": "DSH_AGENT_TYPE_MISMATCH",
            "next_action": "确认 Agent Span 的 gen_ai.agent.type=deepseek-harness，且没有冲突值。",
        }
    if service_mismatches:
        return {
            **base,
            "verified": False,
            "error_code": "DSH_SERVICE_MISMATCH",
            "next_action": "确认每个 DSH Span 的 service 和 service.name 均等于目标应用名。",
        }
    if not structure_match:
        return {
            **base,
            "verified": False,
            "error_code": "DSH_TRACE_STRUCTURE_INVALID",
            "next_action": "生成父子顺序为 entry→agent→step→chat 的完整 DSH Trace。",
        }
    return {
        **base,
        "verified": True,
        "error_code": None,
        "next_action": None,
    }


def evaluate_framework_identity(
    trace_id: str,
    rows: List[Dict[str, Any]],
    integration: str,
    expected_service: str,
) -> Dict[str, Any]:
    matching = [row for row in rows if str(row.get("traceID", "")).lower() == trace_id]
    service_values: set[str] = set()
    service_mismatch_span_ids: List[str] = []
    for row in matching:
        candidates = [
            str(value)
            for value in (row.get("service"), attribute_value(row, "service.name"))
            if value not in (None, "")
        ]
        service_values.update(candidates)
        if candidates and any(value != expected_service for value in candidates):
            service_mismatch_span_ids.append(str(row.get("spanID") or "unknown"))

    span_kinds = {span_kind(row) for row in matching}
    observed_agent_types = {
        value
        for row in matching
        if (value := attribute_value(row, "gen_ai.agent.type")) is not None
    }
    expected_agent_types = {"springai-java": {"spring-ai"}, "eino-go": {"eino"}}.get(integration)
    agent_type_match = (
        bool(observed_agent_types) and observed_agent_types == expected_agent_types
        if expected_agent_types
        else True
    )
    required_kinds = (
        {"entry", "agent", "step", "chain", "chat"}
        if integration == "langchain"
        else {"entry", "agent", "step", "chat"}
        if integration in {"openai-agents", "agentscope-java", "springai-java", "pi-sdk"}
        else {"agent", "step", "chat"}
    )
    if integration == "python-agent":
        required_kinds = {"entry", "agent", "step", "chat"} if "agent" in span_kinds else {"chat"}
    missing_kinds = sorted(required_kinds - span_kinds)
    children: Dict[str, List[Dict[str, Any]]] = {}
    for row in matching:
        children.setdefault(str(row.get("parentSpanID") or ""), []).append(row)

    def has_agent_chain(agent: Dict[str, Any]) -> bool:
        for step in children.get(str(agent.get("spanID")), []):
            if span_kind(step) != "step":
                continue
            if any(
                span_kind(child) in {"chat", "tool"}
                for child in children.get(str(step.get("spanID")), [])
            ):
                return True
        return False

    structure_match = False
    if integration == "langchain":
        def has_langchain_step(step: Dict[str, Any]) -> bool:
            descendants = list(children.get(str(step.get("spanID")), []))
            saw_chain = False
            while descendants:
                child = descendants.pop()
                kind = span_kind(child)
                saw_chain = saw_chain or kind == "chain"
                if saw_chain and kind in {"chat", "tool"}:
                    return True
                descendants.extend(children.get(str(child.get("spanID")), []))
            return False

        for entry in matching:
            if span_kind(entry) != "entry" or entry.get("parentSpanID"):
                continue
            if any(
                span_kind(agent) == "agent"
                and any(
                    span_kind(step) == "step" and has_langchain_step(step)
                    for step in children.get(str(agent.get("spanID")), [])
                )
                for agent in children.get(str(entry.get("spanID")), [])
            ):
                structure_match = True
                break
    elif integration == "python-agent" and "agent" not in span_kinds:
        structure_match = "chat" in span_kinds
    elif integration == "python-agent":
        def has_step_descendant(agent: Dict[str, Any]) -> bool:
            for step in children.get(str(agent.get("spanID")), []):
                if span_kind(step) != "step":
                    continue
                pending = list(children.get(str(step.get("spanID")), []))
                while pending:
                    child = pending.pop()
                    if span_kind(child) in {"chat", "tool"}:
                        return True
                    pending.extend(children.get(str(child.get("spanID")), []))
            return False

        structure_match = any(
            span_kind(entry) == "entry"
            and not entry.get("parentSpanID")
            and any(
                span_kind(agent) == "agent" and has_step_descendant(agent)
                for agent in children.get(str(entry.get("spanID")), [])
            )
            for entry in matching
        )
    elif integration in {"openai-agents", "agentscope-java", "springai-java"}:
        for entry in matching:
            if span_kind(entry) != "entry" or entry.get("parentSpanID"):
                continue
            if any(
                span_kind(agent) == "agent" and has_agent_chain(agent)
                for agent in children.get(str(entry.get("spanID")), [])
            ):
                structure_match = True
                break
    else:
        structure_match = any(
            span_kind(agent) == "agent" and has_agent_chain(agent)
            for agent in matching
        )

    base = {
        "service_match": bool(service_values) and not service_mismatch_span_ids,
        "observed_services": sorted(service_values),
        "service_mismatch_span_ids": service_mismatch_span_ids,
        "structure_match": structure_match,
        "missing_span_kinds": missing_kinds,
        "agent_type_match": agent_type_match,
        "observed_agent_types": sorted(observed_agent_types),
    }
    if not service_values or service_mismatch_span_ids:
        return {
            **base,
            "verified": False,
            "error_code": "FRAMEWORK_SERVICE_MISMATCH",
            "next_action": "确认托管初始化中的 CLS_SERVICE_NAME 与目标 Agent 应用一致。",
        }
    if not agent_type_match:
        return {
            **base,
            "verified": False,
            "error_code": "FRAMEWORK_AGENT_TYPE_MISMATCH",
            "next_action": (
                "确认 Eino Trace 的 gen_ai.agent.type=eino（Config.AgentType 未被改写），且没有其他冲突值。"
                if integration == "eino-go"
                else "确认 Spring AI Trace 的 gen_ai.agent.type=spring-ai，且没有其他冲突值。"
            ),
        }
    if not structure_match:
        expected = "entry→agent→step→chain→chat/tool" if integration == "langchain" else "entry→agent→step→chat/tool" if integration in {"openai-agents", "agentscope-java", "springai-java", "python-agent", "pi-sdk"} else "agent→step→chat/tool"
        return {
            **base,
            "verified": False,
            "error_code": "FRAMEWORK_TRACE_STRUCTURE_INVALID",
            "next_action": f"生成父子顺序为 {expected} 的真实 Agent Trace。",
        }
    return {**base, "verified": True, "error_code": None, "next_action": None}


def evaluate_search_response(
    trace_id: str,
    response: Dict[str, Any],
    expected_service: str | None = None,
    expected_agent_type: str | None = None,
    not_before_ms: int | None = None,
    framework_integration: str | None = None,
) -> Dict[str, Any]:
    if response.get("ResultsTruncated") is True:
        return {
            "verified": False,
            "trace_id": trace_id,
            "span_count": len(response.get("Results", [])),
            "root_span_count": 0,
            "missing_parent_span_ids": [],
            "error_code": "TRACE_RESULT_TRUNCATED",
            "next_action": "扩大安全上限并重新读取完整 Describe API 查询结果。",
        }
    rows = response.get("Results", [])
    if not isinstance(rows, list):
        rows = []
    try:
        normalized = agentobs_trace.normalize_trace_results(rows)
    except agentobs_trace.TraceResultParseError as exc:
        return {
            "verified": False,
            "trace_id": trace_id,
            "span_count": 0,
            "root_span_count": 0,
            "missing_parent_span_ids": [],
            "error_code": exc.error_code,
            "next_action": "保存脱敏结构摘要并停止验证。",
            "diagnosis": str(exc),
        }
    report = evaluate_trace_results(trace_id, normalized)
    if expected_agent_type is not None and report["verified"]:
        matching = [
            row for row in normalized
            if str(row.get("traceID", "")).lower() == trace_id
        ]
        observed_types = {
            value
            for row in matching
            if (value := attribute_value(row, "gen_ai.agent.type")) is not None
        }
        if expected_agent_type not in observed_types or any(
            value != expected_agent_type for value in observed_types
        ):
            report.update(
                {
                    "verified": False,
                    "error_code": "AGENT_TYPE_MISMATCH",
                    "next_action": "确认本次 Trace 来自所选 Agent，而不是同一 Topic 中的其他客户端。",
                    "expected_agent_type": expected_agent_type,
                    "observed_agent_types": sorted(observed_types),
                }
            )
    if not_before_ms is not None and report["verified"]:
        matching_times = [
            row.get("Time")
            for row in normalized
            if str(row.get("traceID", "")).lower() == trace_id
        ]
        if not matching_times or any(
            not isinstance(value, (int, float)) or int(value) <= not_before_ms
            for value in matching_times
        ):
            report.update(
                {
                    "verified": False,
                    "error_code": "TRACE_PREDATES_INSTALLATION",
                    "next_action": "重启后生成新的无敏感测试 Trace，再重新验证。",
                }
            )
    if expected_service is not None and report["verified"]:
        identity = (
            evaluate_framework_identity(
                trace_id,
                normalized,
                framework_integration,
                expected_service,
            )
            if framework_integration in FRAMEWORK_SDK_INTEGRATIONS
            else evaluate_dsh_identity(trace_id, normalized, expected_service)
        )
        report.update(
            {
                "verified": identity["verified"],
                "error_code": identity["error_code"],
                "next_action": identity["next_action"],
                "service_match": identity["service_match"],
                "structure_match": identity["structure_match"],
                "service_mismatch_span_ids": identity["service_mismatch_span_ids"],
                "missing_span_kinds": identity["missing_span_kinds"],
            }
        )
        if "agent_type_match" in identity:
            report["agent_type_match"] = identity["agent_type_match"]
        if "observed_services" in identity:
            report["observed_services"] = identity["observed_services"]
        if "agent_type_match" in identity:
            report["agent_type_match"] = identity["agent_type_match"]
        if "observed_agent_types" in identity:
            report["observed_agent_types"] = identity["observed_agent_types"]
    return report


def verify_dsh_restart_gate(
    restart_state_file: str,
    detector: str,
    user_confirmed_restart: bool,
    not_before_ms: int,
) -> Dict[str, Any]:
    state_path = Path(restart_state_file).expanduser().absolute()
    detector_path = Path(detector).expanduser().absolute()
    state = dsh_restart_gate.read_state(state_path)
    installed_at_ms = state.get("installed_at_ms")
    if not isinstance(installed_at_ms, int) or installed_at_ms != not_before_ms:
        raise RuntimeError(
            "DSH_RESTART_STATE_MISMATCH: --not-before-ms must match the installation-bound restart state"
        )
    result = dsh_restart_gate.check_gate(
        detector_path,
        state_path,
        user_confirmed_restart=user_confirmed_restart,
    )
    if (
        result.get("status") not in dsh_restart_gate.SUCCESS_STATUSES
        or result.get("restart_verified") is not True
        or result.get("runtime_credentials_verified") is not True
    ):
        error_code = str(result.get("error_code") or "DSH_RESTART_GATE_NOT_VERIFIED")
        raise RuntimeError(
            f"{error_code}: DSH restart/runtime credentials must be verified before Describe API"
        )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify Agent and framework SDK traces")
    parser.add_argument(
        "--integration",
        choices=(*FRAMEWORK_SDK_INTEGRATIONS, *ONESUITE_AGENT_INTEGRATIONS, "dsh"),
        required=True,
    )
    parser.add_argument("--topic", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument(
        "--expected-agent",
        action="append",
        help="Required for every Agent-class integration; repeat every effective Agent name",
    )
    parser.add_argument("--agent-trace", action="append", required=True)
    parser.add_argument(
        "--expected-service",
        help="Required for DSH and framework SDKs; target CLS application/service name",
    )
    parser.add_argument(
        "--not-before-ms",
        type=int,
        help="Required for DSH and framework SDKs; installation/configuration time in milliseconds",
    )
    parser.add_argument(
        "--restart-state-file",
        help="Required for DSH; installation-bound restart state to verify before CLS query",
    )
    parser.add_argument(
        "--restart-detector",
        default=str(Path(__file__).with_name("detect-dsh.sh")),
        help="DSH detector used by the restart gate",
    )
    parser.add_argument(
        "--user-confirmed-restart",
        action="store_true",
        help="Use only for the manual-restart path after explicit user confirmation",
    )
    parser.add_argument("--from", dest="from_time", default="2h ago")
    parser.add_argument("--to", dest="to_time", default="now")
    args = parser.parse_args()

    try:
        topic_id = agentobs_trace.validate_topic_id(args.topic)
        region = agentobs_trace.resolve_region(args.region)
        pairs = dict(parse_agent_trace(value) for value in args.agent_trace)
        from_ms = agentobs_trace.parse_time(args.from_time)
        to_ms = agentobs_trace.parse_time(args.to_time)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if from_ms >= to_ms:
        raise SystemExit("--from must be earlier than --to")
    if args.integration in (*FRAMEWORK_SDK_INTEGRATIONS, "dsh") and not args.expected_service:
        raise SystemExit("DSH and framework SDK integrations require --expected-service")
    if args.integration in (*FRAMEWORK_SDK_INTEGRATIONS, "dsh") and args.not_before_ms is None:
        raise SystemExit("DSH and framework SDK integrations require --not-before-ms")
    if args.integration == "dsh" and not args.restart_state_file:
        raise SystemExit("--integration=dsh requires --restart-state-file")
    if args.integration not in (*FRAMEWORK_SDK_INTEGRATIONS, "dsh") and args.expected_service:
        raise SystemExit("--expected-service is only valid for DSH or framework SDKs")
    if args.integration not in (*FRAMEWORK_SDK_INTEGRATIONS, "dsh") and args.not_before_ms is not None:
        raise SystemExit("--not-before-ms is only valid for DSH or framework SDKs")
    if args.integration != "dsh" and args.restart_state_file:
        raise SystemExit("--restart-state-file is only valid for --integration=dsh")
    if args.integration != "dsh" and args.user_confirmed_restart:
        raise SystemExit("--user-confirmed-restart is only valid for --integration=dsh")

    if args.integration == "dsh":
        try:
            verify_dsh_restart_gate(
                args.restart_state_file,
                args.restart_detector,
                args.user_confirmed_restart,
                args.not_before_ms,
            )
        except RuntimeError as exc:
            raise SystemExit(str(exc)) from exc

    try:
        expected_names = [
            parse_agent_trace(f"{name}={'0' * 32}")[0]
            for name in (args.expected_agent or [])
        ]
        validate_agent_trace_set(args.integration, pairs, expected_names)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    required_agents = set(pairs)
    reports: Dict[str, Any] = {}
    for agent, trace_id in pairs.items():
        query = f'traceID:"{trace_id}"'
        response = agentobs_trace.query_trace_spans(
            topic_id,
            region,
            query,
            from_ms,
            to_ms,
            5000 if args.integration in (*FRAMEWORK_SDK_INTEGRATIONS, "dsh") else 1000,
            integration=args.integration,
        )
        reports[agent] = evaluate_search_response(
            trace_id,
            response,
            expected_agent_type=(
                agent
                if args.integration not in (*FRAMEWORK_SDK_INTEGRATIONS, "dsh")
                else None
            ),
            expected_service=(
                args.expected_service
                if args.integration in (*FRAMEWORK_SDK_INTEGRATIONS, "dsh")
                else None
            ),
            not_before_ms=args.not_before_ms,
            framework_integration=(
                args.integration if args.integration in FRAMEWORK_SDK_INTEGRATIONS else None
            ),
        )

    verified = bool(required_agents) and all(report["verified"] for report in reports.values())
    first_error = next(
        (report.get("error_code") for report in reports.values() if report.get("error_code")),
        None,
    )
    payload = attach({
        "status": "verified" if verified else "failed",
        "error_code": first_error,
        "topic_id": topic_id,
        "same_topic": True,
        "agents": reports,
        "credentials_exposed": False,
        "log_content_exposed": False,
        "console_url": AGENT_OBSERVE_CONSOLE_URL,
    }, phase="trace_verification",
    status="verified" if verified else "blocked",
    completed_steps=["执行 Describe API 查询", "解析 Trace 结构"],
    current_step=None if verified else "定位 Trace 验证失败原因",
    next_action=None if verified else "根据 agents 中的 error_code 和 next_action 处理后重新验证。",
    expected_result="每个目标 Agent 都有同一 Topic 中的完整 Trace" if not verified else "Trace 已到达且父子关系验证通过",
    error_code=first_error,
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if not verified:
        raise SystemExit(6)


if __name__ == "__main__":
    main()
