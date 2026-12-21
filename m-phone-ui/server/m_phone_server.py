#!/usr/bin/env python3
"""M phone avatar app - staged v1 server (m-phone-avatar-app-1215-r5).

Serves the app files and a small JSON API on 127.0.0.1 ONLY.
It talks to three loopback services and nothing else:
  - local Ollama (model list + chat), default http://127.0.0.1:11434
  - the M Jarvis page's read-only rig status, default http://127.0.0.1:8460/api/rigstatus
  - the M Jarvis page's read-only voice list (GET only), default http://127.0.0.1:8460/api/voices
Chats are saved as JSON files on the rig (M_PHONE_DATA_DIR/chats/<id>.json).

Ollama's own port is never exposed to the browser. The browser only sees
/api/models and /api/chat, and /api/chat only accepts a model that is already
in the local tag list. Pull, create, delete, copy and push are not reachable.
Stdlib only. No outside hosts.

r3 hardening (Checker r1 FAIL, Dec 15 2026): every request must carry an allow-listed Host header
(DNS-rebinding guard), Content-Length is parsed strictly (a bad one gets a 400), and every
connection has a socket timeout plus a total deadline for reading a body.

r9 (Dec 16 2026): m_phone_r9.py adds read-only routines (systemctl --user list-timers / show only) and skills
(INDEX.md opened read only), a request queue that only writes new note files under ~/m_hub/requests/, and the rig's
own voice: POST 127.0.0.1:8460/api/stt (speech-to-text) and POST 127.0.0.1:8460/api/tts (read-aloud). Audio stays on the rig.
r5 (Dec 15 2026): memory. For each signed-in chat message, m_phone_memory.py pulls up to 5 short, dated notes
(about 1,500 tokens) from M's own memory files on the rig, read-only, through the rig's m_memsearch.py plus the newest
dated lessons, redacts secret-looking text, and adds them to the system prompt with their file paths. The reply's stats
carry memory_notes (shown as "used memory: N notes"). Signed-out requests never reach it. M_PHONE_MEMORY=0 turns it off.
r4 (Dec 15 2026): a password login. The password is stored ONLY as a salted scrypt hash in a file outside the
app folder (M_PHONE_PASS_FILE, default ~/m_hub/m_phone_secrets/pass.hash, file mode 600 in a folder the owner owns).
The owner sets it himself with server/set-password.py. If the hash file is missing or not safe, the server answers
every request with a "password not set" 503 page and never serves chats, models or the app. Everything except
GET /login (+ its js/css) and POST /api/login needs a valid session cookie. Sessions live in memory only.
TAILNET_NAME / M_PHONE_ORIGINS may no longer be a loopback name or any IP form.
"""
import base64
import binascii
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import stat
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.dont_write_bytecode = True   # r5: never leave __pycache__ in the app folder
sys.path.insert(0, str(Path(__file__).resolve().parent))
import m_phone_memory  # noqa: E402  (r5: read-only memory lookup, stdlib only)
import m_phone_r9  # noqa: E402  (r9: routines, skills, request queue, rig voice)
import m_phone_r10  # noqa: E402  (r10: thumbs up/down feedback on replies)
import model_router  # noqa: E402  (msco-267: Auto / Manual model routing, stdlib only)
import flip_scanner  # noqa: E402  (msco-274: phone-camera Flip Scanner, stdlib only)

VERSION = "m-phone-avatar-app-1216-r10 v1"
HERE = Path(__file__).resolve().parent
APP_DIR = Path(os.environ.get("M_PHONE_APP_DIR") or (HERE.parent / "app")).resolve()
DATA_DIR = Path(os.environ.get("M_PHONE_DATA_DIR") or (Path.home() / "m_hub" / "m_phone_app_data")).resolve()
BIND = "127.0.0.1"
PORT = int(os.environ.get("M_PHONE_PORT", "8481"))
OLLAMA_URL = os.environ.get("M_PHONE_OLLAMA", "http://127.0.0.1:11434")
RIG_URL = os.environ.get("M_PHONE_RIGSTATUS", "http://127.0.0.1:8460/api/rigstatus")
# r2: The owner's favorites (Dec 15 2026). The picker shows ONLY these, in this order, and only
# if the model is present in local Ollama. Chat refuses any model outside this list.
FAVORITE_MODELS = ("qwen2.5:14b", "qwen2.5vl:7b", "qwen2.5:7b")
DEFAULT_MODEL = FAVORITE_MODELS[0]
# Extra page origins allowed to POST (hostnames only), e.g. the tailnet name used by tailscale serve.
ALLOWED_ORIGIN_HOSTS = {h.strip().lower() for h in os.environ.get("M_PHONE_ORIGINS", "").split(",") if h.strip()}
# r3: Host allowlist (DNS-rebinding guard). TAILNET_NAME is the ONE config constant for the name that
# tailscale serve forwards as Host. Default is blank = only 127.0.0.1:<port> and localhost:<port> are
# accepted. The staged unit file sets M_PHONE_TAILNET; nothing else reads a tailnet name.
TAILNET_NAME = os.environ.get("M_PHONE_TAILNET", "").strip().lower()
TAILNET_RE = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?")
HOST_PORT_RE = re.compile(r"([a-z0-9.-]+)(?::([0-9]{1,5}))?")
# r3: per-connection socket timeout (seconds, applies to every read/write on a client socket) and a
# total deadline for reading one request body (stops a client that trickles bytes forever).
REQUEST_TIMEOUT = float(os.environ.get("M_PHONE_REQUEST_TIMEOUT", "15"))
BODY_DEADLINE = float(os.environ.get("M_PHONE_BODY_DEADLINE", "120"))
CL_RE = re.compile(r"[0-9]{1,9}")
# r3: voice list. Read-only GET of the live page's /api/voices, with a short timeout. Never /api/tts.
VOICES_URL = os.environ.get("M_PHONE_VOICES", "http://127.0.0.1:8460/api/voices")
VOICES_PATH = "/api/voices"
VOICES_TIMEOUT = 3
VOICE_KEY = re.compile(r"[a-z0-9_-]{1,40}")
MAX_VOICES = 40
RESERVED_PORTS = {8460, 8475, 11434}
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
MAX_BODY = 12 * 1024 * 1024
FLIP_MAX_BODY = 18 * 1024 * 1024   # msco-274: up to 3 frames x 4 MiB, base64-encoded
MAX_MSG = 8000
MAX_TEXT_ATTACH = 100_000
HISTORY_MSGS = 40
SYSTEM_PROMPT = ("You are M, the owner's private assistant running on his own rig. "
                 "Answer clearly and briefly in plain words.")
