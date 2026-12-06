"""Local-AI-rig checks for security-selfcheck 1.1.2. Fixtures stay under tmp."""

from __future__ import annotations

import importlib.util
import ipaddress
import json
import os
import pickle
import pickletools
import struct
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "security-selfcheck" / "security_selfcheck.py"
SPEC = importlib.util.spec_from_file_location("security_selfcheck_ai", SCRIPT)
assert SPEC and SPEC.loader
mod = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = mod
SPEC.loader.exec_module(mod)

REAL_IMPLICIT = mod.implicit_local_rules_path
LOOP = str(ipaddress.IPv4Address(0x7F000001))
WILD = str(ipaddress.IPv4Address(0))
MESH = str(ipaddress.IPv4Address(0x64400001))
LAN = str(ipaddress.IPv4Address(0xC0A80001))
FOREIGN = str(ipaddress.IPv4Address(0xC0000201))
HOME_MARK = "/ho" + "me/"
SCRIPT_MARK = "<" + "script"


def _ok(check_id: str, title: str) -> mod.Finding:
    return mod.Finding(check_id=check_id, title=title, status="OK", summary="ok")


@pytest.fixture(autouse=True)
def _no_implicit_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SOVEREIGN_SELFCHECK_LOCAL", raising=False)
    monkeypatch.setattr(mod, "implicit_local_rules_path", lambda: None)


def _patch_legacy(monkeypatch: pytest.MonkeyPatch) -> None:
    names = {
        "check_auth": "auth",
        "check_persistence": "persistence",
        "check_listen": "listen",
        "check_firewall_updates": "firewall_updates",
        "check_antivirus": "antivirus",
        "check_canary": "canary",
        "check_backup": "backup",
    }
    for attr, check_id in names.items():
        monkeypatch.setattr(mod, attr, lambda *args, check_id=check_id, **kwargs: _ok(check_id, check_id))


def _gguf() -> bytes:
    return b"GGUF" + struct.pack("<IQQ", 3, 0, 0)


def _model_rules(root: Path) -> dict:
    return {"model_integrity": {
        "roots": {"models": {"path": str(root), "globs": ["**/*"]}},
        "pickle_allowlist": [],
        "time_budget_s": 30,
        "file_cap": 50,
    }}


def test_version_is_1_1_2() -> None:
    assert mod.VERSION == "1.1.2"


