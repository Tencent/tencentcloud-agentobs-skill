#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent 可观测查询 API 命令行工具（DescribeTraces / DescribeTrace / DescribeSpans /
DescribeSpan / DescribeSessions / DescribeSession）。

凭证来源优先级（与 SKILL.md 保持一致）：
  1. 当前进程环境变量 TENCENTCLOUD_SECRET_ID / TENCENTCLOUD_SECRET_KEY
  2. Skill 专属凭证文件 <Skill目录>/.credentials/credentials.env
  3. 本机 tccli 配置 ~/.tccli/default.credential
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import http.client
import json
import os
import random
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

SERVICE = "cls"
VERSION = "2020-10-16"
DEFAULT_REGION = "ap-beijing"

# 云 API 对外端点
ENDPOINT = "cls.tencentcloudapi.com"

ACTIONS = {
    "trace-list": "DescribeTraces",
    "trace": "DescribeTrace",
    "span-list": "DescribeSpans",
    "span": "DescribeSpan",
    "session-list": "DescribeSessions",
    "session": "DescribeSession",
}

MS_PER_DAY = 24 * 3600 * 1000


# ---------------------------------------------------------------- 凭证
SKILL_DIR = Path(__file__).resolve().parent.parent
CRED_ENV_FILE = SKILL_DIR / ".credentials" / "credentials.env"


class CredentialError(SystemExit):
    """凭证缺失或不可用，需要引导用户配置。"""


def _read_env_file(path: Path) -> Dict[str, str]:
    """只解析允许的 KEY=VALUE，不执行任何 Shell 语句。"""
    allowed = {"TENCENTCLOUD_SECRET_ID", "TENCENTCLOUD_SECRET_KEY",
               "TENCENTCLOUD_TOKEN"}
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
    """按优先级返回所有可能提供凭证的来源：(描述, 路径, 键值)。"""
    found = []
    env = {k: os.environ[k] for k in
           ("TENCENTCLOUD_SECRET_ID", "TENCENTCLOUD_SECRET_KEY") if k in os.environ}
    if env:
        found.append(("当前进程环境变量", "env", env))
    if CRED_ENV_FILE.exists():
        found.append(("Skill 专属凭证文件", str(CRED_ENV_FILE),
                      _read_env_file(CRED_ENV_FILE)))
    tccli = Path.home() / ".tccli" / "default.credential"
    if tccli.exists():
        try:
            data = json.loads(tccli.read_text())
            pair = {"TENCENTCLOUD_SECRET_ID":
                    data.get("secretId") or data.get("SecretId") or "",
                    "TENCENTCLOUD_SECRET_KEY":
                    data.get("secretKey") or data.get("SecretKey") or ""}
            if pair["TENCENTCLOUD_SECRET_ID"] and pair["TENCENTCLOUD_SECRET_KEY"]:
                found.append(("本机 tccli 配置", str(tccli), pair))
        except Exception:
            pass
    return found


def resolve_credentials() -> tuple[str, str]:
    for label, path, kv in credential_sources():
        sid = kv.get("TENCENTCLOUD_SECRET_ID", "").strip()
        skey = kv.get("TENCENTCLOUD_SECRET_KEY", "").strip()
        if sid and skey:
            return sid, skey
    # 未找到：给出可执行的引导，而不是一句报错
    raise CredentialError(
        "凭证未就绪，无法调用 AgentObs 查询。\n\n"
        "已完成：已检查环境变量、Skill 专属凭证文件、本机 tccli 配置，均未找到可用的 "
        "SecretId / SecretKey 组合。\n\n"
        "需要你完成（二选一，推荐第一种）：\n\n"
        "  方式一 · Skill 专属凭证文件（桌面 Agent 推荐）\n"
        f"    1) mkdir -p \"{CRED_ENV_FILE.parent}\"\n"
        f"    2) 在 {CRED_ENV_FILE} 中写入两行：\n"
        "       TENCENTCLOUD_SECRET_ID=<你的 SecretId>\n"
        "       TENCENTCLOUD_SECRET_KEY=<你的 SecretKey>\n"
        f"    3) chmod 600 \"{CRED_ENV_FILE}\"\n\n"
        "  方式二 · 复用本机已有的腾讯云 CLI 凭证\n"
        "    如果你本机已配置 tccli / 腾讯云 SDK 默认凭证，直接告知我，我来检查并复用。\n\n"
        "密钥获取：https://console.cloud.tencent.com/cam/capi\n"
        "不要把密钥直接发在对话里。配置完成后回复「已完成凭证配置」，我会重新检查。")


