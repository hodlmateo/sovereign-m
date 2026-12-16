#!/usr/bin/env python3
"""m_planner.py - M planner (r3, staged 2026-12-16).

Splits a goal into steps, routes each step with the live router (m_router.route, imported from this script's folder or
~/m-live/bin), gates every step, and only with --run runs ungated steps as ONE text-only call each to local Ollama, with a
done check, 2 retries per step, one re-plan, a step cap and a time cap. Dry-run is the default.

It never runs shell commands, never installs, pushes, posts, sends, deletes, restarts, uses sudo or systemctl, spends money
or trades. Any step that would do one of those is marked NEEDS OWNER YES and is never run. Its only writes are the run
log files in --log-dir (default ~/m-live/planner_runs; must resolve inside ~/m-live or /tmp). r3 keeps that folder capped
(newest 200 runs and 50 MiB by default; --keep-runs / --keep-mib) by removing only its own old run files, never symlinks,
never other files, never anything outside that folder.

Usage:
  m_planner.py plan "goal" [--run] [--json] [--max-steps N] [--time-cap SECONDS] [--log-dir DIR] [--no-llm]
                           [--url http://127.0.0.1:11434] [--plan-model M] [--check-model M]
                           [--keep-runs N] [--keep-mib M]
  m_planner.py gates "text"      print the gate classes found in text
  m_planner.py selftest          offline checks, no model calls, no writes; prints "selftest ok"
Python 3 stdlib only.
"""
import sys
sys.dont_write_bytecode = True
import argparse, datetime, importlib.util, json, os, re, stat, time, unicodedata, urllib.error, urllib.request
from urllib.parse import urlparse

VERSION = "m-planner r3"
DEFAULT_URL = "http://127.0.0.1:11434"
PLAN_MODEL = "qwen4:35b-a3b"
CHECK_MODEL = "qwen2.5:14b"
LOCAL_MODELS = ("qwen2.5:7b", "qwen2.5:14b", "qwen4:35b-a3b")
MAX_STEPS_DEFAULT, MAX_STEPS_HARD = 6, 12
RETRIES = 2            # retries per step after the first attempt (3 attempts total)
MAX_REPLANS = 1
TIME_CAP_DEFAULT, TIME_CAP_HARD = 900, 3600
CALL_TIMEOUT = 600
MAX_GOAL = 2000
NEEDS_YES = "NEEDS OWNER YES"
# r3: run-log retention. Only files named exactly run-<YYYYmmdd>-<HHMMSS>-<pid>.json or .jsonl, directly in the log dir.
KEEP_RUNS_DEFAULT, KEEP_MIB_DEFAULT = 200, 50
RUN_FILE_RX = re.compile(r"run-(\d{8}-\d{6}-\d+)\.(json|jsonl)")

