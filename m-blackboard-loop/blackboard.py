#!/usr/bin/env python3
"""M Blackboard: shared SQLite task board for the local M Blackboard Loop.

Stdlib only (sqlite3). States: TODO -> CLAIMED -> TESTED -> CHECKER -> DONE
(plus BLOCKED when max_rounds is exhausted, and AWAITING_APPROVAL when a
Checker PASS lands on a task with auto_approve=0).

Safety guard: every path this module writes to must resolve (realpath, so
symlinks are followed) inside /tmp or inside the configured staging root.
Anything under /srv is always refused. No services, mail or posts are touched.
"""
import os
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

STATUSES = ("TODO", "CLAIMED", "TESTED", "CHECKER", "AWAITING_APPROVAL", "DONE", "BLOCKED")
KINDS = ("update", "chitchat", "test", "checker", "system")
PLANNER_SOURCES = ("grok", "m")
MIN_ROUNDS, MAX_ROUNDS = 7, 11
DEFAULT_MAX_ROUNDS = 11
DEFAULT_RESET_AFTER_FAILS = 6

STAGING_ROOT = Path(__file__).resolve().parent
DEFAULT_DB = STAGING_ROOT / "data" / "blackboard.db"
DEFAULT_SANDBOX_ROOT = Path("/tmp/m-blackboard-sandbox")
DEFAULT_OUTPUT_DIR = STAGING_ROOT / "output"


class SafetyError(Exception):
    """Raised when a write path would land outside the allowed roots."""


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


# Allowed state transitions (set_status / update_task refuse anything else,
# e.g. a direct TODO -> DONE that skips TESTED and CHECKER).
TRANSITIONS = {
    "TODO": {"CLAIMED", "BLOCKED"},
    "CLAIMED": {"TESTED", "BLOCKED", "TODO"},
    "TESTED": {"CHECKER", "CLAIMED", "BLOCKED"},
    "CHECKER": {"DONE", "AWAITING_APPROVAL", "CLAIMED", "BLOCKED"},
    "AWAITING_APPROVAL": {"DONE", "BLOCKED"},
    "DONE": set(),
    "BLOCKED": set(),
}


def check_transition(prev, new):
    if new not in STATUSES:
        raise ValueError("bad status %s" % new)
    if new == prev:
        return
    if new not in TRANSITIONS.get(prev, set()):
        raise ValueError("invalid state transition %s -> %s" % (prev, new))


def _check_staging_root(value, label):
    rp = Path(os.path.realpath(Path(value).expanduser()))
    srv = Path("/srv")
    if rp == srv or _within(rp, srv):
        raise SafetyError("refused: %s=%s is under /srv" % (label, rp))
    for root in (STAGING_ROOT, Path("/tmp").resolve()):
        if rp == root or _within(rp, root):
            return rp
    raise SafetyError("refused: %s=%s is outside the staging root and /tmp" % (label, rp))


def _env_staging_root():
    """M_BOARD_STAGING may only NARROW the staging root, never widen it.

    It is honoured only if it resolves (realpath) inside STAGING_ROOT or inside
    /tmp. Anything else (/, /etc, the home dir, ...) raises SafetyError.
    """
    env = os.environ.get("M_BOARD_STAGING")
    if not env:
        return STAGING_ROOT
    return _check_staging_root(env, "M_BOARD_STAGING")


def allowed_roots(staging_root=None):
    if staging_root:
        sr = _check_staging_root(staging_root, "staging_root")
    else:
        sr = _env_staging_root()
    return [Path("/tmp").resolve(), sr.resolve()]


def safe_path(path, staging_root=None) -> Path:
    """Return the resolved path if inside /tmp or the staging root; else raise.

    Always refuses /srv.
    """
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = Path.cwd() / p
    rp = Path(os.path.realpath(p))
    srv = Path("/srv")
    if rp == srv or _within(rp, srv):
        raise SafetyError("refused: %s is under /srv" % rp)
    for root in allowed_roots(staging_root):
        if rp == root or _within(rp, root):
            return rp
    raise SafetyError("refused: %s is outside /tmp and the staging root" % rp)


