#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent 可观测查询 · API Key 模式（网关 HTTP API）。

走网关的六个 HTTP 路由（trace/list|detail、span/list|detail、session/list|detail），
鉴权为 Langfuse API Key 的 HTTP Basic（public key 作用户名、secret key 作密码）。
调用方不需要 ApplicationId / Region / 日志主题——网关后端按 key 所属项目决定可见数据。

凭证来源优先级：
  1. 当前进程环境变量 LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY
  2. Skill 专属凭证文件 <Skill目录>/.credentials/langfuse.env
     （也允许写在 .credentials/credentials.env 里，同名键）
  3. 询问用户后写入上面的凭证文件

命令与输出格式和直连云 API 的 agentobs_query.py 保持一致（相同的六命令 + check）。
"""
from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agentobs_query as base  # noqa: E402  复用时间解析/过滤解析/渲染

SKILL_DIR = Path(__file__).resolve().parent.parent
CRED_ENV_FILE = SKILL_DIR / ".credentials" / "langfuse.env"
CRED_ENV_FILE_ALT = SKILL_DIR / ".credentials" / "credentials.env"

# 网关基础地址（HTTP API）：由使用者自行填写，不内置默认域名。
# 来源：环境变量 AGENTOBS_GATEWAY_URL，或 Skill 专属文件 .credentials/gateway.env 中的同名键。
GATEWAY_ENV = "AGENTOBS_GATEWAY_URL"
GATEWAY_FILE = SKILL_DIR / ".credentials" / "gateway.env"

# 命令 → (资源, 动作)
ROUTES = {
    "trace-list": ("trace", "list"),
    "trace": ("trace", "detail"),
    "span-list": ("span", "list"),
    "span": ("span", "detail"),
    "session-list": ("session", "list"),
    "session": ("session", "detail"),
}

LIST_COMMANDS = ("trace-list", "span-list", "session-list")
DETAIL_COMMANDS = ("trace", "span", "session")

# 网关单页上限
MAX_LIMIT = 100
MAX_IDS = 10

# 网关支持的过滤组合（未列出的组合会被 10001 拒绝，按报错原文为准）
SUPPORTED_FILTERS = {
    "trace-list": [
        "TraceId = / SessionId = / UserId = / StatusCode = / Model =（EQ）",
        "Duration > >= < <=（数值）",
        "UserName ^（前缀）；Input~ / Output~（包含）",
    ],
    "span-list": [
        "TraceId = / SessionId = / UserId = / StatusCode = / SpanKind = / ModelOrTool =（EQ）",
        "Input~ / Output~（包含）",
    ],
    "session-list": ["SessionId = / UserId =（EQ）"],
}


# ---------------------------------------------------------------- 凭证
class CredentialError(SystemExit):
    """API Key 缺失或不可用，需要引导用户配置。"""


class GatewayConfigError(SystemExit):
    """网关地址未配置，需要用户填写 AGENTOBS_GATEWAY_URL。"""


def _read_env_file(path: Path) -> Dict[str, str]:
    """只解析允许的 KEY=VALUE，不执行任何 Shell 语句。"""
    allowed = {"LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL",
               "AGENTOBS_GATEWAY_URL"}
    out: Dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k.startswith("export "):
            k = k[len("export "):].strip()
        if k in allowed:
            out[k] = v.strip().strip('"').strip("'")
    return out


def _perm_ok(path: Path) -> bool:
    try:
        mode = path.stat().st_mode & 0o777
    except OSError:
        return False
    return mode in (0o600, 0o400)


def credential_sources() -> List[tuple[str, str, Dict[str, str]]]:
    """按优先级返回所有可能提供 API Key 的来源：(描述, 路径, 键值)。"""
    found = []
    env = {k: os.environ[k] for k in
           ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY") if k in os.environ}
    if env:
        found.append(("当前进程环境变量", "env", env))
    for path in (CRED_ENV_FILE, CRED_ENV_FILE_ALT, GATEWAY_FILE):
        if path.exists():
            kv = _read_env_file(path)
            if any(k in kv for k in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY")):
                label = "Skill 专属 API Key 文件" if path == CRED_ENV_FILE else "Skill 专属凭证文件"
                found.append((label, str(path), kv))
    return found


def resolve_keys() -> tuple[str, str]:
    for _label, _path, kv in credential_sources():
        pk = kv.get("LANGFUSE_PUBLIC_KEY", "").strip()
        sk = kv.get("LANGFUSE_SECRET_KEY", "").strip()
        if pk and sk:
            return pk, sk
    raise CredentialError(
        "API Key 未配置，无法走网关查询。\n\n"
        "已完成：已检查环境变量（LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY）、"
        "Skill 专属 API Key 文件，均未找到完整的一对 key。\n\n"
        "你需要完成（二选一）：\n\n"
        "  方式一 · 在对话里告诉我你的 API Key（public key + secret key）\n"
        "    我会把 key 写入本机 Skill 专属文件，后续无需重复提供。\n\n"
        "  方式二 · 自己写入 Skill 专属 API Key 文件（推荐）\n"
        f"    1) mkdir -p \"{CRED_ENV_FILE.parent}\"\n"
        f"    2) 在 {CRED_ENV_FILE} 中写入：\n"
        "       LANGFUSE_PUBLIC_KEY=<你的 public key>\n"
        "       LANGFUSE_SECRET_KEY=<你的 secret key>\n"
        f"    3) chmod 600 \"{CRED_ENV_FILE}\"\n\n"
        "API Key 在哪里拿：登录 Langfuse 控制台 → 项目 → Settings → API Keys，"
        "复制一对 public key（pk-lf-…）和 secret key（sk-lf-…）。\n"
        "配置完成后回复「已完成配置」，我会重新检查。")


def _gateway_from_files() -> str:
    """从 Skill 专属文件读取网关地址（gateway.env 优先，其次 langfuse.env / credentials.env）。"""
    for path in (GATEWAY_FILE, CRED_ENV_FILE, CRED_ENV_FILE_ALT):
        if path.exists():
            value = _read_env_file(path).get(GATEWAY_ENV, "").strip()
            if value:
                return value
    return ""


def _normalize_gateway(value: str) -> str:
    """把使用者填的地址规范成 API 基础地址（以 /api/v1 结尾）。

    只做两件事：缺协议时补 https://；路径不是 /api/v1 时补上 /api/v1。
    不做任何域名转换。
    """
    v = value.strip().rstrip("/")
    if "://" not in v:
        v = "https://" + v
    if not v.endswith("/api/v1"):
        v = v + "/api/v1"
    return v


def gateway_base() -> str:
    """返回网关 API 基础地址（以 /api/v1 结尾）。未配置时抛错并给出填写指引。"""
    raw = (os.environ.get(GATEWAY_ENV) or _gateway_from_files()).strip().rstrip("/")
    if not raw:
        raise GatewayConfigError(
            "未配置查询网关地址。\n\n"
            "API Key 模式需要先填写查询网关地址（由使用者自行提供，Skill 不内置任何域名）：\n\n"
            "  方式一 · 环境变量\n"
            f"    export {GATEWAY_ENV}=\"https://<网关域名>\"\n\n"
            "  方式二 · 写入 Skill 专属文件（推荐，一次配置长期生效）\n"
            f"    1) mkdir -p \"{GATEWAY_FILE.parent}\"\n"
            f"    2) 在 {GATEWAY_FILE} 中写入：\n"
            f"       {GATEWAY_ENV}=https://<网关域名>\n"
            f"    3) chmod 600 \"{GATEWAY_FILE}\"\n\n"
            "只写域名即可，脚本会自动补 https:// 与 /api/v1。"
        )
    return _normalize_gateway(raw)


def _basic_auth(pk: str, sk: str) -> str:
    return "Basic " + base64.b64encode(f"{pk}:{sk}".encode("utf-8")).decode("ascii")


# ---------------------------------------------------------------- 调用
class GatewayHTTPError(SystemExit):
    """网关返回非 200 HTTP（如 401 凭证无效）。"""


def _parse_response(raw: bytes, http_status: int, route_url: str) -> Dict[str, Any]:
    if http_status in (301, 302, 303, 307, 308):
        raise GatewayHTTPError(
            f"[HTTP {http_status}] 该地址返回重定向（通常是登录页），不是可用的查询网关。\n"
            f"Endpoint={route_url}")
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        raise GatewayHTTPError(
            f"[InvalidResponse] 响应不是合法 JSON（HTTP {http_status}）：{raw[:300]!r}\n"
            f"Endpoint={route_url}")
    if http_status != 200 or "Response" not in data:
        # 网关非 200：HTTP 401 等，形如 {"code":401,"message":"unauthorized: ..."}
        if isinstance(data, dict) and ("code" in data or "message" in data) and "Response" not in data:
            raise GatewayHTTPError(
                f"[HTTP {data.get('code', http_status)}] {data.get('message', '')}\n"
                f"Endpoint={route_url}")
        # 兜底：有些实现把错误包在 Response 里，交给 invoke 的 Response.Error 分支
        if isinstance(data, dict) and "Response" in data:
            return data
        raise GatewayHTTPError(
            f"[HTTP {http_status}] 非预期响应：{raw[:300]!r}\nEndpoint={route_url}")
    return data


def invoke(command: str, payload: Dict[str, Any], timeout: int = 30) -> tuple[Dict[str, Any], float, int]:
    """调用网关 HTTP API，返回 (Response 字典, 耗时ms, 响应字节数)。"""
    pk, sk = resolve_keys()
    resource, action = ROUTES[command]
    route_url = f"{gateway_base()}/{resource}/{action}"
    parsed = urllib.parse.urlparse(route_url)
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80),
                    timeout=timeout)
    path = parsed.path + (("?" + parsed.query) if parsed.query else "")
    t0 = time.perf_counter()
    try:
        try:
            conn.request("POST", path, body=body, headers={
                "Content-Type": "application/json",
                "Authorization": _basic_auth(pk, sk),
                "Accept": "application/json",
            })
            resp = conn.getresponse()
            raw = resp.read()
        except (OSError, http.client.HTTPException) as exc:
            raise GatewayHTTPError(
                f"[NetworkError] {type(exc).__name__}: {exc}\nEndpoint={route_url}")
        dt = (time.perf_counter() - t0) * 1000
    finally:
        conn.close()
    data = _parse_response(raw, resp.status, route_url)
    result = data.get("Response", data)
    if "Error" in result:
        err = result["Error"]
        message = str(err.get("Message") or "")
        request_id = result.get("RequestId") or ""
        marker = "RequestId:["
        if marker in message:
            embedded = message[message.index(marker) + len(marker):].split("]", 1)[0]
            request_id = request_id or embedded
            message = message[: message.index(marker)].rstrip()
        raise SystemExit(
            f"[{err.get('Code')}] {message}\n"
            f"Route={resource}/{action}  Endpoint={gateway_base()}  "
            f"RequestId={request_id or '-'}"
        )
    return result, dt, len(raw)


# ---------------------------------------------------------------- 报错解释（网关版）
def explain_error(msg: str) -> tuple[int, List[str]]:
    """把网关报错翻译成「定位 + 下一步」。返回 (退出码, 指引行)。"""
    lower = msg.lower()

    if "http 302" in lower or "http 301" in lower or "http 307" in lower or "重定向" in msg:
        return 1, [
            "  定位：该地址返回重定向，不是可直接调用的查询网关。",
            "  下一步：AGENTOBS_GATEWAY_URL 改填 API Key Basic 鉴权可直达的查询网关域名。",
        ]
    if "[networkerror]" in lower:
        return 1, [
            "  定位：网络层。TCP 连接或 TLS 握手失败（DNS 解析失败、网络策略拦截、代理证书不受信等）。",
            "  下一步：确认当前机器能访问该域名（curl -sv <地址>）；",
            "        若报 TLSV1_ALERT_ACCESS_DENIED，说明是出口网络策略拦截，换可访问的网络环境或代理。",
        ]
    if "unauthorized" in lower or "invalid credentials" in lower or "[http 401]" in lower:
        return 1, [
            "  定位：鉴权层。API Key 无效、不完整或被删除/轮换（网关按 Langfuse key 校验）。",
            "  下一步：到 Langfuse 控制台 → 项目 → Settings → API Keys",
            "        核对这对 key 是否还在、是否启用；必要时新生成一对后重新写入凭证文件。",
        ]
    if "code:10001" in lower or ("10001" in lower and "not supported" in lower):
        lines = ["  定位：网关过滤能力。该过滤字段/运算符组合未被网关开放。",
                 "  下一步：换用网关支持的过滤组合："]
        lines.append("    trace-list ：TraceId/SessionId/UserId/StatusCode/Model =；Duration > >= < <=；")
        lines.append("                 UserName ^；Input~ / Output~")
        lines.append("    span-list  ：TraceId/SessionId/UserId/StatusCode/SpanKind/ModelOrTool =；Input~ / Output~")
        lines.append("    session-list：SessionId / UserId =")
        lines.append("    注：Tags、Metadata、Environment、Name、NE/LIKE 等在网关未支持。")
        return 1, lines
    if "最大支持" in msg and "limit" in lower:
        return 1, ["  定位：参数校验。网关 Limit 最大 100（默认 20）。",
                   "  下一步：把 --limit 降到 ≤100，翻页用 --offset 或 --fetch-all。"]
    if "超过最大限制" in msg and "100" in msg or "ids" in lower and "最大限制" in msg:
        return 1, ["  定位：参数校验。详情接口一次最多 10 个 ID。",
                   "  下一步：用逗号分隔分批传 --ids（每批 ≤10）。"]
    if "缺少参数" in msg and "from" in lower or "缺少参数" in msg and "to" in lower:
        return 1, ["  定位：参数校验。列表接口必须同时传 From 与 To。",
                   "  下一步：用 --from / --to 指定时间范围（如 --from \"24h ago\"）。"]
    if "action not support" in lower:
        return 3, ["  定位：网关路由层。该环境未放行此路由，与 API Key 无关。",
                   "  下一步：报障给 AgentObs 网关并附 RequestId。"]
    if "rpc name" in lower and "invalid" in lower:
        return 3, ["  定位：后端路由层。网关后端的服务路由异常，与 API Key 无关。",
                   "  下一步：稍后重试；仍失败则附 RequestId 报障。"]
    if "signaturefailure" in lower:
        return 1, ["  定位：签名层。", "  下一步：核对网关密钥配置，重新生成 API Key 后重试。"]
    return 1, ["  定位：未识别的错误，请保留 RequestId 报障。"]


# ---------------------------------------------------------------- check
def cmd_check(args) -> int:
    """API Key 模式自检：凭证来源、连通性、可见数据量。"""
    print("AgentObs 查询（API Key 模式）· 环境自检\n")

    # 1. 凭证
    sources = credential_sources()
    if not sources:
        print("[1/3] API Key：未找到")
        try:
            resolve_keys()
        except SystemExit as exc:
            print(f"\n{exc}")
        return 2

    print("[1/3] API Key")
    usable = None
    for label, path, kv in sources:
        pk = kv.get("LANGFUSE_PUBLIC_KEY", "").strip()
        sk = kv.get("LANGFUSE_SECRET_KEY", "").strip()
        complete = bool(pk and sk)
        mark = "✓" if complete else "✗"
        print(f"  {mark} {label}：{path}")
        if pk:
            print(f"    Public Key：{pk[:10]}…（{len(pk)} 位，仅示意）")
        else:
            print("    缺少 LANGFUSE_PUBLIC_KEY")
        if not sk:
            print("    缺少 LANGFUSE_SECRET_KEY")
        if complete and usable is None:
            usable = label
    for path in (CRED_ENV_FILE, CRED_ENV_FILE_ALT):
        if path.exists() and not _perm_ok(path):
            print(f"  ! 文件权限过宽，建议：chmod 600 \"{path}\"")
            break
    if not usable:
        print("\n没有可用的完整 API Key 对。请按上方指引配置后重试。")
        return 2
    print(f"  当前使用：{usable}")

    # 2. 连通性（不传 ApplicationId / Region；网关按 key 决定可见数据）
    print("\n[2/3] 接口连通性")
    try:
        base_url = gateway_base()
    except SystemExit as exc:
        print(f"  ✗ {exc}")
        return 2
    print(f"  网关：{base_url}   鉴权：Langfuse API Key (HTTP Basic)")
    now = int(time.time() * 1000)
    try:
        resp, elapsed, _ = invoke("trace-list", {
            "From": now - 3600_000, "To": now, "Limit": 1})
    except SystemExit as exc:
        msg = str(exc)
        print("  ✗ 调用失败：" + msg.replace("\n", "\n    "))
        print()
        rc, lines = explain_error(msg)
        for line in lines:
            print(line)
        return rc
    print(f"  ✓ 调用成功（{elapsed:.0f}ms，trace/list）")

    # 3. 可见数据
    print("\n[3/3] 可见数据")
    print(f"  最近 1 小时 Trace 数：{resp.get('TotalCount', 0)}")
    try:
        resp7, _elapsed7, _ = invoke("trace-list", {
            "From": now - 7 * 86400_000, "To": now, "Limit": 1})
        print(f"  最近 7 天 Trace 数  ：{resp7.get('TotalCount', 0)}")
    except SystemExit:
        pass
    if resp.get("TotalCount", 0) == 0 and resp7.get("TotalCount", 0) == 0:
        print("  暂无可见数据（可能是该时间段没有流量，或这把 API Key 所属项目没有数据）。")
    print("\n自检通过，可以开始查询。")
    return 0


# ---------------------------------------------------------------- 主流程
def build_payload(args, filters: List[Dict[str, Any]]) -> Dict[str, Any]:
    cmd = args.command
    payload: Dict[str, Any] = {}
    if cmd in LIST_COMMANDS:
        # 网关要求 From/To 同时存在（缺一会报 InvalidParameter）
        payload["From"] = base.parse_time(args.from_ or "1h ago")
        payload["To"] = base.parse_time(args.to_)
        if filters:
            payload["Filters"] = filters
        if args.order_by:
            payload["OrderBy"] = args.order_by
            payload["Order"] = args.order
        payload["Limit"] = min(max(args.limit, 1), MAX_LIMIT)
        payload["Offset"] = max(args.offset, 0)
    elif cmd in ("trace", "session"):
        if not args.ids:
            raise SystemExit(f"{cmd} 需要 --ids（1~10 个，逗号分隔）")
        ids = [i.strip() for i in args.ids.split(",") if i.strip()]
        if len(ids) > MAX_IDS:
            print(f"注意：{cmd} 每次最多 {MAX_IDS} 个 ID，已截取前 {MAX_IDS} 个（共 {len(ids)} 个）。",
                  file=sys.stderr)
        key = "TraceIds" if cmd == "trace" else "SessionIds"
        payload[key] = ids[:MAX_IDS]
        payload["MaxInputOutputLength"] = max(1, min(args.max_io, 200))
    elif cmd == "span":
        if not args.ids:
            raise SystemExit("span 需要 --ids（1~10 个，逗号分隔）")
        ids = [i.strip() for i in args.ids.split(",") if i.strip()]
        if len(ids) > MAX_IDS:
            print(f"注意：span 每次最多 {MAX_IDS} 个 ID，已截取前 {MAX_IDS} 个（共 {len(ids)} 个）。",
                  file=sys.stderr)
        payload["SpanIds"] = ids[:MAX_IDS]
        if args.from_:
            payload["StartTime"] = base.parse_time(args.from_)
    return payload


def run_main() -> int:
    ap = argparse.ArgumentParser(
        description="腾讯云 AgentObs 查询 · API Key 模式（网关 HTTP API，无需 ApplicationId / Region）")
    ap.add_argument("command", choices=list(ROUTES) + ["check"],
                    help="要调用的接口；check 为环境自检")
    ap.add_argument("--app", help="(API Key 模式忽略；网关按 key 决定可见应用)")
    ap.add_argument("--region", help="(API Key 模式忽略；网关后端地域由部署决定)")
    ap.add_argument("--from", dest="from_", help="起始时间：'2h ago' / 毫秒 / '2026-12-14 10:00'")
    ap.add_argument("--to", dest="to_", default="now", help="结束时间，默认 now")
    ap.add_argument("--filter", action="append", default=[], metavar="KEY=VAL",
                    help="过滤条件，可多次；运算符 = != ~ ^ > >= < <=（网关仅部分字段/运算符开放）")
    ap.add_argument("--order-by", help="排序字段：Trace 列表 StartTime/Duration/TotalTokens/TotalCost/ReactRound；"
                                       "Span 列表 StartTime/Duration/TotalTokens/ReactRound；"
                                       "Session 列表 EndTime/StartTime/Duration/TraceCount/TotalTokens/TotalCost")
    ap.add_argument("--order", choices=["Asc", "Desc"], default="Desc")
    ap.add_argument("--limit", type=int, default=20, help="分页大小，最大 100（默认 20）")
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--ids", help="详情接口的 ID 列表，逗号分隔（trace/span/session，每批最多 10 个）")
    ap.add_argument("--max-io", type=int, default=200,
                    help="Input/Output 截断长度 1~200，默认 200")
    ap.add_argument("--fetch-all", action="store_true",
                    help="列表接口自动翻页取完（受 --limit 上限约束）")
    ap.add_argument("--json", action="store_true", help="输出原始 JSON")
    ap.add_argument("--raw-span", action="store_true",
                    help="span 命令直接打印 SpanJson 原文")
    args = ap.parse_args()

    if args.command == "check":
        return cmd_check(args)

    filters = base.build_filters(args.filter)

    # ---- 列表接口：--fetch-all 自动翻页 ----
    if args.fetch_all and args.command in LIST_COMMANDS:
        key = {"trace-list": "Traces", "span-list": "Spans",
               "session-list": "Sessions"}[args.command]
        payload = build_payload(args, filters)
        all_rows: List[Dict[str, Any]] = []
        total = 0
        offset = args.offset
        page = min(max(args.limit, 1), MAX_LIMIT)
        while True:
            payload["Limit"] = page
            payload["Offset"] = offset
            resp, _, _ = invoke(args.command, payload)
            total = resp.get("TotalCount", 0)
            rows = resp.get(key) or []
            all_rows.extend(rows)
            if len(all_rows) >= args.limit or len(rows) < page:
                break
            offset += page
        merged = {"TotalCount": total, key: all_rows[: args.limit]}
        if args.json:
            print(json.dumps(merged, ensure_ascii=False, indent=2))
        else:
            base.RENDERERS[args.command](merged)
            if total > len(all_rows):
                print(f"\n（已取 {len(all_rows)}/{total} 行，受 --limit {args.limit} 限制；加大 --limit 可继续翻页）")
        return 0

    payload = build_payload(args, filters)
    resp, elapsed, size = invoke(args.command, payload)
    if args.json:
        print(json.dumps(resp, ensure_ascii=False, indent=2))
    else:
        if args.command == "span":
            base.render_span_detail(resp, raw=args.raw_span, max_io=args.max_io)
        elif args.command == "trace":
            base.render_trace_detail(resp, max_io=args.max_io)
        elif args.command == "session":
            base.render_session_detail(resp, max_io=args.max_io)
        else:
            base.RENDERERS[args.command](resp)
        print(f"\n[{ROUTES[args.command][0]}/{ROUTES[args.command][1]}] {elapsed:.0f}ms  {size}B  "
              f"RequestId={resp.get('RequestId')}")
    return 0


def main() -> int:
    try:
        return run_main()
    except SystemExit as exc:
        msg = str(exc)
        if not isinstance(exc.code, str) or not msg.strip():
            raise
        print(msg)
        if "Endpoint=" not in msg:
            return 1
        rc, lines = explain_error(msg)
        print()
        for line in lines:
            print(line)
        return rc


if __name__ == "__main__":
    sys.exit(main())
