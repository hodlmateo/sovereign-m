#!/usr/bin/env python3
"""m_phone_r9.py - r9 / r9b (Dec 16, 2026) features for the M phone app server. Stdlib only.

  Routines  - READ-ONLY list of M's scheduled jobs: 'systemctl --user list-timers --all --output=json' and
              'systemctl --user show' (the ONLY two verbs this file can run; fixed argv, no shell), plus the
              routine headings in ~/m_hub/board/routines/ROUTINES.md (read only).
  Skills    - READ-ONLY list of installed skills from ~/m_hub/skills/INDEX.md (opened O_RDONLY, never written),
              plus the missing skills in missing_skills.json (MSCO-189 gap check, Dec 14, 2026).
  Requests  - "request a change" / "ask M for a new skill" ONLY write one new note file (O_CREAT|O_EXCL|O_NOFOLLOW,
              mode 600) into a request queue: ~/m_hub/requests/routines/ or ~/m_hub/requests/skills/.
              Nothing is installed, started, stopped or edited. The queue may never sit inside ~/m_hub/skills.
  Voice     - speech-to-text and read-aloud use the rig's own voice stack, through the M Jarvis page on
              127.0.0.1:8460: POST /api/stt (ffmpeg + faster-whisper base.en on the rig) and POST /api/tts
              (Piper voices on the rig). Audio never leaves the rig. No new model, no install.
"""
import json
import os
import re
import secrets
import stat
import subprocess
import threading
import time
import http.client
import urllib.parse
from pathlib import Path

HOME = Path.home()
SYSTEMCTL = os.environ.get("M_PHONE_SYSTEMCTL") or "/usr/bin/systemctl"
SKILLS_DIR = Path(os.environ.get("M_PHONE_SKILLS_DIR") or (HOME / "m_hub" / "skills"))
SKILLS_INDEX = Path(os.environ.get("M_PHONE_SKILLS_INDEX") or (SKILLS_DIR / "INDEX.md"))
ROUTINES_MD = Path(os.environ.get("M_PHONE_ROUTINES_MD") or (HOME / "m_hub" / "board" / "routines" / "ROUTINES.md"))
REQUESTS_DIR = Path(os.environ.get("M_PHONE_REQUESTS_DIR") or (HOME / "m_hub" / "requests"))
MISSING_FILE = Path(__file__).resolve().parent / "missing_skills.json"
STT_URL = os.environ.get("M_PHONE_STT", "http://127.0.0.1:8460/api/stt")
TTS_URL = os.environ.get("M_PHONE_TTS", "http://127.0.0.1:8460/api/tts")
STT_PATH, TTS_PATH = "/api/stt", "/api/tts"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}

ALLOWED_VERBS = ("list-timers", "show")          # read-only; nothing else can be built by this file
UNIT_RE = re.compile(r"[A-Za-z0-9@._:][A-Za-z0-9@._:-]{0,119}\.(service|timer)")   # r9b: no leading '-' (never an option)
MAX_UNITS = 200
SYSTEMCTL_TIMEOUT = 6
CACHE_SECS = 15
MAX_FILE = 400_000
AUDIO_TYPES = ("audio/webm", "audio/ogg", "audio/mp4", "audio/wav", "audio/x-wav", "audio/x-m4a", "audio/aac", "audio/mpeg")
MAX_AUDIO = 8 * 1024 * 1024
MAX_SPEAK = 1500
MAX_WAV = 30 * 1024 * 1024
STT_TIMEOUT = 120
TTS_TIMEOUT = 90
REQ_KINDS = ("routines", "skills")
MAX_REQ_TITLE = 120
MAX_REQ_NOTE = 2000
MAX_QUEUE_FILES = 500
REQ_PER_WINDOW, REQ_WINDOW = 20, 600
REQ_NAME = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}\.md")
CTRL = re.compile(r"[\x00-\x1f\x7f]")            # r9b: every C0 control, incl. \t \n \r, and DEL (r9 left \t and \n through)
NOTE_BREAKS = re.compile(r"[\u0085\u2028\u2029]")  # r9b: other Unicode line breaks, folded the same way in request notes
OWNER_RE = re.compile(r"\bthe\s+owner\b", re.I)  # sanitized public copy: personal-name pattern removed
IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


