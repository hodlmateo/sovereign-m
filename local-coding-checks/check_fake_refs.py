#!/usr/bin/env python3
"""check_fake_refs.py - flag made-up citations in the ADDED lines of a diff.

A model sometimes writes a comment like "(12-10 QA)", "per ticket #123" or
"see notes/x.md" that points at something that does not exist. This script
scans comments (and docstring lines) on added lines of a unified diff, pulls out
what they cite, and checks each citation against evidence on this machine:

  file / doc refs   must exist in the project tree (relative to the repo root or the commented file's folder, or as a
                    basename found in the tree), or relative to an --extra-dir / the board dir
  ticket / issue    (#123, ticket 42, MSCO-131 ...) must appear in the board
                    (tasks.jsonl and board.md in --board / BOARD_DIR), in a git log message,
                    or in the ORIGINAL tree outside the added lines
  dated QA / notes  ("12-10 QA", "2026-12-10 review") must appear verbatim in the
                    original tree, or match a git commit / board row from that
                    date that also mentions the same word (QA, review, ...)

URLs and PEP/RFC/CVE style external ids cannot be checked offline; they are
listed as UNCHECKED and do not fail the run.

usage: check_fake_refs.py DIFF [--strip PREFIX] [--root DIR] [--tree DIR]
                               [--git DIR] [--board DIR] [--out FILE] [--quiet]
  DIFF      unified diff file ("-" for stdin)
  --strip   path prefix to remove from +++ paths (repeatable; a/ and b/ always removed)
  --root    ORIGINAL project dir: evidence for ids/dates and base for file refs (repeatable)
  --tree    post-change project dir: file refs may point here too (repeatable)
  --git     git repo whose log counts as evidence (repeatable; --root's .git is used automatically)
  --board   optional board / tracker dir whose tasks.jsonl and board.md count as evidence (default: env BOARD_DIR, else none)
  --extra-dir  extra dir searched for file refs (repeatable), for example a shared docs folder
  --out     write the flagged list here (only written when something is flagged)
exit: 0 nothing flagged | 4 at least one citation could not be found | 2 usage error
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

TEXT_EXT = {".md", ".py", ".sh", ".json", ".jsonl", ".txt", ".toml", ".yaml", ".yml", ".cfg", ".ini",
            ".html", ".htm", ".js", ".ts", ".rst", ".csv", ".sql", ".css", ".service", ".timer", ".conf", ""}
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", "node_modules", ".venv", "venv"}
FILE_EXT = r"(?:md|py|sh|json|jsonl|txt|toml|ya?ml|cfg|ini|html?|js|ts|rst|log|csv|sql|db|service|timer|conf)"
CUE = (r"(?:see|per|cf\.?|refs?\.?|references?|according\s+to|documented\s+in|described\s+in|noted\s+in|"
       r"defined\s+in|specified\s+in|as\s+in|spec\s+in|details\s+in|explained\s+in)")
FILE_RE = re.compile(r"(?i)\b" + CUE + r"\s*:?\s*[\x60'\"(\[]*((?:[\w.\-~]+/)*[\w.\-]+\." + FILE_EXT + r")\b")
TICKET_WORD = r"(?:ticket|issue|bug|pr|pull\s+request|task|card|story|jira)s?"
TICKET_RES = [
    re.compile(r"(?i)\b" + TICKET_WORD + r"\s*:?\s*#\s*(\d{1,7})\b"),
    re.compile(r"(?i)\b" + TICKET_WORD + r"\s+(\d{1,7})\b(?!\s*(?:of|/|steps?))"),
    re.compile(r"(?i)\b(?:per|see|fixes|fixed|closes|ref|refs|resolves)\s+#(\d{1,7})\b"),
    re.compile(r"(?i)\b" + TICKET_WORD + r"\s*:?\s*([A-Z][A-Z0-9]{1,9}-\d{1,6})\b"),
    re.compile(r"\b([A-Z][A-Z0-9]{1,9}-\d{1,6})\b"),
]
NOT_TICKETS = {"UTF", "SHA", "ISO", "AES", "RSA", "TLS", "SSL", "HTTP", "ASCII", "IPV", "GPT", "QWEN", "LLM",
               "USB", "CRC", "MD", "TCP", "UDP", "ECDSA", "ED", "X", "UTC", "RFC", "PEP", "CVE", "CWE", "BIP", "EIP"}
EXTERNAL_RE = re.compile(r"\b(?:RFC|PEP|CVE|CWE|BIP|EIP)[ -]?\d{1,6}(?:-\d+)?\b", re.I)
DATE = r"(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[-/]\d{1,2}(?:[-/]\d{2,4})?)"
KW = r"(?:QA|review(?:ed)?|notes?|meeting|call|audit|standup|retro|sync|decision|decided|feedback|discussion|findings)"
DATE_RES = [
    re.compile(r"(?i)(?<![\w.])(" + DATE + r")\)?[\s,:;\-]{0,3}(" + KW + r")\b"),
    re.compile(r"(?i)\b(" + KW + r")\s+(?:on|of|from|dated)?\s*(" + DATE + r")\b"),
]
UNDATED_RE = re.compile(r"(?i)\b(?:per|see|from|according\s+to)\s+(?:the\s+)?(QA|review|audit|meeting|standup|retro)\s+"
                        r"(notes?|feedback|findings|doc|document|ticket)\b")
URL_RE = re.compile(r"https?://\S+")
BARE_DOC_RE = re.compile(r"(?<![\w/.~:-])((?:[\w.\-]+/)+[\w.\-]+\.(?:md|rst|txt))\b")


def read_text(p: Path, limit: int = 600_000) -> str:
    try:
        if p.stat().st_size > limit:
            return ""
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def iter_files(root: Path):
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        for fn in fns:
            yield Path(dp) / fn


class Evidence:
    def __init__(self, roots, trees, gits, board, extra=()):
        self.roots = [Path(r).resolve() for r in roots]
        self.trees = [Path(t).resolve() for t in trees]
        self.board = Path(board).expanduser() if board else None
        self.extra = [Path(e).expanduser() for e in extra]
        self.gits = []
        for g in list(gits) + [str(r) for r in self.roots]:
            gp = Path(g)
            if (gp / ".git").exists() and gp.resolve() not in self.gits:
                self.gits.append(gp.resolve())
        self._root_text = None
        self._board_text = None
        self._git_msgs = None
        self._names = None

    def root_text(self):
        if self._root_text is None:
            parts = []
            for r in self.roots:
                for f in iter_files(r):
                    if f.suffix.lower() in TEXT_EXT:
                        parts.append(read_text(f))
            self._root_text = "\n".join(parts)
        return self._root_text

    def board_lines(self):
        if self._board_text is None:
            lines = []
            for name in ("tasks.jsonl", "board.md"):
                if self.board:
                    lines += read_text(self.board / name, 5_000_000).splitlines()
            self._board_text = lines
        return self._board_text

    def git_msgs(self):
        """list of (iso_date, message) over all given repos"""
        if self._git_msgs is None:
            out = []
            for g in self.gits:
                try:
                    r = subprocess.run(["git", "-C", str(g), "log", "--all", "--date=format:%Y-%m-%d",
                                        "--format=%ad%x1f%B%x1e"], capture_output=True, text=True, timeout=60)
                except (OSError, subprocess.TimeoutExpired):
                    continue
                for rec in r.stdout.split("\x1e"):
                    if "\x1f" in rec:
                        d, m = rec.split("\x1f", 1)
                        out.append((d.strip(), m))
            self._git_msgs = out
        return self._git_msgs

    def all_names(self):
        if self._names is None:
            names = {}
            for base in self.roots + self.trees:
                for f in iter_files(base):
                    names.setdefault(f.name, []).append(f)
            self._names = names
        return self._names

    # --- checks -------------------------------------------------------
    def file_exists(self, ref: str, relfile: str):
        ref_clean = ref.lstrip("./") if not ref.startswith("~") else ref
        cands = []
        for base in self.roots + self.trees:
            cands.append(base / ref_clean)
            cands.append((base / relfile).parent / ref_clean)
        cands += [e / ref_clean for e in self.extra]
        if self.board:
            cands.append(self.board / ref_clean)
        if ref.startswith("~"):
            cands.append(Path(os.path.expanduser(ref)))
        if ref.startswith("/"):
            cands.append(Path(ref))
        for c in cands:
            if c.is_file():
                return f"exists: {c}"
        if "/" not in ref and Path(ref).name in self.all_names():
            return "exists: basename found in tree"
        return None

    def id_known(self, ident: str, hashform: bool):
        pats = [ident]
        if ident.isdigit():
            pats = ["#" + ident]
        needle = re.compile(r"(?<![\w-])" + re.escape(pats[0]) + r"(?!\w)")
        for line in self.board_lines():
            if needle.search(line):
                return "found in board"
        for _, msg in self.git_msgs():
            if needle.search(msg):
                return "found in git log"
        if ident.isdigit():
            # bare numbers: also accept "<word> 123" in the original tree outside the diff
            n2 = re.compile(r"(?i)\b" + TICKET_WORD + r"\s*#?\s*" + ident + r"\b")
            if n2.search(self.root_text()):
                return "found in original tree"
        elif needle.search(self.root_text()):
            return "found in original tree"
        return None

    def date_known(self, date: str, kw: str, text: str):
        norm = lambda s: re.sub(r"\s+", " ", s.lower())
        if norm(text) in norm(self.root_text()):
            return "same citation already in original tree"
        md = date_md(date)
        if md is None:
            return None
        kwl = kw.lower().rstrip("s")
        for d, msg in self.git_msgs():
            if (d[5:7], d[8:10]) == md and kwl in msg.lower():
                return "git commit from that day mentions it"
        for line in self.board_lines():
            if kwl in line.lower() and date_in_line(md, line):
                return "board row from that day mentions it"
        return None


def date_md(date: str):
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", date)
    if m:
        return (f"{int(m.group(2)):02d}", f"{int(m.group(3)):02d}")
    m = re.fullmatch(r"(\d{1,2})[-/](\d{1,2})(?:[-/]\d{2,4})?", date)
    if m:
        return (f"{int(m.group(1)):02d}", f"{int(m.group(2)):02d}")
    return None


MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def date_in_line(md, line: str) -> bool:
    mm, dd = md
    if re.search(rf"\d{{4}}-{mm}-{dd}\b", line) or re.search(rf"(?<!\d){int(mm)}[-/]{int(dd)}(?!\d)", line):
        return True
    mon = MONTHS[int(mm) - 1]
    return bool(re.search(rf"(?i)\b{mon}[a-z]*\.?\s+{int(dd)}\b", line))


def comment_text(line: str, relfile: str, state: dict):
    """Return the comment/docstring part of one added line, or None."""
    ext = Path(relfile).suffix.lower()
    s = line
    if ext == ".py":
        n = len(re.findall(r'"""|\'\'\'', s))
        was_in = state.get("doc", False)
        if n % 2 == 1:
            state["doc"] = not was_in
        if was_in or n:
            return s
    parts = []
    m = re.search(r"(?:^|\s)#(?![!\[])\s?(.*)$", s)
    if m and ext not in (".js", ".ts", ".css", ".html", ".htm", ".json"):
        parts.append(m.group(1))
    m = re.search(r"(?<!:)//\s?(.*)$", s)
    if m:
        parts.append(m.group(1))
    for m in re.finditer(r"/\*+\s?(.*?)(?:\*/|$)", s):
        parts.append(m.group(1))
    m = re.match(r"^\s*\*\s(.*)$", s)
    if m:
        parts.append(m.group(1))
    for m in re.finditer(r"<!--\s*(.*?)\s*(?:-->|$)", s):
        parts.append(m.group(1))
    m = re.match(r"^\s*(?:--|;;)\s?(.*)$", s)
    if m:
        parts.append(m.group(1))
    return " ".join(parts) if parts else None