def safe_relative(base, rel, staging_root=None) -> Path:
    """Join a model-supplied relative file name onto base and guard it."""
    rel = str(rel).strip()
    if not rel or rel.startswith(("/", "~")) or "\\" in rel:
        raise SafetyError("refused file name: %r" % rel)
    if any(part in ("..", "") for part in Path(rel).parts):
        raise SafetyError("refused file name: %r" % rel)
    target = safe_path(Path(base) / rel, staging_root)
    base_r = Path(os.path.realpath(base))
    if not _within(target, base_r):
        raise SafetyError("refused: %s escapes %s" % (target, base_r))
    return target


def safe_mkdir(path, staging_root=None) -> Path:
    target = safe_path(path, staging_root)
    target.mkdir(parents=True, exist_ok=True)
    return target


def safe_write(path, text, staging_root=None) -> Path:
    target = safe_path(path, staging_root)
    safe_path(target.parent, staging_root).mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


def safe_copytree(src, dst, staging_root=None) -> Path:
    src_r = Path(os.path.realpath(src))
    dst_r = safe_path(dst, staging_root)
    for dirpath, dirnames, filenames in os.walk(src_r):
        for name in dirnames + filenames:
            fp = Path(dirpath) / name
            st = os.lstat(fp)
            if fp.is_symlink():
                safe_path(fp, staging_root)  # raises if the link points outside
            elif not os.path.isdir(fp) and st.st_nlink > 1:
                # a hard link can point at a file outside the sandbox; never promote it
                raise SafetyError("refused: %s is a hard link (nlink=%d)" % (fp, st.st_nlink))
    if dst_r.exists():
        shutil.rmtree(dst_r)
    shutil.copytree(src_r, dst_r, symlinks=True)
    return dst_r


SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    goal TEXT NOT NULL DEFAULT '',
    acceptance_tests TEXT NOT NULL DEFAULT '',
    planner_source TEXT NOT NULL DEFAULT 'm' CHECK (planner_source IN ('grok','m')),
    status TEXT NOT NULL DEFAULT 'TODO',
    assigned_worker TEXT,
    worker_gen INTEGER NOT NULL DEFAULT 1,
    round_num INTEGER NOT NULL DEFAULT 0,
    max_rounds INTEGER NOT NULL DEFAULT 11 CHECK (max_rounds BETWEEN 7 AND 11),
    fail_count INTEGER NOT NULL DEFAULT 0,
    total_fails INTEGER NOT NULL DEFAULT 0,
    reset_after_fails INTEGER NOT NULL DEFAULT 6,
    reset_count INTEGER NOT NULL DEFAULT 0,
    sandbox_dir TEXT,
    last_diff TEXT,
    last_test_output TEXT,
    blocker TEXT,
    checker_verdict TEXT,
    checker_packet TEXT,
    carry_forward TEXT,
    auto_approve INTEGER NOT NULL DEFAULT 1,
    mock_behavior TEXT NOT NULL DEFAULT 'normal',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER,
    author TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('update','chitchat','test','checker','system')),
    goal TEXT,
    diff TEXT,
    test_output TEXT,
    blocker TEXT,
    body TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id)
);
CREATE INDEX IF NOT EXISTS idx_messages_task ON messages(task_id);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
"""


def db_path(path=None) -> Path:
    return Path(path or os.environ.get("M_BOARD_DB") or DEFAULT_DB)


def connect(path=None) -> sqlite3.Connection:
    p = safe_path(db_path(path))
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    return conn


def row_to_dict(row):
    return {k: row[k] for k in row.keys()} if row is not None else None


def clamp_rounds(value) -> int:
    v = int(DEFAULT_MAX_ROUNDS if value is None else value)
    if not (MIN_ROUNDS <= v <= MAX_ROUNDS):
        raise ValueError("max_rounds must be between %d and %d, got %d" % (MIN_ROUNDS, MAX_ROUNDS, v))
    return v


def add_task(conn, title, goal="", acceptance_tests="", planner_source="m",
             max_rounds=DEFAULT_MAX_ROUNDS, reset_after_fails=DEFAULT_RESET_AFTER_FAILS,
             auto_approve=1, mock_behavior="normal", sandbox_root=None):
    if planner_source not in PLANNER_SOURCES:
        raise ValueError("planner_source must be 'grok' or 'm'")
    max_rounds = clamp_rounds(max_rounds)
    reset_after_fails = int(reset_after_fails)
    if reset_after_fails < 1:
        raise ValueError("reset_after_fails must be >= 1")
    if planner_source == "grok" and not str(acceptance_tests or "").strip():
        raise ValueError("a Grok brief must include acceptance_tests")
    # Validate the sandbox location BEFORE inserting the row or creating any
    # directory, so a refused sandbox_root leaves nothing behind.
    sroot = Path(sandbox_root or os.environ.get("M_BOARD_SANDBOX") or DEFAULT_SANDBOX_ROOT)
    sroot_r = safe_path(sroot)  # must be under /tmp or staging (and never /srv)
    if not _within(sroot_r, Path("/tmp").resolve()):
        raise SafetyError("sandbox must live under /tmp: %s" % sroot_r)
    ts = now_iso()
    cur = conn.execute(
        """INSERT INTO tasks (title, goal, acceptance_tests, planner_source, status,
           max_rounds, reset_after_fails, auto_approve, mock_behavior, created_at, updated_at)
           VALUES (?,?,?,?,'TODO',?,?,?,?,?,?)""",
        (title, goal or "", acceptance_tests or "", planner_source, max_rounds, reset_after_fails,
         1 if int(auto_approve) else 0, mock_behavior or "normal", ts, ts))
    tid = cur.lastrowid
    sdir = safe_mkdir(sroot_r / str(tid))
    safe_path(sdir)  # sandbox itself must be under /tmp
    if not _within(sdir, Path("/tmp").resolve()):
        raise SafetyError("sandbox must live under /tmp: %s" % sdir)
    conn.execute("UPDATE tasks SET sandbox_dir=? WHERE id=?", (str(sdir), tid))
    conn.commit()
    post_message(conn, tid, "board", "system",
                 body="Task #%d queued (%s plan, max %d rounds, fresh worker after %d fails)."
                      % (tid, planner_source, max_rounds, reset_after_fails))
    return tid


def get_task(conn, task_id):
    return row_to_dict(conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())


def list_tasks(conn, status=None):
    if status:
        rows = conn.execute("SELECT * FROM tasks WHERE status=? ORDER BY id", (status,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM tasks ORDER BY id").fetchall()
    return [row_to_dict(r) for r in rows]


def update_task(conn, task_id, **fields):
    if "status" in fields:
        prev = get_task(conn, task_id)
        if prev is None:
            raise ValueError("no such task #%s" % task_id)
        check_transition(prev["status"], fields["status"])
    fields["updated_at"] = now_iso()
    cols = ", ".join("%s=?" % k for k in fields)
    conn.execute("UPDATE tasks SET %s WHERE id=?" % cols, (*fields.values(), task_id))
    conn.commit()


def set_status(conn, task_id, status, author="board", note=None):
    prev = get_task(conn, task_id)
    if prev is None:
        raise ValueError("no such task #%s" % task_id)
    check_transition(prev["status"], status)
    update_task(conn, task_id, status=status)
    post_message(conn, task_id, author, "system",
                 body="%s -> %s" % (prev["status"], status) + (": %s" % note if note else ""))


def post_message(conn, task_id, author, kind, body=None, goal=None, diff=None,
                 test_output=None, blocker=None):
    if kind not in KINDS:
        raise ValueError("kind must be one of %s" % (KINDS,))
    cur = conn.execute(
        """INSERT INTO messages (task_id, author, kind, goal, diff, test_output, blocker, body, created_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (task_id, author, kind, goal, diff, test_output, blocker, body, now_iso()))
    conn.commit()
    return cur.lastrowid


def list_messages(conn, task_id=None, limit=200, after_id=0):
    if task_id:
        rows = conn.execute(
            "SELECT * FROM messages WHERE task_id=? AND id>? ORDER BY id DESC LIMIT ?",
            (task_id, after_id, limit)).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM messages WHERE id>? ORDER BY id DESC LIMIT ?",
            (after_id, limit)).fetchall()
    return [row_to_dict(r) for r in rows]


