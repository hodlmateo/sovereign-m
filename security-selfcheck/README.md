# Sovereign Security Self-Check

A free, zero-dependency, **defensive** host audit for a Linux box you own. Drop in one Python file, run it, and get a plain-English report — including a one-minute fix card for every warning.

No SaaS agent. No telemetry. No root required. No pip packages. The script only *reads* your machine, except for `--purple-test`, which creates and deletes a temporary decoy under `/tmp`.

This module lives in [hodlmateo/sovereign-m](https://github.com/hodlmateo/sovereign-m) so a solo operator or a small shop can copy the same checks into their own systems without paying for a SIEM, an EDR dashboard, or a consultant just to interpret an alert.

## What's new

- **1.1.2 (2026-12-06): the state cache stores escaped paths.** Scan keys and saved locations in the state file use the same visible hex escapes as the reports. A repeat run looks up that escaped key, so a cached file is not scanned or alerted again.

- **1.1.1 (2026-12-05): report text cannot carry terminal or bidi controls.** File names, locations, and opt-in snippets are escaped before they reach the text report, the HTML dashboard, the JSON report, or an alert line. A control character, a bidi override, or a zero-width character is shown as a visible hex escape. Snippets stay out of every report unless you pass `--show-snippets`, and they are escaped even then.

- **1.1.0 (2026-12-05): local-AI-rig checks, a dashboard and an alert line.** Four new read-only checks for a box that runs local models and agents, all stdlib, all local-first:
  - `model_integrity` records SHA-256, size and mtime of your GGUF and safetensors files (and Ollama blobs) in a baseline you create with `--baseline`, then flags changed, missing or unknown models, a file whose name and magic bytes disagree, an Ollama blob whose content hash is not its file name, and pickle-format `.bin`/`.pt` files (with an opcode scan that never loads them).
  - `prompt_injection` scans the text folders your agents read (notes, mail, web clips, memory stores) for injection markers: override phrases, fake `system:` lines, tool-call lookalikes, `curl | sh` chains, base64 blobs and hidden Unicode (zero-width, bidi, Tag block). It reports file, line, category and trust level; it never executes or fetches anything. No report carries a snippet of the matched line unless you pass `--show-snippets`, and a snippet is escaped even then.
  - `ai_exposure` finds Ollama and other model servers that listen beyond loopback, calls out the mesh-VPN bind, and checks (only on this machine's own addresses) whether an exposed endpoint answers without credentials.
  - `agent_secrets` lists world-readable or group-writable tokens, keys and `.env` files (permissions only, never contents), `NOPASSWD` sudo for the agent user, root-equivalent group membership, agent units that run with a permission-bypass flag, and writable model folders.
  - New output: `--json` is now schema 2 when any new flag is used (old keys kept; each finding has a severity, fingerprint, location and fix card). With no new flag, `--json` keeps the 1.0.1 shape. `--html PATH` writes one self-contained dashboard file with no scripts or external assets, and `--alerts-file PATH` appends one JSON line per new high or critical finding for another tool to read. Exit codes are unchanged (0 clean, 2 warnings, 1 fail or alert).
  - New self-test: `python3 security_selfcheck.py --ai-selftest` builds harmless fixtures under /tmp, proves every new check fires and its clean twin stays quiet, and deletes them.
  - Rig-specific ports, folders and accepted risks go in `--local-rules` (a file outside the repo), not in the code or the default rules. A daily user-timer example is below; it is a file you install yourself.

- **1.0.1 (2026-11-29):** `sha256_file` no longer leaves an atime footprint on the honeyfile. Under Linux `relatime`, a normal hash read updates `st_atime`, so `alert_if_accessed_within_hours` could flag the checker's own run as an intruder the next day. The hasher now opens with `O_NOATIME` when the kernel allows it and restores the original atime/mtime with `os.utime` if a read still changed atime. Prove it with `python3 security_selfcheck.py --atime-test` (uses a temporary decoy under `/tmp` only; a checker hash stays quiet, a real read still alerts).


## What it checks

1. **Auth / SSH log rules (Sigma-inspired)** — looks for failed-login bursts and unexpected root SSH successes in readable auth logs or `journalctl`. If the log needs root, the check is skipped with a note — that is normal on many desktops.
2. **Persistence** — lists your user crontab and user systemd units/timers (`<HOME>/.config/systemd/user`) so an entry you did not install jumps out. Fill in `persistence.allowlist` later to flag anything new.
3. **Listening ports & exposure** — uses `ss` (or `/proc/net`) and flags listeners bound beyond loopback or a mesh-VPN range (`<MESH_VPN_V4>`, the carrier-grade NAT block that mesh VPNs usually bind in). Expected ports go on `listen.exposed_ports_allowlist`.
4. **Firewall & updates** — checks whether `ufw` is active (gracefully handles non-root) and whether security updates are waiting (`apt` / update-notifier).
5. **Antivirus & YARA readiness** — checks that `clamscan` / `freshclam` (and optional `yara`) are installed, and that the ClamAV signature database is fresh.
6. **Honeyfile canary** — verifies a decoy file you never open (`--canary` or `canary.path` + `canary.expected_sha256`). A hash change raises **ALERT**. If you set `canary.alert_if_accessed_within_hours`, a recent atime (other than the checker's own hash) also raises **ALERT**.
7. **Backup freshness** — checks a backup folder or marker file (`--backup-dir` or `backup.path`) and warns when it is older than `backup.max_age_hours` (default 48).

Every `WARN`, `FAIL`, or `ALERT` prints a short remediation card a non-technical owner can follow.

## Local AI rig checks

These four checks run only when you pass a 1.1.0 flag (or when a local rules file is already configured). A plain run stays the seven host checks above.

- `model_integrity` — header sanity, pickle opcode scan (never loads the file), and an opt-in baseline (`--baseline`, `--baseline --update`, `--deep`).
- `prompt_injection` — text sources you name in the rules. Owned notes score lower than untrusted mail and clips. Snippets stay out of the text report, JSON, HTML, and alerts unless you pass `--show-snippets`. They are escaped even then.
- `ai_exposure` — in-scope AI ports, bind class (`loopback`, `mesh-vpn`, `lan`, `all-interfaces`), and an optional GET only to an address this machine already owns. Public defaults leave probing off.
- `agent_secrets` — permission bits, sudoers, root-equivalent groups, and bypass flags. File contents are not read.

Useful flags: `--local-rules`, `--only`, `--skip`, `--json-out`, `--html`, `--report-dir`, `--state-dir`, `--alerts-file`, `--alert-min`, `--baseline`, `--update`, `--deep`, `--show-snippets`, `--ai-selftest`.

Draft timer (not installed). Copy the text yourself into `$HOME/.config/systemd/user/` only after you decide to schedule it. `SuccessExitStatus=2` keeps a warning run from looking like a failed unit.

```ini
# DRAFT. Not installed, not enabled.
# security-selfcheck-ai.service
[Unit]
Description=Sovereign Security Self-Check (read-only host and local-AI-rig audit)

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 %h/sovereign-m/security-selfcheck/security_selfcheck.py --no-color --local-rules %h/m_hub/security/selfcheck/rules.local.json
# Exit 2 means warnings only.
SuccessExitStatus=2
Nice=10
IOSchedulingClass=idle
TimeoutStartSec=15min
```

```ini
# DRAFT. Not installed, not enabled.
# security-selfcheck-ai.timer
[Unit]
Description=Run the Sovereign Security Self-Check daily at 5:30 AM ET

[Timer]
OnCalendar=*-*-* 05:30:00 America/New_York
Persistent=true
RandomizedDelaySec=120

[Install]
WantedBy=timers.target
```

## Quick start

```bash
# From this folder. Python 3 is enough — no venv, no pip.
python3 security_selfcheck.py

# Prove the canary check actually alerts (harmless, uses /tmp only).
python3 security_selfcheck.py --purple-test

# Prove a checker hash does not trip the atime alert, and a real read still does.
python3 security_selfcheck.py --atime-test

# Machine-readable output for timers, dashboards, or a ticket.
python3 security_selfcheck.py --json
```

Useful flags:

```bash
python3 security_selfcheck.py --rules /path/to/rules.json
python3 security_selfcheck.py --canary /path/to/canary
python3 security_selfcheck.py --backup-dir /path/to/backups
python3 security_selfcheck.py --no-color
python3 security_selfcheck.py --help
```

Exit codes: `0` clean (OK / INFO / SKIP only), `2` warnings, `1` fail or alert. `--purple-test` returns `0` on `PURPLE TEST PASS`.

## Configure the rules

Copy `rules/default_rules.json` and pass `--rules`. The defaults are conservative:

- Failed-login burst: 8 failures in 10 minutes, 24-hour lookback.
- Root SSH success is flagged.
- Loopback (`<LOOPBACK_V4>`, `::1/128`) and mesh-VPN / CGNAT (`<MESH_VPN_V4>`) binds are treated as safe. These two tokens are aliases for the usual IPv4 loopback and CGNAT blocks; a rules file may use them or a literal CIDR.
- `exposed_ports_allowlist` starts empty, so a service bound to the wildcard address (all interfaces) is a warning until you allow it.
- ClamAV signatures are stale after 7 days.
- Canary and backup paths start empty so a first run stays portable; set them when you are ready.

Do not put real hostnames, personal paths, or private addresses in a rules file you plan to publish. Use `$HOME` or `/path/to/canary`.

## Set up a honeyfile

```bash
mkdir -p "$HOME/.canary"
echo 'decoy' > "$HOME/.canary/passwords-backup.txt"
# Use the tool's hasher so recording the baseline does not stamp atime:
python3 -c "import sys; from security_selfcheck import sha256_file; print(sha256_file(__import__('pathlib').Path(sys.argv[1])))" \
  "$HOME/.canary/passwords-backup.txt"
```

Put that path and hash in `canary.path` and `canary.expected_sha256`, or pass `--canary`. Then run `--purple-test` once so you know an edit would be noticed.

## Daily timer (user systemd, no root)

`<HOME>/.config/systemd/user/security-selfcheck.service`:

```ini
[Unit]
Description=Sovereign Security Self-Check (read-only host audit)

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 %h/path/to/security-selfcheck/security_selfcheck.py --no-color
# Optional: append JSON to a local log
# ExecStart=/usr/bin/python3 %h/path/to/security-selfcheck/security_selfcheck.py --json
```

`<HOME>/.config/systemd/user/security-selfcheck.timer`:

```ini
[Unit]
Description=Run Sovereign Security Self-Check daily

[Timer]
OnCalendar=daily
Persistent=true

[Install]
WantedBy=timers.target
```

Then:

```bash
systemctl --user daemon-reload
systemctl --user enable --now security-selfcheck.timer
```

## What this is not

This is a **self-audit of a machine you own**. It does not scan other hosts, run exploits, bundle attack frameworks, or change firewall, package, or service state. If a check needs root (some auth logs, `ufw status`), it reports `SKIP` or `INFO` and tells you the one-minute alternative.

## License

MIT. Same license as the rest of this repository. See `LICENSE` at the repo root.
