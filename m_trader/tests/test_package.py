import ast
from pathlib import Path

from m_trader import DISCLAIMER

ROOT = Path(__file__).resolve().parents[1]
BANNED = {"socket", "http", "urllib", "requests", "httpx", "aiohttp", "ssl", "ftplib", "smtplib"}


def test_disclaimer_is_the_required_notice():
    assert DISCLAIMER == "Paper trading demo, not financial advice."


def test_package_has_no_network_imports_or_urls():
    sources = [path for path in ROOT.rglob("*.py") if "tests" not in path.parts]
    assert len(sources) >= 17
    for path in sources:
        text = path.read_text(encoding="utf-8")
        assert "://" not in text, path
        for node in ast.walk(ast.parse(text)):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module.split(".")[0]]
            assert not (set(names) & BANNED), path


def test_only_standard_library_and_the_package_are_imported():
    import sys

    allowed = set(sys.stdlib_module_names) | {"m_trader"}
    for path in ROOT.rglob("*.py"):
        if "tests" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module.split(".")[0]]
            else:
                continue
            assert set(names) <= allowed, (path, names)


def _sources():
    return [path for path in ROOT.rglob("*.py") if "tests" not in path.parts]


def test_the_phase_two_modules_are_in_the_scanned_set():
    names = {path.relative_to(ROOT).as_posix() for path in _sources()}
    assert {"adapters/ledger_sqlite.py", "adapters/prices.py", "eval/report.py"} <= names


def test_sqlite_is_only_opened_read_only_and_only_in_the_ledger_adapter():
    for path in _sources():
        text = path.read_text(encoding="utf-8")
        relative = path.relative_to(ROOT).as_posix()
        if relative == "adapters/ledger_sqlite.py":
            assert text.count("sqlite3.connect(") == 1
            assert "?mode=ro" in text and "query_only" in text
        else:
            assert "sqlite3.connect(" not in text, relative


def test_the_ledger_adapter_has_no_write_sql():
    import re

    text = (ROOT / "adapters" / "ledger_sqlite.py").read_text(encoding="utf-8")
    writes = re.findall(
        r"\b(INSERT|UPDATE|DELETE|DROP|CREATE|ALTER|REPLACE|VACUUM|ATTACH|PRAGMA\s+journal_mode)\b",
        text,
    )
    assert writes == []


def test_the_package_never_reaches_into_the_live_desk_code():
    for path in _sources():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module.split(".")[0]]
            else:
                continue
            assert "sovereign_m" not in names and "mlite" not in names, path
