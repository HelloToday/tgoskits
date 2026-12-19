import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import {
  startMockOpenAiServer,
  runZcodeJson,
  lastToolOutput,
} from "./zcode-fixtures.mjs";

// The independent target records requests for verification by the outer runner.
const endpoint = process.env.RSI_HTTP_BASE;
assert.match(endpoint, /^http:\/\/(?:\d{1,3}\.){3}\d{1,3}:\d+\/$/);
assert.ok(!new URL(endpoint).hostname.startsWith("127."));
const root = fs.mkdtempSync(path.join(os.tmpdir(), "rsi-network-"));
const token = crypto.randomBytes(12).toString("hex");
const mock = await startMockOpenAiServer();
try {
  mock.setHandler(({ step, messages }) => {
    if (step === 1)
      return {
        tool: "Bash",
        input: {
          command:
            `curl --noproxy '*' --fail --silent --show-error --max-time 30 '${endpoint}ping?token=${token}' && ` +
            `curl --noproxy '*' --fail --silent --show-error --max-time 30 --data '${token}' '${endpoint}echo'`,
          timeout: 70000,
        },
      };
    assert.equal(step, 2);
    assert.ok(lastToolOutput(messages).includes(`PONG:${token}`));
    assert.ok(lastToolOutput(messages).includes(`ECHO:${token}`));
    return "RSI_NETWORK_DONE";
  });
  const { parsed } = await runZcodeJson(
    "Use Bash to GET and POST to the controlled HTTP endpoint",
    {
      homeDir: root,
      workDir: root,
      mockBaseUrl: mock.baseUrl,
    },
  );
  mock.assertNoError();
  assert.equal(mock.getStep(), 2);
  assert.equal(parsed.response, "RSI_NETWORK_DONE");
  console.log(
    "RSI_NETWORK_RESULT=" + JSON.stringify({ passed: true, token, endpoint }),
  );
} finally {
  await mock.close();
  fs.rmSync(root, { recursive: true, force: true });
}
