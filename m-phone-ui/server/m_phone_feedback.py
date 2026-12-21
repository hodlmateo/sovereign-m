#!/usr/bin/env python3
"""m_phone_feedback.py - r10 read-only helper: show the phone app's thumbs up/down feedback for one day.
Usage: python3 server/m_phone_feedback.py [YYYYMMDD] [--json]      (default: today, local rig date)
Reads <M_PHONE_FEEDBACK_DIR or ~/m_hub/feedback>/feedback-YYYYMMDD.jsonl without following links. Never writes."""
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import m_phone_r10  # noqa: E402


def main(argv):
    as_json = "--json" in argv
    days = [a for a in argv if a != "--json"]
    if len(days) > 1 or any(a.startswith("-") for a in days):
        print(__doc__.strip().splitlines()[1], file=sys.stderr)
        return 2
    try:
        d = m_phone_r10.read_day(days[0] if days else None)
    except ValueError as e:
        print("error: " + str(e), file=sys.stderr)
        return 2
    except (OSError, PermissionError) as e:
        print("error: cannot read the feedback file (" + e.__class__.__name__ + ")", file=sys.stderr)
        return 1
    if as_json:
        print(json.dumps(d, ensure_ascii=False, indent=1))
        return 0
    print(f"Feedback for {d['date']}: {len(d['entries'])} votes, {d['up']} up, {d['down']} down"
          + (f", {d['bad_lines']} unreadable lines" if d["bad_lines"] else "") + f" ({d['file']})")
    for e in d["entries"]:
        mark = "+" if e["vote"] == "up" else "-"
        c = f"  comment: {e['comment']}" if e.get("comment") else ""
        print(f"{e['ts']}  {mark}  {e['excerpt']}{c}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
