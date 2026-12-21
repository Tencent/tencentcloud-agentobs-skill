# AgentScope Java SDK 接入

仅在接入方式为 `agentscope-java` 时读取。该分支面向 AgentScope Java v2，使用 `ClsTracingMiddleware` 通过 OTLP/HTTP 上报 CLS；不经过 OneSuite、DSH 或 Python SDK。

## 用户看到的流程

1. **检查项目**：识别 Maven/Gradle、JDK、`ReActAgent.builder()`、已有 middleware 和已有可观测初始化。
2. **确认接入**：一次展示 CLS 资源、Maven Central 依赖、将新增的辅助类，以及将挂载的 middleware。用户回复“确认接入”后才执行。
3. **完成配置**：声明 Java SDK 依赖，在 Agent 创建处挂载 `ClsTracingMiddleware`，再由用户确认执行项目构建。
4. **测试验证**：用户执行一次无敏感 Agent 请求后，Skill 从目标 Topic 回查真实 Trace。

首轮说明使用：

```text
我会先检查当前 AgentScope Java 项目和已有接入，补齐必要信息后请你确认一次接入方案。确认后，我会自动准备 Agent 可观测资源、声明 Java SDK 依赖并挂载 middleware；构建成功后，再通过一次真实 Agent 请求验证 Trace 是否成功上报。
```

## 前提与识别

- 显式说“AgentScope Java”“AgentScope Java SDK”时直接选择 `agentscope-java`。
- 自动识别证据：`pom.xml` / Gradle 中的 AgentScope 依赖，或 Java 源码导入 `io.agentscope`、调用 `ReActAgent.builder()`。
- 需要 JDK 17+、唯一 Maven/Gradle 构建文件，以及唯一待挂载的 `ReActAgent.builder()`；项目路径缺省为当前工作区。
- 可选：应用名称、LogsetName；缺省分别使用 `agentscope-java-observability`、`cls-agent-observability`。
- 模型供应商凭证属于业务应用，不由本 Skill 读取或配置。

## 执行

先运行只读检查与本机预计划：

```bash
python <Skill目录>/scripts/agentscope_java_integration.py inspect \
  --project-dir <项目路径>

python <Skill目录>/scripts/agentscope_java_integration.py preplan \
  --project-dir <项目路径>
```

与不带 `--yes` 的 CLS 资源计划合并展示。用户回复“确认接入”后，先执行资源计划，取得 Endpoint 和 TopicID，再运行：

```bash
python <Skill目录>/scripts/agentscope_java_integration.py apply \
  --project-dir <项目路径> \
  --endpoint <CLS Endpoint> --topic-id <Trace TopicID> \
  --service-name <应用名称> --yes
```

自动声明的 Maven Central 依赖为：

```text
com.tencentcloudapi.observability:tencentcloud-agentobs-sdk-agentscope-java:0.0.6
```

Skill 创建同包辅助类 `AgentObservability.java`：它在运行时从 `<Skill目录>/.credentials/credentials.env` 读取 API Key 或 AK/SK，构建 `ClsConfig` 并调用 `ClsObservability.install()`；密钥不会写入 Java 源码、`pom.xml`、Gradle 文件或日志。随后只在目标 `ReActAgent.builder()` 链中增加：

```java
.middlewares(java.util.List.of(AgentObservability.tracingMiddleware()))
```

已有 `.middlewares(...)`、`ClsObservability.install()`、`ClsTracingMiddleware` 或多个候选 Agent 时，停止自动修改并输出合并方案，避免覆盖用户 middleware 链。SDK 0.0.4 起使用 shaded OpenTelemetry，可与已有 OTel Java agent 或 AgentScope 自带 tracing 并存；不自动添加 JVM 启动参数。

## 构建与完成标准

代码写入后，先展示项目构建命令（Maven 常用 `mvn -DskipTests compile`；Gradle 使用项目已有 wrapper），等用户确认再运行。构建成功仅代表配置完成。

最终必须在目标 Topic 中找到晚于本次配置时间的真实 Trace，并验证：

- 存在 `entry→agent→step→chat`；有工具调用时包含 `tool`；
- `service.name` 与目标应用一致；
- SearchLog 结果未截断，所有父 Span 都存在。