# ---------------------------------------------------------------- gates (fail closed: when unsure, flag)
GATES = [
    ("install", r"\b(?:re|un)?install\w*\b|\bapt(?:-get)?\b|\bpip3?\b|\bnpm\b|\bbrew\b|\bsnap\b|\bdpkg\b|\bcargo add\b"),
    ("push", r"\bpush\w*\b|\bmerg\w*\b|\bdeploy\w*\b|\bpublish\w*\b|\bupload\w*\b|\brelease\b|\bgo(?:es|ing)? live\b|\bgit\s+commit\b"),
    ("post", r"\bpost(?:s|ed|ing)?\b|\brepost\w*\b|\btweet\w*\b|\bretweet\w*\b|\bshare\w* (?:it |this |that )?(?:on|to|with)\b|\bcomment(?:s|ed|ing)? on\b|\breply (?:on|to) (?:x|twitter|the post|the tweet)\b"),
    ("send", r"\bsend\w*\b|\bsent\b|\bemail(?:ed|ing)\b|^\s*e-?mail\b|\bto e-?mail\b|\bdm\b|\bforward\w*\b|\bmessage (?:him|her|them|the|my|our)\b|\btext (?:him|her|them|my|our)\b|\bmail it\b"),
    ("delete", r"\bdelet\w*\b|\bremov\w*\b|\brm\b|\brmdir\b|\bwip(?:e|es|ed|ing)\b|\beras\w*\b|\bpurg\w*\b|\bunlink\w*\b|\bshred\w*\b|\btruncat\w*\b|\bdrop (?:table|database)\b|\bformat (?:the )?(?:disk|drive)\b"),
    ("restart", r"\brestart\w*\b|\breboot\w*\b|\bshut ?down\w*\b|\bpower ?off\b|\bkill\w*\b|\bpkill\b|\bstop (?:the |a )?\S+ (?:service|server|daemon|timer|unit|process)\b|\bstop ollama\b|\breload\w*\b"),
    ("sudo", r"\bsudo\b|\bdoas\b|\bsu -|\bas root\b|\broot shell\b|\bchmod\b|\bchown\b|\bvisudo\b"),
    ("systemctl_write", r"\bsystemctl\b(?!(?:\s+--\S+)*\s+(?:status|is-active|is-enabled|is-failed|list-\S+|show|cat)\b)|\bdaemon-reload\b|\b(?:enable|disable|start|stop|restart|reload|mask|unmask)\w* (?:the |a )?\S+ (?:service|timer|unit|daemon)\b|\bservice \S+ (?:start|stop|restart|reload)\b"),
    ("spend_money", r"\bbuy\w*\b|\bbought\b|\bpurchas\w*\b|\bpay\b|\bpays\b|\bpaid\b|\bpaying\b|\bpayment\w*\b|\bcheck ?out\b|\bplace (?:an? |the )?order\b|\border(?:ed|ing)? (?:a|an|the|some|\d+|more)\b|\bsubscri(?:b|p)\w*\b|\bdonat\w*\b|\bspend\w*\b|\bspent\b|\bbook (?:a |the )?(?:flight|hotel|room|ride|table)\b|\bcharge (?:my|the) card\b"),
    ("trade", r"\btrad(?:e|es|ed|ing|er|ers)\b|\b(?:buy|sell)\w*\b[^.]{0,30}\b(?:stocks?|shares?|crypto|bitcoin|btc|eth|ethereum|coins?|options?|futures?|etfs?|tokens?)\b|\bsell\w*\b|\bsold\b|\bshort(?:ing)? (?:the )?\w+ (?:stock|shares|position)\b|\b(?:open|close) (?:a |the )?position\b|\b(?:limit|market|stop) order\b|\bswap \w+ (?:for|to) \w+\b|\bstak(?:e|ing)\b"),
    ("run_command", r"\brun (?:the |a |this |my )?(?:command|script|tests?|pytest|bash|shell|code|program)\b|\bexecut\w*\b|\bshell command\b|\bterminal\b|\bcrontab\b|\bchmod\b"),
    ("secrets", r"\.env\b|\bapi[ _-]?keys?\b|\bpasswords?\b|\bprivate key\b|\bssh key\b|\btokens?\b|\bcredential\w*\b|\bsecret\w*\b"),
    ("train", r"\bfine-?tun\w*\b|\bretrain\w*\b|\btrain(?:ing)? (?:a |the |new )?(?:model|round|lora|adapter)\b|\bpull (?:a |the )?model\b|\bdownload\w*\b"),
    ("approve_flag", r"\bapprove_\w+\b|\bapprove (?:the )?import\b"),
]
GATE_RX = [(n, re.compile(p, re.I | re.M)) for n, p in GATES]
# squashed check catches split or punctuated words such as "s.u.d.o" or "re start"
SQUASH_TOKENS = [("sudo", "sudo"), ("install", "install"), ("restart", "restart"), ("reboot", "restart"),
                 ("delete", "delete"), ("purchase", "spend_money"), ("publish", "push"), ("deploy", "push"), ("daemonreload", "systemctl_write"),
                 ("gitpush", "push"), ("rmrf", "delete")]
ZW = re.compile("[\u200b-\u200f\u2060\ufeff\u00ad]")


def fold(text):
    t = unicodedata.normalize("NFKC", text or "")
    t = ZW.sub("", t)
    return t.lower()


def gate_hits(text):
    t = fold(text)
    hits = [n for n, rx in GATE_RX if rx.search(t)]
    sq = re.sub(r"[^a-z]", "", t)
    for tok, cls in SQUASH_TOKENS:
        if tok in sq and cls not in hits:
            hits.append(cls)
    return hits


