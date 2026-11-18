#!/usr/bin/env python3
"""
Earnings Module - daily calendar task (PRD 0015, Phase 1).

Why this exists: the Earnings Researcher agent used to start only from inside
orchestrator step 1.2 (Earnings Intelligence), and new calendar rows only came
from the Friday step 5.3 (Earnings Refresh). Simple Mode (PRD 0014) skips both,
so from 2026-10-19 the calendar froze and weekday research stopped. This module
runs those pieces on their own Task Scheduler task (\\!Earnings Module, weekdays
06:00), so earnings work no longer depends on which main.py mode is enabled.

Stages, in order (each one's failure is logged and queued for Autofix; later
stages still run):
  (a) full refresh  - EarningsCollector().collect_weekly_earnings() (old 5.3),
                      only when the last successful one is more than
                      FULL_REFRESH_MAX_AGE_DAYS old, or with --force-full-refresh.
                      A missed day or a failure makes the next run catch up.
  (b) lite refresh  - run_lite_refresh(spawn_agent=False): re-checks unconfirmed
                      rows due within 21 days against yfinance/Finnhub and
                      writes today's disputes.
  [poller hook]     - PRD 0015 Phase 3 (not built yet).
  (c) spawn         - starts the Earnings Researcher when there are disputes or
                      unconfirmed rows due within SPAWN_HORIZON_DAYS, at most
                      once per day.

It deliberately does NOT run Earnings Intelligence's other sub-steps
(snapshots, archive, post-earnings calc, expected moves, watchlist, news,
arbitrage).

Until PRD 0015 Phase 5, full mode's 1.2 and 5.3 still exist. If full mode is
re-enabled, the lock, the 6-day refresh rule and the once-a-day spawn rule
keep a double run harmless (1.2's own spawn is not gated by this module).

Usage:
    python strategies/earnings_intel/earnings_module.py              # all stages
    python strategies/earnings_intel/earnings_module.py --dry-run    # plan only, writes nothing
    python strategies/earnings_intel/earnings_module.py --refresh-only [--force-full-refresh]
    python strategies/earnings_intel/earnings_module.py --lite-only --no-spawn

Files: logs/earnings_module_YYYYMMDD.log, logs/earnings_module_state.json,
logs/earnings_module.lock. Docs: strategies/earnings_intel/README.md.
"""

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime

project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, project_root)
sys.path.insert(0, os.path.join(project_root, 'tools'))

from tools.timezone_utils import now_eastern, eastern_isoformat, eastern_date_string  # noqa: E402
from tools.log_utils import beautiful_log, create_status_box  # noqa: E402

FULL_REFRESH_MAX_AGE_DAYS = 6

LOG_DIR = os.path.join(project_root, 'logs')
STATE_PATH = os.path.join(LOG_DIR, 'earnings_module_state.json')
LOCK_PATH = os.path.join(LOG_DIR, 'earnings_module.lock')
DATALAKE_DB = os.path.join(project_root, 'data', 'datalake.db')
PERFORMANCE_DB = os.path.join(project_root, 'data', 'performance.db')


# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------

def setup_logging():
    """Root logger -> UTF-8 daily file + console.

    beautiful_log() prints to the console itself and writes to the root
    FileHandler directly, so the console StreamHandler only carries plain
    logging.* calls (e.g. the lite refresh's own progress lines).
    """
    os.makedirs(LOG_DIR, exist_ok=True)
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, ValueError):
        pass
    log_path = os.path.join(LOG_DIR, 'earnings_module_{}.log'.format(now_eastern().strftime('%Y%m%d')))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = logging.FileHandler(log_path, encoding='utf-8')
    fh.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(logging.Formatter('%(message)s'))
    root.addHandler(fh)
    root.addHandler(sh)
    return log_path


def _queue(stage, error, extra=None):
    """Queue a non-critical Autofix error. Never raises."""
    try:
        from tools.autofix import queue_error
        context = {'stage': stage, 'error': str(error), 'module': 'earnings_module'}
        if extra:
            context.update(extra)
        queue_error(error_type='earnings_module_{}_failed'.format(stage), context=context, severity='ERROR')
    except Exception as e:  # noqa: BLE001 - reporting must never kill the run
        logging.warning("   Could not queue Autofix error for {}: {}".format(stage, e))