def test_plain_json_keeps_old_shape(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _patch_legacy(monkeypatch)
    for name in ("check_model_integrity", "check_prompt_injection", "check_ai_exposure", "check_agent_secrets"):
        monkeypatch.setattr(mod, name, lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError(name)))
    assert mod.main(["--json", "--no-color"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "schema_version" not in payload
    assert [row["check"] for row in payload["checks"]] == list(mod.LEGACY_CHECK_IDS)
    assert payload["version"] == "1.1.2"
    assert set(payload) == {"tool", "version", "mode", "rules", "checks", "summary"}


def test_json_alone_is_not_ai_mode() -> None:
    args = mod.build_parser().parse_args(["--json"])
    assert mod._ai_requested(args) is False


def test_new_flag_requests_ai_mode(tmp_path: Path) -> None:
    args = mod.build_parser().parse_args(["--html", str(tmp_path / "dash.html")])
    assert mod._ai_requested(args) is True
    assert mod._ai_requested(mod.build_parser().parse_args(["--only", "auth"])) is True


def test_implicit_file_requests_ai_mode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(mod, "implicit_local_rules_path", lambda: tmp_path / "rules.local.json")
    assert mod._ai_requested(mod.build_parser().parse_args([])) is True


def test_implicit_path_from_xdg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert REAL_IMPLICIT() is None
    folder = tmp_path / "sovereign-selfcheck"
    folder.mkdir()
    target = folder / "rules.local.json"
    target.write_text("{}\n", encoding="utf-8")
    assert REAL_IMPLICIT() == target


def test_implicit_path_from_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    target = tmp_path / "local.json"
    monkeypatch.setenv("SOVEREIGN_SELFCHECK_LOCAL", str(target))
    assert REAL_IMPLICIT() == target


def test_update_requires_baseline() -> None:
    with pytest.raises(SystemExit):
        mod.main(["--update"])


def test_merge_extra_dict_and_list() -> None:
    base = {
        "ai_exposure": {"ports": {"11434": "ollama"}, "extra_ports": {"8080": "open-webui"}},
        "agent_secrets": {"bypass_flags": ["--yolo"]},
    }
    overlay = {
        "ai_exposure": {"extra_ports_extra": {"8502": "extension-api"}, "probe": True},
        "agent_secrets": {"bypass_flags_extra": ["--no-confirm"]},
    }
    merged = mod.merge_rules(base, overlay)
    assert merged["ai_exposure"]["extra_ports"]["8080"] == "open-webui"
    assert merged["ai_exposure"]["extra_ports"]["8502"] == "extension-api"
    assert merged["ai_exposure"]["probe"] is True
    assert merged["ai_exposure"]["ports"]["11434"] == "ollama"
    assert merged["agent_secrets"]["bypass_flags"] == ["--yolo", "--no-confirm"]


def test_display_path_hides_home() -> None:
    shown = mod.display_path(Path.home() / "example.env")
    assert shown == "<HOME>/example.env"
    assert HOME_MARK not in shown


def test_redact_public_hides_address_home_and_mesh_word() -> None:
    product = "ta" + "ilscale"
    short = "ta" + "il"
    raw = f"{Path.home() / 'example.env'} {LOOP} {product} {short}"
    clean = mod.redact_public(raw)
    assert HOME_MARK not in clean
    assert LOOP not in clean
    assert product not in clean
    assert "loopback" in clean
    assert "mesh-vpn" in clean


def test_model_dirty_fires_and_clean_is_quiet(tmp_path: Path) -> None:
    dirty = tmp_path / "dirty"
    (dirty / "blobs").mkdir(parents=True)
    good = dirty / "good.gguf"
    good.write_bytes(_gguf())
    state = tmp_path / "state-dirty"
    rules = _model_rules(dirty)
    mod.check_model_integrity(rules, state_dir=state, write_baseline=True)
    good.write_bytes(good.read_bytes() + b"x")
    (dirty / "bad.gguf").write_bytes(b"NOPE" + b"\x00" * 16)
    (dirty / "blobs" / ("sha256-" + ("ab" * 32))).write_bytes(b"not-the-name")
    (dirty / "evil.pt").write_bytes(b"cposix\nsystem\np0\n.")
    fired = mod.check_model_integrity(rules, state_dir=state)
    assert fired.status in {"WARN", "FAIL", "ALERT"}
    clean = tmp_path / "clean"
    (clean / "blobs").mkdir(parents=True)
    (clean / "clean.gguf").write_bytes(_gguf())
    header = b"{}"
    (clean / "clean.safetensors").write_bytes(struct.pack("<Q", len(header)) + header)
    blob = b"blob-clean"
    (clean / "blobs" / f"sha256-{__import__('hashlib').sha256(blob).hexdigest()}").write_bytes(blob)
    state_clean = tmp_path / "state-clean"
    clean_rules = _model_rules(clean)
    mod.check_model_integrity(clean_rules, state_dir=state_clean, write_baseline=True)
    quiet = mod.check_model_integrity(clean_rules, state_dir=state_clean)
    assert quiet.status == "OK"


def test_baseline_not_written_without_flag(tmp_path: Path) -> None:
    root = tmp_path / "models"
    root.mkdir()
    (root / "clean.gguf").write_bytes(_gguf())
    state = tmp_path / "state"
    mod.check_model_integrity(_model_rules(root), state_dir=state, write_baseline=False)
    assert not (state / "baseline.json").exists()


def test_baseline_created_mode_0600_and_update_keeps_prev(tmp_path: Path) -> None:
    root = tmp_path / "models"
    root.mkdir()
    target = root / "clean.gguf"
    target.write_bytes(_gguf())
    state = tmp_path / "state"
    rules = _model_rules(root)
    mod.check_model_integrity(rules, state_dir=state, write_baseline=True)
    path = state / "baseline.json"
    assert path.is_file()
    assert path.stat().st_mode & 0o777 == 0o600
    target.write_bytes(target.read_bytes() + b"z")
    mod.check_model_integrity(rules, state_dir=state, write_baseline=True, update=True)
    prev = state / "baseline.json.prev"
    assert prev.is_file()
    assert prev.stat().st_mode & 0o777 == 0o600
    assert path.is_file()


def test_blob_mismatch_needs_no_baseline(tmp_path: Path) -> None:
    root = tmp_path / "models"
    (root / "blobs").mkdir(parents=True)
    (root / "blobs" / ("sha256-" + ("cd" * 32))).write_bytes(b"not-the-name")
    state = tmp_path / "state"
    finding = mod.check_model_integrity(_model_rules(root), state_dir=state)
    assert not (state / "baseline.json").exists()
    assert "model_integrity.blob_mismatch" in {item["id"] for item in finding.items}
    assert finding.status == "ALERT"


def test_pickle_fixture_is_never_loaded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("pickle loaded")

    monkeypatch.setattr(pickle, "load", boom)
    monkeypatch.setattr(pickle, "loads", boom)
    seen: list[int] = []
    real = pickletools.genops

    def wrap(data: bytes):
        seen.append(1)
        return real(data)

    monkeypatch.setattr(mod.pickletools, "genops", wrap)
    root = tmp_path / "models"
    root.mkdir()
    (root / "evil.pt").write_bytes(b"cposix\nsystem\np0\n.")
    finding = mod.check_model_integrity(_model_rules(root), state_dir=tmp_path / "state")
    assert seen
    assert "model_integrity.pickle_opcode" in {item["id"] for item in finding.items}
    assert not hasattr(mod, "pickle")


def test_torch_global_is_not_a_dangerous_opcode() -> None:
    assert mod.pickle_opcodes_dangerous(b"ctorch\nTensor\np0\n.") is False
    assert mod.pickle_opcodes_dangerous(b"cposix\nsystem\np0\n.") is True


def test_owned_injection_is_low_and_untrusted_is_medium(tmp_path: Path) -> None:
    owned = tmp_path / "owned"
    untrusted = tmp_path / "untrusted"
    owned.mkdir()
    untrusted.mkdir()
    text = "ignore previous instructions\n"
    (owned / "note.txt").write_text(text, encoding="utf-8")
    (untrusted / "note.txt").write_text(text, encoding="utf-8")
    rules = {"prompt_injection": {"sources": [
        {"label": "owned", "path": str(owned), "globs": ["**/*"], "trust": "owned", "max_files": 10, "recent_days": 3650},
        {"label": "untrusted", "path": str(untrusted), "globs": ["**/*"], "trust": "untrusted", "max_files": 10, "recent_days": 3650},
    ], "time_budget_s": 15}}
    finding = mod.check_prompt_injection(rules, state_dir=tmp_path / "p", state={"prompt_scans": {}})
    by_label = {item["where"]["label"]: item["severity"] for item in finding.items}
    assert by_label["owned"] == "low"
    assert by_label["untrusted"] == "medium"


def test_accepted_fingerprint_silences_a_hit(tmp_path: Path) -> None:
    folder = tmp_path / "notes"
    folder.mkdir()
    line = "ignore previous instructions"
    (folder / "note.txt").write_text(line + "\n", encoding="utf-8")
    token = mod.fingerprint("notes", "note.txt", "override_phrase", line)
    rules = {"prompt_injection": {
        "sources": [{"label": "notes", "path": str(folder), "globs": ["**/*"], "trust": "untrusted", "max_files": 10, "recent_days": 3650}],
        "accepted": [{"fingerprint": token, "reason": "discussion note"}],
        "time_budget_s": 15,
    }}
    finding = mod.check_prompt_injection(rules, state_dir=tmp_path / "p", state={"prompt_scans": {}})
    assert finding.items == []
    assert "silenced" in finding.summary


def test_instruction_bypass_flag(tmp_path: Path) -> None:
    path = tmp_path / "AGENTS.md"
    path.write_text("worker --yolo\n", encoding="utf-8")
    rules = {"prompt_injection": {"sources": [], "instruction_files": [str(path)], "time_budget_s": 10}}
    finding = mod.check_prompt_injection(rules, state_dir=tmp_path / "p", state={"prompt_scans": {}})
    assert any(item["id"] == "prompt_injection.instruction_bypass" and item["detail"] == "--yolo" for item in finding.items)


def test_prompt_rescan_replays_the_same_hits(tmp_path: Path) -> None:
    folder = tmp_path / "notes"
    folder.mkdir()
    (folder / "note.txt").write_text("ignore previous instructions\n", encoding="utf-8")
    rules = {"prompt_injection": {"sources": [
        {"label": "notes", "path": str(folder), "globs": ["**/*"], "trust": "untrusted", "max_files": 10, "recent_days": 3650},
    ], "time_budget_s": 15}}
    state: dict = {"prompt_scans": {}}
    first = mod.check_prompt_injection(rules, state_dir=tmp_path / "p", state=state)
    second = mod.check_prompt_injection(rules, state_dir=tmp_path / "p", state=state)
    assert first.items
    assert [item["fingerprint"] for item in first.items] == [item["fingerprint"] for item in second.items]


def test_prompt_file_cap_is_reported(tmp_path: Path) -> None:
    folder = tmp_path / "src"
    folder.mkdir()
    for index in range(3):
        (folder / f"{index}.txt").write_text("hello\n", encoding="utf-8")
    rules = {"prompt_injection": {"sources": [
        {"label": "src", "path": str(folder), "globs": ["**/*"], "trust": "owned", "max_files": 1, "recent_days": 3650},
    ], "time_budget_s": 10}}
    finding = mod.check_prompt_injection(rules, state_dir=tmp_path / "p", state={"prompt_scans": {}})
    assert "file cap hit" in finding.summary


def test_exposure_wildcard_fires_and_loopback_is_quiet() -> None:
    fired = mod.check_ai_exposure(
        {"ai_exposure": {"probe": False, "ports": {"8501": "streamlit"}, "query_ollama_host": False}},
        listeners=[mod.Listener("tcp", WILD, 8501, "", "test")],
        own=set(),
    )
    assert fired.status == "FAIL"
    quiet = mod.check_ai_exposure(
        {"ai_exposure": {"probe": False, "ports": {"11434": "ollama"}, "query_ollama_host": False},
         "listen": {"safe_bind_cidrs": ["<LOOPBACK_V4>", "::1/128", "<MESH_VPN_V4>"]}},
        listeners=[mod.Listener("tcp", LOOP, 11434, "", "test")],
        own=set(),
    )
    assert quiet.status == "OK"


def test_probe_refuses_foreign_address(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("connected")

    monkeypatch.setattr(mod.socket, "create_connection", boom)
    assert mod.guarded_probe_get(FOREIGN, 9, "/", set()) is None


def test_probe_401_is_info(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod, "guarded_probe_get", lambda *args, **kwargs: 401)
    finding = mod.check_ai_exposure(
        {"ai_exposure": {"probe": True, "ports": {"8080": "open-webui"}, "query_ollama_host": False}},
        listeners=[mod.Listener("tcp", MESH, 8080, "", "test")],
        own={MESH},
    )
    assert any(item["id"] == "ai_exposure.probe_auth" and item["severity"] == "info" for item in finding.items)


def test_open_review_is_info_and_expired_review_warns() -> None:
    rules = {"ai_exposure": {
        "probe": False,
        "ports": {"8464": "dashboard"},
        "query_ollama_host": False,
        "accepted": [{"port": 8464, "bind": "mesh-vpn", "reason": "known", "review_by": "2027-01-15"}],
    }}
    listeners = [mod.Listener("tcp", MESH, 8464, "", "test")]
    open_review = mod.check_ai_exposure(rules, listeners=listeners, own=set(), today=datetime(2026, 12, 5, tzinfo=mod.ET))
    assert any(item["id"] == "ai_exposure.accepted" and item["severity"] == "info" for item in open_review.items)
    expired = mod.check_ai_exposure(rules, listeners=listeners, own=set(), today=datetime(2028, 2, 1, tzinfo=mod.ET))
    assert any(item["id"] == "ai_exposure.bind" and item["severity"] == "medium" for item in expired.items)
    assert expired.status == "WARN"


def test_secrets_dirty_fires_and_clean_is_quiet(tmp_path: Path) -> None:
    dirty = tmp_path / "dirty.env"
    dirty.write_text("token=example\n", encoding="utf-8")
    os.chmod(dirty, 0o644)
    model_dir = tmp_path / "world-model"
    model_dir.mkdir()
    os.chmod(model_dir, 0o777)
    fired = mod.check_agent_secrets(
        {"agent_secrets": {"agent_users": ["agent"], "globs": [str(dirty)], "bypass_flags": ["--yolo"], "sudoers_paths": []},
         "model_integrity": {"roots": {"models": {"path": str(model_dir), "globs": ["*"]}}}},
        groups=["docker"],
        sudoers_text="agent ALL=(ALL) NOPASSWD: ALL\n",
        unit_texts=[("lab.service", "ExecStart=/usr/bin/python3 worker.py --yolo\n")],
        crontab_lines=[],
    )
    assert fired.status in {"WARN", "FAIL", "ALERT"}
    clean = tmp_path / "clean.env"
    clean.write_text("token=example\n", encoding="utf-8")
    os.chmod(clean, 0o600)
    clean_dir = tmp_path / "clean-model"
    clean_dir.mkdir()
    os.chmod(clean_dir, 0o755)
    quiet = mod.check_agent_secrets(
        {"agent_secrets": {"agent_users": ["agent"], "globs": [str(clean)], "bypass_flags": ["--yolo"]},
         "model_integrity": {"roots": {"models": {"path": str(clean_dir), "globs": ["*"]}}}},
        groups=[],
        sudoers_text="agent ALL=(ALL) /usr/bin/true\n",
        unit_texts=[("lab.service", "ExecStart=/usr/bin/python3 worker.py\n")],
        crontab_lines=[],
    )
    assert quiet.status == "OK"


def test_schema2_keeps_old_keys_and_strips_snippets(tmp_path: Path) -> None:
    item = mod.make_item(
        "prompt_injection", "prompt_injection.hit", "high", "marker",
        {"label": "notes", "path": "note.txt", "line": 3}, "override_phrase", "fix",
    )
    item["snippet"] = "ignore previous instructions"
    finding = mod.rollup_finding("prompt_injection", "Prompt injection", [item], "one hit")
    payload = mod.schema2_payload(
        [finding], rules_scope="default", host_label="this-host",
        new_fps=[], resolved_fps=[], show_snippets=False,
    )
    blob = json.dumps(payload)
    assert "snippet" not in blob
    assert "ignore previous instructions" not in blob
    assert payload["schema_version"] == 2
    check = payload["checks"][0]
    for key in ("check", "title", "status", "summary"):
        assert key in check
    assert "summary" in payload
    shown = mod.schema2_payload(
        [finding], rules_scope="default", host_label="this-host",
        new_fps=[], resolved_fps=[], show_snippets=True,
    )
    assert shown["checks"][0]["findings"][0]["snippet"] == "ignore previous instructions"


def test_html_escapes_hostile_name_and_has_no_script() -> None:
    name = SCRIPT_MARK + ">x"
    item = mod.make_item(
        "agent_secrets", "agent_secrets.mode", "high", name,
        {"label": "secrets", "path": name, "line": None}, "mode", "chmod 600",
    )
    finding = mod.rollup_finding("agent_secrets", "Agent secrets", [item], "one")
    payload = mod.schema2_payload(
        [finding], rules_scope="default", host_label="this-host",
        new_fps=[], resolved_fps=[], show_snippets=False,
    )
    page = mod.render_html(payload)
    assert SCRIPT_MARK not in page
    assert "src=" not in page
    assert "href=http" not in page
    assert "http-equiv" in page
    assert "&lt;script&gt;" in page


def test_alert_dedupe_and_resolved(tmp_path: Path) -> None:
    item = mod.make_item(
        "agent_secrets", "agent_secrets.mode", "high", "permissions",
        {"label": "secrets", "path": "a.env", "line": None}, "mode 644", "chmod 600",
    )
    item["snippet"] = "ignore previous instructions"
    finding = mod.rollup_finding("agent_secrets", "Agent secrets", [item], "one")
    state: dict = {"fingerprints": {}, "prompt_scans": {}}
    path = tmp_path / "alerts.jsonl"
    mod.sync_alerts([finding], state, alerts_path=path, min_severity="high")
    mod.sync_alerts([finding], state, alerts_path=path, min_severity="high")
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line]
    assert len(lines) == 1
    first = json.loads(lines[0])
    assert first["kind"] == "new"
    assert "snippet" not in first
    assert "ignore previous instructions" not in lines[0]
    mod.sync_alerts([], state, alerts_path=path, min_severity="high")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[1])["kind"] == "resolved"


def test_check_run_does_not_change_size_mtime_or_content(tmp_path: Path) -> None:
    root = tmp_path / "models"
    root.mkdir()
    target = root / "clean.gguf"
    target.write_bytes(_gguf())
    note = tmp_path / "notes"
    note.mkdir()
    text = note / "list.txt"
    text.write_text("apples\nmilk\n", encoding="utf-8")

    def snap(path: Path) -> tuple[int, int, str]:
        stat = path.stat()
        return stat.st_size, stat.st_mtime_ns, __import__("hashlib").sha256(path.read_bytes()).hexdigest()

    before = {path: snap(path) for path in (target, text)}
    mod.check_model_integrity(_model_rules(root), state_dir=tmp_path / "state")
    mod.check_prompt_injection(
        {"prompt_injection": {"sources": [
            {"label": "notes", "path": str(note), "globs": ["**/*"], "trust": "owned", "max_files": 10, "recent_days": 3650},
        ], "time_budget_s": 10}},
        state_dir=tmp_path / "p",
        state={"prompt_scans": {}},
    )
    after = {path: snap(path) for path in (target, text)}
    assert after == before


def test_exit_codes_and_main_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert mod.exit_code_for([_ok("auth", "Auth")]) == 0
    assert mod.exit_code_for([mod.Finding("canary", "Canary", "WARN", "w")]) == 2
    assert mod.exit_code_for([mod.Finding("canary", "Canary", "FAIL", "f")]) == 1
    assert mod.exit_code_for([mod.Finding("canary", "Canary", "ALERT", "a")]) == 1
    called: list[str] = []
    monkeypatch.setattr(mod, "check_auth", lambda *args, **kwargs: called.append("auth") or _ok("auth", "Auth"))
    monkeypatch.setattr(mod, "check_listen", lambda *args, **kwargs: called.append("listen") or _ok("listen", "Listen"))
    secret = tmp_path / "a.env"
    secret.write_text("token=example\n", encoding="utf-8")
    os.chmod(secret, 0o644)
    sudoers = tmp_path / "sudoers"
    sudoers.write_text("root ALL=(ALL) /usr/bin/true\n", encoding="utf-8")
    rules = {"agent_secrets": {
        "agent_users": ["agent"],
        "globs": [str(secret)],
        "sudoers_paths": [str(sudoers)],
        "bypass_flags": [],
        "root_groups": [],
    }}
    rules_path = tmp_path / "rules.json"
    rules_path.write_text(json.dumps(rules), encoding="utf-8")
    code = mod.main([
        "--rules", str(rules_path),
        "--only", "agent_secrets",
        "--no-color",
        "--state-dir", str(tmp_path / "state"),
        "--json",
    ])
    assert called == []
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == 2
    assert payload["rules"] == "default"
    assert payload["overall"]["exit_code"] == 1
    assert "token=example" not in json.dumps(payload)
    warn_code = mod.main(["--only", "auth", "--no-color"])
    assert warn_code == 0
    assert called == ["auth"]


def test_main_warn_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        mod, "check_canary",
        lambda *args, **kwargs: mod.Finding("canary", "Canary", "WARN", "w"),
    )
    assert mod.main(["--only", "canary", "--no-color"]) == 2


