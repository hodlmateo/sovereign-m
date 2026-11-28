# Guardian (observe-only runtime watcher)

**Nothing here blocks, kills, denies or drops anything.** It writes events and a status summary. Blocking is a separate, later task that needs an explicit human yes.

Code: `sovereign_m/guardian/`. It calls the existing `sovereign_m.modelguard.cmdguard.review` (default Python import) on every exec it sees and records the verdict. The engine is generic; site policy (which units, which secret dirs, which destinations) lives in files next to the output, not in this repo.

## What it watches
| Watcher | Sees | Records | Alert when |
|---|---|---|---|
| exec | execs by processes in the configured systemd units (`scope_units`) | redacted command + cmdguard's allow/ask/block verdict (logged, not enforced) | cmdguard says `block` (or errors); `ask` is a notice |
| net | outbound TCP connects (all processes) | destination, process, unit, match/miss against `net-allow.yaml` | a miss; repeats within 5 minutes are collapsed |
| secret | opens under `secret_dirs` / `secret_globs` | **path and process only**, never contents | the opener is outside `scope_units` (an in-scope opener is a notice) |

Files in the guardian dir (`$GUARDIAN_DIR`, default `$XDG_STATE_HOME/sovereign-m/guardian`): `events.jsonl` (rotates at 5 MB, keeps 3), `status.json` (counts by type, last 25 alerts, watcher up/down, rewritten every 5 s), `net-allow.yaml` (a starter is written once and never overwritten), and an optional `config.yaml` that overrides any key in `sovereign_m/guardian/config.py` (scope, secret paths, ports, rotation size, dashboard origin).

`net-allow.yaml` entries: `scope: loopback|local|cgnat`, `cidr`, `ip`, `host` (resolved and cached), or a process-only rule (`comm`/`unit` with no address = any destination); each may add `ports`, `comm`, `unit`, `note`.

**Secrets.** Command lines are scrubbed (`redact.py`: bearer/basic auth, `--token`/`--password`/`--api-key` values, `KEY=value` env, URL credentials, well-known key prefixes, JWTs, long hex/base64 blobs) before anything is written; cmdguard sees the raw command in memory only. The secret watcher never opens, reads or stats a secret file, and the writer drops every field of a `secret` event except path, process and a few identifiers.

## Two collector tiers
1. **procfs / inotify** (unprivileged). Sampling: a process shorter than the poll interval can be missed, an inotify open has no pid (the opener is found by a `/proc/*/fd` scan and is often `unknown`), UDP is not seen, and only processes the user can read are attributed.
2. **eBPF** (needs `CAP_BPF` + `CAP_PERFMON`, or root): wraps the installed `execsnoop-bpfcc`, `tcpconnect-bpfcc` and one `bpftrace` tracepoint probe with an in-kernel path-prefix filter. **Runtime UNVERIFIED**: the parsers are unit-tested on synthetic output but the tracers have not been attached by this code. The daemon uses eBPF only when the process has the capabilities and the tracer attaches; otherwise it falls back to procfs and records why in `status.json`.

`python3 -m sovereign_m.guardian ebpf-check` reports whether tier 2 could run (it loads nothing).

## Run it
```
python3 -m sovereign_m.guardian run [--procfs-only] [--duration SECONDS]
python3 -m sovereign_m.guardian status
```
`systemd/guardian-observe.service` is a user unit (unprivileged tier). `systemd/guardian-observe-ebpf.service` is a proposed system unit that grants only `CAP_BPF CAP_PERFMON CAP_SYS_RESOURCE`; it is not installed by anything here.

## Read-only endpoint
Loopback only (`GET` only; POST/PUT/DELETE/PATCH are 405; a Host-header check blocks DNS rebinding; CORS is sent only for the single origin in `http_allow_origin`, empty by default). `/status` (JSON), `/events?n=50&type=net`, `/tile` (self-contained HTML tile, no external resources, polls `/status`), `/healthz`. To show the tile in a dashboard, embed `/tile` in an iframe or add `/healthz` to its probe list; the guardian never edits a dashboard.

## Guarantees (tested)
- No enforcement primitives: an AST test fails on any kill / unlink / chmod / ptrace / seccomp / LSM / firewall call, import or string. The only process control is stopping its own tracer child on shutdown.
- Every event carries `enforced: false`.
- Watching a process is logging only; nothing attaches to it.
