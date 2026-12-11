#!/bin/bash
# run_job.sh - run one small coding job with a local model driving the Codex CLI in a bubblewrap sandbox,
# then check scope, which model really ran, and made-up citations. See README.md in this folder.
usage() { cat <<'USAGE'
usage: run_job.sh [--timeout SECS] [--test-cmd CMD] [--allow-files "a.py,b/c.py"] <workdir> "<task prompt>"
       run_job.sh -h | --help

Runs ONE small, well-specified coding job with a local model (through Ollama) driving the Codex CLI inside a
bubblewrap sandbox, in a scratch copy of <workdir>. The original is never modified and results are never copied back.

  <workdir>        project dir to work on (copied)
  "<task prompt>"  what Codex should do; "@file" reads the prompt from that file
  --timeout SECS   cap for the Codex run (default 900)
  --test-cmd CMD   test command run in the scratch copy (default: python3 -m pytest -q -p no:cacheprovider)
  --allow-files L  comma list of files (exact paths, globs like "src/*.py", or "dir/") the job may change. If the
                   prompt is an @file, a line "ALLOWED_FILES: a.py, b/c.py" in it is used when no flag is given.

After the run it writes, to $JOBS_DIR/<timestamp>/ (default $HOME/.local/state/local-coding-jobs):
  job.log codex.log tests.log diff.patch proxy.log summary.txt
  files_changed.txt   always
  scope.txt           only when a changed file is outside the allow list
  run_meta.json       always: the model name the agent really sent (from the proxy log) and what Ollama had loaded,
                      context size, Codex version, start/end time, exit code
  fake_refs.txt       only when a comment on an added line cites a file, ticket or dated note that cannot be found
Exit: 0 tests passed and all checks clean | 1 tests failed | 2 usage/preflight error, or the model or context really
  used differs from the requested one (or files changed with no model proof) | 3 scope violation |
  4 made-up source reference. If several apply the order is 2, 3, 4, 1.

Configuration (environment, all optional):
  SANDBOX_DIR       sandbox root (default $HOME/.local/share/local-coding-sandbox); see README for the layout it needs
  JOBS_DIR          where job dirs go
  JOB_MODEL_BASE    base model (default qwen4:35b-a3b); JOB_MODEL_ALIAS alias with the context set (default sbx-qwen4-32k)
  JOB_CTX           context size (default 32768); JOB_LIVE_MODEL a resident model to stop first and warm again after
                    (default qwen2.5:7b); JOB_NO_RESTORE=1 leaves models as they are (batch runs restore once at the end)
  REF_GIT_DIRS      "dir1:dir2" extra git repos whose log counts as evidence for ticket and date citations
  BOARD_DIR         optional tracker dir (tasks.jsonl, board.md) that counts as evidence
The trap that unloads the job model and warms the live model again is set only after the lock is taken; an exit before that (for example the lock is held by another job) leaves models alone. One job at a time (lock).
No sudo, no install, no service restart.
USAGE
}
TIMEOUT=900; TESTCMD="python3 -m pytest -q -p no:cacheprovider"; ALLOW=""
while [ $# -gt 0 ]; do case "$1" in
  -h|--help) usage; exit 0;;
  --timeout) TIMEOUT=$2; shift 2;;
  --test-cmd) TESTCMD=$2; shift 2;;
  --allow-files) ALLOW=$2; shift 2;;
  --) shift; break;;
  -*) echo "unknown option $1" >&2; usage >&2; exit 2;;
  *) break;; esac; done
if [ $# -ne 2 ]; then usage >&2; exit 2; fi
WORKDIR=$1; PROMPT=$2
case "$PROMPT" in @*) PF="${PROMPT#@}"; [ -f "$PF" ] || { echo "prompt file not found: $PF" >&2; exit 2; }; PROMPT=$(cat "$PF")
  if [ -z "$ALLOW" ]; then ALLOW=$(grep -m1 -E '^[[:space:]]*ALLOWED_FILES[:=]' "$PF" | sed -E 's/^[[:space:]]*ALLOWED_FILES[:=][[:space:]]*//'); fi;; esac

