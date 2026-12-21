#!/usr/bin/env python3
"""M Screen v2 extensions (Phase 4, m-screen-v2-1219-r1).

Stdlib-only helper module for the Grok-Bot-style unified M Screen:
  - /api/status: compact live status pill + systems/rig health
  - /api/skills (+ /<slug>, /<slug>/toggle, /<slug>/draft): browse, inspect,
    toggle in staged config, and stage skill edit drafts (NEVER edits live skills)
  - /api/tools: safe read-only AST inspection of tools/registry.py & sibling files
  - /api/approvals (+ /<id>/approve|reject|undo): m-approval-item/1 store with
    strict Checker PASS gate (HTTP 403/409 refusal when checker_status != "pass")
    and append-only JSONL audit log
  - /api/grok_handoff: queues valid m-grok-handoff/1 JSON packets into staged outbox
"""
import ast
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import uuid
from pathlib import Path

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
HOME = Path.home()

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$")
ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$")
CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
VALID_KINDS = ("selffix", "skill_draft", "tool_edit", "relay_action")
VALID_CHECKER_STATES = ("pass", "pending", "fail")
MAX_SKILL_DOC_BYTES = 64 * 1024
MAX_DRAFT_BYTES = 64 * 1024
MAX_DIFF_CHARS = 32 * 1024

_lock = threading.Lock()
_audit_lock = threading.Lock()


def _now_iso():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _clean_text(val, max_len=500, multiline=False):
    s = str(val or "")
    s = CTRL_RE.sub("", s)
    if not multiline:
        s = re.sub(r"[\r\n\u0085\u2028\u2029]+", " ", s).strip()
    else:
        s = s.replace("\r\n", "\n").replace("\r", "\n")
    return s[:max_len]


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _data_dir() -> Path:
    return Path(os.environ.get("M_PHONE_DATA_DIR") or (HOME / "m_hub" / "m_phone_app_data")).resolve()


def _skills_dir() -> Path:
    return Path(os.environ.get("M_PHONE_SKILLS_DIR") or (HOME / "m_hub" / "skills")).resolve()


def _tools_dir() -> Path:
    return Path(os.environ.get("M_SCREEN_TOOLS_DIR") or (HOME / "m_hub" / "tools")).resolve()


def _approvals_dir() -> Path:
    return Path(os.environ.get("M_SCREEN_APPROVALS_DIR") or (_data_dir() / "approvals")).resolve()


def _audit_log_path() -> Path:
    return Path(os.environ.get("M_SCREEN_APPROVAL_AUDIT_LOG") or (_data_dir() / "approval_audit.jsonl")).resolve()


def _skills_config_path() -> Path:
    return Path(os.environ.get("M_SCREEN_SKILLS_CONFIG") or (_data_dir() / "skills_config.json")).resolve()


def _skill_drafts_dir() -> Path:
    return Path(os.environ.get("M_SCREEN_SKILL_DRAFTS_DIR") or (_data_dir() / "skill_drafts")).resolve()


def _grok_outbox_dir() -> Path:
    return Path(os.environ.get("M_SCREEN_GROK_OUTBOX_DIR") or (_data_dir() / "grok_outbox" / "pending")).resolve()


def _missing_file() -> Path:
    return Path(os.environ.get("M_SCREEN_MISSING_SKILLS") or (HERE / "missing_skills.json")).resolve()


def _atomic_write_json(path: Path, payload: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def _append_audit(entry: dict):
    log_path = _audit_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(entry, sort_keys=False) + "\n"
    with _audit_lock:
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(line)


# ---------------- Skills (browse, inspect, staged toggle, staged draft) ----------------

def _load_skills_config() -> dict:
    p = _skills_config_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("disabled"), list):
            return {"disabled": sorted({str(x) for x in data["disabled"] if SLUG_RE.match(str(x))}),
                    "updated_at": data.get("updated_at")}
    except (OSError, ValueError):
        pass
    return {"disabled": [], "updated_at": None}


