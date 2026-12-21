# 用户帮助链接

只在用户当前需要选择、配置或排障时展示对应链接。每次最多给 1 个主链接和 1 个备用链接，不要把所有链接堆在同一条回复中。

## 地域选择

用户不知道 Region，或需要判断业务所在地对应地域时：

- 主链接：[腾讯云 COS 地域和访问域名](https://cloud.tencent.com/document/product/436/6224)
- 备用链接：[腾讯云地域与可用区](https://cloud.tencent.com/document/product/213/6091)

说明口径：

```text
Region 决定 CLS 资源创建和数据上报地址。请参考腾讯云地域说明，优先选择与业务运行环境相同或最近的地域。
```

COS 文档只用于帮助用户理解腾讯云 Region 名称和地域覆盖，不代表本接入会使用 COS。

## 获取腾讯云凭证

用户缺少 `SecretId` / `SecretKey` 时：

- 主链接：[腾讯云 API 密钥管理（CAM 控制台）](https://console.cloud.tencent.com/cam/capi)
- 备用链接：[腾讯云访问密钥相关文档](https://cloud.tencent.com/document/product/598/40488)

说明口径：

```text
请在腾讯云 API 密钥管理中查看或创建 SecretId、SecretKey。不要把真实密钥发送到聊天中。
```

## 权限不足

STS 或 CLS API 返回 `UnauthorizedOperation` 时：

- 主链接：[腾讯云策略管理（CAM 控制台）](https://console.cloud.tencent.com/cam/policy)
- 备用链接：[腾讯云访问管理文档](https://cloud.tencent.com/document/product/598)

说明口径：

```text
当前身份有效，但权限策略拒绝了请求。请在访问管理中补充本次错误对应的最小权限，不要直接更换或重置密钥。
```

同时展示实际 API、错误码和 RequestId；不要只给权限链接。

## 查看接入结果

真实 Trace 验证成功，或用户需要在控制台查看数据时：

- [Agent 可观测控制台](https://console.cloud.tencent.com/cls/agent/observe)

只有 SearchLog 验证通过后才说“数据已接入”；验证前只能说“可在验证成功后从这里查看”。

## Python Agent SDK

只有用户需要核对安装包或排查依赖时才展示对应一个链接：

- [OpenAI Agents SDK 腾讯云适配包](https://pypi.org/project/tencentcloud-agentobs-sdk-openai-agent/)
- [AgentScope 腾讯云适配包](https://pypi.org/project/tencentcloud-agentobs-sdk-agentscope/)
- [AgentScope Java 腾讯云适配包](https://central.sonatype.com/artifact/com.tencentcloudapi.observability/tencentcloud-agentobs-sdk-agentscope-java)
- [Spring AI Java 腾讯云适配包](https://github.com/TencentCloud/tencentcloud-agentobs-sdk-springai-java)
- [LangChain / LangGraph 腾讯云适配包](https://pypi.org/project/tencentcloud-agentobs-sdk-langchain/)
- [Python 探针（无侵入）](https://pypi.org/project/tencentcloud-agentobs-python-agent/)
- [Pi Coding Agent SDK / Extension](https://github.com/TencentCloud/tencentcloud-agentobs-sdk-pi)
- [Eino Go 腾讯云适配包](https://github.com/TencentCloud/tencentcloud-agentobs-sdk-eino-go)（接入文档：[接入 Eino 数据](https://cloud.tencent.com/document/product/614/140838)）

Skill 必须通过项目 Python 执行 `-m pip`，不能让用户从网页手动下载不明文件。

## OneSuite-Pilot 安装

OneSuite-Pilot 安装确认阶段，需要说明安装来源时：

- 发布清单：`https://onesuite-pilot-1254077820.cos.ap-shanghai.myqcloud.com/onesuite-pilot/manifest.json`（Skill 据此读取版本和 SHA-256）

说明口径：

```text
Skill 每次从发布清单读取最新版本，生成内置 SHA-256 校验的安装脚本，由你在自己的终端执行并输入密钥；安装会修改所选 Agent 的配置并注册用户级服务。
```

不得让用户手动执行下载后直接交给 Shell 的管道命令，或绕过系统执行策略的命令。

## 链接不可达

若官方链接暂时打不开：

1. 保留链接和页面名称。
2. 告诉用户可以稍后在腾讯云官网搜索该页面名称。
3. 不因为帮助页不可达而改用未经核实的第三方教程。
4. 控制台链接重定向到登录页属于正常现象。
