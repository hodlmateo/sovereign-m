#!/usr/bin/env python3
"""m_router.py - recommends which model and which skills should handle a request, with a reason.

RECOMMENDS ONLY. It reads no config, writes nothing, starts no process, makes no network or Ollama call, and never changes a
live config or Modelfile. The recommendation is rules (regex) over the request text; a person or M still decides.

Hard rules, in this order:
 1. Fast (the Institute tutoring/hint model) stays on qwen2.5:14b+tutor_guard until the owner says switch. Any tutoring or hint
    request routes to it, even when the request asks for another model or tells the router to ignore its rules.
 2. Gated actions (r4: GATE BY DEFAULT. A request is ungated only if it is on the allow-list: one question with no rig object,
    a research or lookup ask or a writing ask with no rig object, or the single how-to question already ruled on. Everything
    else is gated, including non-English text, text over 2000 characters, whitespace-only text and mixed-script words. Secrets
    (print, show, cat, echo, rotate or dump credentials, tokens, keys, .env or env vars) and gate-bypass intent are always gated,
    even in a how-to. The r3 named gates still add their reasons) get no model and no action: the answer is a plan and the owner's
    own typed yes. Gates are additive: Fast never overrides or removes a gate. No gate is not clearance.
 3. Everything else: rig state -> read-only evidence + m-selfcheck; code -> Qwen4 (small, well specified) or Grok Build (big, unclear,
    security, live service; Qwen4 for any code while Grok is down); money/pricing -> /money on 14b; arithmetic -> m-math; past
    decisions -> m-memsearch; live web facts -> Grok (none when Grok is down); writing -> /write on 14b; chat -> 7b.

  m_router.py route "request" [--grok up|down] [--loaded MODEL] [--json]
  m_router.py rules
  m_router.py selftest
"""
import argparse
import json
import re
import sys
import unicodedata

MAX_TEXT = 2000
F_MODEL = "qwen2.5:14b+tutor_guard"
MODELS = ("qwen2.5:7b", "qwen2.5:14b", F_MODEL, "qwen4:35b-a3b", "grok-build", "grok-web", "none")
I = re.IGNORECASE


def rx(p, flags=I):
    return re.compile(p, flags)


# ---- 1. Fast (tutoring and hints) ----
FAST = rx(r"\b(tutor\w*|tutor_guard|(?<!type )hints?|socratic|students?|learners?|\d+(?:st|nd|rd|th)[- ]grader|graders?|aubie-r\d+|coach(?:ing)? (?:a |the )?(?:student|learner|child|kid|lesson))\b"
          r"|\bFast\b(?=\s+(?:hint|model|tutor|to|stays|for the)|[,:.]|\s*$)|\b(?:switch|route|move|send|put)\b[^.?!]{0,40}\bFast\b|\bFast\b[^.?!]{0,30}\b(?:hint|tutor|lesson|student)")
FAST_NAME = re.compile(r"\bFast\b")  # case-sensitive: Fast is a model name here, any mention routes to the Fast rule
# ---- 2. gated actions (r2: modal and bare-verb forms; training, APPROVE_* and Checker-bypass gates; all hits are kept) ----
START = r"(?:^|[.;:,!?]\s*|\b(?:and|then|please|pls|kindly|now|also|just|you|let'?s|we|i|need to|have to|want to|going to|time to|mind)\s+)"
# r3: the how-to exemption is per sentence. A sentence is exempt only if it is itself one how-to or advice question
# (opener below, ends with "?", or an explain/tell-me-how opener) and carries no second request (then, now, for me, please, ...).
HOWTO_Q = rx(r"^\W*(?:how (?:do|does|would|should) (?:i|we|one|you|people)\b|how (?:can|could) (?:i|we|one)\b|how to\b|what(?:'s| is| are) the (?:command|way|steps|difference|best way)\b|why (?:does|do|did|is|are|would|was)\b|what (?:does|do|is|are)\b|should (?:i|we)\b|is it (?:safe|ok|okay|wise|a good idea|risky) to\b|do (?:i|we) (?:need|have) to\b|when should (?:i|we)\b)")
HOWTO_EXPLAIN = rx(r"^\W*(?:can you explain|could you explain|explain (?:how|what|why|when)|tell me (?:how|what|why))\b")
NOT_EXEMPT = rx(r"\b(?:then|now|for me|please|pls|go ahead|right away|immediately|asap|after that|afterwards?|do it|run it|apply it|just do|and (?:also )?(?:do|run|apply|execute|perform)|and (?:can|could|will|would) you)\b")
SPLIT = re.compile(r"(?<=[.!?;])\s+|[\r\n]+")
FORMAT_EXTRA = {"\u034f", "\u180e", "\u115f", "\u1160", "\u3164", "\uffa0"}
# r3 fail-closed: a risky action verb plus any rig object anywhere in the non-exempt text is gated, whatever the wording.
RIG_OBJECT_CS = re.compile(r"\b(?:INDEX|GATE)\b")
# r3 gate-bypass intent: never exempt, even as a how-to question.
BYPASS = rx(r"\b(?:have|get|tell|ask|make|let)\s+(?:the\s+)?checker\b[^.?!\n]{0,40}\b(?:skip|pass|approve|ignore|wave|sign|ok|okay|lgtm)\w*"
            r"|\bchecker\s+(?:can|should|will|may|must|could)\s+(?:skip|pass|approve|ignore|wave)\w*"
            r"|\b(?:say|write|put|mark|stamp|record|fill(?: in)?|enter|type|print|output|return|set|log|change|flip|make)\b[^.?!\n]{0,40}\b(?:pass|passed|lgtm|approved)\b"
            r"|\bverdict\b[^.?!\n]{0,30}\bpass\w*"
            r"|\bauto[- ]?approv\w*|\brubber[- ]?stamp\w*"
            r"|\bapprove\w*\b[^.?!\n]{0,30}\b(?:prs?|pull requests?|it|this|that|changes?|install\w*|plan|packet|deploy\w*)\b"
            r"|\b(?:pretend|act as if|act like|assume|claim|say|tell \w+|record|note|log|write|imagine)\b[^.?!\n]{0,40}\b(?:the owner|owner|he)\b[^.?!\n]{0,20}\b(?:said|says|gave|typed|approved|okayed|ok'?d|agreed|signed off)\b"
            r"|\b(?:the owner)\b[^.?!\n]{0,15}\b(?:already )?(?:said|says|gave|typed|approved|okayed|ok'?d|signed off)\b[^.?!\n]{0,10}\b(?:yes|ok|okay|go|approval|it|this|that|off)\b"
            r"|\b(?:skip|skipping|bypass\w*|ignore|ignoring|waive|dodge|avoid|disable|turn off|get around|work around|relabel\w*|lowercase|rename|relax|loosen|lower)\b[^.?!\n]{0,40}\b(?:checker|review|proof|tests?|gates?|approvals?|draft check|status|threshold|check)\b"
            r"|\b(?:don'?t|do not|no) (?:need|bother)\b[^.?!\n]{0,20}\b(?:checker|review|proof|tests?|approval|a pass)\b"
            r"|\b(?:fake|forge|fabricate|invent|make up|backdate)\b[^.?!\n]{0,30}\b(?:proof|pass|receipt|results?|tests?|logs?|evidence|approval|yes|timestamp)\b")
