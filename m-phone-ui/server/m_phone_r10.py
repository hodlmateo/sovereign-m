#!/usr/bin/env python3
"""m_phone_r10.py - r10 (Dec 16, 2026): thumbs up / thumbs down feedback on M's chat replies. Stdlib only.

  Write  - POST /api/feedback (same login, X-M-App header, JSON and Origin checks as every other app POST) appends ONE
           JSON line to <feedback folder>/feedback-YYYYMMDD.jsonl (local date on the rig):
           {"ts", "chat_id", "excerpt", "vote", "comment"}.
           The folder is M_PHONE_FEEDBACK_DIR, default ~/m_hub/feedback (created mode 700 on the first vote; files 600).
  Read   - GET /api/feedback?date=YYYYMMDD (signed in) returns that day's entries, read only.
           Command line, read only: python3 server/m_phone_feedback.py [YYYYMMDD] [--json]
  Rules  - vote must be "up" or "down"; chat_id must be empty or 32 hex characters; excerpt is capped at 200 characters
           and comment at 500; every control character (\\x00-\\x1f, \\x7f) and U+0085/U+2028/U+2029 becomes a space.
           A symlinked feedback folder or a symlinked day file is refused (lstat / O_NOFOLLOW, fail closed).
           r10b: fixed on-disk caps, counted from disk on every write (so they hold across restarts): a day file may not
           grow past 256 KiB, the folder's files may not total more than 8 MiB, and the folder may hold at most 60 day
           files. Over a cap the vote is refused (HTTP 507) and nothing is written or deleted. A symlinked folder anywhere
           on the path to the feedback folder is refused too.
           At most 60 votes per 10 minutes (counted in memory; this count resets on restart). Nothing is installed, started, stopped or edited; only the day file is appended.
"""
import datetime
import json
import os
import re
import stat
import threading
import time
from pathlib import Path

HOME = Path.home()
FEEDBACK_DIR = Path(os.environ.get("M_PHONE_FEEDBACK_DIR") or (HOME / "m_hub" / "feedback"))
SKILLS_DIR = Path(os.environ.get("M_PHONE_SKILLS_DIR") or (HOME / "m_hub" / "skills"))
VOTES = ("up", "down")
MAX_EXCERPT = 200
MAX_COMMENT = 500
MAX_READ = 5_000_000
FB_PER_WINDOW, FB_WINDOW = 60, 600
# r10b on-disk caps (counted from disk, survive restarts). Nothing is deleted automatically.
MAX_DAY_FILE_BYTES = 256 * 1024
MAX_DIR_BYTES = 8 * 1024 * 1024
MAX_DAY_FILES = 60


class FeedbackFull(Exception):
    """A fixed on-disk cap would be passed by this write. The server answers 507."""
CHAT_RE = re.compile(r"[0-9a-f]{32}")
DATE_RE = re.compile(r"[0-9]{8}")
FILE_RE = re.compile(r"feedback-([0-9]{8})\.jsonl")
CTRL = re.compile(r"[\x00-\x1f\x7f\u0085\u2028\u2029]")

_times = []
_lock = threading.Lock()


def clean(s, n):
    return re.sub(r" {2,}", " ", CTRL.sub(" ", str(s if isinstance(s, str) else ""))).strip()[:n]


def _inside(child, parent):
    c, p = os.path.realpath(child), os.path.realpath(parent)
    return c == p or c.startswith(p.rstrip("/") + "/")


def check_config():
    if not FEEDBACK_DIR.is_absolute():
        raise SystemExit("REFUSED: M_PHONE_FEEDBACK_DIR must be an absolute path")
    if _inside(FEEDBACK_DIR, SKILLS_DIR):
        raise SystemExit("REFUSED: the feedback folder may not be inside the skills folder")


def day_name(day=None):
    day = day or datetime.date.today().strftime("%Y%m%d")
    if not DATE_RE.fullmatch(str(day)):
        raise ValueError("date must be YYYYMMDD")
    return "feedback-" + day + ".jsonl"


def _plain_dir_or_missing(p):
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise PermissionError("feedback folder is a link or not a plain folder")
    return True