def citations(text: str):
    """yield (kind, token, matched_text)"""
    text = URL_RE.sub(lambda m: "", text)
    seen = set()

    def add(kind, token, matched):
        key = (kind, token)
        if key not in seen:
            seen.add(key)
            out.append((kind, token, matched))

    out = []
    for m in FILE_RE.finditer(text):
        add("file", m.group(1), m.group(0))
    for m in BARE_DOC_RE.finditer(text):
        add("file", m.group(1), m.group(0))
    for rx in TICKET_RES:
        for m in rx.finditer(text):
            tok = m.group(1)
            if not re.search(r"\d", tok):
                continue
            if not tok.isdigit() and tok.split("-")[0].upper() in NOT_TICKETS:
                continue
            if EXTERNAL_RE.search(m.group(0)):
                continue
            add("ticket", tok, m.group(0))
    for rx in DATE_RES:
        for m in rx.finditer(text):
            g = m.groups()
            date, kw = (g[0], g[1]) if re.match(r"\d", g[0]) else (g[1], g[0])
            add("dated-note", f"{date} {kw}", m.group(0))
    for m in UNDATED_RE.finditer(text):
        add("undated-note", m.group(0).lower(), m.group(0))
    return out


def parse_diff(text: str, strips):
    """yield (relfile, lineno, added_text, state_dict)"""
    cur = None
    ln = 0
    state = {}
    for raw in text.splitlines():
        if raw.startswith("+++ "):
            p = raw[4:].split("\t")[0].strip()
            if p == "/dev/null":
                cur = None
                continue
            for s in strips:
                if p.startswith(s):
                    p = p[len(s):]
                    break
            else:
                if p.startswith(("a/", "b/")):
                    p = p[2:]
            cur = p.lstrip("/") if not strips else p
            state = {}
            continue
        if raw.startswith("--- "):
            continue
        m = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", raw)
        if m:
            ln = int(m.group(1))
            state = {}
            continue
        if cur is None:
            continue
        if raw.startswith("+"):
            yield cur, ln, raw[1:], state
            ln += 1
        elif raw.startswith(" "):
            ln += 1


