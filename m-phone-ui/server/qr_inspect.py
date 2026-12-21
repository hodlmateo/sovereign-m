#!/usr/bin/env python3
"""qr_inspect: staged rig-side sandbox for POST /api/security/qr_inspect (m-qr-inspect-1220).

STAGED ONLY. Not wired into live :8481. Promotion needs a Checker PASS and the owner's typed yes.

Contract (<owner>/m-ios PR #1, branch cursor/m-ios-v1-simulator-814e):
  request : {"payload": "<QR text>", "source": "<e.g. chat_camera>"}
  response: {"verdict": "SAFE"|"CAUTION"|"SUSPICIOUS", "final_url": str|null,
             "redirects": [str], "sandbox_summary": str,
             "web_flags": [{"source": str, "snippet": str, "url": str}], "reasons": [str]}

Python 3 stdlib only. Never opens non-http(s) payloads, never connects to a blocked
(loopback/private/link-local/CGNAT/multicast/reserved) address, re-checks every redirect hop,
pins each connection to the checked IP, sends no cookies, runs no JavaScript.
"""
import argparse
import html
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import urllib.parse

VERSION = "m-qr-inspect-1220-r2"
USER_AGENT = "M-QR-Inspect/1.0 (sandbox; no cookies)"
MAX_PAYLOAD = 4096
MAX_HOPS = 5
HOP_TIMEOUT = 5.0
MAX_BODY_BYTES = 8192
WEBSEARCH = os.path.expanduser("~/m_hub/bin/m_websearch.py")
WEBSEARCH_TIMEOUT = 20.0

SAFE, CAUTION, SUSPICIOUS = "SAFE", "CAUTION", "SUSPICIOUS"
RANK = {SAFE: 0, CAUTION: 1, SUSPICIOUS: 2}

DANGEROUS_PORTS = {
    21: "FTP", 22: "SSH", 23: "Telnet", 25: "SMTP", 111: "RPC", 135: "Windows RPC",
    139: "NetBIOS", 445: "SMB", 1433: "MSSQL", 1521: "Oracle DB", 2049: "NFS",
    2375: "Docker API", 2376: "Docker API (TLS)", 3306: "MySQL", 3389: "RDP",
    4444: "common backdoor/Metasploit", 5432: "PostgreSQL", 5555: "Android debug bridge (ADB)",
    5900: "VNC", 5901: "VNC", 5985: "WinRM", 5986: "WinRM (TLS)", 6379: "Redis",
    7547: "TR-069 router admin", 9200: "Elasticsearch", 11211: "memcached", 27017: "MongoDB",
}
SHORTENERS = {"bit.ly", "tinyurl.com", "t.co", "rb.gy", "is.gd", "cutt.ly", "ow.ly", "buff.ly", "rebrand.ly"}
SUSPICIOUS_TLDS = {"zip", "mov", "country", "gq", "tk", "ml", "cf", "work", "click", "loan"}
BLOCK_HOSTS = {"localhost", "ip6-localhost", "ip6-loopback"}
BLOCK_HOST_SUFFIXES = (".localhost", ".local", ".internal", "." + "ts" + ".net", ".lan", ".home", ".arpa")
CGNAT = ipaddress.ip_network((int.from_bytes(bytes((100, 64, 0, 0)), "big"), 10))

