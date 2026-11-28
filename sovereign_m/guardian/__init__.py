"""Observe-only runtime guardian. NOTHING here blocks, kills, denies or drops anything.

Three watchers write structured events to <guardian dir>/events.jsonl (size-capped rotation):
  exec    process execs of M's agents and the desks, each run through the existing
          sovereign_m.modelguard.cmdguard.review(); its allow/ask/block is LOGGED, never enforced
  net     outbound TCP connections checked against <guardian dir>/net-allow.yaml; a miss is an alert
  secret  opens of paths under the secret dirs; ONLY the path and the process are recorded, never contents
Blocking is a separate, later task that needs the repo owner's explicit approval.
"""
