# local-coding-checks

Safety checks for running a small local model (through Ollama) as a coding agent. They came from one rule: never trust a "tests pass" from the thing that did the work. Each check is a plain script you can read in a few minutes. Standard library only.

| File | What it does |
|---|---|
| `run_job.sh` | Runs one job: copies a project to a scratch dir, lets the Codex CLI (driven by a local model) work on it inside a bubblewrap sandbox, runs the tests in the copy, then runs the checks below. Never touches the original and never copies results back. |
| `job_checks.py` | The scope check, the model proof, and the `run_meta.json` writer. |
| `check_fake_refs.py` | Flags made-up citations in the comments of a diff. Works on any unified diff, with or without the job script. |
| `model_logging_proxy.py` | A small allowlisting proxy for the sandbox that also logs the model name in every request. |

## The checks

1. **Scope.** `--allow-files "a.py,b/c.py"` (exact paths, globs like `src/*.py`, or `dir/`), or a line `ALLOWED_FILES: a.py, b/c.py` inside an @file prompt. Every changed file is listed in `files_changed.txt`; anything outside the list fails the job with exit 3 and `scope.txt` names the extra files.
2. **Which model really ran.** The proxy logs the `model` field of each request the agent sends, and Ollama's `/api/ps` shows what is loaded. `run_meta.json` records both, the context size, the Codex version, start and end times and the exit code. A different model or context than requested, or changed files with no model proof, fails with exit 2.
3. **Made-up sources.** A model sometimes writes a comment such as `(12-10 QA)`, `per ticket #123` or `see notes/x.md` that points at nothing. `check_fake_refs.py` looks at comments and docstring lines on **added** lines only and checks each citation: files must exist in the tree (or an `--extra-dir`), ticket ids must appear in a git log, an optional board dir (`BOARD_DIR`, with `tasks.jsonl` or `board.md`) or the original tree, and dated notes must appear verbatim in the original tree or match a commit or board row from that day that mentions the same word. Anything not found goes to `fake_refs.txt` and the job fails with exit 4. URLs and RFC, PEP and CVE ids cannot be checked offline and are skipped.

Exit codes of `run_job.sh`: 0 tests pass and all checks clean, 1 tests failed, 2 preflight error or wrong model, 3 scope, 4 made-up reference. When several apply: 2, then 3, then 4, then 1.

Limits: the citation scan reads comments and docstrings, not prose files; a file the model created itself counts as existing (the scope check catches that when an allow list is set, so always give one); the checks reduce risk, they do not replace a human or an independent reviewer.

## Using check_fake_refs.py alone

```bash
python3 local-coding-checks/check_fake_refs.py changes.patch --root path/to/original/project   # exit 4 = flagged
```

## Running a job

```bash
local-coding-checks/run_job.sh --allow-files "textstats.py" path/to/project @prompt.txt
```

It needs Ollama, bubblewrap, a Codex CLI install and a sandbox folder. Set `SANDBOX_DIR` (default `$HOME/.local/share/local-coding-sandbox`) to a folder holding:

- `bin/sbx-run.sh WORKDIR HOMESEED STRACELOG cmd...`: runs cmd in a bubblewrap sandbox with no network except a unix socket at `run/ollama.sock` (served by `model_logging_proxy.py`), only WORKDIR writable, and strace output in WORKDIR/.strace.log
- `prefix/bin/codex`: the Codex CLI
- `homes/codex` and `homes/empty`: seed home folders for the agent and for the test run
- `run/`: scratch dir for the socket and the lock

Other settings are environment variables listed in `run_job.sh --help`. Results go to `$JOBS_DIR/<timestamp>/`; review `diff.patch` and apply it yourself. `run_job.sh` passes `--dangerously-bypass-approvals-and-sandbox` to Codex and relies on `sbx-run.sh`, which lives on the machine that runs the job and is not included in this repo.

## Tests

`python -m pytest tests/test_local_coding_checks.py` covers the citation scan, the scope check, the model proof and the job script's help text. The job script itself needs the sandbox above, so it is not run in CI.
