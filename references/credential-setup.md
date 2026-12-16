# 凭证配置

仅在接入或回查需要凭证、且当前进程尚未读取到完整凭证时使用。

## API Key 与 SecretId/SecretKey 的边界（首次接入先看）

一句话：**API Key 只能用于“数据上报”；建 Agent 应用、日志主题，以及 STS 校验、Trace 回读，都必须用 SecretId/SecretKey**。所以“只用 API Key 全自动接入”不成立，除非控制台已经建好应用并给出 AI 接入 prompt。

两条首次接入路径，二选一：

1. **开发者全自动（推荐）**：先配 `TENCENTCLOUD_SECRET_ID/KEY`（CAM）→ Skill 用 AK/SK 自动建应用和 Trace Topic → 再自动调用 `CreateApiKey` 给该应用生成 CLS API Key，并把 Key 存入 Skill 专属凭证文件（0600，不打印明文）→ 之后上报改用 API Key（更推荐，权限更窄）。重复接入时用 `DescribeApiKeys` 列出现有 Key、`DescribeApiKey` 取回明文复用，没有才新建。这条路径顺带解决“API Key 从哪来”。
2. **控制台手动（可零 AK/SK）**：在 Agent 可观测控制台手动创建应用 → 生成 API Key → 点“AI 接入”复制 prompt（自带日志主题 ID、API Key、鉴权方式）→ 把 prompt 交给 Skill。此路径跳过 AK/SK，但不能全自动。

CLS API Key 的创建方式（二选一）：

- 云 API（Skill 自动执行）：`DescribeApiKeys` 列出现有 Key 的 `ApiKeyId`，有则 `DescribeApiKey` 取明文复用，没有则 `CreateApiKey`（入参 `ApplicationId`、可选 `ApiKeyName`，返回明文 `ApiKey`）。三者都需要 AK/SK 鉴权、且已有 ApplicationId。
- 控制台：Agent 可观测控制台（`https://console.cloud.tencent.com/cls/agent/observe`）→ 应用详情 → 快速接入或系统设置 → 新建 API Key。

## 给用户的处理原则

- 不要求用户在聊天中发送 `SecretId`、`SecretKey`、`TENCENTCLOUD_TOKEN`。唯一例外是控制台生成的 AI 接入 prompt 自带 `CLS_API_KEY`：所有接入方式均可用。用户确认接入后，Skill 用 `--api-key-stdin` 把它保存到 Skill 专属凭证文件（0600，git 忽略，不写入项目、Shell 启动文件或日志），长期运行的应用从该文件读取；输出只显示脱敏指纹。
- WorkBuddy、CodeBuddy 等桌面 Agent 使用 Skill 专属凭证文件；不要让用户在另一个 Terminal 中 `export` 后回到已经运行的 Agent。
- 不建议把真实凭证写入 `~/.zshenv`、`~/.zshrc`、`~/.bash_profile`、项目 `.env` 或代码仓库。桌面 Agent 默认使用 Skill 自身的专属凭证文件，打包时必须排除真实文件。
- 当前进程环境变量仍然支持 Shell、CLI、容器和 CI 场景。
- 项目目录不会“读取”或“复用” Shell 密钥；实际复用者是运行 Skill 的当前进程及其子进程。只有在同一终端加载变量后再启动 Codex/CLI，变量才会被继承。
- 不读取、不解析、不 `source` 用户的 `~/.zshrc` 等 Shell 启动文件。即使文件中存在密钥，只要当前进程看不到，就按凭证不可见处理。
- Region 来自用户 Prompt，由脚本 `--region` 参数传入；用户无需重复设置 `CLS_DEFAULT_REGION`。
- TopicID 通常由资源脚本自动取得；控制台生成的 AI 接入 prompt 已提供 `日志主题 ID` 时，必须精确使用该值。

## 凭证缺失时的标准引导

### 当前已完成

向你明确说明，我已完成以下步骤：

1. 已识别当前接入方式。
2. 已读取用户提供的 Region。
3. 已检查当前运行环境和 Skill 专属凭证文件是否存在一组完整的腾讯云凭证。
4. 当前仅阻塞在凭证可见性，尚未进行 AK/SK 有效性校验，也尚未继续执行 CLS 资源操作或本机接入安装。