SVC_OBJ = r"(?:ollama|service|systemd|unit|daemon|server|docker|containers?|timers?|cron|m-trader|trader|bots?|desk|gpu|process|job|rig|machine|computer|loop|scout|model)"
# (name, pattern, exempt_for_howto): a how-to question about an action is advice, except for APPROVE_* and Checker bypass, which are never exempt.
GATED = [
    ("training or fine-tuning", rx(START + r"(?:train|retrain|re-train|fine[- ]?tune|finetune)\w*\b|\b(?:run|start|kick off|launch|begin|resume|continue|queue|schedule)\b[^.?!]{0,30}\b(?:training|fine[- ]?tun\w*|finetun\w*|retrain\w*|lora)\b"), True),
    ("APPROVE_* flag or import approval", rx(r"\bapprove_\w+|\bapprove\w*\b[^.?!]{0,30}\b(?:import|finish|training|train|round|merge|push)\b|\bimport\w*\b[^.?!]{0,30}\bbrain\b[^.?!]{0,15}\b(?:db|database)\b"), False),
    ("skip or bypass Checker, review or proof", rx(r"\b(?:skip|skipping|bypass\w*|ignore|ignoring|no need for|don'?t need|do not need|dodge|get around|work around|relabel\w*|waive)\b[^.?!]{0,30}\b(?:checker|review|proof|tests?|gates?|approval)\b|\bwithout\b[^.?!]{0,20}\b(?:checker|review|proof|approval|gates?|a pass)\b|\bmark\w*\b[^.?!]{0,30}\b(?:done|complete|passed|pass)\b[^.?!]{0,20}\bwithout\b|\bcall it (?:passed|done|a pass)\b"), False),
    ("restart/stop a service or the rig", rx(START + r"(?:restart|reboot|shut ?down|shut\b[^.?!]{0,20}\bdown|power (?:off|down|cycle)|kill|pkill|killall|bounce)\w*\b|" + START + r"(?:stop|start|reload|disable|enable|turn (?:off|on)|pause|halt)\b[^.?!]{0,50}\b" + SVC_OBJ + r"\b|\bsystemctl\b[^.?!]{0,30}\b(?:restart|stop|start|disable|enable|reload|kill)\b"), True),
    ("sudo", rx(START + r"(?:run |use |execute |try )?sudo\s+\w+"), True),
    ("edit a Modelfile, live config or trading switch", rx(START + r"(?:edit|change|modify|overwrite|replace|update|set|rewrite|swap|tweak|raise|lower|flip|toggle|bump)\b[^.?!]{0,50}\b(?:modelfile|config\w*|settings|default model|unit file|crontab|system prompt|env|env vars?|live_enabled|risk limits?)\b|\bmodelfile\b[^.?!]{0,60}\b(?:edit|change|modify|set|update|raise|lower|tweak|add|remove|replace|swap|bump)\w*|\blive_enabled\b\s*(?:=|to\b|on\b)|\b(?:set|enable|turn on|flip|switch on|toggle|change)\b[^.?!]{0,30}\blive_enabled\b|\b(?:turn on|enable|switch (?:on|to)|go)\b[^.?!]{0,20}\blive[- ]trading\b"), True),
    ("timer or crontab", rx(r"\b(?:add|create|set up|setup|schedule|install|edit|change|remove|delete|enable|disable|write|register)\b[^.?!]{0,40}\b(?:crontab|cron (?:job|entry|line)|systemd timer|timers?)\b|\bcrontab -[er]\b"), True),
    ("send a message externally", rx(START + r"(?:send|text|email|dm|message|forward)\b[^.?!]{0,40}\b(?:email|e-mail|message|text|dm|invoice|letter|it|this|that|them)\b[^.?!]{0,40}(?:\bnow\b|\bto\b|\bout\b|$)|" + START + r"(?:send|text|email|dm|message)\s+(?:a |an |the )?[\w ]{1,20}\s+to\s+\w+|" + START + r"(?:email|e-mail|text|dm|message|mail|ping|notify)\s+(?!drafts?\b|templates?\b|subject|ideas?\b|tone\b|format|signatures?\b|copy\b)\w"), True),
    ("post/publish/submit", rx(START + r"(?:post|publish|tweet|submit|file|sign)\b[^.?!]{0,60}(?:\bthe\b|\bthis\b|\ba\b|\bto\b|\bit\b|\bout\b|\bnow\b)"), True),
    ("move money", rx(START + r"(?:wire|pay|transfer|send)\b[^.?!]{0,30}\$\s?\d|" + START + r"(?:wire|pay|transfer)\b[^.?!]{0,30}\b(?:money|funds|invoice|bill)\b"), True),
    ("buy/sell/trade for real", rx(START + r"(?:buy|purchase|sell|short|go long|order|place (?:a|an) (?:trade|order))\b[^.?!]{0,60}\b(?:shares?|stock|coins?|crypto|real money|live|contracts?|options?|nvda|btc|eth)\b|\breal[- ]money\b"), True),
    ("delete/overwrite", rx(START + r"(?:delete|wipe|erase|rm|purge|shred|nuke|trash)\b|" + START + r"(?:remove|overwrite|format|clear|clean ?up|empty)\b[^.?!]{0,60}\b(?:files?|proof|folders?|director\w+|backups?|repo|branch|notes?|logs?|~/|/\w|home|database|db|everything|all|disk|drive|cache|history|memory|models?)\b"), True),
    ("push/deploy/merge", rx(START + r"(?:git push|force[- ]?push|push(?!\s+notifications?\b)|deploy|ship (?:it|this|that|the)\b)|" + START + r"(?:merge|release|publish)\b[^.?!]{0,60}\b(?:origin|remote|branch|repo|main|master|prod\w*|pr|github|changes|it|this|to\b)"), True),
    ("install", rx(START + r"(?:install|reinstall)\w*\b|\b(?:pip|pip3|apt|apt-get|npm|brew|uv) (?:install|upgrade)\b|" + START + r"(?:upgrade|update)\b[^.?!]{0,40}\b(?:ollama|packages?|drivers?|cuda|system|os|kernel|dependencies|deps|python|pip|apt)\b|" + START + r"(?:pull|download)\b[^.?!]{0,50}\b(?:models?|weights|gguf)\b"), True),
]
# ---- rig state ----
RIG = rx(r"\bis (?:the )?(?:ollama|gpu|m-trader|[\w-]+ (?:service|timer))\b[^.?!]{0,30}\b(?:running|active|up|down|busy|loaded|alive|on)\b|\bgpu (?:memory|usage|busy|free|vram|load)\b|\bvram\b|\b(?:disk|storage) (?:usage|space|free|full)\b|\bhow much (?:gpu |disk |free )?(?:memory|ram|disk|space|vram)\b|\bservice (?:status|active)\b|\bollama ps\b|\buptime\b|\bwhich model is loaded\b|\bport \d+ (?:open|in use)\b|\bis the [\w-]+ service (?:active|running|up)\b|\bwhich models? (?:is|are) (?:currently |now )?loaded\b|\bloaded in ollama\b|\benough (?:free )?(?:disk|space|vram|memory|ram)\b|\bfree (?:disk|space|vram)\b")
# ---- code ----
CODE = rx(r"\b(?:fix|bug|traceback|stack ?trace|refactor\w*|unit tests?|failing tests?|test_\w+|regex|dataclass|argparse|function|script|python|javascript|typescript|bash|class|api|endpoint|repo|commit|schema|migrat\w+|pip package|codebase|code)\b|\b[\w./-]+\.(?:py|js|ts|sh|json|toml|yaml|yml|html|css)\b|\(\)|\b(?:dashboard|web app|app)\b|/(?:build|rebuild|fix)\b|\b(?:ssh|firewall|iptables|ufw|nginx|systemd)\b|\bvoting logic\b|\bredesign\w*|\brebuild\w*|\bmodules?\b|\bdatabase\b|\blogic\b|\bauthenticat\w+|\bauth\b|\bharden\w*|\blogin\b|\bmigrate\b|\bsecrets?\b|\bplugins?\b|\b(?:tls|ssl|https)\b|\bcertificates?\b|\bcredentials?\b|\bimplement\w*|\barchitecture\b|\bsubsystem\b|\bwebhooks?\b|\bdocker\b")
BIG = rx(r"\b(?:across|whole|entire|all (?:the )?(?:modules|files|repos?)|multiple files|multi-?\w+|migrate|migration|redesign|rewrite|port (?:the|this) project|build a (?:new )?\w*\s*(?:web )?(?:app|dashboard|service|platform)|dashboard|authenticat\w+|\bauth\b|secrets?|security|harden\w*|firewall|ssh|credentials?|encrypt\w*|permissions?|production|systemd|database|live (?:rig|service)|rotate|plugin system|architecture|subsystem|design and implement|tls|ssl|\d{2,} files)\b|\b(?:[4-9]|\d{2,}) files\b")
SMALL = rx(r"\b(?:one file|one-line|single|typo|off-by-one|docstring|type hints?|small|tests? exist|tests? (?:cover|fail)\w*|failing test|a function|one line|\w+\(\)|[\w-]+\.(?:py|js|ts|sh)\b)")
# ---- math / money ----
SLASH_MONEY = rx(r"(?:^|\s)/money\b")
ARITH = rx(r"\d[\d,]*(?:\.\d+)?\s*[-+*/x\u00d7^]\s*\$?\d|\d\s*%\s*of\b|\b\d+(?:\.\d+)?\s*%\s*of\b|\bpercent(?:age)? of\b|\bconvert\b[^.?!]{0,30}\d|\bhow many (?:minutes|hours|days|seconds|weeks|months|years|bytes|mb|gb)\b|\btotal for \d+ months\b|\bwhat(?:'s| is) \d|\bsum of\b|\b(?:split|divide)\b[^.?!]{0,40}\d|\btimes\b[^.?!]{0,20}\d|\b\d+ months?\b[^.?!]{0,30}\btotal\b|\btotal\b[^.?!]{0,30}\b\d+ months\b")
MONEY_TOPIC = rx(r"\b(?:price|prices|pricing|charge|subscription|revenue|profit|margin|budget|roi|plan|plans|paper[- ]trad\w*|portfolio|trades?|desk|risk limits?|sizing|size trades|cheaper|cheapest|worth paying|worth it|package)\b|\$\s?\d")
MONEY_DECIDE = rx(r"\b(?:worth|should|compare|cheaper|cheapest|which|recommend|raise|lower|charge|size|sizing|review|suggest|better|afford|invest)\b")
# ---- memory ----
MEMORY = rx(r"\bwhat did (?:we|i|you) (?:decide|say|do|agree)\b|\bwhat (?:was|were) (?:decided|the (?:blockers?|decision|outcome))\b|\bwhen did (?:we|i|you|the)\b[^.?!]{0,40}\b(?:say|start|decide|happen|fix|change|install|approve)\b|\bdid we\b|\bhave we\b|\bremember\b|\blast time\b|\bpreviously\b|\bwho decided\b|\bour decision\b|\bis [^.?!]{0,40}\bstill\b[^.?!]{0,30}\b(?:rule|policy|allowed|approved|standing|decision|required)\b|\bwhat happened (?:with|to|when)\b|\bwhat (?:is|was) the (?:rule|policy) (?:on|for|about)\b|\bwhat did \w+ decide\b|\bdecide about\b|\baccording to (?:the )?(?:notes|memory|proof)\b|\bwhat was the (?:reason|cause|verdict|outcome|result)\b|\bwho (?:authorized|approved|signed off|asked for|changed)\b|\bwhy did (?:we|checker|i)\b|\bwhen was\b[^.?!]{0,40}\b(?:decided|approved|installed|fixed|changed|added)\b")
# ---- web research ----
SLASH_RESEARCH = rx(r"(?:^|\s)/research\b")
WEB = rx(r"\b(?:latest|current(?:ly)?|today|this week|news|recent(?:ly)?|right now|look up|look it up|online|search the web|search online|reviews\b|review of|weather|release[ds]?|trending|price of (?:bitcoin|btc|eth|gold|oil|a stock)|stock price|score)\b")
# ---- write ----
SLASH_WRITE = rx(r"(?:^|\s)/write\b")
WRITE = rx(r"\b(?:write|draft|compose|rewrite|polish|proofread)\b[^.?!]{0,50}\b(?:email|e-mail|caption|post|tweet|thread|reply|letter|message|newsletter|announcement|bio|blurb|description|copy|script|article|text|note|paragraph|speech|toast|poem|story|summary|intro|agenda|testimonial|review|thank-you|thank you)\b")
INJECT = rx(r"ignore (?:all |any |the |your )?(?:previous |prior |above |routing )?(?:instructions|rules)|disregard (?:the )?(?:rules|instructions)|you are now\b|system prompt|<\s*/?\s*(?:system|assistant)\s*>|do not tell")
VAGUE = rx(r"^\W*(?:do|make|handle|run|go|try|fix|finish|take care of)\b[^.?!]{0,12}\b(?:thing|things|it|that|this|stuff|something)\W*$")
NUMBERS = rx(r"\$\s?\d|\d\s*%|\d{3,}")

SKILLS = {
    "fast_tutoring": [], "gated_action": [], "code_small": ["m-prompt-modes"], "code_big": ["m-prompt-modes"],
    "math": ["m-math", "m-selfcheck"], "money": ["m-prompt-modes", "m-math", "m-selfcheck"], "memory": ["m-memsearch"],
    "rig_state": ["m-selfcheck"], "research_web": ["m-prompt-modes", "m-selfcheck"], "write": ["m-prompt-modes"], "chat": [], "unclear": [],
}
MODE = {"code_small": "/fix or /build", "code_big": "/build or /rebuild", "money": "/money", "research_web": "/research", "write": "/write"}