# Explicit blocked ranges (r2). Checked before the ipaddress property flags so that ranges
# Python reports as "global" (e.g. deprecated IPv6 site-local fec0::/10, RFC 3879) are still refused.
EXPLICIT_BLOCKED_NETS = [
    (ipaddress.ip_network("0.0.0.0/8"), "unspecified/this-network IPv4 range (0.0.0.0/8)"),
    (ipaddress.ip_network((int.from_bytes(bytes((100, 64, 0, 0)), "big"), 10)), "CGNAT/Tailscale address (shared carrier-grade NAT range)"),
    (ipaddress.ip_network("192.0.0.0/24"), "IETF protocol assignment range (192.0.0.0/24)"),
    (ipaddress.ip_network("192.0.2.0/24"), "documentation IPv4 range (192.0.2.0/24)"),
    (ipaddress.ip_network("198.51.100.0/24"), "documentation IPv4 range (198.51.100.0/24)"),
    (ipaddress.ip_network("203.0.113.0/24"), "documentation IPv4 range (203.0.113.0/24)"),
    (ipaddress.ip_network("198.18.0.0/15"), "benchmarking IPv4 range (198.18.0.0/15)"),
    (ipaddress.ip_network("240.0.0.0/4"), "reserved IPv4 range (240.0.0.0/4)"),
    (ipaddress.ip_network("::/128"), "unspecified IPv6 address (::)"),
    (ipaddress.ip_network("::1/128"), "loopback address"),
    (ipaddress.ip_network("64:ff9b::/96"), "NAT64 well-known prefix (64:ff9b::/96)"),
    (ipaddress.ip_network("64:ff9b:1::/48"), "NAT64 local-use prefix (64:ff9b:1::/48)"),
    (ipaddress.ip_network("100::/64"), "discard-only IPv6 range (100::/64)"),
    (ipaddress.ip_network("2001::/23"), "IETF protocol assignment IPv6 range (2001::/23, incl. Teredo)"),
    (ipaddress.ip_network("2001:db8::/32"), "documentation IPv6 range (2001:db8::/32)"),
    (ipaddress.ip_network("2002::/16"), "6to4 IPv6 range (2002::/16)"),
    (ipaddress.ip_network("3fff::/20"), "documentation IPv6 range (3fff::/20)"),
    (ipaddress.ip_network("5f00::/16"), "IPv6 segment routing range (5f00::/16)"),
    (ipaddress.ip_network("fc00::/7"), "unique-local IPv6 address (fc00::/7)"),
    (ipaddress.ip_network("fe80::/10"), "link-local address"),
    (ipaddress.ip_network("fec0::/10"), "deprecated site-local IPv6 address (fec0::/10)"),
    (ipaddress.ip_network("ff00::/8"), "multicast address"),
]

STRONG_FLAGS = ("phishing", "phish", "malware", "scam", "fraud", "fake login", "credential theft",
                "ransomware", "trojan", "virus", "spyware", "dangerous site", "deceptive site")
WEAK_FLAGS = ("suspicious", "unsafe", "warning", "reported", "blacklist", "spam", "avoid")

# Test hooks (in-process only; never set from CLI or environment).
_RESOLVER = None     # callable(host, port) -> list of IP strings
_TRANSPORT = None    # callable(scheme, host, port, ip, path_qs, timeout) -> dict(status, headers, body)
_WEBSEARCH_RUNNER = None  # callable(query) -> (rc, stdout, stderr)


def worse(a, b):
    return a if RANK[a] >= RANK[b] else b


# ------------------------------------------------------------------ address checks
def ip_block_reason(ip_str):
    try:
        ip = ipaddress.ip_address(ip_str.split("%")[0])
    except ValueError:
        return "unparseable address"
    if isinstance(ip, ipaddress.IPv6Address):
        mapped = ip.ipv4_mapped or (ip.sixtofour if ip.sixtofour else None)
        if mapped is None and ip.teredo:
            mapped = ip.teredo[1]
        if mapped is not None:
            r = ip_block_reason(str(mapped))
            if r:
                return r + " (embedded IPv4)"
    if ip.is_unspecified:
        return "unspecified address"
    if ip.is_loopback:
        return "loopback address"
    if ip.is_link_local:
        return "link-local address"
    if ip.version == 4 and ip in CGNAT:
        return "CGNAT/Tailscale address (shared carrier-grade NAT range)"
    if ip.is_private:
        return "private address"
    for net, label in EXPLICIT_BLOCKED_NETS:
        if ip.version == net.version and ip in net:
            return label
    if ip.is_multicast:
        return "multicast address"
    if ip.is_reserved:
        return "reserved address"
    if not ip.is_global:
        return "non-public address"
    return None


def _resolve(host, port):
    if _RESOLVER is not None:
        return list(_RESOLVER(host, port))
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    out = []
    for info in infos:
        ip = info[4][0]
        if ip not in out:
            out.append(ip)
    return out


def host_block_reason(host):
    h = (host or "").strip("[]").lower().rstrip(".")
    if not h:
        return "empty host"
    if h in BLOCK_HOSTS or h.endswith(BLOCK_HOST_SUFFIXES):
        return "local/internal hostname"
    return None


def is_raw_ip(host):
    h = (host or "").strip("[]")
    try:
        ipaddress.ip_address(h)
        return True
    except ValueError:
        pass
    # decimal / hex / octal IPv4 spellings
    return bool(re.fullmatch(r"(0x[0-9a-f]+|\d+)", h.lower()))


