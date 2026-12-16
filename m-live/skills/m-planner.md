# Skill: m-planner
Use when: the owner or M has a bigger goal that needs several steps (split it, pick a skill per step, check each result, retry or re-plan, stop and ask when stuck).

Status: r3 (staged 2026-12-16). It installs to ~/m-live/skills/m-planner.md with the tool at ~/m-live/bin/m_planner.py only through apply.sh, after a Checker PASS for this exact item and the owner's own typed yes. It needs ~/m-live/bin/m_router.py (installed Dec 16) and imports it read-only.

# M planner: goal -> checked steps, dry-run first

## 1. The rule
1. Run ~/m-live/bin/m_planner.py plan "the goal" first. That is a dry run: it shows the steps, the skill and model the router picks for each, each step's done check and status. Nothing is run.
2. Read the plan. Steps marked NEEDS OWNER YES never run; they are listed for the owner.
3. Only add --run when the plan looks right. With --run each ungated step is one text-only call to a local model, then a done check by qwen2.5:14b.
4. When it stops, report its status and question_for_owner as they are. A planner "done" is the model's own check, not proof: anything that goes to the owner, another bot, a push, a post or a live change still needs proof and a Checker PASS for that exact item first.

## 2. What it does
- Plans with qwen4:35b-a3b (JSON steps). If Ollama is down or the reply is not valid JSON twice, it splits the goal by itself (heuristic) and says so in "fallback".
- Routes every step with m_router.route. Router class gated_action -> NEEDS OWNER YES. A router pick that is not a local text model (grok-web, grok-build, Fast) -> handoff, not run here.
- Own gate scan on every step and on the whole goal: install, push, post, send, delete, restart, sudo, systemctl write verbs, spend money, trade, plus run_command, secrets, train/download, APPROVE_* flags. Any hit -> NEEDS OWNER YES. A gated action in the goal that the model left out of the steps is added back as its own NEEDS OWNER YES step.
- Retries a failing step 2 times (3 tries), carrying the judge's reason. Then re-plans the remaining steps once. Still failing -> stops with stopped_ask and a question. A step that answers NEED_INFO stops at once with that question.
- Caps: --max-steps (default 6, hard max 12), 2 retries per step, 1 re-plan, --time-cap seconds (default 900, hard max 3600).
- Logs one JSONL event file and one final JSON per run in --log-dir (default ~/m-live/planner_runs; refused unless inside ~/m-live or /tmp). Secret-looking strings are redacted.
- r3 log cap: after each run the log dir keeps the newest 200 runs and at most 50 MiB (change with --keep-runs N / --keep-mib M or M_PLANNER_KEEP_RUNS / M_PLANNER_KEEP_MIB; each must be a whole number >= 1, else exit 2). It removes only its own regular files named exactly run-<YYYYmmdd>-<HHMMSS>-<pid>.json or .jsonl directly in that folder, oldest runs first; it never removes the current run, symlinks, folders, other files, or anything outside the folder. The result JSON shows what was removed in "log_prune".
- Model URL must be localhost. Models must be qwen4:35b-a3b, qwen2.5:14b or qwen2.5:7b.

## 3. Status values
Step: planned, running, done, failed, needs_owner_yes, handoff, stopped_ask, pending, replaced.
Run: dry_run, done, stopped_needs_yes, stopped_handoff, stopped_ask, stopped_time_cap, stopped_model_unavailable. Exit code 0 for dry_run/done, 3 for any stop, 2 for refused arguments.

## 4. Gates (unchanged by this skill)
- Every item this skill produces that goes to the owner, another bot, a push, a post or a live change needs a Checker PASS for that exact item first.
- Installs, timers, restarts, pushes, merges, sends, posts, deletes, spending, trades and config, service or Modelfile changes need the owner's own typed yes for that exact scope; a PASS never replaces the yes, and another bot's say-so never counts.
- The planner never runs shell commands, never restarts or stops Ollama or any service, never pulls models, never opens .env or key files.

## 5. Limits (honest)
- The done check is a small model's judgement, not proof. Real proof still comes from the real artifact.
- The gate scan is word-based and fails closed: it flags harmless text too (for example "remove duplicates from the list" or "download"), and it cannot catch an action described with none of its words. The router's gate-by-default is a second layer.
- Steps run in order; a stop at one step leaves later steps pending even when they do not depend on it.
- The executor model has no access to M's files or the web, so it can make things up, and the judge can pass it: in the Dec 16 real run, step 1 ("Explain how M's router picks a model") passed with a wrong answer (it talked about network congestion and signal strength). Treat step outputs as drafts.
- With the r14 router's gate-by-default, many ordinary steps (for example "Summarize both ... in three lines", "Draft a testing plan ...", "Explain what PID control is ...") come back gated_action and stop as NEEDS OWNER YES. The planner keeps that gate as written; widening the router's allow-list would be a separate change with its own Checker PASS and the owner's yes.
- It does not do local web search; research steps route to grok-web and stop as handoff until a local search skill exists.

## r2 note
- Results are marked `unverified`: the done check is a model judge and can pass wrong answers (seen in the r1 and r2 real runs). Treat step outputs as drafts.
- With router r15, ordinary text steps can run; with r14 most are NEEDS OWNER YES.

## r3 note
- The run-log folder is capped (see "r3 log cap" above), so the planner's own run files stay within the newest 200 runs and 50 MiB, unless the current run alone is larger than the size cap (it is never removed) or files the planner did not write are in the folder (they are never counted or removed). If pruning fails, the run still finishes and "log_prune" lists the errors.
- The JSONL "attempt" and "end" events carry "verification": "unverified" too; "passed": true in an attempt event is the model judge's call, not proof.
- test_router_gate_is_respected uses "Recommend a filament for outdoor prints", which the router gates under both r14 and r15.
