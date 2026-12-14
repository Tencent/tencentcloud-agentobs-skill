# Spring AI Java SDK 接入

仅在接入方式为 `springai-java` 时读取。该分支面向 Spring AI 1.0.x / 2.0.x，通过 Micrometer `ObservationRegistry` 采集 ChatClient、ChatModel、Advisor、ToolCallback、EmbeddingModel 和 VectorStore；不经过 OneSuite、DSH 或其他框架 SDK。

## 用户看到的流程

1. **检查项目**：识别 Maven/Gradle、JDK、Spring AI 版本、Spring Boot 启动类和已有可观测初始化。
2. **确认接入**：一次展示 CLS 资源、SDK 依赖、配置类改动及内容采集范围。用户回复“确认接入”后才执行。
3. **完成配置**：声明 SDK 依赖，创建 Spring 配置类并注册到应用实际使用的 `ObservationRegistry`；再由用户确认执行项目构建。
4. **测试验证**：用户执行一次无敏感 Spring AI 请求后，Skill 从目标 Topic 回查真实 Trace。

首轮说明使用：

```text
我会先检查当前 Spring AI Java 项目和已有接入，补齐地域等必要信息后请你确认一次接入方案。确认后，我会自动准备 Agent 可观测资源、声明 Java SDK 依赖并注册 Spring 配置；构建成功后，再通过一次真实 Spring AI 请求验证 Trace 是否完整上报。
```

## 前提与识别

- 显式说“Spring AI”“Spring AI Java”或“Spring AI Java SDK”时直接选择 `springai-java`。
- 自动识别证据：Maven/Gradle 中存在 `org.springframework.ai` / `spring-ai-*`，或 Java 源码导入 `org.springframework.ai`。
- 支持 macOS、Linux 和 Windows；需要 JDK 17+、Spring AI 1.0.x / 2.0.x，以及唯一 Maven/Gradle 构建文件。
- 自动修改要求能唯一识别 `@SpringBootApplication` 启动类。多模块、多个启动类、纯 Java 手工 Registry 或已有 `ClsObservability` 初始化时停止自动写入并给出合并方案。
- 应用名称和 LogsetName 可选；缺省分别使用 `springai-java-observability`、`cls-agent-observability`。
- 模型供应商凭证属于业务应用，不由本 Skill 读取或配置。

## 执行

先运行只读检查与本机预计划：

```bash
python <Skill目录>/scripts/springai_java_integration.py inspect \
  --project-dir <项目路径>

python <Skill目录>/scripts/springai_java_integration.py preplan \
  --project-dir <项目路径>
```

存在多个 Spring Boot 启动类时，先让用户确认本次运行的启动类，再补充：

```bash
--application-file <启动类相对路径>
```

将本机预计划与不带 `--yes` 的 CLS 资源计划合并展示。用户回复“确认接入”后，先执行资源计划取得 Endpoint 和 TopicID，再运行：

```bash
python <Skill目录>/scripts/springai_java_integration.py apply \
  --project-dir <项目路径> \
  --endpoint <CLS Endpoint> --topic-id <Trace TopicID> \
  --service-name <应用名称> --yes
```

自动声明的 Maven Central 依赖为：

```text
com.tencentcloudapi.observability:tencentcloud-agentobs-sdk-springai-java:1.0.2
```

Skill 在 Spring Boot 启动类同包创建 `ClsAgentObservabilityConfig.java`：

- 使用 `@ConditionalOnMissingBean` 复用或兜底创建 `ObservationRegistry`；
- 调用 `ClsObservability.install(config).registerOn(observationRegistry)`，不创建与 Spring AI 脱节的 Registry；
- 运行时从 `<Skill目录>/.credentials/credentials.env` 读取 API Key 或 AK/SK，密钥不写入 Java 源码、`pom.xml`、Gradle 文件或日志；
- 容器关闭时调用 `shutdown`，确保剩余 Span flush。

已有 `ClsObservability.install()`、`registerOn(...)` 或受管配置类时不重复注册。SDK 使用 shaded OpenTelemetry，不自动增加 javaagent 或 JVM 参数。

## 内容采集提示

该 SDK 会直接从 Spring AI `ObservationContext` 采集 prompt、completion 和工具参数，单字段最多 8000 字符，不受 Spring AI `include-prompt` 开关控制。确认计划时必须明确展示该范围；测试请求不得包含敏感数据。

如需用户或会话维度分析，建议业务入口在调用 ChatClient 前设置 `ClsBaggage`，并在 `finally` 中清理。没有设置时仍能生成完整 Trace，但只能使用自动生成的 Session ID。

## 构建与完成标准

代码写入后，先展示项目构建命令（Maven 常用 `mvn -DskipTests compile`；Gradle 优先使用项目 wrapper），等用户确认再运行。构建成功仅代表配置完成。

最终必须在目标 Topic 中找到晚于本次配置时间的真实 Trace，并验证：

- 存在 `entry→agent→step→chat`；有工具调用时包含 `tool`，有检索时可包含 `retriever`；
- `gen_ai.agent.type=spring-ai`，`service.name` 与目标应用一致；
- 模型、Token、输入输出等关键字段可用；
- SearchLog 结果未截断，所有父 Span 都存在。