def scan(diff_text: str, ev: Evidence, strips):
    flagged, ok, unchecked = [], [], []
    for relfile, ln, text, state in parse_diff(diff_text, strips):
        c = comment_text(text, relfile, state)
        if not c:
            continue
        for u in URL_RE.findall(c):
            unchecked.append((relfile, ln, "url", u, "cannot be checked offline"))
        for ext in EXTERNAL_RE.findall(c):
            unchecked.append((relfile, ln, "external-id", ext, "cannot be checked offline"))
        for kind, token, matched in citations(c):
            if kind == "file":
                why = ev.file_exists(token, relfile)
            elif kind == "ticket":
                why = ev.id_known(token, matched.lstrip().startswith("#"))
            elif kind == "dated-note":
                date, kw = token.split(" ", 1)
                why = ev.date_known(date, kw, matched)
            else:
                why = ev.date_known("", "", matched)
            rec = (relfile, ln, kind, token, why)
            (ok if why else flagged).append(rec)
    return flagged, ok, unchecked


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="flag made-up citations in added diff lines")
    ap.add_argument("diff")
    ap.add_argument("--strip", action="append", default=[])
    ap.add_argument("--root", action="append", default=[])
    ap.add_argument("--tree", action="append", default=[])
    ap.add_argument("--git", action="append", default=[])
    ap.add_argument("--board", default=os.environ.get("BOARD_DIR", ""))
    ap.add_argument("--extra-dir", action="append", default=[])
    ap.add_argument("--out", default="")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--json", action="store_true")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 2 if e.code else 0
    try:
        text = sys.stdin.read() if a.diff == "-" else Path(a.diff).read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        print(f"check_fake_refs: cannot read diff: {e}", file=sys.stderr)
        return 2
    extra_git = [g for g in a.git]
    ev = Evidence(a.root, a.tree, extra_git, a.board, a.extra_dir)
    flagged, ok, unchecked = scan(text, ev, a.strip)
    lines = [f"FLAG {f}:{ln} {k} '{t}' - not found (checked: project tree, board, git log)" for f, ln, k, t, _ in flagged]
    if a.json:
        print(json.dumps({"flagged": [list(x[:4]) for x in flagged], "verified": [list(x) for x in ok],
                          "unchecked": [list(x[:4]) for x in unchecked]}))
    elif not a.quiet:
        for f, ln, k, t, why in ok:
            print(f"ok   {f}:{ln} {k} '{t}' ({why})")
        for f, ln, k, t, why in unchecked:
            print(f"skip {f}:{ln} {k} '{t}' ({why})")
        for l in lines:
            print(l)
        print(f"check_fake_refs: {len(flagged)} flagged, {len(ok)} verified, {len(unchecked)} unchecked")
    if flagged:
        if a.out:
            Path(a.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
