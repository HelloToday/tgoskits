import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { spawn, execFileSync } from "node:child_process";
import { DatabaseSync } from "node:sqlite";

const access = JSON.parse(fs.readFileSync(process.env.RSI_ACCESS_FILE, "utf8"));
const root = process.env.RSI_ARTIFACT_DIR;
const home = path.join(root, "home");
const work = path.join(root, "work");
fs.mkdirSync(home, { recursive: true, mode: 0o700 });
fs.mkdirSync(work, { mode: 0o700 });
const token = process.env.RSI_TEST_TOKEN;
const initial = `nonce=${token}\nstate=pending\n`;
fs.writeFileSync(path.join(work, "task.txt"), initial);
fs.writeFileSync(path.join(root, "initial.txt"), initial);
const personal = path.join(home, "personal.json");
fs.writeFileSync(
  personal,
  JSON.stringify({
    schemaVersion: 1,
    config: {
      providerConfigRules: {
        providerRules: [
          {
            providerId: "rsi-bigmodel",
            templateId: "bigmodel-api",
            config: {
              group: "standard-personal",
              personalModelIds: [access.model],
              access: {
                type: "zhipu-coding-plan-api-key",
                apiKey: access.apiKey,
              },
              api: { type: "anthropic-messages", baseUrl: access.baseUrl },
            },
          },
        ],
      },
      modelConfigRules: {
        providerModelRules: [
          {
            providerId: "rsi-bigmodel",
            modelId: access.model,
            config: {
              enabled: true,
              optionSpecs: { maxOutputTokens: { max: 4096 } },
            },
          },
        ],
        manualProviderModelRules: [],
      },
      defaultModelSelection: {
        providerId: "rsi-bigmodel",
        modelId: access.model,
        options: { reasoningLevel: "low" },
      },
    },
  }),
  { mode: 0o600 },
);
fs.chmodSync(personal, 0o600);
fs.mkdirSync(path.join(home, ".zcode/cli"), { recursive: true });
fs.writeFileSync(
  path.join(home, ".zcode/cli/config.json"),
  JSON.stringify({
    features: { memory: false, mcp: false, subagent: false, skill: false },
    plugins: { enabled: false },
    skills: { enabled: false },
    hooks: { enabled: false },
    memory: { use: false },
  }),
);
const source = process.env.ZCODE_SOURCE || "/opt/zcode/zcode.cjs";
const cli = path.join(home, "zcode.cjs");
fs.copyFileSync(source, cli);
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
const env = {
  ...process.env,
  HOME: home,
  ZCODE_ENV: "test",
  ZCODE_DATA_BASE_DIR: home,
  ZCODE_STORAGE_DIR: path.join(home, "storage"),
  ZCODE_SESSION_DB_PATH: path.join(home, "sessions.db"),
  ZCODE_PERSONAL_PROVIDER_CONFIG_FILE: personal,
  ZCODE_BUILTIN_PROVIDER_CONFIG_FILE: path.join(
    path.dirname(source),
    "provider/zcode-builtin.json",
  ),
  ZCODE_MODEL_TELEMETRY_ENABLED: "false",
  TERM: "xterm-256color",
  LANG: "C.UTF-8",
};
const probe = process.argv.includes("--probe");
const args = probe
  ? [
      "-p",
      "Compute 2+3. Reply with the number alone.",
      "--output-format",
      "json",
    ]
  : ["tui", "--locale", "en-US"];
