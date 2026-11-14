#!/usr/bin/env python3
"""Validate Tencent Cloud process credentials without exposing identity data."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from credential_compat import CredentialConfigurationError, resolve_credential_pair
from integration_catalog import ALL_INTEGRATIONS
from progress import attach

INCOMPLETE_CREDENTIALS = 3
MISSING_CREDENTIALS = 4
INVALID_CREDENTIALS = 5
VALIDATION_FAILED = 6
MISSING_DEPENDENCY = 7
MISSING_CONFIGURATION = 8
REGION_PATTERN = re.compile(r"^[a-z]{2}-[a-z0-9-]+$")
CAM_KEY_URL = "https://console.cloud.tencent.com/cam/capi"
CAM_POLICY_URL = "https://console.cloud.tencent.com/cam/policy"
CAM_DOC_URL = "https://cloud.tencent.com/document/product/598"


def result_payload(
    status: str,
    *,
    region: Optional[str] = None,
    error_code: Optional[str] = None,
    diagnosis: Optional[str] = None,
    next_action: Optional[str] = None,
    request_id: Optional[str] = None,
    credential_source: str = "process environment",
) -> Dict[str, Any]:
    configured_region = os.environ.get("CLS_DEFAULT_REGION", "").strip().lower()
    ignored_region = (
        configured_region
        if region and configured_region and configured_region != region
        else None
    )
    progress_status = "completed" if status == "valid" else ("failed" if status == "failed" else "blocked")
    help_links: list[dict[str, str]] = []
    if status in ("missing", "incomplete", "invalid"):
        help_links.append(
            {
                "title": "腾讯云 API 密钥管理",
                "url": CAM_KEY_URL,
                "why": "查看、创建或确认 SecretId/SecretKey 状态。",
            }
        )
    if error_code and (
        error_code == "UnauthorizedOperation" or error_code.startswith("Unauthorized")
    ):
        help_links.append(
            {
                "title": "腾讯云策略管理",
                "url": CAM_POLICY_URL,
                "why": "当前身份有效但权限不足，需要补充本次 API 所需的最小权限。",
            }
        )
        help_links.append(
            {
                "title": "腾讯云访问管理文档",
                "url": CAM_DOC_URL,
                "why": "了解 CAM 用户和策略授权。",
            }
        )
    return attach({
        "status": status,
        "region": region,
        "ignored_environment_region": ignored_region,
        "credential_source": credential_source,
        "validation_api": "sts:GetCallerIdentity",
        "error_code": error_code,
        "diagnosis": diagnosis,
        "next_action": next_action,
        "request_id": request_id,
        "identity_details_exposed": False,
        "cloud_writes": [],
        "local_writes": [],
        "help_links": help_links,
    }, phase="credential_validation", status=progress_status,
    completed_steps=["读取并检查 AK/SK"] if status in ("valid", "invalid", "failed") else [],
    current_step=None if status == "valid" else "等待有效的完整 AK/SK" ,
    next_action=next_action,
    expected_result="STS GetCallerIdentity 返回成功" if status != "valid" else "可以继续 CLS 资源计划",
    error_code=error_code,
    )


def emit(payload: Dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def classify_error(code: str) -> Tuple[str, str, int]:
    if code == "AuthFailure.SecretIdNotFound":
        return (
            "SecretId 不存在或无效；这不是地域或 CLS 权限问题。",
            "取得有效 SecretId，并确认 SecretKey 来自同一密钥对后重新检查。",
            INVALID_CREDENTIALS,
        )
    if code == "AuthFailure.SignatureFailure":
        return (
            "签名失败，常见原因是 SecretKey 错误、密钥对不匹配、空白字符或本机时间异常。",
            "重新复制同一密钥对并检查本机时间，然后重新检查。",
            INVALID_CREDENTIALS,
        )
    if code.startswith("AuthFailure"):
        return (
            "腾讯云拒绝了当前凭证，密钥对未通过身份校验。",
            "根据错误码检查密钥状态和密钥对是否匹配。",
            INVALID_CREDENTIALS,
        )
    if code == "UnauthorizedOperation" or code.startswith("Unauthorized"):
        return (
            "凭证请求被权限策略拒绝。",
            "补充 sts:GetCallerIdentity 权限，或改用具备该权限的身份。",
            VALIDATION_FAILED,
        )
    if code.startswith("RequestLimitExceeded"):
        return ("STS 请求触发限频。", "稍后重试，不需要重置密钥。", VALIDATION_FAILED)
    return (
        "STS 凭证预检失败。",
        "根据 API 错误码和 RequestId 排查网络或服务问题。",
        VALIDATION_FAILED,
    )


def resolve_region(prompt_region: str) -> str:
    region = prompt_region.strip().lower()
    if not REGION_PATTERN.fullmatch(region):
        raise ValueError("Invalid CLS Region format")
    return region


def validate_process_credentials(
    temporary_credential: bool,
    region: str,
    integration: str | None = None,
) -> tuple[str, str, str]:
    try:
        secret_id, secret_key, source = resolve_credential_pair(integration)
    except CredentialConfigurationError as exc:
        emit(
            result_payload(
                "missing",
                region=region,
                diagnosis=str(exc),
                next_action="配置一组完整凭证后重新检查。",
            )
        )
        raise SystemExit(MISSING_CREDENTIALS) from exc
    if temporary_credential and not os.environ.get("TENCENTCLOUD_TOKEN"):
        emit(result_payload("incomplete", region=region, diagnosis="临时密钥缺少 TENCENTCLOUD_TOKEN。", next_action="补充 Token，或改用完整长期密钥对。"))
        raise SystemExit(INCOMPLETE_CREDENTIALS)
    return secret_id, secret_key, source


class CommonStsCaller:
    def __init__(self, common_client: Any):
        self._client = common_client

    def get_caller_identity(self) -> Dict[str, Any]:
        response = self._client.call_json("GetCallerIdentity", {})
        if isinstance(response, dict):
            return response.get("Response", response)
        return {}


def generated_sts_available(sts_client: Any, models: Any) -> bool:
    return bool(
        sts_client is not None
        and models is not None
        and hasattr(sts_client.StsClient, "GetCallerIdentity")
        and hasattr(models, "GetCallerIdentityRequest")
    )


def build_sts_caller(region: str, cred: Any, client_profile: Any) -> Any:
    try:
        from tencentcloud.sts.v20180813 import models, sts_client
    except ImportError:
        models = None
        sts_client = None
    if not generated_sts_available(sts_client, models):
        from tencentcloud.common.common_client import CommonClient

        return CommonStsCaller(
            CommonClient("sts", "2018-08-13", cred, region, profile=client_profile)
        )

    class GeneratedStsCaller:
        def get_caller_identity(self) -> Any:
            client = sts_client.StsClient(cred, region, client_profile)
            return client.GetCallerIdentity(models.GetCallerIdentityRequest())

    return GeneratedStsCaller()


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate Tencent Cloud process credentials with STS")
    parser.add_argument("--region", required=True, help="Region from the user prompt")
    parser.add_argument("--integration", choices=ALL_INTEGRATIONS)
    parser.add_argument("--temporary-credential", action="store_true")
    args = parser.parse_args()

    try:
        region = resolve_region(args.region)
    except ValueError as exc:
        emit(result_payload("invalid_configuration", diagnosis=str(exc), next_action="明确并统一 Region 后重新检查。"))
        raise SystemExit(MISSING_CONFIGURATION)

    secret_id, secret_key, credential_source = validate_process_credentials(
        args.temporary_credential, region, args.integration
    )

    try:
        from tencentcloud.common import credential
        from tencentcloud.common.exception.tencent_cloud_sdk_exception import TencentCloudSDKException
        from tencentcloud.common.profile.client_profile import ClientProfile
        from tencentcloud.common.profile.http_profile import HttpProfile
    except ImportError:
        emit(
            result_payload(
                "failed",
                region=region,
                error_code="MissingDependency",
                diagnosis="缺少 tencentcloud-sdk-python-common。",
                next_action="你确认“安装 SDK 公共组件”后，我会安装腾讯云 Python SDK 公共组件；不会升级系统中的全产品 SDK。",
            )
        )
        raise SystemExit(MISSING_DEPENDENCY)

    token = os.environ.get("TENCENTCLOUD_TOKEN") if args.temporary_credential else None
    cred = credential.Credential(secret_id, secret_key, token)
    http_profile = HttpProfile()
    http_profile.endpoint = "sts.tencentcloudapi.com"
    client_profile = ClientProfile()
    client_profile.httpProfile = http_profile
    try:
        caller = build_sts_caller(region, cred, client_profile)
    except ImportError:
        emit(
            result_payload(
                "failed",
                region=region,
                error_code="MissingDependency",
                diagnosis="当前 SDK 缺少 STS Product Client 和 Common Client。",
                next_action="确认后安装或升级 tencentcloud-sdk-python-common。",
            )
        )
        raise SystemExit(MISSING_DEPENDENCY)

    try:
        caller.get_caller_identity()
    except TencentCloudSDKException as exc:
        code = exc.get_code() or "Unknown"
        diagnosis, next_action, exit_code = classify_error(code)
        emit(result_payload("invalid" if exit_code == INVALID_CREDENTIALS else "failed", region=region, error_code=code, diagnosis=diagnosis, next_action=next_action, request_id=exc.get_request_id() or None))
        raise SystemExit(exit_code)
    except Exception:
        emit(result_payload("failed", region=region, error_code="ClientError", diagnosis="STS 凭证预检在本地客户端阶段失败。", next_action="检查网络和 SDK 环境；错误输出不会包含凭证值。"))
        raise SystemExit(VALIDATION_FAILED)

    emit(
        result_payload(
            "valid",
            region=region,
            credential_source=credential_source,
        )
    )


if __name__ == "__main__":
    main()
