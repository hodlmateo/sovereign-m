#!/usr/bin/env python3
"""msco-274: Phone-Camera Flip Scanner backend for the M phone app (staged, Dec 21 2026).

POST /api/flip/scan (session-gated in m_phone_server.py) -> scan_request(body).
  A. 1-3 camera frames -> local Ollama vision model qwen2.5vl:7b on strict loopback
     http://127.0.0.1:11434/api/chat (env M_PHONE_FLIP_OLLAMA may change it only if it still
     resolves to http://127.0.0.1:<port>[/path]); no proxies, no redirects, 45 s timeout.
  B. Live eBay SOLD comps from https://www.ebay.com/sch/i.html?...&LH_Sold=1&LH_Complete=1&_sop=13
     (https + www.ebay.com only, no proxies, no redirects, 6 s timeout, 2 MiB cap).
  C. Valuation + BUY / CHECK / PASS verdict + short spoken summary.
Never fabricates comps or prices. Stdlib only. Writes no files.
"""
import base64
import binascii
import html
import http.client
import json
import math
import os
import re
import statistics
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

VISION_MODEL = "qwen2.5vl:7b"
DEFAULT_OLLAMA = "http://127.0.0.1:11434/api/chat"
OLLAMA_TIMEOUT = 45
EBAY_TIMEOUT = 6
EBAY_MAX_BYTES = 2 * 1024 * 1024
OLLAMA_MAX_BYTES = 1 * 1024 * 1024
MAX_FRAMES = 3
MAX_FRAME_BYTES = 4 * 1024 * 1024
ANGLES = ("front", "back", "detail")
MIMES = {"image/jpeg": "jpeg", "image/png": "png", "image/webp": "webp"}
MAX_COMPS = 12
FEE_RATE = 0.1325
BUY_MIN_PROFIT = 20.0
PASS_BELOW_PROFIT = 5.0
EBAY_HOST = "www.ebay.com"
USER_AGENT = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
              "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")

