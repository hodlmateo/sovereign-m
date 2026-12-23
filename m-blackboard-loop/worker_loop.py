#!/usr/bin/env python3
"""Autonomous worker loop for the local M Blackboard.

Roles: Planner (Grok brief, or local M via Ollama) -> Builder (local Ollama
qwen model over HTTP) -> Tester (runs acceptance tests in /tmp sandbox) ->
Checker (independent re-run + structured PASS/FAIL packet).

Stdlib only. --mock runs the same loop with deterministic local stand-ins,
so it can be tested without Ollama. Nothing here calls an external API,
restarts services, or sends mail/posts. All writes go through the
blackboard.safe_* guards (/tmp or the staging folder only).
"""
import argparse
import difflib
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

import blackboard as bb
import idle_toggle

OLLAMA_URL = os.environ.get("M_OLLAMA_URL", "http://127.0.0.1:11434/api/generate")
DEFAULT_MODEL = os.environ.get("M_OLLAMA_MODEL", "qwen4")
TEST_TIMEOUT = int(os.environ.get("M_BOARD_TEST_TIMEOUT", "60"))
SOLUTION_FILE = "solution.py"
TEST_FILE = "_acceptance_test.py"
OUTPUT_DIR = Path(os.environ.get("M_BOARD_OUTPUT") or bb.DEFAULT_OUTPUT_DIR)
TMP_ROOT = Path("/tmp").resolve()
FENCE = "```"

# Static pre-run screen: refuse generated code that tries to touch services,
# /srv, mail or destructive shell commands. Defense in depth only.
FORBIDDEN_PATTERNS = [
    r"\bsystemctl\b", r"/srv\b", r"\bsmtplib\b", r"\bsendmail\b",
    r"\bos\.system\b", r"\brm\s+-rf\b", r"\bsudo\b",
]

MOCK_DEFAULT_TESTS = '''import unittest
from solution import solve


class AcceptanceTest(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(solve(2, 3), 5)

    def test_negative(self):
        self.assertEqual(solve(-4, 1), -3)


if __name__ == "__main__":
    unittest.main()
'''
MOCK_GOOD = "def solve(a, b):\n    return a + b\n"
MOCK_BAD = "def solve(a, b):\n    return a - b  # wrong on purpose (mock failure)\n"


class OllamaError(RuntimeError):
    pass


class SandboxUnavailable(RuntimeError):
    """Raised when no real OS sandbox (bubblewrap) is available; fail closed."""


# ---------------------------------------------------------------- LLM client
def ollama_generate(prompt, model=None, timeout=600):
    """Call the LOCAL Ollama HTTP API (stdlib urllib). Never an external host."""
    url = OLLAMA_URL
    if not re.match(r"^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?/", url):
        raise OllamaError("refusing non-local Ollama URL: %s" % url)
    payload = json.dumps({"model": model or DEFAULT_MODEL, "prompt": prompt, "stream": False}).encode()
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    # Never honour http_proxy/https_proxy/ALL_PROXY for local Ollama calls:
    # an empty ProxyHandler disables proxy use entirely.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise OllamaError("local Ollama call failed (%s): %s" % (url, e))
    return data.get("response", "")


def extract_json(text):
    text = text.strip()
    m = re.search(FENCE + r"(?:json)?\s*(\{.*?\})\s*" + FENCE, text, re.S)
    if m:
        text = m.group(1)
    else:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            text = text[start:end + 1]
    return json.loads(text)


def extract_code(text):
    blocks = re.findall(FENCE + r"(?:python|py)?\s*\n(.*?)" + FENCE, text, re.S)
    return (blocks[0] if blocks else text).strip() + "\n"


# ---------------------------------------------------------------- helpers
def check_sandbox(task):
    sandbox = bb.safe_path(task["sandbox_dir"])
    if not bb._within(sandbox, TMP_ROOT):
        raise bb.SafetyError("sandbox %s is not under /tmp" % sandbox)
    return bb.safe_mkdir(sandbox)


def snapshot(sandbox):
    out = {}
    for p in sorted(sandbox.rglob("*")):
        if p.is_file() and not p.is_symlink():
            try:
                out[str(p.relative_to(sandbox))] = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                out[str(p.relative_to(sandbox))] = "<binary>"
    return out


def make_diff(before, after):
    chunks = []
    for name in sorted(set(before) | set(after)):
        a = before.get(name, "").splitlines(keepends=True)
        b = after.get(name, "").splitlines(keepends=True)
        if a != b:
            chunks.extend(difflib.unified_diff(a, b, "a/" + name, "b/" + name))
    d = "".join(chunks)
    return d[:20000] if d else "(no file changes)"


def screen_code(text):
    for pat in FORBIDDEN_PATTERNS:
        if re.search(pat, text or ""):
            return "static screen refused pattern %r" % pat
    return None


# ---------------------------------------------------------------- OS sandbox
BWRAP = shutil.which("bwrap") or ("/usr/bin/bwrap" if Path("/usr/bin/bwrap").exists() else None)
_BWRAP_PROBE = {}


def bwrap_command(sandbox):
    """bubblewrap argv prefix that confines code to <sandbox>.

    - whole filesystem read-only (--ro-bind / /)
    - /tmp replaced by an empty tmpfs, then remounted read-only, so writes to
      /tmp/escape-test.txt etc. fail with EROFS
    - only <sandbox> is bind-mounted writable (bound before the remount)
    - all namespaces unshared, including the network (--unshare-all), so
      outbound sockets have no route; dies with the parent; new session
    - environment cleared, only a minimal safe set passed in
    """
    sb = str(sandbox)
    return [
        BWRAP,
        "--ro-bind", "/", "/",
        "--tmpfs", "/tmp",
        "--bind", sb, sb,
        "--remount-ro", "/tmp",
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--setenv", "HOME", sb,
        "--setenv", "TMPDIR", sb + "/.tmp",
        "--setenv", "PATH", "/usr/bin:/bin",
        "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
        "--setenv", "PYTHONPATH", sb,
        "--setenv", "LANG", "C.UTF-8",
        "--chdir", sb,
        "--",
    ]