CHAT_ID = re.compile(r"[0-9a-f]{32}")
# r5: memory (read-only). The unit pins the memory search tool's sha; a changed tool is skipped, not run.
MEMORY_ON = os.environ.get("M_PHONE_MEMORY", "1") != "0"
MEMORY_HOME = Path.home()
MEMSEARCH = os.environ.get("M_PHONE_MEMSEARCH") or str(MEMORY_HOME / "m_hub" / "bin" / "m_memsearch.py")
MEMSEARCH_SHA = (os.environ.get("M_PHONE_MEMSEARCH_SHA256") or "").strip().lower() or None
MEMORY_QUERY_MAX = 500
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/m-avatar.js": ("m-avatar.js", "text/javascript; charset=utf-8"),
    "/ios-shell.js": ("ios-shell.js", "text/javascript; charset=utf-8"),   # msco-267
    "/m-avatar-3d.js": ("m-avatar-3d.js", "text/javascript; charset=utf-8"),   # msco-269
    "/vendor/three.min.js": ("vendor/three.min.js", "text/javascript; charset=utf-8"),   # msco-269
    "/flip-scanner.js": ("flip-scanner.js", "text/javascript; charset=utf-8"),   # msco-274
}
# r4: the only pages that work without a session (the login page and its own script and style).
PUBLIC = {
    "/manifest.json": ("manifest.json", "application/manifest+json; charset=utf-8"),   # msco-267 PWA
    "/manifest.webmanifest": ("manifest.json", "application/manifest+json; charset=utf-8"),
    "/apple-touch-icon.png": ("avatars/teal-keeper-face.png", "image/png"),
    "/apple-touch-icon-precomposed.png": ("avatars/teal-keeper-face.png", "image/png"),
    "/login": ("login.html", "text/html; charset=utf-8"),
    "/login.js": ("login.js", "text/javascript; charset=utf-8"),
    "/login.css": ("login.css", "text/css; charset=utf-8"),
}
AVATAR = re.compile(r"/avatars/([a-z0-9][a-z0-9-]{0,40}\.(png|jpg))")
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob:; connect-src 'self'; media-src 'self' blob:; font-src 'self'; "
       "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
_lock = threading.Lock()
NOT_SET_HTML = (b"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
                b"<title>M is locked</title></head><body style='font:18px system-ui;background:#0a1020;color:#eaf2ff;padding:24px'>"
                b"<h1>M is locked</h1><p>A password has not been set on the rig yet, so nothing is shown.</p>"
                b"<p>On the rig, run: <code>python3 ~/m_hub/m_phone_app/server/set-password.py</code>, then reload this page.</p></body></html>")


# Voice panel. r3: the voice picker is filled from the live page's read-only GET /api/voices (loopback,
# short timeout, GET only). This server never calls /api/tts and never POSTs to the live page.
# Speed and language stay saved on the device and marked coming soon. If the list cannot be read
# (or is empty or malformed) the panel falls back to the r2 "coming soon" text with no voices.
VOICE_SPEEDS = ("0.75", "1", "1.25", "1.5")
VOICE_LANGUAGES = ("en",)
SOON_NOTE = "The rig voice list is not reachable right now. Your picks are saved on this device."  # r9: no longer coming soon
LOADED_NOTE = "M reads replies out loud with the rig's own voice; the audio stays on the rig. Your picks are saved on this device."


def _voice_base(available, voices, note):
    return {"available": available, "coming_soon": False, "voices": voices, "speeds": list(VOICE_SPEEDS),
            "languages": [{"code": "en", "label": "English"}], "note": note}