args.push(
  "--mode",
  "yolo",
  "--workflow-mode",
  "disabled",
  "--agent-always-background",
  "off",
);
const redact = (text) => text.split(access.apiKey).join("[REDACTED]");
let timer;
let observer;
let completedTurns = 0;
const logOffsets = new Map();
const runtimeLogDir = path.join(home, ".zcode/cli/log");
function observeTurnCompletion() {
  if (!fs.existsSync(runtimeLogDir)) return;
  for (const file of fs.readdirSync(runtimeLogDir)) {
    if (!file.endsWith(".jsonl")) continue;
    const filename = path.join(runtimeLogDir, file);
    const start = logOffsets.get(file) || 0;
    const bytes = fs.readFileSync(filename);
    const tail = bytes.subarray(start);
    const end = tail.lastIndexOf(10);
    if (end < 0) continue;
    logOffsets.set(file, start + end + 1);
    for (const line of tail.subarray(0, end).toString("utf8").split("\n")) {
      const event = JSON.parse(line);
      if (event.event === "turn.completed") {
        completedTurns += 1;
        fs.writeFileSync(
          path.join(root, "turn-state.json"),
          JSON.stringify({ completedTurns }),
        );
        fetch(process.env.RSI_STATUS_URL, {
          method: "POST",
          body: JSON.stringify({ completedTurns }),
        }).catch(() => console.error("RSI_CONTROL_FAILED"));
      }
    }
  }
}
try {
  const child = spawn(
    process.env.ZCODE_TUI_NODE || process.execPath,
    [cli, ...args],
    {
      cwd: work,
      env,
      stdio: probe ? ["ignore", "pipe", "pipe"] : "inherit",
    },
  );
  if (!probe) observer = setInterval(observeTurnCompletion, 100);
  let stdout = "";
  let stderr = "";
  if (probe) {
    child.stdout.on("data", (chunk) => (stdout += chunk));
    child.stderr.on("data", (chunk) => (stderr += chunk));
  }
  timer = setTimeout(() => child.kill("SIGTERM"), 600000);
  const outcome = await new Promise((resolve, reject) => {
    child.once("error", reject);
    child.once("close", (code, signal) => resolve({ code, signal }));
  });
  if (probe) {
    fs.writeFileSync(path.join(root, "probe.stdout"), redact(stdout));
    fs.writeFileSync(path.join(root, "probe.stderr"), redact(stderr));
  }
  assert.equal(
    outcome.code,
    0,
    JSON.stringify(outcome) + redact(stderr).slice(-2000),
  );

  const db = new DatabaseSync(env.ZCODE_SESSION_DB_PATH, { readOnly: true });
  let usage, tools, parts;
  try {
    usage = db
      .prepare(
        `SELECT query_source,provider_id,model_id,status,finish_reason,
      tool_call_count,input_tokens,output_tokens,provider_total_tokens,retry_count
      FROM model_usage ORDER BY started_at`,
      )
      .all();
    tools = db
      .prepare(
        `SELECT tool_name,status,exit_code,error_type FROM tool_usage ORDER BY started_at`,
      )
      .all();
    parts = db
      .prepare(
        `SELECT m.data AS message,p.data AS part FROM part p
      JOIN message m ON p.message_id=m.id ORDER BY m.sequence,p.sequence`,
      )
      .all()
      .map((row) => ({
        message: JSON.parse(row.message),
        part: JSON.parse(row.part),
      }));
  } finally {
    db.close();
  }
  const logEvents = [];
  const logDir = path.join(home, ".zcode/cli/log");
  for (const file of fs.readdirSync(logDir)) {
    if (!file.endsWith(".jsonl")) continue;
    for (const line of fs
      .readFileSync(path.join(logDir, file), "utf8")
      .trim()
      .split("\n")) {
      const event = JSON.parse(line);
      if (event.event === "model.request.completed") logEvents.push(event);
    }
  }
  const evidence = { usage, tools, parts, logEvents };
  fs.writeFileSync(
    path.join(root, "provider-evidence.json"),
    redact(JSON.stringify(evidence, null, 2)),
  );
  const completed = usage.filter(
    (row) => row.status === "completed" && row.provider_id === "rsi-bigmodel",
  );
  assert.ok(
    completed.some(
      (row) => row.model_id === access.model && row.output_tokens > 0,
    ),
  );
  assert.ok(
    logEvents.some((event) =>
      event.context?.baseURL?.startsWith(access.baseUrl),
    ),
  );
  if (probe) {
    assert.equal(JSON.parse(stdout.trim()).response.trim(), "5");
  } else {
    const final = fs.readFileSync(path.join(work, "task.txt"), "utf8");
    fs.writeFileSync(path.join(root, "final.txt"), final);
    assert.equal(final, initial.replace("state=pending", "state=done"));
    assert.ok(
      tools.some((row) => row.status === "completed"),
      "No completed real tool call",
    );
    const assistantText = parts
      .filter(
        (row) => row.message.role === "assistant" && row.part.type === "text",
      )
      .map((row) => row.part.text)
      .join("\n");
    assert.ok(
      assistantText.includes("RSI_SUM=5"),
      "Missing real arithmetic answer",
    );
    assert.ok(
      assistantText.includes(`RSI_MEMORY=${token}`),
      "Missing real second-turn recall",
    );
    assert.ok(
      assistantText.includes("RSI_FILE_DONE"),
      "Missing final tool-task answer",
    );
  }
  fs.writeFileSync(
    path.join(root, "verification.json"),
    JSON.stringify(
      {
        passed: true,
        probe,
        ...outcome,
        model: access.model,
        endpoint: access.baseUrl,
        requests: usage.length,
        completedRequests: completed.length,
        inputTokens: usage.reduce(
          (sum, row) => sum + (row.input_tokens || 0),
          0,
        ),
        outputTokens: usage.reduce(
          (sum, row) => sum + (row.output_tokens || 0),
          0,
        ),
        tools,
      },
      null,
      2,
    ),
  );
  console.log("RSI_REAL_VERIFIED");
} catch (error) {
  fs.writeFileSync(
    path.join(root, "verification.json"),
    JSON.stringify(
      {
        passed: false,
        error: redact(String(error.stack || error)),
      },
      null,
      2,
    ),
  );
  console.log("RSI_REAL_FAILED");
  process.exitCode = 1;
} finally {
  clearTimeout(timer);
  clearInterval(observer);
  fs.rmSync(personal, { force: true });
}