def check_target(url):
    """Returns (ok, reasons, verdict_floor, parsed_info). Resolves DNS; never connects."""
    reasons = []
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False, ["The URL could not be parsed."], SUSPICIOUS, None
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        return False, ["Scheme '%s:' is not http or https, so the sandbox refused to open it." % (scheme or "(none)")], SUSPICIOUS, None
    try:
        host = parts.hostname
        port = parts.port
    except ValueError:
        return False, ["The URL has an invalid host or port."], SUSPICIOUS, None
    if not host:
        return False, ["The URL has no host."], SUSPICIOUS, None
    if port is None:
        port = 443 if scheme == "https" else 80
    floor = SAFE
    blocked = False
    if parts.username is not None or parts.password is not None:
        reasons.append("The URL embeds user info before the host, a common trick to disguise the real destination.")
        floor = worse(floor, SUSPICIOUS)
    hr = host_block_reason(host)
    if hr:
        reasons.append("Host %s is a %s; the sandbox did not connect." % (host, hr))
        blocked = True
    if port in DANGEROUS_PORTS:
        reasons.append("Port %d is commonly used for %s / remote control, not normal websites." % (port, DANGEROUS_PORTS[port]))
        floor = worse(floor, SUSPICIOUS)
        blocked = True
    elif port not in (80, 443):
        reasons.append("The URL uses non-standard port %d." % port)
        floor = worse(floor, CAUTION)
    if is_raw_ip(host):
        reasons.append("The host is a raw IP address (%s)." % host)
        floor = worse(floor, SUSPICIOUS)
    if blocked:
        return False, reasons, SUSPICIOUS, None
    try:
        ips = _resolve(host, port)
    except (socket.gaierror, OSError, UnicodeError) as e:
        reasons.append("DNS lookup for %s failed (%s)." % (host, e.__class__.__name__))
        return False, reasons, CAUTION, None
    if not ips:
        reasons.append("DNS lookup for %s returned no addresses." % host)
        return False, reasons, CAUTION, None
    for ip in ips:
        r = ip_block_reason(ip)
        if r:
            reasons.append("%s resolves to %s, a %s; the sandbox did not connect (SSRF guard)." % (host, ip, r))
            return False, reasons, SUSPICIOUS, None
    path_qs = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
    return True, reasons, floor, {"scheme": scheme, "host": host, "port": port, "ip": ips[0], "path_qs": path_qs}


# ------------------------------------------------------------------ pinned transport
class _PinnedHTTP(http.client.HTTPConnection):
    def __init__(self, host, port, pinned_ip, timeout):
        super().__init__(host, port, timeout=timeout)
        self._pinned_ip = pinned_ip

    def connect(self):
        self.sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, port, pinned_ip, timeout):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self._pinned_ip = pinned_ip

    def connect(self):
        sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _real_transport(scheme, host, port, ip, path_qs, timeout):
    cls = _PinnedHTTPS if scheme == "https" else _PinnedHTTP
    conn = cls(host, port, ip, timeout)
    try:
        conn.request("GET", path_qs, headers={"User-Agent": USER_AGENT, "Accept": "text/html,*/*;q=0.5",
                                              "Connection": "close"})
        resp = conn.getresponse()
        body = resp.read(MAX_BODY_BYTES)
        return {"status": resp.status, "headers": {k.lower(): v for k, v in resp.getheaders()},
                "body": body}
    finally:
        conn.close()


def fetch_hop(info):
    t = _TRANSPORT or _real_transport
    return t(info["scheme"], info["host"], info["port"], info["ip"], info["path_qs"], HOP_TIMEOUT)


def extract_title(body):
    try:
        text = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else str(body)
    except Exception:
        return ""
    m = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
    if not m:
        return ""
    return re.sub(r"\s+", " ", html.unescape(m.group(1))).strip()[:200]


# ------------------------------------------------------------------ web reputation
def run_websearch(query):
    if _WEBSEARCH_RUNNER is not None:
        return _WEBSEARCH_RUNNER(query)
    if not os.path.isfile(WEBSEARCH):
        return 127, "", "m_websearch.py not found"
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        p = subprocess.run([sys.executable, "-B", WEBSEARCH, "search", query, "--results", "8", "--json"],
                           capture_output=True, text=True, timeout=WEBSEARCH_TIMEOUT, env=env,
                           stdin=subprocess.DEVNULL)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "web search timed out"
    except OSError as e:
        return 126, "", "web search could not start: %s" % e.__class__.__name__


def registrable(host):
    h = (host or "").lower().strip(".")
    labels = h.split(".")
    return ".".join(labels[-2:]) if len(labels) >= 2 else h


