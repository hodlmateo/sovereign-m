#!/usr/bin/env python3
"""M Screen v2 staged server (Phase 4, m-screen-v2-1219-r1).

Builds cleanly on m_phone_server.py (inheriting its 127.0.0.1-only bind, Host
allow-list, Origin check, scrypt password auth, timeouts, CSP, chat, voice,
memory, feedback, and routines) and adds the unified M Screen v2 API:
  - GET  /api/status
  - GET  /api/skills                  (v2: enabled state, drafts, updated missing_skills)
  - GET  /api/skills/<slug>           (read-only SKILL.md / <slug>.md inspection)
  - POST /api/skills/<slug>/toggle    (staged skills_config.json only)
  - POST /api/skills/<slug>/draft     (staged skill_drafts/ only)
  - GET  /api/tools                   (read-only AST listing from tools/registry.py)
  - GET  /api/approvals               (m-approval-item/1 list)
  - POST /api/approvals/<id>/approve  (Checker PASS enforced: 403/409 otherwise)
  - POST /api/approvals/<id>/reject
  - POST /api/approvals/<id>/undo
  - POST /api/grok_handoff            (writes m-grok-handoff/1 packet to staged outbox)

Stdlib only. Never modifies live skills, live services, or live outbox unless
explicitly configured.
"""
import os
import re
import sys
import urllib.parse
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import m_phone_r9  # noqa: E402
import m_phone_server  # noqa: E402
import m_screen_v2_ext as v2  # noqa: E402

VERSION = "m-screen-v2-1219-r1"

SKILL_DOC_RE = re.compile(r"^/api/skills/([a-z0-9][a-z0-9._-]{0,79})$")
SKILL_ACT_RE = re.compile(r"^/api/skills/([a-z0-9][a-z0-9._-]{0,79})/(toggle|draft)$")
APPROVAL_ACT_RE = re.compile(r"^/api/approvals/([a-zA-Z0-9][a-zA-Z0-9._-]{0,79})/(approve|reject|undo)$")


class ScreenV2Handler(m_phone_server.H):
    def do_GET(self):
        if self._host_blocked():
            return
        path = urllib.parse.urlsplit(self.path).path
        if path in (
            "/api/status",
            "/api/skills",
            "/api/tools",
            "/api/approvals",
        ) or path.startswith("/api/skills/"):
            rec, _why = m_phone_server.pass_state()
            if rec is None:
                return self._not_set(False)
            if not self._authed(rec):
                return self._json(401, {"error": "Sign in first."})
            if path == "/api/status":
                rig = {}
                if os.environ.get("M_SCREEN_DISABLE_SYSTEMCTL") != "1":
                    try:
                        rig = m_phone_server.get_json(m_phone_server.RIG_URL, timeout=2)
                    except Exception:
                        rig = {}
                return self._json(200, v2.get_status_payload(rig_info=rig))
            if path == "/api/skills":
                reqs = []
                try:
                    reqs = m_phone_r9.list_requests("skills")
                except Exception:
                    reqs = []
                return self._json(200, v2.list_skills_v2(legacy_requests=reqs))
            if path == "/api/tools":
                return self._json(200, v2.list_tools_v2())
            if path == "/api/approvals":
                return self._json(200, v2.list_approvals())
            m = SKILL_DOC_RE.match(path)
            if m:
                code, payload = v2.read_skill_doc(m.group(1))
                return self._json(code, payload)
            return self._json(400, {"error": "Invalid skill path."})
        return super().do_GET()

    def do_POST(self):
        if self._host_blocked():
            return
        path = urllib.parse.urlsplit(self.path).path
        is_v2 = (
            path == "/api/grok_handoff"
            or path == "/api/security/qr_inspect"  # m-qr-inspect-1220
            or path.startswith("/api/skills/")
            or path.startswith("/api/approvals/")
        )
        if not is_v2:
            return super().do_POST()

        rec, _why = m_phone_server.pass_state()
        if rec is None:
            return self._not_set(False)
        if not self._authed(rec):
            return self._json(401, {"error": "Sign in first."})
        reason = self._post_block_reason()
        if reason:
            return self._json(403, {"error": reason})
        body = self._json_body(131072)
        if body is None:
            return

        if path == "/api/grok_handoff":
            code, payload = v2.queue_grok_handoff(body)
            return self._json(code, payload)

        if path == "/api/security/qr_inspect":  # m-qr-inspect-1220: same auth/_post_block_reason checks as other v2 POSTs
            code, payload = v2.qr_inspect_route(body)
            return self._json(code, payload)

        ms = SKILL_ACT_RE.match(path)
        if ms:
            slug, action = ms.group(1), ms.group(2)
            if action == "toggle":
                code, payload = v2.toggle_skill(slug, body.get("enabled"))
                return self._json(code, payload)
            code, payload = v2.stage_skill_draft(slug, body)
            return self._json(code, payload)

        ma = APPROVAL_ACT_RE.match(path)
        if ma:
            item_id, action = ma.group(1), ma.group(2)
            code, payload = v2.decide_approval(item_id, action, note=body.get("note", ""))
            return self._json(code, payload)

        return self._json(404, {"error": "Not found."})


def create_server(bind="127.0.0.1", port=None):
    if port is None:
        port = int(os.environ.get("M_PHONE_PORT", "8481"))
    m_phone_server.DATA_DIR.mkdir(parents=True, exist_ok=True)
    srv = ThreadingHTTPServer((bind, port), ScreenV2Handler)
    m_phone_server.PORT = srv.server_address[1]
    return srv


def main():
    srv = create_server()
    host, actual_port = srv.server_address[:2]
    m_phone_server.log(f"{VERSION} on http://{host}:{actual_port}/ app={m_phone_server.APP_DIR} data={m_phone_server.DATA_DIR}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