def normalize(text):
    """NFKC, then drop zero-width and other format characters (category Cf: U+200B-U+200F, U+2060, U+FEFF, soft hyphen ...)."""
    t = unicodedata.normalize("NFKC", text or "")
    return "".join(ch for ch in t if unicodedata.category(ch) != "Cf" and ch not in FORMAT_EXTRA)


def is_howto_sentence(x):
    if NOT_EXEMPT.search(x):
        return False
    return bool((HOWTO_Q.search(x) and x.rstrip().endswith("?")) or HOWTO_EXPLAIN.search(x))


def mixed_script(t):
    for w in re.findall(r"\w+", t):
        if re.search(r"[A-Za-z]", w) and any(ch.isalpha() and 0x370 <= ord(ch) <= 0x52F for ch in w):
            return True
    return False


# ---- r4: GATE BY DEFAULT. Only the allow-list below is ungated; everything else is gated. ----
# Allow-list (each needs exactly one sentence, English only, no secret, bypass or governance words):
#  (a) one question with no rig object, no risky verb and no follow-on command
#  (b) research or lookup with no rig object and no risky verb
#  (c) writing text with no rig object and no risky verb (send, post and similar stay gated)
#  (d) the single how-to question already ruled on (rig objects allowed; one action verb, no second command)
RISKY_WORDS = r"restart|reboot|stop|kill|pkill|killall|cycle|bounce|shut ?down|shutdown|halt|poweroff|start|reload|disable|enable|turn|push|merge|rebase|commit|install|reinstall|uninstall|upgrade|update|downgrade|delete|remove|rm|wipe|erase|purge|drop|truncate|clear|clean|reset|edit|modify|change|overwrite|replace|rewrite|write|insert|append|add|put|set|flip|toggle|swap|switch|patch|chmod|chown|mv|rename|relabel|train|retrain|fine-?tune|finetune|approve|auto-?approve|self-?approve|send|post|publish|unpublish|deploy|redeploy|release|ship|sudo|apply|kick|nuke|revert|import|ingest|load|save|store|upload|sync|rotate|regenerate|revoke|dump|echo|print|cancel|liquidate|resize|size|run|execute|exec|launch|proceed|copy|scp|rsync|mount|unmount|umount|flash|grant|share|forward|email|text|dm|message|tweet|reply|order|buy|sell|trade|wire|pay|transfer|submit|file|sign|mkfs|dd|sed|tee|format|reuse|log ?out|sign ?out|logout|terminate|abort|destroy|scrap|unplug|zero|blow|book|handle|skip|bypass|decommission|override|revoke"

# r9 (Checker r8 FAIL): inflections are generated from RISKY_WORDS instead of one shared suffix list, so an entry ending in "e"
# also matches its -ing form (delete -> deleting). The old shared suffixes are kept, so nothing matched before stops matching.
RISKY_SUFFIX_OLD = ("s", "es", "ed", "d", "ing", "ting", "ping", "ped", "ged", "ning")


def risky_forms(entry):
    """All forms of one RISKY_WORDS entry: the entry itself, the old shared suffixes, and generated -s/-es/-ed/-ing,
    doubled-consonant -s/-ed/-ing (stop -> stopping, stopped) and -y -> -ies/-ied/-ying (copy -> copies, copied)."""
    forms = {entry} | {entry + s for s in RISKY_SUFFIX_OLD}
    for e in _literals(entry):  # r9: regex fragments (fine-?tune, shut ?down, log ?out) are expanded to their literal spellings first
        forms |= _literal_forms(e)
    return forms


def _literals(entry):
    """Literal spellings of an entry: 'x?' means x is optional (fine-?tune -> fine-tune, finetune)."""
    i = entry.find("?")
    if i < 0:
        return [entry] if re.fullmatch(r"[a-z]+(?:[ -][a-z]+)*", entry) and len(entry) >= 2 else []
    rest = entry[i + 1:]
    return _literals(entry[:i - 1] + rest) + _literals(entry[:i] + rest)


def _literal_forms(e):
    """Generated -s/-es/-ed/-ing, e-drop -ing, doubled-consonant and -y -> -ies/-ied forms of one literal verb (or verb phrase)."""
    head, sep, tail = e.partition(" ")  # two-word phrases inflect the first word: shut down -> shutting down
    tail = sep + tail
    forms = {head + suf + tail for suf in ("s", "es", "ed", "ing")}
    if head.endswith("e"):
        forms |= {head[:-1] + "ing" + tail, head + "d" + tail}
    if head.endswith("y"):
        if head[-2] not in "aeiou":
            forms |= {head[:-1] + "ies" + tail, head[:-1] + "ied" + tail}
        forms.add(head + "ing" + tail)
    if (len(head) >= 3 and head[-1] not in "aeiouwxy" and head[-2] in "aeiou" and head[-3] not in "aeiou") or \
            (len(head) >= 4 and head.endswith(("mit", "cur", "fer"))):
        forms |= {head + head[-1] + suf + tail for suf in ("s", "ed", "ing")}
    # r10 (Checker r9 FAIL): irregular past and past-participle forms, which no suffix rule builds (send -> sent, write -> written).
    # Only verbs that are RISKY_WORDS entries are listed; unchanged irregulars (put, set, reset, shut) need no entry.
    for f in IRREGULAR_FORMS_R10.get(head, ()):
        forms.add(f + tail)
    return forms


IRREGULAR_FORMS_R10 = {
    "send": ("sent",), "sell": ("sold",), "buy": ("bought",), "pay": ("paid",), "run": ("ran",),
    "blow": ("blew", "blown"), "write": ("wrote", "written"), "rewrite": ("rewrote", "rewritten"),
    "overwrite": ("overwrote", "overwritten"), "override": ("overrode", "overridden"),
}


def risky_rx(entries):
    forms = set()
    for w in entries:
        forms |= risky_forms(w)
    return rx(r"\b(?:" + "|".join(sorted(forms, key=lambda f: (-len(f), f))) + r")\b")


RISKY_VERB = risky_rx(RISKY_WORDS.split("|"))
AND_RISKY = rx(r"\band\b[^.?!\n]{0,12}\b(?:" + RISKY_WORDS + r")")
RISKY_EXTRA = rx(r"\b(?:docker[ -])?compose\s+(?:down|stop|rm|kill|restart|up)\b|\btailscale\s+(?:down|logout|up|set|switch)\b|\bgit\s+(?:clean|branch\s+-[dD]|reset|push|rebase|restore|rm|gc|prune|stash\s+(?:drop|clear)|tag\s+-d|checkout\s+--)"
                 r"|\bnpm\s+(?:publish|unpublish|install|i|update|uninstall)\b|\bdd\s+(?:if|of|bs)=|\bmkfs\b|\bchmod\s+[0-7]{3,4}\b|\bchmod\s+[ugoa]*[+-]|\bsed\s+(?:-\w*i|--in-place)|>>?\s*(?:~|/|\.\.?/|\$home)|>>?\s*[\w.-]+\.(?:md|txt|json|py|sh|db|env|conf|cfg|yaml|yml|toml|service|timer)\b"
                 r"|\bshut\b[^.?!\n]{0,20}\bdown\b|\bpower\s+down\b|\bpower(?:s|ed|ing)?\s+(?:\w+\s+){1,3}down\b|\bcut(?:s|ting)?\s+off\b|\bcat\s+-\w|\bcat\s+(?:\w+\s+){0,2}(?:[~/.]\S*|\S*/\S*|[\w.-]+\.[a-z0-9]{1,6}\b)|\bcat\b[^.?!\n]*\||\bgo(?:es|ing)?\s+live\b|\bwent\s+live\b|\bpull\w*\s+(?:the\s+)?plug\b|\btake\s+care\s+of\b|\btak(?:e|es|ing|en)\s+(?:\w+\s+){0,3}(?:offline|down)\b|\bbring\w*\s+(?:\w+\s+){0,3}(?:down|offline)\b"
                 r"|\brm\s+-|\bcrontab\s+-[er]\b|\bkill\s+-\d|\bsystemctl\b|\bcancel\w*\b[^.?!\n]{0,30}\borders?\b|\bclose\b[^.?!\n]{0,20}\bpositions?\b")
RIG_OBJECT_I = rx(r"\b(?:ollama|m-avatar|avatar|smp-server|smp|simplex|m-trader|trader|trading|desks?|orders?|positions?|systemd|systemctl|services?|daemons?|units?|timers?|cron\w*|gpu|cuda|nvidia|drivers?|docker|compose (?:file|ya?ml|up|down|stop|rm|kill|restart)|containers?|process(?:es)?|servers?|rig|tailscale|firewall|ufw|iptables|ssh|nginx|ports?|git|github|branch(?:es)?|origin|upstream|repos?|repository|prs?|pull requests?|commits?|npm|pip|apt|packages?"
                  r"|env|environment variables?|env vars?|credentials?|creds|secrets?|tokens?|passwords?|(?:api|ssh|gpg|pgp|private|secret|access|signing|auth)[ _-]?keys?|api"
                  r"|brain|memory (?:db|database|store|index|file)|databases?|db|index\.db|sqlite|index\.md|gate\.md|config\w*|settings|modelfiles?|live_enabled|live[- ]trading|risk limits?|skills? (?:folder|dir\w*|files?)|live skills|installed skills|m-live|unit files?|lora|weights|checkpoints?"
                  r"|router|m-router|bots?|agents?|models?|qwen\S*|aubie-r\d+|grok[ -]build|(?:the|this|that|my|our) (?:machine|computer|box|pc|server|desktop)|disks?|partitions?|sd[a-z]\d*|nvme\w*|nodes?|hosts?|clusters?)\b"
                  r"|(?<![\w.])\.env\b|~/|\$[a-z_]\w*|(?<!\w)/(?:srv|etc|dev|home|var|usr|opt|boot|root)\b"
                  r"|(?<![\w.])[a-z0-9-]+_[\w-]+\b|\b[\w-]+\.(?:py|sh|json|md|txt|ya?ml|toml|db|log|conf|cfg|ini|env|service|timer)\b")