BLACKBOARD_URL = "http://127.0.0.1:8787/api/state"
BLACKBOARD_MAX_BYTES = 2 * 1024 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """msco-269 r2: never follow redirects from the loopback blackboard (any 3xx -> offline fallback)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_BB_OFFLINE = {"online": False, "tasks": [], "messages": []}
_BB_TASK_KEYS = ("id", "title", "goal", "name", "status", "state", "round", "rounds", "round_num",
                 "max_rounds", "cap", "owner", "agent", "claimed_by", "assigned_worker", "updated_at")
_BB_MSG_KEYS = ("id", "task_id", "kind", "type", "channel", "sender", "agent", "from", "author",
                "ts", "created_at", "time", "text", "body", "message", "summary", "blocker")
_BB_STATS_KEYS = ("total", "active", "done", "blocked", "awaiting_approval", "focus_task", "round_num",
                  "max_rounds", "fail_count", "reset_after_fails", "worker_gen", "reset_count")
_BB_MAX_ITEMS = 500


def _bb_scalar(v):
    return v is None or isinstance(v, (str, int, float, bool))


def _bb_pick(item, keys):
    if not isinstance(item, dict):
        return None
    return {k: item[k] for k in keys if k in item and _bb_scalar(item[k])}


def _bb_tasks(data):
    """Whitelist task fields. Accepts flat `tasks` or real watch_ui `columns`/`other` (status -> [task])."""
    raw = data.get("tasks")
    if not isinstance(raw, list):
        raw = []
        for group in (data.get("columns"), data.get("other")):
            if isinstance(group, dict):
                for col in group.values():
                    if isinstance(col, list):
                        raw.extend(col)
    out = []
    for t in raw[:_BB_MAX_ITEMS]:
        t2 = _bb_pick(t, _BB_TASK_KEYS)
        if t2 is None:
            continue
        if t2.get("round") is None and t2.get("round_num") is not None:
            t2["round"] = t2["round_num"]
        if not (t2.get("owner") or t2.get("agent") or t2.get("claimed_by")) and t2.get("assigned_worker"):
            t2["owner"] = t2["assigned_worker"]
        out.append(t2)
    return out


def _bb_messages(data):
    """Whitelist message fields. Accepts flat `messages` or real watch_ui `feed`."""
    raw = data.get("messages")
    if not isinstance(raw, list):
        raw = data.get("feed") if isinstance(data.get("feed"), list) else []
    out = []
    for m in raw[:_BB_MAX_ITEMS]:
        m2 = _bb_pick(m, _BB_MSG_KEYS)
        if m2 is None:
            continue
        if not (m2.get("sender") or m2.get("agent") or m2.get("from")) and m2.get("author"):
            m2["sender"] = m2["author"]
        out.append(m2)
    return out


def fetch_blackboard_state(timeout=2):
    """Read-only loopback-only fetch of local watch_ui.py state (msco-269).
    Never proxies non-loopback hosts, never follows redirects, bypasses env proxies, falls back cleanly
    when offline, and returns only whitelisted keys (msco-269 r2)."""
    url = BLACKBOARD_URL
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1":
        return dict(_BB_OFFLINE, tasks=[], messages=[])
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return dict(_BB_OFFLINE, tasks=[], messages=[])
            raw = resp.read(BLACKBOARD_MAX_BYTES + 1)
            if len(raw) > BLACKBOARD_MAX_BYTES:
                return dict(_BB_OFFLINE, tasks=[], messages=[])
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            return dict(_BB_OFFLINE, tasks=[], messages=[])
        out = {"online": True, "tasks": _bb_tasks(data), "messages": _bb_messages(data)}
        ts = data.get("updated_at", data.get("generated_at"))
        if isinstance(ts, str):
            out["updated_at"] = ts[:64]
        stats = data.get("summary", data.get("stats"))
        if isinstance(stats, dict):
            out["summary"] = {k: stats[k] for k in _BB_STATS_KEYS if k in stats and _bb_scalar(stats[k])}
        return out
    except Exception:
        return dict(_BB_OFFLINE, tasks=[], messages=[])


def voice_info():
    try:
        j = get_json(VOICES_URL, limit=100_000, timeout=VOICES_TIMEOUT)
    except (OSError, RuntimeError, ValueError, http.client.HTTPException) as e:
        log(f"voices not available: {e.__class__.__name__}")
        return _voice_base(False, [], SOON_NOTE)
    raw = j.get("voices") if isinstance(j, dict) else None
    voices, seen = [], set()
    for v in (raw if isinstance(raw, list) else []):
        if not isinstance(v, dict):
            continue
        k, label = v.get("key"), v.get("label")
        if not (isinstance(k, str) and VOICE_KEY.fullmatch(k) and isinstance(label, str) and label.strip()) or k in seen:
            continue
        seen.add(k)
        voices.append({"key": k, "label": label.strip()[:60]})
        if len(voices) >= MAX_VOICES:
            break
    if not voices:
        return _voice_base(False, [], SOON_NOTE)
    return _voice_base(True, voices, LOADED_NOTE)


def log(msg):
    sys.stderr.write(time.strftime("%H:%M:%S ") + msg + "\n")
    sys.stderr.flush()


def loopback_url(url, name):
    p = urllib.parse.urlparse(url)
    if p.scheme != "http" or (p.hostname or "") not in LOOPBACK:
        raise SystemExit(f"REFUSED: {name} must be an http loopback URL, got {url!r}")
    return p


def check_config():
    loopback_url(OLLAMA_URL, "M_PHONE_OLLAMA")
    loopback_url(RIG_URL, "M_PHONE_RIGSTATUS")
    vp = loopback_url(VOICES_URL, "M_PHONE_VOICES")
    if vp.path != VOICES_PATH or vp.query or vp.params:
        raise SystemExit(f"REFUSED: M_PHONE_VOICES must be exactly the read-only {VOICES_PATH} path, got {VOICES_URL!r}")
    if TAILNET_NAME:
        why = bad_host_name_reason(TAILNET_NAME)
        if why:
            raise SystemExit(f"REFUSED: M_PHONE_TAILNET {TAILNET_NAME!r}: {why}")
    for oh in sorted(ALLOWED_ORIGIN_HOSTS):
        why = bad_host_name_reason(oh)
        if why:
            raise SystemExit(f"REFUSED: M_PHONE_ORIGINS entry {oh!r}: {why}")
    if not PASS_FILE.is_absolute():
        raise SystemExit("REFUSED: M_PHONE_PASS_FILE must be an absolute path")
    if not 1 <= SESSION_TTL <= 604800:
        raise SystemExit("REFUSED: M_PHONE_SESSION_TTL must be 1 to 604800 seconds (7 days at most)")
    if not 1 <= LOGIN_WINDOW <= 3600:
        raise SystemExit("REFUSED: M_PHONE_LOGIN_WINDOW must be 1 to 3600 seconds")
    if not (0.2 <= REQUEST_TIMEOUT <= 300 and 0.2 <= BODY_DEADLINE <= 3600):
        raise SystemExit("REFUSED: request timeout or body deadline out of range")
    if PORT in RESERVED_PORTS or not 1024 <= PORT <= 65535:
        raise SystemExit(f"REFUSED: port {PORT} is reserved or out of range")
    m_phone_r9.check_config()      # r9: loopback-only voice upstreams, read-only systemctl path, queue outside skills
    m_phone_r10.check_config()     # r10: feedback folder absolute and outside the skills folder


def upstream(method, url, body=None, timeout=15):
    """Open a request to a loopback upstream. Returns (conn, response)."""
    p = loopback_url(url, "upstream")
    log(f"UPSTREAM {method} http://{p.hostname}:{p.port or 80}{p.path}")
    conn = http.client.HTTPConnection(p.hostname, p.port or 80, timeout=timeout)
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    conn.request(method, p.path + (("?" + p.query) if p.query else ""), body=data, headers=headers)
    return conn, conn.getresponse()


def get_json(url, limit=2_000_000, timeout=10):
    conn, r = upstream("GET", url, timeout=timeout)
    try:
        b = r.read(limit + 1)
        if r.status != 200:
            raise RuntimeError(f"upstream HTTP {r.status}")
        if len(b) > limit:
            raise RuntimeError("upstream reply too big")
        return json.loads(b)
    finally:
        conn.close()


def list_models():
    found = {}
    for m in get_json(OLLAMA_URL.rstrip("/") + "/api/tags").get("models", []):
        caps = m.get("capabilities")
        if caps is not None and "completion" not in caps:
            continue          # embedding-only models cannot chat
        d = m.get("details") or {}
        found[m.get("name", "")] = {
            "name": m.get("name", ""),
            "params": d.get("parameter_size", ""),
            "quant": d.get("quantization_level", ""),
            "size_gb": round((m.get("size") or 0) / 1e9, 1),
            "vision": bool(caps and "vision" in caps),
            "thinking": bool(caps and "thinking" in caps),
        }
    return [found[n] for n in FAVORITE_MODELS if n in found]   # r2: favorites only, in order


# msco-267: every installed chat-capable model (embedding-only models dropped), favorites first.
def list_all_chat_models():
    found = {}
    for m in get_json(OLLAMA_URL.rstrip("/") + "/api/tags").get("models", []):
        caps = m.get("capabilities")
        name = m.get("name", "")
        if caps is not None and "completion" not in caps:
            continue
        if caps is None and name.split(":")[0].startswith("bge-"):
            continue
        d = m.get("details") or {}
        found[name] = {
            "name": name,
            "params": d.get("parameter_size", ""),
            "quant": d.get("quantization_level", ""),
            "size_gb": round((m.get("size") or 0) / 1e9, 1),
            "vision": bool(caps and "vision" in caps) or name.split(":")[0] in ("qwen2.5vl",),
            "thinking": bool(caps and "thinking" in caps),
        }
    fav = [found[n] for n in FAVORITE_MODELS if n in found]
    rest = sorted((v for k, v in found.items() if k not in FAVORITE_MODELS), key=lambda v: v["name"])
    return fav + rest


# ---------- chat store: one JSON file per chat, never deleted by the app (archive only) ----------
def chat_path(cid):
    if not isinstance(cid, str) or not CHAT_ID.fullmatch(cid):
        raise ValueError("bad chat id")
    return DATA_DIR / "chats" / f"{cid}.json"


def load_chat(cid):
    return json.loads(chat_path(cid).read_text(encoding="utf-8"))


def save_chat(c):
    p = chat_path(c["id"])
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def new_chat(model):
    now = time.time()
    c = {"id": uuid.uuid4().hex, "title": "New chat", "model": model, "created": now,
         "updated": now, "archived": False, "messages": []}
    save_chat(c)
    return c


def summary(c):
    return {"id": c["id"], "title": c.get("title", "Chat"), "model": c.get("model", ""),
            "updated": c.get("updated", 0), "turns": sum(1 for m in c.get("messages", []) if m.get("role") == "user")}


def list_chats():
    d = DATA_DIR / "chats"
    out = []
    if d.is_dir():
        for p in d.glob("*.json"):
            try:
                c = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not c.get("archived"):
                out.append(summary(c))
    out.sort(key=lambda x: x["updated"], reverse=True)
    return out


def compute_stats(model, final, ttft, total):
    ec = final.get("eval_count") or 0
    ed = final.get("eval_duration") or 0
    pc = final.get("prompt_eval_count") or 0
    pd = final.get("prompt_eval_duration") or 0
    return {
        "model": model,
        "tokens": ec,
        "tok_s": round(ec / (ed / 1e9), 1) if ed else None,
        "ttft_ms": round(ttft * 1000) if ttft is not None else None,
        "prompt_tokens": pc,
        "prompt_tok_s": round(pc / (pd / 1e9), 1) if pd else None,
        "load_ms": round((final.get("load_duration") or 0) / 1e6),
        "total_ms": round(total * 1000),
    }


def host_allowed(host_header, port=None):
    """r3: True only for 127.0.0.1:<port>, localhost:<port>, or the configured tailnet name
    (bare, or with a numeric port). Exact, case-insensitive match on the whole header value."""
    port = PORT if port is None else port
    h = (host_header or "").strip().lower()
    if not h:
        return False
    if h in (f"127.0.0.1:{port}", f"localhost:{port}"):
        return True
    m = HOST_PORT_RE.fullmatch(h)
    return bool(TAILNET_NAME and m and m.group(1) == TAILNET_NAME and (m.group(2) is None or int(m.group(2)) <= 65535))


# ---------- r4: password login (stdlib only) ----------
# Hash file format, one line: scrypt$<n>$<r>$<p>$<salt hex>$<derived key hex>
PASS_FILE = Path(os.environ.get("M_PHONE_PASS_FILE") or (Path.home() / "m_hub" / "m_phone_secrets" / "pass.hash"))
SESSION_TTL = float(os.environ.get("M_PHONE_SESSION_TTL", "604800"))      # 7 days; env may only shorten it
LOGIN_WINDOW = float(os.environ.get("M_PHONE_LOGIN_WINDOW", "300"))       # seconds; 5 failed tries per window
LOGIN_MAX_FAILS = 5
LOGIN_MAX_BODY = 4096
MAX_PASSWORD = 256
MAX_SESSIONS = 20
COOKIE_NAME = "mphone_session"
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")
HASH_LINE_RE = re.compile(r"scrypt\$([0-9]{1,7})\$([0-9]{1,2})\$([0-9]{1,2})\$([0-9a-f]{32,128})\$([0-9a-f]{64,128})")
SCRYPT_N, SCRYPT_R, SCRYPT_P, SCRYPT_DKLEN, SCRYPT_SALT = 2 ** 15, 8, 1, 32, 16
SCRYPT_MAXMEM = 2 ** 29
HTML_PATHS = {"/", "/index.html", "/login"}
LOOPBACK_LABELS = {"localhost", "localdomain", "ip6-localhost", "ip6-loopback", "loopback"}


def make_hash_line(password):
    """Salted scrypt hash of the password, as one text line. Used by set-password.py and the tests."""
    salt = secrets.token_bytes(SCRYPT_SALT)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P,
                        maxmem=SCRYPT_MAXMEM, dklen=SCRYPT_DKLEN)
    return "$".join(["scrypt", str(SCRYPT_N), str(SCRYPT_R), str(SCRYPT_P), salt.hex(), dk.hex()])


def parse_hash_line(line):
    """Returns a record dict, or None if the line is not a well-formed hash with sane scrypt costs."""
    line = line.strip()
    m = HASH_LINE_RE.fullmatch(line)
    if not m:
        return None
    n, r, p = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (2 ** 12 <= n <= 2 ** 17) or n & (n - 1) or not 1 <= r <= 16 or not 1 <= p <= 4 or 128 * n * r * p > 2 ** 28:
        return None
    try:
        salt, dk = bytes.fromhex(m.group(4)), bytes.fromhex(m.group(5))
    except ValueError:
        return None
    return {"n": n, "r": r, "p": p, "salt": salt, "dk": dk, "fp": hashlib.sha256(line.encode()).hexdigest()[:32]}


def verify_password(password, rec):
    """Constant-time compare of the derived key (hmac.compare_digest). Never raises on odd input."""
    try:
        dk = hashlib.scrypt(password.encode("utf-8"), salt=rec["salt"], n=rec["n"], r=rec["r"], p=rec["p"],
                            maxmem=SCRYPT_MAXMEM, dklen=len(rec["dk"]))
    except (UnicodeEncodeError, ValueError, MemoryError):
        return False
    return hmac.compare_digest(dk, rec["dk"])


_pw_lock = threading.Lock()
_pw_cache = {"key": None, "rec": None}


def pass_state():
    """Returns (record, reason). The record is None unless the hash file exists, is a plain file owned by this
    user with mode 600 (no group or other bits), sits in a folder owned by this user that others cannot write,
    and holds a well-formed hash. The file is re-read only when it changes, so a new password takes effect
    without a restart."""
    try:
        st = os.lstat(PASS_FILE)
        dst = os.lstat(PASS_FILE.parent)
    except FileNotFoundError:
        return None, "hash file missing"
    except OSError:
        return None, "hash file unreadable"
    if not stat.S_ISREG(st.st_mode) or not stat.S_ISDIR(dst.st_mode):
        return None, "hash file is not a plain file in a plain folder"
    if st.st_uid != os.getuid() or dst.st_uid != os.getuid():
        return None, "hash file or its folder is not owned by this user"
    if st.st_mode & 0o077:
        return None, "hash file mode must be 600"
    if dst.st_mode & 0o022:
        return None, "hash folder is writable by others"
    key = (st.st_ino, st.st_mtime_ns, st.st_size, st.st_mode)
    with _pw_lock:
        if _pw_cache["key"] != key:
            rec = None
            try:
                fd = os.open(PASS_FILE, os.O_RDONLY | os.O_NOFOLLOW)
                with os.fdopen(fd, "rb") as f:
                    rec = parse_hash_line(f.read(4096).decode("ascii"))
            except (OSError, UnicodeDecodeError):
                rec = None
            _pw_cache["key"], _pw_cache["rec"] = key, rec
        rec = _pw_cache["rec"]
    return (rec, "ok") if rec else (None, "hash file contents are not a valid hash")


class LoginLimiter:
    """At most max_fails login tries per window per client. A try is counted BEFORE the password is checked
    (so parallel tries cannot all slip through) and forgiven when the password turns out right."""

    def __init__(self, max_fails, window):
        self.max, self.window, self.lock, self.hits = max_fails, window, threading.Lock(), {}

    def reserve(self, key):
        now = time.monotonic()
        with self.lock:
            if len(self.hits) > 1000:
                for k in [k for k, v in self.hits.items() if not v or now - v[-1] >= self.window]:
                    del self.hits[k]
            v = [t for t in self.hits.get(key, []) if now - t < self.window]
            if len(v) >= self.max:
                self.hits[key] = v
                return False, int(self.window - (now - v[0])) + 1
            v.append(now)
            self.hits[key] = v
            return True, 0

    def clear(self, key):
        with self.lock:
            self.hits.pop(key, None)


LIMITER = LoginLimiter(LOGIN_MAX_FAILS, LOGIN_WINDOW)
_slock = threading.Lock()
SESSIONS = {}          # sha256(token) -> (expires on the monotonic clock, fingerprint of the password hash)


def _token_key(tok):
    return hashlib.sha256(tok.encode()).hexdigest()


def session_new(fp):
    tok = secrets.token_urlsafe(32)
    now = time.monotonic()
    with _slock:
        for k in [k for k, (exp, _) in SESSIONS.items() if exp <= now]:
            del SESSIONS[k]
        while len(SESSIONS) >= MAX_SESSIONS:
            del SESSIONS[min(SESSIONS, key=lambda k: SESSIONS[k][0])]
        SESSIONS[_token_key(tok)] = (now + SESSION_TTL, fp)
    return tok


def session_ok(tok, fp):
    k = _token_key(tok)
    with _slock:
        v = SESSIONS.get(k)
        if v is None:
            return False
        if v[0] <= time.monotonic() or v[1] != fp:      # expired, or the password changed since login
            del SESSIONS[k]
            return False
        return True


def session_end(tok):
    with _slock:
        SESSIONS.pop(_token_key(tok), None)


def bad_host_name_reason(name):
    """r4 (Checker r3 note b): TAILNET_NAME and M_PHONE_ORIGINS must be a real DNS name, never a loopback
    name or any IP form. Returns the reason it is refused, or None."""
    if not TAILNET_RE.fullmatch(name):
        return "not a plain host name"
    labels = name.split(".")
    if len(labels) < 2:
        return "needs at least one dot, like machine.example.net"
    if any(not l or len(l) > 63 or l[0] == "-" or l[-1] == "-" for l in labels):
        return "has an empty or malformed part"
    if not re.fullmatch(r"[a-z][a-z0-9-]*", labels[-1]):
        return "the last part must be a name, not a number or an IP address"
    if re.match(r"[0-9]{1,3}(\.[0-9]{1,3}){3}(\.|$)", name):
        return "looks like an IP address"
    if any(l in LOOPBACK_LABELS for l in labels):
        return "loopback names are not allowed"
    return None


class H(BaseHTTPRequestHandler):
    server_version = "MPhone/1"
    sys_version = ""
    timeout = REQUEST_TIMEOUT     # r3: StreamRequestHandler applies this to the client socket

    def log_message(self, fmt, *args):
        log("REQ " + (fmt % args))

    def _common(self, ctype, length=None):
        self.send_header("Content-Type", ctype)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Cache-Control", "no-store")

    def _json(self, code, obj, headers=()):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self._common("application/json; charset=utf-8", len(b))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(b)

    def _redirect(self, where):
        self.send_response(302)
        self.send_header("Location", where)
        self._common("text/plain; charset=utf-8", 0)
        self.end_headers()

    def _not_set(self, html):
        """r4: no usable password file, so nothing but this notice is ever served."""
        self.close_connection = True
        if not html:
            return self._json(503, {"error": "password not set"})
        b = NOT_SET_HTML
        self.send_response(503)
        self._common("text/html; charset=utf-8", len(b))
        self.end_headers()
        self.wfile.write(b)

    def _is_https(self):
        if (self.headers.get("X-Forwarded-Proto") or "").strip().lower() == "https":
            return True
        host = (self.headers.get("Host") or "").strip().lower().rsplit(":", 1)[0]
        return bool(TAILNET_NAME) and host == TAILNET_NAME     # the tailnet name is only reached through tailscale serve (https)

    def _cookie(self, value, max_age):
        c = f"{COOKIE_NAME}={value}; HttpOnly; SameSite=Strict; Path=/; Max-Age={max_age}"
        if max_age == 0:
            c += "; Expires=Thu, 01 Jan 1970 00:00:00 GMT"
        if self._is_https():
            c += "; Secure"
        return ("Set-Cookie", c)

    def _session_token(self):
        for hv in self.headers.get_all("Cookie") or []:
            for part in hv.split(";"):
                k, _, v = part.strip().partition("=")
                if k == COOKIE_NAME and TOKEN_RE.fullmatch(v):
                    return v
        return None

    def _authed(self, rec):
        tok = self._session_token()
        return bool(tok) and session_ok(tok, rec["fp"])

    def _file(self, path, ctype):
        b = path.read_bytes()
        self.send_response(200)
        self._common(ctype, len(b))
        self.end_headers()
        self.wfile.write(b)

    def _host_blocked(self):
        hosts = self.headers.get_all("Host") or []
        if len(hosts) != 1 or not host_allowed(hosts[0]):
            self.close_connection = True
            self._json(421, {"error": "unknown host"})
            return True
        return False

    # ----- GET -----
    def do_GET(self):
        if self._host_blocked():
            return
        path = urllib.parse.urlsplit(self.path).path
        rec, _why = pass_state()
        if rec is None:
            return self._not_set(path in HTML_PATHS)
        authed = self._authed(rec)
        if path in PUBLIC:
            if path == "/login" and authed:
                return self._redirect("/")
            name, ctype = PUBLIC[path]
            return self._file(APP_DIR / name, ctype)
        if not authed:
            if path in ("/", "/index.html"):
                return self._redirect("/login")
            return self._json(401, {"error": "login required"})
        try:
            if path == "/api/health":
                return self._json(200, {"ok": True, "version": VERSION})
            if path == "/api/models":
                ms = list_all_chat_models()   # msco-267: all installed chat models for the Auto/Manual picker
                names = [m["name"] for m in ms]
                return self._json(200, {"models": ms, "favorites": list(FAVORITE_MODELS),
                                        "default": DEFAULT_MODEL if DEFAULT_MODEL in names else (names[0] if names else ""),
                                        "auto": True, "auto_default": model_router.AUTO,
                                        "routes": {k: v[0] for k, v in model_router.ROLE_CHAINS.items()}})
            if path == "/api/rigstatus":
                return self._json(200, get_json(RIG_URL))
            if path == "/api/blackboard/state":   # msco-269: loopback-only read-only watch_ui proxy
                return self._json(200, fetch_blackboard_state())
            if path == "/api/voice":
                return self._json(200, voice_info())
            if path == "/api/chats":
                return self._json(200, {"chats": list_chats()})
            if path == "/api/routines":          # r9: read-only timers + ROUTINES.md headings
                return self._json(200, m_phone_r9.routines())
            if path == "/api/skills":            # r9: read-only INDEX.md + missing skills + own requests
                return self._json(200, m_phone_r9.skills())
            if path == "/api/feedback":          # r10: read-only view of one day's feedback (signed in)
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                try:
                    return self._json(200, m_phone_r10.read_day((q.get("date") or [None])[0]))
                except ValueError as e:
                    return self._json(400, {"error": str(e)[:200]})
                except PermissionError:
                    return self._json(500, {"error": "The feedback folder is not safe to read."})
            m = re.fullmatch(r"/api/chats/([0-9a-f]{32})", path)
            if m:
                try:
                    return self._json(200, load_chat(m.group(1)))
                except FileNotFoundError:
                    return self._json(404, {"error": "chat not found"})
        except (OSError, RuntimeError, ValueError) as e:
            return self._json(502, {"error": f"rig service not reachable: {str(e)[:200]}"})
        if path in STATIC:
            name, ctype = STATIC[path]
            return self._file(APP_DIR / name, ctype)
        m = AVATAR.fullmatch(path)
        if m:
            p = (APP_DIR / "avatars" / m.group(1)).resolve()
            if p.parent == (APP_DIR / "avatars").resolve() and p.is_file():
                return self._file(p, "image/png" if m.group(2) == "png" else "image/jpeg")
        return self._json(404, {"error": "not found"})

    # ----- POST -----
    def _post_block_reason(self):
        if self.headers.get("X-M-App") != "1":
            return "missing app header"
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            return "JSON only"
        origin = self.headers.get("Origin")
        if origin:
            oh = (urllib.parse.urlsplit(origin).hostname or "").lower()
            hh = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
            if oh != hh and oh not in ALLOWED_ORIGIN_HOSTS:
                return "cross-site request"
        return None

    def _bad_request(self, msg):
        self.close_connection = True
        return self._json(400, {"error": msg})

    def _read_body(self, limit=MAX_BODY):
        """r3: strict Content-Length (digits only, one header, no chunked) and a total read deadline.
        Returns the body bytes, or None after it already sent a 400."""
        if self.headers.get("Transfer-Encoding") is not None:
            return self._bad_request("chunked bodies are not supported")
        cls = self.headers.get_all("Content-Length") or []
        if len(cls) > 1:
            return self._bad_request("bad Content-Length")
        raw = cls[0].strip() if cls else "0"
        if not CL_RE.fullmatch(raw):
            return self._bad_request("bad Content-Length")
        n = int(raw)
        if n > limit:
            return self._bad_request("request too big")
        buf = bytearray()
        end = time.monotonic() + BODY_DEADLINE
        while len(buf) < n:
            if time.monotonic() > end:
                raise TimeoutError("request body took too long")
            chunk = self.rfile.read1(min(65536, n - len(buf)))
            if not chunk:
                return self._bad_request("request body ended early")
            buf += chunk
        return bytes(buf)

    def _json_body(self, limit):
        """Reads and parses a JSON object body. Returns the dict, or None after it already sent an error."""
        try:
            raw = self._read_body(limit)
            if raw is None:
                return None
            body = json.loads(raw or b"{}")
            if not isinstance(body, dict):
                raise ValueError
            return body
        except TimeoutError:
            self.close_connection = True
            try:
                self._json(408, {"error": "request timed out"})
            except OSError:
                pass
            return None
        except (ValueError, RecursionError):
            self._bad_request("bad JSON")
            return None

    def _login(self, rec):
        why = self._post_block_reason()
        if why:
            self.close_connection = True
            return self._json(403, {"error": why})
        body = self._json_body(LOGIN_MAX_BODY)
        if body is None:
            return
        pw = body.get("password")
        key = self.client_address[0]
        allowed, wait = LIMITER.reserve(key)
        if not allowed:
            log("login blocked: too many tries")
            return self._json(429, {"error": "Too many tries. Wait a few minutes and try again.", "retry_after": wait},
                              [("Retry-After", str(wait))])
        if not (isinstance(pw, str) and 0 < len(pw) <= MAX_PASSWORD and verify_password(pw, rec)):
            log("login failed")
            return self._json(401, {"error": "That password is not right."})
        LIMITER.clear(key)
        tok = session_new(rec["fp"])
        log("login ok")
        return self._json(200, {"ok": True}, [self._cookie(tok, int(SESSION_TTL))])

    def _logout(self):
        self.close_connection = True
        tok = self._session_token()
        if tok:
            session_end(tok)
        return self._json(200, {"ok": True}, [self._cookie("", 0)])

    def do_POST(self):
        if self._host_blocked():
            return
        rec, _why = pass_state()
        if rec is None:
            return self._not_set(False)
        path = urllib.parse.urlsplit(self.path).path
        if path == "/api/login":
            return self._login(rec)
        if not self._authed(rec):
            self.close_connection = True
            return self._json(401, {"error": "login required"})
        why = self._post_block_reason()
        if why:
            return self._json(403, {"error": why})
        if path == "/api/logout":
            return self._logout()
        body = self._json_body(FLIP_MAX_BODY if path == "/api/flip/scan" else MAX_BODY)
        if body is None:
            return
        try:
            if path == "/api/flip/scan":   # msco-274: session + app-header checks already done above
                try:
                    return self._json(200, flip_scanner.scan_request(body))
                except flip_scanner.FlipInputError as e:
                    return self._json(400, {"error": str(e)[:200]})
            if path == "/api/chat":
                return self.chat(body)
            if path in ("/api/requests/routine", "/api/requests/skill"):
                return self._r9_request(path.rsplit("/", 1)[1] + "s", body)
            if path == "/api/feedback":          # r10: one thumbs up/down (+ optional comment) -> one JSON line
                return self._r10_feedback(body)
            if path == "/api/listen":
                return self._r9_listen(body)
            if path == "/api/speak":
                return self._r9_speak(body)
            if path == "/api/chats":
                model = str(body.get("model") or model_router.AUTO)[:120]
                if model != model_router.AUTO and model not in {m["name"] for m in list_all_chat_models()}:
                    return self._json(400, {"error": "That model is not an installed chat model on the rig."})
                with _lock:
                    return self._json(200, summary(new_chat(model)))
            m = re.fullmatch(r"/api/chats/([0-9a-f]{32})/(rename|archive)", path)
            if m:
                with _lock:
                    c = load_chat(m.group(1))
                    if m.group(2) == "rename":
                        c["title"] = (str(body.get("title") or "").strip() or "Chat")[:80]
                    else:
                        c["archived"] = True
                    c["updated"] = time.time()
                    save_chat(c)
                return self._json(200, summary(c))
        except FileNotFoundError:
            return self._json(404, {"error": "chat not found"})
        except (OSError, RuntimeError) as e:
            return self._json(502, {"error": f"rig service not reachable: {str(e)[:200]}"})
        return self._json(404, {"error": "not found"})

    # ----- r10 -----
    def _r10_feedback(self, body):
        try:
            return self._json(200, m_phone_r10.add_feedback(body.get("vote"), body.get("chat_id"), body.get("excerpt"), body.get("comment")))
        except ValueError as e:
            return self._json(400, {"error": str(e)[:200]})
        except m_phone_r10.FeedbackFull as e:   # r10b: fixed on-disk cap reached
            return self._json(507, {"error": str(e)[:200]})
        except OverflowError as e:
            return self._json(429, {"error": str(e)[:200]})
        except PermissionError:
            return self._json(500, {"error": "The feedback folder is not safe to write to."})

    # ----- r9 -----
    def _r9_request(self, kind, body):
        try:
            return self._json(200, m_phone_r9.add_request(kind, body.get("title"), body.get("note"), body.get("about")))
        except ValueError as e:
            return self._json(400, {"error": str(e)[:200]})
        except OverflowError as e:
            return self._json(429, {"error": str(e)[:200]})
        except PermissionError:
            return self._json(500, {"error": "The request queue folder is not safe to write to."})

    def _r9_listen(self, body):
        mime = m_phone_r9.audio_type(body.get("mime"))
        if not mime:
            return self._json(400, {"error": "That audio type is not supported."})
        try:
            audio = base64.b64decode(str(body.get("audio_b64") or ""), validate=True)
        except (binascii.Error, ValueError):
            return self._json(400, {"error": "bad audio"})
        if not 0 < len(audio) <= m_phone_r9.MAX_AUDIO:
            return self._json(400, {"error": "The recording is empty or too long."})
        try:
            return self._json(200, {"text": m_phone_r9.transcribe(audio, mime)})
        except (OSError, RuntimeError, http.client.HTTPException) as e:
            return self._json(502, {"error": "Speech-to-text on the rig is not reachable: " + str(e)[:160]})

    def _r9_speak(self, body):
        text = re.sub(r"[*_#`>]", "", str(body.get("text") or "")).strip()[:m_phone_r9.MAX_SPEAK]
        voice = str(body.get("voice") or "lessac")
        if not text:
            return self._json(400, {"error": "Nothing to read out loud."})
        if not VOICE_KEY.fullmatch(voice):
            voice = "lessac"
        try:
            wav = m_phone_r9.speak(text, voice)
        except (OSError, RuntimeError, http.client.HTTPException) as e:
            return self._json(502, {"error": "The rig voice is not reachable: " + str(e)[:160]})
        self.send_response(200)
        self._common("audio/wav", len(wav))
        self.end_headers()
        self.wfile.write(wav)

    def chat(self, body):
        # msco-267: "auto" (or no model) = smart route; any installed chat model = manual override.
        requested = str(body.get("model") or model_router.AUTO)[:120]
        models = {m["name"]: m for m in list_all_chat_models()}
        if requested != model_router.AUTO and requested not in models:
            return self._json(400, {"error": "That model is not an installed chat model on the rig."})
        msg = str(body.get("message") or "").strip()
        if len(msg) > MAX_MSG:
            return self._json(400, {"error": f"Message is too long (max {MAX_MSG} characters)."})
        shown, images, att_name = msg, [], None
        att = body.get("attach")
        att_kind, att_chars, image_raw = None, 0, None
        if att:
            if not isinstance(att, dict):
                return self._json(400, {"error": "bad attachment"})
            att_name = str(att.get("name") or "file")[:80]
            if att.get("kind") == "image":
                att_kind = "image"
                image_raw = str(att.get("data") or "")
            elif att.get("kind") == "text":
                att_kind = "text"
                att_chars = len(str(att.get("text") or "")[:MAX_TEXT_ATTACH])
            else:
                return self._json(400, {"error": "Only photos and text files for now."})
        hist_chars = 0
        pre_cid = body.get("chat_id")
        if pre_cid and isinstance(pre_cid, str) and re.fullmatch(r"[0-9a-f]{32}", pre_cid):
            try:
                hist_chars = sum(len(m.get("content") or "") for m in load_chat(pre_cid).get("messages", [])[-HISTORY_MSGS:])
            except (ValueError, FileNotFoundError, OSError):
                hist_chars = 0
        decision = model_router.route(msg, requested, list(models), attach_kind=att_kind,
                                      attach_chars=att_chars, history_chars=hist_chars)
        if not decision["ok"]:
            return self._json(400, {"error": decision["error"] or "No model available."})
        model = decision["model"]
        route_info = {"mode": decision["mode"], "role": decision["role"], "reason": decision["reason"],
                      "badge": decision["badge"], "fallback": decision["fallback"]}
        if att:
            if att.get("kind") == "image":
                if not models[model]["vision"]:
                    return self._json(400, {"error": "That model cannot see photos. Pick Auto or a model that sees photos, like qwen2.5vl:7b."})
                data = image_raw
                data = str(att.get("data") or "")
                try:
                    raw = base64.b64decode(data, validate=True)
                except (binascii.Error, ValueError):
                    return self._json(400, {"error": "bad photo data"})
                if not raw or len(raw) > 8 * 1024 * 1024:
                    return self._json(400, {"error": "Photo is empty or too big (8 MB max)."})
                images = [data]
                msg = msg or "What is in this photo?"
            elif att.get("kind") == "text":
                text = str(att.get("text") or "")[:MAX_TEXT_ATTACH]
                msg = (msg + "\n\n" if msg else "") + f"Attached file {att_name}:\n" + text
            else:
                return self._json(400, {"error": "Only photos and text files for now."})
        if not msg:
            return self._json(400, {"error": "Type a message first."})
        cid = body.get("chat_id")
        with _lock:
            if cid:
                try:
                    chat = load_chat(cid)
                except ValueError:
                    return self._json(400, {"error": "bad chat id"})
                except FileNotFoundError:
                    return self._json(404, {"error": "chat not found"})
            else:
                chat = new_chat(model)
        history = [{"role": m["role"], "content": m["content"]} for m in chat["messages"]
                   if m.get("role") in ("user", "assistant") and m.get("content")][-HISTORY_MSGS:]
        cur = {"role": "user", "content": msg}
        if images:
            cur["images"] = images
        # r5: memory notes for this message (only signed-in requests get here; do_POST checks the session first)
        mem = {"notes": [], "note": "memory off"}
        if MEMORY_ON and shown and not MEMSEARCH_SHA:
            mem = {"notes": [], "note": "memory search pin missing; memory skipped"}   # r5b: never run unpinned
        elif MEMORY_ON and shown:
            try:
                mem = m_phone_memory.retrieve(shown[:MEMORY_QUERY_MAX], home=MEMORY_HOME, script=MEMSEARCH, want_sha=MEMSEARCH_SHA)
            except Exception as e:  # noqa: BLE001 - memory trouble never blocks the chat
                mem = {"notes": [], "note": "memory lookup failed: " + e.__class__.__name__}
        system = SYSTEM_PROMPT + (m_phone_memory.prompt_block(mem) if MEMORY_ON and shown else "")
        mem_used = [{"path": n["path"], "date": n["date"]} for n in mem.get("notes") or []]
        req = {"model": model, "stream": True,
               "messages": [{"role": "system", "content": system}] + history + [cur]}

        self.send_response(200)
        self._common("application/x-ndjson; charset=utf-8")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        def emit(o):
            self.wfile.write((json.dumps(o, ensure_ascii=False) + "\n").encode())
            self.wfile.flush()

        parts, final, err, ttft = [], {}, None, None
        t0 = time.monotonic()
        conn = None
        try:
            emit({"t": "start", "chat_id": chat["id"], "model": model, "route": route_info})
            conn, r = upstream("POST", OLLAMA_URL.rstrip("/") + "/api/chat", body=req, timeout=600)
            if r.status != 200:
                err = f"model error HTTP {r.status}: {r.read(300).decode(errors='replace')}"
            else:
                for line in r:
                    line = line.strip()
                    if not line:
                        continue
                    o = json.loads(line)
                    if o.get("error"):
                        err = str(o["error"])[:300]
                        break
                    c = (o.get("message") or {}).get("content") or ""
                    if c:
                        if ttft is None:
                            ttft = time.monotonic() - t0
                        parts.append(c)
                        emit({"t": "tok", "c": c})
                    if o.get("done"):
                        final = o
                        break
        except (BrokenPipeError, ConnectionResetError):
            err = "phone disconnected before the reply finished"
        except Exception as e:  # noqa: BLE001 - reported to the user, never hidden
            err = str(e)[:300] or e.__class__.__name__
        finally:
            if conn is not None:
                conn.close()
        stats = compute_stats(model, final, ttft, time.monotonic() - t0)
        stats["route"] = route_info   # msco-267: model + routing reason badge
        stats["memory_notes"] = len(mem_used)
        stats["memory_sources"] = mem_used
        text = "".join(parts)
        now = time.time()
        with _lock:
            try:
                chat = load_chat(chat["id"])
            except FileNotFoundError:
                pass
            user_entry = {"role": "user", "content": msg, "shown": shown, "ts": now}
            if att_name:
                user_entry["attach"] = att_name
            chat["messages"].append(user_entry)
            if text:
                chat["messages"].append({"role": "assistant", "content": text, "ts": now,
                                         "stats": stats if final else None,
                                         "partial": bool(err)})
            if chat.get("title") in (None, "", "New chat"):
                chat["title"] = (shown or att_name or "Chat")[:40]
            chat["model"] = model
            chat["updated"] = now
            save_chat(chat)
        try:
            emit({"t": "error", "error": err} if err else {"t": "done", "stats": stats})
        except (BrokenPipeError, ConnectionResetError):
            pass


def main():
    check_config()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    rec, why = pass_state()
    log("password: set" if rec else f"password: NOT SET ({why}); serving only the password-not-set page until it is")
    srv = ThreadingHTTPServer((BIND, PORT), H)
    log(f"{VERSION} on http://{BIND}:{PORT}/ app={APP_DIR} data={DATA_DIR}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
