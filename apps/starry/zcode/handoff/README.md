# StarryOS ZCode Harness 团队交接

本页介绍 StarryOS x86_64 上的 ZCode Harness、团队接力和使用入口。

## 版本与团队接力

团队按进度接力。YannHaa 建立非交互基线后，HelloToday 和 amazingsoul2 在这份基线上分别处理 PTY 输出和串口 TUI 启动。amazingsoul2 随后合入 PTY 修复，HelloToday 接手完善交互测试和服务商配置。

| 项目 | 版本或贡献 |
| --- | --- |
| YannHaa | 在 `feat/zcode-harness` 上完成非交互 Harness，提供 L2 八项测试。 |
| amazingsoul2 | 跑通 ZCode 串口 TUI 启动，并将 HelloToday 的 PTY 输出修复合入团队集成版本 `fc450a596683919d4d25b9d0b253dbcfb19b65c3`。 |
| HelloToday | 修复 StarryOS PTY 输出丢失，完善串口交互、受控联网和服务商配置。亲手在 StarryOS 串口测试 BigModel 登录与真实问答、Shell、文件读写与搜索、Git、HTTP、会话恢复、取消后继续，以及新增服务商菜单。 |
| ZCode | 源码基点 `82a618d43999f50b22115cfba5d602ec2c6b9e8b`，CLI 0.18.4。构建时应用[粘贴修复与服务商菜单补丁](zcode-provider-menu.patch)。 |

## 使用指南

- [启动指南](启动指南.md)包含宿主机构建、启动 QEMU、客机内启动、选择服务商、填写 API Key、选择模型、对话与退出的完整指令。
- [测试入口](测试入口.md)列出功能套件和运行条件。
- [验收记录](验收记录.md)保存已经取得的运行结果。

## StarryOS 串口实测

| 场景 | 实际做了什么 |
| --- | --- |
| 原生登录与 Shell 问答 | 在 `/login` 选择 BigModel Coding Plan API Key，整段粘贴保存。选择 GLM-5.3-Flash 和 `low` 后，请 ZCode 实际执行 `date`，收到命令返回的客机时间和 UTC 时区。 |
| 多轮对话与历史恢复 | 让模型记住一段测试代号，重新进入 ZCode 后追问，模型准确返回原代号。生成长回答时用 Esc 中断，随后发送新问题并收到回复。 |
| 文件读写与搜索 | 让 ZCode 读取 `task.txt`，把 `state=pending` 改为 `state=done`，保留其余内容，再新建 `summary.txt` 并读回两个文件。通过 `grep` 在 `src/demo.rs` 第 2 行找到 `GREETING_MARKER`。 |
| Git | 让 ZCode 查看 `git status --short` 和 `git diff`，只提交 `task.txt` 与 `summary.txt`。提交为 `9b1f5d4 manual review`，提交后工作区干净。 |
| HTTP | 让 ZCode 用 `curl` 请求受控服务。GET `/ping` 返回 `PONG_MANUAL`，POST `/echo` 原样回显请求体，两次均为 HTTP 200。 |
| 退出 | Ctrl+C 后正常返回 StarryOS shell，文件和 Git 结果已导出核对。 |
| 其他服务商 | 在新构建中打开 `/login` → **Other API Providers**，查看预设与自定义入口，用户确认菜单验收通过。 |

上述真实模型问答使用 BigModel。其他服务商本轮只查看菜单与配置入口，未填写真实 API Key、选模型或发对话。对应证据见[验收记录](验收记录.md)。

## 选择更多服务商

在 `/login` 选择 **Other API Providers**，可查看 DeepSeek、OpenAI、Anthropic、Qwen、OpenRouter，或通过 **Custom Provider** 配置兼容服务。具体步骤见[服务商配置](服务商配置.md)。
