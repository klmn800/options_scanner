# Simple Mode

Headless, collection-only daily cycle (PRD 0014, built 2026-10-19).

The scanner's lasting value is the intraday option-chain snapshots in `flow_options_scans`, which no affordable
historical source provides. Simple Mode keeps that collection running every trading day with no window, no
email and as few moving parts as possible. Analysis can be done later from the stored data.

Simple Mode is an option, not a replacement. Without `--simple-mode`, `main.py` behaves exactly as before.

## Status

| Date | Change |
|------|--------|
| 2026-10-19 | Built and verified (stubbed dry runs, headless launcher test, tray tests). Last full-mode day. |
| 2026-10-20 | **Trial starts.** `\!main.py (Simple Mode)` enabled, `\!main.py` (full) disabled. |
| 2026-10-28 | **Default.** Ben kept Simple Mode after the 10-20 to 10-27 trial (results below). `\!main.py` stays disabled, kept for switching back. |

**Trial results (10-20 to 10-27, 6 trading days):** 0 failed cycles, no Autofix fixes, evening OP and daily
backup OK every day, Friday Weekly Backup and Sector Archive OK (the past-midnight Friday run recorded as
Friday). Cycles/day 36, 40, 29, 34, 34, 38 (avg 35.2 vs ~33 in full mode, +7%); rows/day ~3.0M vs ~2.7M
(+10%). Clean days reached the expected +15-20% (40 and 38 cycles). Long WAL checkpoints (300s to 1,570s)
cost cycles on 10-20, 10-22 and 10-26. They also occur in full mode and have been more frequent since late
September; whether Simple Mode contributes is unknown. The tray raised one real red alert (10-26, a 1,570s
checkpoint stall).