def build_carry_forward(task, history):
    """Structured carry-forward block for a fresh worker (the owner's Dec 14 rule)."""
    tried = ["- round %s (gen %s): %s" % (h["round"], h["gen"], h["reason"]) for h in history]
    left = max(task["max_rounds"] - task["round_num"], 0)
    lines = [
        "CARRY-FORWARD for task #%s (%s) -> fresh worker gen %s" % (task["id"], task["title"], task["worker_gen"] + 1),
        "Goal: %s" % task["goal"],
        "Decisions: planner_source=%s; sandbox=%s; max_rounds=%s; reset_after_fails=%s"
        % (task["planner_source"], task["sandbox_dir"], task["max_rounds"], task["reset_after_fails"]),
        "Findings: %s; last blocker: %s" % (task.get("checker_verdict") or "no checker verdict yet",
                                           task.get("blocker") or "none"),
        "Tried and failed:",
        *(tried or ["- (no recorded attempts)"]),
        "What's left: pass the acceptance tests and get a Checker PASS within the remaining %d of %s rounds."
        % (left, task["max_rounds"]),
        "Paths: READ/WRITE only %s ; DO-NOT-TOUCH anything outside /tmp or staging, /srv, services."
        % task["sandbox_dir"],
        "Gates: Meet each gate as written; if a gate blocks you, stop and report, never relabel.",
    ]
    return "\n".join(lines)


def record_failure(conn, task_id, reason, history):
    """Count a failed round; fresh worker at reset_after_fails; BLOCKED at max_rounds.

    Returns 'retry', 'reset' or 'blocked'.
    """
    t = get_task(conn, task_id)
    fail_count = t["fail_count"] + 1
    update_task(conn, task_id, fail_count=fail_count, total_fails=t["total_fails"] + 1, blocker=reason)
    t = get_task(conn, task_id)
    if t["round_num"] >= t["max_rounds"]:
        set_status(conn, task_id, "BLOCKED", "board",
                   "max rounds reached (%d/%d); last failure: %s" % (t["round_num"], t["max_rounds"], reason))
        return "blocked"
    if fail_count >= t["reset_after_fails"]:
        cf = build_carry_forward(t, history)
        new_gen = t["worker_gen"] + 1
        update_task(conn, task_id, worker_gen=new_gen, fail_count=0,
                    reset_count=t["reset_count"] + 1, carry_forward=cf,
                    assigned_worker="builder-g%d" % new_gen)
        safe_write(Path(t["sandbox_dir"]) / "CARRY_FORWARD.md", cf + "\n")
        post_message(conn, task_id, "board", "system", body=cf,
                     blocker="%d consecutive fails -> fresh worker gen %d" % (fail_count, new_gen))
        post_message(conn, task_id, "builder-g%d" % new_gen, "chitchat",
                     body="Fresh eyes on task #%d. I read the carry-forward notes and will try a different approach." % task_id)
        return "reset"
    return "retry"


SLIM_FIELDS = (
    "id", "title", "goal", "planner_source", "status", "assigned_worker", "worker_gen",
    "round_num", "max_rounds", "fail_count", "total_fails", "reset_after_fails",
    "reset_count", "blocker", "checker_verdict", "auto_approve", "updated_at",
    "last_diff", "last_test_output", "sandbox_dir")


def board_state(conn, feed_limit=150):
    tasks = list_tasks(conn)
    cols = {s: [] for s in ("TODO", "CLAIMED", "TESTED", "CHECKER", "DONE")}
    other = {"BLOCKED": [], "AWAITING_APPROVAL": []}
    for t in tasks:
        slim = {k: t[k] for k in SLIM_FIELDS}
        (cols[t["status"]] if t["status"] in cols else other.setdefault(t["status"], [])).append(slim)
    focus = next((t for t in tasks if t["status"] in ("CLAIMED", "TESTED", "CHECKER")), None)
    if focus is None:
        focus = next((t for t in tasks if t["status"] == "TODO"), None)
    if focus is None and tasks:
        focus = tasks[-1]
    g = (lambda k, d: focus[k] if focus else d)
    stats = {
        "total": len(tasks),
        "active": len([t for t in tasks if t["status"] not in ("DONE", "BLOCKED")]),
        "done": len(cols["DONE"]),
        "blocked": len(other["BLOCKED"]),
        "awaiting_approval": len(other["AWAITING_APPROVAL"]),
        "focus_task": g("id", None),
        "round_num": g("round_num", 0),
        "max_rounds": g("max_rounds", DEFAULT_MAX_ROUNDS),
        "fail_count": g("fail_count", 0),
        "reset_after_fails": g("reset_after_fails", DEFAULT_RESET_AFTER_FAILS),
        "worker_gen": g("worker_gen", 1),
        "reset_count": g("reset_count", 0),
    }
    feed = list_messages(conn, limit=feed_limit)
    feed.reverse()
    return {"generated_at": now_iso(), "stats": stats, "columns": cols, "other": other, "feed": feed}