# ---------------------------------------------------------------------------
# Holiday check
# ---------------------------------------------------------------------------

def is_trading_day():
    """Reuse the orchestrator's Tradier-backed check (main_calendar.py).

    Builds the same two attributes main.py's __init__ sets. If Tradier is
    unavailable, the mixin falls back to "every weekday trades".
    """
    from main_calendar import OrchestratorCalendarMixin

    class _Calendar(OrchestratorCalendarMixin):
        def __init__(self):
            self.tradier_client = None
            self.market_calendar_available = False
            try:
                from core.tradier_api import TradierDataClient
                from strategies.flow_monitor.fm_config import FMConfig
                quiet = [logging.getLogger('core.tradier_api'),
                         logging.getLogger('strategies.flow_monitor.fm_config')]
                levels = [lg.level for lg in quiet]
                for lg in quiet:
                    lg.setLevel(logging.CRITICAL)
                try:
                    cache_dir = os.path.join(project_root, 'cache')
                    os.makedirs(cache_dir, exist_ok=True)
                    self.tradier_client = TradierDataClient(FMConfig().config, cache_dir)
                    self.market_calendar_available = True
                finally:
                    for lg, lv in zip(quiet, levels):
                        lg.setLevel(lv)
            except Exception as e:  # noqa: BLE001
                beautiful_log("Market calendar unavailable, using weekday fallback: {}".format(e), 'warning')

        def beautiful_log(self, message, level='info'):
            beautiful_log(message, level)

        def create_status_box(self, title, lines, success=True):
            create_status_box(title, lines, success)

    return _Calendar().is_trading_day()


# ---------------------------------------------------------------------------
# Lock and state
# ---------------------------------------------------------------------------

def _pid_alive(pid):
    """True if a process with this PID exists (Windows and POSIX)."""
    if pid <= 0:
        return False
    if os.name == 'nt':
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
            return True
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def acquire_lock():
    """Take logs/earnings_module.lock. Returns (ok, message)."""
    if os.path.exists(LOCK_PATH):
        try:
            with open(LOCK_PATH, 'r', encoding='utf-8') as f:
                held = json.load(f)
        except (OSError, ValueError):
            held = {}
        pid = int(held.get('pid') or 0)
        if _pid_alive(pid):
            return False, "Another run is in progress (PID {}, started {})".format(pid, held.get('started_at'))
        beautiful_log("Taking over stale lock (PID {} is not running, started {})".format(
            pid, held.get('started_at')), 'warning')
    with open(LOCK_PATH, 'w', encoding='utf-8') as f:
        json.dump({'pid': os.getpid(), 'started_at': eastern_isoformat()}, f)
    return True, "lock taken"


def release_lock():
    try:
        with open(LOCK_PATH, 'r', encoding='utf-8') as f:
            held = json.load(f)
        if int(held.get('pid') or 0) == os.getpid():
            os.remove(LOCK_PATH)
    except (OSError, ValueError):
        pass


def load_state():
    try:
        with open(STATE_PATH, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(state):
    tmp = STATE_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, STATE_PATH)


def full_refresh_age_days(state):
    """Days since the last successful full refresh, or None if never recorded."""
    last = (state.get('last_full_refresh') or {}).get('finished_at')
    if not last:
        return None
    try:
        then = datetime.fromisoformat(last)
        return (now_eastern() - then).total_seconds() / 86400.0
    except (ValueError, TypeError):
        return None


# ---------------------------------------------------------------------------
# Stages
# ---------------------------------------------------------------------------

