#!/usr/bin/env python3
"""Run shared Harness scenarios through a Linux PTY or StarryOS serial console."""
import argparse
import base64
import errno
import fcntl
import http.server
import io
import json
import os
from pathlib import Path
import pty
import re
import select
import shlex
import signal
import socket
import struct
import tarfile
import termios
import threading
import time

parser = argparse.ArgumentParser()
parser.add_argument("platform", choices=["linux", "starry"])
parser.add_argument("output", type=Path)
parser.add_argument("--corrupt-http", action="store_true", help="Verify failure propagation with an incorrect HTTP response")
args = parser.parse_args()
args.output.mkdir(parents=True, exist_ok=False)
requests = []

class Target(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        from urllib.parse import urlsplit, parse_qs
        url = urlsplit(self.path)
        token = parse_qs(url.query).get("token", [""])[0]
        self.respond(200 if url.path == "/ping" else 404, "PONG:" + token, "")

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode()
        self.respond(200 if self.path == "/echo" else 404, "ECHO:" + body, body)

    def respond(self, status, body, request_body):
        requests.append({"method":self.command,"path":self.path,"body":request_body,"peer":self.client_address[0],"status":status})
        encoded = ("INCORRECT_RESPONSE" if args.corrupt_http else body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, *unused):
        pass

server = http.server.ThreadingHTTPServer(("0.0.0.0", 0), Target)
port = server.server_port
host = "10.0.2.2" if args.platform == "starry" else socket.gethostbyname(socket.gethostname())
endpoint = f"http://{host}:{port}/"
workspace = Path(__file__).resolve().parents[4]
tests = Path(__file__).resolve().parent
runtime = "/phase3/tui/peer-glibc-runtime"
source = "/phase3/zcode/apps/zcode-cli/packages/cli/dist/zcode.cjs"
command = ["bash", "--noprofile", "--norc", "-i"]
if args.platform == "starry":
    command = ["cargo", "xtask", "starry", "app", "qemu", "-t", "zcode", "--arch", "x86_64",
               "--qemu-config", "apps/starry/zcode/qemu-x86_64-functional.toml"]
    os.environ.update(CARGO_NET_OFFLINE="true", TGOS_IMAGE_DOWNLOAD_DIR="/phase3/tgosimages",
                      ZCODE_DIST_DIR=str(Path(source).parent), ZCODE_TUI_RUNTIME_DIR=runtime)
transcript = bytearray()
marks = {}
started = time.monotonic()
result = {"platform":args.platform,"command":command,"endpoint":endpoint,"passed":False,"corrupt_http":args.corrupt_http,"marks":marks}
pid, master = pty.fork()
if pid == 0:
    os.chdir(workspace)
    os.environ.update(PS1="RSI_SHELL_READY> ", TERM="xterm-256color")
    os.execvp(command[0], command)
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()
fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 38, 110, 0, 0))
raw = (args.output / "terminal.log").open("wb", buffering=0)

def send(data):
    view = memoryview(data)
    while view:
        count = os.write(master, view)
        view = view[count:]