def web_reputation(host):
    """Returns (status, flags, verdict_floor, note). status in ok|unavailable."""
    dom = registrable(host)
    query = '"%s" scam OR phishing OR malware OR fraud' % dom
    rc, out, err = run_websearch(query)
    if rc != 0:
        return "unavailable", [], CAUTION, "Web reputation check unavailable (%s)." % ((err or "error").strip().splitlines() or ["error"])[0][:120]
    try:
        results = json.loads(out or "[]")
        if not isinstance(results, list):
            raise ValueError
    except ValueError:
        return "unavailable", [], CAUTION, "Web reputation check returned unreadable output."
    flags = []
    floor = SAFE
    for r in results:
        if not isinstance(r, dict):
            continue
        title = str(r.get("title", ""))
        snippet = str(r.get("snippet", ""))
        url = str(r.get("url", ""))
        blob = (title + " " + snippet).lower()
        if dom not in blob and dom not in url.lower():
            continue  # result not about this domain
        strong = [w for w in STRONG_FLAGS if w in blob]
        weak = [w for w in WEAK_FLAGS if w in blob]
        if strong:
            floor = worse(floor, SUSPICIOUS)
        elif weak:
            floor = worse(floor, CAUTION)
        else:
            continue
        flags.append({"source": "m_websearch", "snippet": (title + " - " + snippet).strip(" -")[:300], "url": url[:500]})
    note = ("Web reputation search for %s returned %d result(s), %d red-flag hit(s)." % (dom, len(results), len(flags)))
    return "ok", flags, floor, note


# ------------------------------------------------------------------ static heuristics (mirror of iOS on-device checks)
def static_checks(payload):
    reasons = []
    v = SAFE
    try:
        parts = urllib.parse.urlsplit(payload)
    except ValueError:
        return SUSPICIOUS, ["The payload is not a valid URL."]
    scheme = (parts.scheme or "").lower()
    if scheme == "http":
        reasons.append("This link uses plain HTTP, so the page is not encrypted.")
        v = worse(v, SUSPICIOUS)
    host = ""
    try:
        host = (parts.hostname or "").lower()
    except ValueError:
        host = ""
    if host:
        if "xn--" in host:
            reasons.append("The host uses punycode (%s), which can hide a lookalike domain." % host)
            v = worse(v, SUSPICIOUS)
        if any(ord(c) > 127 for c in host) and any(c.isascii() and c.isalpha() for c in host):
            reasons.append("The host looks like a lookalike or mixed-script domain.")
            v = worse(v, SUSPICIOUS)
        tld = host.rsplit(".", 1)[-1]
        if tld in SUSPICIOUS_TLDS:
            reasons.append("The domain ends in .%s, a TLD often used for throwaway or risky links." % tld)
            v = worse(v, SUSPICIOUS)
        if host in SHORTENERS or any(host.endswith("." + s) for s in SHORTENERS):
            reasons.append("This is a URL shortener (%s), so the real destination is hidden until it is expanded." % host)
            v = worse(v, CAUTION)
    return v, reasons