# ---------------------------------------------------------------- 签名与调用
def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def invoke(action: str, payload: Dict[str, Any], region: str,
           endpoint: str, timeout: int = 30) -> tuple[Dict[str, Any], float, int]:
    """返回 (Response 字典, 耗时ms, 响应字节数)"""
    secret_id, secret_key = resolve_credentials()
    ts = int(time.time())
    date = time.strftime("%Y-%m-%d", time.gmtime(ts))
    ct = "application/json; charset=utf-8"
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    hashed = hashlib.sha256(body.encode("utf-8")).hexdigest()
    # 注意：canonical header 名称必须全小写
    canonical = (f"POST\n/\n\ncontent-type:{ct}\nhost:{endpoint}\n"
                 f"x-tc-action:{action.lower()}\n\n"
                 f"content-type;host;x-tc-action\n{hashed}")
    scope = f"{date}/{SERVICE}/tc3_request"
    # 注意：签名对象是 StringToSign，不是 canonical 本身
    sts = (f"TC3-HMAC-SHA256\n{ts}\n{scope}\n"
           f"{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}")
    k = ("TC3" + secret_key).encode("utf-8")
    k = _sign(k, date)
    k = _sign(k, SERVICE)
    k = _sign(k, "tc3_request")
    headers = {
        "Authorization": (f"TC3-HMAC-SHA256 Credential={secret_id}/{scope}, "
                          f"SignedHeaders=content-type;host;x-tc-action, "
                          f"Signature={_sign(k, sts).hex()}"),
        "Content-Type": ct,
        "Date": time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(ts)),
        "X-TC-Action": action,
        "X-TC-Timestamp": str(ts),
        "X-TC-Version": VERSION,
        "X-TC-Region": region,
    }
    conn = http.client.HTTPSConnection(endpoint, timeout=timeout)
    t0 = time.perf_counter()
    try:
        conn.request("POST", "/", body=body.encode("utf-8"), headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        dt = (time.perf_counter() - t0) * 1000
    finally:
        conn.close()
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        raise SystemExit(f"[InvalidResponse] 响应不是合法 JSON（HTTP {resp.status}）：{raw[:300]!r}\n"
                         f"Action={action}  Region={region}  Endpoint={endpoint}  RequestId=-")
    result = data.get("Response", data)
    if "Error" in result:
        err = result["Error"]
        message = str(err.get("Message") or "")
        # 部分报错把 RequestId 拼在 Message 里（"... RequestId:[xxx]"），统一剥离后单独输出
        request_id = result.get("RequestId") or ""
        marker = "RequestId:["
        if marker in message:
            embedded = message[message.index(marker) + len(marker):].split("]", 1)[0]
            request_id = request_id or embedded
            message = message[: message.index(marker)].rstrip()
        raise SystemExit(
            f"[{err.get('Code')}] {message}\n"
            f"Action={action}  Region={region}  Endpoint={endpoint}  "
            f"RequestId={request_id or '-'}"
        )
    return result, dt, len(raw)


# ---------------------------------------------------------------- 时间解析
def parse_time(value: str) -> int:
    """支持 'now'、毫秒时间戳、'30m ago' / '2h ago' / '7d ago'、'2026-12-14 10:00'"""
    v = str(value).strip()
    if v.lower() == "now":
        return int(time.time() * 1000)
    if v.isdigit():
        return int(v)
    if v.lower().endswith(" ago"):
        num_unit = v[: -len(" ago")].strip()
        i = 0
        while i < len(num_unit) and num_unit[i].isdigit():
            i += 1
        if i == 0 or not num_unit[i:].strip():
            raise SystemExit(f"无法解析时间：{value}（示例：'2h ago' / '7d ago' / 毫秒时间戳）")
        num, unit = int(num_unit[:i]), num_unit[i:].strip().lower()
        mult = {"s": 1000, "m": 60_000, "h": 3_600_000,
                "d": 86_400_000, "w": 604_800_000}
        key = unit[0] if unit else "m"
        if key not in mult:
            raise SystemExit(f"无法解析时间：{value}")
        return int(time.time() * 1000) - num * mult[key]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return int(time.mktime(time.strptime(v, fmt)) * 1000)
        except ValueError:
            continue
    raise SystemExit(f"无法解析时间：{value}")


# ---------------------------------------------------------------- Filters
FILTER_PATTERN = __import__("re").compile(
    r"^\s*([A-Za-z0-9_.\-]+)\s*(>=|<=|!=|~|\^|>|<|=)(.*)$", __import__("re").S
)
_FILTER_OPS = {">=": "GTE", "<=": "LTE", "!=": "NE", "~": "LIKE", "^": "PREFIX",
               ">": "GT", "<": "LT", "=": "EQ"}


def build_filters(specs: List[str]) -> List[Dict[str, Any]]:
    """把 'Key=Value' / 'Key>=10' / 'Key~substr' / 'Key^prefix' 转成 Filter 列表。

    Filter 结构为 Name / Op / Values（Op 取 EQ/NE/GT/GTE/LT/LTE/LIKE/PREFIX）。
    Input / Output 只接受 PREFIX（语义为「包含」），传 `~` 时自动换成 PREFIX。
    Value 里可以再出现运算符字符（如 Metadata.url=https://a.com?x>=1），不会被误切。
    """
    content_keys = {"Input", "Output"}
    out: List[Dict[str, Any]] = []
    for spec in specs:
        m = FILTER_PATTERN.match(spec)
        if not m:
            raise SystemExit(f"无法解析过滤条件：{spec}（支持 = != ~ ^ > >= < <=）")
        name, token, value = m.group(1).strip(), m.group(2), m.group(3).strip()
        op = _FILTER_OPS[token]
        if op == "LIKE" and name in content_keys:
            op = "PREFIX"  # Input/Output 只认 PREFIX
        out.append({"Name": name, "Op": op, "Values": [value]})
    return out


# ---------------------------------------------------------------- 展示
def _fmt_ms(ms: Any) -> str:
    try:
        v = float(ms)
    except (TypeError, ValueError):
        return str(ms)
    if v >= 1000:
        return f"{v / 1000:.2f}s"
    return f"{v:.0f}ms"


def _truncate(text: Any, limit: int = 60) -> str:
    s = "" if text is None else str(text)
    s = s.replace("\n", "\\n")
    return s if len(s) <= limit else s[:limit] + "…"


def render_trace_list(resp: Dict[str, Any]) -> None:
    rows = resp.get("Traces", [])
    print(f"TotalCount={resp.get('TotalCount')}  返回 {len(rows)} 行")
    if not rows:
        return
    print(f"{'TraceId':<34}{'名称':<28}{'会话':<22}{'用户':<14}开始时间")
    for r in rows:
        ts = time.strftime("%m-%d %H:%M:%S",
                           time.localtime(r.get("StartTime", 0) / 1000))
        print(f"{r.get('TraceId', ''):<34}{_truncate(r.get('TraceName'), 26):<28}"
              f"{_truncate(r.get('SessionId'), 20):<22}"
              f"{_truncate(r.get('UserId'), 12):<14}{ts}")


def render_trace_detail(resp: Dict[str, Any], max_io: int = 200) -> None:
    for t in resp.get("Traces", []):
        print(f"\n=== Trace {t.get('TraceId')} ===")
        print(f"  名称      : {t.get('TraceName')}")
        print(f"  状态      : {t.get('StatusCode')}"
              + (f"  ({t.get('StatusMessage')})" if t.get("StatusMessage") else ""))
        print(f"  耗时      : {_fmt_ms(t.get('Duration'))}   Span 数: {t.get('SpanCount')}")
        print(f"  模型      : {t.get('Model')}")
        print(f"  Token     : in={t.get('InputTokens')} out={t.get('OutputTokens')} "
              f"total={t.get('TotalTokens')} reasoning={t.get('ReasoningTokens')}")
        print(f"  费用      : {t.get('TotalCost')}")
        print(f"  会话/用户 : {t.get('SessionId')} / {t.get('UserId')}")
        print(f"  输入      : {_truncate(t.get('Input'), max_io)}")
        print(f"  输出      : {_truncate(t.get('Output'), max_io)}")
    missing = resp.get("NotFoundTraceIds") or []
    if missing:
        print(f"\n未找到：{', '.join(missing)}")


def render_span_list(resp: Dict[str, Any]) -> None:
    rows = resp.get("Spans", [])
    print(f"TotalCount={resp.get('TotalCount')}  返回 {len(rows)} 行")
    if not rows:
        return
    print(f"{'SpanId':<18}{'类型':<11}{'名称':<30}{'模型/工具':<24}"
          f"{'耗时':<9}{'Token':<8}状态")
    for r in rows:
        print(f"{r.get('SpanId', ''):<18}{r.get('SpanKind', ''):<11}"
              f"{_truncate(r.get('Name'), 28):<30}"
              f"{_truncate(r.get('ModelOrTool'), 22):<24}"
              f"{_fmt_ms(r.get('Duration')):<9}"
              f"{r.get('TotalTokens', 0):<8}{r.get('StatusCode', '')}")


def render_span_detail(resp: Dict[str, Any], raw: bool = False, max_io: int = 200) -> None:
    for s in resp.get("Spans", []):
        print(f"\n=== Span {s.get('SpanId')} ===")
        derived = s.get("Derived") or {}
        print(f"  错误类型 : {derived.get('ErrorTypes') or '无'}")
        print(f"  总费用   : {derived.get('TotalCost')}  "
              f"(in={derived.get('InputCost')} out={derived.get('OutputCost')})")
        if raw:
            print("  --- SpanJson（原始日志，原样）---")
            print("  " + s.get("SpanJson", "").replace("\n", "\n  "))
        else:
            try:
                sj = json.loads(s.get("SpanJson", "{}"))
                attr = sj.get("attribute")
                if isinstance(attr, str):
                    attr = json.loads(attr)  # 双层编码
                print(f"  名称     : {sj.get('name')}   kind={sj.get('kind')}   "
                      f"status={sj.get('statusCode')}")
                dur_ns = sj.get("duration") or 0
                try:
                    dur_ns = float(dur_ns)  # 原始日志里是字符串
                except (TypeError, ValueError):
                    dur_ns = 0.0
                print(f"  duration : {_fmt_ms(dur_ns / 1_000_000)}"
                      f"（纳秒 {int(dur_ns)}）")
                if isinstance(attr, dict):
                    keep = {k: v for k, v in attr.items()
                            if k.startswith("gen_ai.") or k in
                            ("session.id", "user.id", "error.type", "tags")}
                    print(f"  属性({len(attr)} 个，展示 {len(keep)} 个业务键)：")
                    for k, v in keep.items():
                        print(f"    {k} = {_truncate(v, max_io)}")
            except Exception as exc:  # noqa: BLE001
                print(f"  （SpanJson 解析失败：{exc}）")
    missing = resp.get("NotFoundSpanIds") or []
    if missing:
        print(f"\n未找到：{', '.join(missing)}")


def render_session_list(resp: Dict[str, Any]) -> None:
    rows = resp.get("Sessions", [])
    print(f"TotalCount={resp.get('TotalCount')}  返回 {len(rows)} 行")
    if not rows:
        return
    print(f"{'SessionId':<32}{'用户':<14}{'开始':<18}{'结束':<18}")
    for r in rows:
        s = time.strftime("%m-%d %H:%M:%S", time.localtime(r.get("StartTime", 0) / 1000))
        e = time.strftime("%m-%d %H:%M:%S", time.localtime(r.get("EndTime", 0) / 1000))
        print(f"{_truncate(r.get('SessionId'), 30):<32}"
              f"{_truncate(r.get('UserId'), 12):<14}{s:<18}{e:<18}")


def render_session_detail(resp: Dict[str, Any], max_io: int = 200) -> None:
    for s in resp.get("Sessions", []):
        print(f"\n=== Session {s.get('SessionId')} ===")
        print(f"  用户     : {s.get('UserId')}")
        print(f"  时长     : {_fmt_ms(s.get('Duration'))}   Trace 数: {s.get('TraceCount')}")
        print(f"  模型     : {s.get('Model')}")
        print(f"  Token    : in={s.get('InputTokens')} out={s.get('OutputTokens')} "
              f"total={s.get('TotalTokens')} reasoning={s.get('ReasoningTokens')}")
        print(f"  费用     : {s.get('TotalCost')}")
        print(f"  输入     : {_truncate(s.get('Input'), max_io)}")
        print(f"  输出     : {_truncate(s.get('Output'), max_io)}")
    missing = resp.get("NotFoundSessionIds") or []
    if missing:
        print(f"\n未找到：{', '.join(missing)}")


RENDERERS = {
    "trace-list": render_trace_list,
    "trace": render_trace_detail,
    "span-list": render_span_list,
    "span": render_span_detail,
    "session-list": render_session_list,
    "session": render_session_detail,
}


# ---------------------------------------------------------------- 主流程
def chunked(seq: List[str], size: int = 10):
    for i in range(0, len(seq), size):
        yield seq[i: i + size]


def explain_error(msg: str) -> tuple[int, List[str]]:
    """把接口报错翻译成「定位 + 下一步」。返回 (退出码, 指引行)。"""
    code = ""
    if "[" in msg and "]" in msg:
        code = msg[msg.index("[") + 1: msg.index("]")]
    lower = msg.lower()

    if "action not support" in lower:
        return 3, [
            "  定位：后端路由层拒绝。该环境的后端未放行此 Action，",
            "        与 ApplicationId、参数、地域均无关。",
            "  这不是你的配置问题，重试和换地域都不会好转。",
            "",
            "  可以做的：",
            "    报障给 AgentObs 后端，附上上面的 RequestId",
            "",
            "  注意：DescribeTraces / DescribeSpans / DescribeSessions 都走这条路由，会一起失效；",
            "        而 trace / span / session 详情接口仍然可用（只要有 ID）。",
        ]
    if "rpc name" in lower and "invalid" in lower:
        return 3, [
            "  定位：后端路由层。该地域的 Describe* 请求被路由到了错误的内部服务",
            "        （报错里的 trpc 服务名不是 AgentObs 的），与 ApplicationId、参数无关。",
            "  常见原因：该地域的 AgentObs 服务尚未发布（如默认的 ap-beijing 仍在灰度）。",
            "",
            "  可以做的：",
            "    1) 用 --region 指定其他已发布的地域再试",
            "    2) 确认该地域已发布；如已发布仍报此错，附 RequestId 报障给 AgentObs 后端",
        ]
    if "client select" in lower or "fail to get instances" in lower:
        return 3, [
            "  定位：后端路由层。该地域没有可用的 AgentObs 服务实例。",
            "  下一步：确认 --region 是否为已开放的地域；仍未解决请报障（附 RequestId）。",
        ]
    if "unsupportedregion" in lower or "not support this region" in lower:
        return 1, ["  定位：地域白名单。该地域未开放此 Action。",
                   "  下一步：核对 --region 是否与应用所在 Region 一致。"]
    if "signaturefailure" in lower:
        return 1, ["  定位：签名层。密钥无效或有误。",
                   "  下一步：核对 CAM 里密钥是否启用、是否被禁用或删除。"]
    if "unauthorizedoperation" in lower:
        return 1, ["  定位：权限层。身份有效但权限不足。",
                   "  下一步：去策略管理补 CLS 读权限，不要重建密钥。"]
    if "application not found" in lower:
        return 1, ["  定位：业务层。应用不存在或地域不匹配。",
                   "  下一步：核对 ApplicationId 与 --region。"]
    if code == "InvalidAction":
        return 1, ["  定位：网关路由层。该 Action 未在此环境部署。",
                   "  下一步：确认地域正确，或该接口尚未对外开放。"]
    if code in ("MissingParameter", "UnknownParameter", "InvalidParameter"):
        return 1, ["  定位：网关参数校验层。Action 存在，但入参不被接受。",
                   "  下一步：按报错提示核对参数名与取值。"]
    return 1, ["  定位：未识别的错误，请保留 RequestId 报障。"]


def cmd_check(args) -> int:
    """前置自检：凭证来源、文件权限、身份与目标应用连通性。"""
    print("AgentObs 查询 · 环境自检\n")

    # 1. 凭证
    sources = credential_sources()
    if not sources:
        print("[1/3] 凭证：未找到")
        try:
            resolve_credentials()
        except SystemExit as exc:
            print(f"\n{exc}")
        return 2

    print("[1/3] 凭证")
    usable = None
    for label, path, kv in sources:
        sid = kv.get("TENCENTCLOUD_SECRET_ID", "").strip()
        skey = kv.get("TENCENTCLOUD_SECRET_KEY", "").strip()
        complete = bool(sid and skey)
        mark = "✓" if complete else "✗"
        print(f"  {mark} {label}：{path}")
        if complete:
            print(f"    SecretId：{sid[:4]}…（{len(sid)} 位，仅示意）")
        else:
            print("    凭证不完整（需要同时提供 SecretId 与 SecretKey）")
        if complete and usable is None:
            usable = label
    if CRED_ENV_FILE.exists() and not _perm_ok(CRED_ENV_FILE):
        print(f"  ! 文件权限过宽，建议：chmod 600 \"{CRED_ENV_FILE}\"")
    if not usable:
        print("\n没有可用的完整凭证。请按上方指引配置后重试。")
        return 2
    print(f"  当前使用：{usable}")

    # 2. 端到端连通性
    print("\n[2/3] 接口连通性")
    print(f"  端点：{ENDPOINT}  地域：{args.region}")
    if not args.app:
        print("  未传 --app，只完成了凭证检查（1/3）。")
        return 0
    try:
        resp, elapsed, _ = invoke(
            "DescribeTraces",
            {"ApplicationId": args.app, "From": parse_time("1h ago"),
             "To": parse_time("now"), "Limit": 1},
            args.region, ENDPOINT)
    except SystemExit as exc:
        msg = str(exc)
        print("  ✗ 调用失败：" + msg.replace("\n", "\n    "))
        print()
        rc, lines = explain_error(msg)
        for line in lines:
            print(line)
        return rc
    print(f"  ✓ 调用成功（{elapsed:.0f}ms）")

    # 3. 应用数据
    print("\n[3/3] 应用数据")
    print(f"  应用：{args.app}")
    print(f"  最近 1 小时 Trace 数：{resp.get('TotalCount', 0)}")
    if resp.get("TotalCount", 0) == 0:
        print("  暂无数据。可能该时段没有流量，或该应用还没有上报。")
    print("\n自检通过，可以开始查询。")
    return 0


def run_main() -> int:
    ap = argparse.ArgumentParser(
        description="腾讯云 AgentObs 查询：Trace / Span / 会话")
    ap.add_argument("command", choices=list(ACTIONS) + ["check"],
                    help="要调用的接口；check 为环境自检")
    ap.add_argument("--app", help="ApplicationId（应用 ID）；除 check 外必填")
    ap.add_argument("--region", default=DEFAULT_REGION, help=f"地域，默认 {DEFAULT_REGION}")
    ap.add_argument("--from", dest="from_", help="起始时间：'2h ago' / 毫秒 / '2026-12-14 10:00'")
    ap.add_argument("--to", dest="to_", default="now", help="结束时间，默认 now")
    ap.add_argument("--filter", action="append", default=[], metavar="KEY=VAL",
                    help="过滤条件，可多次，如 --filter ModelOrTool=glm-5.3-flash "
                         "--filter Duration>=1000；运算符 = != ~ ^ > >= < <=")
    ap.add_argument("--order-by", help="排序字段：Trace 列表 StartTime/Duration/TotalTokens/TotalCost/ReactRound；"
                                       "Span 列表 StartTime/Duration/TotalTokens/ReactRound；"
                                       "Session 列表 EndTime/StartTime/Duration/TraceCount/TotalTokens/TotalCost。"
                                       "不传时用各接口默认（StartTime / EndTime）")
    ap.add_argument("--order", choices=["Asc", "Desc"], default="Desc")
    ap.add_argument("--limit", type=int, default=20, help="分页大小，最大 100")
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--ids", help="详情接口的 ID 列表，逗号分隔（trace/span/session）")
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
    if not args.app:
        ap.error("除 check 外，--app 必填")

    endpoint = ENDPOINT
    action = ACTIONS[args.command]
    filters = build_filters(args.filter)

    # ---- 组装入参 ----
    payload: Dict[str, Any] = {"ApplicationId": args.app}
    if args.command in ("trace-list", "span-list", "session-list"):
        # 带 TraceId/SessionId 的 Equals 条件时可以不传时间
        has_id_filter = any(f["Name"] in ("TraceId", "SessionId") and f["Op"] == "EQ"
                            for f in filters)
        if args.from_ or not has_id_filter:
            payload["From"] = parse_time(args.from_ or "1h ago")
            payload["To"] = parse_time(args.to_)
        if filters:
            payload["Filters"] = filters
        if args.order_by:
            payload["OrderBy"] = args.order_by
            payload["Order"] = args.order
        payload["Limit"] = min(args.limit, 100)
        payload["Offset"] = args.offset
    elif args.command in ("trace", "session"):
        if not args.ids:
            raise SystemExit(f"{args.command} 需要 --ids（1~10 个，逗号分隔）")
        ids = [i.strip() for i in args.ids.split(",") if i.strip()]
        if len(ids) > 10:
            print(f"注意：{args.command} 每次最多 10 个 ID，已截取前 10 个（共 {len(ids)} 个）。"
                  "可用脚本分批调用。", file=sys.stderr)
        key = "TraceIds" if args.command == "trace" else "SessionIds"
        payload[key] = ids[:10]
        payload["MaxInputOutputLength"] = max(1, min(args.max_io, 200))
    elif args.command == "span":
        if not args.ids:
            raise SystemExit("span 需要 --ids（1~10 个，逗号分隔）")
        ids = [i.strip() for i in args.ids.split(",") if i.strip()]
        if len(ids) > 10:
            print(f"注意：span 每次最多 10 个 ID，已截取前 10 个（共 {len(ids)} 个）。"
                  "可用脚本分批调用。", file=sys.stderr)
        payload["SpanIds"] = ids[:10]
        if args.from_:
            payload["StartTime"] = parse_time(args.from_)

    # ---- 列表接口：--fetch-all 自动翻页 ----
    if args.fetch_all and args.command in ("trace-list", "span-list", "session-list"):
        key = {"trace-list": "Traces", "span-list": "Spans",
               "session-list": "Sessions"}[args.command]
        all_rows: List[Dict[str, Any]] = []
        total = 0
        offset = args.offset
        page = min(args.limit, 100)
        while True:
            payload["Limit"] = page
            payload["Offset"] = offset
            resp, _, _ = invoke(action, payload, args.region, ENDPOINT)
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
            RENDERERS[args.command](merged)
            if len(all_rows) >= args.limit and total > len(all_rows):
                print(f"\n（已取 {len(all_rows)}/{total} 行，受 --limit {args.limit} 限制；加大 --limit 可继续翻页）")
            elif total > len(all_rows):
                print(f"\n（接口只返回了 {len(all_rows)}/{total} 行，可能需要缩小时间范围后重试）")
        return 0

    resp, elapsed, size = invoke(action, payload, args.region, ENDPOINT)
    if args.json:
        print(json.dumps(resp, ensure_ascii=False, indent=2))
    else:
        if args.command == "span":
            render_span_detail(resp, raw=args.raw_span, max_io=args.max_io)
        elif args.command == "trace":
            render_trace_detail(resp, max_io=args.max_io)
        elif args.command == "session":
            render_session_detail(resp, max_io=args.max_io)
        else:
            RENDERERS[args.command](resp)
        print(f"\n[{action}] {elapsed:.0f}ms  {size}B  RequestId={resp.get('RequestId')}")
    return 0


def main() -> int:
    try:
        return run_main()
    except SystemExit as exc:
        msg = str(exc)
        if not isinstance(exc.code, str) or not msg.strip():
            raise  # argparse 的 usage 退出、或非字符串退出码，原样抛出
        # invoke 抛出的接口报错（带 Action=/RequestId=）：打印错误 + 分层指引（与 check 同源）；
        # 本地参数类报错（如时间格式）只打印原因，不套「报障」模板。
        print(msg)
        if "Action=" not in msg:
            return 1
        rc, lines = explain_error(msg)
        print()
        for line in lines:
            print(line)
        return rc


if __name__ == "__main__":
    sys.exit(main())