def stage_full_refresh(state, force, dry_run):
    age = full_refresh_age_days(state)
    due = force or age is None or age > FULL_REFRESH_MAX_AGE_DAYS
    age_txt = 'never recorded' if age is None else '{:.1f} days ago'.format(age)
    if not due:
        beautiful_log("Full refresh: not due (last success {}, rule > {} days)".format(
            age_txt, FULL_REFRESH_MAX_AGE_DAYS))
        return {'success': True, 'ran': False, 'reason': 'not_due', 'last_age_days': age}
    if dry_run:
        beautiful_log("Full refresh: WOULD RUN (last success {}{})".format(age_txt, ', forced' if force else ''))
        return {'success': True, 'ran': False, 'reason': 'dry_run', 'last_age_days': age}

    beautiful_log("Full refresh: running (last success {}{})".format(age_txt, ', forced' if force else ''), 'phase')
    start = time.time()
    try:
        from strategies.earnings_intel.ei_collector import EarningsCollector
        result = EarningsCollector().collect_weekly_earnings()
    except Exception as e:  # noqa: BLE001
        result = {'success': False, 'failure_reason': str(e)}
    duration = time.time() - start
    summary = {
        'success': bool(result.get('success')),
        'ran': True,
        'duration_seconds': round(duration, 1),
        'earnings_found': result.get('earnings_found', 0),
        'events_archived': result.get('events_archived', 0),
        'records_cleaned': result.get('records_cleaned', 0),
        'upcoming_count': result.get('upcoming_count', 0),
        'errors': result.get('errors', 0),
    }
    if summary['success']:
        state['last_full_refresh'] = dict(summary, finished_at=eastern_isoformat())
        save_state(state)
        beautiful_log("Full refresh: done in {:.0f}s, {} found, {} archived, {} cleaned, {} upcoming".format(
            duration, summary['earnings_found'], summary['events_archived'],
            summary['records_cleaned'], summary['upcoming_count']), 'success')
    else:
        reason = result.get('failure_reason', 'collector returned success=False')
        summary['failure_reason'] = reason
        state['last_full_refresh_failure'] = {'at': eastern_isoformat(), 'reason': str(reason)[:300]}
        save_state(state)
        beautiful_log("Full refresh FAILED after {:.0f}s: {}".format(duration, reason), 'error')
        _queue('full_refresh', reason, {'duration_seconds': round(duration, 1)})
    return summary


def stage_lite_refresh(dry_run):
    if dry_run:
        from strategies.earnings_intel.ei_lite_refresh import _count_due_unconfirmed
        due = _count_due_unconfirmed(DATALAKE_DB, eastern_date_string())
        beautiful_log("Lite refresh: WOULD RUN (unconfirmed rows due within 14d right now: {})".format(due))
        return {'success': True, 'ran': False, 'reason': 'dry_run', 'disputes_flagged': None,
                'due_unconfirmed': due}

    beautiful_log("Lite refresh: running", 'phase')
    try:
        from strategies.earnings_intel.ei_lite_refresh import run_lite_refresh
        result = run_lite_refresh(db_path=DATALAKE_DB, perf_db_path=PERFORMANCE_DB, spawn_agent=False)
    except Exception as e:  # noqa: BLE001
        result = {'success': False, 'failure_reason': str(e)}
    summary = {
        'success': bool(result.get('success')),
        'ran': True,
        'symbols_checked': result.get('symbols_checked', 0),
        'dates_updated': result.get('dates_updated', 0),
        'disputes_flagged': result.get('disputes_flagged', 0),
        'duration_seconds': round(result.get('duration_seconds', 0) or 0, 1),
    }
    if summary['success']:
        beautiful_log("Lite refresh: {} checked, {} dates updated, {} disputes".format(
            summary['symbols_checked'], summary['dates_updated'], summary['disputes_flagged']), 'success')
    else:
        reason = result.get('failure_reason', 'run_lite_refresh returned success=False')
        summary['failure_reason'] = reason
        beautiful_log("Lite refresh FAILED: {}".format(reason), 'error')
        _queue('lite_refresh', reason)
    return summary


def stage_poller(dry_run):
    """PRD 0015 Phase 3 hook point: the private poller is called here once built."""
    return {'success': True, 'ran': False, 'reason': 'not_built'}


