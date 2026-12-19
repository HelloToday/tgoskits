# StarryOS ZCode Harness 团队交接

x86_64 StarryOS 串口已通过 ZCode 启动、原生 BigModel API Key 粘贴保存、GLM-5.3-Flash 实际调用 Bash 查询时间和正常退出。详细证据见[验收记录](验收记录.md)。

## 版本与接力

| 项目 | 版本或贡献 |
| --- | --- |
| YannHaa | 从 `feat/zcode-harness` 提供非交互 Harness 和 L2 八项测试 |
| amazingsoul2 | 在 `fc450a596683919d4d25b9d0b253dbcfb19b65c3` 集成串口 TUI 启动和已有 PTY 输出修复 |
| HelloToday | PTY 输出修复、串口完整交互与受控联网验证、真实 API 验收、API Key 粘贴修复与手动补验 |
| ZCode | 源码基点 `82a618d43999f50b22115cfba5d602ec2c6b9e8b`，CLI 0.18.4，TUI 使用本目录补丁 |

## 在宿主机构建并启动

使用 Linux x86_64、包含 StarryOS QEMU 工具链的容器、glibc Node 24.14.0、pnpm 10.33.2、patchelf 与 e2fsprogs。在交接分支根目录运行。首次准备依赖、镜像和 ZCode 源码需要网络，以下命令使用新的构建目录。

```sh
export ZCODE_SOURCE="$PWD/target/zcode-handoff-source"
export ZCODE_TUI_RUNTIME_DIR="$PWD/target/zcode-handoff-runtime"
git clone https://github.com/zai-org/ZCode.git "$ZCODE_SOURCE" &&
git -C "$ZCODE_SOURCE" checkout --detach 82a618d43999f50b22115cfba5d602ec2c6b9e8b &&
git -C "$ZCODE_SOURCE" apply --check "$PWD/apps/starry/zcode/handoff/zcode-api-key-paste.patch" &&
git -C "$ZCODE_SOURCE" apply "$PWD/apps/starry/zcode/handoff/zcode-api-key-paste.patch" &&
pnpm --dir "$ZCODE_SOURCE" --filter @zcode/cli... install --frozen-lockfile &&
pnpm --dir "$ZCODE_SOURCE" --filter @zcode/cli... build &&
bash apps/starry/zcode/prepare-tui-runtime.sh "$ZCODE_SOURCE" "$ZCODE_TUI_RUNTIME_DIR"
```

CLI 将 TUI 作为独立模块加载。先应用补丁再构建和打包，`prepare-tui-runtime.sh` 会将修复版 `@zcode/tui/dist/index.js` 放进客机运行时。原验收通过本地服务把同模块装入已启动客机。下面的交接方式从构建时打入镜像，命令组合尚未重新冷启动整套复验。

```sh
stty size
export ZCODE_DIST_DIR="$ZCODE_SOURCE/apps/zcode-cli/packages/cli/dist"
cargo xtask starry app qemu -t zcode --arch x86_64 \
  --qemu-config apps/starry/zcode/qemu-x86_64-functional.toml
```

`stty size` 输出是宿主终端的行数和列数，下一段使用这两个数。真实模型需要网络，使用上面的 functional 配置。进入客机后保持终端尺寸不变。

## 在客机启动并配置

在 `root@starry:...#` 下执行。把第一行示例的 `33 147` 换成实际宿主行数和列数。重进时也先同步尺寸。

```sh
stty rows 33 cols 147
export TERM=xterm-256color
(
  set -eu
  umask 077
  base=/tmp/zcode-key-review
  mkdir -p "$base/app" "$base/home" "$base/work"
  cp /opt/zcode/zcode.cjs "$base/app/zcode.cjs"
  tar -xzf /opt/zcode/tui-node-modules.tar.gz -C "$base/app"
  if [ ! -f "$base/home/credential-secret" ]; then
    node -e 'const fs=require("node:fs");const crypto=require("node:crypto");fs.writeFileSync(process.argv[1],crypto.randomBytes(32).toString("hex"),{mode:0o600,flag:"wx"});' "$base/home/credential-secret"
  fi
  chmod 600 "$base/home/credential-secret"
  unset ZCODE_CREDENTIAL_SECRET
  cd "$base/work"
  exec env HOME="$base/home" ZCODE_ENV=test ZCODE_DATA_BASE_DIR="$base/home" \
    ZCODE_CREDENTIAL_SECRET_FILE="$base/home/credential-secret" \
    ZCODE_PERSONAL_PROVIDER_CONFIG_FILE="$base/home/personal.json" \
    ZCODE_BUILTIN_PROVIDER_CONFIG_FILE=/opt/zcode/provider/zcode-builtin.json \
    ZCODE_STORAGE_DIR="$base/home/storage" ZCODE_SESSION_DB_PATH="$base/home/sessions.db" \
    ZCODE_MODEL_TELEMETRY_ENABLED=false \
    /opt/zcode/tui-runtime/node "$base/app/zcode.cjs" tui --locale en-US --mode build \
      --workflow-mode disabled --agent-always-background off
)
```

1. 输入 `/login`，选择 **BigModel Coding Plan API Key**，按 Enter。
2. 用终端的粘贴快捷键粘贴本人密钥。VS Code Linux 终端可用 Ctrl+Shift+V。输入框从占位变为星号后按 Enter 保存。Ctrl+U 清空，Esc 返回。
3. 从 `/model` 选择 **GLM-5.3-Flash**，再输入 `/effort low`。当前原生配置显示账号提供方 `account:bigmodel-individual-coding-plan`。
4. 发送「请实际执行 `date '+%Y-%m-%d %H:%M:%S %Z'`，根据输出告诉我时间和时区。」看到 Bash 完成和模型回复后，用 Ctrl+C 并按提示确认退出。回到 shell 可运行 `printf 'MANUAL_SHELL_RECOVERED\n'` 检查终端。
5. 在关闭 QEMU 前把实验文档、代码和脱敏结果保存到宿主。这里的客机磁盘使用 `discard`，关机后不保留临时配置。密钥和凭据保护文件仅保留在个人环境。

## 后续验证

- L2 的文件、Shell、搜索、Git、回环 HTTP 和会话恢复证据来自早期团队基线。入口和用例见原应用 README（交接分支的 `apps/starry/zcode/README.md`）。
- Linux PTY 和 StarryOS 串口的固定响应完整交互、独立受控 HTTP 均通过。用例和驱动在 `../tests/`，驱动默认沿用原实验容器的 `/phase3` 目录结构。
- 粘贴修复另有 Linux 实际终端验证与 221 项 TUI 测试。CLI 类型检查 34 项通过。根全量类型检查曾在 Node 堆上限处退出 134。
- 客机内 PTY 首帧、实时缩放、其他服务商入口和密钥原文显示留待后续。正常串口退出已通过本次实操，历史间歇异常继续保留。