def _save_skills_config(disabled_set: set):
    payload = {
        "schema": "m-skills-config/1",
        "staged_only": True,
        "updated_at": _now_iso(),
        "disabled": sorted(s for s in disabled_set if SLUG_RE.match(s)),
    }
    _atomic_write_json(_skills_config_path(), payload)
    return payload


def _parse_index_md(skills_dir: Path) -> list:
    idx = skills_dir / "INDEX.md"
    if not idx.is_file() or idx.is_symlink() or not _inside(idx, skills_dir):
        return []
    text = idx.read_text(encoding="utf-8", errors="replace")[:262144]
    out = []
    seen = set()
    bt = chr(96)
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("|"):
            continue
        cells = [c.strip().strip(bt) for c in s.strip("|").split("|")]
        if len(cells) < 2:
            continue
        raw_name = cells[0].strip()
        if not raw_name or raw_name.lower() in ("skill", "name") or set(raw_name) <= set("-: "):
            continue
        slug = re.sub(r"[^a-z0-9._-]+", "-", raw_name.lower()).strip("-")
        if not slug or slug in seen:
            continue
        seen.add(slug)
        when = cells[1].strip()
        is_draft = "(DRAFT" in when.upper() or (len(cells) > 2 and "DRAFT" in cells[2].upper())
        clean_when = re.sub(r"\s*\(DRAFT[^)]*\)", "", when, flags=re.I).strip()
        folder_doc = skills_dir / slug / "SKILL.md"
        flat_doc = skills_dir / f"{slug}.md"
        layout = "folder" if folder_doc.is_file() else ("flat" if flat_doc.is_file() else "index_only")
        out.append({
            "slug": slug,
            "name": raw_name[:80],
            "when": clean_when[:300],
            "draft": is_draft,
            "layout": layout,
            "has_doc": layout in ("folder", "flat"),
        })
        if len(out) >= 300:
            break
    return out


def _load_registry_json(skills_dir: Path) -> list:
    reg = skills_dir / "registry.json"
    if not reg.is_file() or reg.is_symlink() or not _inside(reg, skills_dir):
        return []
    try:
        data = json.loads(reg.read_text(encoding="utf-8")[:524288])
    except (OSError, ValueError):
        return []
    items = data.get("skills") if isinstance(data, dict) else (data if isinstance(data, list) else [])
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        slug = str(item.get("slug") or item.get("name") or "").strip().lower()
        if not SLUG_RE.match(slug):
            continue
        out.append({
            "slug": slug,
            "name": _clean_text(item.get("name") or slug, 80),
            "when": _clean_text(item.get("when") or item.get("description") or "", 300),
            "draft": bool(item.get("draft", False)),
            "layout": _clean_text(item.get("layout") or "folder", 20),
            "has_doc": bool(item.get("has_doc", True)),
        })
    return out


def _list_staged_skill_drafts() -> list:
    d = _skill_drafts_dir()
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.glob("*.json"), reverse=True)[:50]:
        if p.is_symlink():
            continue
        try:
            j = json.loads(p.read_text(encoding="utf-8")[:MAX_DRAFT_BYTES])
            out.append({
                "file": p.name,
                "slug": j.get("slug", ""),
                "title": j.get("title", p.stem),
                "reason": j.get("reason", ""),
                "created_at": j.get("created_at", ""),
                "sha256": j.get("sha256", ""),
                "status": j.get("status", "staged_draft"),
            })
        except (OSError, ValueError):
            continue
    return out


