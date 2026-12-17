#!/usr/bin/env python3
"""Query Tencent Cloud AgentObs via the Describe* APIs.

`query_trace_spans()` is the shared entry used by the verify scripts and the
AgentObs query CLI; it is backed by DescribeTraces / DescribeSpans / DescribeSessions.

Returns rows shaped like trace records (traceID / spanID / parentSpanID /
name / start / end / duration / statusCode / attribute / resource ...).
"""
from __future__ import annotations

import json
import os
import time
import urllib.request
import base64
import hashlib
import hmac
import http.client
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from credential_compat import resolve_credential_pair

SERVICE = "cls"
VERSION = "2020-10-16"
DEFAULT_REGION = "ap-beijing"

# 云 API 对外端点
ENDPOINT = os.environ.get("AGENTOBS_ENDPOINT", "cls.tencentcloudapi.com")

REGION_PATTERN = __import__("re").compile(r"^[a-z]{2}-[a-z0-9-]+$")
TOPIC_ID_PATTERN = __import__("re").compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", __import__("re").I
)


class AgentObsQueryError(RuntimeError):
    """Raised when the Describe* API returns an error."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


# ---------------------------------------------------------------- 凭证
def _resolve_cred(integration: Optional[str] = None):
    sid, skey, _source = resolve_credential_pair(integration)
    return sid, skey


# ---------------------------------------------------------------- TC3 签名
def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _invoke(
    action: str,
    payload: Dict[str, Any],
    region: str,
    endpoint: str,
    integration: Optional[str] = None,
    timeout: int = 30,
) -> Dict[str, Any]:
    sid, skey = _resolve_cred(integration)
    ts = int(time.time())
    date = time.strftime("%Y-%m-%d", time.gmtime(ts))
    ct = "application/json; charset=utf-8"
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    hashed = hashlib.sha256(body.encode("utf-8")).hexdigest()
    canonical = (
        f"POST\n/\n\ncontent-type:{ct}\nhost:{endpoint}\n"
        f"x-tc-action:{action.lower()}\n\ncontent-type;host;x-tc-action\n{hashed}"
    )
    scope = f"{date}/{SERVICE}/tc3_request"
    sts = (
        f"TC3-HMAC-SHA256\n{ts}\n{scope}\n"
        f"{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"
    )
    k = ("TC3" + skey).encode("utf-8")
    k = _sign(k, date)
    k = _sign(k, SERVICE)
    k = _sign(k, "tc3_request")
    headers = {
        "Authorization": (
            f"TC3-HMAC-SHA256 Credential={sid}/{scope}, "
            f"SignedHeaders=content-type;host;x-tc-action, "
            f"Signature={_sign(k, sts).hex()}"
        ),
        "Content-Type": ct,
        "Date": time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(ts)),
        "X-TC-Action": action,
        "X-TC-Timestamp": str(ts),
        "X-TC-Version": VERSION,
        "X-TC-Region": region,
    }
    conn = http.client.HTTPSConnection(endpoint, timeout=timeout)
    try:
        conn.request("POST", "/", body=body.encode("utf-8"), headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
    finally:
        conn.close()
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        raise AgentObsQueryError("InvalidResponse", raw[:300].decode("utf-8", "replace"))
    result = data.get("Response", data)
    if "Error" in result:
        err = result["Error"]
        raise AgentObsQueryError(err.get("Code", "Unknown"), err.get("Message", ""))
    return result


def _endpoint_for(region: str) -> str:
    """对外端点（所有地域统一走 cls.tencentcloudapi.com）。"""
    return ENDPOINT


# ---------------------------------------------------------------- 辅助
def parse_time(time_str: str) -> int:
    """解析 '2h ago' / 毫秒 / '2026-12-14 10:00'，失败抛 ValueError（verify 脚本约定）。"""
    from datetime import datetime, timedelta
    import re as _re
    text = str(time_str).strip()
    if text == "now":
        return int(time.time() * 1000)
    if text.isdigit():
        return int(text)
    m = _re.match(r"^(\d+)\s*(s|sec|seconds?|m|min|minutes?|h|hours?|d|days?|w|weeks?)\s*ago$", text, _re.I)
    if m:
        v = int(m.group(1)); u = m.group(2).lower()[0]
        delta = {"s": timedelta(seconds=v), "m": timedelta(minutes=v), "h": timedelta(hours=v),
                 "d": timedelta(days=v), "w": timedelta(weeks=v)}[u]
        return int((datetime.now() - delta).timestamp() * 1000)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return int(datetime.strptime(text, fmt).timestamp() * 1000)
        except ValueError:
            continue
    raise ValueError(f"Unable to parse time: {time_str}")


def resolve_region(prompt_region: Optional[str]) -> str:
    supplied = (prompt_region or "").strip().lower()
    configured = os.environ.get("CLS_DEFAULT_REGION", "").strip().lower()
    region = supplied or configured
    if not REGION_PATTERN.fullmatch(region):
        raise ValueError("Invalid Region format")
    return region


class TraceResultParseError(ValueError):
    error_code = "TRACE_RESULT_PARSE_FAILED"


def normalize_trace_results(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """行已是扁平结构（attribute/resource 已解码），原样返回拷贝。"""
    out: List[Dict[str, Any]] = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise TraceResultParseError(f"Result row {i}: not an object")
        out.append(dict(row))
    return out


def validate_region(region: Optional[str]) -> str:
    value = (region or "").strip().lower()
    if not REGION_PATTERN.fullmatch(value):
        raise ValueError("Invalid CLS Region format")
    return value


def validate_topic_id(topic_id: str) -> str:
    value = (topic_id or "").strip()
    if not TOPIC_ID_PATTERN.fullmatch(value):
        raise ValueError("CLS TopicId must be a UUID")
    return value


def resolve_application_id(
    topic_id: str, region: str, integration: Optional[str] = None
) -> str:
    """用 DescribeAgentApplications 把 TopicId 反查成 ApplicationId。"""
    topic_id = validate_topic_id(topic_id)
    endpoint = _endpoint_for(region)
    offset = 0
    limit = 100
    while True:
        payload: Dict[str, Any] = {"Limit": limit, "Offset": offset}
        try:
            resp = _invoke("DescribeAgentApplications", payload, region, endpoint, integration)
        except AgentObsQueryError as exc:
            raise AgentObsQueryError(
                exc.code,
                f"{exc.message}（DescribeAgentApplications 在 {region}/{endpoint} 不可用）",
            ) from exc
        infos = resp.get("Infos") or []
        for app in infos:
            for topic in app.get("LogTopics") or []:
                if topic.get("TopicId") == topic_id:
                    return app.get("ApplicationId")
        total = resp.get("Total")
        if not infos or (total is not None and offset + len(infos) >= total):
            break
        offset += len(infos)
    raise AgentObsQueryError(
        "ApplicationNotFound",
        f"没有找到使用 TopicId={topic_id} 的 Agent 应用（region={region}）",
    )


def _split_message(value: Any) -> List[Dict[str, Any]]:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else []
        except (TypeError, json.JSONDecodeError):
            return []
    return []


def _row_from_span_json(span_json: Dict[str, Any], span_item: Dict[str, Any]) -> Dict[str, Any]:
    """把 DescribeSpan 的 SpanJson 转成扁平 Trace 行结构。"""
    row: Dict[str, Any] = dict(span_json)

    def _decode_maybe(value: Any) -> Any:
        if isinstance(value, str):
            try:
                return json.loads(value)
            except (TypeError, json.JSONDecodeError):
                return value
        return value

    attr = _decode_maybe(row.get("attribute"))
    res = _decode_maybe(row.get("resource"))
    if isinstance(attr, dict):
        row["attribute"] = attr
    if isinstance(res, dict):
        row["resource"] = res
    # name→spanName, kind→spanKind 供下游使用
    row.setdefault("spanKind", (attr or {}).get("gen_ai.span.kind") if isinstance(attr, dict) else None)
    service = None
    if isinstance(res, dict):
        service = res.get("service.name")
    if service:
        row["service"] = service
    # 时间单位：SpanJson 里是纳秒字符串，转毫秒 int
    for ns_key, ms_key in (("start", "startMs"), ("end", "endMs")):
        try:
            row[ms_key] = int(float(row.get(ns_key, 0)) / 1_000_000)
        except (TypeError, ValueError):
            row[ms_key] = 0
    # Time 字段（毫秒）——verify 脚本用来判断 Trace 是否晚于安装时间
    row["Time"] = row.get("startMs", 0)
    if span_item.get("Derived"):
        row["derived"] = span_item["Derived"]
    return row


def _fetch_span_details(
    app_id: str,
    span_ids: List[str],
    region: str,
    integration: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """批量调 DescribeSpan（每批最多 10 个），返回 SpanJson 列表。"""
    endpoint = _endpoint_for(region)
    out: List[Dict[str, Any]] = []
    for i in range(0, len(span_ids), 10):
        batch = span_ids[i : i + 10]
        resp = _invoke(
            "DescribeSpan",
            {"ApplicationId": app_id, "SpanIds": batch},
            region,
            endpoint,
            integration,
        )
        for item in resp.get("Spans") or []:
            sj = item.get("SpanJson")
            if isinstance(sj, str):
                try:
                    sj = json.loads(sj)
                except json.JSONDecodeError:
                    continue
            if isinstance(sj, dict):
                out.append(_row_from_span_json(sj, item))
    return out


def _fetch_trace_ids_by_range(
    app_id: str,
    from_ms: int,
    to_ms: int,
    limit: int,
    region: str,
    integration: Optional[str] = None,
) -> List[str]:
    endpoint = _endpoint_for(region)
    ids: List[str] = []
    offset = 0
    page = min(limit, 100)
    while len(ids) < limit:
        try:
            resp = _invoke(
                "DescribeTraces",
                {
                    "ApplicationId": app_id,
                    "From": from_ms,
                    "To": to_ms,
                    "Limit": page,
                    "Offset": offset,
                },
                region,
                endpoint,
                integration,
            )
        except AgentObsQueryError as exc:
            if exc.code == "InternalError" and offset == 0 and page > 10:
                page = 10
                continue
            raise
        batch = resp.get("Traces") or []
        for t in batch:
            tid = t.get("TraceId")
            if tid:
                ids.append(tid)
        if len(batch) < page:
            break
        offset += page
    return ids[:limit]


def query_trace_spans(
    topic_id: str,
    region: str,
    query: str,
    from_time: int,
    to_time: int,
    limit: int,
    temporary_credential: bool = False,
    integration: Optional[str] = None,
) -> Dict[str, Any]:
    """Trace 查询入口：底层走 Describe*。

    目前只支持按 TraceId 精确查询（`traceID:"..."`）和时间范围两种模式。
    """
    region = validate_region(region)
    topic_id = validate_topic_id(topic_id)
    app_id = resolve_application_id(topic_id, region, integration)

    import re as _re

    m = _re.search(r'traceID:"([0-9a-fA-F]{32})"', query or "")
    if m:
        tid = m.group(1).lower()
        endpoint = _endpoint_for(region)
        # 用 TraceId filter 拉 Span 列表，再批量补详情
        try:
            resp = _invoke(
                "DescribeSpans",
                {
                    "ApplicationId": app_id,
                    "Filters": [{"Name": "TraceId", "Op": "EQ", "Values": [tid]}],
                    "Limit": min(limit, 100),
                },
                region,
                endpoint,
                integration,
            )
        except AgentObsQueryError as exc:
            raise AgentObsQueryError(exc.code, exc.message) from exc
        rows = resp.get("Spans") or []
        span_ids = [r.get("SpanId") for r in rows if r.get("SpanId")]
        detailed = _fetch_span_details(app_id, span_ids, region, integration)
        return {"Results": detailed, "RequestId": resp.get("RequestId"), "TopicId": topic_id}

    # 时间范围模式：先取 Trace 列表，再逐个 Trace 取 Span
    ids = _fetch_trace_ids_by_range(app_id, from_time, to_time, limit, region, integration)
    results: List[Dict[str, Any]] = []
    for tid in ids:
        endpoint = _endpoint_for(region)
        resp = _invoke(
            "DescribeSpans",
            {
                "ApplicationId": app_id,
                "Filters": [{"Name": "TraceId", "Op": "EQ", "Values": [tid]}],
                "Limit": 100,
            },
            region,
            endpoint,
            integration,
        )
        span_ids = [r.get("SpanId") for r in (resp.get("Spans") or []) if r.get("SpanId")]
        if len(span_ids) > 100:
            # 超过单页上限时按时间范围兜底
            pass
        results.extend(_fetch_span_details(app_id, span_ids, region, integration))
        if len(results) >= limit:
            break
    return {"Results": results[:limit], "TopicId": topic_id}


def query_traces(app_id: str, region: str, from_ms: int, to_ms: int, limit: int = 20, **kwargs):
    """分析用：直接按 ApplicationId 查 Trace 列表。"""
    endpoint = _endpoint_for(region)
    return _invoke(
        "DescribeTraces",
        {"ApplicationId": app_id, "From": from_ms, "To": to_ms, "Limit": min(limit, 100)},
        region,
        endpoint,
        kwargs.get("integration"),
    )
