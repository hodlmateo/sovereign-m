"""Scan the checkout for the kinds of leaks this public demo must not carry."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP = {".git", ".venv", "var", "__pycache__", ".pytest_cache", ".mypy_cache"}

EMAIL = re.compile(
    r"[A-Za-z0-9._%+\-]+"
    + "@"
    + r"[A-Za-z0-9.\-]+"
    + r"\.[A-Za-z]{2,}"
)
IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
TAX_NUMBER = re.compile(r"\b\d{2}-\d{7}\b")
TAX_WORD = re.compile(r"\b" + ("E" + "IN") + r"\b")
# Built in pieces so this file does not contain the marker it searches for.
_MESH = "ta" + "il"
MESH_WORD = re.compile(r"\b" + _MESH + r"\b", re.IGNORECASE)
MESH_NET = re.compile(_MESH + "scale", re.IGNORECASE)
# User home paths (built in pieces so examples stay generic).
HOME_UNIX = re.compile(r"/ho" + r"me/" + r"[A-Za-z0-9._-]+")
HOME_MAC = re.compile(r"/Us" + r"ers/" + r"[A-Za-z0-9._-]+")
HOME_TILDE = re.compile(r"~/" + r"[A-Za-z0-9._/-]+")
# The one published contact link allowed in any path. Built in pieces so this file does not
# contain an address. It must match exactly: a longer or different address still fails.
_AT = "@"
ALLOWED_MAILTO = re.compile(
    r"(?<![A-Za-z0-9])mailto:vanhornsi" + _AT + r"pm\.me(?![A-Za-z0-9_%+\-@]|\.[A-Za-z0-9])"
)


# Exact JSON-LD email line on the framed site pages: only the published contact address.
ALLOWED_JSONLD_EMAIL = re.compile(r'^\s*"email":\s*"vanhornsi' + _AT + r'pm\.me",?\s*$')


# The published business address, built in pieces like the patterns above.
BUSINESS_ADDRESS = "vanhornsi" + _AT + "pm.me"


def _is_site_page(relative: str) -> bool:
    """The public site pages that publish the business contact link."""
    return relative == "docs/index.html" or (
        relative.startswith("docs/pages/") and relative.endswith(".html")
    )


def _only_business_address(line: str) -> bool:
    """True when the line has at least one address and every address is exactly the business one."""
    found = False
    for match in EMAIL.finditer(line):
        found = True
        if match.group(0) != BUSINESS_ADDRESS:
            return False
        before = line[match.start() - 1] if match.start() > 0 else ""
        after = line[match.end()] if match.end() < len(line) else ""
        nxt = line[match.end() + 1] if match.end() + 1 < len(line) else ""
        if before.isalnum() or before in "._%+-" or after.isalnum() or after in "_%+-@":
            return False
        if after == "." and nxt.isalnum():
            return False
    return found


def _email_problem(relative: str, line: str) -> bool:
    """True when the line carries an address the public tree may not contain."""
    if (relative.startswith("docs/pages/") and relative.endswith(".html")
            and ALLOWED_JSONLD_EMAIL.match(line)):
        return False
    # Site pages: a mailto: line passes only when every address on it is the business address
    # (for example a contact link whose visible text is the same address). Any other address
    # fails, including in mailto: form.
    if _is_site_page(relative) and "mailto:" in line and _only_business_address(line):
        return False
    # Extra allowance, any path: only the exact published contact mailto. Everything else is
    # still checked after that exact string is removed.
    return bool(EMAIL.search(ALLOWED_MAILTO.sub("", line)))


def test_checkout_has_no_contact_address_or_mesh_markers():
    problems: list[str] = []
    for path in _files():
        text = _read(path)
        if text is None:
            continue
        relative = path.relative_to(ROOT).as_posix()
        for line_no, line in enumerate(text.splitlines(), start=1):
            if _email_problem(relative, line):
                problems.append(f"{relative}:{line_no} email")
            if IPV4.search(line):
                problems.append(f"{relative}:{line_no} ip")
            if TAX_NUMBER.search(line) or TAX_WORD.search(line):
                problems.append(f"{relative}:{line_no} tax-id")
            if MESH_NET.search(line) or MESH_WORD.search(line):
                problems.append(f"{relative}:{line_no} mesh-word")
            if HOME_UNIX.search(line) or HOME_MAC.search(line) or HOME_TILDE.search(line):
                problems.append(f"{relative}:{line_no} home-path")
    assert problems == []


def _files():
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP for part in path.parts):
            continue
        yield path


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None


def test_only_the_exact_contact_mailto_is_allowed_outside_docs():
    ok = "mailto:vanhornsi" + _AT + "pm.me"
    page = "security-selfcheck/demo/index.html"
    assert not _email_problem(page, '<a href="' + ok + '">Email</a>')
    assert not _email_problem("README.md", "Write to " + ok + ".")


def test_other_addresses_and_near_misses_still_fail_outside_docs():
    page = "security-selfcheck/demo/index.html"
    bad = [
        "mailto:someone" + _AT + "example.com",
        "someone" + _AT + "example.com",
        "vanhornsi" + _AT + "pm.me",  # the address without the exact mailto: form
        "mailto:vanhornsi" + _AT + "pm.me.evil",
        "mailto:vanhornsi" + _AT + "pm.mex",
        "mailto:xvanhornsi" + _AT + "pm.me",
        "mailto:vanhornsi" + _AT + "pm.me" + _AT + "evil.test",
        "mailto:vanhornsi" + _AT + "pm.me and mailto:someone" + _AT + "example.com",
    ]
    for line in bad:
        assert _email_problem(page, line), line
        assert _email_problem("README.md", line), line


def test_docs_rule_is_no_looser_than_before():
    # Tightened 2026-11-29: a mailto: line in docs/ no longer passes on its own.
    # A bare address in docs/ still fails.
    assert _email_problem("docs/index.html", "mailto:someone" + _AT + "example.com")
    assert _email_problem("docs/index.html", "contact someone" + _AT + "example.com")


JSONLD_OK = '   "email": "vanhornsi' + _AT + 'pm.me",'


def test_jsonld_email_line_is_allowed_on_site_pages():
    assert not _email_problem("docs/pages/www.html", JSONLD_OK)
    assert not _email_problem("docs/pages/request.html", JSONLD_OK.rstrip(","))


def test_jsonld_email_line_still_fails_outside_site_pages():
    for path in ["README.md", "sovereign_m/cli.py", "docs/index.html", "docs/pages/notes.md"]:
        assert _email_problem(path, JSONLD_OK), path


def test_jsonld_email_near_misses_still_fail_on_site_pages():
    page = "docs/pages/www.html"
    bad = [
        '   "email": "someone' + _AT + 'example.com",',
        '   "email": "vanhornsi' + _AT + 'pm.me.evil",',
        '   "email": "vanhornsi' + _AT + 'pm.me", "x": "other' + _AT + 'example.com",',
        "Write to vanhornsi" + _AT + "pm.me for help.",
    ]
    for line in bad:
        assert _email_problem(page, line), line
    assert _email_problem("docs/index.html", "Write to vanhornsi" + _AT + "pm.me for help.")


def test_business_mailto_passes_on_site_pages():
    for page in ["docs/index.html", "docs/pages/www.html", "docs/pages/request.html"]:
        assert not _email_problem(page, '<a href="mailto:' + BUSINESS_ADDRESS + '">Email</a>'), page
        assert not _email_problem(
            page, '<a href="mailto:' + BUSINESS_ADDRESS + '?subject=Hi">' + BUSINESS_ADDRESS + "</a>."
        ), page


def test_other_mailto_fails_in_docs():
    for page in ["docs/index.html", "docs/pages/www.html", "docs/guardian.md"]:
        assert _email_problem(page, '<a href="mailto:someone' + _AT + 'example.com">Email</a>'), page


def test_business_mailto_near_misses_fail_on_site_pages():
    page = "docs/pages/www.html"
    bad = [
        '<a href="mailto:' + BUSINESS_ADDRESS + '.evil">Email</a>',
        '<a href="mailto:x' + BUSINESS_ADDRESS + '">Email</a>',
        '<a href="mailto:other' + _AT + 'pm.me">Email</a>',
        '<a href="mailto:' + BUSINESS_ADDRESS + '">Email</a> or someone' + _AT + "example.com",
        '<a href="mailto:' + BUSINESS_ADDRESS + '">Email</a> <a href="mailto:someone' + _AT + 'example.com">x</a>',
    ]
    for line in bad:
        assert _email_problem(page, line), line


def test_bare_business_address_in_prose_still_fails_in_docs():
    for page in ["docs/index.html", "docs/pages/www.html", "docs/guardian.md"]:
        assert _email_problem(page, "Write to " + BUSINESS_ADDRESS + " for help."), page
