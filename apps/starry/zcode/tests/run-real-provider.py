#!/usr/bin/env python3
"""Drive three real-provider scenarios and archive redacted terminal evidence."""
import argparse
import pyte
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
import struct
import tarfile
import termios
import threading
import time

parser = argparse.ArgumentParser()
parser.add_argument("platform", choices=["linux", "starry"])
parser.add_argument("output", type=Path)

args = parser.parse_args()
args.output.mkdir(parents=True, exist_ok=False)
credential_path = Path("/phase3/tui/real-api/access.json")
credential = json.loads(credential_path.read_text())
route = "/access/" + os.urandom(20).hex()
served = False
completed_turns = 0
status_route = "/status/" + os.urandom(20).hex()
class Target(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        global served
        if self.path != route or served:
            self.send_error(404)
            return
        served = True
        payload = json.dumps(credential).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
    def do_POST(self):
        global completed_turns
        if self.path != status_route:
            self.send_error(404)
            return
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        completed_turns = max(completed_turns, int(body["completedTurns"]))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *unused):
        pass
server = http.server.ThreadingHTTPServer(("0.0.0.0",0),Target)
port = server.server_port
endpoint = f"http://10.0.2.2:{port}{route}"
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
screen = pyte.Screen(110, 38)
terminal = pyte.ByteStream(screen)
transcript = bytearray()
marks = {}
started = time.monotonic()
result = {"platform":args.platform,"command":command,"endpoint":credential["baseUrl"],"passed":False,"marks":marks}
pid, master = pty.fork()
if pid == 0:
    os.chdir(workspace)
    os.environ.update(PS1="RSI_SHELL_READY> ", TERM="xterm-256color")
    os.execvp(command[0], command)
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()
fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 38, 110, 0, 0))


def send(data):
    view = memoryview(data)
    while view:
        count = os.write(master, view)
        view = view[count:]

