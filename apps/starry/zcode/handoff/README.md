# 在 StarryOS 上使用 ZCode

这份指南供团队在 **StarryOS x86_64 的 QEMU 串口**启动和使用 ZCode CLI 0.18.4。首次使用，先按[启动指南](启动指南.md)准备容器、构建运行时并进入 ZCode。已经在客机里时，从该指南的客机命令开始执行。

## 配置 BigModel Coding Plan

1. 在 ZCode 中输入 `/login`，选择 **BigModel Coding Plan API Key**。
2. 粘贴自己的 API Key。VS Code Linux 终端可用 Ctrl+Shift+V。看到星号后按 Enter 保存。需要清空时按 Ctrl+U。
3. 用 `/model` 选择 **GLM-5.3-Flash**。需要调整思考强度时用 `/effort low`。
4. 输入问题即可对话。要确认 Shell 工具可用，可以让 ZCode 执行 `date '+%Y-%m-%d %H:%M:%S %Z'` 并报告结果。

## DeepSeek 和其他服务商

当前 `/login` 菜单提供 Z.AI 和 BigModel 的 Coding Plan 登录。DeepSeek 已有内置配置模板，但此版本没有在 TUI 菜单里添加 DeepSeek 或其他自定义服务商的操作入口。已有个人供应商配置的模型可从 `/model` 选择。配置文件的位置和模板信息见[服务商配置说明](服务商配置.md)。

## 退出和保存文件

按 Ctrl+C，看到退出提示后再按一次。当前 QEMU 配置使用 `discard`，客机关闭后会丢弃本次运行的数据。关机前把要保留的代码或记录保存到宿主，API Key 始终留在个人环境。

接手测试时从[测试入口](测试入口.md)开始。版本、分工和运行结果集中在[交接记录](验收记录.md)。