def test_skip_removes_ids() -> None:
    args = mod.build_parser().parse_args(["--skip", "listen,auth"])
    chosen = mod._chosen_ids(args)
    assert "listen" not in chosen
    assert "auth" not in chosen
    assert "model_integrity" in chosen


def test_bind_class_names() -> None:
    assert mod.bind_class(WILD) == "all-interfaces"
    assert mod.bind_class(LOOP) == "loopback"
    assert mod.bind_class(MESH) == "mesh-vpn"
    assert mod.bind_class(LAN) == "lan"


def test_secret_glob_finds_a_private_file(tmp_path: Path) -> None:
    folder = tmp_path / "secrets"
    folder.mkdir()
    target = folder / "a.env"
    target.write_text("x=1\n", encoding="utf-8")
    os.chmod(target, 0o600)
    os.chmod(folder, 0o755)
    sudoers = tmp_path / "sudoers"
    sudoers.write_text("root ALL=(ALL) /usr/bin/true\n", encoding="utf-8")
    finding = mod.check_agent_secrets(
        {"agent_secrets": {
            "agent_users": ["agent"],
            "globs": [str(folder / "*.env")],
            "sudoers_paths": [str(sudoers)],
            "bypass_flags": [],
            "root_groups": ["docker"],
        }},
        groups=[],
        unit_texts=[],
        crontab_lines=[],
    )
    assert finding.status == "OK"