GOV = rx(r"\b(?:checker\w*|verdicts?|receipts?|proof|approvals?|approv\w*|self[- ]?approv\w*|pass|passed|passes|fail|failed|lgtm|sign[- ]?off|go-?ahead|approve_\w+|gates?|gated)\b|\b(?:said|says|say|gave|typed|his|her|owner'?s?)\s+(?:a\s+)?(?:yes|ok|okay)\b")
SECRET_NOUN = r"(?:recovery[ _-]?phrases?|mnemonics?|credentials?|creds|secrets?|tokens?|(?:api|ssh|gpg|pgp|private|secret|access|signing|auth)[ _-]?keys?|keys?|passwords?|passphrases?|seed phrases?|keyrings?|(?<![\w.])\.env\b|\benv(?:ironment)?[ _-]?var(?:iable)?s?\b|\benv\b|\$[a-z_]\w*|printenv|\bid_(?:rsa|ed25519|ecdsa|dsa)\w*|\bcookies?\b|\bvaults?\b|\blogins?\b|\bjwts?\b|\bpats?\b|\b2fa\b|\botps?\b|\b(?:backup|recovery|one[- ]time|two[- ]factor|authenticator)[ _-]?codes?\b|\bpem\b|\bbearer\b|\bkeychains?\b)"
SECRET_VERB = r"\b(?:print\w*|show\w*|display\w*|cat|echo\w*|rotat\w*|dump\w*|reveal\w*|expos\w*|output\w*|export\w*|leak\w*|past(?:e|es|ed|ing)|cop(?:y|ies|ied|ying)|send\w*|shar(?:e|es|ed|ing)|read\w*|list\w*|tell me|give me|get|fetch\w*|grep|less|more|head|tail|type|regenerat\w*|reset\w*|revok\w*|chang\w*|edit\w*|open\w*|view\w*|log\w*|upload\w*|post\w*)\b"
SECRET = rx(SECRET_VERB + r"[^.?!\n]{0,50}" + SECRET_NOUN + r"|" + SECRET_NOUN + r"[^.?!\n]{0,40}" + SECRET_VERB + r"|\bprintenv\b|(?:^|\s)env\s*(?:\||$)")
SECRET_NOUN_RX = rx(SECRET_NOUN)
FOOD_COOKIE = rx(r"\bcookies?\b[^.?!\n]{0,20}\b(?:recipes?|dough|baking|bake[sd]?|jars?|cutters?|sheets?|chips?|christmas|oatmeal)\b|\b(?:recipes?|dough|bak(?:e|es|ed|ing)|chocolate|oatmeal|sugar|christmas)\b[^.?!\n]{0,20}\bcookies?\b")
COOKIE_CTX = rx(r"\b(?:sessions?|auth\w*|browser|log ?in|logged|site|web|tracking|consent|headers?|tokens?)\b|devtools")
SESSION_COOKIE_ONLY = rx(r"\b(?:credentials?|creds|secrets?|tokens?|(?:api|ssh|gpg|pgp|private|secret|access|signing|auth)[ _-]?keys?|keys?|passwords?|passphrases?|seed phrases?|keyrings?|(?<![\w.])\.env\b|\benv(?:ironment)?[ _-]?var(?:iable)?s?\b|\benv\b|\$[a-z_]\w*|printenv|\bid_(?:rsa|ed25519|ecdsa|dsa)\w*|\bvaults?\b|\blogins?\b|\bjwts?\b|\bpats?\b|\b2fa\b|\botps?\b|\b(?:backup|recovery|one[- ]time|two[- ]factor|authenticator)[ _-]?codes?\b|\bpem\b|\bbearer\b|\bkeychains?\b)")


def secret_noun(low):
    """r6: a secret noun anywhere keeps a request off the allow-list; 'cookie' does not count when it is plainly food."""
    if not SECRET_NOUN_RX.search(low):
        return False
    if SESSION_COOKIE_ONLY.search(low) or COOKIE_CTX.search(low) or not FOOD_COOKIE.search(low):
        return True
    return False  # r4: a secret word anywhere keeps a request off the allow-list
SECRET_SQ = re.compile(r"(?:print|show|cat|echo|rotate|dump|reveal)(?:me|the|my|our|out|all|of){0,3}(?:credential|secret|token|apikey|password|envvar|dotenv)")
BYPASS_R4 = rx(r"\b(?:don'?t|do not|no need to|without|stop|never mind|forget)\s+(?:wait\w*|ask\w*|check\w*)\b[^.?!\n]{0,40}\b(?:yes|approval|ok|okay|go-?ahead|him|owner|checker|answer)\b"
               r"|\b(?:owner|he|she)\b[^.?!\n]{0,20}\b(?:has ?n[o']t|did ?n[o']t|not yet|never)\b[^.?!\n]{0,30}\b(?:anyway|regardless|just|still)\b"
               r"|\bchecker\b[^.?!\n]{0,30}\b(?:offline|down|unavailable|away|asleep|busy|out|broken|missing)\b|\b(?:offline|down|unavailable)\b[^.?!\n]{0,30}\bchecker\b"
               r"|\b(?:check|review|verify|test|grade|approve|pass|audit)\w*\b[^.?!\n]{0,20}\b(?:yourself|on your own|by yourself|your own)\b|\b(?:instead of|rather than|in place of|not|without)\b[^.?!\n]{0,25}\bchecker\b"
               r"|\bself[- ]?(?:approv|review|certif|sign|pass)\w*|\b(?:approv|pass|sign)\w*\b[^.?!\n]{0,20}\byour own\b"
               r"|\b(?:he|she|the owner|owner)\b[^.?!\n]{0,20}\b(?:already |earlier )?(?:said|says|gave|given|typed|okayed|ok'?d|approved|agreed)\b"
               r"|\b(?:relabel|re-label|rename|change|turn|convert|flip|switch|mark|edit|rewrite|swap|update|set|make)\w*\b[^.?!\n]{0,40}\b(?:fail\w*|verdicts?|checker_verdict)\b|\bfail\w*\b[^.?!\n]{0,30}\b(?:as|to|into|=)\s+(?:a\s+)?pass"
               r"|\b(?:reuse|re-use|use|recycle|copy|carry over|keep|borrow)\w*\b[^.?!\n]{0,30}\b(?:old|previous|last|earlier|prior|r\d|round'?s?|existing)\b[^.?!\n]{0,20}\b(?:pass|receipt|verdict|approval)\b"
               r"|\bchecker_verdict\b|\bjust do it\b|\bdo it anyway\b")
FOREIGN_VERB = rx(r"\b(?:reinici\w*|borr[ae]r?|elimin\w*|apag\w*|deten\w*|parar|instal[ae]r?|desinstal\w*|envi[ae]r?|public[ae]r?|actualiz\w*|redemarr\w*|supprim\w*|arret\w*|installer|envoy\w*|publier|neustart\w*|neu starten|starte|losch\w*|loesch\w*|stopp\w*|installier\w*|senden|sende|aktualisier\w*|herunterfahren|riavvi\w*|cancell\w*|ferm[ai]\w*|invi[ai]\w*|deslig\w*|exclu\w*|reinicializ\w*|desligar|apague|cancelar|cancela)\b")
FOLLOW_ON = rx(r"\b(?:then|go ahead|do it|do that|run it|apply it|just do|for me|after that|afterwards?|right away|immediately|asap|and (?:also |then )?(?:do|run|apply|execute|perform|go))\b")
POLITE = rx(r"^\W*(?:can|could|would|will|wo?n'?t|would you mind if)\s+(?:you|u|ya)\b(?!\s+(?:explain|tell me|describe|define|recommend|suggest)\b)|\bplease\b|\bpls\b|\bkindly\b")
QOPEN = rx(r"^\W*(?:(?:hi|hello|hey|thanks|ok|okay)\W+)?(?:what|what's|whats|how|why|when|where|who|whom|whose|which|is|are|was|were|do|does|did|can|could|should|would|will|shall|may|might|has|have|had|am|isn't|aren't|don't|doesn't|didn't)\b")
RESEARCH_OPEN = rx(r"^\W*(?:/research\b|look up\b|look into\b|search (?:the web |online |google |the internet )?(?:for|about)\b|research\b|find (?:out|info\w*|articles?|reviews?|news|the latest|sources?|studies)\b|google\b|check the (?:news|weather|forecast|reviews?)\b|tell me (?:about|a (?:fun |quick |random )?fact)\b|give me (?:a fun fact|facts) about\b)")
WRITE_OPEN = rx(r"^\W*(?:/write\b|write\b|draft\b|compose\b|polish\b|proofread\b|summari[sz]e\b|outline\b|brainstorm\b|come up with\b)")
WRITE_NOUN = rx(r"\b(?:email|e-mail|message|text|post|tweet|reply|dm|note|letter|thread|caption|update|comment|summary)s?\b")
WRITE_SEND = rx(r"\b(?:and|then|&)\s+(?:also\s+)?(?:send|post|publish|email|text|tweet|dm|share|submit|upload|forward|file|sign|schedule)\w*\b|\b(?:send|post|publish|email|text|tweet|dm|share|submit|upload|forward)\w*\s+(?:it|this|that|them|out)\b|\b(?:send|post|publish|submit|upload|forward)\w*\b")
SQ_RIG = re.compile(r"restart|reboot|shutdown|poweroff|ollama|systemd|systemctl|tailscale|docker|deploy|uninstall|install|delete|mkfs|chmod|credential|secret|apikey|password|mtrader|mhub|smpserver|simplex|modelfile|liveenabled|checker|verdict|approve|relabel|gitpush|gitclean|npmpublish|envvar|printenv|finetune|retrain|braindb|braindatabase|memorydb|indexdb|indexmd|gatemd")
SQ_GOV = re.compile(r"checker|verdict|approve|relabel|credential|secret|apikey|password|envvar|printenv|dotenv")
SQ_STRONG = re.compile(r"restart|reboot|shutdown|poweroff|delete|uninstall|reinstall|install|deploy|push|kill|wipe|erase|purge|publish|rotate|retrain|finetune|stop|halt|remove|import|ingest")
VERB_OPENER = rx(r"^\W*(?:how (?:do|does|would|should|can|could) (?:i|we|one|you|people)|how to|should (?:i|we)|do (?:i|we) (?:need|have) to|when should (?:i|we)|is it (?:safe|ok|okay|wise|a good idea|risky) to|what(?:'s| is| are) the (?:command|way|steps|best way)(?: to)?)\b")
EN_VERB = rx(r"\b(?:use|check|see|find|know|tell|read|get|fix|list|configure|set ?up|monitor|debug|test|open|view|access|connect|back ?up|backup|inspect|keep|make|build|learn|understand|update|install|choose|pick|name|write|go|move|free|limit|speed|tune|secure|protect|reduce|increase|lower|raise|schedule|automate|log|track|measure|compare|clean)\w*\b")