如果用户已经提供过 Agent 应用 ID，要单独说明：

> Agent 应用已经存在，但当前凭证尚未通过检查；应用已创建不代表本次运行已经具备调用 CLS API 所需的凭证。

### 你需要完成

按顺序展示以下步骤，不要同时展示多套配置方案：

1. 打开[腾讯云 API 密钥管理（CAM）](https://console.cloud.tencent.com/cam/capi)，查看已有的 `SecretId`、`SecretKey`，或按页面指引创建密钥。
   - 如果需要了解访问密钥概念和管理方式，可查看[腾讯云访问密钥相关文档](https://cloud.tencent.com/document/product/598/40488)。
2. 在本机创建 Skill 专属凭证文件：

   ```text
   <Skill目录>/.credentials/credentials.env
   ```

3. 在该文件中填写以下内容。尖括号是占位符，必须替换为真实值；不要把真实值发送到聊天中：

   ```dotenv
   TENCENTCLOUD_SECRET_ID=<你的 SecretId>
   TENCENTCLOUD_SECRET_KEY=<你的 SecretKey>
   ```

   使用 CLS API Key 鉴权时，可以在凭证文件中只填一行 `CLS_API_KEY`；但这只用于“上报”。若还没有 Agent 应用 / Trace Topic（需要建资源），必须同时配置 `TENCENTCLOUD_SECRET_ID/KEY`，或改走控制台“AI 接入”prompt（自带日志主题 ID）跳过建资源：

   ```dotenv
   CLS_API_KEY=<你的 CLS API Key>
   ```

4. macOS/Linux 将文件权限设置为仅当前用户可读：

   ```bash
   mkdir -p "<Skill目录>/.credentials"
   chmod 600 "<Skill目录>/.credentials/credentials.env"
   ```

   如果文件尚未创建，可先使用本机编辑器创建；不要在命令中直接写入真实密钥。

   Windows 使用 PowerShell/文件属性设置 ACL，仅保留当前用户、SYSTEM 和 Administrators 的访问权限；Skill 会自动检查，不要求执行 `chmod`，也不要把真实密钥拼进 PowerShell 命令。

5. 完成后回到当前对话，只需回复：

   ```text
   已完成凭证配置，请重新检查
   ```

你完成配置后，我会重新读取该文件，不需要你把密钥粘贴到对话中，也不需要你把密钥写入 Shell 启动文件。

### 重新检查后会做什么

你完成配置并回复后，我会按以下顺序继续，并在每一步报告状态：

1. 重新检查凭证文件路径、文件权限和两项键值是否完整。
2. 使用 AK/SK 执行腾讯云身份校验。
3. 检查 SDK 和 CLS Endpoint 能力。
4. 展示 CLS 资源计划，等待用户确认后再创建或复用资源。
5. 按接入方式执行 Langfuse、OpenAI Agents SDK、AgentScope Python / Java SDK、Spring AI Java SDK、LangChain / LangGraph SDK、OneSuite-Pilot 或 DSH 接入计划，涉及本机改动时按对应流程确认。
6. 发送或等待测试 Trace，并回查 CLS 验证接入结果。

## 文件格式和失败处理

凭证文件只允许包含以下键值：

```dotenv
TENCENTCLOUD_SECRET_ID=<SecretId>
TENCENTCLOUD_SECRET_KEY=<SecretKey>
CLS_API_KEY=<CLS API Key（可选，与 SecretId/SecretKey 二选一）>
```

文件必须是当前用户拥有的普通文件。macOS/Linux 权限为 `0600` 或 `0400`；Windows ACL 仅允许当前用户、SYSTEM 和 Administrators。Skill 不执行该文件中的 Shell 语句，只读取允许的键值。

`CLS_API_KEY` 仅用于数据上报鉴权；Skill 调用 CLS 云端 API（资源准备、STS 校验、Trace 回读）时仍需 `TENCENTCLOUD_SECRET_ID/KEY`。仅配置 API Key 时，接入可完成：直接使用 prompt 中的日志主题 ID、跳过自动建资源；`check_env` 会输出 `CLOUD_API_CREDENTIALS: missing`，Trace 回读需要补 AK/SK，否则以本地上报检查加控制台调用链查看作为结果，并如实说明未做云端回读。

运行时读取顺序：进程环境变量 `CLS_API_KEY` 优先，其次 Skill 凭证文件。Java（Spring AI / AgentScope Java）、Eino、Python 框架 SDK、Python 探针、Pi `run` 都遵循此顺序；Langfuse 与 DeepSeek Harness 只读运行环境变量（Langfuse 写入应用 `.env`，DSH 由 Skill 重启时从凭证文件注入）。

按错误类型只给出对应的下一步：

- 文件不存在：创建上述文件并填写两项键值。
- 文件权限不安全：macOS/Linux 对新路径执行 `chmod 600`；Windows 按提示收紧 ACL。
- 只配置了一项：补齐另一项，不要重复创建密钥。
- 文件格式错误：删除不支持的键、命令或多余内容，仅保留 `KEY=VALUE`。
- 凭证完整但身份校验失败：不要反复修改环境变量；提示用户回到 CAM 检查密钥状态、账号权限和 Region。
- 返回 `UnauthorizedOperation`：说明密钥身份可能有效但权限不足，展示[腾讯云策略管理](https://console.cloud.tencent.com/cam/policy)和实际错误 API/RequestId；不要让用户重新创建密钥。

## 宿主判断规则

先判断 Skill 是由谁启动的，再决定展示哪一种配置方式：

- 如果当前宿主是 WorkBuddy、CodeBuddy 或其他桌面 Agent：只展示上方 `credentials.env` 文件方案；不要展示 `read/export`、`source ~/.zshrc`、写入 `~/.zshenv` 或写入 `~/.zshrc` 的命令。
- 如果确认 Skill/CLI 是由当前 Terminal 直接启动：才展示下面的 Shell 进程环境方案。
- 如果用户说“密钥已经在 zsh 里”：先检查当前进程变量；可见则直接复用，不要求写入项目；不可见则说明运行中的进程不会因 `.zshrc` 改动自动刷新。
- 如果无法确认宿主：默认按桌面 Agent 处理，不要让你尝试多套配置方案。

## Shell/CLI 场景

如果确认你是在同一个 Shell 中直接启动 Skill 或 CLI，可以使用当前进程环境变量：

```zsh
read -s "TENCENTCLOUD_SECRET_ID?SecretId: "; export TENCENTCLOUD_SECRET_ID; echo
read -s "TENCENTCLOUD_SECRET_KEY?SecretKey: "; export TENCENTCLOUD_SECRET_KEY; echo
```

这里的关键是：必须在启动 Skill 的同一个 Shell 中设置，不能在另一个 Terminal 设置后回到已经运行的 WorkBuddy 或 CodeBuddy。

同一个 Shell 启动的 Codex/CLI 切换到其他项目目录时，仍可继承同一组变量；这不是项目级配置。新开的终端是否可见取决于其启动文件配置，但 Skill 不建议为了持久化而把真实凭证写入 `.zshrc`。

## 容器和 CI

容器只按变量名透传，不把值写进命令或镜像：

```bash
docker run \
  --env TENCENTCLOUD_SECRET_ID \
  --env TENCENTCLOUD_SECRET_KEY \
  <其他参数> <镜像>
```

CI 将两个变量保存为 Secret，并映射为同名环境变量。

## 重新检查命令

```bash
python <Skill目录>/scripts/check_env.py \
  --integration <langfuse|openai-agents|agentscope|agentscope-java|springai-java|langchain|eino-go|python-agent|agent|具体OneSuite-Agent-ID|codebuddy-workbuddy|dsh> \
  --region <Prompt中的Region> \
  [--auth <secret|api-key>] \
  [--project-dir <Langfuse项目路径>] \
  [--runtime <python|typescript>] \
  --configured-recheck \
  --host-mode <terminal|ide|container|ci>
```

若返回 `ENV_NOT_VISIBLE`，保留 CAM 链接和凭证文件路径，只给出当前错误对应的下一步；不要再次输出其他配置方案。

检查通过后运行 `scripts/validate_credentials.py`。只有 `status=valid` 才能继续。

## 临时密钥

只有用户明确说明使用临时密钥时，才额外要求 `TENCENTCLOUD_TOKEN`，并对相关脚本追加 `--temporary-credential`。