# ------------------------------------------------------------------ main inspection
def inspect_payload(payload, source="", use_web=True):
    payload = (payload or "").strip()
    redirects = []
    web_flags = []
    summary = []
    reasons = []
    verdict = SAFE
    final_url = None
    network_calls = 0

    def done():
        if not reasons:
            reasons.append("No red flags found.")
        return {
            "verdict": verdict,
            "final_url": final_url,
            "redirects": redirects,
            "sandbox_summary": " ".join(summary) or "Sandbox made no network request.",
            "web_flags": web_flags,
            "reasons": reasons,
            "_meta": {"engine": VERSION, "source": source or "", "network_calls": network_calls},
        }

    if not payload:
        verdict = CAUTION
        reasons.append("The QR payload is empty.")
        return done()
    if len(payload) > MAX_PAYLOAD:
        verdict = SUSPICIOUS
        reasons.append("The QR payload is too long to inspect safely.")
        return done()

    m = re.match(r"^([A-Za-z][A-Za-z0-9+.\-]*):", payload)
    scheme = m.group(1).lower() if m else None
    if scheme is None:
        verdict = CAUTION
        reasons.append("The payload is plain text, not a web link.")
        summary.append("Sandbox made no network request (not a URL).")
        return done()
    if scheme == "wifi":
        verdict = SUSPICIOUS
        reasons.append("This QR contains Wi-Fi join details, not a web page.")
        summary.append("Sandbox made no network request (Wi-Fi payload).")
        return done()
    if scheme not in ("http", "https"):
        verdict = SUSPICIOUS
        reasons.append("This QR uses the %s: scheme, which can open an app or device action instead of a normal website." % scheme)
        summary.append("Sandbox refused the %s: scheme and made no network request." % scheme)
        return done()

    sv, sr = static_checks(payload)
    verdict = worse(verdict, sv)
    reasons.extend(sr)

    current = payload
    seen = set()
    hops = 0
    title = ""
    reached = False
    final_host = None
    while True:
        redirects.append(current)
        ok, rs, floor, info = check_target(current)
        reasons.extend(rs)
        verdict = worse(verdict, floor)
        if not ok:
            final_url = current
            if floor == SUSPICIOUS:
                summary.append("Sandbox blocked %s before connecting." % (urllib.parse.urlsplit(current).hostname or "the target"))
            else:
                summary.append("Sandbox could not check %s." % current)
            break
        final_host = info["host"]
        try:
            network_calls += 1
            resp = fetch_hop(info)
        except (OSError, http.client.HTTPException, ssl.SSLError, ValueError) as e:
            final_url = current
            verdict = worse(verdict, CAUTION)
            reasons.append("Sandbox could not fetch %s (%s)." % (info["host"], e.__class__.__name__))
            summary.append("Sandbox fetch of %s failed." % info["host"])
            break
        status = int(resp.get("status", 0))
        headers = {k.lower(): v for k, v in (resp.get("headers") or {}).items()}
        if status in (301, 302, 303, 307, 308) and headers.get("location"):
            nxt = urllib.parse.urljoin(current, headers["location"].strip())
            hops += 1
            if hops > MAX_HOPS:
                final_url = current
                verdict = worse(verdict, CAUTION)
                reasons.append("Redirect chain is longer than %d hops; stopped following." % MAX_HOPS)
                summary.append("Sandbox stopped after %d redirects." % MAX_HOPS)
                break
            if nxt in seen or nxt == current:
                final_url = current
                verdict = worse(verdict, CAUTION)
                reasons.append("Redirect loop detected.")
                break
            seen.add(current)
            current = nxt
            continue
        reached = True
        final_url = current
        title = extract_title(resp.get("body", b""))
        summary.append("Sandbox fetched %s (HTTP %d) after %d redirect(s)%s." % (
            info["host"], status, len(redirects) - 1, ('; page title: "%s"' % title) if title else ""))
        if status >= 400:
            verdict = worse(verdict, CAUTION)
            reasons.append("The final page returned HTTP %d." % status)
        break

    if final_host and reached and use_web:
        st, flags, floor, note = web_reputation(final_host)
        web_flags.extend(flags)
        verdict = worse(verdict, floor)
        summary.append(note)
        if flags:
            reasons.append("Web reputation search found %d report(s) mentioning scam/phishing/malware for %s." % (
                len(flags), registrable(final_host)))
    elif final_host and reached and not use_web:
        summary.append("Web reputation check skipped.")

    if verdict == SAFE:
        reasons.append("HTTPS link, public destination, no local red flags, and no web reputation red flags.")
    return done()


def handle_request(body):
    """Route helper for promotion: returns (http_status, response_dict) for POST /api/security/qr_inspect."""
    if not isinstance(body, dict):
        return 400, {"error": "JSON object body required."}
    payload = body.get("payload")
    if not isinstance(payload, str):
        return 400, {"error": "'payload' string required."}
    source = body.get("source", "")
    if not isinstance(source, str):
        source = str(source)
    result = inspect_payload(payload, source=source[:80])
    result.pop("_meta", None)  # route response carries exactly the keys m-ios decodes
    return 200, result


def main(argv=None):
    ap = argparse.ArgumentParser(description="Staged QR inspect sandbox (not live)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("inspect")
    i.add_argument("payload")
    i.add_argument("--source", default="cli")
    i.add_argument("--no-web", action="store_true")
    i.add_argument("--compact", action="store_true")
    sub.add_parser("serve-contract", help="print the request/response contract")
    a = ap.parse_args(argv)
    if a.cmd == "serve-contract":
        print(json.dumps({"request": {"payload": "str", "source": "str"},
                          "response": {"verdict": "SAFE|CAUTION|SUSPICIOUS", "final_url": "str|null",
                                       "redirects": ["str"], "sandbox_summary": "str",
                                       "web_flags": [{"source": "str", "snippet": "str", "url": "str"}],
                                       "reasons": ["str"]}}, indent=1))
        return 0
    res = inspect_payload(a.payload, source=a.source, use_web=not a.no_web)
    print(json.dumps(res, indent=None if a.compact else 1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
