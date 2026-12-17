#!/usr/bin/env python3
"""Check Tencent Cloud SDK capabilities before CLS resource confirmation."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict

sys.path.insert(0, str(Path(__file__).resolve().parent))
from progress import attach

sys.dont_write_bytecode = True

REGION_PATTERN = re.compile(r"^[a-z]{2}-[a-z0-9-]+$")


def evaluate_capabilities(
    generated: Dict[str, bool], common_available: bool
) -> Dict[str, Any]:
    resource_generated = all(
        generated[action]
        for action in (
            "CreateAgentApplication",
            "DescribeAgentApplications",
            "CreateLogset",
            "DescribeLogsets",
            "Filter",
        )
    )
    resource_mode = (
        "generated_client"
        if resource_generated
        else "common_client" if common_available else "unavailable"
    )
    trace_query_mode = (
        "generated_client"
        if generated["DescribeTraces"]
        else "common_client" if common_available else "unavailable"
    )
    compatible = resource_mode != "unavailable" and trace_query_mode != "unavailable"
    return attach({
        "status": "compatible" if compatible else "failed",
        "python": sys.executable,
        "generated_actions": generated,
        "common_client_available": common_available,
        "resource_client_mode": resource_mode,
        "trace_query_client_mode": trace_query_mode,
        "error_code": None if compatible else "SDK_CAPABILITY_MISSING",
        "next_action": (
            None
            if compatible
            else "你确认“安装 SDK 公共组件”后，我会安装 tencentcloud-sdk-python-common；不会升级系统全产品 SDK。"
        ),
        "local_writes": [],
        "cloud_writes": [],
    }, phase="sdk_capability_check",
    status="completed" if compatible else "blocked",
    completed_steps=["检查 Python SDK、Common Client 和 Trace 查询能力"],
    current_step=None if compatible else "处理 SDK 能力缺失",
    next_action=None if compatible else "确认后安装 tencentcloud-sdk-python-common。",
    expected_result="获得可用于资源操作和 Trace 查询的 SDK Client" if not compatible else "SDK 能力兼容，可以继续资源计划",
    error_code=None if compatible else "SDK_CAPABILITY_MISSING",
    )


def inspect_capabilities() -> Dict[str, Any]:
    generated = {
        "CreateAgentApplication": False,
        "DescribeAgentApplications": False,
        "CreateLogset": False,
        "DescribeLogsets": False,
        "DescribeTraces": False,
        "Filter": False,
    }
    try:
        from tencentcloud.common.common_client import CommonClient  # noqa: F401
    except ImportError:
        common_available = False
    else:
        common_available = True
    try:
        from tencentcloud.cls.v20201016 import cls_client, models
    except ImportError:
        cls_client = None
        models = None
    if cls_client is not None:
        for action in generated:
            if action == "Filter":
                generated[action] = hasattr(models, "Filter")
            else:
                generated[action] = bool(
                    hasattr(cls_client.ClsClient, action)
                    and hasattr(models, f"{action}Request")
                )
    return evaluate_capabilities(generated, common_available)


def main() -> None:
    parser = argparse.ArgumentParser(description="Check CLS SDK capabilities")
    parser.add_argument("--region", required=True)
    args = parser.parse_args()
    region = args.region.strip().lower()
    if not REGION_PATTERN.fullmatch(region):
        raise SystemExit("Invalid CLS Region format")
    payload = inspect_capabilities()
    payload["region"] = region
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if payload["status"] != "compatible":
        raise SystemExit(7)


if __name__ == "__main__":
    main()
