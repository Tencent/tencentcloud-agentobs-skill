# Python 接入模板

Use these templates for Python projects. 采用 iWiki 方案 0：**标准 OTLP/HTTP Exporter 直传**（零自定义 Exporter 代码）。

Do not ask the user to paste real credentials into chat. All runtime configuration must come from the process environment; do not generate or load `.env` files.

## Dependencies

使用标准 OpenTelemetry OTLP Exporter，无需 `tencentcloud-cls-sdk-python`，也不涉及
`protobuf<4` 冲突或 `--no-deps` 安装，字段映射由 OTLP 协议保障。

先读取项目的 `requires-python` 和现有虚拟环境，复用项目已有环境；没有时，经用户允许后
创建独立虚拟环境。以下命令中的 `python` 代表选定解释器，不要假定系统一定存在该命令。

```bash
python -m pip install "langfuse==3.15.0" "opentelemetry-sdk==1.45.2" "opentelemetry-exporter-otlp==1.45.2"
```

现有项目优先遵循其 lockfile 和已安装版本，不主动升级 LangChain、模型 SDK 或其他无关依赖。
Langfuse 3.x/4.x 均可使用标准 `OTLPSpanExporter`。必须通过 `span_exporter=` 和
`tracer_provider=` 显式绑定到 Langfuse 客户端，避免 `get_client()` 创建第二个默认出口。

`tencentcloud-sdk-python` 只用于 Skill 独立辅助环境中的资源配置和 SearchLog 回查
（见 `Optional verify_upload.py`），不要装进业务 Python 环境。

## Required environment variables

Configure these in the IDE, container, CI, or Agent launch environment. This is a variable list, not a file template.

方案 0 **不需要** `CLS_ENDPOINT`，Endpoint 由 `CLS_DEFAULT_REGION` 拼接为
`https://<region>.cls.tencentcs.com/v1/traces`。

API Key 鉴权（默认推荐）：

```text
CLS_DEFAULT_REGION=ap-guangzhou
CLS_TOPIC_ID=
CLS_API_KEY=
SERVICE_NAME=my-llm-app
```

SecretId/SecretKey 鉴权：把 `CLS_API_KEY` 换成两行：

```text
TENCENTCLOUD_SECRET_ID=
TENCENTCLOUD_SECRET_KEY=
```

`CLS_TOPIC_ID` 优先由 `scripts/ensure_agent_application.py` 自动创建/复用 Agent 应用后产出，
用户也可去 CLS 控制台「日志主题」页手工获取（UUID 格式，注意不是 `agent-app-xxx` 应用 ID）。

Langfuse Python SDK 启动时会校验密钥存在，填任意非空占位值即可（数据不会发往 Langfuse Cloud）：

```text
LANGFUSE_PUBLIC_KEY=pk-placeholder
LANGFUSE_SECRET_KEY=sk-placeholder
```

## Endpoint selection

Endpoint 由 region 拼接生成，格式 `https://<region>.cls.tencentcs.com/v1/traces`：

1. 默认使用公网 `https://<region>.cls.tencentcs.com/v1/traces`。
2. 用户明确说明业务部署在腾讯云同地域 VPC/CVM 并选择内网访问时，使用
   `https://<region>.cls.tencentyun.com/v1/traces`。
3. 不根据当前开发机、项目目录或 CLS 资源地域推断业务网络环境。始终使用 HTTPS；API Key 与 AK/SK 都随请求头发送，禁止改成明文 HTTP，即使测试环境也不例外。CLS API Key 模式改用 `CLS_API_KEY` + `x-cls-apikey` header（由 `scripts/langfuse_integration.py --auth api-key` 生成，不拼 Basic 头）。
4. 跨地域上报时可在 headers 追加 `"x-cross-region": "<源地域>"`。

## instrumentation.py（API Key 模式，默认推荐）

由 `scripts/langfuse_integration.py --auth api-key` 生成。与下方 AK/SK 版本的差异只有凭证读取和 headers 两处，并删除 `import base64` 与 Basic 拼接：

```python
_api_key = os.environ["CLS_API_KEY"]
_topic_id = os.environ["CLS_TOPIC_ID"]

exporter = OTLPSpanExporter(
    endpoint=endpoint,
    headers={"x-cls-apikey": _api_key, "topic_id": _topic_id},
)
```

## instrumentation.py

覆盖全局 `TracerProvider`，用标准 `OTLPSpanExporter` 通过 HTTP Basic 鉴权
（`base64(SecretId:SecretKey)`）和 `topic_id` header 上报到 CLS，无需自定义 Exporter 文件。
必须在任何 langfuse 模块导入之前完成初始化。