def os_sandbox_available():
    """Probe bubblewrap once. Returns (ok, detail). Fails closed."""
    if not BWRAP or not Path(BWRAP).exists():
        return False, "bubblewrap (bwrap) not found"
    if BWRAP in _BWRAP_PROBE:
        return _BWRAP_PROBE[BWRAP]
    probe_dir = Path("/tmp/m-blackboard-sandbox/.probe")
    try:
        bb.safe_mkdir(probe_dir)
        proc = subprocess.run(bwrap_command(probe_dir) + ["/usr/bin/python3", "-B", "-c", "import unittest"],
                              capture_output=True, text=True, timeout=20,
                              env={"PATH": "/usr/bin:/bin"})
        res = (proc.returncode == 0, (proc.stderr or proc.stdout or "").strip()[-500:] or "ok")
    except (OSError, subprocess.TimeoutExpired, bb.SafetyError) as e:
        res = (False, "bwrap probe failed: %s" % e)
    _BWRAP_PROBE[BWRAP] = res
    return res


def run_confined(sandbox, argv, timeout=None):
    """Run argv inside the OS sandbox. Raises SandboxUnavailable if impossible."""
    ok, detail = os_sandbox_available()
    if not ok:
        raise SandboxUnavailable("OS sandbox unavailable (%s); refusing to run untrusted code" % detail)
    return subprocess.run(bwrap_command(sandbox) + list(argv), capture_output=True, text=True,
                          timeout=timeout or TEST_TIMEOUT, env={"PATH": "/usr/bin:/bin"})


def run_acceptance_tests(task):
    """Run the acceptance tests inside the task's /tmp sandbox, OS-confined.

    Both _acceptance_test.py and solution.py go through the static screen first.
    Raises SandboxUnavailable (caller marks the task BLOCKED) if bwrap is missing.
    """
    sandbox = check_sandbox(task)
    test_path = bb.safe_relative(sandbox, TEST_FILE)
    bb.safe_write(test_path, task["acceptance_tests"])
    bb.safe_mkdir(sandbox / ".tmp")
    for name in (TEST_FILE, SOLUTION_FILE):
        fp = sandbox / name
        if fp.exists():
            bad = screen_code(fp.read_text(encoding="utf-8", errors="replace"))
            if bad:
                return False, "static screen refused %s: %s" % (name, bad)
    try:
        proc = run_confined(sandbox, ["/usr/bin/python3", "-B", str(test_path)])
        out = (proc.stdout or "") + (proc.stderr or "")
        return proc.returncode == 0, out[-20000:]
    except subprocess.TimeoutExpired:
        return False, "TIMEOUT after %ss" % TEST_TIMEOUT


def summarize_failure(output):
    lines = [l for l in (output or "").strip().splitlines() if l.strip()]
    for l in lines:
        if l.startswith(("FAIL:", "ERROR:", "AssertionError", "TIMEOUT")) or "Error" in l:
            return l.strip()[:200]
    return (lines[-1] if lines else "tests failed")[:200]


# ---------------------------------------------------------------- roles
def planner(conn, task, mock, model):
    tid = task["id"]
    if task["acceptance_tests"].strip():
        bad = screen_code(task["acceptance_tests"])
        if bad:
            bb.update_task(conn, tid, blocker=bad)
            bb.set_status(conn, tid, "BLOCKED", "planner", "acceptance tests refused by static screen: %s" % bad)
            return
        src = "Grok Bot brief" if task["planner_source"] == "grok" else "supplied M plan"
        bb.post_message(conn, tid, "planner", "update", goal=task["goal"],
                        body="Using the %s and its acceptance tests as written." % src)
    else:
        if mock:
            tests = MOCK_DEFAULT_TESTS
            note = "Mock M planner wrote default acceptance tests."
        else:
            prompt = ("You are M, a local planner. Write Python unittest acceptance tests for this task.\n"
                      "The code under test is a module named solution.py.\n"
                      "Task: %s\nGoal: %s\n"
                      "Reply with ONLY JSON: {\"goal\": \"...\", \"acceptance_tests\": \"<python code>\"}"
                      % (task["title"], task["goal"]))
            plan = extract_json(ollama_generate(prompt, model))
            tests = plan.get("acceptance_tests", "")
            if "unittest" not in tests:
                raise OllamaError("planner returned no unittest acceptance tests")
            bad = screen_code(tests)
            if bad:
                raise OllamaError("planner acceptance tests refused by static screen: %s" % bad)
            note = "Local M planner (Ollama %s) wrote acceptance tests." % (model or DEFAULT_MODEL)
            if plan.get("goal"):
                bb.update_task(conn, tid, goal=plan["goal"])
        bb.update_task(conn, tid, acceptance_tests=tests)
        bb.post_message(conn, tid, "planner-m", "update", goal=task["goal"], test_output=tests, body=note)
    bb.post_message(conn, tid, "planner", "chitchat",
                    body="Plan is on the board for #%d. Builder, your sandbox is %s. Keep it small and testable."
                         % (tid, task["sandbox_dir"]))
    worker = "builder-g%d" % task["worker_gen"]
    bb.update_task(conn, tid, assigned_worker=worker)
    bb.set_status(conn, tid, "CLAIMED", "planner", "claimed by %s" % worker)


