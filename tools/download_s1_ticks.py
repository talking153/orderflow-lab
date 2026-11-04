"""Ticket P4.1 - download the S1 trade ticks (09:30-11:30 ET, the day's 20 Stocks-in-Play symbols), and QA the cache.

Subcommands
  plan  offline, builds no client, writes nothing: items, per-day page estimate from the cached 1-min bars,
        total requests, hours (sequential and with 4 connections).
  run   the ONLY network step of P4.1. Trades endpoint only, through ofl.alpaca_client.AlpacaClient.paginate
        (feed=sip / asof=- forced by the client). Up to 4 worker threads, each fetching whole day-items.
  qa    offline, from the cache only: per symbol-day, engine volume (ofl.orderflow_engine) vs the cached 1-min
        bar volume for 09:30-11:29, coverage, D-Q64 opening-range counts; writes data/s1/qa.json. No strategy logic.

Binding rules (docs/phase4_plan.md P4.1 + "API budget and STOP rules", docs/decisions.md)
  D-Q8   window 09:30:00-11:30:00 ET (inclusive end) for the day's top-20 Stocks in Play (D-Q7).
  D-Q62  START 2024-01-02, END 2026-10-12 (the cached universe ends there).
  D-Q63  one multi-symbol trades request series per trading day (697 items), raw trades kept, <= 4 connections,
         hard caps CUMULATIVE over all invocations (data/s1/run_state.json, an append-only per-invocation
         history), not raisable from the command line (only lowered): 65,000 requests and 60 h (216,000 s) since
         D-Q70 (D-Q63 had 40,000 / 30 h); the first 429, any 401/403, RetriesExhausted or any other error halts
         ALL threads; resumable. Deleting run_state.json cannot reset the budget: a run is refused when run_config
         or any cached day exists without it.
  D-Q37  every returned row is kept (incl. canceled / incorrect rows: u is stored, the engine drops them - D-Q48).
  D-Q23  research only.

Design reused from tools/download_s2_bars.py (self-contained, nothing imported from it): the guard counts every HTTP
attempt before it is made, halts on the first 429 without letting the client retry, a partial item is never saved,
the meta JSON is written last as the done marker, a corrupt run_state is refused before anything is created.

Imports ofl.* only (spike/phase1_spike.py is NOT imported).
Run: .venv\\Scripts\\python.exe -B tools\\download_s1_ticks.py plan | run | qa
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
from ofl import orderflow_engine as eng                                    # noqa: E402
from ofl.alpaca_client import AlpacaClient, ApiError, AuthError, RetriesExhausted, scrub   # noqa: E402
from ofl.calendar_nyse import is_holiday, load_calendar                    # noqa: E402
from ofl.config import ET, atomic_write_parquet, atomic_write_text          # noqa: E402

# ----------------------------------------------------------------------------------------------- constants
DATA_DIR = ROOT / "data" / "s1"
SELECTION_DIR = ROOT / "data" / "orbsip" / "selection"
FULL1M_DIR = ROOT / "data" / "orbsip" / "raw" / "full1m"

START = date(2024, 1, 2)
END = date(2026, 10, 12)
EXPECTED_ITEMS = 697                # D-Q63
LIMIT = 10000                       # trades endpoint maximum; "total number of data points, not per symbol"
MAX_REQUESTS = 65_000               # D-Q70 (was 40,000 in D-Q63), cumulative
MAX_SECONDS = 216_000               # D-Q70: 60 h (was 30 h), cumulative
MAX_CONNECTIONS = 4
SECONDS_PER_PAGE = 5.06             # P1.10: trades page, sequential
SPEEDUP_4 = 2.8                     # P1.10: 4 connections
CLIENT_TIMEOUT_S = 120
WINDOW_START = (9, 30, 0)
WINDOW_END = (11, 30, 0)
U_ALLOWED = frozenset({"", "corrected", "canceled", "incorrect"})        # D-Q48
TRADE_DTYPES = {"symbol": object, "t_ns": "int64", "p": "float64", "s": "int64", "x": object, "i": "int64",
                "c": object, "z": object, "u": object}
CONFIG_KEYS = frozenset({"start", "end", "window_et", "symbol_source", "url", "n_items", "items_sha256",
                         "created_utc", "code_sha256"})
SYMBOL_SOURCE = "data/orbsip/selection/top20_<D>.parquet column `symbol`"
WINDOW_TEXT = "09:30:00-11:30:00 ET inclusive"
MAX_LISTED = 500
INT64_MAX = 2 ** 63 - 1


class ConfigConflict(RuntimeError):
    """data/s1/run_config.json exists with content that does not match the frozen design."""


class StateError(RuntimeError):
    """data/s1/run_state.json exists but cannot be read: the cumulative budget would be unknown."""


class SelectionError(ValueError):
    """Bad `--only` list."""


class StopRun(Exception):
    def __init__(self, kind, reason):
        self.kind = kind
        self.reason = reason
        super().__init__(reason)


class HaltRun(BaseException):
    """Raised by the transport guard. A BaseException so the client's `except Exception` retry handling cannot swallow
    it: no retry, no sleep, the thread stops at once."""

    def __init__(self, kind, reason):
        self.kind = kind
        self.reason = reason
        super().__init__(reason)


# ------------------------------------------------------------------------------------------------- calendar
def is_trading_day(d, cal):
    return d.weekday() < 5 and not is_holiday(d, cal)


def _et_ns(d, hms):
    return int(datetime(d.year, d.month, d.day, *hms, tzinfo=ET).timestamp()) * 10 ** 9


def code_sha256():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


# ----------------------------------------------------------------------------------------------------- items
@dataclass(frozen=True)
class Item:
    id: str
    day: date
    symbols: tuple
    start_et: str
    end_et: str
    start_ns: int
    end_ns: int
    params: dict


def selection_path(selection_dir, d):
    return Path(selection_dir) / ("top20_%s.parquet" % d.isoformat())


def list_days(selection_dir, start=START, end=END):
    """Days D in [start, end] that have a top20_<D>.parquet selection file, ascending."""
    days = []
    for p in Path(selection_dir).glob("top20_*.parquet"):
        try:
            d = date.fromisoformat(p.stem[len("top20_"):])
        except ValueError:
            continue
        if start <= d <= end:
            days.append(d)
    return sorted(days)


def day_symbols(selection_dir, d):
    syms = pd.read_parquet(selection_path(selection_dir, d), columns=["symbol"])["symbol"].tolist()
    syms = [str(s) for s in syms]
    if not syms or len(set(syms)) != len(syms) or any(not s or "," in s for s in syms):
        raise ValueError("selection file of %s has no usable unique symbol list: %s" % (d, syms[:30]))
    return tuple(syms)


def build_items(selection_dir=SELECTION_DIR, cal=None, start=START, end=END):
    """One item per trading day with a selection file: that day's symbols, comma-joined, start D 09:30:00 ET,
    end D 11:30:00 ET (inclusive), limit 10000, sort asc."""
    cal = load_calendar() if cal is None else cal
    items = []
    for d in list_days(selection_dir, start, end):
        if not is_trading_day(d, cal):
            raise ValueError("selection file for %s, which is not an NYSE trading day" % d)
        syms = day_symbols(selection_dir, d)
        s_dt = datetime(d.year, d.month, d.day, *WINDOW_START, tzinfo=ET)
        e_dt = datetime(d.year, d.month, d.day, *WINDOW_END, tzinfo=ET)
        params = {"symbols": ",".join(syms), "start": s_dt.isoformat(), "end": e_dt.isoformat(), "limit": LIMIT,
                  "sort": "asc"}
        items.append(Item(d.isoformat(), d, syms, s_dt.isoformat(), e_dt.isoformat(), _et_ns(d, WINDOW_START),
                          _et_ns(d, WINDOW_END), params))
    return items


def items_sha256(items):
    return hashlib.sha256("\n".join("%s:%s" % (i.id, ",".join(i.symbols)) for i in items).encode()).hexdigest()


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
            raise SelectionError("unknown item %r (expected a trading day YYYY-MM-DD with a selection file)" % iid)
        seen.add(iid)
        out.append(by_id[iid])
    return out


# ----------------------------------------------------------------------------------------------- run_config
def config_path(data_dir):
    return Path(data_dir) / "run_config.json"


def _check_config(cfg, items):
    if not isinstance(cfg, dict) or set(cfg) != CONFIG_KEYS:
        raise ConfigConflict("run_config.json has unexpected keys: %s" % (sorted(cfg) if isinstance(cfg, dict) else cfg))
    fixed = {"start": START.isoformat(), "end": END.isoformat(), "window_et": WINDOW_TEXT,
             "symbol_source": SYMBOL_SOURCE, "url": ac.TRADES_URL, "n_items": len(items),
             "items_sha256": items_sha256(items)}
    for k, v in fixed.items():                    # code_sha256 is NOT in `fixed`: informational only (P4.1c)
        if cfg[k] != v:
            raise ConfigConflict("run_config.json: %s is %r, expected %r" % (k, cfg[k], v))
    try:
        c = datetime.fromisoformat(cfg["created_utc"])
        if c.tzinfo is None:
            raise ValueError("no timezone")
    except (ValueError, TypeError) as e:
        raise ConfigConflict("run_config.json: unreadable created_utc (%s)" % e)
    if not isinstance(cfg["code_sha256"], str) or not cfg["code_sha256"]:
        raise ConfigConflict("run_config.json: code_sha256 missing")
    return cfg


def ensure_run_config(data_dir, items, wallclock=None):
    """Create data/s1/run_config.json ONCE (atomically) or validate and return the existing one; never rewritten."""
    path = config_path(data_dir)
    if path.exists():
        try:
            cfg = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as e:
            raise ConfigConflict("run_config.json is not valid JSON: %s" % e)
        return _check_config(cfg, items)
    now = (wallclock or (lambda: datetime.now(timezone.utc)))()
    cfg = {"start": START.isoformat(), "end": END.isoformat(), "window_et": WINDOW_TEXT,
           "symbol_source": SYMBOL_SOURCE, "url": ac.TRADES_URL, "n_items": len(items),
           "items_sha256": items_sha256(items), "created_utc": now.isoformat(), "code_sha256": code_sha256()}
    atomic_write_text(path, json.dumps(cfg, indent=1))
    return cfg


# ---------------------------------------------------------------------------------------------------- cache
def ticks_dir(data_dir):
    return Path(data_dir) / "ticks"


def parquet_path(data_dir, item):
    return ticks_dir(data_dir) / (item.id + ".parquet")


def meta_path(data_dir, item):
    return ticks_dir(data_dir) / (item.id + ".meta.json")


def is_done(data_dir, item):
    """Done marker = readable meta JSON, status ok, same request params, parquet present with the stated row count."""
    mp, pp = meta_path(data_dir, item), parquet_path(data_dir, item)
    if not mp.is_file() or not pp.is_file():
        return False
    try:
        meta = json.loads(mp.read_text(encoding="utf-8"))
        return (meta.get("status") == "ok" and meta.get("params") == item.params
                and pq.ParquetFile(pp).metadata.num_rows == meta.get("rows"))
    except Exception:
        return False


def parse_ts_ns(values):
    """RFC-3339 strings (any mix of fractional digits) -> int64 nanoseconds since the epoch."""
    values = list(values)
    if not values:
        return np.zeros(0, dtype=np.int64)
    s = pd.to_datetime(pd.Series(values), utc=True, format="ISO8601")
    return s.dt.tz_convert(None).to_numpy().astype("datetime64[ns]").astype("int64")


def empty_trades():
    return pd.DataFrame({k: pd.Series([], dtype=v) for k, v in TRADE_DTYPES.items()})


def normalize_page(page, symbols):
    """One trades page {"trades": {SYM: [{t,p,s,x,i,c,z[,u]}]}, "next_page_token"} -> DataFrame (columns of
    TRADE_DTYPES; `c` comma-joined as in the Phase 1 cache, a blank code stays " "). Strict: a missing/null field of
    t/p/s/x/i/c/z, a wrong type, a symbol that was not requested or a `u` that is not absent/""/corrected/canceled/
    incorrect raises ValueError, so the run stops and the item is not saved. (u: absent = valid; an explicit null is
    an unexpected value.)"""
    if not isinstance(page, dict) or not isinstance(page.get("trades"), dict):
        raise ValueError("unexpected trades page shape: %s" % (sorted(page) if isinstance(page, dict) else type(page)))
    sym_l, t_l, p_l, s_l, x_l, i_l, c_l, z_l, u_l = [], [], [], [], [], [], [], [], []
    for sym, lst in page["trades"].items():
        if sym not in symbols:
            raise ValueError("symbol %r in a trades page was not requested" % sym)
        if lst is None:
            continue
        if not isinstance(lst, list):
            raise ValueError("trades of %s is not a list" % sym)
        for tr in lst:
            try:
                t, p, s, x, i, c, z = tr["t"], tr["p"], tr["s"], tr["x"], tr["i"], tr["c"], tr["z"]
            except (KeyError, TypeError):
                raise ValueError("a %s trade lacks one of t/p/s/x/i/c/z" % sym)
            sym_l.append(sym), t_l.append(t), p_l.append(p), s_l.append(s), x_l.append(x), i_l.append(i)
            c_l.append(c), z_l.append(z), u_l.append(tr.get("u", ""))
    if not sym_l:
        return empty_trades()
    if not (all(type(v) is str for v in t_l) and all(type(v) is str for v in x_l) and all(type(v) is str for v in z_l)):
        raise ValueError("null or non-string t/x/z in a trades page")
    if not all(type(v) is list and all(type(e) is str for e in v) for v in c_l):
        raise ValueError("null or malformed condition list `c` in a trades page")
    if not all(type(v) in (int, float) for v in p_l):
        raise ValueError("null or non-numeric price in a trades page")
    if not (all(type(v) is int and v >= 0 for v in s_l) and all(type(v) is int and 0 <= v <= INT64_MAX for v in i_l)):
        raise ValueError("null, negative or non-integer size/trade id in a trades page")
    bad_u = sorted({str(v) for v in u_l if not (type(v) is str and v in U_ALLOWED)})
    if bad_u:
        raise ValueError("unexpected `u` value(s): %s" % bad_u[:10])
    p = np.asarray(p_l, dtype="float64")
    if not (np.isfinite(p).all() and (p > 0).all()):
        raise ValueError("non-finite or non-positive price in a trades page")
    df = pd.DataFrame({"symbol": sym_l, "t_ns": parse_ts_ns(t_l), "p": p, "s": np.asarray(s_l, dtype="int64"),
                       "x": x_l, "i": np.asarray(i_l, dtype="int64"), "c": [",".join(c) for c in c_l], "z": z_l,
                       "u": u_l})
    return df.astype(TRADE_DTYPES)


def page_layout(page):
    """The symbol keys of one page's JSON object in the order they appear, with the row count of each:
    [[symbol, n], ...]. Never raises (a malformed page gives [])."""
    try:
        return [[str(k), (len(v) if isinstance(v, list) else None)] for k, v in page["trades"].items()]
    except Exception:
        return []


def diag_path(data_dir, item):
    return Path(data_dir) / "diag" / (item.id + ".json")


def check_item_frame(df, item):
    """Stop (item not saved) on: a trade outside [09:30:00, 11:30:00] ET; for any symbol, timestamps going backwards in
    PAGE ORDER across all pages of the item (a symbol's trades on page k+1 may not start before its last trade on page
    k; the frame is the pages concatenated in the order received); a duplicate (symbol, x, i, t_ns), which also catches
    a repeated page. The order of the symbol keys inside a page's JSON object, and whether a symbol's trades are in one
    block or spread over several pages, is NOT checked (P4.1c: the real ordering is learned from the meta/diag)."""
    if len(df) == 0:
        return
    t = df["t_ns"].to_numpy()
    if bool(((t < item.start_ns) | (t > item.end_ns)).any()):
        raise ValueError("trades outside 09:30:00-11:30:00 ET in %s" % item.id)
    if bool(df.duplicated(["symbol", "x", "i", "t_ns"]).any()):      # checked first: a repeated page is reported as such
        raise ValueError("duplicate (symbol, x, i, t_ns) trades in %s" % item.id)
    for sym, g in df.groupby("symbol", sort=False)["t_ns"]:
        if not g.is_monotonic_increasing:                       # non-decreasing: equal timestamps are fine
            d = np.diff(g.to_numpy())
            k = int(np.flatnonzero(d < 0)[0]) + 1
            raise ValueError("trades of %s go back in time in page order (row %d of its %d rows) in %s" % (
                sym, k, len(g), item.id))


def store_item(data_dir, item, df, pages, requests, nbytes, seconds, aborted_earlier, wallclock=None,
               pages_layout=None):
    """Parquet first (atomic), meta JSON LAST (atomic) = the done marker."""
    atomic_write_parquet(df, parquet_path(data_dir, item))
    counts = df["symbol"].value_counts().to_dict() if len(df) else {}
    rows_per_symbol = {s: int(counts.get(s, 0)) for s in item.symbols}
    meta = {"status": "ok", "id": item.id, "url": ac.TRADES_URL, "params": item.params, "symbols": list(item.symbols),
            "pages": pages, "pages_layout": pages_layout if pages_layout is not None else [],
            "requests": requests, "requests_aborted_earlier": aborted_earlier,
            "requests_incl_aborted_earlier": requests + aborted_earlier, "seconds": round(seconds, 3),
            "bytes_received": nbytes, "rows": int(len(df)), "rows_per_symbol": rows_per_symbol,
            "symbols_with_zero_trades": [s for s in item.symbols if rows_per_symbol[s] == 0],
            "u_counts": {k: int(v) for k, v in df["u"].value_counts().items() if k != ""} if len(df) else {},
            "first_t_ns": int(df["t_ns"].min()) if len(df) else None,
            "last_t_ns": int(df["t_ns"].max()) if len(df) else None,
            "cached_file": item.id + ".parquet",
            "created_utc": (wallclock or (lambda: datetime.now(timezone.utc)))().isoformat()}
    atomic_write_text(meta_path(data_dir, item), json.dumps(meta, indent=1))
    return meta


# ---------------------------------------------------------------------------------------------- transport guard
class TransportGuard:
    """Shared by all worker threads. One lock protects the attempt counter, the halt flag and the statistics, so the
    cap check and the increment are one atomic step: attempts never exceed `max_attempts`, and every attempt that
    reached the inner transport is counted BEFORE the call (an interrupted or failing attempt stays counted). Once ANY
    thread has set the halt (first 429, cap, deadline, or `request_halt` after another stop) EVERY later attempt of
    every thread is refused with the same HaltRun. The first 429 is never shown to the client, so its retry sleep
    never happens."""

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
        self.inflight = 0
        self.max_inflight = 0
        self._lock = threading.Lock()
        self._tl = threading.local()

    def thread_counts(self):
        """(attempts, bytes received) so far by the calling thread."""
        return getattr(self._tl, "attempts", 0), getattr(self._tl, "bytes", 0)

    def request_halt(self, kind, reason):
        with self._lock:
            if self.halt is None:
                self.halt = HaltRun(kind, reason)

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
            self.inflight += 1
            self.max_inflight = max(self.max_inflight, self.inflight)
        self._tl.attempts = getattr(self._tl, "attempts", 0) + 1
        try:
            res = self.inner(method, url, headers, timeout)
        except BaseException:                                        # the attempt stays counted
            with self._lock:
                self.inflight -= 1
                self.statuses["error"] += 1
            raise
        status = res[0]
        nbytes = len(res[2] or b"")
        self._tl.bytes = getattr(self._tl, "bytes", 0) + nbytes
        with self._lock:
            self.inflight -= 1
            self.statuses[str(status)] += 1
            self.bytes += nbytes
            if status == 429:
                self.n429 += 1
                if self.halt is None:
                    self.halt = HaltRun("rate_limited", "HTTP 429 received: all threads stopped at once, no retry wait")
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


def check_state_not_deleted(data_dir):
    """Refuse (StateError) when run_config.json or any cached day exists but run_state.json is missing: deleting the
    state must not reset the cumulative budget. A truly fresh directory (none of them) passes."""
    if state_path(data_dir).exists():
        return
    found = []
    if config_path(data_dir).exists():
        found.append("run_config.json")
    td = ticks_dir(data_dir)
    if td.is_dir() and any(td.glob("*.parquet")) or td.is_dir() and any(td.glob("*.meta.json")):
        found.append("cached days under ticks/")
    if found:
        raise StateError("run_state.json is missing but %s exist(s): the cumulative budget is unknown (was the state "
                         "deleted?); restore it from a backup or decide by hand, the tool will not start from zero" %
                         " and ".join(found))


def spent(history):
    return (sum(int(h["requests"]) for h in history), sum(float(h["seconds"]) for h in history))


class Runner:
    def __init__(self, data_dir, items, guard, make_client, clock=time.monotonic, wallclock=None,
                 max_requests=MAX_REQUESTS, max_seconds=MAX_SECONDS, max_items=None, connections=MAX_CONNECTIONS,
                 out=print):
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
        self.connections = max(1, min(int(connections), MAX_CONNECTIONS))
        self._out = out
        prev = load_run_state(self.data_dir)
        self.history = list(prev["history"])
        self.prior_requests, self.prior_seconds = spent(self.history)
        self.aborted_before = Counter()
        for h in self.history:
            for ab in h.get("aborted_items") or []:
                self.aborted_before[ab["id"]] += int(ab["requests"])
        self.code_sha = code_sha256()                                  # which code fetched this chunk
        self.t0 = None
        self.start_wall = None
        self.fetched, self.skipped, self.aborted = [], [], []
        self.fetch_stats = []
        self.stop = None
        self.status = "running"
        self.fatal = None                                              # first non-Halt BaseException from a worker
        self._todo = []
        self._claimed = 0
        self._limited = False
        self._lock = threading.RLock()
        self._client_lock = threading.Lock()

    def out(self, msg):
        with self._lock:
            self._out(msg)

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
        with self._lock:
            return {"invocation": len(self.history) + 1, "start_utc": self.start_wall,
                    "end_utc": self.wallclock().isoformat(), "status": self.status,
                    "stop_kind": self.stop.kind if self.stop else None,
                    "stop_reason": self.stop.reason if self.stop else None,
                    "code_sha256": self.code_sha, "requests": self.guard.attempts,
                    "seconds": round(self.clock() - self.t0, 3), "http_statuses": dict(self.guard.statuses), "n429": self.guard.n429,
                    "bytes_received": self.guard.bytes, "connections": self.connections,
                    "max_concurrent_attempts": self.guard.max_inflight,
                    "caps": {"max_requests": self.max_requests, "max_seconds": self.max_seconds},
                    "max_items": self.max_items, "items_fetched": list(self.fetched),
                    "items_skipped_cached": len(self.skipped), "aborted_items": list(self.aborted)}

    def _save_state(self):
        with self._lock:
            hist = self.history + [self._entry()]
            r, s = spent(hist)
            cum = {"requests": r, "seconds": round(s, 3), "invocations": len(hist),
                   "caps": {"max_requests": MAX_REQUESTS, "max_seconds": MAX_SECONDS}}
            atomic_write_text(state_path(self.data_dir), json.dumps({"history": hist, "cumulative": cum}, indent=1))

    def _signal_stop(self, stop):
        """Record the FIRST stop of the invocation and make every other thread stop requesting."""
        with self._lock:
            if self.stop is None:
                self.stop = stop
        self.guard.request_halt(stop.kind, stop.reason)

    # -- one item (in a worker thread) ---------------------------------------------------------------
    def _client(self):
        with self._client_lock:
            if self.client is None:
                self.client = self.make_client(self.guard)
            return self.client

    def _fetch_item(self, item, layouts):
        client = self._client()
        t0 = self.clock()
        r0, b0 = self.guard.thread_counts()
        frames, pages = [], 0
        for page in client.paginate(ac.TRADES_URL, item.params):
            pages += 1
            layouts.append(page_layout(page))                     # before validation: a bad page is still recorded
            frames.append(normalize_page(page, item.symbols))
            self._save_state()                                    # attempts so far are on disk after every page
        df = pd.concat(frames, ignore_index=True) if frames else empty_trades()
        if len(df) == 0:
            raise StopRun("empty_response", "%s: the response has zero trades for all %d symbols; not saved" % (
                item.id, len(item.symbols)))
        check_item_frame(df, item)
        r1, b1 = self.guard.thread_counts()
        return df, pages, r1 - r0, b1 - b0, self.clock() - t0

    def _write_diag(self, item, stop, layouts, r0):
        """Diagnostics of a stopped item: per page the symbol keys in JSON order with their row counts (no trade
        data). Best effort: never raises, never hides the stop."""
        if not layouts:
            return
        try:
            doc = {"item": item.id, "stop_kind": stop.kind, "stop_reason": stop.reason,
                   "pages_received": len(layouts), "requests_this_item": self.guard.thread_counts()[0] - r0,
                   "pages_layout": layouts, "created_utc": self.wallclock().isoformat()}
            atomic_write_text(diag_path(self.data_dir, item), json.dumps(doc, indent=1))
        except Exception:
            pass

    def _note_abort(self, item, r0):
        n = self.guard.thread_counts()[0] - r0
        if n > 0:
            with self._lock:
                self.aborted.append({"id": item.id, "requests": n})

    def _process(self, item):
        """Fetch and store one item; returns None, or the StopRun that ended it. A partial item is never saved."""
        r0 = self.guard.thread_counts()[0]
        stop = None
        layouts = []
        try:
            df, pages, nreq, nbytes, secs = self._fetch_item(item, layouts)
            meta = store_item(self.data_dir, item, df, pages, nreq, nbytes, secs,
                              int(self.aborted_before.get(item.id, 0)), self.wallclock, layouts)
            with self._lock:
                self.fetched.append(item.id)
                self.fetch_stats.append((item.id, pages, meta["rows"], meta["symbols_with_zero_trades"]))
                self.out("fetch  %s pages=%d requests=%d rows=%d zero_trade_symbols=%s %.1fs" % (
                    item.id, pages, nreq, meta["rows"], meta["symbols_with_zero_trades"] or "-", secs))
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
        except BaseException as e:                               # KeyboardInterrupt, SystemExit, ... in a worker
            self._note_abort(item, r0)
            with self._lock:
                if self.fatal is None:
                    self.fatal = e
            stop = StopRun("interrupted", "%s during %s" % (type(e).__name__, item.id))
            self._write_diag(item, stop, layouts, r0)
            self._signal_stop(stop)
            return stop
        self._write_diag(item, stop, layouts, r0)
        self._note_abort(item, r0)
        return stop

    def _next(self):
        """Next item for a worker, or None when the run is over for this thread."""
        with self._lock:
            if self.stop is not None or self.guard.halt is not None:
                return None
            if not self._todo:
                return None
            if self.max_items is not None and self._claimed >= self.max_items:
                self._limited = True
                return None
            try:
                self._check_budget()
            except StopRun as e:
                self._signal_stop(e)
                return None
            self._claimed += 1
            return self._todo.pop(0)

    def _worker(self):
        while True:
            item = self._next()
            if item is None:
                return
            stop = self._process(item)
            if stop is not None:
                self._signal_stop(stop)
                return

    # -- loop -------------------------------------------------------------------------------------------
    def run(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.t0 = self.clock()
        self.start_wall = self.wallclock().isoformat()
        self.guard.clock = self.clock
        self.guard.max_attempts = max(0, self.max_requests - self.prior_requests)
        self.guard.deadline = self.t0 + max(0.0, self.max_seconds - self.prior_seconds)
        self._save_state()
        for it in self.items:
            if is_done(self.data_dir, it):
                self.skipped.append(it.id)
            else:
                self._todo.append(it)
        self.out("items: %d total, %d cached (skipped), %d to fetch; %d connection(s); budget used before this run: "
                 "%d requests, %.0f s (caps %d / %d s)" % (len(self.items), len(self.skipped), len(self._todo),
                                                           self.connections, self.prior_requests, self.prior_seconds,
                                                           self.max_requests, self.max_seconds))
        threads = [threading.Thread(target=self._worker, name="s1-worker-%d" % k, daemon=True)
                   for k in range(self.connections if self._todo else 0)]
        try:
            for t in threads:
                t.start()
            for t in threads:
                while t.is_alive():
                    t.join(0.05)
        except BaseException as e:                               # Ctrl-C in the main thread
            self._signal_stop(StopRun("interrupted", "%s in the main thread" % type(e).__name__))
            for t in threads:
                while t.is_alive():
                    t.join(0.05)                                 # in-flight attempts finish, none new start
            self.status = "interrupted"
            self._save_state()
            raise
        if self.fatal is not None:                               # KeyboardInterrupt / SystemExit seen by a worker
            self.status = "interrupted"
            self._save_state()
            raise self.fatal
        if self.stop is not None:
            self.status = "stopped"
            self.out("STOP [%s] %s" % (self.stop.kind, self.stop.reason))
        elif self._limited:
            self.status = "limited"
        else:
            self.status = "complete"
        self._save_state()
        if self.fetch_stats:
            self.out("fetched this run: %d item(s), %d page(s), %d row(s)" % (
                len(self.fetch_stats), sum(p for _i, p, _r, _z in self.fetch_stats),
                sum(r for _i, _p, r, _z in self.fetch_stats)))
        r, s = spent(self.history + [self._entry()])
        self.out("status=%s; this run: %d requests, %.0f s; cumulative: %d / %d requests, %.0f / %d s" % (
            self.status, self.guard.attempts, self.clock() - self.t0, r, MAX_REQUESTS, s, MAX_SECONDS))
        return 1 if self.stop is not None else 0


def run_download(data_dir=DATA_DIR, selection_dir=SELECTION_DIR, transport=None, client_kw=None,
                 clock=time.monotonic, wallclock=None, max_requests=MAX_REQUESTS, max_seconds=MAX_SECONDS,
                 max_items=None, only=None, connections=MAX_CONNECTIONS, out=print, cal=None):
    """The `run` subcommand. The client (and with it the .env keys) is built only when an item has to be fetched.
    Everything that can be refused (corrupt run_state, conflicting run_config, bad --only) is checked BEFORE
    run_config is created."""
    data_dir = Path(data_dir)
    cal = load_calendar() if cal is None else cal
    load_run_state(data_dir)                                   # StateError before anything is created
    check_state_not_deleted(data_dir)                          # ... also when the state file was deleted
    wall = wallclock or (lambda: datetime.now(timezone.utc))
    all_items = build_items(selection_dir, cal)
    if config_path(data_dir).exists():
        ensure_run_config(data_dir, all_items, wall)           # validates; never rewrites
    items = select_items(all_items, only)
    data_dir.mkdir(parents=True, exist_ok=True)
    ensure_run_config(data_dir, all_items, wall)
    if not state_path(data_dir).exists():                      # from now on config-without-state means "deleted"
        atomic_write_text(state_path(data_dir), json.dumps({"history": [], "cumulative": {
            "requests": 0, "seconds": 0.0, "invocations": 0,
            "caps": {"max_requests": MAX_REQUESTS, "max_seconds": MAX_SECONDS}}}, indent=1))
    guard = TransportGuard(transport if transport is not None else ac._urllib_transport, clock)
    kw = dict(client_kw or {})

    def make_client(g):
        return AlpacaClient(transport=g, timeout=CLIENT_TIMEOUT_S, **kw)

    runner = Runner(data_dir, items, guard, make_client, clock=clock, wallclock=wall, max_requests=max_requests,
                    max_seconds=max_seconds, max_items=max_items, connections=connections, out=out)
    return runner.run()


# ------------------------------------------------------------------------------------------------------ plan
def pages_for_day(full1m_dir, item):
    """Estimated trades pages of one day: sum of the bars' `n` over the day's symbols for 09:30-11:29 ET, divided by
    10,000 and rounded up. Returns (pages, sum_n) or (None, None) when the day's 1-min file is missing."""
    p = Path(full1m_dir) / (item.id + ".parquet")
    if not p.is_file():
        return None, None
    b = pd.read_parquet(p, columns=["symbol", "t", "n"])
    b = b[b["symbol"].isin(item.symbols)]
    et = pd.DatetimeIndex(pd.to_datetime(b["t"], utc=True)).tz_convert(ET)
    mod = (et.hour * 60 + et.minute).to_numpy()
    total = float(b["n"].to_numpy(dtype="float64")[(mod >= 570) & (mod <= 689)].sum())
    return max(1, math.ceil(total / LIMIT)), total