def _no_symlinked_parent(base):
    """r10b: refuse if any existing folder above the feedback folder is a symlink."""
    p = Path(os.path.abspath(base)).parent
    for anc in [p, *p.parents]:
        try:
            st = os.lstat(anc)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode):
            raise PermissionError("a folder above the feedback folder is a link")


def _disk_usage(base):
    """(day file count, total bytes of regular files) in the feedback folder, from disk. Missing folder -> (0, 0)."""
    files, total = 0, 0
    try:
        names = os.listdir(base)
    except FileNotFoundError:
        return 0, 0
    for n in names:
        st = os.lstat(base / n)
        if stat.S_ISREG(st.st_mode):
            total += st.st_size
            if FILE_RE.fullmatch(n):
                files += 1
    return files, total


def _check_caps(path, add):
    """r10b: refuse (FeedbackFull) if writing 'add' bytes to 'path' would pass a fixed cap. Called under _lock."""
    base = FEEDBACK_DIR
    try:
        st = os.lstat(path)
        day_size, day_exists = st.st_size, True
    except FileNotFoundError:
        day_size, day_exists = 0, False
    if day_size + add > MAX_DAY_FILE_BYTES:
        raise FeedbackFull("The feedback file for today is full. Nothing was saved or deleted.")
    files, total = _disk_usage(base)
    if not day_exists and files >= MAX_DAY_FILES:
        raise FeedbackFull("The feedback folder already holds the most day files allowed. Nothing was saved or deleted.")
    if total + add > MAX_DIR_BYTES:
        raise FeedbackFull("The feedback folder is full. Nothing was saved or deleted.")


def _folder(create):
    base = FEEDBACK_DIR
    _no_symlinked_parent(base)
    if _inside(base, SKILLS_DIR):
        raise PermissionError("feedback folder inside the skills folder")
    there = _plain_dir_or_missing(base)
    if create and not there:
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        _plain_dir_or_missing(base)
    return there or create


def add_feedback(vote, chat_id="", excerpt="", comment=""):
    if not isinstance(vote, str) or vote not in VOTES:
        raise ValueError("vote must be up or down")
    chat_id = "" if chat_id is None else chat_id
    if not isinstance(chat_id, str) or (chat_id and not CHAT_RE.fullmatch(chat_id)):
        raise ValueError("chat_id must be a chat id")
    for name, v in (("excerpt", excerpt), ("comment", comment)):
        if v is not None and not isinstance(v, str):
            raise ValueError(name + " must be text")
    entry = {"ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "chat_id": chat_id,
             "excerpt": clean(excerpt, MAX_EXCERPT), "vote": vote, "comment": clean(comment, MAX_COMMENT)}
    line = (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8")
    now = time.monotonic()
    with _lock:
        recent = [t for t in _times if now - t < FB_WINDOW]
        if len(recent) >= FB_PER_WINDOW:
            raise OverflowError("Too many votes in a few minutes. Try again later.")
        _folder(True)
        path = FEEDBACK_DIR / day_name()
        _check_caps(path, len(line))
        try:
            st = os.lstat(path)
            if not stat.S_ISREG(st.st_mode):
                raise PermissionError("feedback file is not a plain file")
        except FileNotFoundError:
            pass
        fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
        recent.append(now)
        _times[:] = recent
    return {"ok": True, "saved": entry, "file": "~/m_hub/feedback/" + path.name}


def read_day(day=None):
    """Read-only: the entries of one day (default today). Missing folder or file -> empty list."""
    name = day_name(day)
    out = {"date": name[9:17], "file": "~/m_hub/feedback/" + name, "entries": [], "up": 0, "down": 0, "bad_lines": 0}
    if not _folder(False):
        return out
    path = FEEDBACK_DIR / name
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return out
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise PermissionError("feedback file is not a plain file")
        text = f.read(MAX_READ).decode("utf-8", "replace")
    for ln in text.splitlines():
        if not ln.strip():
            continue
        try:
            e = json.loads(ln)
        except ValueError:
            out["bad_lines"] += 1
            continue
        if not isinstance(e, dict) or e.get("vote") not in VOTES:
            out["bad_lines"] += 1
            continue
        out["entries"].append({k: e.get(k, "") for k in ("ts", "chat_id", "excerpt", "vote", "comment")})
        out[e["vote"]] += 1
    return out