```python
import os
import base64
import re
from urllib.parse import urlparse

os.environ.setdefault("LANGFUSE_PUBLIC_KEY", "pk-placeholder")
os.environ.setdefault("LANGFUSE_SECRET_KEY", "sk-placeholder")

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.resources import Resource
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

secret_id = os.environ["TENCENTCLOUD_SECRET_ID"]
secret_key = os.environ["TENCENTCLOUD_SECRET_KEY"]
token = os.environ.get("TENCENTCLOUD_TOKEN")
region = os.environ["CLS_DEFAULT_REGION"].strip().lower()
topic_id = os.environ["CLS_TOPIC_ID"]
if not re.fullmatch(r"[a-z]{2}-[a-z0-9-]+", region):
    raise ValueError("Invalid CLS_DEFAULT_REGION")
endpoint_host = f"{region}.cls.tencentcs.com"
endpoint = f"https://{endpoint_host}/v1/traces"
parsed = urlparse(endpoint)
if parsed.scheme != "https" or parsed.hostname != endpoint_host:
    raise ValueError("Unsafe CLS OTLP endpoint")

username = f"{secret_id}#{token}" if token else secret_id
auth = base64.b64encode(f"{username}:{secret_key}".encode()).decode()

provider = TracerProvider(
    resource=Resource.create({
        "service.name": os.environ.get("SERVICE_NAME", "my-llm-app"),
        "deployment.environment": os.environ.get("ENV", "dev"),
    })
)
exporter = OTLPSpanExporter(
    endpoint=endpoint,
    headers={
        "Authorization": f"Basic {auth}",
        "topic_id": topic_id,
    },
)
trace.set_tracer_provider(provider)

# 必须在设置好 TracerProvider 之后再导入 langfuse，并显式把 Langfuse 客户端绑定到该 Provider。
# 仅调用 get_client() 可能创建第二个默认出口，产生重复上报或额外的 401 日志。
from langfuse import Langfuse

langfuse_client = Langfuse(
    public_key=os.environ["LANGFUSE_PUBLIC_KEY"],
    secret_key=os.environ["LANGFUSE_SECRET_KEY"],
    tracer_provider=provider,
    span_exporter=exporter,
    flush_at=512,
    flush_interval=5,
)
```

## Entry Example

Import instrumentation before any Langfuse, OpenAI, LangChain, or other instrumented libraries.
退出前必须 `instrumentation.langfuse_client.flush()`，否则短生命周期脚本最后一批 span 会丢。

```python
import instrumentation

from langfuse import observe, propagate_attributes
from langfuse.openai import openai


@observe(name="chat", as_type="generation")
def chat(user_message: str):
    with propagate_attributes(
        user_id="u-123",
        session_id="s-456",
        tags=["model:gpt-4o"],
    ):
        return openai.chat.completions.create(
            model="gpt-4o",
            messages=[{"role": "user", "content": user_message}],
        )


if __name__ == "__main__":
    chat("你好")
    instrumentation.langfuse_client.flush()
```

## LangChain Callback

For Langfuse LangChain tracing, pass user/session/tags through callback metadata:

```python
import instrumentation

from langfuse.langchain import CallbackHandler

handler = CallbackHandler()
result = agent.invoke(
    {"input": user_message},
    config={
     "callbacks": [handler],
        "metadata": {
            "langfuse_user_id": "u-123",
            "langfuse_session_id": "s-456",
      "langfuse_tags": ["langchain"],
        },
    },
)
instrumentation.langfuse_client.flush()
trace_id = handler.last_trace_id
```

## 进阶配置（可选）

**采样**：在 `TracerProvider(sampler=...)` 配置采样策略，如
`ParentBased(TraceIdRatioBased(0.1))`（来自 `opentelemetry.sdk.trace.sampling`），
生产环境推荐按比例采样。

**跨地域**：headers 追加 `"x-cross-region": "<源地域>"`。

**传输安全**：必须保持 HTTPS。禁止使用明文 HTTP 发送包含 Basic AK/SK 的请求。

## Optional verify_upload.py

Only generate this file when the user asks for local verification or has `tencentcloud-sdk-python` installed.
这是分析/回查用的辅助脚本，跑在 Skill 辅助环境，与业务上报链路无关。

```python
import json
import os
import time

from tencentcloud.cls.v20201016 import cls_client, models
from tencentcloud.common import credential
from tencentcloud.common.profile.client_profile import ClientProfile
from tencentcloud.common.profile.http_profile import HttpProfile

cred = credential.Credential(
    os.environ["TENCENTCLOUD_SECRET_ID"],
    os.environ["TENCENTCLOUD_SECRET_KEY"],
)
http_profile = HttpProfile()
http_profile.endpoint = "cls.tencentcloudapi.com"
client_profile = ClientProfile()
client_profile.httpProfile = http_profile
client = cls_client.ClsClient(
    cred,
    os.environ.get("CLS_DEFAULT_REGION", "ap-guangzhou"),
    client_profile,
)

req = models.SearchLogRequest()
req.TopicId = os.environ["CLS_TOPIC_ID"]
req.Query = "* | SELECT traceID, spanID, name, duration, statusCode ORDER BY __TIMESTAMP__ DESC LIMIT 10"
req.From = int((time.time() - 3600) * 1000)
req.To = int(time.time() * 1000)
req.SyntaxRule = 1

resp = client.SearchLog(req)
result = json.loads(resp.to_json_string())
rows = result.get("AnalysisResults") or []
if rows:
    print("CLS verification succeeded:")
    print(json.dumps(rows, indent=2, ensure_ascii=False))
else:
    print("No CLS data found. Check business call, flush/shutdown, TopicID, region, credentials, and allowlist.")
```
