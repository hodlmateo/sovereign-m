import ast
from pathlib import Path

from m_trader import DISCLAIMER

ROOT = Path(__file__).resolve().parents[1]
BANNED = {"socket", "http", "urllib", "requests", "httpx", "aiohttp", "ssl", "ftplib", "smtplib"}


def test_disclaimer_is_the_required_notice():
    assert DISCLAIMER == "Paper trading demo, not financial advice."


def test_package_has_no_network_imports_or_urls():
    sources = [path for path in ROOT.rglob("*.py") if "tests" not in path.parts]
    assert len(sources) >= 12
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