**Why:** Ben no longer uses the scanner day to day. Its lasting value is the intraday option snapshots, which
can't be bought affordably, so the goal is to keep collecting them unattended with as few moving parts as
possible. Dropping the per-cycle quick sync (~80s) and the 60s break should give ~20-25% more snapshots per
day (an estimate from 10-15's cycle averages; the trial will measure it).


## Switching modes

Two Task Scheduler tasks share the 6:35 AM weekday trigger. **Enable exactly one:**

| Task | Mode | Action | What you see |
|------|------|--------|--------------|
| `\!main.py` | Full | `E:\options_scanner\scheduled_tasks\start_main.bat` | Windows Terminal tab "Options Scanner" |
| `\!main.py (Simple Mode)` | Simple | `wscript.exe "E:\options_scanner\scheduled_tasks\start_main_simple.vbs"` | Nothing (tray dot only) |

To switch, disable one and enable the other in Task Scheduler. It takes effect at the next 6:35 run. If both
are enabled, both fire, the first `main.py` to start wins and the other exits ("already running"), so the mode
would be a coin toss.

Options Scanner task names start with `!` so they sort to the top of Task Scheduler.

Manual runs:

```bash
python main.py --simple-mode                    # visible, in the current terminal
wscript scheduled_tasks\start_main_simple.vbs   # headless
```

## What runs

| Step | Full | Simple |
|------|:----:|:------:|
| 1.1 Morning OP, 1.2 EI, 1.3 Metadata, 1.4 Trade Ingest, 1.5 Query Sync | yes | - |
| 2 FM pre-market (alert resolution, sentiment, pre-market sync) | yes | - |
| 2.2 Trading Advisor launch | yes | - |
| 2 FM market hours: collector (9:15 pre-open scan, cycles, closing scan) | yes | yes |
| 2 FM market hours: analyzer, alerts, email, X posting, watchlist, news, dip detection, earnings signals, trade ingest, quick sync | yes | - |
| 2 FM 60s break between cycles | yes | after failed cycles only |
| 2 FM post-market: historical price backfill | yes | yes |
| 2 FM post-market: regime summary, symbol rollup, daily aggregate, evaluation, watchlist cleanup | yes | - |
| 3.1 Trade Ingest, 3.4 Final Query Sync | yes | - |
| 3.2 Evening Option Pipeline (EOD OI + volume, full universe) | yes | yes |
| 4.1 Daily Backup, 4.2 Autofix Review | yes | yes |
| 5.1 Weekly Backup, 5.4 Sector Archive (Fridays) | yes | yes |
| 5.2 FM Baseline, 5.3 Earnings Refresh (Fridays) | yes | - (the Earnings Module task does it, see below) |
| 6.1 Performance Collection | yes | yes |
| 6.2 Symbol Health Check | yes | - |

Each FM cycle in Simple Mode still records session stats, the health report, the diagnostic log and the one-call
SPY/QQQ/VIX market snapshot (the only `market_daily_summary` writer left in Simple Mode).

Failed cycles keep the 60s break so a fast-failing failure cannot loop tightly. (Until 2026-11-30 this
didn't work: `run_once()` returns `False` on failure and the loop tested `is not None`, so failed cycles counted
as successes and retried every ~14s.)

**Network outages (both modes, since 2026-11-30).** A cycle that fails on network errors (DNS, refused, timeout)
does not exit main.py any more. FM probes Tradier every 30s (`wait_for_connectivity` in `fm_main.py`) and starts
the next cycle as soon as it answers, or stops waiting at market close. An outage past 10 minutes is queued as
`fm_connectivity_outage` (severity ERROR) for the evening Autofix review. The old 10-minute escalation exited
main.py into a fix session that also needed the network: on 2026-11-02 nothing restarted for the rest of the day.
Non-network collection failures still escalate immediately (`fm_collection_failed`, CRITICAL).

**Mid-cycle network drops (since 2026-12-01).** A drop that starts after the cycle's quotes fetch used to fail
only the symbols attempted during it, and the cycle stored the rest as a normal scan (12-01: scans of 218/388 and
255/388 symbols). Now, if a collection pass hit network errors, the collector probes Tradier every 30s for up to
10 minutes and collects the priced symbols that came back empty once more, under the same `scan_timestamp`, before
storing (`_wait_for_tradier` / `_run_collection_pass` in `fm_collector.py`). A drop during the quotes fetch is
handled the same way: missing quotes are re-fetched before the options pass (12-01 14:06: 267 of 392 unpriced, scan
stored 125 symbols). Look for `Network retry recovered N of M symbols` / `Quote retry priced N of M symbols` in
the log. If Tradier stays down past 10 minutes, the scan is stored without them and the next cycle hands over to
the outage wait above. A scan's rows can therefore span up to ~10 minutes more than usual under one `scan_timestamp`.

**Earnings run on their own task (since 2026-11, PRD 0015).** Skipping 1.2 and 5.3 also stopped the earnings
calendar refresh and the Earnings Researcher's weekday sessions (the calendar was frozen from 10-19 until the module's first run). The
`\!Earnings Module` task (weekdays 06:00, `scheduled_tasks/start_earnings_module.vbs`) now does the calendar refresh,
the lite date check and the researcher launch in either mode. See `strategies/earnings_intel/README.md`.

The skip list is fixed in code: `tools/simple_mode.py` (`SIMPLE_MODE_SKIPS`). Each skipped step logs one
`Skipped (simple mode): <step>` line.

## What that means for the data

- `flow_options_scans` gets the same rows as in full mode, but the analyzer columns (`significance_score`,
  `volume_change`, `underlying_change`, `premium_value`, `alert_reason`, ...) stay NULL on Simple Mode days. They are
  derived from snapshot differences and baselines, so they can be recomputed later.
- No `flow_alerts`, `flow_watchlist_daily`, `flow_symbol_summary` or `flow_daily_aggregates` rows on Simple
  Mode days. Switching back does not backfill them. (`option_symbol_summary` still updates: the evening Option
  Pipeline writes it.)
- `option_contracts` comes from the evening Option Pipeline only. The morning run was redundant: the evening
  run overwrites it (same `trade_date`, `INSERT OR REPLACE`), and OI matched FM's 9:15 scan on 2,216/2,216
  contracts checked.