def builder(conn, task, mock, model):
    """Returns (ok, reason)."""
    tid = task["id"]
    sandbox = check_sandbox(task)
    gen = task["worker_gen"]
    author = "builder-g%d" % gen
    rnd = task["round_num"] + 1
    bb.update_task(conn, tid, round_num=rnd, assigned_worker=author)
    before = snapshot(sandbox)
    target = bb.safe_relative(sandbox, SOLUTION_FILE)

    if mock:
        beh = task["mock_behavior"]
        if beh == "always_fail" or (beh == "fail_until_reset" and gen == 1):
            code = MOCK_BAD
        else:
            code = MOCK_GOOD
    else:
        prev = target.read_text(encoding="utf-8") if target.exists() else ""
        prompt = (
            "You are %s, a careful Python builder working only inside a sandbox.\n"
            "Task: %s\nGoal: %s\n\nAcceptance tests (they import solution.py):\n%s\n\n"
            "Previous attempt:\n%s\n\nLast test output:\n%s\n\n%s\n\n"
            "Reply with ONLY the full contents of solution.py in one python code block."
            % (author, task["title"], task["goal"], task["acceptance_tests"], prev or "(none)",
               task.get("last_test_output") or "(none)", task.get("carry_forward") or ""))
        code = extract_code(ollama_generate(prompt, model))
    bad = screen_code(code)
    if bad:
        bb.post_message(conn, tid, author, "update", blocker=bad,
                        body="Round %d: refused builder output (%s)." % (rnd, bad))
        return False, bad
    bb.safe_write(target, code)
    diff = make_diff(before, snapshot(sandbox))
    bb.update_task(conn, tid, last_diff=diff)
    bb.post_message(conn, tid, author, "update", goal=task["goal"], diff=diff,
                    body="Round %d/%d (gen %d): wrote %s." % (rnd, task["max_rounds"], gen, SOLUTION_FILE))
    if rnd == 1 or rnd % 3 == 0:
        bb.post_message(conn, tid, author, "chitchat",
                        body="Round %d done. Tester, it's all yours." % rnd)
    return True, None


def tester(conn, task):
    tid = task["id"]
    task = bb.get_task(conn, tid)
    ok, out = run_acceptance_tests(task)
    bb.update_task(conn, tid, last_test_output=out)
    bb.post_message(conn, tid, "tester", "test", test_output=out,
                    body="Round %d tests %s in %s" % (task["round_num"], "PASSED" if ok else "FAILED", task["sandbox_dir"]),
                    blocker=None if ok else summarize_failure(out))
    if ok:
        bb.update_task(conn, tid, fail_count=0)  # failures are counted consecutively
        bb.set_status(conn, tid, "TESTED", "tester", "acceptance tests passed")
        bb.post_message(conn, tid, "tester", "chitchat",
                        body="Green across the board. Checker, your turn for an independent look.")
    else:
        bb.post_message(conn, tid, "tester", "chitchat",
                        body="Not yet: %s. Builder, have another go." % summarize_failure(out))
    return ok, out


def checker(conn, task, output_dir=None):
    """Independent verification: re-runs the tests from scratch and screens files."""
    tid = task["id"]
    bb.set_status(conn, tid, "CHECKER", "checker", "independent verification started")
    task = bb.get_task(conn, tid)
    ok, out = run_acceptance_tests(task)
    sandbox = check_sandbox(task)
    findings = []
    for name, text in snapshot(sandbox).items():
        if name.endswith(".py"):
            bad = screen_code(text)
            if bad:
                findings.append("%s: %s" % (name, bad))
    if not (sandbox / SOLUTION_FILE).exists():
        findings.append("%s missing" % SOLUTION_FILE)
    verdict = "PASS" if ok and not findings else "FAIL"
    packet = {
        "task_id": tid, "title": task["title"], "verdict": verdict,
        "round": task["round_num"], "worker_gen": task["worker_gen"],
        "sandbox": str(sandbox), "findings": findings,
        "test_output_tail": out[-3000:], "checked_at": bb.now_iso(),
    }
    if verdict == "PASS":
        if task["auto_approve"]:
            dest = bb.safe_path(Path(output_dir or OUTPUT_DIR) / str(tid))
            try:
                bb.safe_copytree(sandbox, dest)
            except bb.SafetyError as e:
                # e.g. a symlink escape or hard link planted in the sandbox: never promote
                reason = "checker FAIL: promotion refused by safety guard: %s" % e
                packet["verdict"] = "FAIL"
                packet["findings"] = findings + [reason]
                bb.update_task(conn, tid, checker_verdict="FAIL", checker_packet=json.dumps(packet, indent=2),
                               blocker=reason)
                bb.post_message(conn, tid, "checker", "checker", test_output=out, blocker=reason,
                                body="CHECKER FAIL\n" + json.dumps(packet, indent=2))
                bb.set_status(conn, tid, "BLOCKED", "checker", reason)
                return False, reason
            packet["promoted_to"] = str(dest)
        bb.update_task(conn, tid, checker_verdict=verdict, checker_packet=json.dumps(packet, indent=2), blocker=None)
        bb.post_message(conn, tid, "checker", "checker", test_output=out,
                        body="CHECKER PASS\n" + json.dumps(packet, indent=2))
        if task["auto_approve"]:
            bb.set_status(conn, tid, "DONE", "checker", "auto-approved; promoted to %s" % packet["promoted_to"])
            bb.post_message(conn, tid, "checker", "chitchat",
                            body="Nice work team. #%d is DONE and staged in %s. Nothing live was touched."
                                 % (tid, packet["promoted_to"]))
        else:
            bb.set_status(conn, tid, "AWAITING_APPROVAL", "checker", "auto_approve=0; waiting for the owner")
        return True, None
    reason = "checker FAIL: " + ("; ".join(findings) if findings else summarize_failure(out))
    bb.update_task(conn, tid, checker_verdict=verdict, checker_packet=json.dumps(packet, indent=2))
    bb.post_message(conn, tid, "checker", "checker", test_output=out, blocker=reason,
                    body="CHECKER FAIL\n" + json.dumps(packet, indent=2))
    bb.set_status(conn, tid, "CLAIMED", "checker", "back to builder")
    return False, reason