def run_plan(data_dir=DATA_DIR, selection_dir=SELECTION_DIR, full1m_dir=FULL1M_DIR, days=None, first=None,
             brief=False, out=print, cal=None):
    """Offline. Builds no client and writes nothing (the data directory is not even created)."""
    cal = load_calendar() if cal is None else cal
    items = build_items(selection_dir, cal)
    out("items (trading days with a selection file, %s..%s): %d   [D-Q63 expects %d]" % (
        START, END, len(items), EXPECTED_ITEMS))
    if len(items) != EXPECTED_ITEMS:
        out("WARNING: %d items, not the %d of D-Q63" % (len(items), EXPECTED_ITEMS))
    if items:
        out("symbols per day: min %d, max %d; window %s; limit %d; sort asc; feed=sip/asof=- forced by the client" % (
            min(len(i.symbols) for i in items), max(len(i.symbols) for i in items), WINDOW_TEXT, LIMIT))
    cp = config_path(data_dir)
    out("run_config.json: %s" % ("exists (frozen)" if cp.exists() else "not present (`run` would create it once)"))
    sel = select_items(items, days) if days else items
    if first:
        sel = sel[:first]
    est, missing, sums = [], [], []
    for it in sel:
        pg, tot = pages_for_day(full1m_dir, it)
        if pg is None:
            missing.append(it.id)
        else:
            est.append((it, pg))
            sums.append(tot)
    if est:
        mean_pages = sum(pg for _i, pg in est) / len(est)
    else:
        mean_pages = 0.0
    total = sum(pg for _i, pg in est) + int(round(mean_pages * len(missing)))
    shown = est
    if brief and len(est) > 8:
        shown = est[:3] + [None] + est[-3:]
    for e in shown:
        if e is None:
            out("  ...")
            continue
        out("  %s  symbols=%d  pages=%d" % (e[0].id, len(e[0].symbols), e[1]))
    if missing:
        out("WARNING: no 1-min file for %d day(s) (%s...); estimated with the mean of the others" % (
            len(missing), ", ".join(missing[:3])))
    conservative = total + len(sel)
    out("days in this plan: %d; pages per day: mean %.1f, max %d; total bars' n over the windows: %.0f" % (
        len(sel), mean_pages, max([pg for _i, pg in est], default=0), sum(sums)))
    out("request estimate = sum over days of ceil(sum of bar n / %d)   (the ceiling already includes the partial last "
        "page): %d   [plan: about 28,000-31,000; hard cap %d]" % (LIMIT, total, MAX_REQUESTS))
    out("conservative estimate, +1 request per day (bar n undercounts raw trades slightly: no-update and 11:30:00 "
        "prints; can tip a day over a multiple of %d): %d" % (LIMIT, conservative))
    for label, n in (("estimate", total), ("conservative", conservative)):
        seq = n * SECONDS_PER_PAGE
        par = seq / SPEEDUP_4
        out("time (%s) at %.2f s/page: sequential %.1f h; 4 connections (/%.1f) %.1f h; hard cap %.0f h" % (
            label, SECONDS_PER_PAGE, seq / 3600.0, SPEEDUP_4, par / 3600.0, MAX_SECONDS / 3600.0))
    if conservative > MAX_REQUESTS:
        out("WARNING: the estimate exceeds the request cap of %d" % MAX_REQUESTS)
    if conservative * SECONDS_PER_PAGE / SPEEDUP_4 > MAX_SECONDS:
        out("WARNING: the 4-connection time estimate exceeds the time cap")
    return {"items": items, "selected": sel, "pages": total, "pages_conservative": conservative,
            "hours_sequential": total * SECONDS_PER_PAGE / 3600.0,
            "hours_4conn": total * SECONDS_PER_PAGE / SPEEDUP_4 / 3600.0, "missing": missing}


