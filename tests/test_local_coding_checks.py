"""Tests for local-coding-checks: made-up-source scan, scope check, model proof, and the job script's shape."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "local-coding-checks"
sys.path.insert(0, str(TOOLS))
import check_fake_refs as cf  # noqa: E402
import job_checks as jc  # noqa: E402


def mkdiff(path, added):
    body = "".join("+" + line + "\n" for line in added)
    return f"--- a/{path}\n+++ b/{path}\n@@ -0,0 +1,{len(added)} @@\n{body}"


def run(tmp_path, added, path="app.py", files=None, git_msgs=None, board=""):
    root = tmp_path / "repo"
    root.mkdir(exist_ok=True)
    for name, txt in (files or {}).items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(txt)
    if git_msgs:
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        for m in git_msgs:
            subprocess.run(["git", "-c", "user.email=t" + "\x40" + "example.invalid", "-c", "user.name=t", "commit", "-q",
                            "--allow-empty", "-m", m], cwd=root, check=True)
    bd = tmp_path / "board"
    bd.mkdir(exist_ok=True)
    (bd / "tasks.jsonl").write_text(board)
    d = tmp_path / "d.patch"
    d.write_text(mkdiff(path, added))
    out = tmp_path / "fake_refs.txt"
    rc = cf.main([str(d), "--root", str(root), "--board", str(bd), "--out", str(out), "--quiet"])
    return rc, (out.read_text() if out.exists() else "")


def test_clean_comment_passes(tmp_path):
    rc, out = run(tmp_path, ["x = 1  # increment the counter", "# strip whitespace, UTF-8 safe, SHA-256 digest"])
    assert rc == 0 and out == ""


def test_fake_dated_qa_note_is_flagged(tmp_path):
    rc, out = run(tmp_path, ["    # keep the retry (12-10 QA)"])
    assert rc == 4 and "dated-note" in out and "12-10" in out


def test_missing_file_ref_flagged_and_existing_passes(tmp_path):
    rc, out = run(tmp_path, ["# see notes/x.md for why"])
    assert rc == 4 and "notes/x.md" in out
    rc, _ = run(tmp_path, ["# see notes/x.md for why"], files={"notes/x.md": "hi"})
    assert rc == 0


def test_bare_doc_path_without_cue_is_flagged(tmp_path):
    rc, out = run(tmp_path, ["# rule from notes/qa-1210.md applies here"])
    assert rc == 4 and "notes/qa-1210.md" in out
    rc, _ = run(tmp_path, ["# writes /tmp/out/report.txt at the end"])
    assert rc == 0


def test_fake_ticket_flagged_and_known_ticket_passes(tmp_path):
    rc, out = run(tmp_path, ["# per ticket #98123, keep this"])
    assert rc == 4 and "98123" in out
    rc, _ = run(tmp_path, ["# per ticket #98123"], git_msgs=["fix thing (#98123)"])
    assert rc == 0
    rc, _ = run(tmp_path, ["# task ABC-9999 follow-up"], board='{"id": "ABC-9999"}\n')
    assert rc == 0


def test_urls_and_code_lines_are_not_flagged(tmp_path):
    rc, _ = run(tmp_path, ["# docs: https://example.com/notes/x.md", "name = 'see notes/x.md'"])
    assert rc == 0


def test_only_added_lines_are_scanned(tmp_path):
    d = tmp_path / "d.patch"
    d.write_text("--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,2 @@\n # per ticket #55555 (old context line)\n-x = 1\n+x = 2\n")
    assert cf.main([str(d), "--root", str(tmp_path), "--quiet"]) == 0


def test_bad_usage_exit_2(tmp_path):
    assert cf.main([str(tmp_path / "nope.patch")]) == 2


DIFF = ("--- /s/orig/a.py\t1970\n+++ /s/job/a.py\t2026\n@@ -1 +1 @@\n-x\n+y\n"
        "--- /s/orig/b/c.py\t1970\n+++ /s/job/b/c.py\t2026\n@@ -1 +1 @@\n-x\n+y\n")


def test_scope_check_passes_inside_allow_list_and_always_lists_files(tmp_path):
    (tmp_path / "d.patch").write_text(DIFF)
    args = jc.argparse.Namespace(job=str(tmp_path), diff=str(tmp_path / "d.patch"), strip="/s/job/", allow="a.py, b/*.py")
    assert jc.cmd_files(args) == 0
    assert (tmp_path / "files_changed.txt").read_text().split() == ["a.py", "b/c.py"]
    assert not (tmp_path / "scope.txt").exists()


def test_scope_check_fails_with_exit_3_and_names_extra_files(tmp_path):
    (tmp_path / "d.patch").write_text(DIFF)
    args = jc.argparse.Namespace(job=str(tmp_path), diff=str(tmp_path / "d.patch"), strip="/s/job/", allow="a.py")
    assert jc.cmd_files(args) == 3
    assert "b/c.py" in (tmp_path / "scope.txt").read_text()


def test_scope_check_without_allow_list_only_records(tmp_path):
    (tmp_path / "d.patch").write_text(DIFF)
    args = jc.argparse.Namespace(job=str(tmp_path), diff=str(tmp_path / "d.patch"), strip="/s/job/", allow="")
    assert jc.cmd_files(args) == 0 and not (tmp_path / "scope.txt").exists()


@pytest.mark.parametrize("proxy, ps, changed, rc", [
    ("10:00:00 MODEL alias:latest\n", {"models": [{"name": "alias:latest", "context_length": 32768}]}, 1, 0),
    ("10:00:00 MODEL other:latest\n", {"models": [{"name": "other:latest", "context_length": 4096}]}, 1, 2),
    ("10:00:00 MODEL alias:latest\n", {"models": [{"name": "alias:latest", "context_length": 16384}]}, 1, 2),
    ("", {}, 2, 2),
    ("", {}, 0, 0),
])
def test_model_proof(tmp_path, proxy, ps, changed, rc):
    (tmp_path / "proxy.log").write_text(proxy)
    (tmp_path / "api_ps_after.json").write_text(json.dumps(ps))
    args = jc.argparse.Namespace(job=str(tmp_path), alias="alias:latest", ctx=32768, changed=changed)
    assert jc.cmd_model(args) == rc


def test_run_meta_is_written(tmp_path):
    args = jc.argparse.Namespace(job=str(tmp_path), exit=0, start=0.0, alias="alias:latest", ctx=32768, workdir="w",
                                 codex_version="v", codex_rc=0, codex_wall=1, tests_rc=0, allow="a.py")
    assert jc.cmd_meta(args) == 0
    meta = json.loads((tmp_path / "run_meta.json").read_text())
    assert meta["exit_code"] == 0 and meta["tests_passed"] is True and meta["allow_files"] == ["a.py"]


def test_job_script_parses_and_prints_help():
    script = TOOLS / "run_job.sh"
    assert subprocess.run(["bash", "-n", str(script)]).returncode == 0
    r = subprocess.run(["bash", str(script), "--help"], capture_output=True, text=True)
    assert r.returncode == 0 and "--allow-files" in r.stdout and "Exit:" in r.stdout


def _stub_ollama(tmp_path):
    """A fake ollama on PATH that only records its arguments, so no real model is touched."""
    bin_dir = tmp_path / "stubbin"
    bin_dir.mkdir()
    calls = tmp_path / "ollama_calls.txt"
    stub = bin_dir / "ollama"
    stub.write_text('#!/bin/sh\necho "$@" >> "' + str(calls) + '"\nexit 0\n')
    stub.chmod(0o755)
    return bin_dir, calls


def _run_job(tmp_path, bin_dir, workdir):
    import os
    sandbox = tmp_path / "sandbox"
    (sandbox / "run").mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
               SANDBOX_DIR=str(sandbox), JOBS_DIR=str(tmp_path / "jobs"))
    r = subprocess.run(["bash", str(TOOLS / "run_job.sh"), str(workdir), "noop"], env=env,
                       capture_output=True, text=True, timeout=60)
    return r, sandbox


def test_lock_held_exit_does_not_run_cleanup_or_unload_models(tmp_path):
    import fcntl
    bin_dir, calls = _stub_ollama(tmp_path)
    work = tmp_path / "proj"
    work.mkdir()
    sandbox = tmp_path / "sandbox"
    (sandbox / "run").mkdir(parents=True)
    with open(sandbox / "run" / "run_job.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        r, _ = _run_job(tmp_path, bin_dir, work)
    assert r.returncode == 2
    logs = list((tmp_path / "jobs").glob("*/job.log"))
    assert len(logs) == 1
    text = logs[0].read_text()
    assert "holds the lock" in text
    assert "cleanup" not in text
    recorded = calls.read_text() if calls.exists() else ""
    assert "stop" not in recorded


def test_exit_after_lock_still_runs_cleanup(tmp_path):
    bin_dir, calls = _stub_ollama(tmp_path)
    work = tmp_path / "proj"
    work.mkdir()
    r, _ = _run_job(tmp_path, bin_dir, work)  # lock is free; sandbox has no codex, so it exits in preflight
    assert r.returncode == 2
    logs = list((tmp_path / "jobs").glob("*/job.log"))
    assert len(logs) == 1
    assert "cleanup: unloading" in logs[0].read_text()
    assert "stop" in calls.read_text()


def test_cleanup_trap_is_set_after_the_lock():
    lines = (TOOLS / "run_job.sh").read_text().splitlines()
    lock = next(i for i, ln in enumerate(lines) if "flock -n 9" in ln)
    traps = [i for i, ln in enumerate(lines) if ln.startswith("trap cleanup EXIT")]
    assert len(traps) == 1 and traps[0] > lock
