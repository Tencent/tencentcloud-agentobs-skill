# TypeScript 接入模板

Use these templates for TypeScript/Node.js projects. 采用 iWiki 方案 0：**标准 OTLP/HTTP Exporter 直传**（零自定义 Exporter 代码）。

Do not ask the user to paste real credentials into chat. All runtime configuration must come from the process environment; do not generate or load `.env` files.

## Dependencies

使用标准 OpenTelemetry OTLP/HTTP Exporter，无需 `tencentcloud-cls-sdk-nodejs`，字段映射由 OTLP 协议保障。

```bash
npm install --save-exact @langfuse/tracing@6.1.1 @langfuse/otel@6.1.1 @langfuse/openai@6.1.1 \
  @opentelemetry/sdk-node@0.223.2 \
  @opentelemetry/exporter-trace-otlp-proto@0.223.2 \
  openai
```

版本与 `scripts/langfuse_integration.py` 保持一致：`@langfuse/otel` 6.x 要求 OpenTelemetry JS exporter `<0.300.0`。`openai` 沿用项目已有版本。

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

## Endpoint selection

Endpoint 由 region 拼接生成，格式 `https://<region>.cls.tencentcs.com/v1/traces`：

1. 默认使用公网 `https://<region>.cls.tencentcs.com/v1/traces`。
2. 用户明确说明业务部署在腾讯云同地域 VPC/CVM 并选择内网访问时，使用
`https://<region>.cls.tencentyun.com/v1/traces`。
3. 不根据当前开发机、项目目录或 CLS 资源地域推断业务网络环境。始终使用 HTTPS；API Key 与 AK/SK 都随请求头发送，禁止改成明文 HTTP，即使测试环境也不例外。CLS API Key 模式改用 `CLS_API_KEY` + `x-cls-apikey` header（由 `scripts/langfuse_integration.py --auth api-key` 生成，不拼 Basic 头）。
4. 跨地域上报时可在 Header 追加 `x-cross-region: <源地域>`。

## instrumentation.ts（API Key 模式，默认推荐）

由 `scripts/langfuse_integration.py --auth api-key` 生成。与下方 AK/SK 版本的差异只有凭证读取和 headers，删除 `Buffer.from(...)` 的 Basic 拼接：

```typescript
const apiKey = process.env.CLS_API_KEY!;
const topicId = process.env.CLS_TOPIC_ID!;
if (!apiKey || !topicId) {
  throw new Error("Missing CLS_API_KEY or CLS_TOPIC_ID");
}

new OTLPTraceExporter({
  url: endpoint,
  headers: { "x-cls-apikey": apiKey, topic_id: topicId },
});
```

## instrumentation.ts

使用标准 `OTLPTraceExporter`，通过 HTTP Basic 鉴权（`base64(SecretId:SecretKey)`）
和 `topic_id` header 上报到 CLS，无需自定义 Exporter 文件。

```typescript
import { NodeSDK } from "@opentelemetry/sdk-node";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-proto";
import { LangfuseSpanProcessor } from "@langfuse/otel";

process.env.OTEL_SERVICE_NAME ??= process.env.SERVICE_NAME ?? "my-llm-app";

const secretId = process.env.TENCENTCLOUD_SECRET_ID!;
const secretKey = process.env.TENCENTCLOUD_SECRET_KEY!;
const token = process.env.TENCENTCLOUD_TOKEN;
const region = process.env.CLS_DEFAULT_REGION!.trim().toLowerCase();
const topicId = process.env.CLS_TOPIC_ID!;
if (!/^[a-z]{2}-[a-z0-9-]+$/.test(region)) {
  throw new Error("Invalid CLS_DEFAULT_REGION");
}
const endpointHost = `${region}.cls.tencentcs.com`;
const endpoint = new URL(`https://${endpointHost}/v1/traces`);
if (endpoint.protocol !== "https:" || endpoint.hostname !== endpointHost) {
  throw new Error("Unsafe CLS OTLP endpoint");
}

const username = token ? `${secretId}#${token}` : secretId;
const auth = Buffer.from(`${username}:${secretKey}`).toString("base64");

export const sdk = new NodeSDK({
  spanProcessors: [
    new LangfuseSpanProcessor({
      exporter: new OTLPTraceExporter({
        url: endpoint.toString(),
        headers: {
    Authorization: `Basic ${auth}`,
   topic_id: topicId,
        },
      }),
      flushAt: 512,
      flushInterval: 5000,
}),
  ],
});

sdk.start();

async function shutdown() {
  await sdk.shutdown();
}

process.on("SIGTERM", () => {
  shutdown().finally(() => process.exit(0));
});
process.on("SIGINT", () => {
  shutdown().finally(() => process.exit(0));
});
```

长期运行的服务依赖正常进程生命周期即可；短生命周期的 CLI 测试必须在测试调用后显式
`await sdk.shutdown()`，并且只有 SearchLog 查到 Trace 后才能宣称成功。

## Entry Example

Import instrumentation before OpenAI, LangChain, Langfuse, or other instrumented libraries.

```typescript
import { sdk } from "./instrumentation";

import OpenAI from "openai";
import { observeOpenAI } from "@langfuse/openai";
import { startActiveObservation, propagateAttributes } from "@langfuse/tracing";

const openai = observeOpenAI(new OpenAI());

async function chat(userMessage: string) {
  return startActiveObservation("chat", async (span) => {
    span.update({ input: [{ role: "user", content: userMessage }] });

    return propagateAttributes(
      { userId: "u-123", sessionId: "s-456", tags: ["model:gpt-4o"] },
      async () => {
        const res = await openai.chat.completions.create({
     model: "gpt-4o",
          messages: [{ role: "user", content: userMessage }],
        });
     span.update({ output: res.choices[0].message });
   return res;
      },
    );
  });
}

await chat("你好");
await sdk.shutdown();
```

## 进阶配置（可选）

**采样**：在 `NodeSDK` 上配置 `sampler`（如
`new ParentBasedSampler({ root: new TraceIdRatioBasedSampler(0.1) })`，来自
`@opentelemetry/sdk-trace-base`）控制上报量，生产环境推荐按比例采样。

**跨地域**：Header 追加 `"x-cross-region": "<源地域>"`。

**传输安全**：必须保持 HTTPS。禁止使用明文 HTTP 发送包含 Basic AK/SK 的请求。
