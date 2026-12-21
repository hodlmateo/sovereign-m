#!/usr/bin/env python3
"""model_router.py - automatic model router for the M phone app (staged, MSCO-267, Dec 21 2026).

Pure-Python, deterministic, rule-based. No extra LLM call, so no added latency.
Picks which installed local Ollama model answers a message:

  * manual override (any installed chat model picked in the dropdown) is respected 100%
  * "auto" (default) inspects the message, attachment kind/size and history length:
      - photo attached                     -> vision model  (qwen2.5vl:7b)
      - long paste / log / big attachment  -> long context  (sbx-qwen4-32k)
      - code, debugging, planning, multi-step analysis, security
                                           -> deep model    (qwen4:35b-a3b)
      - everything else (short chat, status, lookups)
                                           -> fast model    (qwen2.5:14b)
  * if the preferred model is not installed, a fixed fallback chain is used and the
    reason says so.

Local Ollama is only ever contacted on loopback, with proxies disabled
(urllib.request.build_opener(urllib.request.ProxyHandler({}))).
Stdlib only. No shell, no eval/exec.
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request

AUTO = "auto"
OLLAMA_TAGS = "http://127.0.0.1:11434/api/tags"

# Role -> preferred model, then ordered fallbacks (first installed one wins).
ROLE_CHAINS = {
    "fast": ["qwen2.5:14b", "qwen2.5:7b", "qwen3:32b", "qwen4:35b-a3b"],
    "deep": ["qwen4:35b-a3b", "qwen3:32b", "qwen2.5-coder:14b", "qwen2.5:14b", "qwen2.5:7b"],
    "long": ["sbx-qwen4-32k:latest", "sbx-qwen4-32k", "qwen4:35b-a3b", "qwen3:32b", "qwen2.5:14b"],
    "vision": ["qwen2.5vl:7b"],
    "code": ["qwen2.5-coder:14b", "qwen4:35b-a3b", "qwen2.5:14b"],
}
ROLE_LABEL = {
    "fast": "fast chat",
    "deep": "deep reasoning",
    "long": "long context",
    "vision": "sees photos",
    "code": "code",
    "manual": "manual pick",
}

# Context thresholds (characters). ~4 chars per token.
LONG_CONTEXT_CHARS = 12000      # message + attachment + recent history
LONG_MESSAGE_CHARS = 6000       # a single pasted message / log

_CODE_PATTERNS = [
    r"```", r"\bdef\s+\w+\(", r"\bclass\s+\w+[:(]", r"\bimport\s+\w+", r"\bfunction\s*\w*\(",
    r"=>", r";\s*$", r"\bTraceback \(most recent call last\)", r"\b[A-Za-z]+Error\b", r"\bException\b",
    r"\bline \d+\b", r"#!/", r"\$\s*(python3?|pip|git|systemctl|curl|npm)\b",
]
_CODE_WORDS = {
    "code", "coding", "debug", "debugging", "bug", "bugs", "fix", "refactor", "script", "function",
    "python", "javascript", "typescript", "bash", "shell", "sql", "regex", "compile", "compiler",
    "stacktrace", "traceback", "syntax", "unit test", "unittest", "pytest", "api", "endpoint",
    "implement", "patch", "diff", "git", "repo", "repository", "dockerfile", "systemd", "crash",
}
_PLAN_WORDS = {
    "plan", "planning", "roadmap", "strategy", "architecture", "design", "compare", "comparison",
    "tradeoff", "tradeoffs", "trade-offs", "pros and cons", "analyze", "analyse", "analysis",
    "evaluate", "step by step", "step-by-step", "multi-step", "walk me through", "why does",
    "why did", "explain in detail", "in depth", "deep dive", "research", "break down", "outline",
    "prioritize", "prioritise", "decide", "decision",
}
_SECURITY_WORDS = {
    "security", "secure", "vulnerab", "cve", "exploit", "audit", "hardening", "permission",
    "firewall", "malware", "phishing", "suspicious", "threat", "credential", "secret leak",
    "prompt injection", "sandbox",
}
_FAST_WORDS = {
    "status", "hello", "hi", "hey", "thanks", "thank you", "what time", "weather", "remind",
    "summarize", "summary", "translate", "define", "meaning", "who is", "what is", "when is",
}

_CODE_RE = [re.compile(p, re.M) for p in _CODE_PATTERNS]
_NUMBERED_STEPS_RE = re.compile(r"(^|\n)\s*(\d+[.)]|[-*])\s+\S", re.M)


def _norm(name) -> str:
    return str(name or "").strip()


def _base(name: str) -> str:
    n = _norm(name)
    return n[: -len(":latest")] if n.endswith(":latest") else n


def _find_installed(wanted: str, installed: list) -> str | None:
    """Return the installed name matching wanted (':latest' tolerant), else None."""
    w = _norm(wanted)
    if not w:
        return None
    for n in installed:
        if n == w:
            return n
    wb = _base(w)
    for n in installed:
        if _base(n) == wb:
            return n
    return None


def chat_models_from_tags(tags: dict) -> list:
    """Filter an Ollama /api/tags payload to chat-capable models (drops embedding-only)."""
    out = []
    for m in (tags or {}).get("models", []) or []:
        if not isinstance(m, dict):
            continue
        name = _norm(m.get("name") or m.get("model"))
        if not name:
            continue
        caps = m.get("capabilities")
        if isinstance(caps, list) and "completion" not in caps:
            continue
        if caps is None and _base(name).startswith("bge-"):
            continue  # older Ollama without capabilities: bge-* are embedding models
        out.append(name)
    return out


def fetch_installed_models(url: str = OLLAMA_TAGS, timeout: float = 5.0) -> list:
    """GET local Ollama /api/tags with proxies disabled. Loopback only."""
    p = urllib.parse.urlsplit(url)
    if p.scheme != "http" or (p.hostname or "") not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("model_router only talks to local Ollama on loopback")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as r:
        data = json.loads(r.read(4_000_000).decode("utf-8", "replace"))
    return chat_models_from_tags(data)


def _hits(text_l: str, words) -> list:
    found = []
    for w in words:
        if " " in w or "-" in w:
            if w in text_l:
                found.append(w)
        elif re.search(r"\b" + re.escape(w) + r"\b", text_l):
            found.append(w)
    return found


def classify(message: str, attach_kind: str | None = None, attach_chars: int = 0,
             history_chars: int = 0) -> tuple:
    """Return (role, reason) for auto mode. Deterministic."""
    msg = str(message or "")
    msg_l = msg.lower()
    if attach_kind == "image":
        return "vision", "photo attached"
    total = len(msg) + int(attach_chars or 0) + int(history_chars or 0)
    if len(msg) + int(attach_chars or 0) >= LONG_MESSAGE_CHARS or total >= LONG_CONTEXT_CHARS:
        return "long", f"long context ({total} chars)"
    code_hits = [p.pattern for p in _CODE_RE if p.search(msg)]
    code_words = _hits(msg_l, _CODE_WORDS)
    sec_words = _hits(msg_l, _SECURITY_WORDS)
    plan_words = _hits(msg_l, _PLAN_WORDS)
    steps = len(_NUMBERED_STEPS_RE.findall(msg))
    if sec_words and (code_hits or code_words or plan_words or len(msg) > 200):
        return "deep", "security review"
    if code_hits or len(code_words) >= 1 and (len(msg) > 40 or code_hits):
        return "deep", "deep code"
    if code_words and len(code_words) >= 2:
        return "deep", "deep code"
    if plan_words or steps >= 3:
        return "deep", "planning / multi-step"
    if sec_words:
        return "deep", "security question"
    if code_words:
        return "deep", "deep code"
    return "fast", "fast chat"


def _pick_for_role(role: str, installed: list) -> tuple:
    chain = ROLE_CHAINS.get(role, ROLE_CHAINS["fast"])
    for i, cand in enumerate(chain):
        hit = _find_installed(cand, installed)
        if hit:
            return hit, i > 0, chain[0]
    return None, False, chain[0]


def route(message: str, requested: str | None = AUTO, installed: list | None = None,
          attach_kind: str | None = None, attach_chars: int = 0, history_chars: int = 0) -> dict:
    """Decide the model for one message.

    Returns dict: ok, model, role, reason, mode ("auto"|"manual"), badge, fallback (bool), error.
    """
    installed = [_norm(n) for n in (installed or []) if _norm(n)]
    req = _norm(requested).lower() if _norm(requested).lower() == AUTO else _norm(requested)

    if req and req != AUTO:
        hit = _find_installed(req, installed)
        if not hit:
            return {"ok": False, "model": None, "role": "manual", "mode": "manual", "fallback": False,
                    "reason": "manual pick", "badge": "",
                    "error": f"{req} is not an installed chat model on the rig."}
        return {"ok": True, "model": hit, "role": "manual", "mode": "manual", "fallback": False,
                "reason": "manual pick", "badge": f"{hit} \u00b7 manual pick", "error": None}

    if not installed:
        return {"ok": False, "model": None, "role": None, "mode": "auto", "fallback": False,
                "reason": "", "badge": "", "error": "No local Ollama chat models are reachable."}

    role, reason = classify(message, attach_kind, attach_chars, history_chars)

    if role == "vision":
        hit, fb, pref = _pick_for_role("vision", installed)
        if not hit:
            return {"ok": False, "model": None, "role": role, "mode": "auto", "fallback": False,
                    "reason": reason, "badge": "",
                    "error": "No photo-capable model (qwen2.5vl:7b) is installed on the rig."}
        return {"ok": True, "model": hit, "role": role, "mode": "auto", "fallback": False,
                "reason": reason, "badge": f"{hit} \u00b7 {reason}", "error": None}

    hit, fb, pref = _pick_for_role(role, installed)
    if not hit:
        hit = installed[0]
        fb, pref = True, ROLE_CHAINS[role][0]
    if fb:
        reason = f"{reason}; {pref} not installed, fell back"
    return {"ok": True, "model": hit, "role": role, "mode": "auto", "fallback": bool(fb),
            "reason": reason, "badge": f"{hit} \u00b7 {reason}", "error": None}


if __name__ == "__main__":
    import sys
    try:
        inst = fetch_installed_models()
    except Exception as e:  # noqa: BLE001
        print("ollama not reachable:", e.__class__.__name__, file=sys.stderr)
        inst = []
    print(json.dumps({"installed": inst, "route": route(" ".join(sys.argv[1:]) or "hello", AUTO, inst)}, indent=1))
