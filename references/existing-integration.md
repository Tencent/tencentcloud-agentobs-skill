# 已有接入诊断

用于所有 OneSuite Agent 路径。目标是先回答“现在已经接到哪一层”，再决定复用、修复或新接入。

## 六层状态

| 层级 | 用户关心的问题 | 通过标准 |
| --- | --- | --- |
| 配置 | 本机是否保存了接入目标 | OneSuite 配置可读，Endpoint 和 Topic 唯一 |
| 组件 | OneSuite 是否安装 | 配置和固定 CLI 路径存在 |
| Hook | Agent 是否会产生事件 | 已启用的 CodeBuddy/WorkBuddy settings 包含 OneSuite Hook |
| 服务 | 事件是否会被处理和上报 | CLI、runtime.json、PID 和进程归属同时通过 |
| CLS 资源 | Topic 属于哪个应用 | 只读查询确认应用、AccessType 和 Region |
| Trace | 最近是否真的有数据 | SearchLog 找到目标 Agent 的完整 Trace |

配置、Hook 或服务通过不能代替 CLS Trace 验证。

## 路由

运行：

```bash
python <Skill目录>/scripts/inspect_existing_agent_integration.py \
  [--region <用户明确指定的Region>]
```

- `verify_existing`：复用现有 Region 和 Topic，校验凭证后查询 Topic 归属和最近 Trace。
- `repair_existing`：只修复未通过层。修复前展示文件或进程影响并等待确认。
- `new_integration`：仅当配置、组件和 Hook 都不存在时进入新接入。
- `choose_verify_or_migrate`：用户必须选择。选择前不得创建新资源或修改配置。

## Region 冲突

用户显式 Region 与已有 OneSuite Endpoint 冲突时，先展示两个值和影响：

```text
当前接入正在使用 ap-guangzhou；你本次指定的是 ap-beijing。
继续验证现有接入不会修改配置。
迁移会准备新地域资源并改写本机上报目标，需要单独确认。
你想先验证现有接入，还是迁移？
```

不要把 `CLS_DEFAULT_REGION` 当作迁移指令。它的优先级低于实际运行配置。

## 配置权限

只读诊断发现 `~/.onesuite-pilot/config.json` 权限宽于 `0600` 时：

1. 报告当前权限及风险，不显示文件内容。
2. 询问是否仅修复权限。
3. 用户确认后执行 `chmod 600 <精确路径>`。
4. 读回权限；只有结果为 `0600` 才报告完成。

权限修复不授权修改 Endpoint、Topic、Agent 启用状态或凭证。

## 应用数量上限

创建应用返回数量上限时，输出：

- 本次选择的 Region；
- 已完成的只读查询；
- 本次调用是否产生任何资源写入；
- 是否存在 Topic 归属明确的复用候选；
- 三个用户选项：复用明确候选、改选 Region、进入控制台人工清理。

Skill 不自动删除应用，不把名称或 AccessType 不匹配的应用当作候选。

## 面向用户的结论

按最深通过层说明状态，例如：

```text
当前接入已完成本机配置、Hook 和服务检查；CLS 中的真实 Trace 尚未验证。
你现在只需要新建一个无敏感测试会话。
你完成后，我会回查现有 Topic，不会创建新应用或重复安装。
```

不要只输出 `existing_connection_found`、`repair_existing` 等内部状态。