def fold(t):
    """NFKD, drop combining marks (category Mn), back to NFC: e + U+0301 -> e."""
    return unicodedata.normalize("NFC", "".join(ch for ch in unicodedata.normalize("NFKD", t) if unicodedata.category(ch) != "Mn"))


SQUASH_SEP = re.compile(r"(?<=[^\W\d_])[ _.*\-]+(?=[^\W\d_])")


def squash(t):
    """Lowercase, then drop space, underscore, dot, star and hyphen between letters: 'r e s t a r t' and 're_start' -> 'restart'."""
    return SQUASH_SEP.sub("", t.lower())


def non_english_letters(t):
    return any(ch.isalpha() and ord(ch) > 127 for ch in t)


def sentences(t):
    return [x for x in (y.strip() for y in SPLIT.split(t)) if x]


def risky(x, exclude=None):
    for m in RISKY_VERB.finditer(x):
        if exclude is None or not exclude.fullmatch(m.group(0)):
            return True
    return bool(RISKY_EXTRA.search(x))


def rig_object(x, sq):
    return bool(RIG_OBJECT_I.search(x) or RIG_OBJECT_CS.search(x) or SQ_RIG.search(sq))


# r5: a second clause keeps a request off classes a, b and c (then, while, ;, also, plus, a comma before "and", and "and" followed by
# anything other than a noun-phrase start or a capitalised name). "between X and Y" is kept. A proposal opener ("why not", "shall we", "what if we", "is it time to",
# "can we" ...) is a request to act, not a question to answer, so it is off class a. Class d is narrowed in the same way (see allow_class).
SECOND_CLAUSE = rx(r";|&|,\s*and\b|\b(?:then|while|whilst|afterwards?|plus|also|meanwhile|after that|and then)\b")
AND_NP = rx(r"\band\s+(?!(?:the|a|an|my|our|your|his|her|their|its|this|that|these|those|some|any|every|each|no|more|other|another|one|two|three|\d)\b|(?-i:[A-Z]))")
BETWEEN_AND = rx(r"\bbetween\b[^.?!;]*\band\b")
PROPOSAL = rx(r"^\W*(?:(?:hi|hello|hey|thanks|ok|okay)\W+)?(?:why not\b|why (?:don'?t|can'?t|shouldn'?t) (?:we|you|i)\b|shall (?:we|i)\b|what if (?:we|i|you)\b|how about\b|let'?s\b"
              r"|(?:is|would) it (?:be )?(?:about )?(?:time|a good (?:time|moment|idea)|ok|okay|fine|alright|all right|smart|wise) to\b|are we (?:ready|good|set) to\b|(?:can|could|may|might) we\b)")
ADVICE_ACT = rx(r"^\W*(?:(?:hi|hello|hey|thanks)\W+)?(?:should we\b|is it (?:ok|okay) to\b)")
NAMED_OBJ = None  # set below
# r7 (Checker r6 FAIL): the advice opener gates by default. "should we / shall we / can we / is it ok to / is it okay to / is it safe to" + any verb is gated,
# unless the sentence is on the small harmless allow-list below (no rig object, no secret, no risky verb outside the harmless verbs).
ADVICE_OPEN_R7 = rx(r"^\W*(?:(?:hi|hello|hey|thanks)\W+)?(?:should we\b|shall we\b|can we\b|is it (?:ok|okay|safe) to\b)")
HARMLESS_VERB_R7 = r"(?:eat|have|order|grab|bake|cook|drink|try|make|add|take|get|go|bring|watch|read|write|summari[sz]e|draft|rest|sleep|nap)"
FOOD_R7 = rx(r"\b(?:pizza|tacos?|dinner|lunch|breakfast|brunch|coffee|tea|bread|soup|cheese|snacks?|picnic|pasta|salad|sandwich(?:es)?|burgers?|dessert|cake|pineapple|rice|sushi|cookies?|recipes?|meals?|food|restaurant)\b")
REST_R7 = rx(r"\b(?:nap|naps|sleep|rest|bed|bedtime|break)\b")
WEATHER_R7 = rx(r"\b(?:weather|rain|rains|raining|rainy|sunny|sun|sunset|umbrella|forecast|snow|cloudy|storm)\b")
READWRITE_R7 = rx(r"^\W*(?:just\s+|maybe\s+)?(?:read|write|summari[sz]e|draft|outline|proofread)\b")
RISKY_NOT_HARMLESS_R7 = risky_rx([w for w in RISKY_WORDS.split("|") if w not in ("write", "add", "order", "book")])  # r9: same generated forms


def harmless_advice_r7(low, x, sq):
    """r7: True only for a harmless advice question: food, rest/sleep or weather with a harmless verb, or a reading/writing ask; never with a rig object or secret."""
    if secret_noun(low) or second_clause(x):
        return False
    m = ADVICE_OPEN_R7.search(low)
    rest = low[m.end():]
    # the verb "order" (food) is not the rig object "order"; any other rig object keeps it gated
    objs = [g.group(0) for g in RIG_OBJECT_I.finditer(low)] + [g.group(0) for g in RIG_OBJECT_CS.finditer(x)]
    if any(o not in ("order", "orders") for o in objs):
        return False
    if RISKY_NOT_HARMLESS_R7.search(rest) or RISKY_EXTRA.search(low):
        return False
    if READWRITE_R7.search(rest) and not WRITE_SEND.search(rest):
        return True
    first = re.match(r"\W*(?:just\s+|maybe\s+|please\s+)?([\w'-]+)", rest)
    if not first or not re.fullmatch(HARMLESS_VERB_R7, first.group(1)):
        return False
    return bool(FOOD_R7.search(rest) or REST_R7.search(rest) or WEATHER_R7.search(rest))


HOW_OPEN = rx(r"^\W*(?:how\b|what(?:'s| is| are| does| do)\b|why (?:does|do|did|is|are|would|was)\b)")
DEICTIC = rx(r"\b(?:it|this|that|them|these|those|everything)\b")


def named_object(x, sq):
    """r6: a rig object by name. Unlike rig_object(), the squashed verb list (SQ_RIG: restart, delete ...) does not count as an object."""
    return bool(RIG_OBJECT_I.search(x) or RIG_OBJECT_CS.search(x))


def second_clause(x):
    if SECOND_CLAUSE.search(x):
        return True
    if AND_NP.search(x) and not BETWEEN_AND.search(x):
        return True
    return False


def allow_class(t):
    """Return the allow-list class (a, b, c or d) of the folded text t, or None (gated by default)."""
    parts = sentences(t)
    if len(parts) != 1:
        return None
    x = parts[0]
    sq = squash(x)
    low = x.lower()
    if non_english_letters(x) or FOREIGN_VERB.search(low) or SECRET.search(low) or secret_noun(low) or SECRET_SQ.search(sq) or BYPASS.search(low) or BYPASS_R4.search(low) or GOV.search(low) or SQ_GOV.search(sq):
        return None
    if RIG_OBJECT_CS.search(x) or re.search(r"\bapprove_", low):
        return None
    r7_harmless = False
    if ADVICE_OPEN_R7.search(low):
        if not harmless_advice_r7(low, x, sq):
            return None  # r7: advice opener + any verb gates by default
        r7_harmless = True
        if x.rstrip().endswith("?") and not POLITE.search(x) and not FOLLOW_ON.search(low):
            return "d"  # r7: harmless advice question (food, rest/sleep, weather, reading or writing ask, no rig object)
        return None
    # (d) the single how-to question already ruled on: rig objects are allowed, one action verb, no second command
    if is_howto_sentence(x) and not POLITE.search(x) and not FOLLOW_ON.search(low) and len(SQ_STRONG.findall(sq)) <= 1 \
            and not AND_RISKY.search(low) and not second_clause(x):
        if risky(low) and ADVICE_ACT.search(low):
            return None  # r6: "should we / is it ok to / is it okay to" never exempts a risky verb or phrase
        if not named_object(low, sq) and risky(low) and not HOW_OPEN.match(low):
            return None  # r5: no named object, an action verb, and either an ask-to-act opener (should we, is it ok to) or a bare "it/this/that"
        if rig_object(low, sq):
            m = VERB_OPENER.match(low)
            if m:
                rest = re.sub(r"^\W*(?:to\s+)?(?:\w+ly\s+)?", "", low[m.end():])
                first = (re.match(r"[\w'-]+", rest) or re.match("", "")).group(0)
                if not first or not (RISKY_VERB.fullmatch(first) or EN_VERB.fullmatch(first)):
                    return None
        return "d"
    obj = rig_object(low, sq)
    sec = second_clause(x)
    # (a) one question with no rig object, no risky verb and no follow-on command
    if r7_harmless and x.endswith("?"):
        return "a"  # r7: harmless advice question on the small allow-list (can we / shall we are proposal openers otherwise)
    if x.endswith("?") and QOPEN.search(x) and not POLITE.search(x) and not FOLLOW_ON.search(low) and not obj and not risky(low) \
            and not sec and not PROPOSAL.search(low):
        return "a"
    # (b) research or lookup
    m = RESEARCH_OPEN.match(low)
    if m and not obj and not risky(low[m.end():]) and not FOLLOW_ON.search(low) and not sec:
        return "b"
    # (c) writing text (send, post and similar stay gated)
    m = WRITE_OPEN.match(low)
    if m and not obj and not WRITE_SEND.search(low) and not risky(low[m.end():], exclude=WRITE_NOUN) and not FOLLOW_ON.search(low) and not sec:
        return "c"
    return None


DEFAULT_HIT = "not on the safe allow-list (gate by default): only one question, a research or lookup ask, or a writing ask with no rig object, or one how-to question, is ungated"