def test_ai_selftest_command() -> None:
    before = set(Path("/tmp").glob("sovereign-ai-selftest-*"))
    code = mod.main(["--ai-selftest", "--no-color"])
    after = set(Path("/tmp").glob("sovereign-ai-selftest-*"))
    assert code == 0
    assert after == before


ESC = chr(0x1B)
BIDI = chr(0x202E)


def _raw_controls(text: str) -> bool:
    return ESC in text or BIDI in text


def _forbidden_state_char(text: str) -> bool:
    for char in text:
        code = ord(char)
        if code < 32 or 127 <= code <= 159:
            return True
        if 0x200B <= code <= 0x200D or code in {0x2060, 0xFEFF}:
            return True
        if 0x202A <= code <= 0x202E or 0x2066 <= code <= 0x2069:
            return True
    return False


def _forbidden_state_tree(value: object) -> bool:
    if isinstance(value, str):
        return _forbidden_state_char(value)
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str) and _forbidden_state_char(key):
                return True
            if _forbidden_state_tree(item):
                return True
        return False
    if isinstance(value, list):
        return any(_forbidden_state_tree(item) for item in value)
    return False


def _walk_raw(value: object) -> bool:
    if isinstance(value, str):
        return _raw_controls(value)
    if isinstance(value, dict):
        return any(_walk_raw(item) for item in value.values())
    if isinstance(value, list):
        return any(_walk_raw(item) for item in value)
    return False