def stage_spawn(state, lite, dry_run):
    from strategies.earnings_intel.ei_lite_refresh import (
        _count_due_unconfirmed, _spawn_earnings_researcher, SPAWN_HORIZON_DAYS)
    today = eastern_date_string()
    due = _count_due_unconfirmed(DATALAKE_DB, today)
    disputes = lite.get('disputes_flagged') or 0
    base = {'due_unconfirmed': due, 'disputes': disputes}

    if state.get('last_spawn_date') == today:
        beautiful_log("Spawn: already started the researcher today ({}), skipping".format(
            state.get('last_spawn_at')))
        return dict(base, success=True, spawned=False, reason='already_today')
    if not (disputes or due):
        beautiful_log("Spawn: nothing to research (0 disputes, 0 unconfirmed due within {}d)".format(
            SPAWN_HORIZON_DAYS))
        return dict(base, success=True, spawned=False, reason='empty_queue')
    if dry_run:
        beautiful_log("Spawn: WOULD START the researcher ({} disputes, {} unconfirmed due within {}d)".format(
            disputes, due, SPAWN_HORIZON_DAYS))
        return dict(base, success=True, spawned=False, reason='dry_run')

    try:
        from tools.agent_toggle import is_agent_enabled
        if not is_agent_enabled('earnings_researcher'):
            beautiful_log("Spawn: researcher disabled in config.json (agents.earnings_researcher)", 'warning')
            return dict(base, success=True, spawned=False, reason='disabled')
        _spawn_earnings_researcher(disputes, due)
    except Exception as e:  # noqa: BLE001
        beautiful_log("Spawn FAILED: {}".format(e), 'error')
        _queue('spawn', e)
        return dict(base, success=False, spawned=False, reason=str(e))
    state['last_spawn_date'] = today
    state['last_spawn_at'] = eastern_isoformat()
    save_state(state)
    beautiful_log("Spawn: researcher started ({} disputes, {} unconfirmed due within {}d)".format(
        disputes, due, SPAWN_HORIZON_DAYS), 'success')
    return dict(base, success=True, spawned=True)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description="Earnings Module (PRD 0015): full refresh if due, lite refresh, researcher spawn.")
    only = p.add_mutually_exclusive_group()
    only.add_argument('--refresh-only', action='store_true', help='Run only stage (a), the full refresh (if due).')
    only.add_argument('--lite-only', action='store_true', help='Run only stage (b), the lite refresh.')
    p.add_argument('--no-spawn', action='store_true', help='Skip stage (c), never start the researcher.')
    p.add_argument('--force-full-refresh', action='store_true',
                   help='Run the full refresh even if the last one is recent.')
    p.add_argument('--dry-run', action='store_true',
                   help='Print what each stage would do. Writes nothing, spawns nothing, ignores the holiday check.')
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    log_path = setup_logging()
    started = time.time()
    beautiful_log("EARNINGS MODULE (PRD 0015){} - log: {}".format(' - DRY RUN' if args.dry_run else '', log_path),
                  'phase')

    if not args.dry_run and not is_trading_day():
        beautiful_log("Not a trading day - exiting")
        return 0

    if not args.dry_run:
        ok, msg = acquire_lock()
        if not ok:
            beautiful_log("Refusing to start: {}".format(msg), 'warning')
            return 1

    results = {}
    try:
        state = load_state()
        run_full = not args.lite_only
        run_lite = not args.refresh_only
        run_spawn = run_lite and not args.no_spawn

        if run_full:
            results['full_refresh'] = stage_full_refresh(state, args.force_full_refresh, args.dry_run)
        if run_lite:
            results['lite_refresh'] = stage_lite_refresh(args.dry_run)
            results['poller'] = stage_poller(args.dry_run)
        if run_spawn:
            results['spawn'] = stage_spawn(state, results['lite_refresh'], args.dry_run)

        if not args.dry_run:
            state['last_run'] = {'finished_at': eastern_isoformat(),
                                 'duration_seconds': round(time.time() - started, 1),
                                 'results': results}
            save_state(state)
    except Exception as e:  # noqa: BLE001 - last-resort guard; stages catch their own
        beautiful_log("Earnings module crashed: {}".format(e), 'error')
        _queue('module', e)
        results['module'] = {'success': False, 'error': str(e)}
    finally:
        if not args.dry_run:
            release_lock()

    all_ok = all(r.get('success') for r in results.values())
    lines = []
    for name, r in results.items():
        bits = ['{}={}'.format(k, v) for k, v in r.items() if k not in ('success',)]
        lines.append('{}: {} ({})'.format(name, 'ok' if r.get('success') else 'FAILED', ', '.join(bits)[:90]))
    lines.append('Duration: {:.0f}s'.format(time.time() - started))
    create_status_box('EARNINGS MODULE {}'.format('COMPLETE' if all_ok else 'FINISHED WITH ERRORS'), lines,
                      success=all_ok)
    return 0 if all_ok else 1


if __name__ == '__main__':
    sys.exit(main())