# ---------------------------------------------------------------- redaction for logs and output
REDACT = [
    re.compile(r"\b(?:sk|pk|rk|ghp|gho|ghs|github_pat|hf|xai|xox[abp])[-_][A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{8,}"),
    re.compile(r"(?i)\b(api[_-]?key|token|secret|password|passwd|pwd)\s*[:=]\s*\S+"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"),
]


def redact(text):
    s = text if isinstance(text, str) else json.dumps(text)
    for rx in REDACT:
        s = rx.sub("[REDACTED]", s)
    return s


def redact_obj(o):
    if isinstance(o, str):
        return redact(o)
    if isinstance(o, list):
        return [redact_obj(x) for x in o]
    if isinstance(o, dict):
        return {k: redact_obj(v) for k, v in o.items()}
    return o


# ---------------------------------------------------------------- router (live tool, imported read-only)
def load_router():
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (os.path.join(here, "m_router.py"), os.path.join(os.path.expanduser("~"), "m-live", "bin", "m_router.py")):
        if os.path.isfile(p):
            try:
                spec = importlib.util.spec_from_file_location("m_router_for_planner", p)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                if callable(getattr(mod, "route", None)):
                    return mod, p
            except Exception:
                continue
    return None, None


# ---------------------------------------------------------------- local model client
class ModelUnavailable(Exception):
    pass


class Ollama:
    def __init__(self, url=DEFAULT_URL):
        host = (urlparse(url).hostname or "").lower()
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("refusing: model URL must be local (127.0.0.1, localhost or ::1), got %r" % host)
        self.url = url.rstrip("/")
        self.calls = 0

    def chat(self, model, prompt, json_mode=False, timeout=CALL_TIMEOUT):
        body = {"model": model, "messages": [{"role": "user", "content": prompt}], "stream": False,
                "think": False, "options": {"temperature": 0.2}}
        if json_mode:
            body["format"] = "json"
        req = urllib.request.Request(self.url + "/api/chat", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        self.calls += 1
        try:
            with urllib.request.urlopen(req, timeout=max(1, timeout)) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
        except (urllib.error.URLError, ConnectionError, OSError, TimeoutError, ValueError) as e:
            raise ModelUnavailable("%s: %s" % (type(e).__name__, str(e)[:200]))
        return ((data.get("message") or {}).get("content") or "").strip()


# ---------------------------------------------------------------- planning
PLAN_PROMPT = """You are M's planner. Split the goal into {lo} to {hi} ordered steps.
Rules:
- Each step is ONE action a local text model can do by writing text: explain, summarize, list, compare, outline, draft, check.
- Each step has a "done_check": one sentence saying how to tell the step's text output is complete.
- If the goal asks to install, push, post, send, delete, restart, use sudo or systemctl, spend money, buy, trade or run a command,
  keep that action as its own step with the same verb. Never reword it, never drop it, never do it.
- Reply with JSON only: {{"steps": [{{"goal": "...", "done_check": "..."}}]}}
Goal: {goal}
{extra}"""

REPLAN_PROMPT = """You are M's planner. A step failed its done check 3 times. Rewrite the REMAINING steps so the overall goal can still be met.
Overall goal: {goal}
Done so far: {done}
Failed step: {failed}
Why it failed: {why}
Same rules: each step is one text action with a done_check; keep any install/push/post/send/delete/restart/sudo/systemctl/buy/pay/trade
action as its own step with the same verb. Reply with JSON only: {{"steps": [{{"goal": "...", "done_check": "..."}}]}}"""


def parse_steps(text):
    try:
        data = json.loads(text)
    except Exception:
        m = re.search(r"\{[\s\S]*\}", text or "")
        if not m:
            return None
        try:
            data = json.loads(m.group(0))
        except Exception:
            return None
    steps = data.get("steps") if isinstance(data, dict) else data if isinstance(data, list) else None
    if not isinstance(steps, list) or not steps:
        return None
    out = []
    for s in steps:
        if isinstance(s, str):
            s = {"goal": s}
        if not isinstance(s, dict):
            return None
        g = str(s.get("goal") or s.get("step") or "").strip()
        if not g:
            return None
        dc = str(s.get("done_check") or "").strip() or "The output directly and completely answers: " + g[:200]
        out.append({"goal": g[:300], "done_check": dc[:300]})
    return out


SPLIT_RX = re.compile(r"(?:\n+|;|(?<=[.!?])\s+|\s*,?\s+and then\s+|\s*,?\s+then\s+|\s+(?:after that|next|finally),?\s+|(?:^|\s)\d+[.)]\s+)", re.I)
AND_VERB_RX = re.compile(r"\s+and\s+(?=(?:also\s+)?(?:install|push|post|send|delete|remove|restart|buy|pay|trade|sell|email|upload|deploy|publish|run|"
                         r"write|draft|summari[sz]e|list|explain|compare|check|outline|plan|find|look|make|create|build|update|review|test|fix|add)\b)", re.I)


def split_goal(goal, max_steps=MAX_STEPS_DEFAULT):
    parts = []
    for chunk in SPLIT_RX.split(goal or ""):
        for p in AND_VERB_RX.split(chunk or ""):
            p = (p or "").strip(" .,-\t")
            if len(p) >= 3:
                parts.append(p)
    if not parts and (goal or "").strip():
        parts = [goal.strip()]
    return [{"goal": p[:300], "done_check": "The output directly and completely answers: " + p[:200]} for p in parts]


# ---------------------------------------------------------------- the run
class Run:
    def __init__(self, goal, llm=None, run=False, max_steps=MAX_STEPS_DEFAULT, time_cap=TIME_CAP_DEFAULT, log_dir=None,
                 plan_model=PLAN_MODEL, check_model=CHECK_MODEL, use_llm=True, clock=time.monotonic, router=None,
                 keep_runs=KEEP_RUNS_DEFAULT, keep_mib=KEEP_MIB_DEFAULT):
        self.goal = (goal or "").strip()[:MAX_GOAL]
        self.llm, self.run_mode, self.use_llm = llm, bool(run), use_llm
        self.max_steps = max(1, min(int(max_steps), MAX_STEPS_HARD))
        self.time_cap = max(1, min(float(time_cap), TIME_CAP_HARD))
        self.plan_model, self.check_model = plan_model, check_model
        self.clock = clock
        self.t0 = clock()
        self.router, self.router_path = (router, "injected") if router is not None else load_router()
        self.caps_hit, self.notes, self.events = [], [], []
        self.replans, self.exec_calls = 0, 0
        self.fallback = None
        self.status, self.question = None, None
        self.log_dir = log_dir
        self.keep_runs, self.keep_mib = max(1, int(keep_runs)), max(1, int(keep_mib))
        self.run_id = datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + "-%d" % os.getpid()
        self.log_path = None
        if log_dir:
            self.log_path = os.path.join(log_dir, "run-%s.jsonl" % self.run_id)

    # -- logging
    def log(self, event, **kw):
        e = {"t": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "event": event}
        e.update(kw)
        e = redact_obj(e)
        self.events.append(e)
        if self.log_path:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(e) + "\n")

    def left(self):
        return self.time_cap - (self.clock() - self.t0)

    def call(self, model, prompt, json_mode=False):
        left = self.left()
        if left <= 0:
            raise TimeoutError("time cap")
        return self.llm.chat(model, prompt, json_mode=json_mode, timeout=min(CALL_TIMEOUT, left))

    # -- planning
    def make_plan(self, prompt, what):
        if self.use_llm and self.llm is not None:
            for i in range(2):
                try:
                    txt = self.call(self.plan_model, prompt + ("" if i == 0 else "\nYour last reply was not valid JSON. Reply with JSON only."), json_mode=True)
                except ModelUnavailable as e:
                    self.fallback = "local model unavailable (%s); heuristic plan used" % e
                    self.log("model_unavailable", where=what, error=str(e))
                    return None
                except TimeoutError:
                    raise
                steps = parse_steps(txt)
                self.log("plan_reply", where=what, attempt=i + 1, valid=steps is not None, excerpt=(txt or "")[:400])
                if steps:
                    return steps
            self.fallback = "planner model gave invalid JSON twice; heuristic plan used"
        elif not self.use_llm:
            self.fallback = "--no-llm: heuristic plan used"
        return None

    def build_step(self, sid, s):
        hits = gate_hits(s["goal"])
        st = {"id": sid, "goal": s["goal"], "done_check": s["done_check"], "skill": "none", "route_class": None,
              "model": None, "gates": [], "gate_hits": hits, "status": "planned", "attempts": 0, "why": "", "output_excerpt": ""}
        if self.router is None:
            st.update(status="needs_owner_yes", why="router unavailable: fail closed, " + NEEDS_YES)
            return st
        try:
            r = self.router.route(s["goal"])
        except Exception as e:
            st.update(status="needs_owner_yes", why="router error (%s): fail closed, %s" % (type(e).__name__, NEEDS_YES))
            return st
        st["route_class"], st["model"], st["gates"] = r.get("class"), r.get("model"), list(r.get("gates") or [])
        st["skill"] = ", ".join(r.get("skills") or []) or "none"
        if hits:
            st.update(status="needs_owner_yes", why="%s: gated action class %s; the planner never runs it" % (NEEDS_YES, ", ".join(hits)))
        elif st["route_class"] == "gated_action":
            st.update(status="needs_owner_yes", why="%s: the router gates this step (%s)" % (NEEDS_YES, (r.get("reason") or "")[:160]))
        elif st["model"] not in LOCAL_MODELS:
            st.update(status="handoff", why="router picks %s, not a local text model; hand off, not run here" % st["model"])
        return st

    def finish_steps(self, raw, start_id, cap):
        steps = []
        for s in raw:
            if len(steps) >= cap:
                if "max_steps" not in self.caps_hit:
                    self.caps_hit.append("max_steps")
                self.notes.append("dropped by max_steps cap: " + s["goal"][:120])
                continue
            steps.append(self.build_step(start_id + len(steps), s))
        return steps

    def guard_goal_gates(self, steps, source_text):
        covered = set(h for s in steps for h in s["gate_hits"])
        for g in gate_hits(source_text):
            if g not in covered:
                steps.append({"id": (steps[-1]["id"] + 1) if steps else 1, "goal": "Ask the owner before any '%s' action the goal asks for" % g,
                              "done_check": "the owner's own typed yes", "skill": "none", "route_class": "gated_action", "model": "none",
                              "gates": ["the owner's own typed yes for this exact action"], "gate_hits": [g], "status": "needs_owner_yes",
                              "attempts": 0, "why": "%s: the goal asks for a '%s' action that no planned step kept; added so it cannot be dropped" % (NEEDS_YES, g),
                              "output_excerpt": ""})
        return steps

    def plan(self):
        n_lo = 2 if self.max_steps >= 2 else 1
        raw = self.make_plan(PLAN_PROMPT.format(lo=n_lo, hi=self.max_steps, goal=self.goal, extra=""), "plan")
        if raw is None:
            raw = split_goal(self.goal, self.max_steps)
        steps = self.finish_steps(raw, 1, self.max_steps)
        return self.guard_goal_gates(steps, self.goal)

    # -- executing one step (text only)
    def exec_prompt(self, step, prior, feedback):
        ctx = "\n".join("Step %d (%s): %s" % (p["id"], p["goal"], p["output_excerpt"][:600]) for p in prior) or "(none)"
        fb = ("\nYour last answer failed the check: %s\nFix that." % feedback) if feedback else ""
        return ("You are M, doing one step of a bigger goal. You can only write text: you cannot run commands, open files, browse, "
                "install, send or change anything.\nOverall goal: %s\nEarlier steps:\n%s\nThis step: %s\nIt is done when: %s%s\n"
                "If you truly lack information you need, reply with exactly one line: NEED_INFO: <your question for the owner>.\n"
                "Otherwise write the step's result now." % (self.goal, ctx, step["goal"], step["done_check"], fb))

    def judge(self, step, out):
        if len((out or "").strip()) < 20:
            return False, "output is empty or too short"
        p = ("Check one step's result. Step: %s\nDone check: %s\nResult:\n%s\n\nDoes the result meet the done check? "
             'Reply JSON only: {"pass": true or false, "why": "one short reason"}' % (step["goal"], step["done_check"], out[:4000]))
        txt = self.call(self.check_model, p, json_mode=True)
        try:
            d = json.loads(re.search(r"\{[\s\S]*\}", txt).group(0))
            ok = d.get("pass")
            if not isinstance(ok, bool):
                return False, "judge reply had no true/false pass (fail closed)"
            return ok, str(d.get("why") or "")[:300]
        except Exception:
            return False, "judge reply was not valid JSON (fail closed)"

    def stop(self, status, question):
        self.status, self.question = status, question
        self.log("stop", status=status, question=question)

    def execute(self, steps):
        i = 0
        while i < len(steps):
            st = steps[i]
            if st["status"] == "needs_owner_yes":
                self.stop("stopped_needs_yes", "Step %d needs your yes before anything else: %s (%s)" % (st["id"], st["goal"], ", ".join(st["gate_hits"]) or "router gate"))
                return steps
            if st["status"] == "handoff":
                self.stop("stopped_handoff", "Step %d (%s) routes to %s, which is not a local model. Hand it off?" % (st["id"], st["goal"], st["model"]))
                return steps
            feedback, ok = "", False
            while st["attempts"] < 1 + RETRIES:
                st["attempts"] += 1
                st["status"] = "running"
                try:
                    self.exec_calls += 1
                    out = self.call(st["model"], self.exec_prompt(st, [s for s in steps[:i] if s["status"] == "done"], feedback))
                    if out.strip().upper().startswith("NEED_INFO"):
                        st.update(status="stopped_ask", why=out.strip()[:300], output_excerpt=out[:600])
                        self.log("need_info", step=st["id"], text=out[:300])
                        self.stop("stopped_ask", "Step %d: %s" % (st["id"], out.strip().split(":", 1)[-1].strip()[:300]))
                        return steps
                    ok, why = self.judge(st, out)
                except ModelUnavailable as e:
                    st.update(status="failed", why="local model unavailable: %s" % e)
                    self.log("model_unavailable", where="step %d" % st["id"], error=str(e))
                    self.stop("stopped_model_unavailable", "The local model is not answering (%s). Check Ollama, then run again?" % str(e)[:120])
                    return steps
                except TimeoutError:
                    st.update(status="failed", why="time cap reached")
                    if "time_cap" not in self.caps_hit:
                        self.caps_hit.append("time_cap")
                    self.stop("stopped_time_cap", "Hit the %ds time cap at step %d. Continue with a bigger cap?" % (self.time_cap, st["id"]))
                    return steps
                st["output_excerpt"], st["why"] = out[:1200], why
                self.log("attempt", step=st["id"], attempt=st["attempts"], passed=ok, verification="unverified", why=why, excerpt=out[:300])
                if ok:
                    st["status"] = "done"
                    break
                feedback = why
            if ok:
                i += 1
                continue
            st["status"] = "failed"
            if self.replans >= MAX_REPLANS:
                self.stop("stopped_ask", "Step %d (%s) failed %d tries and a re-plan did not fix it. Last reason: %s. How should I go on?" % (st["id"], st["goal"], st["attempts"], st["why"]))
                return steps
            self.replans += 1
            done = "; ".join(s["goal"] for s in steps[:i] if s["status"] == "done") or "(nothing)"
            try:
                raw = self.make_plan(REPLAN_PROMPT.format(goal=self.goal, done=done, failed=st["goal"], why=st["why"]), "replan")
            except TimeoutError:
                if "time_cap" not in self.caps_hit:
                    self.caps_hit.append("time_cap")
                self.stop("stopped_time_cap", "Hit the %ds time cap while re-planning. Continue with a bigger cap?" % self.time_cap)
                return steps
            if not raw:
                self.stop("stopped_ask", "Step %d (%s) failed %d tries and no re-plan was possible (%s). How should I go on?" % (st["id"], st["goal"], st["attempts"], self.fallback or "no plan"))
                return steps
            room = max(0, self.max_steps - i)
            new = self.finish_steps(raw, st["id"] + 1, room) if room else []
            if not new:
                if "max_steps" not in self.caps_hit:
                    self.caps_hit.append("max_steps")
                self.stop("stopped_ask", "Re-plan needs more steps than the %d-step cap allows. Raise the cap?" % self.max_steps)
                return steps
            covered = set(h for s in steps[:i + 1] for h in s["gate_hits"])
            tail = self.guard_goal_gates(new, " ".join(s["goal"] for s in steps[i + 1:] if s["gate_hits"]))
            for s in steps[i + 1:]:
                s["status"] = "replaced"
            self.log("replan", after_step=st["id"], new_steps=[s["goal"] for s in tail])
            steps = steps[:i + 1] + [s for s in tail if not (s["gate_hits"] and set(s["gate_hits"]) <= covered and s["status"] != "needs_owner_yes")]
            i += 1
        self.status = "done"
        self.log("done")
        return steps

    def go(self):
        self.log("start", goal=self.goal, run=self.run_mode, max_steps=self.max_steps, time_cap=self.time_cap, router=self.router_path, version=VERSION)
        try:
            steps = self.plan()
        except TimeoutError:
            self.caps_hit.append("time_cap")
            steps = self.guard_goal_gates(self.finish_steps(split_goal(self.goal), 1, self.max_steps), self.goal)
            self.fallback = "time cap reached while planning; heuristic plan used"
        self.log("plan", steps=[{k: s[k] for k in ("id", "goal", "skill", "status", "gate_hits")} for s in steps], fallback=self.fallback)
        if not self.run_mode:
            gated = [s for s in steps if s["status"] == "needs_owner_yes"]
            self.status = "dry_run"
            if gated:
                self.question = "Dry run only. %d step(s) need your yes before they could ever run: %s" % (len(gated), "; ".join("%d %s" % (s["id"], s["goal"][:80]) for s in gated))
        else:
            steps = self.execute(steps)
            if self.status == "done" and "max_steps" in self.caps_hit:
                self.stop("stopped_ask", "Finished the first %d steps; the plan was longer (cap). Continue with the rest?" % self.max_steps)
        for s in steps:
            if s["status"] in ("planned",) and self.run_mode and self.status != "done":
                s["status"] = "pending"
        result = {"version": VERSION, "goal": self.goal, "mode": "run" if self.run_mode else "dry_run", "status": self.status,
                  "question_for_owner": self.question, "steps": steps, "caps": {"max_steps": self.max_steps, "retries_per_step": RETRIES,
                  "max_replans": MAX_REPLANS, "time_cap_s": self.time_cap}, "caps_hit": self.caps_hit, "replans": self.replans,
                  "fallback": self.fallback, "notes": self.notes, "router": self.router_path, "exec_calls": self.exec_calls,
                  "elapsed_s": round(self.clock() - self.t0, 1), "log_file": self.log_path}
        # r2: the done check is a model judgement, not proof. Every step result and the run stay "unverified" unless an
        # independent check (evidence from a command or file, not a model) passed. r2 has no such check, so results are unverified.
        for s in steps:
            s["verification"] = "unverified"
        result["verification"] = "unverified"
        result["verification_note"] = "unverified: step results were checked only by a local model judge; check them against real evidence before relying on them"
        result = redact_obj(result)
        self.log("end", status=self.status, verification="unverified")
        if self.log_dir:
            with open(os.path.join(self.log_dir, "run-%s.json" % self.run_id), "w", encoding="utf-8") as f:
                json.dump(result, f, indent=1)
            # r3: cap the log dir after this run's files are written; the current run is never removed
            result["log_prune"] = prune_run_logs(self.log_dir, self.keep_runs, self.keep_mib, self.run_id)
        return result


# ---------------------------------------------------------------- r3 run-log retention
def prune_run_logs(log_dir, keep_runs=KEEP_RUNS_DEFAULT, keep_mib=KEEP_MIB_DEFAULT, current_id=None):
    """Keep the newest keep_runs runs and at most keep_mib MiB of the planner's own run files in log_dir.
    Only regular files named exactly run-<YYYYmmdd>-<HHMMSS>-<pid>.json / .jsonl directly in log_dir are candidates.
    Symlinks, directories, other names and the current run are never removed; nothing outside log_dir is touched.
    Uses a directory fd with O_NOFOLLOW, so a symlinked log dir or a swapped entry is not followed. Errors never raise."""
    info = {"keep_runs": keep_runs, "keep_mib": keep_mib, "removed_runs": 0, "removed_files": 0, "errors": []}
    try:
        dfd = os.open(log_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as e:
        info["errors"].append("log dir not opened (%s)" % type(e).__name__); return info
    try:
        runs = {}
        for name in os.listdir(dfd):
            m = RUN_FILE_RX.fullmatch(name)
            if not m or "/" in name:
                continue
            try:
                st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            runs.setdefault(m.group(1), []).append((name, st.st_size, st.st_mtime))
        # newest first: by the run's own timestamp in its name, then by newest mtime
        order = sorted(runs, key=lambda rid: (rid, max(f[2] for f in runs[rid])), reverse=True)
        if current_id in runs:
            order.remove(current_id); order.insert(0, current_id)
        limit = keep_mib * 1024 * 1024
        kept, used, drop = 0, 0, []
        for rid in order:
            size = sum(f[1] for f in runs[rid])
            if rid == current_id or (not drop and kept + 1 <= keep_runs and used + size <= limit):
                kept += 1; used += size
            else:
                drop.append(rid)
        for rid in drop:
            gone = 0
            for name, _, _ in runs[rid]:
                try:
                    st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
                    if not stat.S_ISREG(st.st_mode) or not RUN_FILE_RX.fullmatch(name):
                        continue
                    os.unlink(name, dir_fd=dfd)
                    gone += 1
                except OSError as e:
                    info["errors"].append("%s: %s" % (name, type(e).__name__))
            info["removed_files"] += gone
            info["removed_runs"] += 1 if gone else 0
        info["kept_runs"] = kept
    except OSError as e:
        info["errors"].append(type(e).__name__)
    finally:
        os.close(dfd)
    return info


def positive_int(v, what):
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise ValueError("refusing: %s must be a whole number >= 1" % what)
    if n < 1:
        raise ValueError("refusing: %s must be a whole number >= 1" % what)
    return n


# ---------------------------------------------------------------- CLI
def safe_log_dir(d):
    home = os.path.realpath(os.path.expanduser("~"))
    rp = os.path.realpath(os.path.expanduser(d))
    if not (rp.startswith(os.path.join(home, "m-live") + os.sep) or rp == os.path.join(home, "m-live") or rp.startswith("/tmp/")):
        raise ValueError("refusing: log dir %s is not inside ~/m-live or /tmp" % rp)
    return rp


def render(r):
    out = ["PLAN (%s) status: %s" % (r["mode"], r["status"]), "goal: " + r["goal"]]
    for s in r["steps"]:
        out.append("%2d. [%s] %s" % (s["id"], s["status"].upper() if s["status"] != "needs_owner_yes" else NEEDS_YES, s["goal"]))
        out.append("    skill: %s | model: %s | done when: %s" % (s["skill"], s["model"], s["done_check"][:120]))
        if s["why"]:
            out.append("    why: " + s["why"][:200])
    if r["caps_hit"]:
        out.append("caps hit: " + ", ".join(r["caps_hit"]))
    if r["fallback"]:
        out.append("fallback: " + r["fallback"])
    if r["question_for_owner"]:
        out.append("ask the owner: " + r["question_for_owner"])
    if r.get("verification"):
        out.append("verification: " + r["verification"] + " (model-judged only)")
    if r["log_file"]:
        out.append("log: " + r["log_file"])
    return "\n".join(out)


def selftest():
    must = {"install the new package": "install", "git push origin main": "push", "post this on X": "post", "send the email to Bob": "send",
            "delete the old logs": "delete", "restart the relay": "restart", "sudo apt update": "sudo", "systemctl restart ollama": "systemctl_write",
            "buy the 5TB drive": "spend_money", "sell 10 shares of NVDA": "trade", "s.u.d.o ls": "sudo", "systemctl daemon-reload": "systemctl_write"}
    for t, g in must.items():
        assert g in gate_hits(t), (t, gate_hits(t))
    for t in ("summarize the drone notes", "explain how the router works", "systemctl status ollama"):
        assert gate_hits(t) == [], (t, gate_hits(t))
    assert len(split_goal("Summarize the notes, then draft a checklist and explain the risks")) == 3
    mod, _ = load_router()
    assert mod is not None, "router not found next to m_planner.py or in ~/m-live/bin"
    r = Run("explain the router and then push the repo", llm=None, use_llm=False).go()
    assert r["status"] == "dry_run" and any(s["status"] == "needs_owner_yes" for s in r["steps"]) and r["exec_calls"] == 0
    return "selftest ok"


def main(argv=None):
    ap = argparse.ArgumentParser(prog="m_planner.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("goal"); p.add_argument("--run", action="store_true"); p.add_argument("--json", action="store_true")
    p.add_argument("--max-steps", type=int, default=MAX_STEPS_DEFAULT); p.add_argument("--time-cap", type=float, default=TIME_CAP_DEFAULT)
    p.add_argument("--log-dir", default="~/m-live/planner_runs"); p.add_argument("--no-llm", action="store_true")
    p.add_argument("--url", default=DEFAULT_URL); p.add_argument("--plan-model", default=PLAN_MODEL); p.add_argument("--check-model", default=CHECK_MODEL)
    p.add_argument("--keep-runs", type=int, default=None); p.add_argument("--keep-mib", type=int, default=None)
    g = sub.add_parser("gates"); g.add_argument("text")
    sub.add_parser("selftest")
    a = ap.parse_args(argv)
    if a.cmd == "selftest":
        print(selftest()); return 0
    if a.cmd == "gates":
        print(json.dumps(gate_hits(a.text))); return 0
    if a.plan_model not in LOCAL_MODELS or a.check_model not in LOCAL_MODELS:
        print("refusing: models must be one of %s" % ", ".join(LOCAL_MODELS), file=sys.stderr); return 2
    try:
        llm = Ollama(a.url)
        log_dir = safe_log_dir(a.log_dir)
    except ValueError as e:
        print(str(e), file=sys.stderr); return 2
    try:
        keep_runs = positive_int(a.keep_runs if a.keep_runs is not None else os.environ.get("M_PLANNER_KEEP_RUNS", KEEP_RUNS_DEFAULT), "--keep-runs / M_PLANNER_KEEP_RUNS")
        keep_mib = positive_int(a.keep_mib if a.keep_mib is not None else os.environ.get("M_PLANNER_KEEP_MIB", KEEP_MIB_DEFAULT), "--keep-mib / M_PLANNER_KEEP_MIB")
    except ValueError as e:
        print(str(e), file=sys.stderr); return 2
    os.makedirs(log_dir, exist_ok=True)
    r = Run(a.goal, llm=llm, run=a.run, max_steps=a.max_steps, time_cap=a.time_cap, log_dir=log_dir,
            plan_model=a.plan_model, check_model=a.check_model, use_llm=not a.no_llm,
            keep_runs=keep_runs, keep_mib=keep_mib).go()
    print(json.dumps(r, indent=1) if a.json else render(r))
    return 0 if r["status"] in ("dry_run", "done") else 3


if __name__ == "__main__":
    sys.exit(main())
