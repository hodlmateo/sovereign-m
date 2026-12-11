#!/usr/bin/env python3
"""job_checks.py - helper for run_job.sh (scope check, model proof, run_meta.json).

  job_checks.py files --job J --diff D --strip SCR/ [--allow "a.py,b/c.py"]
      writes J/files_changed.txt always; if an allow list is given and a changed file is outside it,
      writes J/scope.txt and exits 3.
  job_checks.py model --job J --alias A --ctx N --changed N
      reads J/proxy.log ("MODEL x" lines = the model name Codex really sent) and J/api_ps_after.json
      (Ollama /api/ps right after the run). exit 2 if the effective model or context differs from the
      requested one (or if files changed but no model evidence exists), else 0.
  job_checks.py meta --job J --exit RC ...   writes J/run_meta.json (always; never fails the job)
State of each check is kept in J/checks.json.
"""
import argparse, fnmatch, json, os, re, sys, time
from datetime import datetime
from pathlib import Path


def load(job):
    p = Path(job) / "checks.json"
    try:
        return json.loads(p.read_text())
    except Exception:
        return {}


def save(job, d):
    (Path(job) / "checks.json").write_text(json.dumps(d, indent=1))


def parse_allow(s):
    return [x.strip() for x in re.split(r"[,\n]", s or "") if x.strip()]


def allowed(path, allow):
    for a in allow:
        a = a.lstrip("./")
        if path == a or fnmatch.fnmatch(path, a) or (a.endswith("/") and path.startswith(a)):
            return True
    return False


def changed_files(diff_text, strip):
    out = []
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            p = line[4:].split("\t")[0].strip()
            if strip and p.startswith(strip):
                p = p[len(strip):]
            if p not in out and p != "/dev/null":
                out.append(p)
    return sorted(out)


def cmd_files(a):
    job = Path(a.job)
    text = Path(a.diff).read_text(errors="replace") if Path(a.diff).exists() else ""
    files = changed_files(text, a.strip)
    (job / "files_changed.txt").write_text("".join(f + "\n" for f in files))
    allow = parse_allow(a.allow)
    extra = [f for f in files if not allowed(f, allow)] if allow else []
    d = load(job)
    d["scope"] = {"allowed": allow, "changed": files, "extra": extra, "checked": bool(allow), "pass": not extra}
    save(job, d)
    if extra:
        (job / "scope.txt").write_text(
            "SCOPE VIOLATION: files changed outside the allowed list\nallowed: " + ", ".join(allow) +
            "\nextra files:\n" + "".join("  " + f + "\n" for f in extra))
        print("scope: FAIL extra=" + ",".join(extra))
        return 3
    print(f"scope: {'ok' if allow else 'not checked (no allow list)'}; {len(files)} file(s) changed")
    return 0


def cmd_model(a):
    job = Path(a.job)
    models, ps = [], []
    try:
        for line in (job / "proxy.log").read_text(errors="replace").splitlines():
            m = re.match(r"^\S+ MODEL (.+)$", line)
            if m:
                models.append(m.group(1).strip())
    except OSError:
        pass
    try:
        ps = json.loads((job / "api_ps_after.json").read_text() or "{}").get("models", [])
    except Exception:
        ps = []
    eff = sorted(set(models))
    loaded = {m.get("name"): m.get("context_length") for m in ps}
    res = {"requested": a.alias, "effective_from_requests": eff, "loaded_after_run": loaded,
           "ctx_requested": a.ctx, "ctx_actual": None, "verified": False, "pass": True, "reason": ""}
    if eff:
        bad = [m for m in eff if m != a.alias]
        if bad:
            res.update({"pass": False, "reason": f"codex asked for {bad}, requested {a.alias}"})
        else:
            res["verified"] = True
            if a.alias in loaded:
                res["ctx_actual"] = loaded[a.alias]
                if loaded[a.alias] != a.ctx:
                    res.update({"pass": False, "reason": f"loaded context {loaded[a.alias]} != requested {a.ctx}"})
            else:
                res["reason"] = "model name matched in requests; not listed by /api/ps after the run (already evicted?)"
    else:
        if a.changed > 0:
            res.update({"pass": False, "reason": "files changed but no model evidence (no MODEL line in proxy.log)"})
        else:
            res["reason"] = "no model request seen (codex never reached the model); nothing to verify"
    d = load(job)
    d["model"] = res
    save(job, d)
    print(f"model: {'ok' if res['pass'] else 'FAIL'} verified={res['verified']} effective={eff} ctx={res['ctx_actual']} {res['reason']}")
    return 0 if res["pass"] else 2


def iso(ts):
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def cmd_meta(a):
    job = Path(a.job)
    d = load(job)
    now = time.time()
    model = d.get("model", {})
    meta = {
        "job": job.name,
        "workdir": a.workdir,
        "started_at": iso(a.start),
        "ended_at": iso(now),
        "duration_s": round(now - a.start),
        "exit_code": a.exit,
        "model_requested": a.alias,
        "model_effective": (model.get("effective_from_requests") or [None])[0],
        "model_effective_all": model.get("effective_from_requests", []),
        "model_verified": model.get("verified", False),
        "models_loaded_after_run": model.get("loaded_after_run", {}),
        "ctx_requested": a.ctx,
        "ctx_actual": model.get("ctx_actual"),
        "codex_version": a.codex_version,
        "codex_rc": a.codex_rc,
        "codex_wall_s": a.codex_wall,
        "tests_rc": a.tests_rc,
        "tests_passed": (a.tests_rc == 0) if a.tests_rc is not None else None,
        "allow_files": parse_allow(a.allow),
        "files_changed": d.get("scope", {}).get("changed"),
        "checks": {k: d.get(k) for k in ("model", "scope", "fake_refs")},
    }
    (job / "run_meta.json").write_text(json.dumps(meta, indent=1) + "\n")
    return 0


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    f = sp.add_parser("files"); f.add_argument("--job", required=True); f.add_argument("--diff", required=True)
    f.add_argument("--strip", default=""); f.add_argument("--allow", default="")
    m = sp.add_parser("model"); m.add_argument("--job", required=True); m.add_argument("--alias", required=True)
    m.add_argument("--ctx", type=int, required=True); m.add_argument("--changed", type=int, default=0)
    t = sp.add_parser("meta"); t.add_argument("--job", required=True); t.add_argument("--exit", type=int, required=True)
    t.add_argument("--start", type=float, required=True); t.add_argument("--alias", required=True)
    t.add_argument("--ctx", type=int, required=True); t.add_argument("--workdir", default="")
    t.add_argument("--codex-version", default=""); t.add_argument("--codex-rc", type=int, default=None)
    t.add_argument("--codex-wall", type=int, default=None); t.add_argument("--tests-rc", type=int, default=None)
    t.add_argument("--allow", default="")
    fk = sp.add_parser("fake-note"); fk.add_argument("--job", required=True); fk.add_argument("--rc", type=int, required=True)
    a = ap.parse_args()
    if a.cmd == "files": return cmd_files(a)
    if a.cmd == "model": return cmd_model(a)
    if a.cmd == "meta": return cmd_meta(a)
    if a.cmd == "fake-note":
        d = load(a.job); job = Path(a.job)
        flags = (job / "fake_refs.txt").read_text().splitlines() if (job / "fake_refs.txt").exists() else []
        d["fake_refs"] = {"pass": a.rc == 0, "flagged": flags, "script_rc": a.rc}
        save(a.job, d); return 0


if __name__ == "__main__":
    sys.exit(main())
