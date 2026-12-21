#!/usr/bin/env python3
"""Query Tencent Cloud CLS SearchLog without exposing credentials."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
from credential_compat import resolve_credential_pair
from integration_catalog import ALL_INTEGRATIONS

STRONG_SENSITIVE_WORDS = {
    "prompt",
    "completion",
    "content",
    "message",
    "messages",
    "argument",
    "arguments",
    "rawlog",
    "requestbody",
    "responsebody",
}
DIRECTIONAL_SENSITIVE_WORDS = {"input", "output"}
OPAQUE_JSON_KEYS = {"attribute", "resource", "logjson"}
TRACE_FIELDS = (
    "spanKind",
    "traceID",
    "spanID",
    "parentSpanID",
    "sessionID",
    "agentID",
    "parentAgentID",
    "stepID",
    "name",
    "kind",
    "start",
    "end",
    "duration",
    "statusCode",
    "statusMessage",
    "service",
    "attribute",
    "resource",
)
CLS_METADATA_FIELDS = ("Time", "TopicId", "PkgId", "PkgLogId")
REGION_PATTERN = re.compile(r"^[a-z]{2}-[a-z0-9-]+$")
TOPIC_ID_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


def parse_time(time_str: str) -> int:
    time_str = time_str.strip()
    if time_str == "now":
        return int(time.time() * 1000)
    if time_str.isdigit():
        return int(time_str)

    pattern = r"^(\d+)\s*(s|sec|seconds?|m|min|minutes?|h|hours?|d|days?|w|weeks?)\s*ago$"
    match = re.match(pattern, time_str, re.IGNORECASE)
    if match:
        value = int(match.group(1))
        unit = match.group(2).lower()
        if unit.startswith("s"):
            delta = timedelta(seconds=value)
        elif unit.startswith("m"):
            delta = timedelta(minutes=value)
        elif unit.startswith("h"):
            delta = timedelta(hours=value)
        elif unit.startswith("d"):
            delta = timedelta(days=value)
        else:
            delta = timedelta(weeks=value)
        return int((datetime.now() - delta).timestamp() * 1000)

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return int(datetime.strptime(time_str, fmt).timestamp() * 1000)
        except ValueError:
            continue
    raise ValueError(f"Unable to parse time: {time_str}")


def resolve_region(prompt_region: Optional[str]) -> str:
    supplied = (prompt_region or "").strip().lower()
    configured = os.environ.get("CLS_DEFAULT_REGION", "").strip().lower()
    region = supplied or configured
    if not REGION_PATTERN.fullmatch(region):
        raise ValueError("Invalid CLS Region format")
    return region


def validate_topic_id(topic_id: str) -> str:
    value = topic_id.strip()
    if value.startswith("agent-app-"):
        raise ValueError("ApplicationId cannot be used as CLS TopicId")
    if not TOPIC_ID_PATTERN.fullmatch(value):
        raise ValueError("CLS TopicId must be a UUID")
    return value


class CommonSearchClient:
    client_mode = "common_client"

    def __init__(self, common_client: Any):
        self._client = common_client

    def search(self, params: Dict[str, Any]) -> Dict[str, Any]:
        allowed = {
            "TopicId",
            "Query",
            "From",
            "To",
            "Limit",
            "SyntaxRule",
            "Context",
        }
        filtered = {key: value for key, value in params.items() if key in allowed}
        payload = self._client.call_json("SearchLog", filtered)
        if not isinstance(payload, dict):
            return {}
        return payload.get("Response", payload)


class GeneratedSearchClient:
    client_mode = "generated_client"

    def __init__(self, client: Any, request_class: Any):
        self._client = client
        self._request_class = request_class

    def search(self, params: Dict[str, Any]) -> Dict[str, Any]:
        request = self._request_class()
        for key, value in params.items():
            setattr(request, key, value)
        response = self._client.SearchLog(request)
        return json.loads(response.to_json_string())


def build_search_client(
    region: str,
    temporary_credential: bool = False,
    integration: str | None = None,
) -> Any:
    try:
        from tencentcloud.common import credential
        from tencentcloud.common.common_client import CommonClient
        from tencentcloud.common.profile.client_profile import ClientProfile
        from tencentcloud.common.profile.http_profile import HttpProfile
    except ImportError as exc:
        raise SystemExit(
            "Missing dependency: install tencentcloud-sdk-python-common"
        ) from exc

    secret_id, secret_key, _ = resolve_credential_pair(integration)
    token = os.environ.get("TENCENTCLOUD_TOKEN") if temporary_credential else None
    cred = credential.Credential(secret_id, secret_key, token)
    http_profile = HttpProfile()
    http_profile.endpoint = "cls.tencentcloudapi.com"
    client_profile = ClientProfile()
    client_profile.httpProfile = http_profile
    try:
        from tencentcloud.cls.v20201016 import cls_client, models
    except ImportError:
        cls_client = None
        models = None
    if (
        cls_client is not None
        and hasattr(cls_client.ClsClient, "SearchLog")
        and hasattr(models, "SearchLogRequest")
    ):
        return GeneratedSearchClient(
            cls_client.ClsClient(cred, region, client_profile),
            models.SearchLogRequest,
        )
    return CommonSearchClient(
        CommonClient("cls", "2020-10-16", cred, region, profile=client_profile)
    )


def search_log(
    topic_id: str,
    region: str,
    query: str,
    from_time: int,
    to_time: int,
    limit: int,
    temporary_credential: bool = False,
    integration: str | None = None,
) -> dict:
    client = build_search_client(region, temporary_credential, integration)
    page_limit = min(limit, 1000)
    params: Dict[str, Any] = {
        "TopicId": topic_id,
        "Query": query,
        "From": from_time,
        "To": to_time,
        "Limit": page_limit,
        "SyntaxRule": 1,
    }
    is_sql = "|" in query and "select" in query.lower()
    all_results: List[Dict] = []
    context = ""
    response_dict: Dict = {}
    while True:
        if context:
            params["Context"] = context
        response_dict = client.search(params)
        if is_sql:
            return response_dict
        rows = response_dict.get("Results", [])
        if isinstance(rows, list):
            all_results.extend(rows)
        list_over = bool(response_dict.get("ListOver", True))
        next_context = str(response_dict.get("Context") or "")
        if len(all_results) >= limit:
            response_dict["ResultsTruncated"] = bool(
                len(all_results) > limit or not list_over
            )
            break
        if not list_over and not next_context:
            response_dict["ResultsTruncated"] = True
            break
        if list_over:
            response_dict["ResultsTruncated"] = False
            break
        context = next_context
    response_dict["Results"] = all_results[:limit]
    response_dict["ResultCount"] = len(response_dict["Results"])
    return response_dict


SAFE_STRING_KEYS = {
    "traceid",
    "traceids",
    "spanid",
    "parentspanid",
    "kind",
    "status",
    "statuscode",
}
SAFE_KIND_VALUES = {
    "unspecified",
    "internal",
    "server",
    "client",
    "producer",
    "consumer",
    "0",
    "1",
    "2",
    "3",
    "4",
    "5",
}
SAFE_STATUS_VALUES = {"ok", "unset", "error", "0", "1", "2"}
TRACE_ID_KEYS = {"traceid", "traceids", "spanid", "parentspanid"}
TRACE_ENUM_KEYS = {"kind", "status", "statuscode"}
TRACE_NUMERIC_KEYS = {"time", "start", "end", "duration"}


def normalized_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value)
    return "".join(ch for ch in normalized if unicodedata.category(ch) != "Cf")


def normalize_key(key: str) -> str:
    text = normalized_text(key)
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return re.sub(r"[^a-z0-9]", "", text.lower())


def key_words(key: str) -> List[str]:
    text = normalized_text(key)
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return [word for word in re.split(r"[^a-z0-9]+", text.lower()) if word]


def key_is_sensitive(key: str, forced_aliases: Optional[set[str]] = None) -> bool:
    normalized = normalize_key(key)
    if forced_aliases and normalized in forced_aliases:
        return True
    words = set(key_words(key))
    if words & STRONG_SENSITIVE_WORDS:
        return True
    if "tokens" in words or "token" in words:
        return False
    if words & DIRECTIONAL_SENSITIVE_WORDS:
        return True
    return any(
        marker in normalized
        for marker in (
            "prompt",
            "completion",
            "message",
            "content",
            "toolinput",
            "tooloutput",
            "toolarguments",
            "requestbody",
            "responsebody",
            "rawlog",
        )
    )


def sensitive_aliases_from_query(query: str) -> set[str]:
    aliases: set[str] = set()
    normalized_query = normalized_text(query)
    pattern = re.compile(
        r'(?i)\bAS\s+(?:"([^"]+)"|`([^`]+)`|([A-Za-z_][A-Za-z0-9_]*))'
    )
    for match in pattern.finditer(normalized_query):
        alias = next(group for group in match.groups() if group is not None)
        expression = normalized_query[: match.start()].rsplit(",", 1)[-1]
        if key_is_sensitive(expression):
            aliases.add(normalize_key(alias))
    return aliases


def reject_duplicate_pairs(pairs: List[tuple[str, Any]]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise TraceResultParseError(f"Duplicate JSON key rejected: {key}")
        result[key] = value
    return result


def decode_json_layers(value: str, max_depth: int = 3) -> Any:
    current: Any = value
    for _ in range(max_depth):
        if not isinstance(current, str):
            break
        try:
            current = json.loads(current, object_pairs_hook=reject_duplicate_pairs)
        except TraceResultParseError:
            raise
        except (TypeError, json.JSONDecodeError):
            break
    return current


class TraceResultParseError(ValueError):
    error_code = "TRACE_RESULT_PARSE_FAILED"


def normalize_search_result(row: dict) -> dict:
    """Decode Results[].LogJson and retain normalized Trace fields plus CLS metadata."""
    if not isinstance(row, dict):
        raise TraceResultParseError("SearchLog result row is not an object")
    if "LogJson" not in row and "logJson" not in row:
        return dict(row)
    raw = row.get("LogJson", row.get("logJson"))
    decoded = raw if isinstance(raw, dict) else decode_json_layers(raw)
    if not isinstance(decoded, dict):
        raise TraceResultParseError("SearchLog LogJson could not be decoded as an object")
    normalized: Dict[str, Any] = {
        key: row[key] for key in CLS_METADATA_FIELDS if key in row
    }
    for key in TRACE_FIELDS:
        if key in decoded:
            value = decoded[key]
            if key in ("attribute", "resource") and isinstance(value, str):
                parsed = decode_json_layers(value)
                value = parsed if isinstance(parsed, dict) else value
            normalized[key] = value
    return normalized


def normalize_search_results(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    normalized: List[Dict[str, Any]] = []
    for index, row in enumerate(rows):
        try:
            normalized.append(normalize_search_result(row))
        except TraceResultParseError as exc:
            raise TraceResultParseError(f"Result row {index}: {exc}") from exc
    return normalized


def normalize_search_payload(payload: dict) -> dict:
    normalized = dict(payload)
    for key in ("Results", "results"):
        rows = normalized.get(key)
        if isinstance(rows, list):
            normalized[key] = normalize_search_results(rows)
    return normalized


def safe_trace_summary(payload: dict) -> dict:
    normalized = normalize_search_payload(payload)
    rows = normalized.get("Results", normalized.get("results", []))
    if not isinstance(rows, list):
        rows = []
    safe_keys = set(TRACE_FIELDS) - {
        "attribute",
        "resource",
        "name",
        "statusMessage",
    }
    safe_keys.update(CLS_METADATA_FIELDS)
    summaries = [
        {key: row[key] for key in safe_keys if key in row}
        for row in rows
        if isinstance(row, dict)
    ]
    trace_ids = sorted(
        {str(row["traceID"]) for row in summaries if row.get("traceID")}
    )
    return {
        "status": "ok",
        "trace_count": len(trace_ids),
        "span_count": len(summaries),
        "trace_ids": trace_ids,
        "Results": summaries,
        "RequestId": normalized.get("RequestId"),
    }


def safe_string_value(parent_key: str, value: str) -> Any:
    key = normalize_key(parent_key)
    lowered = value.strip().lower()
    if key in ("traceid", "traceids") and re.fullmatch(r"[0-9a-f]{32}", value, re.I):
        return value
    if key == "spanid" and re.fullmatch(r"[0-9a-f]{16}", value, re.I):
        return value
    if key == "parentspanid" and (
        value == "" or re.fullmatch(r"[0-9a-f]{16}", value, re.I)
    ):
        return value
    if key == "kind" and lowered in SAFE_KIND_VALUES:
        return value
    if key in ("status", "statuscode") and lowered in SAFE_STATUS_VALUES:
        return value
    return "[REDACTED_BY_DEFAULT]"


def safe_non_string_scalar(parent_key: str, value: Any) -> Any:
    key = normalize_key(parent_key)
    if isinstance(value, bool):
        return "[REDACTED_INVALID_TYPE]"
    if key in TRACE_ID_KEYS:
        return "[REDACTED_INVALID_TYPE]"
    if key in TRACE_ENUM_KEYS:
        if type(value) is int and str(value) in SAFE_KIND_VALUES | SAFE_STATUS_VALUES:
            return value
        return "[REDACTED_INVALID_ENUM]"
    if key in TRACE_NUMERIC_KEYS:
        if type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 10**30:
            return value
        return "[REDACTED_INVALID_NUMBER]"
    return value


def sanitize_sensitive_content(
    value: Any,
    parent_key: str = "",
    forced_aliases: Optional[set[str]] = None,
    depth: int = 0,
) -> Any:
    if depth > 32:
        return "[REDACTED_MAX_DEPTH]"
    if isinstance(value, dict):
        sanitized: Dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            normalized = normalize_key(key_text)
            if key_is_sensitive(key_text, forced_aliases):
                sanitized[key_text] = "[REDACTED_BY_DEFAULT]"
            elif normalized in OPAQUE_JSON_KEYS and isinstance(item, str):
                parsed = decode_json_layers(item)
                sanitized[key_text] = (
                    sanitize_sensitive_content(
                        parsed, key_text, forced_aliases, depth + 1
                    )
                    if parsed != item
                    else "[REDACTED_UNPARSEABLE_JSON]"
                )
            else:
                sanitized[key_text] = sanitize_sensitive_content(
                    item, key_text, forced_aliases, depth + 1
                )
        return sanitized
    if isinstance(value, list):
        return [
            sanitize_sensitive_content(item, parent_key, forced_aliases, depth + 1)
            for item in value
        ]
    if isinstance(value, str):
        return safe_string_value(parent_key, value)
    return safe_non_string_scalar(parent_key, value)


def redact_analysis_strings(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: redact_analysis_strings(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_analysis_strings(item) for item in value]
    if isinstance(value, str):
        return "[REDACTED_ANALYSIS_STRING]"
    return value


def apply_default_guards(payload: Any, query: str = "") -> Any:
    if not isinstance(payload, dict):
        return payload
    guarded = dict(payload)
    keys = ["AnalysisResults", "analysisResults"]
    if "|" in query and "select" in normalized_text(query).lower():
        keys.extend(["Results", "results"])
    for key in keys:
        if key in guarded:
            guarded[key] = redact_analysis_strings(guarded[key])
    return guarded


def redact_credentials(value: Any, secrets: Sequence[str]) -> Any:
    if isinstance(value, dict):
        return {key: redact_credentials(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_credentials(item, secrets) for item in value]
    if isinstance(value, str):
        result = value
        for secret in secrets:
            if secret:
                result = result.replace(secret, "[REDACTED]")
        return result
    return value


def safe_json(
    payload: dict,
    pretty: bool,
    include_sensitive_content: bool = False,
    query: str = "",
    trace_summary: bool = False,
) -> str:
    secrets = tuple(
        os.environ.get(key, "")
        for key in (
            "TENCENTCLOUD_SECRET_ID",
            "TENCENTCLOUD_SECRET_KEY",
            "CLS_SECRET_ID",
            "CLS_SECRET_KEY",
            "TENCENTCLOUD_TOKEN",
        )
    )
    normalized_payload = (
        safe_trace_summary(payload) if trace_summary else normalize_search_payload(payload)
    )
    forced_aliases = sensitive_aliases_from_query(query)
    sanitized = (
        normalized_payload
        if include_sensitive_content
        else apply_default_guards(
            sanitize_sensitive_content(
                normalized_payload, forced_aliases=forced_aliases
            ),
            query,
        )
    )
    redacted = redact_credentials(sanitized, secrets)
    return json.dumps(redacted, indent=2 if pretty else None, ensure_ascii=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="Query Tencent Cloud CLS SearchLog")
    parser.add_argument("--topic", help="TopicID; defaults to CLS_TOPIC_ID")
    parser.add_argument("--region", help="Region from the user prompt")
    parser.add_argument("--query", required=True, help="CQL search or SQL analysis query")
    parser.add_argument("--from", dest="from_time", default="1h ago")
    parser.add_argument("--to", dest="to_time", default="now")
    parser.add_argument("--limit", type=int, default=1000)
    parser.add_argument("--format", choices=("json", "pretty"), default="pretty")
    parser.add_argument(
        "--include-sensitive-content",
        action="store_true",
        help="Include prompt/completion/tool content only after explicit user approval",
    )
    parser.add_argument(
        "--safe-trace-summary",
        action="store_true",
        help="Output only normalized Trace/Span whitelist fields and counts",
    )
    parser.add_argument("--temporary-credential", action="store_true")
    parser.add_argument("--integration", choices=ALL_INTEGRATIONS)
    args = parser.parse_args()

    topic_id = args.topic or os.environ.get("CLS_TOPIC_ID")
    if not topic_id:
        raise SystemExit("Missing TopicID: use --topic or CLS_TOPIC_ID")
    try:
        topic_id = validate_topic_id(topic_id)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if args.limit < 1:
        raise SystemExit("--limit must be greater than zero")
    try:
        region = resolve_region(args.region)
        from_ms = parse_time(args.from_time)
        to_ms = parse_time(args.to_time)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if from_ms >= to_ms:
        raise SystemExit("--from must be earlier than --to")

    result = search_log(
        topic_id,
        region,
        args.query,
        from_ms,
        to_ms,
        args.limit,
        temporary_credential=args.temporary_credential,
        integration=args.integration,
    )
    try:
        output = safe_json(
            result,
            args.format == "pretty",
            include_sensitive_content=args.include_sensitive_content,
            query=args.query,
            trace_summary=args.safe_trace_summary,
        )
    except TraceResultParseError as exc:
        print(
            json.dumps(
                {
                    "status": "failed",
                    "error_code": exc.error_code,
                    "diagnosis": str(exc),
                    "next_action": "保存脱敏结构摘要并停止验证。",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        raise SystemExit(6)
    print(output)


if __name__ == "__main__":
    main()
