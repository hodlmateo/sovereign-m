"""Guardian settings. Generic defaults here; site policy goes in <guardian dir>/config.yaml (top-level keys).

The guardian dir defaults to $XDG_STATE_HOME/sovereign-m/guardian and is overridden by $GUARDIAN_DIR.
Paths in secret_dirs / secret_globs are relative to $HOME unless absolute (a leading ~ is also accepted).
"""
import os
from pathlib import Path

HOME = Path.home()
_STATE = Path(os.environ.get("XDG_STATE_HOME") or (HOME / ".local" / "state"))
GUARD_DIR = Path(os.environ.get("GUARDIAN_DIR", str(_STATE / "sovereign-m" / "guardian")))

DEFAULTS = {
    "events_file": "events.jsonl",
    "event_max_bytes": 5_000_000,          # rotate at this size
    "event_keep": 3,                       # events.jsonl.1 .. .N kept
    "status_every_s": 5.0,
    "recent_alerts": 25,
    "http_host": "localhost",              # loopback only; there is no flag to change it
    "http_port": 8479,
    "http_allow_origin": "",               # set to a dashboard's origin to let its page fetch /status; empty = no CORS header
    # Exec watch scope: regexes on the systemd unit name (from /proc/<pid>/cgroup). Narrow this in config.yaml.
    "scope_units": [r"\.service$"],
    # Secret watch: directories (every file) and globs (name filter). Paths and the opening process are recorded, never contents.
    "secret_dirs": [".gnupg", ".aws"],
    "secret_globs": [".ssh/id_*"],
    "dedupe_s": {"exec": 0.0, "net": 300.0, "secret": 60.0},
    "exec_poll_s": 0.25,
    "net_poll_s": 1.0,
    "secret_scan_s": 10.0,
    "host_refresh_s": 600.0,
}


def load(guard_dir=None):
    from sovereign_m.modelguard import yaml_lite
    d = Path(guard_dir or GUARD_DIR)
    cfg = {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v) for k, v in DEFAULTS.items()}
    f = d / "config.yaml"
    if f.is_file():
        loaded = yaml_lite.load_path(f) or {}
        if isinstance(loaded, dict):
            for k, v in loaded.items():
                if k in cfg:
                    if isinstance(cfg[k], dict) and isinstance(v, dict):
                        cfg[k].update(v)
                    else:
                        cfg[k] = v
    cfg["guard_dir"] = d
    return cfg


def home_path(p):
    """Absolute path for a configured entry: ~ expanded, relative entries are under $HOME."""
    s = os.path.expanduser(str(p))
    return s if os.path.isabs(s) else str(HOME / s)