RESPONSE_KEYS = ("ok", "vision_status", "item_name", "brand", "era_or_model", "category", "search_query",
                 "detected_asking_price", "asking_price", "asking_source", "authenticity", "condition",
                 "missing_angles", "comps", "comps_status", "ebay_search_url", "comp_count", "low", "median",
                 "high", "est_resale", "est_fee_rate", "est_fees", "est_net_profit", "verdict", "spoken_summary")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects (any 3xx -> the caller's clean fallback)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class FlipInputError(ValueError):
    """Bad client input -> HTTP 400."""


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


# ---------------------------------------------------------------- URL allowlists
def ollama_chat_url():
    """Loopback Ollama /api/chat URL, or None if configured URL is not http://127.0.0.1:<port>."""
    url = os.environ.get("M_PHONE_FLIP_OLLAMA") or DEFAULT_OLLAMA
    try:
        p = urllib.parse.urlsplit(url)
        port = p.port
    except ValueError:
        return None
    if p.scheme != "http" or p.hostname != "127.0.0.1" or p.username or p.password or p.query or p.fragment:
        return None
    if port is not None and not 1 <= port <= 65535:
        return None
    path = p.path or "/api/chat"
    if path == "/":
        path = "/api/chat"
    netloc = "127.0.0.1" + (":%d" % port if port else "")
    return urllib.parse.urlunsplit(("http", netloc, path, "", ""))


def ebay_sold_url(query):
    q = urllib.parse.quote_plus(str(query or "").strip()[:120])
    return "https://www.ebay.com/sch/i.html?_nkw=%s&LH_Sold=1&LH_Complete=1&_sop=13" % q


def ebay_url_allowed(url):
    try:
        p = urllib.parse.urlsplit(url)
        port = p.port
    except ValueError:
        return False
    return (p.scheme == "https" and p.hostname == EBAY_HOST and port in (None, 443)
            and not p.username and not p.password)


def safe_item_url(href):
    """Clean https://www.ebay.com/itm/<id> URL, or None."""
    if not isinstance(href, str):
        return None
    href = html.unescape(href.strip())
    if href.startswith("//"):
        href = "https:" + href
    try:
        p = urllib.parse.urlsplit(href)
        port = p.port
    except ValueError:
        return None
    if p.scheme != "https" or p.hostname != EBAY_HOST or port not in (None, 443):
        return None
    m = re.match(r"^/itm/(?:[^/?#]+/)?(\d{6,20})(?:[/?#]|$)", p.path)
    if not m:
        return None
    return "https://www.ebay.com/itm/" + m.group(1)


# ---------------------------------------------------------------- request validation
_DATA_URL_RE = re.compile(r"^data:(image/(?:jpeg|png|webp));base64,([A-Za-z0-9+/=\s]+)$")


def _magic_ok(kind, raw):
    if kind == "jpeg":
        return raw[:3] == b"\xff\xd8\xff"
    if kind == "png":
        return raw[:8] == b"\x89PNG\r\n\x1a\n"
    if kind == "webp":
        return raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
    return False


def _num(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    if math.isnan(f) or math.isinf(f):
        return None
    return f


def validate_request(body):
    if not isinstance(body, dict):
        raise FlipInputError("JSON object required")
    frames = body.get("frames")
    if not isinstance(frames, list) or not 1 <= len(frames) <= MAX_FRAMES:
        raise FlipInputError("frames must be a list of 1 to 3 images")
    out_frames = []
    for fr in frames:
        if not isinstance(fr, dict):
            raise FlipInputError("each frame must be an object")
        angle = fr.get("angle")
        if angle not in ANGLES:
            raise FlipInputError("frame angle must be front, back or detail")
        du = fr.get("data_url")
        if not isinstance(du, str):
            raise FlipInputError("frame data_url must be a string")
        if len(du) > (MAX_FRAME_BYTES * 4 // 3) + 4096:
            raise FlipInputError("frame too big (max 4 MiB per frame)")
        m = _DATA_URL_RE.match(du)
        if not m:
            raise FlipInputError("frame must be a base64 JPEG, PNG or WebP data URL")
        try:
            raw = base64.b64decode(re.sub(r"\s+", "", m.group(2)), validate=True)
        except (binascii.Error, ValueError):
            raise FlipInputError("frame image data is not valid base64")
        if not raw or len(raw) > MAX_FRAME_BYTES:
            raise FlipInputError("frame too big or empty (max 4 MiB per frame)")
        if not _magic_ok(MIMES[m.group(1)], raw):
            raise FlipInputError("frame image bytes do not match its type")
        out_frames.append({"angle": angle, "b64": base64.b64encode(raw).decode("ascii")})
    asking = body.get("asking_price")
    if asking is not None:
        if isinstance(asking, str):
            try:
                asking = float(asking.replace("$", "").replace(",", "").strip())
            except ValueError:
                raise FlipInputError("asking_price must be a number >= 0")
        asking = _num(asking)
        if asking is None or asking < 0 or asking > 10_000_000:
            raise FlipInputError("asking_price must be a number >= 0")
        asking = round(asking, 2)
    fetch = body.get("fetch_comps", True)
    if fetch is None:
        fetch = True
    if not isinstance(fetch, bool):
        raise FlipInputError("fetch_comps must be true or false")
    return out_frames, asking, fetch


# ---------------------------------------------------------------- Step A: local vision
VISION_PROMPT = (
    "You are helping a reseller inspect ONE second-hand item from 1 to 3 photos "
    "(angles in order: {angles}). Report ONLY what is factually visible in the photos. "
    "Never guess, never invent brands, prices, dates or markings. If something is not visible, use an empty "
    "string, null, or an empty list. Reply with ONLY one JSON object with exactly these keys:\n"
    '{{"item_name": string, "brand": string, "era_or_model": string, "category": string, '
    '"search_query": string (short eBay search words: brand + item + model), '
    '"detected_asking_price": number or null (only if a price tag or sticker is readable), '
    '"authenticity": {{"score": integer 0-100 or null, "signals": [short strings of visible markings, logos, serials, stamps]}}, '
    '"condition": {{"score": integer 0-100 or null, "notes": [short strings of visible wear, damage, completeness]}}, '
    '"missing_angles": [any of "front", "back", "detail" that would help but were not provided]}}'
)


def extract_json(text):
    """Plain JSON, fenced JSON, or first {...} block. Returns dict or None."""
    if isinstance(text, dict):
        return text
    if not isinstance(text, str):
        return None
    s = text.strip()
    try:
        j = json.loads(s)
        return j if isinstance(j, dict) else None
    except ValueError:
        pass
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", s, re.S)
    candidates = [m.group(1)] if m else []
    start, end = s.find("{"), s.rfind("}")
    if start != -1 and end > start:
        candidates.append(s[start:end + 1])
    for c in candidates:
        try:
            j = json.loads(c)
            if isinstance(j, dict):
                return j
        except ValueError:
            continue
    return None


def _s(v, n=120):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        v = str(v)
    if not isinstance(v, str):
        return ""
    return re.sub(r"\s+", " ", v).strip()[:n]


def _score(v):
    if isinstance(v, str):
        try:
            v = float(v.strip().rstrip("%"))
        except ValueError:
            return None
    f = _num(v)
    if f is None:
        return None
    return int(max(0, min(100, round(f))))


def _slist(v, n=6, ln=160):
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list):
        return []
    out = []
    for x in v:
        t = _s(x, ln)
        if t and t not in out:
            out.append(t)
        if len(out) >= n:
            break
    return out


def _price(v):
    if isinstance(v, str):
        m = re.search(r"\d[\d,]*(?:\.\d{1,2})?", v)
        if not m:
            return None
        try:
            v = float(m.group(0).replace(",", ""))
        except ValueError:
            return None
    f = _num(v)
    if f is None or f < 0 or f > 10_000_000:
        return None
    return round(f, 2)


def clean_vision(d):
    d = d if isinstance(d, dict) else {}
    auth = d.get("authenticity") if isinstance(d.get("authenticity"), dict) else {}
    cond = d.get("condition") if isinstance(d.get("condition"), dict) else {}
    missing = [a.lower() for a in _slist(d.get("missing_angles"), 3, 20) if a.lower() in ANGLES]
    item = _s(d.get("item_name"))
    brand = _s(d.get("brand"), 60)
    era = _s(d.get("era_or_model"), 80)
    query = _s(d.get("search_query")) or " ".join(x for x in (brand, item, era) if x)[:120]
    return {
        "item_name": item, "brand": brand, "era_or_model": era, "category": _s(d.get("category"), 60),
        "search_query": query.strip(),
        "detected_asking_price": _price(d.get("detected_asking_price")),
        "authenticity": {"score": _score(auth.get("score")), "signals": _slist(auth.get("signals"))},
        "condition": {"score": _score(cond.get("score")), "notes": _slist(cond.get("notes"))},
        "missing_angles": missing,
    }


def run_vision(frames, timeout=OLLAMA_TIMEOUT):
    """-> (vision_status, cleaned). status: ok | unavailable | bad_reply | blocked_url."""
    url = ollama_chat_url()
    empty = clean_vision({})
    if not url:
        return "blocked_url", empty
    angles = ", ".join(f["angle"] for f in frames)
    payload = {
        "model": VISION_MODEL,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0},
        "messages": [{
            "role": "user",
            "content": VISION_PROMPT.format(angles=angles),
            "images": [f["b64"] for f in frames],
        }],
    }
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    try:
        with _opener().open(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return "unavailable", empty
            raw = resp.read(OLLAMA_MAX_BYTES + 1)
            if len(raw) > OLLAMA_MAX_BYTES:
                return "bad_reply", empty
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException):
        return "unavailable", empty
    try:
        outer = json.loads(raw.decode("utf-8"))
    except ValueError:
        return "bad_reply", empty
    content = None
    if isinstance(outer, dict):
        msg = outer.get("message")
        if isinstance(msg, dict):
            content = msg.get("content")
        elif "item_name" in outer:
            content = outer
    parsed = extract_json(content)
    if parsed is None:
        return "bad_reply", empty
    return "ok", clean_vision(parsed)


# ---------------------------------------------------------------- Step B: eBay sold comps
_PRICE_RE = re.compile(r"(?:US\s*)?\$\s*(\d[\d,]*(?:\.\d{1,2})?)")
_VOID = {"br", "img", "input", "meta", "link", "hr", "source", "wbr", "area", "col", "embed", "track"}


class _EbaySoldParser(HTMLParser):
    """Collect sold listing cards (classic s-item layout and newer s-card / su-card-container layouts)."""

    CARD_CLASSES = ("s-item", "s-card", "su-card-container")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.cards = []
        self.stack = []  # [tag, opens_card(bool), capture_kind or None]

    def _cur(self):
        for e in reversed(self.stack):
            if e[1]:
                return self.cards[e[3]]
        return None

    @staticmethod
    def _cls(attrs):
        for k, v in attrs:
            if k == "class" and v:
                return v.split()
        return []

    def handle_starttag(self, tag, attrs):
        if tag in _VOID:
            return
        classes = self._cls(attrs)
        inside = self._cur()
        opens, idx = False, None
        if inside is None and tag in ("li", "div", "article") and any(c in self.CARD_CLASSES for c in classes):
            self.cards.append({"href": None, "title": [], "price": [], "caption": [], "text": []})
            opens, idx = True, len(self.cards) - 1
            inside = self.cards[idx]
        cap = None
        if inside is not None:
            if tag == "a" and inside["href"] is None:
                href = dict(attrs).get("href")
                if isinstance(href, str) and "/itm/" in href:
                    inside["href"] = href
            if any(c in ("s-item__title", "s-card__title") for c in classes):
                cap = "title"
            elif any(c in ("s-item__price", "s-card__price") for c in classes):
                cap = "price"
            elif any("caption" in c for c in classes):
                cap = "caption"
        self.stack.append([tag, opens, cap, idx])

    def handle_endtag(self, tag):
        if tag in _VOID:
            return
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        card = self._cur()
        if card is None or not data.strip():
            return
        card["text"].append(data)
        kinds = {e[2] for e in self.stack if e[2]}
        if "title" in kinds:
            card["title"].append(data)
        if "price" in kinds:
            card["price"].append(data)
        if "caption" in kinds or re.search(r"\bSold\b", data):
            card["caption"].append(data)


def parse_ebay_sold(page):
    p = _EbaySoldParser()
    try:
        p.feed(page)
        p.close()
    except Exception:
        pass
    comps, seen = [], set()
    for c in p.cards:
        title = re.sub(r"\s+", " ", " ".join(c["title"])).strip()
        title = re.sub(r"(?i)^(new listing)\s*", "", title).strip()
        if not title or title.lower().startswith("shop on ebay"):
            continue
        whole = " ".join(c["text"])
        if not re.search(r"(?i)\bsold\b", " ".join(c["caption"]) + " " + whole):
            continue   # only keep cards marked Sold
        price_txt = " ".join(c["price"])
        if re.search(r"(?i)\bto\b", price_txt):
            continue   # price range: ambiguous
        m = _PRICE_RE.search(price_txt)
        if not m:
            continue
        try:
            price = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        if not 0 < price < 10_000_000:
            continue
        url = safe_item_url(c["href"])
        if not url or url in seen:
            continue
        seen.add(url)
        comps.append({"title": title[:160], "price": round(price, 2), "url": url})
    return _drop_outliers(comps)[:MAX_COMPS]


def _drop_outliers(comps):
    if len(comps) < 4:
        return comps
    med = statistics.median([c["price"] for c in comps])
    if med <= 0:
        return comps
    return [c for c in comps if med / 5.0 <= c["price"] <= med * 5.0]


def fetch_ebay_sold_comps(query, timeout=EBAY_TIMEOUT, url=None):
    """-> (comps, comps_status, search_url). status: ok | no_matches | unavailable.
    `url` is only for tests; it must still pass the https://www.ebay.com allowlist."""
    search_url = ebay_sold_url(query)
    target = url or search_url
    if not str(query or "").strip():
        return [], "no_matches", search_url
    if not ebay_url_allowed(target):
        return [], "unavailable", search_url
    req = urllib.request.Request(target, headers={
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en-US,en;q=0.9",
    })
    try:
        with _opener().open(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return [], "unavailable", search_url
            raw = resp.read(EBAY_MAX_BYTES + 1)
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException):
        return [], "unavailable", search_url
    if len(raw) > EBAY_MAX_BYTES:
        return [], "unavailable", search_url
    page = raw.decode("utf-8", "replace")
    comps = parse_ebay_sold(page)
    if comps:
        return comps, "ok", search_url
    low = page.lower()
    if "pardon our interruption" in low or "captcha" in low:
        return [], "unavailable", search_url
    if "result" in low or "no exact matches" in low or "s-item" in low or "s-card" in low or "srp-" in low:
        return [], "no_matches", search_url
    return [], "unavailable", search_url


# ---------------------------------------------------------------- Step C: valuation + verdict
def valuate(comps, asking):
    prices = sorted(c["price"] for c in comps)
    out = {"comp_count": len(prices), "low": None, "median": None, "high": None, "est_resale": None,
           "est_fee_rate": FEE_RATE, "est_fees": None, "est_net_profit": None}
    if prices:
        med = round(float(statistics.median(prices)), 2)
        out.update({"low": prices[0], "median": med, "high": prices[-1], "est_resale": med,
                    "est_fees": round(med * FEE_RATE, 2)})
        if asking is not None:
            out["est_net_profit"] = round(med - out["est_fees"] - asking, 2)
    return out


def verdict_for(v):
    n, profit = v["comp_count"], v["est_net_profit"]
    if n >= 2 and profit is not None and profit >= BUY_MIN_PROFIT:
        return "BUY"
    if n >= 2 and profit is not None and profit < PASS_BELOW_PROFIT:
        return "PASS"
    return "CHECK"


def _money(x):
    if float(x).is_integer():
        return "%d dollars" % int(x)
    return "%.2f dollars" % x


def spoken_summary(item, verdict, v, asking, comps_status, vision_status):
    name = item or "this item"
    if vision_status != "ok" and not item:
        return "I could not read the item from these photos. The local vision model did not answer. Try again."
    parts = [{"BUY": "Buy it.", "PASS": "Pass."}.get(verdict, "Check it first."), name.rstrip(".") + "."]
    n = v["comp_count"]
    if n:
        s = "%d sold comp%s, median %s" % (n, "" if n == 1 else "s", _money(v["median"]))
        if v["est_net_profit"] is not None:
            p = v["est_net_profit"]
            s += (", estimated %s net profit after fees." % _money(p)) if p >= 0 else \
                 (", estimated %s net loss after fees." % _money(-p))
        else:
            s += ". Enter the asking price to estimate profit."
        parts.append(s)
    elif comps_status == "skipped":
        parts.append("Sold comps were not checked, so there is no price estimate.")
    elif comps_status == "no_matches":
        parts.append("No sold comps matched on eBay, so there is no price estimate.")
    else:
        parts.append("Live sold comps are unavailable right now, so there is no price estimate. "
                     "You can open the eBay sold search.")
    return " ".join(parts)[:600]


def whitelist(resp):
    out = {k: resp.get(k) for k in RESPONSE_KEYS}
    out["comps"] = [{"title": _s(c.get("title"), 160), "price": c.get("price"), "url": safe_item_url(c.get("url"))}
                    for c in (resp.get("comps") or [])[:MAX_COMPS]
                    if isinstance(c, dict) and safe_item_url(c.get("url"))]
    for k, lk in (("authenticity", "signals"), ("condition", "notes")):
        d = resp.get(k) if isinstance(resp.get(k), dict) else {}
        out[k] = {"score": d.get("score"), lk: list(d.get(lk) or [])[:6]}
    out["missing_angles"] = [a for a in (resp.get("missing_angles") or []) if a in ANGLES]
    if not ebay_url_allowed(out["ebay_search_url"] or ""):
        out["ebay_search_url"] = ebay_sold_url(out["search_query"] or "")
    return out


def scan_request(body):
    """Validate + run the full scan. Raises FlipInputError (-> HTTP 400)."""
    frames, asking_in, fetch = validate_request(body)
    vision_status, vis = run_vision(frames)
    asking, source = asking_in, ("user" if asking_in is not None else None)
    if asking is None and vis["detected_asking_price"] is not None:
        asking, source = vis["detected_asking_price"], "tag"
    query = vis["search_query"]
    if not fetch or vision_status != "ok" or not query:
        comps, comps_status, search_url = [], "skipped", ebay_sold_url(query)
    else:
        comps, comps_status, search_url = fetch_ebay_sold_comps(query)
    v = valuate(comps, asking)
    verdict = verdict_for(v)
    resp = dict(vis)
    resp.update(v)
    resp.update({
        "ok": vision_status == "ok",
        "vision_status": vision_status,
        "asking_price": asking,
        "asking_source": source,
        "comps": comps,
        "comps_status": comps_status,
        "ebay_search_url": search_url,
        "verdict": verdict,
        "spoken_summary": spoken_summary(vis["item_name"], verdict, v, asking, comps_status, vision_status),
    })
    return whitelist(resp)