def shown(s, n):
    """Text read from rig files that the app shows: no control characters, no owner name, no IP addresses."""
    s = OWNER_RE.sub(lambda m: "the owner's" if m.group(0).lower().endswith("s") else "the owner", CTRL.sub("", str(s or "")))
    return IP_RE.sub("[ip]", s)[:n]


def log(msg):
    import sys
    sys.stderr.write(time.strftime("%H:%M:%S ") + msg + "\n")
    sys.stderr.flush()


def _inside(child, parent):
    c, p = os.path.realpath(child), os.path.realpath(parent)
    return c == p or c.startswith(p.rstrip("/") + "/")


def check_config():
    """Refuses to start on an unsafe r9 setting (same style as the r3 checks)."""
    for url, path, name in ((STT_URL, STT_PATH, "M_PHONE_STT"), (TTS_URL, TTS_PATH, "M_PHONE_TTS")):
        p = urllib.parse.urlparse(url)
        if p.scheme != "http" or (p.hostname or "") not in LOOPBACK or p.path != path or p.query or p.params:
            raise SystemExit(f"REFUSED: {name} must be exactly http://<loopback>:<port>{path}, got {url!r}")
    if not os.path.isabs(SYSTEMCTL):
        raise SystemExit("REFUSED: M_PHONE_SYSTEMCTL must be an absolute path")
    if not REQUESTS_DIR.is_absolute():
        raise SystemExit("REFUSED: M_PHONE_REQUESTS_DIR must be an absolute path")
    if _inside(REQUESTS_DIR, SKILLS_DIR) or _inside(SKILLS_INDEX, REQUESTS_DIR):
        raise SystemExit("REFUSED: the request queue may not be inside the skills folder (INDEX.md is never written)")


# ---------------- routines (read only) ----------------
_rt_cache = {"t": 0.0, "v": None}
_rt_lock = threading.Lock()