def pump(timeout, pattern=None, offset=0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        failure = re.search(rb"RSI_(?:NETWORK|TUI)_RC=[1-9][0-9]*", transcript[offset:])
        if failure:
            raise RuntimeError("Scenario returned nonzero: " + failure[0].decode())
        if pattern and (match := re.search(pattern, transcript[offset:])):
            return offset + match.end()
        if not select.select([master], [], [], min(.25, max(0, deadline-time.monotonic())))[0]:
            continue
        try:
            data = os.read(master, 65536)
        except OSError as error:
            if error.errno == errno.EIO:
                break
            raise
        if not data:
            break
        old = len(transcript)
        transcript.extend(data)
        raw.write(data)
        # Reply to terminal capability queries, including split reads.
        tail_start = max(0, old - 4)
        tail = transcript[tail_start:]
        for query, reply in ((b"\x1b[6n", b"\x1b[1;1R"), (b"\x1b[c", b"\x1b[?1;2c")):
            start = 0
            while (found := tail.find(query, start)) >= 0:
                if tail_start + found + len(query) > old:
                    send(reply)
                start = found + len(query)
    if pattern:
        raise RuntimeError(f"Timed out waiting for {pattern!r}. Tail={bytes(transcript[-500:])!r}")
    return len(transcript)

def mark(name):
    marks[name] = round(time.monotonic()-started, 3)
    print(name, marks[name], flush=True)

def shell(command, marker, timeout=180):
    offset = len(transcript)
    send(command.encode() + b"\r")
    return pump(timeout, marker, offset)

def turn(text, expected):
    offset = len(transcript)
    send(b"\x1b[200~" + text.encode() + b"\x1b[201~")
    offset = pump(40, re.escape(text.encode()), offset)
    send(b"\r")
    pump(180, expected, offset)
    mark(text)

try:
    pump(1100, rb"root@starry:" if args.platform == "starry" else rb"RSI_SHELL_READY> ")
    mark("shell_ready")
    remote_tests = "/usr/bin" if args.platform == "starry" else str(tests)
    artifact = "/tmp/rsi-functional-" + str(os.getpid())
    settings = {"RSI_HTTP_BASE":endpoint, "RSI_ARTIFACT_DIR":artifact,
                "ZCODE_TUI_NODE":"/opt/zcode/tui-runtime/node",
                "ZCODE_SCRIPT":"/opt/zcode/zcode.cjs" if args.platform == "starry" else source}
    if args.platform == "linux":
        settings.update(ZCODE_SOURCE=source, ZCODE_RUNTIME_DIR=runtime)
    exports = "export " + " ".join(k+"="+shlex.quote(v) for k,v in settings.items())
    shell("stty rows 38 cols 110; export TERM=xterm-256color; " + exports +
          "; node " + shlex.quote(remote_tests+"/zcode-network.mjs") +
          "; printf 'RSI_NETWORK_RC=%s\\n' \"$?\"", rb"RSI_NETWORK_RC=0\r?\n")
    net = re.findall(rb"RSI_NETWORK_RESULT=(\{[^\r\n]+\})", transcript)
    network = json.loads(net[-1])
    token = network["token"]
    assert any(r["method"]=="GET" and r["path"]=="/ping?token="+token and r["status"]==200 for r in requests), requests
    assert any(r["method"]=="POST" and r["path"]=="/echo" and r["body"]==token and r["status"]==200 for r in requests), requests
    result["network"] = network
    mark("network_verified")
    offset = len(transcript)
    send(("RSI_TERMINAL_BEFORE=$(stty -g); node " + shlex.quote(remote_tests+"/zcode-interaction.mjs") +
          "; RSI_TUI_RC=$?; test \"$RSI_TERMINAL_BEFORE\" = \"$(stty -g)\"; RSI_TERM_RC=$?; " +
          "printf 'RSI_TUI_RC=%s RSI_TERM_RC=%s\\n' \"$RSI_TUI_RC\" \"$RSI_TERM_RC\"\r").encode())
    pump(360, rb"Type a prompt", offset)
    mark("tui_ready")
    turn("RSI fixture first input", rb"RSI_FIRST_REPLY")
    turn("RSI fixture second input", rb"RSI_SECOND_REPLY")
    turn("RSI fixture file task", rb"RSI_FILE_REPLY")
    turn("RSI fixture cancel input", rb"RSI_CANCEL_PENDING")
    offset = len(transcript)
    send(b"\x1b")
    pump(90, rb"RSI_CANCEL_CLOSED", offset)
    turn("RSI fixture after cancel", rb"RSI_AFTER_CANCEL_REPLY")
    offset = len(transcript)
    for unused in range(2):
        send(b"\x03")
        pump(.30)
    pump(60, rb"RSI_TUI_RC=0 RSI_TERM_RC=0\r?\n", offset)
    mark("exit_and_termios_verified")
    shell("printf 'RSI_SHELL_%s\\n' RECOVERED", rb"RSI_SHELL_RECOVERED\r?\n")
    offset = len(transcript)
    shell("printf 'RSI_ARCHIVE_%s\\n' BEGIN; tar -czf - -C " + shlex.quote(artifact) +
          " export | base64; printf 'RSI_ARCHIVE_%s\\n' END", rb"RSI_ARCHIVE_END\r?\n")
    match = re.search(rb"RSI_ARCHIVE_BEGIN\r?\n(.*?)RSI_ARCHIVE_END", transcript[offset:], re.S)
    archive = base64.b64decode(re.sub(rb"\s", b"", match[1]), validate=True)
    (args.output / "evidence.tar.gz").write_bytes(archive)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        verification = json.load(tar.extractfile("export/verification.json"))
    assert verification["passed"], verification
    result["interaction"] = verification
    send(b"poweroff -f\r" if args.platform == "starry" else b"exit\r")
    pump(45)
    done, status = os.waitpid(pid, os.WNOHANG)
    if done != pid:
        raise RuntimeError("Runner did not terminate after clean shutdown")
    result["runner_exit"] = os.waitstatus_to_exitcode(status)
    pid = None
    assert result["runner_exit"] == 0, result
    result["passed"] = True
except Exception as error:
    result["error"] = str(error)
finally:
    if pid:
        try:
            os.killpg(pid, signal.SIGTERM)
            deadline = time.monotonic()+5
            while time.monotonic()<deadline:
                done, status = os.waitpid(pid, os.WNOHANG)
                if done:
                    break
                time.sleep(.05)
            else:
                os.killpg(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
        except ProcessLookupError:
            pass
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)
    raw.close()
    os.close(master)
    (args.output / "http-requests.json").write_text(json.dumps(requests, indent=2)+"\n")
    (args.output / "result.json").write_text(json.dumps(result, indent=2)+"\n")
    print(json.dumps(result, indent=2), flush=True)
raise SystemExit(0 if result["passed"] else 1)
