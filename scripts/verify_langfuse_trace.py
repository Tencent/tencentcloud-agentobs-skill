#!/usr/bin/env python3
"""Verify a Langfuse/OTel Trace in a CLS Trace Topic."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agentobs_trace
from progress import AGENT_OBSERVE_CONSOLE_URL, attach

TRACE_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$", re.IGNORECASE)
EXIT_FAILED = 6


def attr(row: dict[str, Any], key: str) -> str | None:
    for container_key in ("attribute", "resource"):
        container = row.get(container_key)
        if isinstance(container, dict) and container.get(key) is not None:
            return str(container[key])
    return None


def verify_rows(trace_id: str, rows: list[dict[str, Any]], service_name: str | None) -> dict[str, Any]:
    matching = [row for row in rows if str(row.get("traceID", "")).lower() == trace_id]
    span_ids = {str(row.get("spanID")) for row in matching if row.get("spanID")}
    roots = [row for row in matching if not row.get("parentSpanID")]
    missing_parents = sorted(
        {
            str(row.get("parentSpanID"))
            for row in matching
            if row.get("parentSpanID") and str(row.get("parentSpanID")) not in span_ids
        }
    )
    service_mismatches: list[str] = []
    if service_name:
        for row in matching:
            values = [
                str(value)
                for value in (row.get("service"), attr(row, "service.name"))
                if value not in (None, "")
            ]
            if values and any(value != service_name for value in values):
                service_mismatches.append(str(row.get("spanID") or "unknown"))
    verified = bool(matching and roots and not missing_parents and not service_mismatches)
    if not matching:
        error_code = "TRACE_NOT_ARRIVED"
        next_action = "确认测试调用已执行、程序已 flush/shutdown，并检查 TopicID、Region 和 Endpoint。"
    elif missing_parents:
        error_code = "TRACE_PARENT_MISSING"
        next_action = "检查 instrumentation 初始化顺序和父子 Span 传播，不要将不完整 Trace 判定为成功。"
    elif not roots:
        error_code = "TRACE_ROOT_MISSING"
        next_action = "检查是否创建了根 Span，并在退出前完成 flush/shutdown。"
    elif service_mismatches:
        error_code = "TRACE_SERVICE_MISMATCH"
        next_action = "检查 service.name 是否与 Agent 可观测应用名称一致。"
    else:
        error_code = None
        next_action = None
    return {
        "verified": verified,
        "trace_id": trace_id,
        "span_count": len(matching),
        "root_span_count": len(roots),
        "missing_parent_span_ids": missing_parents,
        "service_mismatch_span_ids": service_mismatches,
        "error_code": error_code,
        "next_action": next_action,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify a Langfuse Trace in CLS")
    parser.add_argument("--topic", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--trace-id", required=True)
    parser.add_argument("--service-name")
    parser.add_argument("--from", dest="from_time", default="2h ago")
    parser.add_argument("--to", dest="to_time", default="now")
    args = parser.parse_args()

    if not TRACE_ID_PATTERN.fullmatch(args.trace_id):
        raise SystemExit("TraceID must be 32 hexadecimal characters")
    try:
        topic_id = agentobs_trace.validate_topic_id(args.topic)
        region = agentobs_trace.resolve_region(args.region)
        from_ms = agentobs_trace.parse_time(args.from_time)
        to_ms = agentobs_trace.parse_time(args.to_time)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if from_ms >= to_ms:
        raise SystemExit("--from must be earlier than --to")

    response = agentobs_trace.query_trace_spans(
        topic_id,
        region,
        f'traceID:"{args.trace_id.lower()}"',
        from_ms,
        to_ms,
        2000,
        integration="langfuse",
    )
    if response.get("ResultsTruncated") is True:
        report = {
            "verified": False,
            "trace_id": args.trace_id.lower(),
            "span_count": len(response.get("Results", [])),
            "error_code": "TRACE_RESULT_TRUNCATED",
            "next_action": "缩小时间范围或提高安全分页上限后重新验证。",
        }
    else:
        try:
            rows = agentobs_trace.normalize_trace_results(response.get("Results", []))
        except agentobs_trace.TraceResultParseError as exc:
            report = {
                "verified": False,
                "trace_id": args.trace_id.lower(),
                "span_count": 0,
                "error_code": exc.error_code,
                "diagnosis": str(exc),
                "next_action": "保留脱敏结构摘要并检查 OTLP/CLS 字段格式。",
            }
        else:
            report = verify_rows(args.trace_id.lower(), rows, args.service_name)

    verified = report["verified"] is True
    payload = attach(
        {
            "status": "verified" if verified else "failed",
            "phase": "langfuse_trace_verification",
            "region": region,
            "topic_id": topic_id,
            "trace": report,
            "credentials_exposed": False,
            "log_content_exposed": False,
            "console_url": AGENT_OBSERVE_CONSOLE_URL,
        },
        phase="langfuse_trace_verification",
        status="verified" if verified else "blocked",
        completed_steps=["执行 AgentObs Describe API Trace 查询", "解析并检查 Trace Span 结构" if report.get("span_count") else "执行 AgentObs Describe API Trace 查询"],
        current_step=None if verified else "定位 Trace 未通过验证的原因",
        next_action=None if verified else report.get("next_action"),
        expected_result="查询到完整 Trace，包含根 Span，所有父 Span 可解析，且 service.name 匹配" if not verified else "Trace 已到达 CLS 且结构验证通过",
        error_code=report.get("error_code"),
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if not verified:
        raise SystemExit(EXIT_FAILED)


if __name__ == "__main__":
    main()