# ---------------------------------------------------------------- idle mode
# Chitchat / poems / text art while the board has no open tasks. Off unless
# --idle-mode on. It only inserts feed rows: no files, no code, no tools.
OPEN_STATUSES = ("TODO", "CLAIMED", "TESTED", "CHECKER")
IDLE_PERSONAS = ("planner", "builder-g1", "tester", "checker")
IDLE_TYPES = ("chitchat", "poem", "art")
IDLE_BREAK_NOTE = "board idle: agents taking a break"
IDLE_BACK_NOTE = "back to work on #"
ART_MARK = "[art]"
IDLE_NUM_PREDICT = 400
IDLE_TEMPERATURE = 0.9
IDLE_MAX_GAP = 900.0
IDLE_MAX_SKIPS = 3
IDLE_TASK3_WINDOW = 6  # at most 1 idle post in this many may mention task #3
ART_MAX_LINES, ART_MAX_COLS, ART_MAX_CHARS = 16, 40, 700
CHAT_MAX_CHARS, POEM_MAX_CHARS, POEM_MAX_LINES = 280, 400, 6

_TASK3_RE = re.compile(r"\bm[\s\-]?city\b|#3\b|\btask\s*#?\s*3\b", re.I)
_SCREEN_RES = [re.compile(p, f) for p, f in (
    (r"[a-z][a-z0-9+.\-]*://|\bwww\.", re.I),
    (r"\b[a-z0-9\-]+\.(com|net|org|io|ai|dev|app|gg|co|me|ly)\b", re.I),
    (r"\b(sk|xai|ghp|gho|hf|pk|rk)[-_][A-Za-z0-9_\-]{12,}|\bAKIA[0-9A-Z]{12,}|\bgithub_pat_\w{20,}", 0),
    (r"-----BEGIN ", 0),
    (r"\b(api[_\- ]?key|secret|token|password|passwd)\s*[:=]\s*\S{6,}", re.I),
    (r"(?=[A-Za-z0-9+/_\-]*[A-Za-z])(?=[A-Za-z0-9+/_\-]*\d)[A-Za-z0-9+/_\-]{32,}", 0),
    (r"</?(script|img|a|div|span|iframe|style|svg|html|body|p|br|b|i)\b[^>]*>", re.I),
    (u"[\u202a-\u202e\u2066-\u2069]", 0),
)]



IDLE_THEME_FILE = "idle_theme.txt"
IDLE_THEME_DATES_FILE = "idle_theme_dates.txt"
IDLE_THEME_MAX = 240


def _read_theme_file(path):
    try:
        if path.is_symlink() or not path.is_file():
            return None
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _theme_from_dates(raw, today):
    """Lines: YYYY-MM-DD YYYY-MM-DD theme text. First range that contains today wins.
    Returns None when the schedule file has no usable range for today, so the caller
    can tell 'no match' from 'matched an empty theme'. A bad line is skipped."""
    from datetime import date
    matched = False
    chosen = ""
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 2)
        if len(parts) < 2:
            continue
        try:
            start = date.fromisoformat(parts[0])
            end = date.fromisoformat(parts[1])
        except ValueError:
            continue
        if start <= today <= end:
            theme = " ".join(parts[2].split()) if len(parts) == 3 else ""
            return theme[:IDLE_THEME_MAX]
    return None


def read_idle_theme(folder=None, today=None):
    """Date schedule in idle_theme_dates.txt wins when today is inside a range.
    If the schedule file exists but today is outside every range, there is no theme.
    If the schedule file is missing, fall back to idle_theme.txt.
    Missing or empty means no theme."""
    from datetime import date
    base = Path(folder) if folder else Path(__file__).resolve().parent
    if today is None:
        today = date.today()
    schedule = _read_theme_file(base / IDLE_THEME_DATES_FILE)
    if schedule is not None:
        picked = _theme_from_dates(schedule, today)
        return "" if picked is None else picked
    raw = _read_theme_file(base / IDLE_THEME_FILE)
    if raw is None:
        return ""
    theme = " ".join(raw.split())
    return theme[:IDLE_THEME_MAX]


def board_is_idle(conn):
    """True when no task is TODO / CLAIMED / TESTED / CHECKER (read-only)."""
    q = "SELECT COUNT(*) FROM tasks WHERE status IN (%s)" % ",".join("?" * len(OPEN_STATUSES))
    return conn.execute(q, OPEN_STATUSES).fetchone()[0] == 0


def switch_on(conn):
    """The runtime switch (watch page or idle_toggle.py), re-read on every call."""
    return idle_toggle.read_state(conn.execute("PRAGMA database_list").fetchone()[2])["enabled"]


class IdleAborted(Exception):
    """A task arrived, or the switch went off, during an idle model call."""


class _HTTPStatus(OllamaError):
    def __init__(self, status):
        OllamaError.__init__(self, "idle call got HTTP %s" % status)
        self.status = status


def _idle_stream(payload, timeout, should_abort, poll=1.0):
    """POST to the local Ollama and read the stream in a helper thread.

    The calling thread checks should_abort() about once per poll seconds, so a
    new task interrupts the call even before the first token arrives. Shutting
    the socket down makes Ollama stop generating. http.client never uses proxies.
    """
    url = OLLAMA_URL
    if not re.match(r"^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?/", url):
        raise OllamaError("refusing non-local Ollama URL: %s" % url)
    parts = urllib.parse.urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout)
    result = {"text": [], "final": None, "error": None}
    finished = threading.Event()
    deadline = time.monotonic() + timeout
    try:
        conn.request("POST", parts.path, body=json.dumps(payload).encode(),
                     headers={"Content-Type": "application/json", "Connection": "close"})
        sock = conn.sock
    except (OSError, http.client.HTTPException) as e:
        conn.close()
        raise OllamaError("local Ollama idle call failed (%s): %s" % (url, e))

    def read():
        try:
            resp = conn.getresponse()
            if resp.status != 200:
                result["error"] = _HTTPStatus(resp.status)
                return
            while True:
                line = resp.readline()
                if not line:
                    return
                if not line.strip():
                    continue
                chunk = json.loads(line.decode("utf-8"))
                if chunk.get("error"):
                    result["error"] = OllamaError("idle call error: %s" % str(chunk["error"])[:200])
                    return
                result["text"].append(chunk.get("response") or "")
                if chunk.get("done"):
                    result["final"] = chunk
                    return
        except Exception as e:  # handed to the caller, never lost in the thread
            result["error"] = OllamaError("idle stream failed: %s" % e)
        finally:
            finished.set()

    def shut():
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    last_check = time.monotonic()
    try:
        while not finished.wait(min(0.1, poll)):
            now = time.monotonic()
            if now >= deadline:
                raise OllamaError("idle call timed out after %ss" % timeout)
            if now - last_check >= poll:
                last_check = now
                if should_abort():
                    raise IdleAborted()
    finally:
        if not finished.is_set():
            shut()
        reader.join(timeout=2)
        conn.close()
    if result["error"]:
        raise result["error"]
    if result["final"] is None:
        raise OllamaError("idle stream ended before done")
    return "".join(result["text"]), result["final"]