def pump(timeout, pattern=None, offset=0, visible=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        failure = re.search(rb"RSI_(?:NETWORK|TUI)_RC=[1-9][0-9]*", transcript[offset:])
        if failure:
            raise RuntimeError("Scenario returned nonzero: " + failure[0].decode())
        if visible and visible in "\n".join(screen.display):
            return len(transcript)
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
        terminal.feed(data)

        # Reply to terminal capability queries, including split reads.
        tail_start = max(0, old - 4)
        tail = transcript[tail_start:]
        for query, reply in ((b"\x1b[6n", b"\x1b[1;1R"), (b"\x1b[c", b"\x1b[?1;2c")):
            start = 0
            while (found := tail.find(query, start)) >= 0:
                if tail_start + found + len(query) > old:
                    send(reply)
                start = found + len(query)
    if visible:
        raise RuntimeError("Missing visible text " + repr(visible) + " on screen " + repr(screen.display))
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

turn_number = 0
def turn(text, expected):
    global turn_number
    send(b"\x15")
    pump(40, visible="Type a prompt")
    offset = len(transcript)
    send(b"\x1b[200~" + text.encode() + b"\x1b[201~")
    pump(40, visible=text)
    send(b"\r")
    turn_number += 1
    deadline = time.monotonic() + 240
    while completed_turns < turn_number or "esc to interrupt" in "\n".join(screen.display):
        if time.monotonic() >= deadline:
            raise RuntimeError("Turn did not become idle: " + str(turn_number))
        pump(.1, offset=offset)
    pump(30, visible=expected)
    snapshot = "\n".join(screen.display).replace(credential["apiKey"], "[REDACTED]")
    (args.output / ("turn-" + str(turn_number) + ".screen.txt")).write_text(snapshot + "\n")
    mark(text)

try:
    pump(1100, rb"root@starry:" if args.platform == "starry" else rb"RSI_SHELL_READY> ")
    mark("shell_ready")
    remote_tests = "/usr/bin" if args.platform == "starry" else str(tests)
    artifact = "/tmp/rsi-real-" + str(os.getpid())
    token = os.urandom(8).hex()
    result["context_token"] = token
    access_file = "/tmp/rsi-access-"+str(os.getpid())+".json"
    settings = {"RSI_ACCESS_FILE":access_file,"RSI_ARTIFACT_DIR":artifact,
      "RSI_TEST_TOKEN":token,"RSI_STATUS_URL":f"http://{'10.0.2.2' if args.platform=='starry' else '127.0.0.1'}:{port}{status_route}","ZCODE_TUI_NODE":"/opt/zcode/tui-runtime/node"}
    if args.platform == "linux":
        settings.update(RSI_ACCESS_FILE=str(credential_path),ZCODE_SOURCE=source,ZCODE_RUNTIME_DIR=runtime)
    exports = "export " + " ".join(k+"="+shlex.quote(v) for k,v in settings.items())
    setup = "stty rows 38 cols 110; export TERM=xterm-256color; "
    if args.platform == "starry":
        setup += "umask 077; curl --noproxy '*' --fail --silent --show-error --max-time 30 " + shlex.quote(endpoint) + " -o " + shlex.quote(access_file) + " && "
    shell(setup + exports + "; printf 'RSI_REAL_SETUP_%s\\n' READY",rb"RSI_REAL_SETUP_READY\r?\n")
    offset = len(transcript)
    send(("RSI_TERMINAL_BEFORE=$(stty -g); node " + shlex.quote(remote_tests+"/zcode-real-session.mjs") +
          "; RSI_TUI_RC=$?; test \"$RSI_TERMINAL_BEFORE\" = \"$(stty -g)\"; RSI_TERM_RC=$?; " +
          "printf 'RSI_TUI_RC=%s RSI_TERM_RC=%s\\n' \"$RSI_TUI_RC\" \"$RSI_TERM_RC\"\r").encode())
    pump(360, rb"Type a prompt", offset)
    mark("tui_ready")
    turn("Remember code " + token + ". Answer 2+3 as RSI_SUM= then the result.", "RSI_SUM=5")
    turn("Recall the code. Reply RSI_MEMORY= followed by the code.", "RSI_MEMORY=" + token)
    turn("Read task.txt; change pending to done. Reply prefix RSI_FILE_ then DONE.", "RSI_FILE_DONE")
    offset = len(transcript)
    for unused in range(2):
        send(b"\x03")
        pump(.30)
    pump(60, rb"RSI_TUI_RC=0 RSI_TERM_RC=0\r?\n", offset)
    mark("exit_and_termios_verified")
    shell("printf 'RSI_SHELL_%s\\n' RECOVERED", rb"RSI_SHELL_RECOVERED\r?\n")
    offset = len(transcript)
    shell("printf 'RSI_ARCHIVE_%s\\n' BEGIN; tar -czf - -C " + shlex.quote(artifact) +
          " verification.json initial.txt final.txt provider-evidence.json | base64; printf 'RSI_ARCHIVE_%s\\n' END", rb"RSI_ARCHIVE_END\r?\n")
    match = re.search(rb"RSI_ARCHIVE_BEGIN\r?\n(.*?)RSI_ARCHIVE_END", transcript[offset:], re.S)
    archive = base64.b64decode(re.sub(rb"\s", b"", match[1]), validate=True)
    (args.output / "evidence.tar.gz").write_bytes(archive)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        verification = json.load(tar.extractfile("verification.json"))
    assert verification["passed"], verification
    result["interaction"] = verification
    if args.platform == "starry":
        shell("rm -f " + shlex.quote(access_file) + "; printf 'RSI_ACCESS_%s\\n' REMOVED",rb"RSI_ACCESS_REMOVED\r?\n")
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
    result["error"] = str(error).replace(credential["apiKey"],"[REDACTED]")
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
    redacted = bytes(transcript).replace(credential["apiKey"].encode(),b"[REDACTED]")
    (args.output / "terminal.log").write_bytes(redacted)
    os.close(master)

    (args.output / "result.json").write_text(json.dumps(result, indent=2)+"\n")
    print(json.dumps(result, indent=2), flush=True)
raise SystemExit(0 if result["passed"] else 1)
