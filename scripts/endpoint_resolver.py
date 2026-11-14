#!/usr/bin/env python3
"""Resolve the CLS upload endpoint for each supported integration."""

from __future__ import annotations

from pathlib import Path
import sys
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from select_cls_endpoint import choose_endpoint, validate_region
from integration_catalog import ALL_INTEGRATIONS

SUPPORTED_INTEGRATIONS = {
    integration: "otlp_export" if integration == "langfuse" else "agent_plugin"
    for integration in ALL_INTEGRATIONS
}


def _normalize_host(value: str) -> str:
    host = value.strip().lower()
    for prefix in ("https://", "http://"):
        if host.startswith(prefix):
            host = host[len(prefix) :]
    return host.rstrip("/").split("/", 1)[0]


def resolve_upload_endpoint(
    region: str,
    integration: str,
    endpoint: str | None = None,
    *,
    probe: Callable[[str, float], bool] | None = None,
    timeout: float = 2.0,
) -> dict[str, Any]:
    """Return the selected host and integration-specific endpoint format.

    The user supplies only Region in the normal path. An explicit endpoint is
    retained for backwards compatibility and is validated against that Region.
    """
    normalized_region = validate_region(region)
    normalized_integration = integration.strip().lower()
    if normalized_integration not in SUPPORTED_INTEGRATIONS:
        raise ValueError(f"Unsupported integration: {integration}")

    internal = f"{normalized_region}.cls.tencentyun.com"
    public = f"{normalized_region}.cls.tencentcs.com"
    if endpoint:
        selected_host = _normalize_host(endpoint)
        if selected_host not in {internal, public}:
            raise ValueError(
                "Endpoint must belong to the selected Region and use a CLS public or internal host"
            )
        selection_reason = "explicit_user_endpoint"
        probes = None
    elif normalized_integration == "langfuse":
        selected_host = public
        selection_reason = "official_otlp_public_default"
        probes = None
    else:
        if probe is None:
            selected = choose_endpoint(normalized_region, timeout=timeout)
        else:
            selected = choose_endpoint(normalized_region, probe=probe, timeout=timeout)
        selected_host = selected.get("selected_endpoint")
        if not selected_host:
            raise RuntimeError("No reachable CLS upload endpoint for the selected Region")
        selection_reason = selected["selection_reason"]
        probes = selected["probes"]

    purpose = SUPPORTED_INTEGRATIONS[normalized_integration]
    formatted_endpoint = (
        f"https://{selected_host}/v1/traces"
        if purpose == "otlp_export"
        else selected_host
    )
    return {
        "region": normalized_region,
        "integration": normalized_integration,
        "purpose": purpose,
        "selected_host": selected_host,
        "selected_endpoint": formatted_endpoint,
        "network": "internal" if selected_host == internal else "public",
        "selection_reason": selection_reason,
        "probes": probes,
        "credentials_sent": False,
    }
