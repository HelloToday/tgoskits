# StarryOS ZCode Harness (`apps/starry/zcode`)

在 StarryOS 上适配并验证 [`zai-org/ZCode`](https://github.com/zai-org/ZCode)（`v4.2.0`，commit `82a618d43999f50b22115cfba5d602ec2c6b9e8b`，`@zcode/cli 0.18.4`）。

团队接手请先阅读[启动、配置与验收交接](handoff/README.md)。

## 运行前提

- 运行 `zcode`（基于 Node.js `>= 24`）修改进程标题（`process.title` / libuv `uv_setup_args`）时，需要内核用户栈参数区满足从低到高连续布局（参见 [PR #3357](https://github.com/rcore-os/tgoskits/pull/3357)）。
- 宿主机构建依赖：`bash`、`install`、`readelf`、`e2fsprogs`（`debugfs` / `e2fsck` / `resize2fs` / `dumpe2fs`）。
- 首次从源码构建 `zcode.cjs` 需要宿主机具备 `git`、`node`（`>= 24`）与 `pnpm`；若本地已有预构建产物目录（含 `zcode.cjs` 与 `provider/zcode-builtin.json`），可通过 `ZCODE_DIST_DIR=/path/to/dist` 直接注入，产物会缓存于 `target/zcode/assets/`（不进入 Git）。

## 快速验证（`x86_64`）

### StarryOS QEMU 一键运行（Level 1 + Level 2）

```bash
cargo xtask starry app qemu -t zcode --arch x86_64
```

### Linux 宿主机基线对照

```bash
ZCODE_SCRIPT=/path/to/zcode.cjs node apps/starry/zcode/tests/zcode-suite.mjs
```

### Level 3 原生 TUI 演示

在 Linux x86_64 宿主机上，使用 glibc 版 Node.js 24、pnpm 和 patchelf。将 `ZCODE_SOURCE` 设为上面固定提交的源码目录，再构建 ZCode 并准备客机运行时。

    pnpm --dir "$ZCODE_SOURCE" --filter @zcode/cli... install --frozen-lockfile
    pnpm --dir "$ZCODE_SOURCE" --filter @zcode/cli... build
    bash apps/starry/zcode/prepare-tui-runtime.sh "$ZCODE_SOURCE" "$PWD/target/zcode-tui-runtime"
    ZCODE_DIST_DIR="$ZCODE_SOURCE/apps/zcode-cli/packages/cli/dist" \
      ZCODE_TUI_RUNTIME_DIR="$PWD/target/zcode-tui-runtime" \
      cargo xtask starry app qemu -t zcode --arch x86_64 --qemu-config qemu-x86_64-tui.toml

在 StarryOS 的 shell 中设置串口终端尺寸，再启动演示。

    stty rows 38 cols 110
    export TERM=xterm-256color
    node /usr/bin/zcode-tui-demo.mjs

界面显示 `mock-model` 后，输入一条消息并按 Enter。客机的本地模拟服务返回 `Hello from the StarryOS loopback mock.`。回复结束后连按两次 Ctrl+C 返回 shell，再用 `poweroff -f` 退出客机。演示使用临时会话和配置，无需模型密钥。

## 测试覆盖矩阵

1. **Level 1 离线启动检查**（`/usr/bin/zcode-offline-smoke.sh`）：
   - 检验 Alpine v3.23 musl Node.js `v24.x` 及内置 `node:sqlite` 可正常使用；
   - 检验 `zcode --version`（`0.18.4`）、`zcode --help` 与 `zcode doctor --json` 离线正常输出；
   - 检验依赖工具 `bash`、`rg`、`curl`、`git` 在客机内正常可用，输出 `STARRY_ZCODE_L1_PASSED`。
2. **Level 2 功能测试套件**（[tests/zcode-suite.mjs](tests/zcode-suite.mjs)，使用本地环回 Mock OpenAI SSE 服务与 HTTP 目标服务，全离线可重复且无硬编码真实密钥）：
   - `T01_offline_cli`：CLI 版本、帮助与 `doctor --json` 校验；
   - `T02_headless_prompt`：`-p ... --mode yolo --output-format json` 非交互端到端闭环；
   - `T03_fs_write_read_edit`：`Write` → `Read` → `Edit` 文件读写编辑及落盘逐字节校验；
   - `T04_shell_exec`：`Write` 脚本后经 `Bash` 工具执行 `node` 并核对标准输出；
   - `T05_code_search`：经 `Bash` 调用 `rg` 检索源码目录命中精确文件路径与行号；
   - `T06_git_ops`：仓库初始化、提交、`Read`+`Edit`、`git diff`、二次提交及历史提交数校验；
   - `T07_http_loopback`：本地环回 HTTP `GET /ping` 与 `POST /echo` 请求及载荷校验；
   - `T08_session_resume`：跨进程 `--resume <sessionId>` 恢复历史会话上下文并校验输出；
   - 最终输出 `RESULT zcode-suite passed=8/8 failed=0` 与 `STARRY_ZCODE_L2_PASSED`。
