"""Tiny READ-ONLY HTTP endpoint on loopback: GET /status, /events, /tile, /healthz. Everything else is 405.

Bound to loopback only (the host is not configurable from the command line). A Host-header check blocks
DNS-rebinding; CORS allows exactly one configured origin (a dashboard) so a fetch-based tile can read /status. It exposes
only what is already in events.jsonl / status.json, which are redacted. It cannot start, stop or change anything.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

TILE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Guardian (observe-only)</title>
<style>:root{color-scheme:light dark;--bg:#fff;--fg:#1b1f23;--mut:#6a737d;--ok:#1a7f37;--bad:#cf222e;--warn:#9a6700;--card:#f6f8fa}
@media(prefers-color-scheme:dark){:root{--bg:#0d1117;--fg:#e6edf3;--mut:#8b949e;--ok:#3fb950;--bad:#f85149;--warn:#d29922;--card:#161b22}}
body{margin:0;padding:12px;background:var(--bg);color:var(--fg);font:13px/1.4 system-ui,sans-serif}
h1{font-size:14px;margin:0 0 8px}.row{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:8px}
.c{background:var(--card);border-radius:6px;padding:6px 10px;min-width:110px}.c b{display:block;font-size:18px}
.up{color:var(--ok)}.down{color:var(--bad)}.m{color:var(--mut)}table{width:100%;border-collapse:collapse}
td{padding:2px 4px;border-top:1px solid var(--card);vertical-align:top;word-break:break-word}</style>
<h1>Guardian <span class=m>observe-only: nothing is blocked, killed or dropped</span></h1>
<div id=w class=row></div><div id=c class=row></div><div class=m>Last alerts</div><table id=a></table>
<div class=m id=f></div>
<script>
const e=s=>String(s??"").replace(/[&<>]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]));
async function r(){try{const s=await (await fetch("status",{cache:"no-store"})).json();
document.getElementById("w").innerHTML=Object.entries(s.watchers).map(([k,v])=>`<div class=c><span class=${v.state=="up"?"up":"down"}>${e(v.state||"?")}</span> ${e(k)}<br><span class=m>${e(v.collector||"")} · ${v.events||0} ev · ${v.alerts||0} alerts</span></div>`).join("");
const c=s.counts;document.getElementById("c").innerHTML=
`<div class=c><b>${c.exec.total}</b>execs <span class=m>(block ${c.exec.by_action.block||0}, ask ${c.exec.by_action.ask||0})</span></div>`+
`<div class=c><b>${c.net.miss}</b>net misses <span class=m>(of ${c.net.total})</span></div>`+
`<div class=c><b>${c.secret.total}</b>secret opens <span class=m>(alert ${c.secret.alert||0})</span></div>`;
document.getElementById("a").innerHTML=s.recent_alerts.slice().reverse().slice(0,12).map(a=>`<tr><td class=m>${e((a.ts||"").slice(11,19))}</td><td>${e(a.type)}</td><td>${e(a.comm||"")}</td><td>${e(a.command||a.dst&&(a.dst+":"+a.port)||a.path||"")}</td></tr>`).join("")||"<tr><td class=m>none</td></tr>";
document.getElementById("f").textContent="updated "+s.generated+" · uptime "+Math.round(s.uptime_s)+"s";}catch(x){document.getElementById("f").textContent="guardian not reachable"}}
r();setInterval(r,5000);</script>"""


def make_handler(get_status, log, allow_origin, port, bind_host="localhost"):
    import socket
    ips = {a[4][0] for a in socket.getaddrinfo(bind_host, None, socket.AF_INET)}
    ok_hosts = {h for n in {bind_host, "localhost"} | ips for h in (n, f"{n}:{port}")}

    class H(BaseHTTPRequestHandler):
        server_version = "guardian-observe"

        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if allow_origin:
                self.send_header("Access-Control-Allow-Origin", allow_origin)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):  # noqa: N802
            if (self.headers.get("Host") or "") not in ok_hosts:
                return self._send(403, '{"error":"bad host"}')
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path == "/healthz":
                return self._send(200, '{"ok":true,"mode":"observe-only"}')
            if u.path == "/status":
                return self._send(200, json.dumps(get_status()))
            if u.path == "/events":
                n = int((q.get("n") or ["50"])[0] or 50)
                return self._send(200, json.dumps(log.recent(n, (q.get("type") or [None])[0])))
            if u.path in ("/", "/tile"):
                return self._send(200, TILE, "text/html")
            return self._send(404, '{"error":"not found"}')

        def _no(self):
            self._send(405, '{"error":"read-only endpoint"}')

        do_POST = do_PUT = do_DELETE = do_PATCH = _no  # noqa: N815

    return H


def serve(get_status, log, host, port, allow_origin):
    srv = ThreadingHTTPServer((host, port), make_handler(get_status, log, allow_origin, port, host))
    t = threading.Thread(target=srv.serve_forever, name="http", daemon=True)
    t.start()
    return srv