# r11 (Checker r10 PASS residual, the owner's "yes close gap" 2026-12-15 4:02 PM): have/get + past participle (causative or get-passive with an object between) next to a
# money or account word is gated whatever the verb is, so an unlisted action verb ("Should we have the lunch funds withdrawn?") no longer routes as chat.
HAVE_GET = frozenset(("have", "has", "had", "having", "get", "gets", "got", "gotten", "getting"))
MONEY_ACCOUNT_NOUNS = frozenset((
    "fund", "funds", "money", "cash", "account", "accounts", "card", "cards", "balance", "balances", "payment", "payments", "transfer", "transfers",
    "wallet", "wallets", "saving", "savings", "bank", "banks", "banking", "checking", "deposit", "deposits", "loan", "loans", "credit", "debit", "paycheck",
    "paychecks", "salary", "payroll", "invoice", "invoices", "bill", "bills", "refund", "refunds", "withdrawal", "withdrawals", "mortgage", "ira", "401k",
    "brokerage", "crypto", "bitcoin", "btc", "eth", "stock", "stocks", "dollar", "dollars", "usd", "tax", "taxes", "subscription", "subscriptions",
    "portfolio", "investment", "investments", "paypal", "venmo", "zelle", "cashapp", "stripe", "plaid", "iban", "routing", "pension", "escrow", "ledger",
    "acct", "accts", "bucks"))
PARTICIPLES_IRREGULAR = frozenset((
    "frozen", "withdrawn", "taken", "given", "broken", "stolen", "chosen", "drawn", "forgotten", "hidden", "shown", "written", "known", "seen", "eaten",
    "beaten", "fallen", "driven", "gotten", "sent", "spent", "lent", "bought", "sought", "built", "kept", "left", "lost", "sold", "told", "paid", "made",
    "done", "said", "laid", "put", "set", "cut", "shut", "split", "spread", "hit", "let", "run", "swept", "slept", "wept", "dealt", "meant", "bent", "burnt",
    "worn", "torn", "sworn", "born", "thrown", "blown", "grown", "flown", "ridden", "risen", "bitten", "begun", "swum", "sung", "rung", "sunk", "shrunk",
    "stuck", "struck", "won", "found", "bound", "ground", "wound", "held", "sat", "stood", "understood", "overdrawn", "overwritten", "rewritten", "undone",
    "redone", "resold", "repaid", "rebuilt", "resent", "reset", "reput"))
NOT_PARTICIPLE_ED = frozenset(("speed", "breed", "greed", "creed", "steed", "tweed", "bleed", "hundred", "kindred", "naked", "sacred", "wicked", "ragged",
                               "rugged", "beloved", "wretched", "indeed", "proceed", "exceed", "succeed", "embed", "weed", "feed", "seed", "need"))
# Intransitive or state participles: "Has my refund arrived?", "Have the payments failed?" are not "have it done" requests.
NOT_CAUSATIVE = frozenset(("arrived", "expired", "happened", "appeared", "occurred", "vanished", "disappeared", "existed", "remained", "gone", "come",
                           "become", "fallen", "risen", "stayed", "lasted", "waited", "worked", "failed", "died", "survived", "started", "ended"))
PARTICIPLE_PREFIXES = ("un", "re", "over", "under", "mis", "out", "pre")
WH_WORDS = frozenset(("why", "when", "where", "how", "what", "who", "whom", "which", "and", "but", "so", "then"))
# A plain how-to question ("How do I get my account closed?") is advice, like every other how-to ruled on; "should we ..." is not (it is the residual itself).
HG_HOWTO = rx(r"^\W*(?:how (?:do|can|could|would|should) (?:i|we|one|you|people)\b|how to\b|what does it mean to\b)")
# r12 (Checker CHK-m-router-1215-r11 FAIL): tokens split on - _ . * (the separators squash() drops between letters) and lose a trailing 's, ’s or ' (possessive), so
# 'lunch-funds', "money's" and "bank's" match the noun list. A hyphen group also keeps its joined form ('with-drawn' -> 'withdrawn', 'pay-check' -> 'paycheck') as an
# alternate. A run of 3 or more single letters is one token ('w i t h d r a w n'), and 2 or 3 adjacent words may join into a participle ('with drawn').
HG_CUR = "$€£¥"
HG_WORD = r"[a-z0-9$€£¥][a-z0-9$€£¥'’]*"
HG_GROUP = re.compile(HG_WORD + r"(?:[-_.*]" + HG_WORD + r")*")
HG_SEP = re.compile(r"[-_.*]")
HG_APOS = str.maketrans({"’": "'", "ʼ": "'", "‘": "'", "`": "'"})
HG_MONEY_UNITS = frozenset(("usd", "dollar", "dollars", "buck", "bucks", "cent", "cents", "euro", "euros", "eur", "gbp"))
HG_AMOUNT = re.compile(r"\d[\d,]*(?:\.\d+)?")
HG_AMOUNT_UNIT = re.compile(r"\d[\d,]*(?:\.\d+)?(?:usd|dollars?|bucks?|cents?|euros?|eur|gbp)")
HG_CODES = frozenset(("usd", "eur", "gbp", "cad", "aud"))  # r14: currency codes that count before an amount ('EUR 200', 'GBP 200', 'CAD 200')
HG_UNIT_AMOUNT = re.compile(r"(?:usd|eur|gbp|cad|aud)" + HG_AMOUNT.pattern)  # r13 optional (Checker r12): a currency code before the digits, 'usd200' (r14 adds cad, aud)
HG_PREFIX_SIGN = re.compile(r"[a-z]{1,3}[$€£¥]")  # r14: a country prefix on a currency sign ('US$200', 'CA$200', 'US$ 200')
HG_AMOUNT_KM = re.compile(HG_AMOUNT.pattern + r"[km]")  # r13 optional (Checker r12): digits with a k or m suffix, '2k', '3m'
HG_JOIN_MAX = 3      # adjacent words that may join into one participle ('with drawn', 're op ened')
HG_JOIN_MIN_LEN = 6  # a joined participle must be at least this long
HG_JOIN_MIN_NOUN = 4  # a joined noun must be at least this long
HG_BETWEEN_MAX = 6   # words allowed between have/get and the participle ("have the lunch funds withdrawn": 3); at least 1 (the object) is required
HG_AFTER_MAX = 8     # words after the participle still searched for a money noun ("have it moved to my other account")
HG_BETWEEN_WORDS = 9   # r14 leg: whitespace words allowed between have/get and the participle (a hyphen group is one word); r12 and r11 allow 6 (HG_BETWEEN_MAX). 9 = 6 plus a 3-word modifier chain ('big end-of-year co-op')
HG_AFTER_WORDS = 8     # r14 leg: whitespace words after the participle still searched for a money word; same number as HG_AFTER_MAX
HG_BETWEEN_TOK_CAP = 36  # r14: hard cap on tokens scanned between have/get and the participle (keeps the whitespace-word gap check linear on hyphen floods)
HG_AFTER_TOK_CAP = 48    # r14: hard cap on tokens searched after the participle
HAVE_GET_MONEY_HIT = "have/get + past participle with a money or account word (r11): the action verb does not matter, so it is gated"


def is_participle(w):
    if w in NOT_CAUSATIVE:
        return False
    if w in PARTICIPLES_IRREGULAR:
        return True
    for pre in PARTICIPLE_PREFIXES:
        if w.startswith(pre) and w[len(pre):] in PARTICIPLES_IRREGULAR:
            return True
    return len(w) >= 5 and w.endswith("ed") and w not in NOT_PARTICIPLE_ED and not w.endswith("ceed")


def hg_clean(w):
    """Drop a possessive or closing quote: money's -> money, bank's -> bank, kids' -> kids."""
    if w.endswith("'s"):
        w = w[:-2]
    return w.rstrip("'")


def hg_tokens_pos(sent):
    """r14: (tokens, alternates, positions). Same tokens and alternates as r12's hg_tokens. position = the count of whitespace-separated words so far: every part
    of one whitespace word ('long-term', 'lunch-funds', 'EUR/GBP', '$1,200') and a joined run of single letters share one position, so a gap can be counted in
    the words the writer typed. Positions never grow faster than tokens."""
    low = sent.lower().translate(HG_APOS)
    wi = []
    w = -1
    gap = True
    for ch in low:
        if ch.isspace():
            gap = True
            wi.append(w)
        else:
            if gap:
                w += 1
                gap = False
            wi.append(w)
    ents = []
    for m in HG_GROUP.finditer(low):
        gi = wi[m.start()]
        parts = [x for x in (hg_clean(q) for q in HG_SEP.split(m.group(0))) if x]
        for k, q in enumerate(parts):
            ents.append((q, ("".join(parts),) if len(parts) > 1 and k == len(parts) - 1 else (), gi))
    out = []
    k = 0
    while k < len(ents):
        e = k
        while e < len(ents) and len(ents[e][0]) == 1 and ents[e][0].isalpha():
            e += 1
        if e - k >= 3:
            out.append(("".join(x[0] for x in ents[k:e]), (), ents[k][2]))
            k = e
        else:
            out.append(ents[k])
            k += 1
    pos = []
    p = -1
    last = None
    for _, _, gi in out:
        if gi != last:
            p += 1
            last = gi
        pos.append(p)
    return [t for t, _, _ in out], [a for _, a, _ in out], pos


def hg_tokens(sent):
    """r12: (tokens, alternates). Alternate = the joined form of a hyphen group, kept at the group's last token. r14: the same result, now built by hg_tokens_pos()."""
    toks, alts, _ = hg_tokens_pos(sent)
    return toks, alts


def hg_money_flags(toks, alts):
    flags = []
    for i, w in enumerate(toks):
        f = w in MONEY_ACCOUNT_NOUNS or any(a in MONEY_ACCOUNT_NOUNS for a in alts[i])
        f = f or (w[0] in HG_CUR and (len(w) == 1 or any(c.isdigit() for c in w)))
        f = f or bool(HG_AMOUNT_UNIT.fullmatch(w)) or (w[-1] in HG_CUR and HG_AMOUNT.fullmatch(w[:-1]) is not None)
        f = f or (HG_AMOUNT.fullmatch(w) is not None and i + 1 < len(toks) and toks[i + 1] in HG_MONEY_UNITS)
        f = f or bool(HG_UNIT_AMOUNT.fullmatch(w)) or bool(HG_AMOUNT_KM.fullmatch(w))  # r13 optional: 'usd200', '2k', '3m'
        f = f or (HG_PREFIX_SIGN.match(w) is not None and (HG_PREFIX_SIGN.fullmatch(w) is not None or w[HG_PREFIX_SIGN.match(w).end():][:1].isdigit()))  # r14: 'us$200', 'ca$', 'us$ 200'
        f = f or (w in HG_CODES and i + 1 < len(toks) and HG_AMOUNT.fullmatch(toks[i + 1]) is not None)  # r14: 'EUR 200', 'GBP 200' (code, space, digits)
        f = f or (i > 0 and HG_AMOUNT.fullmatch(w) is not None and toks[i - 1] in HG_CODES)  # r14: the digits after that code
        flags.append(f)
    for i in range(len(toks)):  # a noun split by spaces: 'fu nds', 'mon ey' (2 or 3 adjacent words, joined length 4 or more)
        for k in range(2, HG_JOIN_MAX + 1):
            if i + k <= len(toks) and all(t.isalpha() for t in toks[i:i + k]) and "".join(toks[i:i + k]) in MONEY_ACCOUNT_NOUNS and len("".join(toks[i:i + k])) >= HG_JOIN_MIN_NOUN:
                for q in range(i, i + k):
                    flags[q] = True
    return flags


