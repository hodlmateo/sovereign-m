"""Scrub anything that looks like a credential out of text before it reaches a log.

The guardian records commands and paths, never secrets. cmdguard sees the RAW command in memory;
only this redacted form is ever written. Over-redaction is the safe failure.
"""
import re

R = "[REDACTED]"
_RULES = [
    (re.compile(r"(?i)(authorization\s*[:=]\s*)(?:bearer\s+|basic\s+|token\s+)?[^\s'\"]+"), r"\1" + R),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{6,}"), r"\1 " + R),
    (re.compile(r"(?i)(--?[a-z0-9_-]*(?:token|secret|passw(?:or)?d|passwd|api[-_]?key|apikey|credential|private[-_]?key|auth)"
                r"[a-z0-9_-]*)([= ]+)(\S+)"), r"\1\2" + R),
    (re.compile(r"(?i)\b([A-Z0-9_]*(?:TOKEN|SECRET|PASSW(?:OR)?D|API_?KEY|CREDENTIAL|PRIVATE_?KEY|AUTH)[A-Z0-9_]*)=(\S+)"),
     r"\1=" + R),
    (re.compile(r"(://[^/\s:@]+:)[^@\s/]+(@)"), r"\1" + R + r"\2"),
    (re.compile(r"\b(?:sk|pk|rk)[-_][A-Za-z0-9_-]{12,}|\bxox[abprs]-[A-Za-z0-9-]{8,}|\bgh[pousr]_[A-Za-z0-9]{12,}|"
                r"\bgithub_pat_[A-Za-z0-9_]{12,}|\bglpat-[A-Za-z0-9_-]{12,}|\bAKIA[0-9A-Z]{12,}|\bAIza[0-9A-Za-z_-]{20,}|"
                r"\bya29\.[0-9A-Za-z_-]{12,}"), R),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}"), R),     # JWT
    (re.compile(r"\b[A-Fa-f0-9]{32,}\b"), R),
    (re.compile(r"(?<![A-Za-z0-9/._-])[A-Za-z0-9+/_-]{40,}={0,2}(?![A-Za-z0-9/._-])"), R),   # long opaque blobs (not paths)
]


def redact(text, limit=400):
    s = "" if text is None else str(text)
    for rx, repl in _RULES:
        s = rx.sub(repl, s)
    s = "".join(ch if ch >= " " or ch in "\t" else " " for ch in s)
    return s if len(s) <= limit else s[:limit] + "…"