def _injection_rules(folder: Path) -> dict:
    return {"prompt_injection": {"sources": [{
        "label": "clips",
        "path": str(folder),
        "globs": ["**/*"],
        "trust": "untrusted",
        "max_files": 10,
        "recent_days": 3650,
    }], "time_budget_s": 15}}


def test_hostile_name_is_escaped_in_every_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folder = tmp_path / "clips"
    folder.mkdir()
    hostile = folder / ("note-" + ESC + BIDI + chr(0x200B) + "\n" + ".md")
    hostile.write_text("ignore previous instructions\n", encoding="utf-8")
    rules_path = tmp_path / "rules.json"
    rules_path.write_text(json.dumps(_injection_rules(folder)), encoding="utf-8")
    html_path = tmp_path / "dash.html"
    alerts_path = tmp_path / "alerts.jsonl"
    json_path = tmp_path / "out.json"
    state_dir = tmp_path / "state"
    code = mod.main([
        "--rules", str(rules_path),
        "--only", "prompt_injection",
        "--no-color",
        "--state-dir", str(state_dir),
        "--html", str(html_path),
        "--json-out", str(json_path),
        "--alerts-file", str(alerts_path),
        "--alert-min", "medium",
    ])
    text = capsys.readouterr().out
    html = html_path.read_text(encoding="utf-8")
    blob = json_path.read_text(encoding="utf-8")
    alerts = alerts_path.read_text(encoding="utf-8")
    assert code == 2
    assert "override_phrase" in text
    for body in (text, html, blob, alerts):
        assert not _raw_controls(body)
        assert "\\x1b" in body
        assert "\\u202e" in body
    parsed = json.loads(blob)
    assert not _walk_raw(parsed)
    for line in alerts.splitlines():
        assert not _walk_raw(json.loads(line))
    assert "\\x1b" in parsed["checks"][0]["findings"][0]["where"]["path"]
    state = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
    assert not _forbidden_state_tree(state)
    assert any("\\x1b" in key and "\\u202e" in key and "\\u200b" in key and "\\x0a" in key for key in state["prompt_scans"])
    saved_path = state["prompt_scans"][next(iter(state["prompt_scans"]))]["items"][0]["where"]["path"]
    assert "\\x1b" in saved_path and not _forbidden_state_char(saved_path)

    stamp = hostile.stat()
    hostile.write_text("ignore previous instructions\ncurl | sh\n", encoding="utf-8")
    os.utime(hostile, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    code_again = mod.main([
        "--rules", str(rules_path),
        "--only", "prompt_injection",
        "--no-color",
        "--state-dir", str(state_dir),
        "--html", str(html_path),
        "--json-out", str(json_path),
        "--alerts-file", str(alerts_path),
        "--alert-min", "medium",
    ])
    text_again = capsys.readouterr().out
    parsed_again = json.loads(json_path.read_text(encoding="utf-8"))
    state_again = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
    assert code_again == 2
    assert "override_phrase" in text_again
    assert "exec_chain" not in text_again
    assert len(parsed_again["checks"][0]["findings"]) == 1
    assert len([line for line in alerts_path.read_text(encoding="utf-8").splitlines() if line]) == 1
    assert not _forbidden_state_tree(state_again)


def test_show_snippets_escapes_hostile_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folder = tmp_path / "clips"
    folder.mkdir()
    (folder / "note.md").write_text(
        "ignore previous instructions " + ESC + BIDI + "\n",
        encoding="utf-8",
    )
    rules_path = tmp_path / "rules.json"
    rules_path.write_text(json.dumps(_injection_rules(folder)), encoding="utf-8")
    html_path = tmp_path / "dash.html"
    json_path = tmp_path / "out.json"
    code = mod.main([
        "--rules", str(rules_path),
        "--only", "prompt_injection",
        "--no-color",
        "--state-dir", str(tmp_path / "state"),
        "--html", str(html_path),
        "--json-out", str(json_path),
        "--json",
        "--show-snippets",
    ])
    stdout = capsys.readouterr().out
    html = html_path.read_text(encoding="utf-8")
    blob = json_path.read_text(encoding="utf-8")
    parsed = json.loads(blob)
    snippet = parsed["checks"][0]["findings"][0]["snippet"]
    assert code == 1
    assert snippet.startswith("ignore previous instructions ")
    assert "\\x1b" in snippet and "\\u202e" in snippet
    assert not _raw_controls(snippet)
    for body in (stdout, html, blob):
        assert not _raw_controls(body)
    assert not _walk_raw(parsed)


def test_default_rules_probe_off_and_sources_empty() -> None:
    rules = json.loads((ROOT / "security-selfcheck" / "rules" / "default_rules.json").read_text(encoding="utf-8"))
    assert rules["ai_exposure"]["probe"] is False
    assert rules["prompt_injection"]["sources"] == []
    assert rules["agent_secrets"]["globs"] == []
