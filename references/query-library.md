# Agent 可观测查询库

以下查询基于 CLS 的 OTLP Trace 字段契约。先用小样本确认字段方言，再替换属性表达式。`cls_search.py` 默认脱敏 Prompt、Completion、消息内容和工具输入输出；未经用户明确确认，不追加 `--include-sensitive-content`。

## 原始样本与调用链

```sql
* | SELECT traceID, spanID, parentSpanID, name, start, duration, statusCode,
           statusMessage, attribute, resource, __TIMESTAMP__
    ORDER BY __TIMESTAMP__ DESC LIMIT 20
```

```text
traceID:"<trace-id>"
```

```sql
traceID:"<trace-id>" | SELECT spanID, parentSpanID, name,
  duration/1000000 AS ms, statusCode, statusMessage, start
ORDER BY start ASC
```

## 属性提取表达式

```sql
-- user
COALESCE(
  json_extract_scalar(attribute,'$."user.id"'),
  json_extract_scalar(attribute,'$."userId"')
)

-- session
COALESCE(
  json_extract_scalar(attribute,'$."session.id"'),
  json_extract_scalar(attribute,'$."sessionId"')
)

-- model
COALESCE(
  json_extract_scalar(attribute,'$."langfuse.observation.model.name"'),
  json_extract_scalar(attribute,'$."gen_ai.request.model"'),
  json_extract_scalar(attribute,'$."llm.model_name"')
)
```

## 错误

```sql
* | SELECT name, statusMessage, COUNT(*) AS errors
WHERE statusCode IN ('2','ERROR')
GROUP BY name, statusMessage ORDER BY errors DESC LIMIT 20
```

```sql
* | SELECT DATE_FORMAT(__TIMESTAMP__,'%Y-%m-%d %H:00') AS hour,
  COUNT(*) AS errors
WHERE statusCode IN ('2','ERROR')
GROUP BY hour ORDER BY hour
```

## 性能

```sql
* | SELECT APPROX_PERCENTILE(duration/1000000,0.5) AS p50_ms,
  APPROX_PERCENTILE(duration/1000000,0.9) AS p90_ms,
  APPROX_PERCENTILE(duration/1000000,0.99) AS p99_ms,
  COUNT(*) AS requests
WHERE parentSpanID='' 
```

```sql
* | SELECT traceID, name, duration/1000000 AS ms, statusCode
WHERE parentSpanID=''
ORDER BY duration DESC LIMIT 20
```

```sql
* | SELECT
  COALESCE(
    json_extract_scalar(attribute,'$."langfuse.observation.model.name"'),
    json_extract_scalar(attribute,'$."gen_ai.request.model"'),
    json_extract_scalar(attribute,'$."llm.model_name"')
  ) AS model,
  COUNT(*) AS calls,
  AVG(duration/1000000) AS avg_ms,
  APPROX_PERCENTILE(duration/1000000,0.9) AS p90_ms
GROUP BY model ORDER BY avg_ms DESC
```

## 用户和会话

先确认 JSON 路径，然后使用同一个表达式完成聚合。不要写 `userId:*` 或 `sessionId:*`，除非 Exporter 明确增加了这些顶层字段。

```sql
* | SELECT
  COALESCE(
    json_extract_scalar(attribute,'$."user.id"'),
    json_extract_scalar(attribute,'$."userId"')
  ) AS user_id,
  COUNT(DISTINCT traceID) AS requests,
  SUM(CASE WHEN statusCode IN ('2','ERROR') THEN 1 ELSE 0 END) AS errors
GROUP BY user_id ORDER BY requests DESC LIMIT 20
```

```sql
* | SELECT
  COALESCE(
    json_extract_scalar(attribute,'$."session.id"'),
    json_extract_scalar(attribute,'$."sessionId"')
  ) AS session_id,
  COUNT(DISTINCT traceID) AS traces,
  SUM(CASE WHEN statusCode IN ('2','ERROR') THEN 1 ELSE 0 END) AS errors
GROUP BY session_id ORDER BY traces DESC LIMIT 50
```

## Token

Token 属性随 instrumentation 变化。先检查样本，再从下列路径中选择实际存在的一组：

```text
gen_ai.usage.input_tokens / gen_ai.usage.output_tokens
llm.token_count.prompt / llm.token_count.completion
langfuse.observation.usage_details
```

GenAI OTel 示例：

```sql
* | SELECT DATE_FORMAT(__TIMESTAMP__,'%Y-%m-%d') AS date,
  COALESCE(
    json_extract_scalar(attribute,'$."langfuse.observation.model.name"'),
    json_extract_scalar(attribute,'$."gen_ai.request.model"'),
    json_extract_scalar(attribute,'$."llm.model_name"')
  ) AS model,
  SUM(CAST(json_extract_scalar(attribute,'$."gen_ai.usage.input_tokens"') AS BIGINT)) AS input_tokens,
  SUM(CAST(json_extract_scalar(attribute,'$."gen_ai.usage.output_tokens"') AS BIGINT)) AS output_tokens
GROUP BY date, model ORDER BY date DESC, output_tokens DESC
```

## 趋势

```sql
* | SELECT DATE_FORMAT(__TIMESTAMP__,'%Y-%m-%d') AS date,
  COUNT(*) AS requests,
  SUM(CASE WHEN statusCode IN ('2','ERROR') THEN 1 ELSE 0 END) AS errors,
  AVG(duration/1000000) AS avg_ms
WHERE parentSpanID=''
GROUP BY date ORDER BY date DESC LIMIT 7
```
