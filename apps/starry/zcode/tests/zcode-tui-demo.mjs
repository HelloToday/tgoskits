import { execFileSync, spawn } from "node:child_process";
import { once } from "node:events";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { buildZcodeEnv, startMockOpenAiServer, writeIsolatedConfig } from "./zcode-suite.mjs";

if (!process.stdin.isTTY || !process.stdout.isTTY) {
  throw new Error("The ZCode TUI demo needs an interactive terminal");
}

const home = fs.mkdtempSync(path.join(os.tmpdir(), "zcode-tui-"));
let server;
try {
  const cli = path.join(home, "zcode.cjs");
  fs.copyFileSync("/opt/zcode/zcode.cjs", cli);
  execFileSync("tar", ["-xzf", "/opt/zcode/tui-node-modules.tar.gz", "-C", home], { stdio: "inherit" });
  server = await startMockOpenAiServer();
  server.setHandler(() => "Hello from the StarryOS loopback mock.");
  writeIsolatedConfig(home, server.baseUrl);
  const env = buildZcodeEnv(home);
  const child = spawn(
    "/opt/zcode/tui-runtime/node",
    [cli, "tui", "--locale", "en-US"],
    { cwd: home, env, stdio: "inherit" },
  );
  const [code, signal] = await once(child, "exit");
  server.assertNoError();
  console.log("ZCode TUI mock requests: " + server.getStep());
  if (signal) console.error("ZCode TUI exited on", signal);
  process.exitCode = code ?? 1;
} finally {
  await server?.close();
  fs.rmSync(home, { recursive: true, force: true });
}