def ollama_idle_generate(prompt, model=None, timeout=60, should_abort=lambda: False, poll=1.0):
    """Idle-only model call: streamed, thinking off, num_predict capped.

    Never sends num_ctx or keep_alive. Returns (text, final_chunk).
    """
    payload = {"model": model or DEFAULT_MODEL, "prompt": prompt, "stream": True, "think": False,
               "options": {"num_predict": IDLE_NUM_PREDICT, "temperature": IDLE_TEMPERATURE}}
    started = time.monotonic()
    try:
        return _idle_stream(payload, timeout, should_abort, poll)
    except _HTTPStatus as e:
        if e.status != 400:
            raise
        print("idle: Ollama rejected think=false (HTTP 400), retrying once without it", flush=True)
        del payload["think"]
        left = max(1.0, timeout - (time.monotonic() - started))
        return _idle_stream(payload, left, should_abort, poll)


def _trim_words(text, limit):
    if len(text) <= limit:
        return text
    cut = text[:limit + 1]
    at = max(cut.rfind(" "), cut.rfind("\n"))
    return (cut[:at] if at > 0 else text[:limit]).rstrip()


def _last_full_sentence(text):
    ends = list(re.finditer(u"[.!?\u2026][\"')\\]\u201d\u2019]*(?=\\s|$)", text))
    return text[:ends[-1].end()] if ends else ""


def clean_idle_reply(raw, ctype, cut=False):
    """Return the post body ([art] marker included for art) or None to drop it."""
    text = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"(?is)<think>.*?</think>", "", text)
    text = re.sub(r"(?is)<think>.*\Z", "", text)
    text = re.sub(r"(?is)\A.*</think>", "", text)
    text = text.replace("\t", "  ")
    lines = text.split("\n")

    def trim_blank():
        while lines and not lines[0].strip():
            lines.pop(0)
        while lines and not lines[-1].strip():
            lines.pop()

    trim_blank()
    if lines and lines[0].lstrip().startswith(FENCE):
        lines.pop(0)
        if lines and lines[-1].strip() == FENCE:
            lines.pop()
    trim_blank()
    label = r"(?i)\A\s*\**(planner|builder(-g\d+)?|tester|checker)\**\s*:\**"
    if lines and re.match(label, lines[0]):
        lines[0] = re.sub(label, "", lines[0]).lstrip()
    trim_blank()
    if lines and lines[0].strip().lower() == ART_MARK:
        lines.pop(0)
    elif lines and lines[0].lstrip().lower().startswith(ART_MARK):
        lines[0] = lines[0].lstrip()[len(ART_MARK):].lstrip()
    trim_blank()

    if ctype == "art":
        if cut:
            return None  # a cut drawing looks broken
        kept, size = [], 0
        for line in [l[:ART_MAX_COLS] for l in lines][:ART_MAX_LINES]:
            if size + len(line) + 1 > ART_MAX_CHARS + 1:
                break
            kept.append(line)
            size += len(line) + 1
        body = "\n".join(kept)
    else:
        body = "\n".join(l.strip() for l in lines).strip()
        if cut:
            if ctype == "poem" and "\n" in body:
                head, last = body.rsplit("\n", 1)
                body = body if _last_full_sentence(last) == last else head.rstrip()
            else:
                body = _last_full_sentence(body)
        if ctype == "poem":
            body = "\n".join(body.split("\n")[:POEM_MAX_LINES]).rstrip()
            body = _trim_words(body, POEM_MAX_CHARS)
        else:
            body = _trim_words(body, CHAT_MAX_CHARS)

    if len(body.strip()) < 3:
        return None
    if any(unicodedata.category(c) == "Cc" and c != "\n" for c in body):
        return None
    if any(r.search(body) for r in _SCREEN_RES):
        return None
    return ART_MARK + "\n" + body if ctype == "art" else body


def _norm(body):
    return " ".join((body or "").split()).casefold()