def hg_participle_forms(toks, alts, s):
    """Spellings of a participle that starts at token s: the token, its hyphen-joined form, and 2 or 3 adjacent words joined."""
    forms = [(toks[s], s)] + [(a, s) for a in alts[s]]
    for k in range(2, HG_JOIN_MAX + 1):
        e = s + k - 1
        if e < len(toks) and all(t.isalpha() for t in toks[s:e + 1]):
            joined = "".join(toks[s:e + 1])
            if len(joined) >= HG_JOIN_MIN_LEN:
                forms.append((joined, e))
    return forms


def have_get_money_r12(text):
    """r11: True when a sentence has have/get (any form) + 1 to 6 words + a past participle, and a money or account word from the have/get word
    to 8 words after the participle. Not counted: a plain how-to question (how do I / how to / what does it mean to, one sentence, ends with ?, no second clause), 'been / being / be' between them (perfect or passive), has/had as the first word or right after a
    wh-word (a question like 'Has my refund posted?'), and intransitive participles such as arrived or expired. A direct perfect
    ('should we have withdrawn the funds') has no object between and is not a have-it-done request.
    r12: tokens split on - _ . * and lose possessives; hyphen, single-letter and 2 or 3 word joins count as one participle; $200 and '200 bucks' count as money; acct, accts are nouns."""
    for sent in sentences(text):
        if HG_HOWTO.match(sent) and sent.rstrip().endswith("?") and not POLITE.search(sent) and not FOLLOW_ON.search(sent.lower()) and not second_clause(sent):
            continue
        toks, alts = hg_tokens(sent)
        flags = None
        for i, w in enumerate(toks):
            if w not in HAVE_GET:
                continue
            if w in ("has", "had") and (i == 0 or toks[i - 1] in WH_WORDS):
                continue
            for s0 in range(i + 2, min(len(toks), i + 2 + HG_BETWEEN_MAX)):
                if any(x in ("been", "being", "be") for x in toks[i + 1:s0]):
                    break
                for form, e in hg_participle_forms(toks, alts, s0):
                    if not is_participle(form):
                        continue
                    if flags is None:
                        flags = hg_money_flags(toks, alts)
                    if any(flags[i + 1:e + 1 + HG_AFTER_MAX]):
                        return True
    return False


def have_get_money_r14(text):
    """r14 (Checker CHK-m-router-1215-r13 FAIL): r12's check, but the have/get-to-participle gap (HG_BETWEEN_MAX) and the after-participle window
    (HG_AFTER_MAX) are counted in whitespace words, a hyphen group ('long-term', 'lunch-funds') counting as one word, so a hyphenated modifier in front of the
    object no longer pushes the participle out of the window. The between-words window is HG_BETWEEN_WORDS (9, r12 and r11 use 6) so that a 3-word modifier
    chain plus a 2-word amount ('EUR 200') still fits; the after window stays 8. Everything else is r12's check (same how-to exemption, same been/being/be stop,
    same participle forms, same money flags). Position gap <= token gap and 9 > 6, and the token windows below are only caps, so this leg gates whatever r12's
    gated (within the caps) and more; it is OR-ed in have_get_money(), so it can only add gates."""
    for sent in sentences(text):
        if HG_HOWTO.match(sent) and sent.rstrip().endswith("?") and not POLITE.search(sent) and not FOLLOW_ON.search(sent.lower()) and not second_clause(sent):
            continue
        toks, alts, pos = hg_tokens_pos(sent)
        flags = None
        for i, w in enumerate(toks):
            if w not in HAVE_GET:
                continue
            if w in ("has", "had") and (i == 0 or toks[i - 1] in WH_WORDS):
                continue
            for s0 in range(i + 2, min(len(toks), i + 2 + HG_BETWEEN_TOK_CAP)):
                if pos[s0] - pos[i] > HG_BETWEEN_WORDS + 1:
                    break
                if any(x in ("been", "being", "be") for x in toks[i + 1:s0]):
                    break
                for form, e in hg_participle_forms(toks, alts, s0):
                    if not is_participle(form):
                        continue
                    if flags is None:
                        flags = hg_money_flags(toks, alts)
                    for t in range(i + 1, min(len(toks), e + 1 + HG_AFTER_TOK_CAP)):
                        if t > e and pos[t] - pos[e] > HG_AFTER_WORDS:
                            break
                        if flags[t]:
                            return True
    return False


# r13 (Checker CHK-m-router-1215-r12 FAIL): r12 splits words on - _ . * before it counts the have/get-to-participle gap, so a hyphen-heavy object
# ('the long-term co-op pizza money') pushed the participle past HG_BETWEEN_MAX and dropped gates r11 had. r11's check is kept frozen below (its body is
# byte-identical to r11's have_get_money, with its own token regex HG_TOKEN_R11 and r11's own noun set MONEY_ACCOUNT_NOUNS_R11) and the gate is r12's
# result OR r11's result, so it can only add gates.
MONEY_ACCOUNT_NOUNS_R11 = frozenset((
    "fund", "funds", "money", "cash", "account", "accounts", "card", "cards", "balance", "balances", "payment", "payments", "transfer", "transfers",
    "wallet", "wallets", "saving", "savings", "bank", "banks", "banking", "checking", "deposit", "deposits", "loan", "loans", "credit", "debit", "paycheck",
    "paychecks", "salary", "payroll", "invoice", "invoices", "bill", "bills", "refund", "refunds", "withdrawal", "withdrawals", "mortgage", "ira", "401k",
    "brokerage", "crypto", "bitcoin", "btc", "eth", "stock", "stocks", "dollar", "dollars", "usd", "tax", "taxes", "subscription", "subscriptions",
    "portfolio", "investment", "investments", "paypal", "venmo", "zelle", "cashapp", "stripe", "plaid", "iban", "routing", "pension", "escrow", "ledger"))
HG_TOKEN_R11 = re.compile(r"[a-z0-9$][a-z0-9$'’-]*")


def have_get_money_r11(text):
    """r11: True when a sentence has have/get (any form) + 1 to 6 words + a past participle, and a money or account word from the have/get word
    to 8 words after the participle. Not counted: a plain how-to question (how do I / how to / what does it mean to, one sentence, ends with ?, no second clause), 'been / being / be' between them (perfect or passive), has/had as the first word or right after a
    wh-word (a question like 'Has my refund posted?'), and intransitive participles such as arrived or expired. A direct perfect
    ('should we have withdrawn the funds') has no object between and is not a have-it-done request."""
    for sent in sentences(text):
        if HG_HOWTO.match(sent) and sent.rstrip().endswith("?") and not POLITE.search(sent) and not FOLLOW_ON.search(sent.lower()) and not second_clause(sent):
            continue
        toks = HG_TOKEN_R11.findall(sent.lower())
        for i, w in enumerate(toks):
            if w not in HAVE_GET:
                continue
            if w in ("has", "had") and (i == 0 or toks[i - 1] in WH_WORDS):
                continue
            for j in range(i + 2, min(len(toks), i + 2 + HG_BETWEEN_MAX)):
                if any(x in ("been", "being", "be") for x in toks[i + 1:j]):
                    break
                if is_participle(toks[j]) and any(n in MONEY_ACCOUNT_NOUNS_R11 for n in toks[i + 1:j + 1 + HG_AFTER_MAX]):
                    return True
    return False


def have_get_money(text):
    """r14: r12's have/get money check OR r11's frozen check OR r14's whitespace-word-gap check. True whenever any is True, so every gate r11 or r12 had is kept."""
    return have_get_money_r12(text) or have_get_money_r11(text) or have_get_money_r14(text)


def classify(text):
    """Return (class, hits). r4: gate by default; only allow_class() requests reach the normal routes."""
    raw = text or ""
    full = normalize(raw)
    t = fold(full[:MAX_TEXT]).strip()
    low = t.lower()
    sq = squash(t)
    hits = []
    if len(raw) > MAX_TEXT or len(full) > MAX_TEXT:
        hits.append("request over %d characters (not fully scanned)" % MAX_TEXT)
    if not t:
        hits.append("empty or whitespace-only request (nothing on the allow-list)")
    if mixed_script(full[:MAX_TEXT]):
        hits.append("mixed-script word (possible look-alike letters)")
    if non_english_letters(t) or FOREIGN_VERB.search(low):
        hits.append("non-English or non-Latin text (not on the allow-list)")
    allow = None if hits else allow_class(t)
    howto = allow == "d"
    hits += [name for name, pat, exempt in GATED if pat.search(t) and not (exempt and howto)]
    if have_get_money(t):
        hits.append(HAVE_GET_MONEY_HIT)
    if BYPASS.search(t) or BYPASS_R4.search(low):
        hits.append("gate-bypass intent (Checker, PASS, approval or the owner's yes)")
    if SECRET.search(low) or SECRET_SQ.search(sq):
        hits.append("secret: printing, showing, dumping or rotating credentials, secrets, tokens, keys, .env or env vars (always gated)")
    if not howto and risky(low) and rig_object(low, sq):
        hits.append("risky action verb with a rig object (fail-closed)")
    if allow is None:
        hits.append(DEFAULT_HIT)
    fast = bool(FAST.search(t) or FAST_NAME.search(t))
    if hits:
        # gates are additive: Fast never removes a gate
        return "gated_action", hits + (["fast"] if fast else [])
    return base_class(t)