# --------------------------------------------------------------------------------------------------------- qa
def _hhmm(k):
    return "%02d:%02d" % divmod(570 + int(k), 60)


def qa_symbol_day(ticks_sym, bars_sym, day):
    """Per-minute comparison (09:30-11:29) of engine volume vs bar volume for one symbol-day."""
    empty = pd.DataFrame({"t_ns": np.zeros(0, dtype="int64")})
    if len(ticks_sym):
        prepared = eng.prepare_trades(ticks_sym[["t_ns", "p", "s", "x", "i", "c", "z", "u"]].reset_index(drop=True), day)
    else:
        prepared = empty
    of1 = eng.orderflow_1min(prepared, bars_sym, day).iloc[:120]
    vol = (of1["vol_classified"] + of1["vol_auction"] + of1["vol_other_volume_only"]
           + of1["vol_unknown_code"]).to_numpy(dtype="int64")
    bar = of1["bar_volume"].to_numpy(dtype="float64")
    has = ~np.isnan(bar)
    ntr = of1["n_trades"].to_numpy()
    mism = has & (vol != np.where(has, bar, 0).astype("int64"))
    res = {"bars": int(has.sum()), "exact": int((has & ~mism).sum()), "mismatched": int(mism.sum()),
           "trades_no_bar": int(((~has) & (ntr > 0)).sum()), "or_missing_minutes": int((~has[:15]).sum()),
           "zero_trades": len(ticks_sym) == 0}
    res["worst"] = [{"minute": _hhmm(k), "engine": int(vol[k]), "bar": int(bar[k]), "diff": int(vol[k] - bar[k])}
                    for k in np.flatnonzero(mism)]
    return res