def list_skills_v2(legacy_requests=None) -> dict:
    sdir = _skills_dir()
    cfg = _load_skills_config()
    disabled = set(cfg["disabled"])
    err = None
    try:
        items = _load_registry_json(sdir) or _parse_index_md(sdir)
        seen = {s["slug"] for s in items}
        if sdir.is_dir():
            for child in sorted(sdir.iterdir()):
                if child.is_symlink() or not child.is_dir():
                    continue
                slug = child.name.lower()
                if slug in seen or not SLUG_RE.match(slug):
                    continue
                if (child / "SKILL.md").is_file() and not (child / "SKILL.md").is_symlink():
                    items.append({
                        "slug": slug,
                        "name": slug,
                        "when": "Folder skill (SKILL.md)",
                        "draft": False,
                        "layout": "folder",
                        "has_doc": True,
                    })
                    seen.add(slug)
    except OSError as e:
        items = []
        err = f"Could not read skills directory ({e.__class__.__name__})."

    for s in items:
        s["enabled"] = s["slug"] not in disabled

    missing = []
    resolved = []
    missing_source = None
    try:
        mdata = json.loads(_missing_file().read_text(encoding="utf-8"))
        missing_source = mdata.get("source")
        names_blob = " ".join(s["name"].lower() for s in items)
        for m in mdata.get("missing", []):
            keys = [str(k).lower() for k in m.get("index_keys", [])]
            if any(k in names_blob for k in keys):
                continue
            missing.append({
                "name": _clean_text(m.get("name"), 80),
                "why": _clean_text(m.get("why"), 300),
                "status": _clean_text(m.get("status") or "not started", 40),
            })
        for r in mdata.get("resolved", []):
            resolved.append({
                "name": _clean_text(r.get("name"), 80),
                "status": _clean_text(r.get("status") or "live", 40),
                "live_path": _clean_text(r.get("live_path"), 120),
                "resolved_note": _clean_text(r.get("resolved_note"), 300),
            })
    except (OSError, ValueError):
        pass

    return {
        "installed": items,
        "missing": missing,
        "resolved": resolved,
        "missing_source": missing_source,
        "requests": legacy_requests if legacy_requests is not None else [],
        "drafts": _list_staged_skill_drafts(),
        "config_staged": True,
        "live_skills_read_only": True,
        "error": err,
    }


def read_skill_doc(slug: str) -> tuple:
    if not SLUG_RE.match(slug or ""):
        return 400, {"ok": False, "error": "Invalid skill slug."}
    sdir = _skills_dir()
    candidates = [sdir / slug / "SKILL.md", sdir / f"{slug}.md"]
    for p in candidates:
        if p.is_symlink():
            return 400, {"ok": False, "error": "Symlinked skill files are not allowed."}
        if p.is_file() and _inside(p, sdir):
            raw = p.read_bytes()[:MAX_SKILL_DOC_BYTES]
            text = raw.decode("utf-8", errors="replace")
            cfg = _load_skills_config()
            return 200, {
                "ok": True,
                "slug": slug,
                "layout": "folder" if p.name == "SKILL.md" else "flat",
                "enabled": slug not in set(cfg["disabled"]),
                "content": text,
                "truncated": p.stat().st_size > MAX_SKILL_DOC_BYTES,
            }
    return 404, {"ok": False, "error": f"Skill document not found for '{slug}'."}


def toggle_skill(slug: str, enabled) -> tuple:
    if not SLUG_RE.match(slug or ""):
        return 400, {"ok": False, "error": "Invalid skill slug."}
    if not isinstance(enabled, bool):
        return 400, {"ok": False, "error": "Field 'enabled' must be a boolean."}
    with _lock:
        cfg = _load_skills_config()
        disabled = set(cfg["disabled"])
        if enabled:
            disabled.discard(slug)
        else:
            disabled.add(slug)
        saved = _save_skills_config(disabled)
    return 200, {
        "ok": True,
        "slug": slug,
        "enabled": enabled,
        "staged_config": True,
        "updated_at": saved["updated_at"],
    }


def stage_skill_draft(slug: str, body: dict) -> tuple:
    if not SLUG_RE.match(slug or ""):
        return 400, {"ok": False, "error": "Invalid skill slug."}
    content = _clean_text(body.get("content", ""), MAX_DRAFT_BYTES, multiline=True).strip()
    if not content:
        return 400, {"ok": False, "error": "Proposed skill content is required."}
    title = _clean_text(body.get("title") or f"Edit {slug}", 120)
    reason = _clean_text(body.get("reason") or "", 400)
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
    short = uuid.uuid4().hex[:6]
    fname = f"draft-{slug}-{ts}-{short}.json"
    sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
    payload = {
        "schema": "m-skill-draft/1",
        "slug": slug,
        "title": title,
        "reason": reason,
        "created_at": _now_iso(),
        "status": "staged_draft",
        "checker_status": "pending",
        "sha256": sha,
        "content": content,
    }
    ddir = _skill_drafts_dir()
    ddir.mkdir(parents=True, exist_ok=True)
    target = ddir / fname
    if not _inside(target, ddir):
        return 400, {"ok": False, "error": "Invalid draft destination."}
    _atomic_write_json(target, payload)
    return 200, {
        "ok": True,
        "slug": slug,
        "file": fname,
        "sha256": sha,
        "status": "staged_draft",
        "live_unchanged": True,
    }