- **`datalake_query.db` is frozen** at the last full-mode sync. Morning View, `tools/direct_db_query.py` (which
  defaults to the query DB) and anything else reading it see stale data. Before analyzing, either query
  `data/datalake.db` read-only (`--db data/datalake.db`) or run one full sync after hours (with approval;
  see CLAUDE.md).
- `symbol_baselines` stops refreshing (Friday step 5.2). Only the analyzer uses it.

## Tray heartbeat

`tools/simple_mode_tray.py` shows a dot in the system tray. It starts at sign-in through the Startup-folder
shortcut `Options Scanner Tray.lnk`, and it works in either mode.

| Dot | Meaning |
|-----|---------|
| Green | Trading day, collection window, a cycle completed in the last 30 min |
| Gray | Idle: before the open, after a healthy day, weekend or market holiday |
| Red | No completed cycle for 30 min during the collection window (or never started), or the day's collection stopped early. Stays red until a cycle completes. |

Entering red raises **one** Windows toast per incident. Nothing else pops up.

- Hover: one-line summary (state, cycles done, last cycle time, average cycle time).
- Left-click: health window. **Today**: state, cycles done/failed, last cycle, cycle times, last scan size,
  symbols with data, errors, rows today. **Last 5 trading days**: cycles, rows, average cycle,
  evening OP and daily backup result.
- Right-click: Health, Open today's log, Quit.

The tray only reads: `logs/daily_state.json`, the cached Tradier calendar
(`cache/market_calendar_calendar_2m.json`, refreshed by `main.py` every morning, so holidays and early closes
are handled), and `data/performance.db` (read-only). It never opens `datalake.db`. Its own errors go to
`logs/simple_mode_tray.log`.

```bash
python tools/simple_mode_tray.py --status                      # print state + panels, no GUI
python tools/simple_mode_tray.py --status --at "2026-10-20 11:20"  # evaluate at a given ET time
```

"Errors" in the Today panel counts only option-chain fetches that raised an exception to the collector.
Timeouts and HTTP errors handled inside the Tradier client show up as symbols without data instead.

## Logs

Everything the hidden console would show also goes to `logs/orchestrator_YYYY-MM-DD.log` (FM runs in-process,
so its cycle lines are there). "Open today's log" in the tray opens that file.

## Autofix

Autofix works the same in both modes, including its escalation email (Ben chose to keep it). Fix sessions open
visibly in Windows Terminal even though the scanner itself is hidden (verified 2026-10-19).

Each run records `run_mode` (`simple` or `full`) in `logs/daily_state.json`. The restart instructions in
`autofix/instructions/AUTO_FIX_INSTRUCTIONS.md` read it and restart the same mode:
`wscript scheduled_tasks\start_main_simple.vbs` for simple, `start python main.py` for full.

## Files

| File | Role |
|------|------|
| `tools/simple_mode.py` | `--simple-mode` state + fixed skip list |
| `main.py`, `main_runners.py` | Orchestrator skips; `--simple-mode` flag |
| `strategies/flow_monitor/fm_main.py` | FM cycle/post-market skips via `check_task_disabled()`; also accepts `--simple-mode` |
| `main_ui.py` | `daily_state.json`: `run_mode`, trading-day pinning, restart-safe |
| `scheduled_tasks/start_main_simple.vbs` | Headless launcher |
| `tools/simple_mode_tray.py` | Tray heartbeat + health window |
| `tasks/0014-prd-simple-mode.md`, `tasks/tasks-0014-prd-simple-mode.md` | PRD and task list (local only; `tasks/` is gitignored) |

## Fixes that shipped with it (both modes)

- A mid-day restart (Autofix) no longer wipes `daily_state.json`, so the morning's FM cycles stay in the
  session stats and in `performance.db` (10-13 had recorded 10 of 16 cycles).
- `daily_state.json` belongs to the cycle's trading day, so Friday runs that finish after midnight record
  Friday's FM cycles in `performance.db` instead of an empty Saturday row.
