#!/usr/bin/env python3
"""Select a reachable CLS upload endpoint without sending credentials."""

from __future__ import annotations

import argparse
import json
import re
import socket
import ssl
from typing import Callable, Dict

NO_ENDPOINT = 9
REGION_PATTERN = re.compile(r"^[a-z]{2}-[a-z0-9-]+$")


def validate_region(region: str) -> str:
    value = region.strip().lower()
    if not REGION_PATTERN.fullmatch(value):
        raise ValueError("Invalid CLS Region format")
    return value


def probe_tls(host: str, timeout: float = 2.0) -> bool:
    context = ssl.create_default_context()
    try:
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        return False
    # CLS gateways may occasionally drop a handshake while under load. Two
    # bounded attempts avoid turning a transient TLS miss into a false
    # "no reachable endpoint" result without sending credentials or data.
    for _ in range(2):
        for family, socktype, proto, _, sockaddr in addresses:
            try:
                with socket.socket(family, socktype, proto) as raw:
                    raw.settimeout(timeout)
                    raw.connect(sockaddr)
                    with context.wrap_socket(raw, server_hostname=host):
                        return True
            except (OSError, ssl.SSLError):
                continue
    return False


def choose_endpoint(
    region: str,
    probe: Callable[[str, float], bool] = probe_tls,
    timeout: float = 2.0,
) -> Dict[str, object]:
    region = validate_region(region)
    internal = f"{region}.cls.tencentyun.com"
    public = f"{region}.cls.tencentcs.com"
    internal_ok = probe(internal, timeout)
    public_ok = probe(public, timeout)

    if internal_ok:
        selected = internal
        reason = "internal_only" if not public_ok else "both_reachable_prefer_internal"
    elif public_ok:
        selected = public
        reason = "public_only"
    else:
        selected = None
        reason = "no_reachable_endpoint"

    return {
        "region": region,
        "selected_endpoint": selected,
        "selection_reason": reason,
        "probes": {
            "internal": {"host": internal, "reachable": internal_ok},
            "public": {"host": public, "reachable": public_ok},
        },
        "credentials_sent": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Select a reachable CLS upload endpoint")
    parser.add_argument("--region", required=True)
    parser.add_argument("--timeout", type=float, default=2.0)
    args = parser.parse_args()
    if args.timeout <= 0 or args.timeout > 10:
        parser.error("--timeout must be greater than 0 and no more than 10 seconds")
    try:
        result = choose_endpoint(args.region, timeout=args.timeout)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not result["selected_endpoint"]:
        raise SystemExit(NO_ENDPOINT)


if __name__ == "__main__":
    main()
