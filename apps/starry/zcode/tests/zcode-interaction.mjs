#!/usr/bin/env node
// Shared scenario for Linux terminals and the StarryOS serial console.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import crypto from "node:crypto";
import { spawn, execFileSync } from "node:child_process";
import {
  startMockOpenAiServer,
  writeIsolatedConfig,
  buildZcodeEnv,
  lastToolOutput,
  allMessagesText,
} from "./zcode-fixtures.mjs";

async function main() {
  const root = process.env.RSI_ARTIFACT_DIR;
  assert.ok(root, "RSI_ARTIFACT_DIR is required");
  fs.mkdirSync(root, { recursive: true });
  fs.writeFileSync(path.join(path.dirname(root), "last-run.txt"), root);
  const home = path.join(root, "home"),
    work = path.join(root, "work");
  fs.mkdirSync(home);
  fs.mkdirSync(work);
  const nonce = crypto.randomBytes(12).toString("hex");
  const target = path.join(work, "task.txt");
  const initial = `nonce=${nonce}\nstate=pending\n`;
  fs.writeFileSync(target, initial);
  fs.writeFileSync(path.join(root, "initial.txt"), initial);
  const smoke = false;
  const requests = [];
  const mock = await startMockOpenAiServer({
    onExchange(exchange) {
      fs.appendFileSync(
        path.join(root, "protocol.jsonl"),
        JSON.stringify(exchange) + "\n",
      );
    },
  });
  mock.setHandler(({ step, payload, messages }) => {
    requests.push(payload);
    fs.appendFileSync(
      path.join(root, "requests.jsonl"),
      JSON.stringify({ step, payload }) + "\n",
    );
    if (!payload.tools?.length) return "RSI session title";
    const user = messages.filter((m) => m.role === "user").at(-1);
    const input =
      typeof user?.content === "string"
        ? user.content
        : JSON.stringify(user?.content);
    if (input === "RSI fixture first input") return "RSI_FIRST_REPLY";
    if (input.includes("RSI fixture second input")) {
      assert.equal(
        input,
        "RSI fixture second input",
        "Input retained an earlier draft",
      );
      assert.ok(
        allMessagesText(messages).includes("RSI fixture first input"),
        "Missing first user input",
      );
      assert.ok(
        allMessagesText(messages).includes("RSI_FIRST_REPLY"),
        "Missing first reply in second-turn history",
      );
      return "RSI_SECOND_REPLY";
    }
    if (input.includes("RSI fixture file task")) {
      const start = messages.findLastIndex(
        (m) =>
          m.role === "user" &&
          String(m.content).includes("RSI fixture file task"),
      );
      const results = messages.slice(start).filter((m) => m.role === "tool");
      if (results.length === 0)
        return { tool: "Read", input: { file_path: target } };
      if (results.length === 1) {
        assert.ok(lastToolOutput(messages).includes(nonce));
        assert.ok(lastToolOutput(messages).includes("state=pending"));
        return {
          tool: "Edit",
          input: {
            file_path: target,
            old_string: "state=pending",
            new_string: "state=done",
          },
        };
      }
      if (results.length === 2)
        return {
          tool: "Bash",
          input: {
            command: `cat '${target}' && printf 'RSI_SHELL_DONE\\n'`,
            timeout: 30000,
          },
        };
      assert.equal(results.length, 3);
      assert.match(lastToolOutput(messages), /state=done/);
      assert.match(lastToolOutput(messages), /RSI_SHELL_DONE/);
      return "RSI_FILE_REPLY";
    }
    if (input.includes("RSI fixture cancel input"))
      return {
        holdOpen: true,
        onOpen(req, res) {
          fs.writeFileSync(path.join(root, "cancel-observed"), "pending");
          console.log("RSI_CANCEL_PENDING");
          res.once("close", () => {
            fs.writeFileSync(path.join(root, "cancel-closed"), "closed");
            console.log("RSI_CANCEL_CLOSED");
          });
        },
      };
    if (input.includes("RSI fixture after cancel"))
      return "RSI_AFTER_CANCEL_REPLY";
    throw new Error("Unexpected main TUI request");
  });
  writeIsolatedConfig(home, mock.baseUrl);
  const env = {
    ...buildZcodeEnv(home),
    TERM: "xterm-256color",
    LANG: "C.UTF-8",
  };
  const node = process.env.ZCODE_TUI_NODE || process.execPath;
  const cli = path.join(home, "zcode.cjs");
  fs.copyFileSync(process.env.ZCODE_SOURCE || "/opt/zcode/zcode.cjs", cli);
  if (process.env.ZCODE_RUNTIME_DIR) {
    fs.symlinkSync(
      path.join(process.env.ZCODE_RUNTIME_DIR, "node_modules"),
      path.join(home, "node_modules"),
    );
  } else {
    execFileSync("tar", [
      "-xzf",
      "/opt/zcode/tui-node-modules.tar.gz",
      "-C",
      home,
    ]);
  }
  let outcome;
  try {
    const child = spawn(
      node,
      [
        cli,
        "tui",
        "--mode",
        "yolo",
        "--locale",
        "en-US",
        "--workflow-mode",
        "disabled",
        "--agent-always-background",
        "off",
      ],
      { cwd: work, env, stdio: "inherit" },
    );
    const timer = setTimeout(() => child.kill("SIGTERM"), 900000);
    try {
      outcome = await new Promise((resolve, reject) => {
        child.once("error", reject);
        child.once("close", (code, signal) => resolve({ code, signal }));
      });
    } finally {
      clearTimeout(timer);
    }
    assert.equal(outcome.code, 0, JSON.stringify(outcome));
    mock.assertNoError();
    if (!smoke) {
      assert.equal(
        fs.readFileSync(target, "utf8"),
        initial.replace("state=pending", "state=done"),
      );
      assert.ok(
        fs.existsSync(path.join(root, "cancel-closed")),
        "Provider stream was not closed after cancellation",
      );
      const mainRequests = requests.filter((r) => r.tools?.length);
      assert.ok(
        mainRequests.some((r) =>
          allMessagesText(r.messages).includes("RSI_SECOND_REPLY"),
        ),
      );
      assert.ok(
        mainRequests.some((r) =>
          allMessagesText(r.messages).includes("RSI fixture after cancel"),
        ),
      );
    }
    const report = {
      passed: true,
      smoke,
      nonce,
      mainRequests: requests.filter((r) => r.tools?.length).length,
      auxiliaryRequests: requests.filter((r) => !r.tools?.length).length,
      ...outcome,
    };
    fs.writeFileSync(
      path.join(root, "verification.json"),
      JSON.stringify(report, null, 2),
    );

    console.log(JSON.stringify({ artifactDirectory: root, ...report }));
    console.log("RSI_INTERACTION_PASSED");
  } catch (error) {
    fs.writeFileSync(
      path.join(root, "verification.json"),
      JSON.stringify(
        { passed: false, error: String(error.stack || error), outcome },
        null,
        2,
      ),
    );
    console.error(error.stack || error);
    console.error("TUI_ARTIFACTS=" + root);
    console.log("RSI_INTERACTION_FAILED");
    process.exitCode = 1;
  } finally {
    await mock.close();
    const exported = path.join(root, "export");
    fs.mkdirSync(exported, { recursive: true });
    for (const name of [
      "verification.json",
      "initial.txt",
      "driver-exit.json",
      "driver.stdout",
      "driver.stderr",
      "requests.jsonl",
      "protocol.jsonl",
      "tui.terminal",
      "cancel-observed",
      "cancel-closed",
    ]) {
      const source = path.join(root, name);
      if (fs.existsSync(source))
        fs.copyFileSync(source, path.join(exported, name));
    }
    if (fs.existsSync(target))
      fs.copyFileSync(target, path.join(exported, "final.txt"));
  }
}
main().catch((error) => {
  console.error(error);
  console.log("RSI_INTERACTION_FAILED");
  process.exitCode = 1;
});