def _systemctl(args):
    if not args or args[0] not in ALLOWED_VERBS:
        raise ValueError("verb not allowed")
    argv = [SYSTEMCTL, "--user", "--no-pager"] + list(args)
    env = {k: os.environ[k] for k in ("HOME", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "PATH") if k in os.environ}
    env["LANG"] = "C"
    env["SYSTEMD_PAGER"] = ""
    log("SYSTEMCTL " + " ".join(args[:1]))
    p = subprocess.run(argv, capture_output=True, timeout=SYSTEMCTL_TIMEOUT, env=env, stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        raise RuntimeError("systemctl " + args[0] + " failed")
    return p.stdout.decode("utf-8", "replace")


def _usec(v):
    try:
        v = int(v)
    except (TypeError, ValueError):
        return None
    return round(v / 1e6) if v > 0 else None


def _status(svc, next_s, last_s):
    a, sub, res = svc.get("ActiveState", ""), svc.get("SubState", ""), svc.get("Result", "")
    if a in ("active", "activating", "reloading") and sub not in ("exited", "dead"):
        return "running"
    if a == "failed" or (res and res != "success"):
        return "failed" + (f" ({res})" if res and res != "success" else "")
    if not last_s:
        return "not run yet"
    if not next_s:
        return "ok (timer off)"
    return "ok"


def _routine_md():
    out = []
    try:
        fd = os.open(str(ROUTINES_MD), os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as f:
            text = f.read(MAX_FILE).decode("utf-8", "replace")
    except OSError:
        return out
    for m in re.finditer(r"^##\s+\d+\.\s+(.+?)\s+[\u2014-]+\s+(.+)$", text, re.M):
        out.append({"name": shown(m.group(1), 80), "schedule": shown(m.group(2), 120)})
        if len(out) >= 60:
            break
    return out


def routines():
    with _rt_lock:
        if _rt_cache["v"] is not None and time.monotonic() - _rt_cache["t"] < CACHE_SECS:
            return _rt_cache["v"]
    timers, err = [], None
    try:
        raw = json.loads(_systemctl(["list-timers", "--all", "--output=json"]) or "[]")
        items = [t for t in raw if isinstance(t, dict) and UNIT_RE.fullmatch(str(t.get("unit", "")))][:MAX_UNITS]
        svcs = sorted({str(t.get("activates")) for t in items if UNIT_RE.fullmatch(str(t.get("activates", "")))})
        info = {}
        if svcs:
            cur = {}
            for line in _systemctl(["show", "-p", "Id,ActiveState,SubState,Result,Description", "--"] + svcs).splitlines() + [""]:   # r9b: -- ends options
                if not line.strip():
                    if cur.get("Id"):
                        info[cur["Id"]] = cur
                    cur = {}
                    continue
                k, _, v = line.partition("=")
                cur[k] = v
        for t in items:
            svc = info.get(str(t.get("activates")), {})
            nxt, last = _usec(t.get("next")), _usec(t.get("last"))
            timers.append({"name": str(t["unit"])[:-len(".timer")] if str(t["unit"]).endswith(".timer") else str(t["unit"]),
                           "next": nxt, "last": last, "status": _status(svc, nxt, last),
                           "about": shown(svc.get("Description", ""), 120)})
        timers.sort(key=lambda r: (r["next"] is None, r["next"] or 0, r["name"]))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as e:
        err = "Could not read the rig's timers right now (" + e.__class__.__name__ + ")."
    v = {"timers": timers, "error": err, "notes": _routine_md(), "notes_file": "~/m_hub/board/routines/ROUTINES.md",
         "read_only": True, "generated": round(time.time())}
    with _rt_lock:
        _rt_cache.update(t=time.monotonic(), v=v)
    return v


# ---------------- skills (read only) ----------------
def _cells(line):
    s = line.strip()
    if not (s.startswith("|") and s.endswith("|")):
        return None
    return [c.strip() for c in s[1:-1].split("|")]


def installed_skills():
    fd = os.open(str(SKILLS_INDEX), os.O_RDONLY | os.O_NOFOLLOW)      # read only: INDEX.md is never written
    with os.fdopen(fd, "rb") as f:
        text = f.read(MAX_FILE).decode("utf-8", "replace")
    out = []
    for line in text.splitlines():
        c = _cells(line)
        if not c or len(c) < 2 or c[0].lower() in ("skill", "") or set(c[0]) <= set("-: "):
            continue
        name = shown(c[0], 80)
        when = shown(c[1], 300)
        out.append({"name": name, "when": re.sub(r"\s*\(DRAFT[^)]*\)", "", when).strip(), "draft": "(DRAFT" in when})
        if len(out) >= 300:
            break
    return out


def missing_skills(installed_names):
    try:
        data = json.loads(MISSING_FILE.read_text())
    except (OSError, ValueError):
        return [], None
    names = " ".join(n.lower() for n in installed_names)
    out = []
    for m in data.get("missing", []):
        keys = [k.lower() for k in m.get("index_keys", [])]
        if any(k in names for k in keys):
            continue                       # it has shown up in INDEX.md since, so it is no longer missing
        out.append({"name": m["name"], "why": m["why"], "status": m.get("status", "not started")})
    return out, data.get("source")


def skills():
    try:
        inst, err = installed_skills(), None
    except OSError as e:
        inst, err = [], "Could not read the skills index (" + e.__class__.__name__ + ")."
    miss, src = missing_skills([s["name"] for s in inst])
    return {"installed": inst, "missing": miss, "missing_source": src, "error": err,
            "requests": list_requests("skills"), "read_only": True}


# ---------------- request queue (the only thing r9 writes) ----------------
_req_times = {k: [] for k in REQ_KINDS}
_req_lock = threading.Lock()


def _queue_dir(kind, create):
    if kind not in REQ_KINDS:
        raise ValueError("bad kind")
    base = REQUESTS_DIR
    if _inside(base, SKILLS_DIR):
        raise PermissionError("queue inside the skills folder")
    # r9b: a symlinked requests base folder is refused (lstat, never followed), same fail-closed rule as a symlinked subfolder
    base_there = _plain_dir_or_missing(base)
    if create:
        if not base_there:
            base.mkdir(mode=0o700, parents=True, exist_ok=True)
        _plain_dir_or_missing(base)          # re-check after creating (refuses a link or a non-folder)
    elif not base_there:
        raise FileNotFoundError(str(base))
    q = base / kind
    if create:
        try:
            os.mkdir(q, 0o700)
        except FileExistsError:
            pass
    st = os.lstat(q)
    if not stat.S_ISDIR(st.st_mode) or os.path.realpath(q) != os.path.join(os.path.realpath(base), kind):
        raise PermissionError("queue folder is not a plain folder")
    return q


def _plain_dir_or_missing(p):
    """True if p is a real folder (not a symlink), False if it does not exist; refuses anything else."""
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise PermissionError("request folder is a link or not a plain folder")
    return True


def list_requests(kind):
    try:
        q = _queue_dir(kind, False)
    except (OSError, ValueError):
        return []
    out = []
    for n in sorted(os.listdir(q), reverse=True)[:50]:
        if not REQ_NAME.fullmatch(n):
            continue
        try:
            fd = os.open(str(q / n), os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as f:
                head = f.read(4000).decode("utf-8", "replace")
        except OSError:
            continue
        m = re.search(r"^- title: (.*)$", head, re.M)
        out.append({"file": n, "title": shown(m.group(1) if m else n, MAX_REQ_TITLE)})
    return out[:20]


def clean(s, n):
    """r9b: every control character (\x00-\x1f, \x7f) becomes a space, so no user field can add a line to a note."""
    return CTRL.sub(" ", str(s or "")).strip()[:n]


def clean_note_field(s, n):
    """r9b: clean() for the user fields written into request notes (title, about, note), also folding U+0085/U+2028/U+2029."""
    return NOTE_BREAKS.sub(" ", CTRL.sub(" ", str(s or ""))).strip()[:n]


def add_request(kind, title, note, about=""):
    title, note, about = clean_note_field(title, MAX_REQ_TITLE), clean_note_field(note, MAX_REQ_NOTE), clean_note_field(about, 120)   # r9b
    if not title:
        raise ValueError("Please give the request a short title.")
    now = time.monotonic()
    with _req_lock:
        ts = [t for t in _req_times[kind] if now - t < REQ_WINDOW]
        if len(ts) >= REQ_PER_WINDOW:
            raise OverflowError("Too many requests in a few minutes. Try again later.")
        q = _queue_dir(kind, True)
        if sum(1 for n in os.listdir(q) if REQ_NAME.fullmatch(n)) >= MAX_QUEUE_FILES:
            raise OverflowError("The request queue is full. Ask M to clear it first.")
        name = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3) + ".md"
        body = ("# " + ("Routine change request" if kind == "routines" else "Skill request") + " (from the M phone app)\n"
                f"- kind: {kind[:-1]}\n- title: {title}\n" + (f"- about: {about}\n" if about else "") +
                f"- asked: {time.strftime('%Y-%m-%d %H:%M %Z')}\n"
                "- status: new. This is only a note. Nothing is installed, started, stopped or edited until M drafts it, "
                "Checker passes it and the owner says yes.\n\n" + (note or "(no details)") + "\n")
        fd = os.open(str(q / name), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
        ts.append(now)
        _req_times[kind] = ts
    log(f"REQUEST {kind} {name}")
    return {"ok": True, "file": name, "queue": f"~/m_hub/requests/{kind}/"}


# ---------------- voice (rig's own STT/TTS through 127.0.0.1:8460) ----------------
def _post_raw(url, data, ctype, timeout, limit):
    p = urllib.parse.urlparse(url)
    if p.scheme != "http" or (p.hostname or "") not in LOOPBACK:
        raise RuntimeError("voice upstream must be loopback")
    log(f"UPSTREAM POST http://{p.hostname}:{p.port or 80}{p.path}")
    conn = http.client.HTTPConnection(p.hostname, p.port or 80, timeout=timeout)
    try:
        conn.request("POST", p.path, body=data, headers={"Content-Type": ctype, "Content-Length": str(len(data))})
        r = conn.getresponse()
        b = r.read(limit + 1)
        if len(b) > limit:
            raise RuntimeError("voice reply too big")
        return r.status, (r.getheader("Content-Type") or "").lower(), b
    finally:
        conn.close()


def audio_type(mime):
    t = str(mime or "").split(";")[0].strip().lower()
    return t if t in AUDIO_TYPES else None


def transcribe(audio, mime):
    st, ct, b = _post_raw(STT_URL, audio, mime, STT_TIMEOUT, 200_000)
    try:
        j = json.loads(b)
    except ValueError:
        raise RuntimeError(f"speech-to-text answered HTTP {st}")
    if st != 200 or not isinstance(j, dict):
        raise RuntimeError("speech-to-text failed: " + str((j or {}).get("error", st))[:160])
    return clean(j.get("text"), 4000)


def speak(text, voice):
    st, ct, b = _post_raw(TTS_URL, json.dumps({"text": text, "voice": voice}).encode(), "application/json", TTS_TIMEOUT, MAX_WAV)
    if st != 200 or not ct.startswith("audio/wav") or b[:4] != b"RIFF":
        raise RuntimeError(f"the rig voice did not answer with audio (HTTP {st})")
    return b