class IdleMode:
    def __init__(self, model=None, gap=120.0, poll=5.0, start_delay=30.0, timeout=60.0,
                 max_per_hour=20, max_per_day=120, task3=True, quiet="",
                 clock=time.time, abort_poll=1.0):
        self.model, self.gap, self.poll = model, float(gap), float(poll)
        self.start_delay, self.timeout = float(start_delay), float(timeout)
        self.max_per_hour, self.max_per_day = int(max_per_hour), int(max_per_day)
        self.task3, self.clock, self.abort_poll = task3, clock, abort_poll
        self.quiet = self._parse_quiet(quiet)
        self.idle_since = None
        self.next_call = 0.0
        self.delay = self.gap
        self.skips = self.rejected = 0
        self.post_times = None  # loaded from the feed, so caps survive restarts

    @staticmethod
    def _parse_quiet(value):
        if not value:
            return None
        m = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)-([01]?\d|2[0-3]):([0-5]\d)$", value)
        if not m:
            raise ValueError("--idle-quiet must look like 00:00-07:00")
        a, b, c, d = (int(x) for x in m.groups())
        return a * 60 + b, c * 60 + d

    def in_quiet_hours(self):
        if not self.quiet:
            return False
        t = time.localtime(self.clock())  # rig local time (America/New_York)
        now, (start, end) = t.tm_hour * 60 + t.tm_min, self.quiet
        return start <= now < end if start <= end else (now >= start or now < end)

    def reset(self):
        self.idle_since = None

    def _where(self):
        return ("kind='chitchat' AND task_id IS NULL AND author IN (%s)"
                % ",".join("?" * len(IDLE_PERSONAS)))

    def _recent(self, conn, limit):
        rows = conn.execute("SELECT author, body FROM messages WHERE %s ORDER BY id DESC LIMIT ?"
                            % self._where(), IDLE_PERSONAS + (limit,)).fetchall()
        return [(r[0], r[1] or "") for r in rows]  # newest first

    def _count(self, conn):
        return conn.execute("SELECT COUNT(*) FROM messages WHERE %s" % self._where(),
                            IDLE_PERSONAS).fetchone()[0]

    def _load_post_times(self, conn):
        if self.post_times is not None:
            return
        times = []
        rows = conn.execute("SELECT created_at FROM messages WHERE %s ORDER BY id DESC LIMIT ?"
                            % self._where(), IDLE_PERSONAS + (max(self.max_per_day, 1),)).fetchall()
        for r in rows:
            try:
                times.append(datetime.fromisoformat(r[0]).timestamp())
            except (TypeError, ValueError):
                pass
        self.post_times = sorted(times)
        if self.post_times:  # stored to the second, so allow one extra
            self.next_call = max(self.next_call, self.post_times[-1] + self.gap + 1)

    def capped(self, now):
        self.post_times = [t for t in self.post_times if now - t < 86400]
        hour = sum(1 for t in self.post_times if now - t < 3600)
        return hour >= self.max_per_hour or len(self.post_times) >= self.max_per_day

    def on_break(self, conn):
        row = conn.execute(
            "SELECT body FROM messages WHERE kind='system' AND author='board' AND task_id IS NULL "
            "AND (body=? OR body LIKE ?) ORDER BY id DESC LIMIT 1",
            (IDLE_BREAK_NOTE, IDLE_BACK_NOTE + "%")).fetchone()
        return bool(row) and row[0] == IDLE_BREAK_NOTE

    def before_task(self, conn):
        """Post 'back to work on #N' once when a task ends an idle stretch."""
        try:
            task = pick_task(conn)
            if task:
                self.reset()
                if self.on_break(conn):
                    bb.post_message(conn, None, "board", "system", body=IDLE_BACK_NOTE + str(task["id"]))
        except Exception as e:  # idle extras must never stop real work
            conn.rollback()
            print("idle: could not post back-to-work note: %s" % e, flush=True)

    def _task3_wish(self, conn):
        t = bb.get_task(conn, 3)
        if t and t["status"] == "BLOCKED" and _TASK3_RE.search("%s %s" % (t["title"], t["goal"])):
            return (t["goal"] or t["title"])[:120]
        return None

    def build_prompt(self, persona, ctype, recent, wish):
        rules = {
            "chitchat": "a bit of chitchat: 1 to 3 sentences, at most 280 characters",
            "poem": "a short poem: 2 to 6 lines, at most 400 characters",
            "art": "a small piece of text art: at most 16 lines and 40 characters per line, "
                   "plain ASCII or box-drawing characters, no tabs",
        }
        lines = [
            "You are %s, one of four agents (planner, builder, tester, checker) on the owner's "
            "local M Blackboard. The board has no open tasks, so the team is taking a break." % persona,
            "Write %s. Stay in character, friendly, plain English." % rules[ctype],
            "Do not claim to have done, started or finished any task. "
            "Do not give instructions, links or code. Reply with only the %s." % ctype,
        ]
        theme = read_idle_theme()
        if theme:
            lines.append("Theme for this break: %s" % theme)
        if wish:
            lines.append("You may lightly daydream about this wish, clearly as something for one day, "
                         "not as work done or being tried: \"%s\"" % wish)
        else:
            lines.append("Do not mention M City or any task number.")
        if recent:
            lines.append("Recent break-room posts, oldest first:")
            for author, body in reversed(recent):
                said = "(drew some text art)" if body.startswith(ART_MARK) else " ".join(body.split())[:200]
                lines.append("- %s: %s" % (author, said))
        return "\n".join(lines)

    def _publish(self, conn, author, body):
        """Re-check board and switch and insert inside one write lock, so no post
        can land after a task has been queued or idle mode turned off."""
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        try:
            if not board_is_idle(conn) or not switch_on(conn):
                conn.rollback()
                return False
            sql = "INSERT INTO messages (task_id, author, kind, body, created_at) VALUES (NULL,?,?,?,?)"
            if not self.on_break(conn):
                conn.execute(sql, ("board", "system", IDLE_BREAK_NOTE, bb.now_iso()))
            conn.execute(sql, (author, "chitchat", body, bb.now_iso()))
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            raise

    def _failed(self, why):
        self.delay = min(max(self.delay, 1.0) * 2, max(IDLE_MAX_GAP, self.gap))
        self.next_call = self.clock() + self.delay
        print("idle: %s; next try in %ds" % (why, self.delay), flush=True)
        return "failed"

    def _rejected(self, why):
        self.rejected += 1
        if self.rejected >= IDLE_MAX_SKIPS:  # do not stay stuck on one turn
            self.rejected, self.skips = 0, self.skips + 1
        self.delay = self.gap
        self.next_call = self.clock() + self.gap
        print("idle: dropped a reply (%s)" % why, flush=True)
        return "rejected"

    def _stopped(self, conn):
        """Why an idle turn was dropped: switch off, or a task arrived."""
        try:
            if board_is_idle(conn) and not switch_on(conn):
                return "off"
        except Exception as e:
            print("idle: could not read state: %s" % e, flush=True)
        self.reset()
        return "preempted"

    def tick(self, conn):
        """At most one idle post. Never raises. Returns a short status word."""
        try:
            return self._tick(conn)
        except IdleAborted:
            return self._stopped(conn)
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            return self._failed("idle turn failed: %s" % e)

    def _tick(self, conn):
        if not board_is_idle(conn):
            self.reset()
            return "busy"
        now = self.clock()
        if self.idle_since is None:
            self.idle_since = now
        if not switch_on(conn):
            return "off"
        self._load_post_times(conn)
        if now - self.idle_since < self.start_delay:
            return "starting"
        if self.in_quiet_hours():
            return "quiet"
        if now < self.next_call:
            return "waiting"
        if self.capped(now):
            return "capped"
        count = self._count(conn)
        turn = count + self.skips
        persona = IDLE_PERSONAS[turn % len(IDLE_PERSONAS)]
        ctype = IDLE_TYPES[turn % len(IDLE_TYPES)]
        recent = self._recent(conn, 6)
        mentioned = any(_TASK3_RE.search(b) for _, b in recent[:IDLE_TASK3_WINDOW - 1])
        wish = None
        if self.task3 and not mentioned and turn % IDLE_TASK3_WINDOW == IDLE_TASK3_WINDOW - 1:
            wish = self._task3_wish(conn)
        context = [(a, b) for a, b in recent[:4] if wish or not _TASK3_RE.search(b)]
        prompt = self.build_prompt(persona, ctype, context, wish)
        text, final = ollama_idle_generate(
            prompt, self.model, self.timeout,
            should_abort=lambda: not board_is_idle(conn) or not switch_on(conn), poll=self.abort_poll)
        if not board_is_idle(conn) or not switch_on(conn):
            return self._stopped(conn)
        if not re.sub(r"(?is)<think>.*?(</think>|\Z)", "", text).strip():
            return self._failed("empty reply")
        body = clean_idle_reply(text, ctype, cut=final.get("done_reason") == "length")
        if body is None:
            return self._rejected("empty, cut or screened after cleaning")
        if _norm(body) in [_norm(b) for _, b in recent]:
            return self._rejected("duplicate")
        if _TASK3_RE.search(body) and (mentioned or not wish):
            return self._rejected("task #3 mentioned too often")
        if not self._publish(conn, persona, body):
            return self._stopped(conn)
        done = self.clock()
        self.post_times.append(done)
        self.rejected, self.delay = 0, self.gap
        self.next_call = done + self.gap
        print("idle: posted %s from %s (done_reason=%s eval_count=%s)"
              % (ctype, persona, final.get("done_reason"), final.get("eval_count")), flush=True)
        return "posted"


