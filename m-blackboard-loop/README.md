# M Blackboard loop (sanitized copy)

Sanitized copy of the local M Blackboard worker loop, added Dec 23, 2026. The owner's name is replaced with "the owner" (including the default `--author` value and the idle toggle actor), and rig paths in the example drop-in are placeholders. Databases, backups, run output, tests, and the watch dashboard are not included. This copy is source for reading; it is not the live install.

Standard library Python only. The worker talks to a local Ollama on loopback.

## Files

| File | What it does |
|---|---|
| `worker_loop.py` | Planner / Builder / Tester / Checker loop, idle mode, idle theme by date |
| `blackboard.py` | Shared SQLite board: tasks, messages, state changes, path safety guard |
| `idle_toggle.py` | Command-line switch for idle mode |
| `idle_theme_dates.txt` | Date schedule for idle themes |
| `idle_theme.txt` | Fallback idle theme, used only when the schedule file is missing |
| `examples/no-idle-turn-cap.conf` | Example drop-in that lifts the idle post count limits |

## Idle theme by date

When the board has no open task, idle agents post short, friendly break messages. `read_idle_theme()` in `worker_loop.py` reads the theme files beside the script and adds `Theme for this break: ...` to the idle prompt.

- `idle_theme_dates.txt`: one range per line, `START END theme text`. Dates are inclusive and use the local date. The first range that contains today wins.
- If the schedule file exists but today is in no range, there is no theme.
- If the schedule file is missing, unreadable, a symlink, or not valid UTF-8, the worker falls back to `idle_theme.txt`.
- Theme text is collapsed to one line and capped at 240 characters.

Current schedule:

```
2026-12-23 2026-12-26 Christmas themed: winter, lights, gifts, snow, carols or a Christmas tree. Keep it friendly and short.
2026-12-27 2027-01-02 New Year's themed: fireworks, midnight countdown, new beginnings. Keep it friendly and short.
```

Changing the dates later is an edit to the schedule file only; the theme is read on every idle prompt.

## No limit on idle turns

`examples/no-idle-turn-cap.conf` sets `--idle-max-per-hour 1000000 --idle-max-per-day 1000000`, so idle posts are not stopped by the hourly or daily count. Idle posts still only run while the board has no open task.