# ---------------- Tools (safe AST inspection of tools/registry.py & siblings) ----------------

def _str_const(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _parse_register_calls(py_path: Path) -> list:
    try:
        src = py_path.read_text(encoding="utf-8", errors="replace")[:262144]
        tree = ast.parse(src, filename=py_path.name)
    except (OSError, SyntaxError):
        return []
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        is_reg = (isinstance(fn, ast.Name) and fn.id == "register") or (
            isinstance(fn, ast.Attribute) and fn.attr == "register"
        )
        if not is_reg:
            continue
        kw = {k.arg: k.value for k in node.keywords if k.arg}
        name = _str_const(node.args[0]) if len(node.args) >= 1 else _str_const(kw.get("name"))
        desc = _str_const(node.args[1]) if len(node.args) >= 2 else _str_const(kw.get("description"))
        kind = _str_const(kw.get("kind")) or (_str_const(node.args[4]) if len(node.args) >= 5 else "read")
        if not name:
            continue
        kind = "act" if kind == "act" else "read"
        found.append({
            "name": _clean_text(name, 80),
            "description": _clean_text(desc or "", 300),
            "kind": kind,
            "needs_confirm": kind == "act",
            "safety": "ACT · confirm required" if kind == "act" else "READ · runs directly",
            "source": py_path.name,
        })
    return found


def list_tools_v2() -> dict:
    tdir = _tools_dir()
    tools = []
    seen = set()
    err = None
    if not tdir.is_dir():
        err = "Tools directory not found."
    else:
        for p in sorted(tdir.glob("*.py")):
            if p.is_symlink() or not _inside(p, tdir):
                continue
            for t in _parse_register_calls(p):
                if t["name"] not in seen:
                    seen.add(t["name"])
                    tools.append(t)
    read_count = sum(1 for t in tools if t["kind"] == "read")
    act_count = sum(1 for t in tools if t["kind"] == "act")
    return {
        "tools": tools,
        "read_count": read_count,
        "act_count": act_count,
        "total": len(tools),
        "registry_found": (tdir / "registry.py").is_file(),
        "read_only": True,
        "error": err,
    }


# ---------------- Self-Fix & Pending Approvals (m-approval-item/1) ----------------

def _approval_path(item_id: str) -> Path:
    return _approvals_dir() / f"{item_id}.json"


def _normalize_approval(raw: dict, fallback_id: str) -> dict:
    item_id = str(raw.get("id") or fallback_id)
    kind = str(raw.get("kind") or "selffix")
    if kind not in VALID_KINDS:
        kind = "selffix"
    checker_status = str(raw.get("checker_status") or "pending")
    if checker_status not in VALID_CHECKER_STATES:
        checker_status = "pending"
    return {
        "schema": str(raw.get("schema") or "m-approval-item/1"),
        "id": item_id,
        "title": _clean_text(raw.get("title") or item_id, 160),
        "kind": kind,
        "checker_status": checker_status,
        "checker_note": _clean_text(raw.get("checker_note") or "", 400),
        "summary": _clean_text(raw.get("summary") or "", 500),
        "staged_path": _clean_text(raw.get("staged_path") or "", 200),
        "diff": _clean_text(raw.get("diff") or "", MAX_DIFF_CHARS, multiline=True),
        "status": _clean_text(raw.get("status") or "pending", 32),
        "created_at": _clean_text(raw.get("created_at") or "", 40),
        "decided_at": _clean_text(raw.get("decided_at") or "", 40),
        "can_approve": checker_status == "pass" and str(raw.get("status") or "pending") in ("pending", "undone"),
        "history": raw.get("history") if isinstance(raw.get("history"), list) else [],
    }


def list_approvals() -> dict:
    adir = _approvals_dir()
    items = []
    if adir.is_dir():
        for p in sorted(adir.glob("*.json")):
            if p.is_symlink() or not _inside(p, adir):
                continue
            try:
                raw = json.loads(p.read_text(encoding="utf-8")[:131072])
                if not isinstance(raw, dict):
                    continue
                if raw.get("schema") and raw.get("schema") != "m-approval-item/1":
                    continue
                items.append(_normalize_approval(raw, p.stem))
            except (OSError, ValueError):
                continue
    items.sort(key=lambda x: (x["status"] != "pending", x["created_at"]), reverse=False)
    pending_count = sum(1 for x in items if x["status"] == "pending")
    pass_count = sum(1 for x in items if x["status"] == "pending" and x["checker_status"] == "pass")
    fail_count = sum(1 for x in items if x["checker_status"] == "fail")
    return {
        "schema": "m-approval-list/1",
        "items": items,
        "total": len(items),
        "pending_count": pending_count,
        "pass_count": pass_count,
        "fail_count": fail_count,
        "checker_gate_enforced": True,
    }


def decide_approval(item_id: str, action: str, note: str = "") -> tuple:
    if not ID_RE.match(item_id or ""):
        return 400, {"ok": False, "error": "Invalid approval item id."}
    if action not in ("approve", "reject", "undo"):
        return 400, {"ok": False, "error": "Unsupported approval action."}
    adir = _approvals_dir()
    p = _approval_path(item_id)
    if p.is_symlink() or not _inside(p, adir) or not p.is_file():
        return 404, {"ok": False, "error": f"Approval item '{item_id}' not found."}
    clean_note = _clean_text(note, 400)
    ts = _now_iso()

    with _lock:
        try:
            raw = json.loads(p.read_text(encoding="utf-8")[:131072])
        except (OSError, ValueError):
            return 500, {"ok": False, "error": "Approval item file is unreadable."}
        if not isinstance(raw, dict):
            return 400, {"ok": False, "error": "Invalid approval item payload."}

        checker_status = raw.get("checker_status")
        if action == "approve":
            # STRICT CHECKER GATE: exact string match "pass" only — zero bypass!
            if checker_status != "pass":
                code = 403 if checker_status == "fail" else 409
                msg = (
                    "Approval blocked: Checker status is 'fail'."
                    if checker_status == "fail"
                    else f"Approval blocked: Checker PASS is required (current checker_status='{checker_status}')."
                )
                _append_audit({
                    "ts": ts,
                    "item_id": item_id,
                    "action": "approve",
                    "outcome": "blocked",
                    "http_status": code,
                    "checker_status": str(checker_status),
                    "reason": msg,
                })
                return code, {
                    "ok": False,
                    "error": msg,
                    "item_id": item_id,
                    "checker_status": str(checker_status),
                    "checker_gate_enforced": True,
                }
            new_status = "approved"
        elif action == "reject":
            new_status = "rejected"
        else:
            new_status = "undone"

        raw["status"] = new_status
        raw["decided_at"] = ts
        hist = raw.get("history") if isinstance(raw.get("history"), list) else []
        hist.append({"ts": ts, "action": action, "status": new_status, "note": clean_note})
        raw["history"] = hist[-25:]
        _atomic_write_json(p, raw)

    audit_entry = {
        "ts": ts,
        "item_id": item_id,
        "kind": raw.get("kind", "selffix"),
        "action": action,
        "outcome": new_status,
        "checker_status": str(checker_status),
        "note": clean_note,
    }
    _append_audit(audit_entry)
    return 200, {
        "ok": True,
        "item": _normalize_approval(raw, item_id),
        "audit": audit_entry,
    }


# ---------------- Grok Handoff (m-grok-handoff/1) ----------------

def queue_grok_handoff(body: dict) -> tuple:
    title = _clean_text(body.get("title") or "", 140)
    goal = _clean_text(body.get("goal") or body.get("prompt") or "", 2000, multiline=True).strip()
    if not goal:
        return 400, {"ok": False, "error": "Field 'goal' is required to queue a Grok handoff."}
    if not title:
        title = goal.splitlines()[0][:80]
    priority = _clean_text(body.get("priority") or "normal", 20).lower()
    if priority not in ("low", "normal", "high", "urgent"):
        priority = "normal"
    error_text = _clean_text(body.get("error_text") or "", 2000, multiline=True)
    context = _clean_text(body.get("context") or "", 2000, multiline=True)
    raw_paths = body.get("paths")
    paths = []
    if isinstance(raw_paths, list):
        for item in raw_paths[:20]:
            s = _clean_text(item, 200)
            if s:
                paths.append(s)
    elif isinstance(raw_paths, str) and raw_paths.strip():
        for line in raw_paths.splitlines()[:20]:
            s = _clean_text(line, 200)
            if s:
                paths.append(s)

    ts_compact = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
    pkt_id = f"gh-{ts_compact}-{uuid.uuid4().hex[:6]}"
    packet = {
        "schema": "m-grok-handoff/1",
        "id": pkt_id,
        "created_at": _now_iso(),
        "source": "m-screen-v2",
        "priority": priority,
        "title": title,
        "goal": goal,
        "grounding": {
            "error_text": error_text,
            "paths": paths,
            "context": context,
        },
        "status": "pending",
    }
    odir = _grok_outbox_dir()
    odir.mkdir(parents=True, exist_ok=True)
    fname = f"{pkt_id}.json"
    target = odir / fname
    if not _inside(target, odir):
        return 400, {"ok": False, "error": "Invalid outbox path."}
    _atomic_write_json(target, packet)
    return 200, {
        "ok": True,
        "id": pkt_id,
        "file": fname,
        "packet": packet,
    }


# ---------------- Live Status Pill + Systems Health ----------------

def _failed_systemd_units() -> tuple:
    if os.environ.get("M_SCREEN_DISABLE_SYSTEMCTL") == "1":
        raw = os.environ.get("M_SCREEN_MOCK_FAILED_UNITS", "").strip()
        units = [u.strip() for u in raw.split(",") if u.strip()]
        return units, None
    try:
        r = subprocess.run(
            ["systemctl", "--user", "list-units", "--state=failed", "--no-legend", "--plain"],
            capture_output=True, text=True, timeout=3, check=False,
        )
        if r.returncode != 0:
            return [], "systemctl unavailable"
        units = []
        for line in r.stdout.splitlines():
            parts = line.split()
            if parts:
                units.append(parts[0])
        return units, None
    except (OSError, subprocess.SubprocessError) as e:
        return [], e.__class__.__name__


def get_status_payload(rig_info=None) -> dict:
    failed_units, sys_err = _failed_systemd_units()
    approvals = list_approvals()
    failed_count = len(failed_units)
    pending_count = approvals["pending_count"]
    pass_count = approvals["pass_count"]

    if failed_count > 0:
        state = "degraded"
        unit_word = "unit" if failed_count == 1 else "units"
        label = f"Degraded · {failed_count} failed {unit_word}"
    elif pending_count > 0:
        state = "active"
        item_word = "item" if pending_count == 1 else "items"
        label = f"Healthy · {pending_count} waiting"
    else:
        state = "healthy"
        label = "Healthy"

    return {
        "schema": "m-screen-status/1",
        "ts": _now_iso(),
        "state": state,
        "label": label,
        "failed_count": failed_count,
        "failed_units": failed_units,
        "systemd_note": sys_err,
        "pending_approvals": pending_count,
        "pass_approvals": pass_count,
        "rig": rig_info if isinstance(rig_info, dict) else {},
    }


# --- m-qr-inspect-1220 BEGIN (POST /api/security/qr_inspect) ---
import qr_inspect  # staged module copied beside the server


def qr_inspect_route(body: dict) -> tuple:
    """POST /api/security/qr_inspect -> (status, payload). Read-only; no files written."""
    return qr_inspect.handle_request(body)
# --- m-qr-inspect-1220 END ---