# ---------------------------------------------------------------- orchestration
def pick_task(conn, task_id=None):
    if task_id:
        t = bb.get_task(conn, task_id)
        return t if t and t["status"] in ("TODO", "CLAIMED", "TESTED") else None
    for status in ("CLAIMED", "TESTED", "TODO"):
        rows = bb.list_tasks(conn, status)
        if rows:
            return rows[0]
    return None


def run_task(conn, task_id=None, mock=False, model=None, output_dir=None):
    """Drive one task until DONE / BLOCKED / AWAITING_APPROVAL. Returns final task or None."""
    task = pick_task(conn, task_id)
    if not task:
        return None
    tid = task["id"]
    history = []
    ok_sb, detail = os_sandbox_available()
    if not ok_sb:
        bb.update_task(conn, tid, blocker="OS sandbox unavailable: %s" % detail)
        bb.set_status(conn, tid, "BLOCKED", "board",
                      "OS sandbox (bubblewrap) unavailable: %s; refusing to run untrusted code" % detail)
        return bb.get_task(conn, tid)

    if task["status"] == "TODO":
        try:
            planner(conn, task, mock, model)
        except (OllamaError, ValueError, json.JSONDecodeError) as e:
            bb.update_task(conn, tid, blocker=str(e))
            bb.set_status(conn, tid, "BLOCKED", "planner", "planner failed: %s" % e)
            return bb.get_task(conn, tid)

    while True:
        task = bb.get_task(conn, tid)
        status = task["status"]
        if status in ("DONE", "BLOCKED", "AWAITING_APPROVAL"):
            return task
        if status == "CLAIMED":
            if task["round_num"] >= task["max_rounds"]:
                bb.set_status(conn, tid, "BLOCKED", "board",
                              "max rounds reached (%d/%d)" % (task["round_num"], task["max_rounds"]))
                return bb.get_task(conn, tid)
            try:
                built, why = builder(conn, task, mock, model)
            except OllamaError as e:
                bb.update_task(conn, tid, blocker=str(e))
                bb.set_status(conn, tid, "BLOCKED", "builder", "local model unavailable: %s" % e)
                return bb.get_task(conn, tid)
            except bb.SafetyError as e:
                built, why = False, "safety guard: %s" % e
            except SandboxUnavailable as e:
                return block_no_sandbox(conn, tid, e)
            if built:
                try:
                    ok, out = tester(conn, task)
                except SandboxUnavailable as e:
                    return block_no_sandbox(conn, tid, e)
                why = None if ok else "tests failed: " + summarize_failure(out)
            if why:
                cur = bb.get_task(conn, tid)
                history.append({"round": cur["round_num"], "gen": cur["worker_gen"], "reason": why})
                bb.record_failure(conn, tid, why, history)
            continue
        if status == "TESTED":
            try:
                passed, reason = checker(conn, task, output_dir)
            except SandboxUnavailable as e:
                return block_no_sandbox(conn, tid, e)
            if not passed:
                cur = bb.get_task(conn, tid)
                history.append({"round": cur["round_num"], "gen": cur["worker_gen"], "reason": reason})
                bb.record_failure(conn, tid, reason, history)
            continue
        return task


def block_no_sandbox(conn, tid, err):
    bb.update_task(conn, tid, blocker=str(err))
    bb.set_status(conn, tid, "BLOCKED", "board", str(err))
    return bb.get_task(conn, tid)