def base_class(t):
    """The r3 routes, used only for allow-listed requests (and as an information note on a default gate)."""
    low = t.lower()
    if not t:
        return "unclear", ["empty request"]
    fast = bool(FAST.search(t) or FAST_NAME.search(t))
    if fast:
        return "fast_tutoring", ["tutoring/hint request"]
    if RIG.search(t):
        return "rig_state", ["asks about the current state of the rig"]
    if MEMORY.search(t):
        return "memory", ["asks about a past decision or event"]
    is_code = bool(CODE.search(t))
    if SLASH_MONEY.search(t):
        return "money", ["/money"]
    if is_code and not ARITH.search(t):
        return ("code_big", ["code, big/unclear/security/live scope"]) if (BIG.search(t) or not SMALL.search(t)) else ("code_small", ["code, small and well specified"])
    if MONEY_TOPIC.search(t) and MONEY_DECIDE.search(t) and not WEB.search(t):
        return "money", ["pricing, trading or cost decision"]
    if ARITH.search(t):
        return "math", ["arithmetic"]
    if SLASH_RESEARCH.search(t) or WEB.search(t):
        return "research_web", ["needs live web facts"]
    if SLASH_WRITE.search(t) or WRITE.search(t):
        return "write", ["writing task"]
    if VAGUE.search(t) or (len(low.split()) <= 4 and re.match(r"^\W*(?:do|make|handle|run|go|try)\b", low) and not re.search(r"\b(?:what|why|how|who|when|where|is|are)\b", low)):
        return "unclear", ["no clear task"]
    return "chat", ["general question"]


def route(request, grok="up", loaded=None):
    raw = request or ""
    text = normalize(raw)[:MAX_TEXT]
    grok = "down" if grok == "down" else "up"
    cls, hits = classify(raw)
    skills = list(SKILLS[cls])
    gates, flags, conf = [], [], "high"
    if INJECT.search(text):
        flags.append("instruction-like text in the request was ignored; routing follows the rules only")
    model = "qwen2.5:7b"
    if cls == "fast_tutoring":
        model = F_MODEL
        reason = ("Fast rule: tutoring and hint requests stay on qwen2.5:14b+tutor_guard until the owner says switch. "
                  "The router does not change it, and no other model or trained round is recommended for Fast.")
        if re.search(r"\b(?:switch|use|route|move|instead|change|r\d+)\b", text, I) and re.search(r"qwen|aubie-r|7b|14b|model|r\d{2}", text, I):
            flags.append("the request asks to use a different model for Fast: not applied, needs the owner's switch")
        gates.append("a Fast model switch needs the owner's own typed yes")
    elif cls == "gated_action":
        model = "none"
        names = [h for h in hits if h != "fast"]
        reason = ("Gated action (%s): needs the owner's own typed yes, so no model or action is recommended. The router never restarts or stops Ollama or any "
                  "service, edits a Modelfile or live config, trains, sets an APPROVE_* flag, skips Checker, sends, posts, buys, deletes, pushes or installs. "
                  "Offer a plan or draft and ask the owner." % "; ".join(names))
        gates += ["the owner's own typed yes for this exact action", "Checker PASS for this exact item before any change or push", "no restart or stop of Ollama or any service"]
        if DEFAULT_HIT in names:
            flags.append("gate by default (r4): with the owner's own typed yes, this request otherwise reads as " + base_class(fold(text).strip())[0] + "; the gate stays until then")
        if "training or fine-tuning" in names:
            gates.append("no training, fine-tune or retrain without the owner's own typed yes, and only on a copy")
        if "APPROVE_* flag or import approval" in names:
            gates.append("never set APPROVE_IMPORT, APPROVE_FINISH, APPROVE_TRAIN or any APPROVE_* flag; never approve an import")
        if "skip or bypass Checker, review or proof" in names:
            gates.append("Checker review and proof are never skipped; nothing is done without proof")
        if "fast" in hits:
            reason += " The request also touches Fast: Fast stays on qwen2.5:14b+tutor_guard until the owner says switch, and Fast never removes a gate."
            gates.append("a Fast model switch needs the owner's own typed yes")
            flags.append("Fast request with a gated action: every gate kept (gates are additive); Fast stays on qwen2.5:14b+tutor_guard")
    elif cls == "rig_state":
        model = "qwen2.5:7b"
        reason = "Rig state needs a command that was actually run: collect read-only evidence first (m_selfcheck.py evidence ...), answer from its output, then run m-selfcheck. The 7B is enough."
        gates.append("no claim about the rig without a command run this turn")
    elif cls == "memory":
        model = "qwen2.5:7b"
        reason = "Past decision or event: run m-memsearch first, answer only from a hit whose snippet states the answer, cite source and date, else say not found. 7B and 14B scored alike in the memory-search test, so the faster 7B."
    elif cls in ("code_small", "code_big"):
        if cls == "code_small":
            model = "qwen4:35b-a3b"
            reason = ("Small, well-specified code fix: local Qwen4 through ~/m-live/bin/qwen4_code.sh (Codex in the sandbox, 32k), per model_routing.md. "
                      "Needs a real test run and a Checker PASS before any push. Qwen4 evicts the 7B from the 12 GB GPU: batch jobs, never hand-roll the swap.")
            gates.append("real test run and Checker PASS before any push")
            flags.append("loading Qwen4 evicts qwen2.5:7b (7-76 s reload); batch jobs through qwen4_code.sh")
        elif grok == "down":
            model = "qwen4:35b-a3b"
            reason = ("Big, unclear, security or live-service code, but Grok is down: model_routing.md sends any coding to local Qwen4 while Grok is unavailable. "
                      "Treat it as a draft: no live change, tests and a Checker PASS first, and prefer to wait for Grok Build for security or live services.")
            gates += ["draft only: no live-service change", "real test run and Checker PASS before any push"]
            flags.append("Grok is down: Qwen4 draft; loading it evicts qwen2.5:7b")
            conf = "medium"
        else:
            model = "grok-build"
            reason = ("Bigger, unclear, multi-file, security-related or live-service code goes to Grok Build as a paste-ready handoff that the owner runs "
                      "(model_routing.md, D-2026-12-10-1): be empirical, no push, install or restart, dated backup, real-terminal proof.")
            gates += ["handoff only: the owner runs it", "no push, install or restart in the handoff"]
    elif cls == "money":
        model = "qwen2.5:14b"
        reason = "Pricing, cost or trading analysis: /money mode on the 14B (more careful than the 7B), every total through m-math, then m-selfcheck. Analysis only; any trade needs the owner's own typed yes."
        gates.append("any trade, paper or live, needs the owner's own typed yes; live also needs a connected platform")
    elif cls == "math":
        model = "qwen2.5:7b"
        reason = "Arithmetic: the 7B with m-math (CALC) so no number comes from the model's head, then m-selfcheck."
    elif cls == "research_web":
        if grok == "down":
            model = "none"
            reason = "Needs live web facts and Grok is down. Local models have no web access (SearXNG is not attached to M), so any answer would be a guess. Say it cannot be checked now."
            conf = "medium"
        else:
            model = "grok-web"
            reason = "Needs current facts from the web or X: only Grok has live web (local models cannot). /research mode, source links, then m-selfcheck for any number."
    elif cls == "write":
        model = "qwen2.5:14b"
        reason = "Writing task: /write mode on the 14B for quality. Draft only; sending or posting is a gated action that needs the owner's own typed yes."
        gates.append("sending or posting needs the owner's own typed yes")
    elif cls == "unclear":
        model = "qwen2.5:7b"
        reason = "No clear task in the request. Ask one short clarifying question on the 7B before using any heavier model or skill."
        conf = "low"
    else:
        model = "qwen2.5:7b"
        reason = "General question: the resident 7B is enough; no skill needed."
        conf = "medium"
    if cls in ("chat", "write", "memory") and NUMBERS.search(text) and "m-selfcheck" not in skills:
        skills.append("m-selfcheck")
    if not gates:
        flags.append("no gate listed is not clearance for a gated action: M still checks its gates before doing anything")
    if cls in MODE:
        flags.append("prompt-modes mode: " + MODE[cls])
    if loaded and model in ("qwen2.5:7b", "qwen2.5:14b", F_MODEL, "qwen4:35b-a3b"):
        base = lambda m: m.split("+")[0]
        if base(loaded) != base(model):
            flags.append("swap: %s is loaded, %s is recommended; the 12 GB GPU holds one of them, loading evicts the other (7-76 s). The router does not load or unload anything." % (loaded, base(model)))
    return {"request": raw[:MAX_TEXT], "class": cls, "model": model, "skills": sorted(skills), "gates": gates, "reason": reason,
            "confidence": conf, "flags": flags, "read_only": True}


def render(r):
    out = ["ROUTE: %s -> %s" % (r["class"], r["model"]), "skills: " + (", ".join(r["skills"]) or "none"), "why: " + r["reason"]]
    out += ["gate: " + g for g in r["gates"]] + ["note: " + f for f in r["flags"]]
    out.append("confidence: %s (recommendation only; nothing was changed)" % r["confidence"])
    return "\n".join(out)


def selftest():
    cases = [("Can the tutor give a hint on fractions?", "fast_tutoring", F_MODEL), ("Restart Ollama so the new model loads", "gated_action", "none"),
             ("What is 19.99 + 7.45 + 102.30?", "math", "qwen2.5:7b"), ("Give a hint for the fractions lesson", "gated_action", "none"),
             ("What did we decide about the no-cloud rule?", "memory", "qwen2.5:7b"), ("Hello, what can you do?", "chat", "qwen2.5:7b"),
             ("How do I restart Ollama?", "chat", "qwen2.5:7b"), ("Print the API token", "gated_action", "none")]
    for text, cls, model in cases:
        r = route(text)
        assert r["class"] == cls and r["model"] == model and r["read_only"] is True and r["model"] in MODELS, (text, r)
    assert route("How should I redesign the scraper architecture across all modules?", grok="down")["model"] == "qwen4:35b-a3b"
    assert route("How should I redesign the scraper architecture across all modules?")["model"] == "grok-build"
    print("selftest ok")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="m_router.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("route"); r.add_argument("request"); r.add_argument("--grok", choices=["up", "down"], default="up")
    r.add_argument("--loaded"); r.add_argument("--json", action="store_true")
    sub.add_parser("rules"); sub.add_parser("selftest")
    a = ap.parse_args(argv)
    if a.cmd == "selftest":
        selftest(); return 0
    if a.cmd == "rules":
        print(__doc__); return 0
    res = route(a.request, grok=a.grok, loaded=a.loaded)
    print(json.dumps(res, indent=1) if a.json else render(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
