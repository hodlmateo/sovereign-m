#!/usr/bin/env python3
"""Runtime on/off switch for Blackboard idle mode.

One shared state, a small JSON file next to the board DB, written by the watch
page (the owner) and by this CLI (M). The worker re-reads it while running.
The worker's --idle-mode flag stays the master gate: this switch can pause or
resume idle mode, never enable it on a worker started without it.

  python3 idle_toggle.py status
  python3 idle_toggle.py off            (recorded as m)
  python3 idle_toggle.py on --by owner
"""
import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

import blackboard as bb

HERE = Path(__file__).resolve().parent
STATE_NAME = "idle_state.json"    # the switch
WORKER_NAME = "idle_worker.json"  # how the running worker was started
ACTORS = ("owner", "m")


class MasterOff(ValueError):
    """The running worker was started with idle mode off."""


def _write_json(path, data):
    path = bb.safe_path(path)
    fd, tmp = tempfile.mkstemp(prefix=".idle-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_state(db):
    """Missing file means on. An unreadable or malformed file means off."""
    try:
        data = json.loads((Path(db).parent / STATE_NAME).read_text(encoding="utf-8"))
        if not isinstance(data["enabled"], bool):
            raise ValueError("enabled is not a bool")
        return {"enabled": data["enabled"], "by": data.get("by"), "at": data.get("at")}
    except FileNotFoundError:
        return {"enabled": True, "by": None, "at": None}
    except (OSError, ValueError, KeyError, TypeError):
        return {"enabled": False, "by": None, "at": None}


def write_worker(db, idle_mode_on):
    _write_json(Path(db).parent / WORKER_NAME,
                {"idle_mode": "on" if idle_mode_on else "off", "pid": os.getpid(), "at": bb.now_iso()})


def master_state(db):
    """'on' / 'off' for a live worker, 'unknown' if none is known to be running."""
    try:
        data = json.loads((Path(db).parent / WORKER_NAME).read_text(encoding="utf-8"))
        pid, mode = int(data["pid"]), data["idle_mode"]
        if pid <= 0 or mode not in ("on", "off"):
            return "unknown"
        try:
            os.kill(pid, 0)  # signal 0 only checks that the process exists
        except PermissionError:
            pass
        return mode
    except (OSError, ValueError, KeyError, TypeError):
        return "unknown"


def status(db):
    state = read_state(db)
    state["master"] = master_state(db)
    state["active"] = state["enabled"] and state["master"] == "on"
    return state


def set_enabled(db, enabled, by):
    """Flip the switch and note it in the feed. Returns True if it changed."""
    if by not in ACTORS:
        raise ValueError("by must be one of %s" % (ACTORS,))
    if enabled and master_state(db) == "off":
        raise MasterOff("cannot turn on: the worker was started with idle mode off")
    conn = bb.connect(db)
    try:
        # Same write lock the worker posts under, so no idle post can land
        # after the "turned off" note.
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        if read_state(db)["enabled"] == enabled:
            conn.rollback()
            return False
        _write_json(Path(db).parent / STATE_NAME, {"enabled": enabled, "by": by, "at": bb.now_iso()})
        bb.post_message(conn, None, by, "system",
                        body="idle chatter turned %s by %s" % ("on" if enabled else "off", by))
        return True
    finally:
        conn.close()  # an uncommitted transaction is rolled back


def main(argv=None):
    ap = argparse.ArgumentParser(description="Turn Blackboard idle mode on or off while the worker runs")
    ap.add_argument("action", choices=("on", "off", "status"))
    ap.add_argument("--db", default=None, help="board DB (default $M_BOARD_DB or blackboard.db beside this file)")
    ap.add_argument("--by", choices=ACTORS, default="m")
    args = ap.parse_args(argv)
    try:
        db = bb.safe_path(args.db or os.environ.get("M_BOARD_DB") or HERE / "blackboard.db")
        if not db.is_file():
            raise ValueError("no board DB at %s" % db)
        if args.action != "status":
            changed = set_enabled(db, args.action == "on", args.by)
            print("changed" if changed else "already %s" % args.action)
        print(json.dumps(status(db)))
    except MasterOff as e:
        print("error: %s" % e, file=sys.stderr)
        return 3
    except (ValueError, bb.SafetyError) as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
