# Earnings Intelligence Strategy

Finds options that look mispriced ahead of earnings by comparing the market's straddle-implied move with each stock's recent (6-quarter) earnings moves. Maintains the earnings calendar for the KLMN universe (with a date-confirmation layer), captures IV/price snapshots around each event, records what actually happened afterwards, and publishes a daily `earnings_watchlist` of the best setups.

**Full technical reference:** [`docs/earnings_strategy_refactor/EARNINGS_INTELLIGENCE_TECHNICAL_GUIDE.md`](../../docs/earnings_strategy_refactor/EARNINGS_INTELLIGENCE_TECHNICAL_GUIDE.md). It covers the pipeline, signal math, tables, operations, queries, and troubleshooting. This README is only a map.

## Entry points

| When | What runs |
|------|-----------|
| Daily, Step 1.2 (pre-market) | `ei_main.run_daily_pipeline()`: lite date refresh → snapshots → archive → post-earnings calc → expected moves/signals → watchlist → news (the arbitrage step is currently disabled) |
| Fridays, Step 5.3 | `ei_collector.EarningsCollector.collect_weekly_earnings()`: archive, cleanup, full yfinance + Finnhub calendar refresh |
| Weekdays 06:00, own task | `earnings_module.py`: the Earnings Module (below). Runs in both Simple and full mode |

Full mode's 1.2 and 5.3 only run when the full `\!main.py` task is enabled. Simple Mode skips both, which is why the
Earnings Module exists.

```bash
python main.py --earnings-intel
python strategies/earnings_intel/ei_main.py --daily-pipeline --no-interaction
python tools/earnings_confirm.py --list-unconfirmed
```

## Earnings Module (PRD 0015)

A small daily task that keeps the earnings calendar current and starts the Earnings Researcher agent, independent of
`main.py`. Task Scheduler `\!Earnings Module`, weekdays 06:00, runs `scheduled_tasks/start_earnings_module.vbs`
(headless). PRD: `tasks/0015-prd-earnings-module.md` (local only; `tasks/` is gitignored).

Stages, in order. A failed stage is logged and queued for Autofix (`queue_error`), and the later stages still run.

| Stage | What | When |
|-------|------|------|
| (a) Full refresh | `EarningsCollector().collect_weekly_earnings()`, the same code as 5.3 | Only if the last *successful* full refresh is more than 6 days old (or `--force-full-refresh`). A missed day or a failure catches up on the next run. |
| (b) Lite refresh | `run_lite_refresh(spawn_agent=False)`: re-checks unconfirmed rows due within 21 days, writes today's disputes | Every run |
| (c) Spawn | `_spawn_earnings_researcher()` in its own visible window | Disputes or unconfirmed rows due within 14 days, at most once a day, and only if `config.json` `agents.earnings_researcher.enabled` |

It does not run Earnings Intelligence's other sub-steps (snapshots, archive, post-earnings calc, expected moves,
watchlist, news, arbitrage). It skips market holidays with the orchestrator's Tradier check.

```bash
python strategies/earnings_intel/earnings_module.py              # all stages
python strategies/earnings_intel/earnings_module.py --dry-run    # print the plan; writes nothing, spawns nothing
python strategies/earnings_intel/earnings_module.py --refresh-only [--force-full-refresh]
python strategies/earnings_intel/earnings_module.py --lite-only --no-spawn
wscript scheduled_tasks\start_earnings_module.vbs                # headless, as Task Scheduler runs it
```

Files in `logs/`:
- `earnings_module_YYYYMMDD.log`: the run log.
- `earnings_module_state.json`: last successful full refresh (time and counts), last failure, last spawn date, last
  run's per-stage results.
- `earnings_module.lock`: held while a run is in progress. A second copy refuses to start. A lock left by a dead
  process is taken over with a warning.

Don't run the full refresh by hand during market hours: it writes about 780 symbols into `datalake.db` while Flow
Monitor is writing.

**Until PRD 0015 Phase 5:** full mode's 1.2 and 5.3 still exist. If the full task is re-enabled, both run. The lock,
the 6-day rule and the once-a-day spawn rule keep the module from doubling up, but 1.2's own spawn isn't gated by the
module, so the researcher could open twice on such a day.

## Files

| File | Role |
|------|------|
| `earnings_module.py` | Earnings Module: daily task (full refresh if due, lite refresh, researcher spawn) |
| `ei_main.py` | Daily pipeline orchestrator |
| `ei_lite_refresh.py` | Near-term date verification, disputes, Earnings Researcher spawn |
| `ei_collector.py` | Weekly calendar refresh |
| `ei_moves_upcoming.py` | Straddle expected move, signals, alert flag |
| `ei_watchlist.py` | `earnings_watchlist` lifecycle |
| `ei_snapshot_collector.py` | T-7…T+5 snapshots |
| `ei_post_earnings_calc.py` | Post-earnings moves, IV crush, outcomes |
| `ei_arbitrage_scanner.py` | Sector sympathy scanner (not in the daily run) |
| `ei_health_reporter.py` | Health reporting |
| `ei_backfill_*.py` | One-time backfills |

## Other docs

- `docs/EARNINGS_TRADING_STRATEGIES.md`, `docs/EARNINGS_STRADDLE_PLAYBOOK.md`: how the signals are traded (not system docs).
- `../../docs/earnings-scenario-calculator.md`: the scenario calculator tool.
- `migrations/README.md`: schema migration files.