def run_qa(data_dir=DATA_DIR, selection_dir=SELECTION_DIR, full1m_dir=FULL1M_DIR, wallclock=None, out=print,
           cal=None):
    """Offline QA from the cache only; writes <data_dir>/qa.json. No strategy logic."""
    data_dir = Path(data_dir)
    cal = load_calendar() if cal is None else cal
    items = build_items(selection_dir, cal)
    cfg = _check_config(json.loads(config_path(data_dir).read_text(encoding="utf-8")), items)
    done = [it for it in items if is_done(data_dir, it)]
    missing_days = [it.id for it in items if not is_done(data_dir, it)]
    tot = Counter()
    zero_sd, or_fail, mism_sd, errors, worst = [], [], [], [], []
    by_day = {}
    for it in done:
        ticks = pd.read_parquet(parquet_path(data_dir, it))
        bars = pd.read_parquet(Path(full1m_dir) / (it.id + ".parquet")) if (
            Path(full1m_dir) / (it.id + ".parquet")).is_file() else None
        d = {"symbols": len(it.symbols), "zero_trade_symbols": [], "or_fail_symbols": [], "exact": 0, "mismatched": 0,
             "trades_no_bar": 0}
        if bars is None:
            errors.append({"day": it.id, "error": "no 1-min file"})
            by_day[it.id] = d
            continue
        groups = {s: g for s, g in ticks.groupby("symbol", sort=False)}
        for sym in it.symbols:
            tg = groups.get(sym, ticks.iloc[0:0])
            bg = bars[bars["symbol"] == sym]
            try:
                r = qa_symbol_day(tg, bg, it.day)
            except Exception as e:                                  # e.g. an unexpected `u`: counted, not hidden
                errors.append({"day": it.id, "symbol": sym, "error": "%s: %s" % (type(e).__name__, str(e)[:200])})
                continue
            tot["symbol_days"] += 1
            tot["bar_minutes_compared"] += r["bars"]
            for k in ("exact", "mismatched", "trades_no_bar"):
                tot[k] += r[k]
                d[k] += r[k]
            if r["zero_trades"]:
                tot["zero_trade_symbol_days"] += 1
                zero_sd.append({"day": it.id, "symbol": sym})
                d["zero_trade_symbols"].append(sym)
            if r["or_missing_minutes"]:
                tot["or_rule_fail_symbol_days"] += 1
                or_fail.append({"day": it.id, "symbol": sym, "missing_minutes": r["or_missing_minutes"]})
                d["or_fail_symbols"].append(sym)
            if r["mismatched"]:
                tot["symbol_days_with_mismatch"] += 1
                mism_sd.append({"day": it.id, "symbol": sym, "mismatched_minutes": r["mismatched"]})
                worst.extend({"day": it.id, "symbol": sym, **w} for w in r["worst"])
        by_day[it.id] = d
        out("qa %s: %d symbol-days so far, mismatched minutes %d" % (it.id, tot["symbol_days"], tot["mismatched"]))
    worst.sort(key=lambda w: -abs(w["diff"]))
    mism_sd.sort(key=lambda w: -w["mismatched_minutes"])
    result = {"generated_utc": (wallclock or (lambda: datetime.now(timezone.utc)))().isoformat(),
              "code_sha256": code_sha256(), "config": cfg,
              "coverage": {"items_expected": len(items), "items_done": len(done), "days_missing": missing_days[:MAX_LISTED],
                           "days_missing_n": len(missing_days)},
              "totals": {k: int(tot[k]) for k in ("symbol_days", "bar_minutes_compared", "exact", "mismatched",
                                                  "trades_no_bar", "zero_trade_symbol_days",
                                                  "or_rule_fail_symbol_days", "symbol_days_with_mismatch")},
              "rule": "engine volume = vol_classified + vol_auction + vol_other_volume_only + vol_unknown_code "
                      "(prepare_trades + orderflow_1min) vs the 1-min bar volume, minutes 09:30-11:29 where a bar "
                      "exists; OR rule = a symbol-day fails (D-Q64) when any of 09:30-09:44 has no 1-min bar "
                      "(counts only)",
              "worst_minutes": worst[:100], "symbol_days_with_mismatch": mism_sd[:MAX_LISTED],
              "zero_trade_symbol_days": zero_sd[:MAX_LISTED], "or_rule_fail_symbol_days": or_fail[:MAX_LISTED],
              "errors": errors[:MAX_LISTED], "errors_n": len(errors), "by_day": by_day}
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
    p = argparse.ArgumentParser(description="S1 tick download (P4.1)")
    sub = p.add_subparsers(dest="cmd", required=True)
    pp = sub.add_parser("plan", help="offline: items, per-day page estimate, totals (no client, nothing written)")
    pp.add_argument("--days", nargs="+", metavar="YYYY-MM-DD", default=None, help="restrict to these days")
    pp.add_argument("--first", type=_positive_int, default=None, help="restrict to the first N days")
    pp.add_argument("--brief", action="store_true", help="print only the first and last 3 days")
    pr = sub.add_parser("run", help="download (network); resumable; cumulative caps; threaded days")
    pr.add_argument("--max-requests", type=_lowered(MAX_REQUESTS, int), default=MAX_REQUESTS,
                    help="cumulative request cap (lower only; default %d)" % MAX_REQUESTS)
    pr.add_argument("--max-seconds", type=_lowered(MAX_SECONDS, float), default=MAX_SECONDS,
                    help="cumulative wall-time cap in s (lower only; default %d)" % MAX_SECONDS)
    pr.add_argument("--max-items", type=_positive_int, default=None,
                    help="stop cleanly after starting this many new day-items (e.g. 3 for the smoke run)")
    pr.add_argument("--only", nargs="+", metavar="YYYY-MM-DD", default=None,
                    help="fetch exactly these day-items in this order")
    pr.add_argument("--connections", type=_lowered(MAX_CONNECTIONS, int), default=MAX_CONNECTIONS,
                    help="worker threads / parallel connections, 1..%d (default %d)" % (MAX_CONNECTIONS, MAX_CONNECTIONS))
    sub.add_parser("qa", help="offline: write data/s1/qa.json from the cache")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "plan":
            run_plan(DATA_DIR, SELECTION_DIR, FULL1M_DIR, days=args.days, first=args.first, brief=args.brief)
            return 0
        if args.cmd == "run":
            return run_download(DATA_DIR, SELECTION_DIR, max_requests=args.max_requests,
                                max_seconds=args.max_seconds, max_items=args.max_items, only=args.only,
                                connections=args.connections)
        run_qa(DATA_DIR, SELECTION_DIR, FULL1M_DIR)
        return 0
    except KeyboardInterrupt:
        print("interrupted")
        return 130
    except (ConfigConflict, StateError, SelectionError) as e:
        print("REFUSED: %s" % scrub(e))
        return 2


if __name__ == "__main__":
    sys.exit(main())