def run_loop(conn, mock=False, model=None, interval=5.0, idle_exit=0, max_tasks=0, output_dir=None,
             idle=None):
    done, idle_since = 0, None
    while True:
        if idle:
            idle.before_task(conn)
        t = run_task(conn, mock=mock, model=model, output_dir=output_dir)
        if t:
            done += 1
            idle_since = None
            if idle:
                idle.reset()
            print("task #%d -> %s (rounds %d, gen %d)" % (t["id"], t["status"], t["round_num"], t["worker_gen"]), flush=True)
            if max_tasks and done >= max_tasks:
                return done
            continue
        if idle_exit:
            idle_since = idle_since or time.time()
            if time.time() - idle_since >= idle_exit:
                return done
        if not idle:
            time.sleep(interval)
        elif idle.tick(conn) != "preempted":
            time.sleep(min(interval, idle.poll))


# ---------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description="M Blackboard autonomous worker loop (local, stdlib only)")
    ap.add_argument("--db", default=None, help="SQLite path (default $M_BOARD_DB or <staging>/data/blackboard.db)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add-task", help="queue a task")
    a.add_argument("--title", required=True)
    a.add_argument("--goal", default="")
    a.add_argument("--tests", default="")
    a.add_argument("--tests-file", default=None)
    a.add_argument("--planner", choices=bb.PLANNER_SOURCES, default=None,
                   help="grok or m; default: grok if tests are given, else m")
    a.add_argument("--max-rounds", type=int, default=bb.DEFAULT_MAX_ROUNDS)
    a.add_argument("--reset-after-fails", type=int, default=bb.DEFAULT_RESET_AFTER_FAILS)
    a.add_argument("--no-auto-approve", action="store_true")
    a.add_argument("--mock-behavior", choices=("normal", "always_fail", "fail_until_reset"), default="normal")

    for name in ("run-once", "run-loop"):
        r = sub.add_parser(name)
        r.add_argument("--mock", action="store_true", help="deterministic stand-ins, no Ollama needed")
        r.add_argument("--model", default=None, help="Ollama model (default $M_OLLAMA_MODEL or qwen4)")
        r.add_argument("--output-dir", default=None)
        if name == "run-once":
            r.add_argument("--task-id", type=int, default=None)
        else:
            r.add_argument("--interval", type=float, default=5.0)
            r.add_argument("--idle-exit", type=float, default=0, help="exit after N idle seconds (0 = run forever)")
            r.add_argument("--max-tasks", type=int, default=0)
            r.add_argument("--idle-mode", choices=("off", "on"), default="off",
                           help="chitchat/poems/text art while no task is open (default off)")
            r.add_argument("--idle-gap", type=float, default=120.0, help="seconds between idle posts")
            r.add_argument("--idle-poll", type=float, default=5.0, help="board re-check while idle")
            r.add_argument("--idle-start-delay", type=float, default=30.0)
            r.add_argument("--idle-timeout", type=float, default=60.0, help="per idle model call")
            r.add_argument("--idle-max-per-hour", type=int, default=20)
            r.add_argument("--idle-max-per-day", type=int, default=120)
            r.add_argument("--idle-no-task3", action="store_true", help="never mention task #3")
            r.add_argument("--idle-quiet", default="", help="HH:MM-HH:MM with no idle posts (default none)")

    sub.add_parser("status", help="print the board")

    c = sub.add_parser("post-chitchat", help="post a chat message to the feed")
    c.add_argument("--author", default="owner")
    c.add_argument("--body", required=True)
    c.add_argument("--task-id", type=int, default=None)
    c.add_argument("--kind", choices=bb.KINDS, default="chitchat")

    args = ap.parse_args(argv)
    conn = bb.connect(args.db)
    try:
        if args.cmd == "add-task":
            tests = Path(args.tests_file).read_text(encoding="utf-8") if args.tests_file else args.tests
            planner_src = args.planner or ("grok" if tests.strip() else "m")
            tid = bb.add_task(conn, args.title, args.goal, tests, planner_src, args.max_rounds,
                              args.reset_after_fails, 0 if args.no_auto_approve else 1, args.mock_behavior)
            print("added task #%d (planner=%s)" % (tid, planner_src))
        elif args.cmd == "run-once":
            t = run_task(conn, args.task_id, args.mock, args.model, args.output_dir)
            if not t:
                print("no runnable task")
            else:
                print("task #%d -> %s (rounds %d/%d, fails %d/%d, gen %d)" % (
                    t["id"], t["status"], t["round_num"], t["max_rounds"], t["fail_count"],
                    t["reset_after_fails"], t["worker_gen"]))
        elif args.cmd == "run-loop":
            idle = None
            if args.idle_mode == "on":
                idle = IdleMode(args.model, args.idle_gap, args.idle_poll, args.idle_start_delay,
                                args.idle_timeout, args.idle_max_per_hour, args.idle_max_per_day,
                                not args.idle_no_task3, args.idle_quiet)
            try:  # lets the watch page show whether the switch can do anything
                idle_toggle.write_worker(bb.db_path(args.db), idle is not None)
            except (OSError, bb.SafetyError) as e:
                print("idle: could not record worker mode: %s" % e, flush=True)
            n = run_loop(conn, args.mock, args.model, args.interval, args.idle_exit, args.max_tasks,
                         args.output_dir, idle)
            print("run-loop finished after %d task(s)" % n)
        elif args.cmd == "status":
            for t in bb.list_tasks(conn):
                print("#%-3d %-17s r%d/%d f%d/%d gen%d %-4s %s" % (
                    t["id"], t["status"], t["round_num"], t["max_rounds"], t["fail_count"],
                    t["reset_after_fails"], t["worker_gen"], t["planner_source"], t["title"]))
        elif args.cmd == "post-chitchat":
            mid = bb.post_message(conn, args.task_id, args.author, args.kind, body=args.body)
            print("posted message #%d" % mid)
    except (ValueError, bb.SafetyError) as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
