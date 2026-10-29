"""Ticket P3.1 - download SPY + QQQ 1-minute bars for the S2 backtest (2016-01-04 -> END), and QA the cache.

Subcommands
  plan  offline, builds no client, writes nothing: END (computed, NOT frozen), the request items, the estimate.
  run   the ONLY network step of Phase 3. Bars endpoint only, through ofl.alpaca_client.AlpacaClient.paginate
        (feed=sip / asof=- forced by the client; `adjustment` stated explicitly on every item).
  qa    offline, from the cache only: writes data/s2/qa.json. No strategy logic.

Binding rules (docs/phase3_plan.md card P3.1 + "API budget and STOP rules", docs/decisions.md):
  D-Q52  the bars are downloaded twice: adjustment=raw and adjustment=all.
  D-Q54  QA lists the instrument-days missing any bar S2 needs (t-1 15:59; t 15:29, 15:30, 15:59).
  D-Q58  END = the last NYSE trading day strictly before the download date (America/New_York), frozen ONCE in
         data/s2/run_config.json and never changed.
  D-Q37  every returned bar is kept, extended hours included; D-Q23 research only.
  Budget: hard caps 1,200 requests and 2,700 s, CUMULATIVE over all invocations (data/s2/run_state.json, an
  append-only per-invocation history). The caps can be lowered from the command line, never raised. The run STOPS on
  401/403, on the FIRST 429 (no retry sleep), on RetriesExhausted and on any other error. One connection, sequential.

Imports ofl.* only (spike/phase1_spike.py is NOT imported).
Run: .venv\\Scripts\\python.exe -B tools\\download_s2_bars.py plan | run | qa
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ofl import alpaca_client as ac                                        # noqa: E402
from ofl.alpaca_client import AlpacaClient, ApiError, AuthError, RetriesExhausted, scrub   # noqa: E402
from ofl.calendar_nyse import EARLY, is_holiday, load_calendar              # noqa: E402
from ofl.config import ET, atomic_write_parquet, atomic_write_text          # noqa: E402

# ----------------------------------------------------------------------------------------------- constants
DATA_DIR = ROOT / "data" / "s2"
DAILY_PATH = ROOT / "data" / "orbsip" / "daily" / "daily_raw_spy_qqq.parquet"

START = date(2016, 1, 4)
SYMBOLS = ("SPY", "QQQ")
ADJUSTMENTS = ("raw", "all")
TIMEFRAME = "1Min"
LIMIT = 10000                      # bars endpoint maximum; "total number of data points, not per symbol" (docs)
MAX_REQUESTS = 1200                # hard caps, phase3_plan.md "API budget and STOP rules"
MAX_SECONDS = 2700                 # 45 minutes
# ASSUMPTION: the plan's own estimate - about 800 bars (04:00-20:00 extended hours) per symbol-day.
BARS_PER_SYMBOL_DAY = 800
SECONDS_PER_PAGE = 1.29            # measured in the Phase 1 spike (phase3_plan.md)
PLAN_REQUESTS = 870                # phase3_plan.md: "~ 870 requests"

CONFIG_KEYS = frozenset({"start", "end", "symbols", "adjustments", "timeframe", "created_utc", "code_sha256"})
CLIENT_TIMEOUT_S = 120

REG_OPEN = 9 * 60 + 30             # 09:30 as minute-of-day
REG_LAST = 15 * 60 + 59            # 15:59
EARLY_LAST = 12 * 60 + 59          # 12:59
D_Q54_NEEDS = (("t_1529", 15 * 60 + 29), ("t_1530", 15 * 60 + 30), ("t_1559", 15 * 60 + 59))
DIV_STEP = 0.0005                  # 0.05 %: candidate ex-dividend date
SPLIT_STEP = 0.05                  # 5 %: possible split
MAX_MINUTES_LISTED = 60


class ConfigConflict(RuntimeError):
    """data/s2/run_config.json exists with content that does not match the frozen design."""


class StateError(RuntimeError):
    """data/s2/run_state.json exists but cannot be read: the cumulative budget would be unknown."""


class StopRun(Exception):
    def __init__(self, kind, reason):
        self.kind = kind
        self.reason = reason
        super().__init__(reason)


class HaltRun(BaseException):
    """Raised by the transport guard. A BaseException so the client's `except Exception` retry handling cannot swallow
    it: no retry, no sleep, the run stops at once."""

    def __init__(self, kind, reason):
        self.kind = kind
        self.reason = reason
        super().__init__(reason)


# ------------------------------------------------------------------------------------------------- calendar
def is_trading_day(d, cal):
    return d.weekday() < 5 and not is_holiday(d, cal)


def trading_days(first, last, cal):
    out, d = [], first
    while d <= last:
        if is_trading_day(d, cal):
            out.append(d)
        d += timedelta(days=1)
    return out


def compute_end(today, cal=None):
    """D-Q58: the last NYSE trading day STRICTLY before `today` (a date in America/New_York): weekday, not a holiday.
    Early-close days are trading days."""
    cal = load_calendar() if cal is None else cal
    d = today - timedelta(days=1)
    while not is_trading_day(d, cal):
        d -= timedelta(days=1)
    return d


def today_et(now=None):
    now = now or datetime.now(timezone.utc)
    return now.astimezone(ET).date()


def _et_ns(d, h, m, s):
    return int(datetime(d.year, d.month, d.day, h, m, s, tzinfo=ET).timestamp()) * 10 ** 9


# ----------------------------------------------------------------------------------------------- run_config
def code_sha256():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def config_path(data_dir):
    return Path(data_dir) / "run_config.json"


def _check_config(cfg, cal):
    if not isinstance(cfg, dict) or set(cfg) != CONFIG_KEYS:
        raise ConfigConflict("run_config.json has unexpected keys: %s" % (sorted(cfg) if isinstance(cfg, dict) else cfg))
    fixed = {"start": START.isoformat(), "symbols": list(SYMBOLS), "adjustments": list(ADJUSTMENTS),
             "timeframe": TIMEFRAME}
    for k, v in fixed.items():
        if cfg[k] != v:
            raise ConfigConflict("run_config.json: %s is %r, expected %r" % (k, cfg[k], v))
    try:
        end = date.fromisoformat(cfg["end"])
        created = datetime.fromisoformat(cfg["created_utc"])
        if created.tzinfo is None:
            raise ValueError("created_utc has no timezone")
        want = compute_end(today_et(created), cal)
    except (ValueError, TypeError) as e:
        raise ConfigConflict("run_config.json: unreadable end/created_utc (%s)" % e)
    if end != want:
        raise ConfigConflict("run_config.json: end %s is not the last NYSE trading day before its creation date "
                             "(%s)" % (end, want))
    if not isinstance(cfg["code_sha256"], str) or not cfg["code_sha256"]:
        raise ConfigConflict("run_config.json: code_sha256 missing")
    return cfg


def ensure_run_config(data_dir, today=None, wallclock=None, cal=None):
    """Create data/s2/run_config.json ONCE (atomically) or return the existing one. An existing file is never
    rewritten; content that does not match the frozen design raises ConfigConflict."""
    path = config_path(data_dir)
    cal = load_calendar() if cal is None else cal
    if path.exists():
        try:
            cfg = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as e:
            raise ConfigConflict("run_config.json is not valid JSON: %s" % e)
        return _check_config(cfg, cal)
    now = (wallclock or (lambda: datetime.now(timezone.utc)))()
    day = today if today is not None else today_et(now)
    cfg = {"start": START.isoformat(), "end": compute_end(day, cal).isoformat(), "symbols": list(SYMBOLS),
           "adjustments": list(ADJUSTMENTS), "timeframe": TIMEFRAME, "created_utc": now.isoformat(),
           "code_sha256": code_sha256()}
    atomic_write_text(path, json.dumps(cfg, indent=1))
    return cfg


# ----------------------------------------------------------------------------------------------------- items
@dataclass(frozen=True)
class Item:
    id: str
    adjustment: str
    month: str
    first_day: date
    last_day: date
    start_et: str
    end_et: str
    start_ns: int
    end_ns: int
    params: dict
    trading_days: int
    est_pages: int


def _month_iter(first, last):
    y, m = first.year, first.month
    while (y, m) <= (last.year, last.month):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def build_items(start, end, symbols=SYMBOLS, adjustments=ADJUSTMENTS, cal=None, bars_per_day=BARS_PER_SYMBOL_DAY):
    """One item per (adjustment, calendar month): multi-symbol, timeframe 1Min, adjustment explicit,
    start = first day 00:00:00 ET (or START), end = last day 23:59:59 ET (or END), limit 10000, sort asc."""
    cal = load_calendar() if cal is None else cal
    items = []
    for adj in adjustments:
        for y, m in _month_iter(start, end):
            first = max(date(y, m, 1), start)
            nxt = date(y + 1, 1, 1) if m == 12 else date(y, m + 1, 1)
            last = min(nxt - timedelta(days=1), end)
            s_dt = datetime(first.year, first.month, first.day, 0, 0, 0, tzinfo=ET)
            e_dt = datetime(last.year, last.month, last.day, 23, 59, 59, tzinfo=ET)
            ndays = len(trading_days(first, last, cal))
            if ndays == 0:
                raise ValueError("%s/%04d-%02d contains no NYSE trading day inside START..END" % (adj, y, m))
            est = max(1, math.ceil(ndays * len(symbols) * bars_per_day / LIMIT))
            params = {"symbols": ",".join(symbols), "timeframe": TIMEFRAME, "adjustment": adj,
                      "start": s_dt.isoformat(), "end": e_dt.isoformat(), "limit": LIMIT, "sort": "asc"}
            items.append(Item("%s/%04d-%02d" % (adj, y, m), adj, "%04d-%02d" % (y, m), first, last,
                              s_dt.isoformat(), e_dt.isoformat(), _et_ns(first, 0, 0, 0), _et_ns(last, 23, 59, 59),
                              params, ndays, est))
    return items


def estimate(items, symbols=SYMBOLS, bars_per_day=BARS_PER_SYMBOL_DAY):
    """(per-month-rounded-up pages, plan-formula pages = all symbol-day bars of ALL items / 10,000, total bars)."""
    ceil_total = sum(i.est_pages for i in items)
    bars = sum(i.trading_days for i in items) * len(symbols) * bars_per_day
    return ceil_total, bars / LIMIT, bars


# ---------------------------------------------------------------------------------------------------- cache
def bars_dir(data_dir):
    return Path(data_dir) / "bars"


def parquet_path(data_dir, item):
    return bars_dir(data_dir) / item.adjustment / (item.month + ".parquet")


def meta_path(data_dir, item):
    return bars_dir(data_dir) / item.adjustment / (item.month + ".meta.json")


def is_done(data_dir, item):
    """Done marker = a readable meta JSON, status ok, same request params, and the parquet exists with the row count
    the meta states. A parquet without its meta (or the reverse) is NOT done."""
    mp, pp = meta_path(data_dir, item), parquet_path(data_dir, item)
    if not mp.is_file() or not pp.is_file():
        return False
    try:
        meta = json.loads(mp.read_text(encoding="utf-8"))
        return (meta.get("status") == "ok" and meta.get("params") == item.params
                and pq.ParquetFile(pp).metadata.num_rows == meta.get("rows"))
    except Exception:
        return False


BAR_DTYPES = {"symbol": object, "t_ns": "int64", "o": "float64", "h": "float64", "l": "float64", "c": "float64",
              "v": "int64", "n": "int64", "vw": "float64"}


def parse_ts_ns(values):
    """RFC-3339 strings (any mix of fractional digits) -> int64 nanoseconds since the epoch."""
    values = list(values)
    if not values:
        return np.zeros(0, dtype=np.int64)
    s = pd.to_datetime(pd.Series(values), utc=True, format="ISO8601")
    return s.dt.tz_convert(None).to_numpy().astype("datetime64[ns]").astype("int64")


def empty_bars():
    return pd.DataFrame({k: pd.Series([], dtype=v) for k, v in BAR_DTYPES.items()})


def normalize_page(page, symbols=SYMBOLS):
    """One bars page {"bars": {SYM: [{t,o,h,l,c,v,n,vw}]}, "next_page_token"} -> DataFrame. Every field is required
    (docs: all required); a missing field or an unexpected shape raises, so the run stops instead of filling."""
    if not isinstance(page, dict) or not isinstance(page.get("bars"), dict):
        raise ValueError("unexpected bars page shape: keys %s" % (sorted(page) if isinstance(page, dict) else type(page)))
    rows = []
    for sym, lst in page["bars"].items():
        if sym not in symbols:
            raise ValueError("unexpected symbol %r in a bars page" % sym)
        for b in lst or []:
            rows.append((sym, b["t"], b["o"], b["h"], b["l"], b["c"], b["v"], b["n"], b["vw"]))
    if not rows:
        return empty_bars()
    df = pd.DataFrame(rows, columns=list(BAR_DTYPES))
    nulls = df.drop(columns=["symbol"]).isna().any()
    if bool(nulls.any()):
        raise ValueError("null/NaN value in field(s) %s of a bar (treated like a missing field)" % (
            [{"t_ns": "t"}.get(c, c) for c in nulls.index[nulls]]))
    df["t_ns"] = parse_ts_ns(df["t_ns"])
    df = df.astype(BAR_DTYPES)
    fl = df[["o", "h", "l", "c", "vw"]].to_numpy(dtype="float64")
    if not bool(np.isfinite(fl).all()):
        raise ValueError("non-finite price/vwap value in a bar (treated like a missing field)")
    return df


def check_item_frame(df, item):
    """ASSUMPTION: bars outside the requested window, duplicate (symbol, minute) rows and unsorted bars within a symbol
    mean a paging/response problem; the item is not saved and the run stops."""
    if len(df) == 0:
        return
    if bool(((df["t_ns"] < item.start_ns) | (df["t_ns"] > item.end_ns)).any()):
        raise ValueError("bars outside the requested window in %s" % item.id)
    if bool(df.duplicated(["symbol", "t_ns"]).any()):
        raise ValueError("duplicate (symbol, minute) bars in %s" % item.id)
    for sym, g in df.groupby("symbol", sort=False):
        if not g["t_ns"].is_monotonic_increasing:
            raise ValueError("bars of %s not in ascending time order in %s" % (sym, item.id))


def rows_per_symbol_day(df):
    """{symbol: {"rows", "days", "mean", "min", "max"}}: bars per symbol and per ET calendar day with any bar."""
    out = {}
    if len(df) == 0:
        return out
    day, _ = _frame_index(df)
    for sym in sorted(df["symbol"].unique()):
        d = day[(df["symbol"] == sym).to_numpy()]
        _, counts = np.unique(d, return_counts=True)
        out[sym] = {"rows": int(len(d)), "days": int(len(counts)), "mean": round(float(counts.mean()), 2),
                    "min": int(counts.min()), "max": int(counts.max())}
    return out


def store_item(data_dir, item, df, pages, requests, nbytes, seconds, aborted_earlier, wallclock=None):
    """Parquet first (atomic), meta JSON LAST (atomic) = the done marker."""
    atomic_write_parquet(df, parquet_path(data_dir, item))
    per_symbol = {}
    for sym, g in df.groupby("symbol", sort=True):
        per_symbol[sym] = {"rows": int(len(g)), "first_t_ns": int(g["t_ns"].min()), "last_t_ns": int(g["t_ns"].max())}
    meta = {"status": "ok", "id": item.id, "adjustment": item.adjustment, "month": item.month,
            "url": ac.BARS_URL, "params": item.params, "pages": pages, "requests": requests,
            "requests_aborted_earlier": aborted_earlier, "requests_incl_aborted_earlier": requests + aborted_earlier,
            "seconds": round(seconds, 3), "bytes_received": nbytes, "rows": int(len(df)),
            "rows_per_symbol": {s: v["rows"] for s, v in per_symbol.items()},
            "per_symbol": per_symbol, "rows_per_symbol_day": rows_per_symbol_day(df),
            "first_t_ns": int(df["t_ns"].min()) if len(df) else None,
            "last_t_ns": int(df["t_ns"].max()) if len(df) else None,
            "cached_file": item.adjustment + "/" + item.month + ".parquet",
            "created_utc": (wallclock or (lambda: datetime.now(timezone.utc)))().isoformat()}
    atomic_write_text(meta_path(data_dir, item), json.dumps(meta, indent=1))
    return meta


# ---------------------------------------------------------------------------------------------- transport guard
class TransportGuard:
    """Wraps the transport handed to AlpacaClient. Counts every HTTP attempt BEFORE it is made (so an attempt that is
    interrupted, times out or raises is still counted), refuses attempts beyond the request cap or after the
    deadline, and halts on the FIRST HTTP 429 without letting the client see it (so its retry sleep never happens)."""

    def __init__(self, inner, clock=time.monotonic):
        self.inner = inner
        self.clock = clock
        self.attempts = 0
        self.bytes = 0
        self.n429 = 0
        self.statuses = Counter()
        self.max_attempts = None
        self.deadline = None
        self.halt = None
        self._lock = threading.Lock()

    def __call__(self, method, url, headers, timeout):
        with self._lock:
            if self.halt is None:
                if self.max_attempts is not None and self.attempts >= self.max_attempts:
                    self.halt = HaltRun("budget_requests", "request cap reached: no HTTP attempt allowed beyond the "
                                                           "cumulative cap")
                elif self.deadline is not None and self.clock() >= self.deadline:
                    self.halt = HaltRun("budget_time", "wall-time cap reached: no HTTP attempt allowed after the "
                                                       "cumulative deadline")
            if self.halt is not None:
                raise HaltRun(self.halt.kind, self.halt.reason)
            self.attempts += 1
        try:
            res = self.inner(method, url, headers, timeout)
        except BaseException:                                        # the attempt stays counted
            with self._lock:
                self.statuses["error"] += 1
            raise
        status = res[0]
        with self._lock:
            self.statuses[str(status)] += 1
            self.bytes += len(res[2] or b"")
            if status == 429:
                self.n429 += 1
                if self.halt is None:
                    self.halt = HaltRun("rate_limited", "HTTP 429 received: stopped at once, no retry wait")
        if status == 429:
            raise HaltRun(self.halt.kind, self.halt.reason)
        return res


# ----------------------------------------------------------------------------------------------- run state
def state_path(data_dir):
    return Path(data_dir) / "run_state.json"


def load_run_state(data_dir):
    """{"history": [...]}. A missing file = no earlier invocation. An unreadable file RAISES: silently starting from
    zero would reset the cumulative budget."""
    p = state_path(data_dir)
    if not p.is_file():
        return {"history": []}
    try:
        st = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(st, dict) or not isinstance(st.get("history"), list):
            raise ValueError("no history list")
        for h in st["history"]:
            float(h["requests"]), float(h["seconds"])
    except (ValueError, KeyError, TypeError) as e:
        raise StateError("run_state.json is unreadable (%s): the cumulative budget is unknown; fix or inspect it by "
                         "hand, the tool will not start from zero" % e)
    return st


def spent(history):
    return (sum(int(h["requests"]) for h in history), sum(float(h["seconds"]) for h in history))


class Runner:
    def __init__(self, data_dir, items, guard, make_client, clock=time.monotonic, wallclock=None,
                 max_requests=MAX_REQUESTS, max_seconds=MAX_SECONDS, max_items=None, out=print):
        self.data_dir = Path(data_dir)
        self.items = items
        self.guard = guard
        self.make_client = make_client
        self.client = None
        self.clock = clock
        self.wallclock = wallclock or (lambda: datetime.now(timezone.utc))
        self.max_requests = min(int(max_requests), MAX_REQUESTS)       # caps can be lowered, never raised
        self.max_seconds = min(float(max_seconds), MAX_SECONDS)
        self.max_items = max_items
        self.out = out
        prev = load_run_state(self.data_dir)
        self.history = list(prev["history"])
        self.prior_requests, self.prior_seconds = spent(self.history)
        self.aborted_before = Counter()
        for h in self.history:
            for ab in h.get("aborted_items") or []:
                self.aborted_before[ab["id"]] += int(ab["requests"])
        self.t0 = None
        self.start_wall = None
        self.fetched, self.skipped, self.aborted = [], [], []
        self.fetch_stats = []
        self.stop = None
        self.status = "running"

    # -- budget -------------------------------------------------------------------------------------
    def _check_budget(self):
        if self.prior_requests + self.guard.attempts >= self.max_requests:
            raise StopRun("budget_requests", "request cap reached: %d requests in total (cap %d, %d from earlier "
                                             "invocations)" % (self.prior_requests + self.guard.attempts,
                                                               self.max_requests, self.prior_requests))
        used = self.prior_seconds + (self.clock() - self.t0)
        if used >= self.max_seconds:
            raise StopRun("budget_time", "wall-time cap reached: %.0f s in total (cap %d s, %.0f s from earlier "
                                         "invocations)" % (used, self.max_seconds, self.prior_seconds))

    # -- state ----------------------------------------------------------------------------------------
    def _entry(self):
        return {"invocation": len(self.history) + 1, "start_utc": self.start_wall,
                "end_utc": self.wallclock().isoformat(), "status": self.status,
                "stop_kind": self.stop.kind if self.stop else None,
                "stop_reason": self.stop.reason if self.stop else None,
                "requests": self.guard.attempts, "seconds": round(self.clock() - self.t0, 3),
                "http_statuses": dict(self.guard.statuses), "n429": self.guard.n429,
                "bytes_received": self.guard.bytes,
                "caps": {"max_requests": self.max_requests, "max_seconds": self.max_seconds},
                "max_items": self.max_items, "items_fetched": list(self.fetched),
                "items_skipped_cached": len(self.skipped), "aborted_items": list(self.aborted)}

    def _save_state(self):
        hist = self.history + [self._entry()]
        r, s = spent(hist)
        cum = {"requests": r, "seconds": round(s, 3), "invocations": len(hist),
               "caps": {"max_requests": MAX_REQUESTS, "max_seconds": MAX_SECONDS}}
        atomic_write_text(state_path(self.data_dir), json.dumps({"history": hist, "cumulative": cum}, indent=1))

    # -- one item ---------------------------------------------------------------------------------------
    def _fetch_item(self, item):
        if self.client is None:
            self.client = self.make_client(self.guard)
        t0 = self.clock()
        r0, b0 = self.guard.attempts, self.guard.bytes
        frames, pages = [], 0
        for page in self.client.paginate(ac.BARS_URL, item.params):
            pages += 1
            frames.append(normalize_page(page))
            self._save_state()                                    # attempts so far are on disk after every page
        df = pd.concat(frames, ignore_index=True) if frames else empty_bars()
        if len(df) == 0:
            df = empty_bars()
        if len(df) == 0 and item.trading_days > 0:
            raise StopRun("empty_response", "%s: the response has zero bars but the window contains %d NYSE trading "
                                            "day(s); not saved" % (item.id, item.trading_days))
        check_item_frame(df, item)
        return df, pages, self.guard.attempts - r0, self.guard.bytes - b0, self.clock() - t0

    def _process(self, item):
        """Fetch and store one item; returns None, or the StopRun that ended it. A partial item is never saved.
        Ctrl-C / any BaseException: the in-flight attempts are accounted, the state is saved, then it propagates."""
        r0 = self.guard.attempts
        stop = None
        try:
            df, pages, nreq, nbytes, secs = self._fetch_item(item)
            meta = store_item(self.data_dir, item, df, pages, nreq, nbytes, secs,
                              int(self.aborted_before.get(item.id, 0)), self.wallclock)
            self.fetched.append(item.id)
            self.fetch_stats.append((item.id, pages, meta["rows_per_symbol_day"]))
            self.out("fetch  %-12s pages=%d requests=%d rows=%d %.1fs" % (item.id, pages, nreq, meta["rows"], secs))
            for sym, v in meta["rows_per_symbol_day"].items():
                self.out("       %-3s rows=%d days=%d rows/day mean=%.1f min=%d max=%d" % (
                    sym, v["rows"], v["days"], v["mean"], v["min"], v["max"]))
            self._save_state()
            return None
        except HaltRun as e:
            stop = StopRun(e.kind, "%s (during %s)" % (e.reason, item.id))
        except StopRun as e:
            stop = e
        except AuthError as e:
            stop = StopRun("auth", "HTTP %s on %s: %s" % (e.status, item.id, e.message))
        except RetriesExhausted as e:
            stop = StopRun("retries_exhausted", "RetriesExhausted on %s: %s" % (item.id, e))
        except ApiError as e:
            stop = StopRun("api_error", "ApiError on %s: %s" % (item.id, e))
        except Exception as e:
            stop = StopRun("error", "%s on %s: %s" % (type(e).__name__, item.id, scrub(e)[:300]))
        except BaseException as e:                               # KeyboardInterrupt, SystemExit, ...
            self._note_abort(item, r0)
            self.stop = StopRun("interrupted", "%s during %s" % (type(e).__name__, item.id))
            self.status = "interrupted"
            self._save_state()
            raise
        self._note_abort(item, r0)
        return stop

    def _note_abort(self, item, r0):
        n = self.guard.attempts - r0
        if n > 0:
            self.aborted.append({"id": item.id, "requests": n})

    # -- loop -------------------------------------------------------------------------------------------
    def run(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.t0 = self.clock()
        self.start_wall = self.wallclock().isoformat()
        self.guard.clock = self.clock
        self.guard.max_attempts = max(0, self.max_requests - self.prior_requests)
        self.guard.deadline = self.t0 + max(0.0, self.max_seconds - self.prior_seconds)
        self._save_state()
        todo = []
        for it in self.items:
            if is_done(self.data_dir, it):
                self.skipped.append(it.id)
            else:
                todo.append(it)
        self.out("items: %d total, %d cached (skipped), %d to fetch; budget used before this run: %d requests, "
                 "%.0f s (caps %d / %d s)" % (len(self.items), len(self.skipped), len(todo), self.prior_requests,
                                              self.prior_seconds, self.max_requests, self.max_seconds))
        stop = None
        done_now = 0
        for it in todo:
            if self.max_items is not None and done_now >= self.max_items:
                self.status = "limited"
                break
            try:
                self._check_budget()
            except StopRun as e:
                stop = e
                break
            stop = self._process(it)
            if stop is not None:
                break
            done_now += 1
        else:
            self.status = "complete"
        if stop is not None:
            self.stop = stop
            self.status = "stopped"
            self.out("STOP [%s] %s" % (stop.kind, stop.reason))
        self._save_state()
        if self.fetch_stats:
            self.out("fetched this run (pages; rows per symbol / per symbol-day mean [min..max]):")
            for iid, pages, rsd in self.fetch_stats:
                self.out("  %-12s pages=%d  %s" % (iid, pages, "; ".join(
                    "%s rows=%d mean/day=%.1f [%d..%d]" % (sym, v["rows"], v["mean"], v["min"], v["max"])
                    for sym, v in rsd.items())))
        r, s = spent(self.history + [self._entry()])
        self.out("status=%s; this run: %d requests, %.0f s; cumulative: %d / %d requests, %.0f / %d s" % (
            self.status, self.guard.attempts, self.clock() - self.t0, r, MAX_REQUESTS, s, MAX_SECONDS))
        return 1 if stop is not None else 0


class SelectionError(ValueError):
    """Bad `--only` list."""


def select_items(items, only=None):
    """All items, or exactly the `--only` ones in the given order. Unknown or duplicate ids raise SelectionError."""
    if only is None:
        return items
    by_id = {i.id: i for i in items}
    out, seen = [], set()
    for iid in only:
        if iid in seen:
            raise SelectionError("duplicate item %r in --only" % iid)
        if iid not in by_id:
            raise SelectionError("unknown item %r (expected <raw|all>/<YYYY-MM> inside START..END)" % iid)
        seen.add(iid)
        out.append(by_id[iid])
    return out


def run_download(data_dir=DATA_DIR, transport=None, client_kw=None, today=None, clock=time.monotonic,
                 wallclock=None, max_requests=MAX_REQUESTS, max_seconds=MAX_SECONDS, max_items=None, out=print,
                 cal=None, only=None):
    """The `run` subcommand. The client (and with it the .env keys) is built only when an item has to be fetched.
    Everything that can be refused (corrupt run_state, conflicting run_config, bad --only) is checked BEFORE
    run_config is created, so a refused run never freezes END."""
    data_dir = Path(data_dir)
    cal = load_calendar() if cal is None else cal
    load_run_state(data_dir)                                   # StateError before anything is created
    wall = wallclock or (lambda: datetime.now(timezone.utc))
    day = today if today is not None else today_et(wall())
    if config_path(data_dir).exists():
        cfg = ensure_run_config(data_dir, day, wall, cal)      # validates; never rewrites
        end = date.fromisoformat(cfg["end"])
    else:
        end = compute_end(day, cal)                            # what would be frozen
    items = select_items(build_items(START, end, cal=cal), only)
    data_dir.mkdir(parents=True, exist_ok=True)
    ensure_run_config(data_dir, day, wall, cal)
    guard = TransportGuard(transport if transport is not None else ac._urllib_transport, clock)
    kw = dict(client_kw or {})

    def make_client(g):
        return AlpacaClient(transport=g, timeout=CLIENT_TIMEOUT_S, **kw)

    runner = Runner(data_dir, items, guard, make_client, clock=clock, wallclock=wall,
                    max_requests=max_requests, max_seconds=max_seconds, max_items=max_items, out=out)
    return runner.run()


# ------------------------------------------------------------------------------------------------------ plan
def run_plan(data_dir=DATA_DIR, today=None, brief=False, out=print, cal=None, bars_per_day=BARS_PER_SYMBOL_DAY):
    """Offline. Builds no client and writes nothing (the data directory is not even created)."""
    cal = load_calendar() if cal is None else cal
    day = today if today is not None else today_et()
    end = compute_end(day, cal)
    out("download date (America/New_York): %s" % day)
    out("END (computed, NOT frozen): %s   (D-Q58: last NYSE trading day strictly before the download date)" % end)
    use_end = end
    cp = config_path(data_dir)
    if cp.exists():
        try:
            frozen = json.loads(cp.read_text(encoding="utf-8"))
            use_end = date.fromisoformat(frozen["end"])
            out("run_config.json exists: frozen END = %s (created %s); the items below use the frozen END" % (
                frozen["end"], frozen.get("created_utc")))
        except (ValueError, KeyError, TypeError) as e:
            out("run_config.json exists but is unreadable (%s)" % e)
    else:
        out("run_config.json: not present (`run` would create it once with this END)")
    items = build_items(START, use_end, cal=cal, bars_per_day=bars_per_day)
    out("START %s; symbols %s; adjustments %s; timeframe %s; limit %d; sort asc; feed=sip/asof=- forced by the client" % (
        START, ",".join(SYMBOLS), ",".join(ADJUSTMENTS), TIMEFRAME, LIMIT))
    out("request items: %d  (%d per adjustment, one per calendar month %s .. %s)" % (
        len(items), len(items) // len(ADJUSTMENTS), items[0].month, items[-1].month))
    shown = items
    if brief and len(items) > 8:
        shown = items[:3] + [None] + items[-3:]
    for it in shown:
        if it is None:
            out("  ...")
            continue
        out("  %-12s %s -> %s  trading_days=%d  est_pages=%d" % (it.id, it.start_et, it.end_et, it.trading_days,
                                                              it.est_pages))
    ceil_total, stream_pages, bars = estimate(items, bars_per_day=bars_per_day)
    days = sum(i.trading_days for i in items) // len(ADJUSTMENTS)
    out("trading days START..END: %d; estimated bars per adjustment: %d (%d symbols x %d bars/day)" % (
        days, bars // len(ADJUSTMENTS), len(SYMBOLS), bars_per_day))
    if bars_per_day != BARS_PER_SYMBOL_DAY:
        out("(bars/day overridden with --bars-per-day %d; the plan's default is %d)" % (bars_per_day, BARS_PER_SYMBOL_DAY))
    out("request estimate, plan formula (total bars / %d, both adjustments): %.0f   [plan says ~ %d]" % (
        LIMIT, stream_pages, PLAN_REQUESTS))
    out("request estimate, per-month rounding up (what the paging really does): %d   [hard cap %d]" % (
        ceil_total, MAX_REQUESTS))
    out("time estimate at %.2f s per page: %.0f s (%.1f min); hard cap %d s" % (
        SECONDS_PER_PAGE, ceil_total * SECONDS_PER_PAGE, ceil_total * SECONDS_PER_PAGE / 60.0, MAX_SECONDS))
    if ceil_total > MAX_REQUESTS:
        out("WARNING: the estimate exceeds the request cap")
    return {"end": end, "items": items, "estimate_ceil": ceil_total, "estimate_formula": stream_pages}


# --------------------------------------------------------------------------------------------------------- qa
def _hhmm(mod):
    return "%02d:%02d" % divmod(int(mod), 60)


def _frame_index(df):
    """(ET-local date array [datetime64[D]], minute-of-day array) of a bars frame."""
    idx = pd.DatetimeIndex(pd.to_datetime(df["t_ns"].to_numpy(), utc=True)).tz_convert(ET)
    day = idx.tz_localize(None).normalize().to_numpy().astype("datetime64[D]")
    mod = (idx.hour * 60 + idx.minute).to_numpy().astype(np.int64)
    return day, mod


def load_cache(data_dir, adjustment, items):
    """{symbol: DataFrame} from the finished months of one adjustment + (done, missing) month lists."""
    frames, done, missing = [], [], []
    for it in items:
        if it.adjustment != adjustment:
            continue
        if is_done(data_dir, it):
            frames.append(pd.read_parquet(parquet_path(data_dir, it)))
            done.append(it.month)
        else:
            missing.append(it.month)
    df = pd.concat(frames, ignore_index=True) if frames else empty_bars()
    return {s: df[df["symbol"] == s].reset_index(drop=True) for s in SYMBOLS}, done, missing


def last_regular_minute(d, cal):
    return EARLY_LAST if cal.get(d) == EARLY else REG_LAST


def analyse_symbol(df, tdays, cal):
    """Sessions, regular-session minutes and the D-Q54 bars of one symbol in one adjustment.
    Returns (result dict, {date: close at the last regular minute}, {date: set of D-Q54 labels present})."""
    res = {"bars_total": int(len(df))}
    day, mod = _frame_index(df)
    any_cnt = Counter(day.tolist())                                     # datetime.date keys
    reg_mask = (mod >= REG_OPEN) & (mod <= REG_LAST)
    reg_cnt = Counter(day[reg_mask].tolist())
    tset = set(tdays)
    present = sorted(d for d in tset if any_cnt.get(d, 0) > 0)
    missing = sorted(tset - set(present))
    extra = {d.isoformat(): {"bars": int(n), "regular_session_bars": int(reg_cnt.get(d, 0))}
             for d, n in sorted(any_cnt.items()) if d not in tset}
    no_reg = sorted(d for d in tset if any_cnt.get(d, 0) > 0 and reg_cnt.get(d, 0) == 0)
    per_year = {}
    for d in tdays:
        y = per_year.setdefault(str(d.year), {"calendar_days": 0, "present": 0, "missing": 0, "extra": 0})
        y["calendar_days"] += 1
        y["present" if d in present else "missing"] += 1
    for k in extra:
        per_year.setdefault(k[:4], {"calendar_days": 0, "present": 0, "missing": 0, "extra": 0})["extra"] += 1
    res["sessions"] = {"calendar_trading_days": len(tdays), "present": len(present),
                       "missing_days": [d.isoformat() for d in missing],
                       "extra_days": extra, "days_without_regular_bars": [d.isoformat() for d in no_reg],
                       "per_year": per_year}
    # regular-session minutes per trading day
    order = np.argsort(day[reg_mask], kind="stable")
    rd, rm = day[reg_mask][order], mod[reg_mask][order]
    mods_by_day = {}
    if len(rd):
        uniq, first = np.unique(rd, return_index=True)
        for d64, chunk in zip(uniq.tolist(), np.split(rm, first[1:])):
            mods_by_day[d64] = chunk
    days_detail, full, total_missing, total_dups = {}, 0, 0, 0
    for d in tdays:
        last = last_regular_minute(d, cal)
        expected = last - REG_OPEN + 1
        chunk = mods_by_day.get(d, np.zeros(0, dtype=np.int64))
        chunk = chunk[chunk <= last]
        uniq_m = set(chunk.tolist())
        miss = sorted(set(range(REG_OPEN, last + 1)) - uniq_m)
        dups = int(len(chunk) - len(uniq_m))
        total_missing += len(miss)
        total_dups += dups
        if not miss and not dups:
            full += 1
            continue
        days_detail[d.isoformat()] = {
            "regular_bars": int(len(chunk)), "expected": expected, "missing_minutes_n": len(miss),
            "missing_minutes": [_hhmm(m) for m in miss[:MAX_MINUTES_LISTED]],
            "missing_minutes_truncated": len(miss) > MAX_MINUTES_LISTED, "duplicate_minute_bars": dups,
            "early_close": cal.get(d) == EARLY}
    res["regular_session"] = {"days_complete": full, "days_with_missing_or_duplicate_minutes": len(days_detail),
                              "total_missing_minutes": total_missing, "total_duplicate_minute_bars": total_dups,
                              "days": days_detail}
    # last-regular-minute closes and the D-Q54 bars
    cvals = df["c"].to_numpy()
    want = (mod == REG_LAST) | (mod == EARLY_LAST) | (mod == 15 * 60 + 29) | (mod == 15 * 60 + 30)
    close_last, labels = {}, {}
    for d, m, c in zip(day[want].tolist(), mod[want].tolist(), cvals[want].tolist()):
        if d not in tset:
            continue
        if m == last_regular_minute(d, cal):
            close_last[d] = float(c)
        for name, mm in D_Q54_NEEDS:
            if m == mm:
                labels.setdefault(d, set()).add(name)
    return res, close_last, labels


def d_q54_check(tdays, cal, labels):
    """Instrument-days missing any D-Q54 bar: t-1 15:59; t 15:29, 15:30, 15:59. t runs over the trading days after the
    first one (D-Q36: the first day has no previous close). Days where t or t-1 is an early close are skipped by
    D-Q19 and not listed here. ASSUMPTION: that D-Q19 reading is the only exemption."""
    listed, evaluated, skipped = [], 0, 0
    for i in range(1, len(tdays)):
        t, prev = tdays[i], tdays[i - 1]
        if cal.get(t) == EARLY or cal.get(prev) == EARLY:
            skipped += 1
            continue
        evaluated += 1
        miss = []
        if "t_1559" not in labels.get(prev, ()):
            miss.append("prev_1559")
        for name, _ in D_Q54_NEEDS:
            if name not in labels.get(t, ()):
                miss.append(name)
        if miss:
            listed.append({"date": t.isoformat(), "prev_date": prev.isoformat(), "missing": miss})
    return {"days_evaluated": evaluated, "days_skipped_d_q19_early_close_or_day_after": skipped,
            "days_missing_any": len(listed), "list": listed}


def ratio_analysis(raw_close, all_close):
    """r = all close / raw close at the last regular minute (15:59, 12:59 on early closes) per day; every day on which
    r steps by more than 0.05 % is a candidate ex-dividend date, a step above 5 % a possible SPLIT."""
    days = sorted(set(raw_close) & set(all_close))
    ratios = [(d, all_close[d] / raw_close[d]) for d in days if raw_close[d] > 0]
    cand, split = [], []
    for (d0, r0), (d1, r1) in zip(ratios, ratios[1:]):
        step = r1 / r0 - 1.0
        if abs(step) > DIV_STEP:
            e = {"date": d1.isoformat(), "prev_date": d0.isoformat(), "ratio_prev": r0, "ratio": r1,
                 "step_pct": step * 100.0, "possible_split": abs(step) > SPLIT_STEP}
            cand.append(e)
            if e["possible_split"]:
                split.append(e)
    return {"days_with_both": len(ratios), "ratio_first": ratios[0][1] if ratios else None,
            "ratio_last": ratios[-1][1] if ratios else None, "step_threshold_pct": DIV_STEP * 100,
            "split_threshold_pct": SPLIT_STEP * 100, "candidate_ex_dividend_days": cand,
            "n_candidates": len(cand), "possible_split_days": split,
            "ratio_note": "all/raw close at 15:59 (12:59 on early closes); 'all' is adjusted for later dividends so "
                          "the ratio rises toward 1 over time"}


def daily_close_check(raw_close, symbol, daily_path, end):
    """Information only: |15:59 raw close - daily close| in bps for the overlapping dates."""
    p = Path(daily_path)
    if not p.is_file():
        return {"available": False, "reason": "%s not found" % p}
    d = pd.read_parquet(p)
    d = d[d["symbol"] == symbol]
    diffs, signed = [], []
    for ds, c in zip(d["date"].astype(str).tolist(), d["c"].tolist()):
        dd = date.fromisoformat(ds)
        if dd > end or dd not in raw_close or not c:
            continue
        s = (raw_close[dd] - c) / c * 1e4
        signed.append((dd, s))
    if not signed:
        return {"available": True, "n_days": 0}
    a = np.array([abs(s) for _, s in signed])
    worst = max(signed, key=lambda x: abs(x[1]))
    return {"available": True, "n_days": len(signed), "first_date": min(x[0] for x in signed).isoformat(),
            "last_date": max(x[0] for x in signed).isoformat(), "abs_bps_median": float(np.median(a)),
            "abs_bps_p90": float(np.percentile(a, 90)), "abs_bps_max": float(a.max()),
            "worst_date": worst[0].isoformat(), "signed_bps_median": float(np.median([s for _, s in signed])),
            "note": "information only: 15:59 bar close of the raw series vs the daily bar close (orb-sip cache)"}


def run_qa(data_dir=DATA_DIR, daily_path=DAILY_PATH, wallclock=None, out=print, cal=None):
    """Offline QA from the cache only; writes <data_dir>/qa.json. No strategy logic."""
    data_dir = Path(data_dir)
    cal = load_calendar() if cal is None else cal
    cfg = _check_config(json.loads(config_path(data_dir).read_text(encoding="utf-8")), cal)
    start, end = date.fromisoformat(cfg["start"]), date.fromisoformat(cfg["end"])
    tdays = trading_days(start, end, cal)
    items = build_items(start, end, cal=cal)
    result = {"generated_utc": (wallclock or (lambda: datetime.now(timezone.utc)))().isoformat(),
              "code_sha256": code_sha256(), "config": cfg,
              "calendar": {"trading_days": len(tdays), "early_close_days": sum(1 for d in tdays if cal.get(d) == EARLY)},
              "cache": {}, "by_adjustment": {}, "d_q54_union": {}, "ratio_raw_vs_all": {}, "daily_close_check": {}}
    closes, labels_all = {}, {}
    for adj in ADJUSTMENTS:
        frames, done, miss = load_cache(data_dir, adj, items)
        result["cache"][adj] = {"months_done": len(done), "months_expected": len(done) + len(miss),
                                "months_missing": miss, "complete": not miss}
        result["by_adjustment"][adj] = {}
        for sym in SYMBOLS:
            res, close_last, labels = analyse_symbol(frames[sym], tdays, cal)
            res["d_q54"] = d_q54_check(tdays, cal, labels)
            result["by_adjustment"][adj][sym] = res
            closes[(adj, sym)] = close_last
            labels_all[(adj, sym)] = res["d_q54"]["list"]
            out("qa %-3s %s: sessions %d/%d, missing minutes %d, D-Q54 days missing %d" % (
                adj, sym, res["sessions"]["present"], len(tdays), res["regular_session"]["total_missing_minutes"],
                res["d_q54"]["days_missing_any"]))
    for sym in SYMBOLS:
        union = {}
        for adj in ADJUSTMENTS:
            for e in labels_all[(adj, sym)]:
                union.setdefault(e["date"], set()).update("%s:%s" % (adj, m) for m in e["missing"])
        result["d_q54_union"][sym] = {"days_missing_in_either_series": len(union),
                                      "list": [{"date": k, "missing": sorted(v)} for k, v in sorted(union.items())]}
        result["ratio_raw_vs_all"][sym] = ratio_analysis(closes[("raw", sym)], closes[("all", sym)])
        result["daily_close_check"][sym] = daily_close_check(closes[("raw", sym)], sym, daily_path, end)
        r = result["ratio_raw_vs_all"][sym]
        out("qa %s: ratio candidates %d, possible splits %d" % (sym, r["n_candidates"], len(r["possible_split_days"])))
    atomic_write_text(data_dir / "qa.json", json.dumps(result, indent=1))
    out("wrote %s" % (data_dir / "qa.json"))
    return result


# --------------------------------------------------------------------------------------------------------- cli
def _lowered(limit, kind):
    def conv(s):
        v = kind(s)
        if v < 1:
            raise argparse.ArgumentTypeError("must be >= 1")
        if v > limit:
            raise argparse.ArgumentTypeError("the cap cannot be raised above %s (only lowered)" % limit)
        return v
    return conv


def _positive_int(s):
    v = int(s)
    if v < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return v


def build_parser():
    p = argparse.ArgumentParser(description="S2 bars download (P3.1)")
    sub = p.add_subparsers(dest="cmd", required=True)
    pp = sub.add_parser("plan", help="offline: END, request items, estimate (no client, nothing written)")
    pp.add_argument("--today", help="YYYY-MM-DD, plan only: pretend this is the download date")
    pp.add_argument("--brief", action="store_true", help="print only the first and last 3 items")
    pp.add_argument("--bars-per-day", type=_positive_int, default=BARS_PER_SYMBOL_DAY,
                    help="bars per symbol-day for the estimate, e.g. a measured value (default %d)" %
                         BARS_PER_SYMBOL_DAY)
    pr = sub.add_parser("run", help="download (network); resumable; cumulative caps")
    pr.add_argument("--max-requests", type=_lowered(MAX_REQUESTS, int), default=MAX_REQUESTS,
                    help="cumulative request cap (lower only; default %d)" % MAX_REQUESTS)
    pr.add_argument("--max-seconds", type=_lowered(MAX_SECONDS, float), default=MAX_SECONDS,
                    help="cumulative wall-time cap in s (lower only; default %d)" % MAX_SECONDS)
    pr.add_argument("--max-items", type=_positive_int, default=None,
                    help="stop cleanly after fetching this many new items (e.g. 1 for a first smoke run)")
    pr.add_argument("--only", nargs="+", metavar="ITEM", default=None,
                    help="fetch exactly these items in this order, ITEM = <raw|all>/<YYYY-MM> (e.g. raw/2026-09)")
    sub.add_parser("qa", help="offline: write data/s2/qa.json from the cache")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "plan":
            run_plan(DATA_DIR, today=date.fromisoformat(args.today) if args.today else None, brief=args.brief,
                     bars_per_day=args.bars_per_day)
            return 0
        if args.cmd == "run":
            return run_download(DATA_DIR, max_requests=args.max_requests, max_seconds=args.max_seconds,
                                max_items=args.max_items, only=args.only)
        run_qa(DATA_DIR, DAILY_PATH)
        return 0
    except KeyboardInterrupt:
        print("interrupted")
        return 130
    except (ConfigConflict, StateError, SelectionError) as e:
        print("REFUSED: %s" % scrub(e))
        return 2


if __name__ == "__main__":
    sys.exit(main())
