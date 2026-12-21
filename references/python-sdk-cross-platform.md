# Python SDK 跨平台接入

仅用于 `openai-agents`、`agentscope` 和 `langchain`。三个分支的 Python 初始化逻辑跨平台一致，差异集中在解释器路径、命令表达和凭证文件权限。

## Python 选择

优先级：用户明确指定 → 当前虚拟环境 → 项目 `.venv` → 项目 `venv`/`env` → 运行 Skill 的 Python。始终使用绝对解释器执行 `-m pip`，不得只运行裸 `pip`。

| 系统 | 常见项目 Python |
| --- | --- |
| macOS/Linux | `<项目>/.venv/bin/python` |
| Windows | `<项目>\.venv\Scripts\python.exe` |

Windows PowerShell 执行带空格的绝对路径时使用调用运算符：

```powershell
& "D:\path with spaces\.venv\Scripts\python.exe" -m pip install <包名>
```

脚本内部使用参数数组调用子进程，不拼接 Shell 字符串，因此三个平台共用同一实现。

## 凭证文件

三个平台均使用：

```text
<Skill目录>/.credentials/credentials.env
```

macOS/Linux 要求文件权限为 `0600` 或 `0400`。Windows 使用 ACL 校验，只允许当前用户、SYSTEM 和 Administrators；不把 `chmod` 作为 Windows 成功条件。

不得将真实凭证写入项目 `.env`、源码、命令行、日志或打包产物。新版本只携带 `credentials.env.example`。

## 验证边界

- 包可导入：依赖已安装。
- 初始化成功：本地配置可加载。
- 合成 Span 成功：上传链路可用，但不代表业务接入完成。
- 真实 Agent Trace 经 SearchLog 回查且结构完整：接入完成。

Windows 支持口径以同样的四层标准验收；不能只用 `pip install` 成功宣称接入完成。
