#!/usr/bin/env python3
"""Find or create a CLS Agent application and return its resource IDs."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Iterable, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from credential_compat import (
    CredentialConfigurationError,
    api_key_fingerprint,
    resolve_credential_pair,
    store_api_key,
)
from progress import attach
from integration_catalog import ALL_INTEGRATIONS, default_application_name as catalog_application_name

CONFIRMATION_REQUIRED = 2
MISSING_CREDENTIALS = 4
CLOUD_API_FAILED = 6
REGION_PATTERN = re.compile(r"^[a-z]{2}-[a-z0-9-]+$")
TOPIC_ID_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
AUDIT_CLOUD_WRITES: List[str] = []
AUDIT_CREATED_RESOURCES: Dict[str, str] = {}
DEFAULT_LOGSET_NAME = "cls-agent-observability"
API_KEY_NAME = "agentobs-skill"
INTEGRATIONS = ALL_INTEGRATIONS


def validate_process_credentials(
    temporary_credential: bool = False,
    integration: str | None = None,
) -> tuple[str, str, str]:
    try:
        secret_id, secret_key, source = resolve_credential_pair(integration)
    except CredentialConfigurationError as exc:
        print(str(exc))
        raise SystemExit(MISSING_CREDENTIALS) from exc
    if temporary_credential and not os.environ.get("TENCENTCLOUD_TOKEN"):
        print("Temporary credentials require TENCENTCLOUD_TOKEN")
        raise SystemExit(MISSING_CREDENTIALS)
    return secret_id, secret_key, source


def pyproject_name(path: Path) -> Optional[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    section = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            continue
        if section in ("project", "tool.poetry"):
            match = re.match(r'''name\s*=\s*["']([^"']+)["']''', line)
            if match:
                return match.group(1).strip()
    return None


def infer_project_name(project_dir: Path) -> str:
    package_json = project_dir / "package.json"
    if package_json.exists():
        try:
            name = json.loads(package_json.read_text(encoding="utf-8")).get("name")
            if isinstance(name, str) and name.strip():
                return name.strip()
        except (OSError, json.JSONDecodeError):
            pass
    pyproject = project_dir / "pyproject.toml"
    name = pyproject_name(pyproject) if pyproject.exists() else None
    if name:
        return name
    return project_dir.name or "langfuse-agent-observability"


def expected_access_type(integration: str) -> str:
    return "Langfuse" if integration == "langfuse" else "Agent"


def default_application_name(integration: str, project_dir: Path) -> str:
    if integration == "langfuse":
        return os.environ.get("SERVICE_NAME", "").strip() or infer_project_name(project_dir)
    return catalog_application_name(integration)


def resolve_resource_inputs(
    integration: str,
    project_dir: Path,
    application_name: Optional[str],
    logset_name: Optional[str],
    access_type: Optional[str],
) -> tuple[str, str, str]:
    expected = expected_access_type(integration)
    if access_type and access_type != expected:
        raise ValueError(
            f"--access-type {access_type} conflicts with --integration {integration}"
        )
    resolved_application = application_name or default_application_name(
        integration, project_dir
    )
    resolved_logset = logset_name or DEFAULT_LOGSET_NAME
    return (
        validate_application_name(resolved_application),
        validate_logset_name(resolved_logset),
        expected,
    )


def validate_application_name(value: str) -> str:
    name = value.strip()
    if not name:
        raise ValueError("Application name cannot be empty")
    if "|" in name:
        raise ValueError("Application name cannot contain '|'")
    if any(unicodedata.category(ch) in ("Cc", "Cf") for ch in name):
        raise ValueError("Application name cannot contain control or format characters")
    if len(name) > 64:
        raise ValueError("Application name cannot exceed 64 characters")
    return name


def validate_logset_name(value: str) -> str:
    name = value.strip()
    if not name:
        raise ValueError("LogsetName cannot be empty")
    if any(unicodedata.category(ch) in ("Cc", "Cf") for ch in name):
        raise ValueError("LogsetName cannot contain control or format characters")
    if len(name) > 255:
        raise ValueError("LogsetName cannot exceed 255 characters")
    return name


def resolve_region(prompt_region: str) -> str:
    region = prompt_region.strip().lower()
    if not REGION_PATTERN.fullmatch(region):
        raise ValueError("Invalid CLS Region format")
    return region


def object_to_payload(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, list):
        return [object_to_payload(item) for item in value]
    if isinstance(value, dict):
        return {key: object_to_payload(item) for key, item in value.items()}
    if hasattr(value, "to_json_string"):
        return json.loads(value.to_json_string())
    return {
        key: object_to_payload(item)
        for key, item in vars(value).items()
        if not key.startswith("_") and item is not None
    }


def payload_to_namespace(value: Any) -> Any:
    if isinstance(value, dict):
        return SimpleNamespace(
            **{key: payload_to_namespace(item) for key, item in value.items()}
        )
    if isinstance(value, list):
        return [payload_to_namespace(item) for item in value]
    return value


COMMON_ACTION_FIELDS = {
    "CreateAgentApplication": {"ApplicationName", "AccessType", "LogsetId"},
    "DescribeAgentApplications": {"Filters", "Offset", "Limit"},
    "CreateLogset": {"LogsetName"},
    "DescribeLogsets": {"Filters", "Offset", "Limit"},
    "CreateApiKey": {"ApplicationId", "ApiKeyName"},
    "DescribeApiKeys": {"ApplicationId", "Offset", "Limit"},
    "DescribeApiKey": {"ApplicationId", "ApiKeyId"},
}


def filter_common_params(action: str, request: Any) -> Dict[str, Any]:
    raw = object_to_payload(request)
    if not isinstance(raw, dict) or action not in COMMON_ACTION_FIELDS:
        raise ValueError("Unsupported Common Client action or request")
    filtered = {
        key: value for key, value in raw.items() if key in COMMON_ACTION_FIELDS[action]
    }
    if "Filters" in filtered:
        filters = filtered["Filters"]
        if not isinstance(filters, list):
            raise ValueError("Filters must be a list")
        filtered["Filters"] = [
            {key: item[key] for key in ("Key", "Values") if key in item}
            for item in filters
            if isinstance(item, dict)
        ]
    return filtered


class CommonClsClient:
    """Compatibility adapter for SDKs whose generated CLS client predates Agent APIs."""

    client_mode = "common_client"

    def __init__(self, common_client: Any):
        self._client = common_client

    def _call(self, action: str, request: Any) -> Any:
        payload = self._client.call_json(action, filter_common_params(action, request))
        response = payload.get("Response", payload) if isinstance(payload, dict) else payload
        return payload_to_namespace(response)

    def CreateAgentApplication(self, request: Any) -> Any:
        return self._call("CreateAgentApplication", request)

    def DescribeAgentApplications(self, request: Any) -> Any:
        return self._call("DescribeAgentApplications", request)

    def CreateLogset(self, request: Any) -> Any:
        return self._call("CreateLogset", request)

    def DescribeLogsets(self, request: Any) -> Any:
        return self._call("DescribeLogsets", request)

    def CreateApiKey(self, request: Any) -> Any:
        return self._call("CreateApiKey", request)

    def DescribeApiKeys(self, request: Any) -> Any:
        return self._call("DescribeApiKeys", request)

    def DescribeApiKey(self, request: Any) -> Any:
        return self._call("DescribeApiKey", request)


def generated_client_available(cls_client: Any, models: Any) -> bool:
    required_models = (
        "CreateAgentApplicationRequest",
        "DescribeAgentApplicationsRequest",
        "CreateLogsetRequest",
        "DescribeLogsetsRequest",
        "Filter",
    )
    required_methods = (
        "CreateAgentApplication",
        "DescribeAgentApplications",
        "CreateLogset",
        "DescribeLogsets",
    )
    return all(hasattr(models, name) for name in required_models) and all(
        hasattr(cls_client.ClsClient, name) for name in required_methods
    )


def resolve_client_credential(
    temporary_credential: bool = False,
    integration: str | None = None,
):
    try:
        from tencentcloud.common import credential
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
    return cred, client_profile


def build_client(
    region: str,
    temporary_credential: bool = False,
    integration: str | None = None,
):
    cred, client_profile = resolve_client_credential(
        temporary_credential, integration
    )
    try:
        from tencentcloud.cls.v20201016 import cls_client, models
    except ImportError:
        cls_client = None
        models = None
    if cls_client is not None and generated_client_available(cls_client, models):
        client = cls_client.ClsClient(cred, region, client_profile)
        client.client_mode = "generated_client"
        return client

    from tencentcloud.common.common_client import CommonClient

    common = CommonClient("cls", "2020-10-16", cred, region, profile=client_profile)
    return CommonClsClient(common)


def build_api_key_client(
    region: str,
    temporary_credential: bool = False,
    integration: str | None = None,
) -> CommonClsClient:
    """Build a CommonClient for API Key actions not present in generated SDKs."""
    cred, client_profile = resolve_client_credential(
        temporary_credential, integration
    )
    from tencentcloud.common.common_client import CommonClient

    return CommonClsClient(
        CommonClient("cls", "2020-10-16", cred, region, profile=client_profile)
    )


def new_request(class_name: str) -> Any:
    try:
        from tencentcloud.cls.v20201016 import models
    except ImportError:
        return SimpleNamespace()
    request_class = getattr(models, class_name, None)
    return request_class() if request_class else SimpleNamespace()


def make_filter(key: str, value: str):
    item = new_request("Filter")
    item.Key = key
    item.Values = [value]
    return item


def exact_matches(items: Iterable[Any], field: str, expected: str) -> List[Any]:
    return [item for item in items if getattr(item, field, None) == expected]


def paging_complete(
    collected_count: int,
    batch_count: int,
    total: Optional[int],
    requested_limit: int,
) -> bool:
    if batch_count == 0:
        return True
    if total is not None:
        return collected_count >= total
    return batch_count < requested_limit


def validate_bound_logset(logset: Any, requested_name: str) -> str:
    actual_name = getattr(logset, "LogsetName", None)
    if actual_name != requested_name:
        raise RuntimeError("Resolved LogsetId belongs to a different or unnamed LogsetName")
    return actual_name


def validate_application_logset_binding(
    application_logset_id: Optional[str], requested_logset_id: Optional[str]
) -> None:
    if requested_logset_id and not application_logset_id:
        raise RuntimeError(
            "Matched Agent application does not expose LogsetId; cannot verify the "
            "console-selected LogsetId"
        )
    if requested_logset_id and requested_logset_id != application_logset_id:
        raise RuntimeError("Matched Agent application belongs to a different LogsetId")


def validate_topic_id(topic_id: str) -> str:
    value = (topic_id or "").strip()
    if value.startswith("agent-app-"):
        raise RuntimeError("ApplicationId cannot be used as CLS TopicId")
    if not TOPIC_ID_PATTERN.fullmatch(value):
        raise RuntimeError("CLS TopicId must be a UUID")
    return value


def trace_topic_id(application: Any) -> Optional[str]:
    for topic in getattr(application, "LogTopics", None) or []:
        if getattr(topic, "Flag", None) == "trace":
            value = getattr(topic, "TopicId", None)
            return validate_topic_id(value) if value else None
    return None


def describe_applications(
    client: Any,
    application_name: str,
    access_type: str,
    application_id: Optional[str] = None,
) -> List[Any]:
    request = new_request("DescribeAgentApplicationsRequest")
    if application_id:
        request.Filters = [make_filter("applicationId", application_id)]
    else:
        request.Filters = [
            make_filter("applicationName", application_name),
            make_filter("accessType", access_type),
        ]
    request.Offset = 0
    request.Limit = 100
    applications: List[Any] = []
    while True:
        response = client.DescribeAgentApplications(request)
        batch = list(response.Infos or [])
        applications.extend(batch)
        total = getattr(response, "Total", None)
        if paging_complete(
            len(applications), len(batch), total, request.Limit
        ):
            break
        request.Offset += len(batch)
    return applications


def select_application(
    applications: List[Any],
    application_name: str,
    access_type: str,
    application_id: Optional[str] = None,
) -> Optional[Any]:
    if application_id:
        matches = exact_matches(applications, "ApplicationId", application_id)
    else:
        matches = exact_matches(applications, "ApplicationName", application_name)
    matches = [item for item in matches if getattr(item, "AccessType", None) == access_type]
    if application_id and matches:
        actual_name = getattr(matches[0], "ApplicationName", None)
        if actual_name != application_name:
            raise RuntimeError(
                "Configured CLS_AGENT_APPLICATION_ID belongs to a different or unnamed ApplicationName"
            )
    if len(matches) > 1:
        raise RuntimeError(
            "Multiple exact Agent applications matched. Set "
            "CLS_AGENT_APPLICATION_ID to select one explicitly."
        )
    return matches[0] if matches else None


def describe_logsets(
    client: Any,
    logset_name: Optional[str] = None,
    logset_id: Optional[str] = None,
) -> List[Any]:
    request = new_request("DescribeLogsetsRequest")
    if logset_id:
        request.Filters = [make_filter("logsetId", logset_id)]
    elif logset_name:
        request.Filters = [make_filter("logsetName", logset_name)]
    else:
        raise ValueError("Either logset_name or logset_id is required")
    request.Offset = 0
    request.Limit = 100
    logsets: List[Any] = []
    while True:
        response = client.DescribeLogsets(request)
        batch = list(response.Logsets or [])
        logsets.extend(batch)
        total = getattr(response, "Total", None)
        if paging_complete(len(logsets), len(batch), total, request.Limit):
            break
        request.Offset += len(batch)
    return logsets


def select_logset(
    logsets: List[Any],
    logset_name: Optional[str] = None,
    logset_id: Optional[str] = None,
) -> Optional[Any]:
    if logset_id:
        matches = exact_matches(logsets, "LogsetId", logset_id)
    elif logset_name:
        matches = exact_matches(logsets, "LogsetName", logset_name)
    else:
        raise ValueError("Either logset_name or logset_id is required")
    if len(matches) > 1:
        raise RuntimeError("Multiple exact logsets matched. Set --logset-id explicitly.")
    return matches[0] if matches else None


def create_logset(client: Any, logset_name: str) -> str:
    request = new_request("CreateLogsetRequest")
    request.LogsetName = logset_name
    response = client.CreateLogset(request)
    return response.LogsetId


def create_application(
    client: Any,
    application_name: str,
    access_type: str,
    logset_id: str,
):
    request = new_request("CreateAgentApplicationRequest")
    request.ApplicationName = application_name
    request.AccessType = access_type
    request.LogsetId = logset_id
    return client.CreateAgentApplication(request)


def list_api_keys(client: Any, application_id: str) -> List[Any]:
    request = new_request("DescribeApiKeysRequest")
    request.ApplicationId = application_id
    request.Offset = 0
    request.Limit = 100
    api_keys: List[Any] = []
    while True:
        response = client.DescribeApiKeys(request)
        batch = list(response.ApiKeys or [])
        api_keys.extend(batch)
        total = getattr(response, "TotalCount", None)
        if paging_complete(len(api_keys), len(batch), total, request.Limit):
            break
        request.Offset += len(batch)
    return api_keys


def select_api_key(api_keys: List[Any]) -> Optional[Any]:
    enabled = [key for key in api_keys if getattr(key, "Status", None) == 1]
    if not enabled:
        return None
    named = [key for key in enabled if getattr(key, "ApiKeyName", None) == API_KEY_NAME]
    return named[0] if named else enabled[0]


def api_key_plaintext(client: Any, application_id: str, api_key_id: str) -> str:
    request = new_request("DescribeApiKeyRequest")
    request.ApplicationId = application_id
    request.ApiKeyId = api_key_id
    response = client.DescribeApiKey(request)
    value = getattr(response, "ApiKey", None)
    if not value:
        raise RuntimeError("DescribeApiKey returned no plaintext ApiKey")
    return value


def ensure_api_key(
    client: Any,
    application_id: str,
    cloud_writes: List[str],
) -> tuple[str, bool]:
    """Reuse an existing enabled API Key or create one, returning (key, created)."""
    selected = select_api_key(list_api_keys(client, application_id))
    if selected is not None:
        api_key_id = getattr(selected, "ApiKeyId", None)
        if not api_key_id:
            raise RuntimeError("Matched API Key has no ApiKeyId")
        return api_key_plaintext(client, application_id, api_key_id), False
    request = new_request("CreateApiKeyRequest")
    request.ApplicationId = application_id
    request.ApiKeyName = API_KEY_NAME
    response = client.CreateApiKey(request)
    value = getattr(response, "ApiKey", None)
    if not value:
        raise RuntimeError("CreateApiKey returned no plaintext ApiKey")
    cloud_writes.append(f"CreateApiKey:{application_id}|{API_KEY_NAME}")
    return value, True


def persist_api_key(api_key: str) -> str:
    store_api_key(api_key)
    return api_key_fingerprint(api_key)


def result_payload(
    status: str,
    *,
    application_name: str,
    access_type: str,
    region: str,
    logset_name: str,
    application_id: Optional[str] = None,
    logset_id: Optional[str] = None,
    topic_id: Optional[str] = None,
    planned_actions: Optional[List[str]] = None,
    cloud_writes: Optional[List[str]] = None,
    requested_logset_id: Optional[str] = None,
    logset_name_verified: Optional[bool] = None,
    api_key_fingerprint: Optional[str] = None,
    api_key_created: Optional[bool] = None,
) -> Dict[str, Any]:
    environment: Dict[str, str] = {}
    if application_id:
        environment["CLS_AGENT_APPLICATION_ID"] = application_id
    if logset_id:
        environment["CLS_LOGSET_ID"] = logset_id
    if topic_id:
        environment["CLS_TOPIC_ID"] = topic_id
    if access_type == "Langfuse":
        environment["SERVICE_NAME"] = application_name
    configured_region = os.environ.get("CLS_DEFAULT_REGION", "").strip().lower()
    ignored_region = configured_region if configured_region and configured_region != region else None
    if status == "confirmation_required":
        progress_status = "confirmation_required"
        current_step = "等待用户确认 CLS 资源计划"
        next_action = "确认后追加 --yes 执行云端资源操作。"
    elif status in ("created", "reused"):
        progress_status = "completed"
        current_step = None
        next_action = "继续执行对应接入配置，并在测试后回查 Trace。"
    elif status in ("failed", "blocked"):
        progress_status = "blocked"
        current_step = "定位 CLS 资源配置问题"
        next_action = "根据 error_code 和 diagnosis 排查后重新运行。"
    else:
        progress_status = "executing"
        current_step = "执行 CLS 资源查询或创建"
        next_action = "等待资源操作完成。"
    return attach({
        "status": status,
        "region": region,
        "ignored_environment_region": ignored_region,
        "credential_source": "process environment",
        "application_name": application_name,
        "access_type": access_type,
        "application_id": application_id,
        "logset_name": logset_name,
        "logset_name_verified": logset_name_verified,
        "logset_id": logset_id,
        "requested_logset_id": requested_logset_id,
        "trace_topic_id": topic_id,
        "api_key_fingerprint": api_key_fingerprint,
        "api_key_created": api_key_created,
        "environment": environment,
        "planned_actions": planned_actions or [],
        "user_actions": [
            "查看 Region、Endpoint、应用名称、AccessType、日志集和复用/创建动作，以及 API Key 的复用/创建计划",
            "确认是否执行 CLS 资源计划；回复：确认执行 CLS 资源计划",
        ] if status == "confirmation_required" else [],
        "skill_actions_after_confirmation": [
            "精确查询、复用或创建日志集、Agent 应用、Trace Topic 和 CLS API Key",
            "把 API Key 存到 Skill 专属凭证文件，返回资源结果并继续本机接入计划",
        ] if status == "confirmation_required" else [],
        "cloud_writes": cloud_writes or [],
        "local_writes": [],
    }, phase="cls_resource_provisioning", status=progress_status,
    completed_steps=["读取 Region 和凭证来源", "生成 CLS 资源计划"] if status == "confirmation_required" else ["查询或创建 CLS 资源"],
    current_step=current_step,
    next_action=next_action,
    expected_result="得到精确匹配的 Agent 应用、Logset 和 Trace Topic" if status != "created" and status != "reused" else "继续 Langfuse 接入并进行 Trace 验证",
    requires_user_confirmation=status == "confirmation_required",
    error_code=None if status not in ("failed", "blocked") else status,
    )


def failure_payload(
    error_code: str,
    message: str,
    request_id: Optional[str] = None,
    cloud_writes: Optional[List[str]] = None,
    created_resources: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    quota_limited = error_code == "OperationDenied" and (
        "20" in message
        or "agent application" in message.lower()
        or "agent 应用" in message.lower()
    )
    diagnosis = (
        "当前 Region 的 Agent 应用数量已达到上限。Skill 不会自动删除应用，"
        "也不会复用归属不明确或 AccessType 不匹配的应用。"
        if quota_limited
        else (
            "Provisioning failed. Do not reuse an unrelated application's Trace Topic "
            "without explicit user confirmation."
        )
    )
    user_options = (
        [
            "复用 Topic 归属和 AccessType 都已确认的已有应用",
            "明确选择其他 Region 后重新生成计划",
            "进入 CLS 控制台人工清理旧应用后重试",
        ]
        if quota_limited
        else []
    )
    return attach({
        "status": "failed",
        "credential_source": "process environment",
        "error_code": error_code,
        "message": message,
        "request_id": request_id,
        "diagnosis": diagnosis,
        "quota_limited": quota_limited,
        "user_options": user_options,
        "automatic_deletion_performed": False,
        "environment": created_resources or {},
        "created_resources": created_resources or {},
        "planned_actions": [],
        "cloud_writes": cloud_writes or [],
        "local_writes": [],
    }, phase="cls_resource_provisioning", status="failed",
    completed_steps=["读取资源配置"],
    current_step="处理 CLS 资源错误",
    next_action=(
        "请从复用明确候选、改选 Region 或人工清理中选择一项。"
        if quota_limited
        else "根据 error_code、message 和 request_id 排查后重新运行。"
    ),
    expected_result="精确匹配或创建目标 Agent 应用、Logset 和 Trace Topic",
    error_code=error_code,
    )


def main() -> None:
    AUDIT_CLOUD_WRITES.clear()
    AUDIT_CREATED_RESOURCES.clear()
    parser = argparse.ArgumentParser(
        description="Find or create a CLS Agent application and return its Trace TopicId"
    )
    parser.add_argument("--integration", choices=INTEGRATIONS, required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--project-dir", default=".")
    parser.add_argument("--application-name")
    parser.add_argument("--access-type", choices=("Langfuse", "Agent"))
    parser.add_argument("--logset-name")
    parser.add_argument("--logset-id")
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--temporary-credential", action="store_true")
    args = parser.parse_args()

    _, _, credential_source = validate_process_credentials(
        args.temporary_credential, args.integration
    )
    configured_logset_id = args.logset_id or os.environ.get("CLS_LOGSET_ID")
    if configured_logset_id and not args.logset_name:
        raise SystemExit("LogsetName is required when LogsetId is provided")
    try:
        region = resolve_region(args.region)
        project_dir = Path(args.project_dir).expanduser().resolve()
        application_name, logset_name, access_type = resolve_resource_inputs(
            args.integration,
            project_dir,
            args.application_name,
            args.logset_name,
            args.access_type,
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    configured_application_id = os.environ.get("CLS_AGENT_APPLICATION_ID")

    plan = [
        f"Query exact Agent application:{application_name}|{access_type}",
        (
            f"Validate and use LogsetId:{configured_logset_id}"
            if configured_logset_id
            else f"Reuse or create exact LogsetName:{logset_name}"
        ),
        f"Create missing Agent application:{application_name}|{access_type}",
        f"Reuse or create CLS API Key:{API_KEY_NAME}",
    ]
    if not args.yes:
        print(
            json.dumps(
                result_payload(
                    "confirmation_required",
                    application_name=application_name,
                    access_type=access_type,
                    region=region,
                    logset_name=logset_name,
                    requested_logset_id=configured_logset_id,
                    planned_actions=plan,
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
        raise SystemExit(CONFIRMATION_REQUIRED)

    client = build_client(
        region,
        temporary_credential=args.temporary_credential,
        integration=args.integration,
    )
    api_key_client = build_api_key_client(
        region,
        temporary_credential=args.temporary_credential,
        integration=args.integration,
    )
    validated_requested_logset = None
    if configured_logset_id:
        validated_requested_logset = select_logset(
            describe_logsets(client, logset_id=configured_logset_id),
            logset_id=configured_logset_id,
        )
        if not validated_requested_logset:
            raise SystemExit("Specified LogsetId was not found in the selected Region")
        try:
            validate_bound_logset(validated_requested_logset, logset_name)
        except RuntimeError as exc:
            raise SystemExit(str(exc)) from exc

    applications = describe_applications(
        client,
        application_name,
        access_type,
        configured_application_id,
    )
    application = select_application(
        applications,
        application_name,
        access_type,
        configured_application_id,
    )
    if configured_application_id and not application:
        raise SystemExit(
            "Configured CLS_AGENT_APPLICATION_ID was not found with the requested "
            "ApplicationName and AccessType"
        )

    if application:
        topic_id = trace_topic_id(application)
        if not topic_id:
            raise SystemExit("Matched Agent application has no Trace TopicId")
        application_logset_id = getattr(application, "LogsetId", None)
        try:
            validate_application_logset_binding(
                application_logset_id, configured_logset_id
            )
        except RuntimeError as exc:
            raise SystemExit(str(exc)) from exc
        logset_name_verified: Optional[bool] = None
        if application_logset_id:
            bound_logset = select_logset(
                describe_logsets(client, logset_id=application_logset_id),
                logset_id=application_logset_id,
            )
            if not bound_logset:
                raise SystemExit("Matched Agent application's LogsetId was not found")
            try:
                validate_bound_logset(bound_logset, logset_name)
            except RuntimeError as exc:
                raise SystemExit(str(exc)) from exc
            logset_name_verified = True
        api_key, api_key_created = ensure_api_key(
            api_key_client, application.ApplicationId, AUDIT_CLOUD_WRITES
        )
        api_key_fp = persist_api_key(api_key)
        print(
            json.dumps(
                result_payload(
                    "reused",
                    application_name=application_name,
                    access_type=access_type,
                    region=region,
                    logset_name=logset_name,
                    logset_name_verified=logset_name_verified,
                    requested_logset_id=configured_logset_id,
                    application_id=application.ApplicationId,
                    logset_id=application_logset_id or "",
                    topic_id=topic_id,
                    planned_actions=plan,
                    cloud_writes=AUDIT_CLOUD_WRITES,
                    api_key_fingerprint=api_key_fp,
                    api_key_created=api_key_created,
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    logset_id = configured_logset_id
    logset = None
    if logset_id:
        logset = validated_requested_logset
        logset_id = getattr(logset, "LogsetId", None)
    else:
        logset = select_logset(
            describe_logsets(client, logset_name=logset_name),
            logset_name=logset_name,
        )
        logset_id = getattr(logset, "LogsetId", None) if logset else None

    cloud_writes = AUDIT_CLOUD_WRITES
    if not logset_id:
        logset_id = create_logset(client, logset_name)
        cloud_writes.append(f"CreateLogset:{logset_name}")
        AUDIT_CREATED_RESOURCES["CLS_LOGSET_ID"] = logset_id
    response = create_application(client, application_name, access_type, logset_id)
    cloud_writes.append(f"CreateAgentApplication:{application_name}|{access_type}")
    AUDIT_CREATED_RESOURCES["CLS_AGENT_APPLICATION_ID"] = response.ApplicationId
    topic_id = None
    for topic in response.LogTopics or []:
        if topic.Flag == "trace":
            topic_id = validate_topic_id(topic.TopicId)
            break
    if not topic_id:
        print(
            json.dumps(
                failure_payload(
                    "MissingTraceTopic",
                    "CreateAgentApplication succeeded but returned no Trace TopicId",
                    cloud_writes=cloud_writes,
                    created_resources=AUDIT_CREATED_RESOURCES,
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
        raise SystemExit(CLOUD_API_FAILED)
    AUDIT_CREATED_RESOURCES["CLS_TOPIC_ID"] = topic_id
    api_key, api_key_created = ensure_api_key(
        api_key_client, response.ApplicationId, cloud_writes
    )
    api_key_fp = persist_api_key(api_key)

    print(
        json.dumps(
            result_payload(
                "created",
                application_name=application_name,
                access_type=access_type,
                region=region,
                logset_name=logset_name,
                logset_name_verified=True,
                application_id=response.ApplicationId,
                logset_id=logset_id,
                topic_id=topic_id,
                planned_actions=plan,
                cloud_writes=cloud_writes,
                api_key_fingerprint=api_key_fp,
                api_key_created=api_key_created,
            ),
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:
        try:
            from tencentcloud.common.exception.tencent_cloud_sdk_exception import TencentCloudSDKException
        except Exception:
            TencentCloudSDKException = ()  # type: ignore[assignment]
        if isinstance(exc, TencentCloudSDKException):
            print(
                json.dumps(
                    failure_payload(
                        exc.get_code() or "TencentCloudSDKException",
                        str(exc),
                        exc.get_request_id() or None,
                        cloud_writes=AUDIT_CLOUD_WRITES,
                        created_resources=AUDIT_CREATED_RESOURCES,
                    ),
                    ensure_ascii=False,
                    indent=2,
                )
            )
            raise SystemExit(CLOUD_API_FAILED)
        raise