B=${SANDBOX_DIR:-$HOME/.local/share/local-coding-sandbox}; ALIAS=${JOB_MODEL_ALIAS:-sbx-qwen4-32k}; BASE=${JOB_MODEL_BASE:-qwen4:35b-a3b}; LIVE=${JOB_LIVE_MODEL:-qwen2.5:7b}; CTX=${JOB_CTX:-32768}
OLLAMA_URL=${OLLAMA_URL:-http://localhost:11434}; export OLLAMA_HOST_PORT=${OLLAMA_URL#http://}
CHK=$(cd "$(dirname "$0")" && pwd)
TS=$(date +%Y%m%d-%H%M%S); JOB=${JOBS_DIR:-$HOME/.local/state/local-coding-jobs}/$TS; mkdir -p "$JOB"
LOG=$JOB/job.log; SCR=$B/work/job-$TS; PXPID=""; PSPID=""; CPID=""; RC=2
START=$(date +%s); CVER=""; CRC=""; TRC=""; WALL=""
lastn() { awk -v n="$1" '{a[NR]=$0} END{s=NR-n+1; if(s<1)s=1; for(i=s;i<=NR;i++) print a[i]}'; }
log() { echo "[$(date +%H:%M:%S)] $*" | tee -a "$LOG"; }

cleanup() {
  trap - EXIT INT TERM HUP
  [ -n "$CPID" ] && kill $CPID 2>/dev/null && sleep 1
  [ -n "$PSPID" ] && kill $PSPID 2>/dev/null
  [ -n "$PXPID" ] && kill $PXPID 2>/dev/null
  python3 "$CHK/job_checks.py" meta --job "$JOB" --exit "$RC" --start "$START" --alias "$ALIAS:latest" --ctx "$CTX" \
    --workdir "$WORKDIR" --codex-version "$CVER" ${CRC:+--codex-rc "$CRC"} ${WALL:+--codex-wall "$WALL"} ${TRC:+--tests-rc "$TRC"} --allow "$ALLOW" >>"$LOG" 2>&1 \
    && log "run_meta.json written" || log "WARNING: run_meta.json failed"
  if [ "$JOB_NO_RESTORE" = "1" ]; then
    log "cleanup: JOB_NO_RESTORE=1 (batch mode) - leaving models as they are; the caller must restore $LIVE"
  else
    log "cleanup: unloading Qwen4, warming $LIVE"
    ollama stop "$ALIAS:latest" >>"$LOG" 2>&1; ollama stop "$BASE" >>"$LOG" 2>&1
    curl -s --max-time 180 $OLLAMA_URL/api/generate -d '{"model":"'$LIVE'","prompt":"hi","stream":false,"options":{"num_predict":1}}' >/dev/null 2>>"$LOG" \
      && log "cleanup: $LIVE warmed" || log "cleanup: WARNING $LIVE warm-up failed"
    { echo "== ollama ps after cleanup"; ollama ps; } >>"$LOG" 2>&1
  fi
  log "exit=$RC jobdir=$JOB"
  exit $RC
}

log "job $TS workdir=$WORKDIR timeout=$TIMEOUT allow=[$ALLOW]"
[ -d "$WORKDIR" ] || { log "ERROR: workdir not found: $WORKDIR"; RC=2; exit 2; }
WORKDIR=$(cd "$WORKDIR" && pwd)
exec 9>"$B/run/run_job.lock"; flock -n 9 || { log "ERROR: another qwen4_code job holds the lock"; RC=2; exit 2; }
trap cleanup EXIT; trap 'RC=130; exit 130' INT; trap 'RC=143; exit 143' TERM HUP
pgrep -f 'model_logging_proxy\.py' >/dev/null && { log "ERROR: a host_proxy is already running; refusing to hijack its socket"; RC=2; exit 2; }
[ -x "$B/prefix/bin/codex" ] && command -v bwrap >/dev/null || { log "ERROR: codex or bwrap missing"; RC=2; exit 2; }
[ -f "$CHK/job_checks.py" ] && [ -f "$CHK/check_fake_refs.py" ] && [ -f "$CHK/model_logging_proxy.py" ] || { log "ERROR: check scripts missing in $CHK"; RC=2; exit 2; }
CVER=$("$B/prefix/bin/codex" --version 2>/dev/null | head -1)
SZ=$(du -sm "$WORKDIR" | cut -f1); [ "$SZ" -le 50 ] || { log "ERROR: workdir is ${SZ}MB (>50MB); too big for this tool"; RC=2; exit 2; }
SEC=$(find "$WORKDIR" -type f \( -name '.env*' -o -name '*.pem' -o -name '*.key' -o -name 'id_rsa*' -o -name '*.db' -o -name '*.sqlite*' -o -name 'credentials*' \) -not -path '*/.git/*' | head -5)
[ -z "$SEC" ] || { log "ERROR: workdir has secret-looking files, refusing: $SEC"; RC=2; exit 2; }
curl -sf --max-time 5 $OLLAMA_URL/api/version >/dev/null || { log "ERROR: ollama not answering"; RC=2; exit 2; }
{ echo "== GPU"; nvidia-smi --query-gpu=name,driver_version,memory.used,memory.total --format=csv; echo "== ollama ps (before)"; ollama ps; } >>"$LOG" 2>&1 \
  || { log "ERROR: nvidia-smi failed (driver mismatch? reboot needed)"; RC=2; exit 2; }
nvidia-smi >/dev/null 2>&1 || { log "ERROR: GPU check failed"; RC=2; exit 2; }
ollama list | grep -q "^$BASE" || { log "ERROR: $BASE not installed"; RC=2; exit 2; }

if ollama list | grep -q "^$ALIAS:latest"; then log "alias $ALIAS present"; else
  printf 'FROM %s\nPARAMETER num_ctx %s\n' "$BASE" "$CTX" > "$JOB/alias.Modelfile"
  ollama create "$ALIAS" -f "$JOB/alias.Modelfile" >>"$LOG" 2>&1 && log "alias $ALIAS created (no new weights)" || { log "ERROR: alias create failed"; RC=2; exit 2; }
fi

log "stopping $LIVE (cannot share the GPU with Qwen4)"; ollama stop "$LIVE" >>"$LOG" 2>&1
mkdir -p "$SCR"; cp -a "$WORKDIR"/. "$SCR"/ ; ( cd "$SCR" && rm -rf .git )
ORIG=$JOB/orig; mkdir -p "$ORIG"; cp -a "$WORKDIR"/. "$ORIG"/; rm -rf "$ORIG/.git"
rm -f "$B/run/ollama.sock"
python3 "$CHK/model_logging_proxy.py" "$B/run/ollama.sock" "$JOB/proxy.log" >/dev/null 2>&1 9>&- & PXPID=$!
UP=0; for i in $(seq 1 20); do python3 -c "import socket,sys; s=socket.socket(socket.AF_UNIX); s.connect(sys.argv[1])" "$B/run/ollama.sock" 2>/dev/null && { UP=1; break; }; sleep 0.5; done
[ $UP -eq 1 ] || { log "ERROR: host proxy did not come up"; RC=2; exit 2; }
( exec 9>&-; while :; do { date +%T; ollama ps | sed 1d; } >>"$JOB/ollama-ps.log"; sleep 15; done ) & PSPID=$!

log "codex exec (model $ALIAS:latest, $CTX ctx, codex $CVER) in $SCR"
t0=$(date +%s)
timeout "$TIMEOUT" "$B/bin/sbx-run.sh" "$SCR" "$B/homes/codex" x codex exec --oss --local-provider ollama -m "$ALIAS:latest" --skip-git-repo-check --dangerously-bypass-approvals-and-sandbox --json "$PROMPT" >"$JOB/codex.log" 2>&1 </dev/null 9>&- &
CPID=$!; wait $CPID; CRC=$?; CPID=""; t1=$(date +%s); WALL=$((t1-t0)); log "codex rc=$CRC wall=$WALL s"
curl -s --max-time 10 $OLLAMA_URL/api/ps >"$JOB/api_ps_after.json" 2>/dev/null
[ $CRC -eq 124 ] && log "WARNING: codex hit the $TIMEOUT s timeout"
mv "$SCR/.strace.log" "$JOB/codex.strace.log" 2>/dev/null
NONLOCAL=$(grep 'connect(' "$JOB/codex.strace.log" 2>/dev/null | grep -v sun_path | grep -vcE 'inet_addr\("127\.|inet_pton\(AF_INET6, "::1"')
log "sandbox non-local connect attempts: $NONLOCAL; proxy denies: $(grep -c DENY "$JOB/proxy.log" 2>/dev/null || true)"

log "running tests in scratch copy: $TESTCMD"
timeout 300 "$B/bin/sbx-run.sh" "$SCR" "$B/homes/empty" x bash -c "$TESTCMD" >"$JOB/tests.log" 2>&1 </dev/null; TRC=$?
rm -f "$SCR/.strace.log"; lastn 3 <"$JOB/tests.log" | tee -a "$LOG"
log "tests rc=$TRC"

diff -ruN -x __pycache__ -x .pytest_cache -x '.strace*' "$ORIG" "$SCR" >"$JOB/diff.patch"
NF=$(grep -c '^diff ' "$JOB/diff.patch"); log "diff: $NF file(s) changed -> $JOB/diff.patch"
CT=$(grep '^+++ ' "$JOB/diff.patch" | awk '{print $2}' | sed "s#^$SCR/##" | grep -cE '(^|/)(test_[^/]*|[^/]*_test\.py|tests?)(/|$)')
rm -rf "$ORIG"

# --- scope / model / made-up-source checks -------------------------------------------------------------------------
MRC=0; SRC=0; FRC=0
python3 "$CHK/job_checks.py" model --job "$JOB" --alias "$ALIAS:latest" --ctx "$CTX" --changed "$NF" 2>&1 | tee -a "$LOG"; MRC=${PIPESTATUS[0]}
python3 "$CHK/job_checks.py" files --job "$JOB" --diff "$JOB/diff.patch" --strip "$SCR/" --allow "$ALLOW" 2>&1 | tee -a "$LOG"; SRC=${PIPESTATUS[0]}
GITARGS=(); [ -d "$WORKDIR/.git" ] && GITARGS+=(--git "$WORKDIR")
IFS=: read -ra RG <<<"$REF_GIT_DIRS"; for g in "${RG[@]}"; do [ -n "$g" ] && GITARGS+=(--git "$g"); done
python3 "$CHK/check_fake_refs.py" "$JOB/diff.patch" --strip "$SCR/" --root "$WORKDIR" --tree "$SCR" "${GITARGS[@]}" --out "$JOB/fake_refs.txt" 2>&1 | tee "$JOB/fake_refs.check.log" | lastn 8 | tee -a "$LOG"; FRC=${PIPESTATUS[0]}
python3 "$CHK/job_checks.py" fake-note --job "$JOB" --rc "$FRC"
[ "$FRC" = "0" ] || [ "$FRC" = "4" ] || log "WARNING: check_fake_refs.py returned $FRC (treated as a preflight problem)"

{ echo "job=$TS workdir=$WORKDIR scratch=$SCR model=$ALIAS:latest ctx=$CTX codex=$CVER codex_rc=$CRC codex_wall_s=$WALL tests_rc=$TRC files_changed=$NF test_files_touched=$CT model_rc=$MRC scope_rc=$SRC fake_refs_rc=$FRC"; } >"$JOB/summary.txt"
RC=0
[ $TRC -ne 0 ] && { RC=1; log "FAIL: tests did not pass in scratch copy"; }
[ "$FRC" = "4" ] && { RC=4; log "FAIL: made-up source reference(s) in added comments - see $JOB/fake_refs.txt"; }
[ "$FRC" != "0" ] && [ "$FRC" != "4" ] && { RC=2; log "FAIL: check_fake_refs.py errored (rc $FRC)"; }
[ $SRC -eq 3 ] && { RC=3; log "FAIL: scope - changed files outside the allow list - see $JOB/scope.txt"; }
[ $MRC -eq 2 ] && { RC=2; log "FAIL: model/context Codex used differs from the request (or no proof) - see run_meta.json"; }
[ $RC -eq 0 ] && log "PASS: tests pass, scope ok, no made-up refs, model verified. Review diff, run Checker, then apply by hand. Real workdir untouched."
echo "DIFF: $JOB/diff.patch"; echo "SCRATCH: $SCR"; echo "JOB: $JOB"
exit $RC
