"""Ticket P4.2 - download the quotes (09:30-11:30 ET) of the 50 Lee-Ready robustness symbol-days (D-Q68).

Subcommands
  plan  offline, builds no client, writes nothing: the 50 items and a request estimate from the cached ticks
        (quotes ~ 2x trades, spike) -> ceil(2 x trades of that symbol-day / 10,000).
  run   the ONLY network step of P4.2. Quotes endpoint only (ofl.alpaca_client.QUOTES_URL, already allowlisted,
        feed=sip / asof=- forced by the client), one single-symbol request series per item, sequential (1 connection).

Binding rules (docs/decisions.md)
  D-Q68  quotes 09:30:00-11:30:00 ET for the 50 (date, symbol) rows of docs/reference/s1_leeready_sample.csv, hard caps
         1,000 requests and 60 minutes (3,600 s) CUMULATIVE over all invocations (data/s1/quotes_run_state.json, an
         append-only per-invocation history), not raisable from the command line (only lowered).
  D-Q32 / D-Q43  the quotes are used exactly as returned (every quote kept, in the order returned, condition codes
         ignored): nothing is filtered, de-duplicated or re-sorted here.
  D-Q23  research only.

Same design as tools/download_s1_ticks.py (self-contained, nothing imported from it): the guard counts every HTTP attempt
before it is made, halts on the first 429 without letting the client retry, a partial item is never saved, the meta JSON
is written last as the done marker, a corrupt run_state - or a deleted one while a run_config / cached item exists - is
refused before anything is created, the client is built lazily, the tool's code hash is informational (recorded per
invocation in the run_state history, not compared in run_config).

Imports ofl.* only (spike/phase1_spike.py is NOT imported).
Run: .venv\\Scripts\\python.exe -B tools\\download_s1_quotes.py plan | run
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
import time
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ofl import alpaca_client as ac                                        # noqa: E402
from ofl.alpaca_client import AlpacaClient, ApiError, AuthError, RetriesExhausted, scrub   # noqa: E402
from ofl.calendar_nyse import is_holiday, load_calendar                    # noqa: E402
from ofl.config import ET, atomic_write_parquet, atomic_write_text          # noqa: E402

# ----------------------------------------------------------------------------------------------- constants
DATA_DIR = ROOT / "data" / "s1"
SAMPLE_CSV = ROOT / "docs" / "reference" / "s1_leeready_sample.csv"

N_ITEMS = 50                        # D-Q68
LIMIT = 10000                       # quotes endpoint maximum; "total number of data points, not per symbol"
MAX_REQUESTS = 1000                 # D-Q68, cumulative
MAX_SECONDS = 3600                  # 60 minutes, cumulative
QUOTES_PER_TRADE = 2.0              # spike: quotes ~ 2x trades
SECONDS_PER_PAGE = 5.06             # ASSUMPTION: the trades measure (P1.10); P1.6 saw quote pages of ~5 s as well
CLIENT_TIMEOUT_S = 120
WINDOW_START = (9, 30, 0)
WINDOW_END = (11, 30, 0)
WINDOW_TEXT = "09:30:00-11:30:00 ET inclusive"
SAMPLE_START = date(2024, 1, 2)     # D-Q62 range of the universe
SAMPLE_END = date(2026, 10, 12)
SAMPLE_SOURCE = "docs/reference/s1_leeready_sample.csv"
QUOTE_DTYPES = {"t_ns": "int64", "bid_p": "float64", "bid_s": "int64", "ask_p": "float64", "ask_s": "int64",
                "bx": object, "ax": object, "c": object, "z": object}
CONFIG_KEYS = frozenset({"window_et", "sample_source", "url", "n_items", "items_sha256", "created_utc",
                         "code_sha256"})
INT64_MAX = 2 ** 63 - 1


class ConfigConflict(RuntimeError):
    """quotes_run_config.json exists with content that does not match the frozen design."""


class StateError(RuntimeError):
    """quotes_run_state.json is unreadable, or missing while a config / cached item exists."""


class SelectionError(ValueError):
    """Bad `--only` list."""


class SampleError(ValueError):
    """The sample CSV does not hold exactly the 50 unique (date, symbol) pairs of D-Q68."""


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


def code_sha256():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _et_ns(d, hms):
    return int(datetime(d.year, d.month, d.day, *hms, tzinfo=ET).timestamp()) * 10 ** 9


# ----------------------------------------------------------------------------------------------------- items
@dataclass(frozen=True)
class Item:
    id: str
    day: date
    symbol: str
    start_et: str
    end_et: str
    start_ns: int
    end_ns: int
    params: dict


def read_sample(path=SAMPLE_CSV, cal=None):
    """[(date, symbol)] in file order. Comment lines (#) are skipped. Fails loudly (SampleError) unless the data rows
    are exactly 50 unique (date, symbol) pairs on NYSE trading days inside the universe range."""
    cal = load_calendar() if cal is None else cal
    p = Path(path)
    if not p.is_file():
        raise SampleError("sample file not found: %s" % p)
    lines = [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    rows = list(csv.DictReader(lines))
    if not lines or [h.strip() for h in (lines[0].split(","))] != ["order", "date", "symbol"]:
        raise SampleError("sample header must be order,date,symbol")
    if len(rows) != N_ITEMS:
        raise SampleError("sample has %d data rows, expected %d" % (len(rows), N_ITEMS))
    pairs = []
    for k, r in enumerate(rows, 1):
        try:
            d = date.fromisoformat(r["date"].strip())
            order = int(r["order"])
        except (ValueError, TypeError, AttributeError):
            raise SampleError("sample row %d is malformed: %r" % (k, r))
        sym = (r["symbol"] or "").strip()
        if order != k:
            raise SampleError("sample row %d has order %d" % (k, order))
        if not sym or "," in sym or " " in sym:
            raise SampleError("sample row %d has a bad symbol %r" % (k, sym))
        if not (SAMPLE_START <= d <= SAMPLE_END) or d.weekday() >= 5 or is_holiday(d, cal):
            raise SampleError("sample row %d: %s is not an NYSE trading day in %s..%s" % (k, d, SAMPLE_START,
                                                                                         SAMPLE_END))
        pairs.append((d, sym))
    if len(set(pairs)) != N_ITEMS:
        raise SampleError("sample holds %d unique (date, symbol) pairs, expected %d" % (len(set(pairs)), N_ITEMS))
    return pairs


def build_items(sample_path=SAMPLE_CSV, cal=None):
    """One item per sample row: a single-symbol request, start D 09:30:00 ET, end D 11:30:00 ET (inclusive), limit
    10000, sort asc."""
    items = []
    for d, sym in read_sample(sample_path, cal):
        s_dt = datetime(d.year, d.month, d.day, *WINDOW_START, tzinfo=ET)
        e_dt = datetime(d.year, d.month, d.day, *WINDOW_END, tzinfo=ET)
        params = {"symbols": sym, "start": s_dt.isoformat(), "end": e_dt.isoformat(), "limit": LIMIT, "sort": "asc"}
        items.append(Item("%s_%s" % (d.isoformat(), sym), d, sym, s_dt.isoformat(), e_dt.isoformat(),
                          _et_ns(d, WINDOW_START), _et_ns(d, WINDOW_END), params))
    return items


def items_sha256(items):
    return hashlib.sha256("\n".join(i.id for i in items).encode()).hexdigest()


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
            raise SelectionError("unknown item %r (expected <YYYY-MM-DD>_<SYMBOL> of the sample)" % iid)
        seen.add(iid)
        out.append(by_id[iid])
    return out


# ----------------------------------------------------------------------------------------------- run_config
def config_path(data_dir):
    return Path(data_dir) / "quotes_run_config.json"


def _check_config(cfg, items):
    if not isinstance(cfg, dict) or set(cfg) != CONFIG_KEYS:
        raise ConfigConflict("quotes_run_config.json has unexpected keys: %s" % (
            sorted(cfg) if isinstance(cfg, dict) else cfg))
    fixed = {"window_et": WINDOW_TEXT, "sample_source": SAMPLE_SOURCE, "url": ac.QUOTES_URL, "n_items": len(items),
             "items_sha256": items_sha256(items)}
    for k, v in fixed.items():                    # code_sha256 is NOT compared: informational only
        if cfg[k] != v:
            raise ConfigConflict("quotes_run_config.json: %s is %r, expected %r" % (k, cfg[k], v))
    try:
        c = datetime.fromisoformat(cfg["created_utc"])
        if c.tzinfo is None:
            raise ValueError("no timezone")
    except (ValueError, TypeError) as e:
        raise ConfigConflict("quotes_run_config.json: unreadable created_utc (%s)" % e)
    if not isinstance(cfg["code_sha256"], str) or not cfg["code_sha256"]:
        raise ConfigConflict("quotes_run_config.json: code_sha256 missing")
    return cfg


def ensure_run_config(data_dir, items, wallclock=None):
    """Create data/s1/quotes_run_config.json ONCE (atomically) or validate and return the existing one."""
    path = config_path(data_dir)
    if path.exists():
        try:
            cfg = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as e:
            raise ConfigConflict("quotes_run_config.json is not valid JSON: %s" % e)
        return _check_config(cfg, items)
    now = (wallclock or (lambda: datetime.now(timezone.utc)))()
    cfg = {"window_et": WINDOW_TEXT, "sample_source": SAMPLE_SOURCE, "url": ac.QUOTES_URL, "n_items": len(items),
           "items_sha256": items_sha256(items), "created_utc": now.isoformat(), "code_sha256": code_sha256()}
    atomic_write_text(path, json.dumps(cfg, indent=1))
    return cfg


# ---------------------------------------------------------------------------------------------------- cache
def quotes_dir(data_dir):
    return Path(data_dir) / "quotes"


def parquet_path(data_dir, item):
    return quotes_dir(data_dir) / (item.id + ".parquet")


def meta_path(data_dir, item):
    return quotes_dir(data_dir) / (item.id + ".meta.json")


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


def empty_quotes():
    return pd.DataFrame({k: pd.Series([], dtype=v) for k, v in QUOTE_DTYPES.items()})


def normalize_page(page, symbol):
    """One quotes page {"quotes": {SYM: [{t,bp,bs,ap,as,bx,ax,c,z}]}, "next_page_token"} -> DataFrame (columns of
    QUOTE_DTYPES; `c` comma-joined as in the Phase 1 cache). Rows are kept exactly as returned and in the order
    returned. Strict (the docs list all nine fields as required): a missing/null/wrong-typed field, a negative price or
    size, or any symbol key other than the requested one raises ValueError, so the run stops and the item is not saved.
    ASSUMPTION: strictness beyond t (ticket) also covers bp/bs/ap/as/bx/ax/c/z; a price of 0 is valid ("no active
    bid/ask") and an empty condition list is accepted."""
    if not isinstance(page, dict) or not isinstance(page.get("quotes"), dict):
        raise ValueError("unexpected quotes page shape: %s" % (sorted(page) if isinstance(page, dict) else type(page)))
    cols = {k: [] for k in ("t", "bp", "bs", "ap", "as", "bx", "ax", "c", "z")}
    for sym, lst in page["quotes"].items():
        if sym != symbol:
            raise ValueError("symbol %r in a quotes page was not requested (asked for %r)" % (sym, symbol))
        if lst is None:
            continue
        if not isinstance(lst, list):
            raise ValueError("quotes of %s is not a list" % sym)
        for q in lst:
            try:
                for k in cols:
                    cols[k].append(q[k])
            except (KeyError, TypeError):
                raise ValueError("a %s quote lacks one of t/bp/bs/ap/as/bx/ax/c/z" % sym)
    if not cols["t"]:
        return empty_quotes()
    if not all(type(v) is str for k in ("t", "bx", "ax", "z") for v in cols[k]):
        raise ValueError("null or non-string t/bx/ax/z in a quotes page")
    if not all(type(v) is list and all(type(e) is str for e in v) for v in cols["c"]):
        raise ValueError("null or malformed condition list `c` in a quotes page")
    if not all(type(v) in (int, float) for k in ("bp", "ap") for v in cols[k]):
        raise ValueError("null or non-numeric bid/ask price in a quotes page")
    if not all(type(v) is int and 0 <= v <= INT64_MAX for k in ("bs", "as") for v in cols[k]):
        raise ValueError("null, negative or non-integer bid/ask size in a quotes page")
    bp, ap = np.asarray(cols["bp"], dtype="float64"), np.asarray(cols["ap"], dtype="float64")
    if not (np.isfinite(bp).all() and np.isfinite(ap).all() and (bp >= 0).all() and (ap >= 0).all()):
        raise ValueError("non-finite or negative bid/ask price in a quotes page")
    df = pd.DataFrame({"t_ns": parse_ts_ns(cols["t"]), "bid_p": bp, "bid_s": np.asarray(cols["bs"], dtype="int64"),
                       "ask_p": ap, "ask_s": np.asarray(cols["as"], dtype="int64"), "bx": cols["bx"],
                       "ax": cols["ax"], "c": [",".join(c) for c in cols["c"]], "z": cols["z"]})
    return df.astype(QUOTE_DTYPES)


def check_item_frame(df, item):
    """Stop (item not saved) on: a quote outside [09:30:00, 11:30:00] ET, or t decreasing in the order returned (equal
    timestamps are fine). Quotes are NOT de-duplicated: identical consecutive quotes are legitimate."""
    if len(df) == 0:
        return
    t = df["t_ns"].to_numpy()
    if bool(((t < item.start_ns) | (t > item.end_ns)).any()):
        raise ValueError("quotes outside 09:30:00-11:30:00 ET in %s" % item.id)
    d = np.diff(t)
    if bool((d < 0).any()):
        raise ValueError("quotes of %s go back in time in page order (row %d of %d) in %s" % (
            item.symbol, int(np.flatnonzero(d < 0)[0]) + 1, len(df), item.id))


def store_item(data_dir, item, df, pages, rows_per_page, requests, nbytes, seconds, aborted_earlier, wallclock=None):
    """Parquet first (atomic), meta JSON LAST (atomic) = the done marker. Zero quotes are allowed and recorded."""
    atomic_write_parquet(df, parquet_path(data_dir, item))
    meta = {"status": "ok", "id": item.id, "symbol": item.symbol, "date": item.day.isoformat(), "url": ac.QUOTES_URL,
            "params": item.params, "pages": pages, "rows_per_page": rows_per_page, "requests": requests,
            "requests_aborted_earlier": aborted_earlier, "requests_incl_aborted_earlier": requests + aborted_earlier,
            "seconds": round(seconds, 3), "bytes_received": nbytes, "rows": int(len(df)),
            "zero_quotes": len(df) == 0,
            "first_t_ns": int(df["t_ns"].min()) if len(df) else None,
            "last_t_ns": int(df["t_ns"].max()) if len(df) else None,
            "cached_file": item.id + ".parquet",
            "created_utc": (wallclock or (lambda: datetime.now(timezone.utc)))().isoformat()}
    atomic_write_text(meta_path(data_dir, item), json.dumps(meta, indent=1))
    return meta


# ---------------------------------------------------------------------------------------------- transport guard
class TransportGuard:
    """Counts every HTTP attempt BEFORE it is made (an interrupted or failing attempt stays counted), refuses attempts
    beyond the request cap or after the deadline, and halts on the FIRST 429 without letting the client see it, so its
    retry sleep never happens."""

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

    def __call__(self, method, url, headers, timeout):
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
            self.statuses["error"] += 1
            raise
        status = res[0]
        self.statuses[str(status)] += 1
        self.bytes += len(res[2] or b"")
        if status == 429:
            self.n429 += 1
            self.halt = HaltRun("rate_limited", "HTTP 429 received: stopped at once, no retry wait")
            raise HaltRun(self.halt.kind, self.halt.reason)
        return res


# ----------------------------------------------------------------------------------------------- run state
def state_path(data_dir):
    return Path(data_dir) / "quotes_run_state.json"


def load_run_state(data_dir):
    """{"history": [...]}. A missing file = no earlier invocation (but see check_state_not_deleted). An unreadable file
    RAISES: silently starting from zero would reset the cumulative budget."""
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
        raise StateError("quotes_run_state.json is unreadable (%s): the cumulative budget is unknown; fix or inspect "
                         "it by hand, the tool will not start from zero" % e)
    return st


def check_state_not_deleted(data_dir):
    """Refuse (StateError) when the config or any cached item exists but the state file is missing."""
    if state_path(data_dir).exists():
        return
    found = []
    if config_path(data_dir).exists():
        found.append("quotes_run_config.json")
    qd = quotes_dir(data_dir)
    if qd.is_dir() and (any(qd.glob("*.parquet")) or any(qd.glob("*.meta.json"))):
        found.append("cached items under quotes/")
    if found:
        raise StateError("quotes_run_state.json is missing but %s exist(s): the cumulative budget is unknown (was the "
                         "state deleted?); restore it from a backup or decide by hand, the tool will not start from "
                         "zero" % " and ".join(found))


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
        self.code_sha = code_sha256()                                  # which code fetched this chunk
        self.t0 = None
        self.start_wall = None
        self.fetched, self.skipped, self.aborted = [], [], []
        self.stop = None
        self.status = "running"

    def _check_budget(self):
        if self.prior_requests + self.guard.attempts >= self.max_requests:
            raise StopRun("budget_requests", "request cap reached: %d requests in total (cap %d, %d from earlier "
                                             "invocations)" % (self.prior_requests + self.guard.attempts,
                                                               self.max_requests, self.prior_requests))
        used = self.prior_seconds + (self.clock() - self.t0)
        if used >= self.max_seconds:
            raise StopRun("budget_time", "wall-time cap reached: %.0f s in total (cap %d s, %.0f s from earlier "
                                         "invocations)" % (used, self.max_seconds, self.prior_seconds))

    def _entry(self):
        return {"invocation": len(self.history) + 1, "start_utc": self.start_wall,
                "end_utc": self.wallclock().isoformat(), "status": self.status,
                "stop_kind": self.stop.kind if self.stop else None,
                "stop_reason": self.stop.reason if self.stop else None,
                "code_sha256": self.code_sha, "requests": self.guard.attempts,
                "seconds": round(self.clock() - self.t0, 3), "http_statuses": dict(self.guard.statuses),
                "n429": self.guard.n429, "bytes_received": self.guard.bytes,
                "caps": {"max_requests": self.max_requests, "max_seconds": self.max_seconds},
                "max_items": self.max_items, "items_fetched": list(self.fetched),
                "items_skipped_cached": len(self.skipped), "aborted_items": list(self.aborted)}

    def _save_state(self):
        hist = self.history + [self._entry()]
        r, s = spent(hist)
        cum = {"requests": r, "seconds": round(s, 3), "invocations": len(hist),
               "caps": {"max_requests": MAX_REQUESTS, "max_seconds": MAX_SECONDS}}
        atomic_write_text(state_path(self.data_dir), json.dumps({"history": hist, "cumulative": cum}, indent=1))

    def _fetch_item(self, item):
        if self.client is None:
            self.client = self.make_client(self.guard)
        t0 = self.clock()
        r0, b0 = self.guard.attempts, self.guard.bytes
        frames, rows_per_page = [], []
        for page in self.client.paginate(ac.QUOTES_URL, item.params):
            f = normalize_page(page, item.symbol)
            frames.append(f)
            rows_per_page.append(int(len(f)))
            self._save_state()                                    # attempts so far are on disk after every page
        df = pd.concat(frames, ignore_index=True) if frames else empty_quotes()
        if len(df) == 0:
            df = empty_quotes()
        check_item_frame(df, item)
        return df, len(rows_per_page), rows_per_page, self.guard.attempts - r0, self.guard.bytes - b0, \
            self.clock() - t0

    def _process(self, item):
        """Fetch and store one item; returns None, or the StopRun that ended it. A partial item is never saved.
        Ctrl-C / any BaseException: the in-flight attempts are accounted, the state is saved, then it propagates."""
        r0 = self.guard.attempts
        stop = None
        try:
            df, pages, rpp, nreq, nbytes, secs = self._fetch_item(item)
            meta = store_item(self.data_dir, item, df, pages, rpp, nreq, nbytes, secs,
                              int(self.aborted_before.get(item.id, 0)), self.wallclock)
            self.fetched.append(item.id)
            self.out("fetch  %-22s pages=%d requests=%d rows=%d%s %.1fs" % (
                item.id, pages, nreq, meta["rows"], " ZERO QUOTES" if meta["zero_quotes"] else "", secs))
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
        r, s = spent(self.history + [self._entry()])
        self.out("status=%s; this run: %d requests, %.0f s; cumulative: %d / %d requests, %.0f / %d s" % (
            self.status, self.guard.attempts, self.clock() - self.t0, r, MAX_REQUESTS, s, MAX_SECONDS))
        return 1 if stop is not None else 0


def run_download(data_dir=DATA_DIR, sample_path=SAMPLE_CSV, transport=None, client_kw=None, clock=time.monotonic,
                 wallclock=None, max_requests=MAX_REQUESTS, max_seconds=MAX_SECONDS, max_items=None, only=None,
                 out=print, cal=None):
    """The `run` subcommand. The client (and with it the .env keys) is built only when an item has to be fetched.
    Everything that can be refused (corrupt or deleted run_state, bad sample file, conflicting run_config, bad --only)
    is checked BEFORE the run_config is created."""
    data_dir = Path(data_dir)
    cal = load_calendar() if cal is None else cal
    load_run_state(data_dir)                                   # StateError before anything is created
    check_state_not_deleted(data_dir)
    wall = wallclock or (lambda: datetime.now(timezone.utc))
    all_items = build_items(sample_path, cal)                  # SampleError if the file is not the 50 unique pairs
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
                    max_seconds=max_seconds, max_items=max_items, out=out)
    return runner.run()


# ------------------------------------------------------------------------------------------------------ plan
def trades_of(data_dir, item):
    """Number of cached trades of the item's symbol on its day (data/s1/ticks/<D>.parquet), or None if not cached."""
    p = Path(data_dir) / "ticks" / (item.day.isoformat() + ".parquet")
    if not p.is_file():
        return None
    s = pd.read_parquet(p, columns=["symbol"])["symbol"]
    return int((s == item.symbol).sum())


def run_plan(data_dir=DATA_DIR, sample_path=SAMPLE_CSV, brief=False, out=print, cal=None):
    """Offline. Builds no client and writes nothing (the data directory is not even created). Reading the cached ticks
    for the estimate is allowed."""
    items = build_items(sample_path, cal)
    out("items (sample rows of %s): %d   [D-Q68 expects %d]" % (SAMPLE_SOURCE, len(items), N_ITEMS))
    out("window %s; single-symbol requests via the quotes endpoint; limit %d; sort asc; feed=sip/asof=- forced by "
        "the client; sequential" % (WINDOW_TEXT, LIMIT))
    cp = config_path(data_dir)
    out("quotes_run_config.json: %s" % ("exists (frozen)" if cp.exists() else "not present (`run` would create it once)"))
    rows, missing = [], []
    for it in items:
        n = trades_of(data_dir, it)
        if n is None:
            missing.append(it.id)
            rows.append((it, None, None))
        else:
            rows.append((it, n, max(1, math.ceil(QUOTES_PER_TRADE * n / LIMIT))))
    known = [pg for _i, _n, pg in rows if pg is not None]
    mean_pages = sum(known) / len(known) if known else 1.0
    total = sum(pg for _i, _n, pg in rows if pg is not None) + int(round(mean_pages * len(missing)))
    shown = rows
    if brief and len(rows) > 8:
        shown = rows[:3] + [None] + rows[-3:]
    for r in shown:
        if r is None:
            out("  ...")
        elif r[1] is None:
            out("  %-22s trades=?    est_pages=? (ticks not cached)" % r[0].id)
        else:
            out("  %-22s trades=%-7d est_pages=%d" % (r[0].id, r[1], r[2]))
    if missing:
        out("WARNING: no cached ticks for %d item(s) (%s...); estimated with the mean of the others" % (
            len(missing), ", ".join(missing[:3])))
    conservative = total + len(items)
    secs = total * SECONDS_PER_PAGE
    out("pages per item: mean %.1f, max %d; cached trades of the 50 symbol-days: %d" % (
        mean_pages, max(known, default=0), sum(n for _i, n, _p in rows if n is not None)))
    out("request estimate = sum over items of ceil(%.0f x trades / %d) (min 1; the ceiling covers the partial last "
        "page): %d   [hard cap %d]" % (QUOTES_PER_TRADE, LIMIT, total, MAX_REQUESTS))
    out("conservative estimate, +1 request per item (quote/trade ratio is only approximately %.0f): %d" % (
        QUOTES_PER_TRADE, conservative))
    out("time at %.2f s/page, sequential: %.1f min (conservative %.1f min); hard cap %d min" % (
        SECONDS_PER_PAGE, secs / 60.0, conservative * SECONDS_PER_PAGE / 60.0, MAX_SECONDS // 60))
    if conservative > MAX_REQUESTS:
        out("WARNING: the estimate exceeds the request cap of %d" % MAX_REQUESTS)
    if conservative * SECONDS_PER_PAGE > MAX_SECONDS:
        out("WARNING: the time estimate exceeds the time cap")
    return {"items": items, "pages": total, "pages_conservative": conservative, "minutes": secs / 60.0,
            "missing": missing}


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
    p = argparse.ArgumentParser(description="S1 Lee-Ready sample quotes download (P4.2)")
    sub = p.add_subparsers(dest="cmd", required=True)
    pp = sub.add_parser("plan", help="offline: the 50 items and the request estimate (no client, nothing written)")
    pp.add_argument("--brief", action="store_true", help="print only the first and last 3 items")
    pr = sub.add_parser("run", help="download (network); resumable; cumulative caps; sequential")
    pr.add_argument("--max-requests", type=_lowered(MAX_REQUESTS, int), default=MAX_REQUESTS,
                    help="cumulative request cap (lower only; default %d)" % MAX_REQUESTS)
    pr.add_argument("--max-seconds", type=_lowered(MAX_SECONDS, float), default=MAX_SECONDS,
                    help="cumulative wall-time cap in s (lower only; default %d)" % MAX_SECONDS)
    pr.add_argument("--max-items", type=_positive_int, default=None, help="stop cleanly after this many new items")
    pr.add_argument("--only", nargs="+", metavar="ITEM", default=None,
                    help="fetch exactly these items in this order, ITEM = <YYYY-MM-DD>_<SYMBOL>")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "plan":
            run_plan(DATA_DIR, SAMPLE_CSV, brief=args.brief)
            return 0
        return run_download(DATA_DIR, SAMPLE_CSV, max_requests=args.max_requests, max_seconds=args.max_seconds,
                            max_items=args.max_items, only=args.only)
    except KeyboardInterrupt:
        print("interrupted")
        return 130
    except (ConfigConflict, StateError, SelectionError, SampleError) as e:
        print("REFUSED: %s" % scrub(e))
        return 2


if __name__ == "__main__":
    sys.exit(main())
