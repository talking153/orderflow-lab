"""Phase 1 data spike (card P1.5): the fixed sample of docs/phase1_plan.md, fetched through the copied
Alpaca client (GET only), cached item by item under data/spike/, and turned into the measurements for
questions 4-10 in data/spike/results.json.

Subcommands
  plan     offline: print every request item `run` would make, with an estimate of pages. No client.
  run      REAL: fetch the sample (resumable: a finished item is never fetched again), then analyze.
           Budget (docs/phase1_plan.md): hard cap 800 requests and 15 minutes for the WHOLE spike (cumulative
           over all `run` invocations, see run_state.json) -> abort cleanly (cached items stay). The first HTTP
           429 stops the run at once. Any 401/403 stops the run, except 403 on the QUOTES endpoint (= answer 6,
           NOT AVAILABLE; the run continues). RetriesExhausted / any other API error stops the run.
  analyze  offline: recompute results.json from the cached files only. No client.

The AlpacaClient is constructed ONLY inside `run` (never by plan, analyze, --dry-run, or at import).
Nothing in this file reads or prints API keys.

ASSUMPTION list (also repeated in results.json["assumptions"]):
  A1  Trade/quote windows: the ticket's full-session end 16:00:59 ET is INCLUSIVE in the API, which would drop
      trades in 16:00:59.000-16:00:59.999 (they belong to the 16:00 minute bar). The requested end is
      therefore 16:00:59.999999 ET (microsecond RFC-3339). All other window ends are used as written.
  A2  Q5 compares only minutes that lie completely inside the requested window (minute start >= window start
      and minute end - 1 microsecond <= window end), so a minute cut by a window end is not compared.
  A3  A trade condition code that is not in the FAQ table is treated as "updates everything" (nothing is
      known about it) and counted under unknown_codes. A code listed in the table but not for the trade's
      tape uses the table row of that code that is listed (the volume rule never differs by tape).
  A4  Tick rule (D-Q3) population = "tick-eligible" trades: no `u`, every condition updates minute-bar volume
      AND price (strictest rule), and not an auction print (conditions O, 5, 6). Everything else that counts
      in volume (volume-only conditions such as I/C/R, auction prints) is "unclassified" (delta 0) and does
      not move the tick-rule reference price. The first eligible trade of the item is unclassified; zero
      ticks carry the last non-zero direction.
  A5  Roll-up volume/trade count = trades that update minute-bar volume per the FAQ table and have no `u`
      (the Q5 variant iii set), so buy + sell + unclassified volume = volume.
  A6  Quote rule: the latest quote strictly before the trade (no search further back). A quote with
      bid <= 0, ask <= 0 or bid > ask (crossed) is unusable, a locked quote (bid == ask) and a trade with no
      earlier quote are not decided by the quote either: all of these fall back to the tick rule and are
      reported per reason (crossed_or_zero_quote, locked_quote, no_quote_before_trade; see A13).
  A7  Page estimates for the plan: SPY/QQQ from the daily-bar trade count n (an upper bound, n includes
      extended hours) divided by the page limit; stocks 5 pages each and quotes 30 (SPY) / 8 (stock) pages are
      GUESSES (no data to estimate them from).
  A8  A quotes item stops after QUOTES_MAX_PAGES pages (saved as truncated) so one huge window cannot eat the
      whole budget. The truncation is reported; Q7 then uses only the covered part of the window.
  A9  Q10 trading days come from ofl.calendar_nyse / docs/reference/nyse_calendar.csv (weekdays minus holidays;
      an early-close day counts as a session). Bars per early-close day are scaled by EARLY_CLOSE_BAR_FRACTION
      (210/391) from the measured bars per normal day.
  A10 Listing-exchange mapping for the Q9 primary closing print: SPY -> NYSE Arca ("P"), QQQ -> Nasdaq ("Q").
      If that exchange's print is missing it is flagged and the first condition-6 print of any exchange is shown
      as a labelled fallback.
  A11 Hard stops live in a transport guard wrapped around the transport handed to AlpacaClient (ofl is not
      modified): the guard refuses any HTTP attempt beyond the cumulative request cap or after the cumulative
      wall-time deadline, and the FIRST HTTP 429 halts the run at once (no retry wait): our own limiter keeps us
      at 180/min, so any 429 is unexplained. The halt is a BaseException (SpikeHalt) so the client's retry loop
      cannot swallow it. The client timeout is set to 60 s (default 120). Worst-case wall-time overrun of the
      15-minute cap = one in-flight attempt (60 s) + one client back-off or limiter wait (<= 60 s) = 120 s
      (OVERRUN_BOUND_S, reported in results.json).
  A12 Caps (800 requests, 15 minutes) are cumulative over ALL `run` invocations (run_state.json history);
      --max-requests / --max-seconds are cumulative totals and may only be lowered. Wall time counts the
      time spent inside `run` only, not the pauses between invocations. Request counts are HTTP attempts
      (retries and aborted/unsaved attempts included).
  A13 Q7 quote-rule variants: "spec" (docs/orderflow_engine_spec.md section 1: price >= ask buy, <= bid sell,
      strictly inside -> tick-rule fallback) and "lee_ready" (price > midpoint buy, < midpoint sell, == midpoint
      -> tick-rule fallback; equality within 1e-9). For both: locked quote (bid == ask), crossed or zero quote and
      "no quote before the trade" fall back to the tick rule and are reported per reason. Agreement = volume
      where the quote decided and its class equals the pure tick-rule class, over trades both classify.
  A14 Q6 per-minute quote counts use the whole minutes [start, end) of the window and include zero-quote minutes;
      a quote at exactly the (inclusive) window end is not in the per-minute statistics.
  A15 Budget extension D-Q34 (EXTENSIONS table, not settable from the CLI): `run --extension D-Q34` uses the
      extension's own caps (300 requests / 1,200 s) minus what earlier invocations under the same extension
      spent; the spent base caps do not count and are not touched. The extension is valid only for its items.
  A16 Card P1.10 / D-Q35 concurrency: the items of one configuration (c1, c2, c4) run in a ThreadPoolExecutor of
      that many workers, one configuration at a time, then the 10 Stocks-in-Play items one after another. The
      transport guard is thread-safe (one lock: attempt counter, cap/deadline check, halt flag, attempt records).
      Guaranteed: attempts never exceed the cumulative cap; the first 429, auth error, cap or deadline halts the
      guard so NO thread issues another request; a partial item is never saved as done; per-item request and byte
      counts come from per-thread counters; the run_state history entry counts every attempt of every thread. On
      Ctrl-C the main thread halts the guard, waits for the in-flight attempts to finish (they are counted) and
      records the aborted items; best effort: attempts in flight at that moment finish, none new start.
  A17 P1.10 slices end at HH:59:59.999999 (A1 convention) and the last slice at 16:00:59.999999. Per-configuration
      wall seconds = first attempt start to last attempt end (monotonic clock, all slices); the latency of a page
      = the transport call of that attempt (the client's own rate-limit wait is outside it).
  A18 P1.10 Stocks-in-Play sample: pairs = sorted (date, symbol) over every selection/top20_*.parquet (date taken
      from the file name, symbol from the `symbol` column), minus (2026-04-16, NEXA) and (2026-04-16, ORCU);
      random.Random(20261024).sample(pairs, 10), run in sample order; the pinned result is P110_SIP_PINNED.
  A19 P1.10 S1 estimate: pages per symbol-day from all 12 measured stock symbol-days (2 base + 10 new); sequential
      seconds per page = sum(seconds)/sum(pages) over those 12 items; parallel seconds per page = 60 / best measured
      pages-per-minute of c1/c2/c4 (SPY full pages), never below the 180/min floor; applying the SPY page rate to
      the smaller stock pages is an assumption.
  A20 Existing analysis blocks ignore the P1.10 items (role p110_*): they are reported only in results["p1_10"].
"""
import argparse
import json
import math
import random
import re
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ofl import alpaca_client as ac                                            # noqa: E402
from ofl import calendar_nyse as cal                                           # noqa: E402
from ofl.alpaca_client import (AlpacaClient, ApiError, AuthError, RetriesExhausted, scrub,   # noqa: E402,F401
                               BARS_URL, TRADES_URL, QUOTES_URL, AUCTIONS_URL,
                               CONDITIONS_TRADE_URL, CONDITIONS_QUOTE_URL)
from ofl.config import ET, RATE_PER_MIN, atomic_write_parquet, atomic_write_text   # noqa: E402

LIMIT = 10000
MAX_REQUESTS = 800                 # docs/phase1_plan.md STOP rule
MAX_SECONDS = 15 * 60
PLAN_BUDGET = 460                  # docs/phase1_plan.md "about 460 requests"
QUOTES_MAX_PAGES = 150             # A8
NS_MIN = 60_000_000_000
MB = 1_000_000.0                   # "MB" in this file = 10^6 bytes
REGULAR_MINUTES = 390

D_NORMAL = date(2026, 4, 16)
D_HEAVY = date(2025, 4, 7)
D_HIST = date(2016, 1, 4)
D_PRE = date(2015, 12, 31)

FULL_START, FULL_END = "09:30:00", "16:00:59.999999"       # A1
STOCK_START, STOCK_END = "09:30:00", "11:30:00"
SPY_Q_START, SPY_Q_END = "15:25:00", "15:35:00"
STK_Q_START, STK_Q_END = "09:40:00", "09:50:00"
HIST_START, HIST_END = "09:30:00", "09:40:00"

# Fallback daily trade counts (docs/phase1_plan.md) used only when the daily file is missing.
FALLBACK_N = {("SPY", "2026-04-16"): 620248, ("SPY", "2025-04-07"): 2517692, ("QQQ", "2026-04-16"): 510000}
EST_STOCK_PAGES = 5                # A7
EST_QUOTE_PAGES = {"spy": 30, "stock": 8}

Q10_TRADES_RANGE = (date(2024, 1, 2), date(2026, 10, 12))
Q10_BARS_RANGE = (date(2016, 1, 4), date(2026, 10, 12))
# Budget extensions (D-Q34, approved by the owner): a constant table, NOT settable from the CLI. An extension is a separate
# budget valid only for its items; the base caps (MAX_REQUESTS / MAX_SECONDS) stay spent and cumulative.
EXTENSIONS = {
    "D-Q34": {"requests": 300, "seconds": 1200,
              "items": ["quotes_SPY_2026-04-16", "quotes_NEXA_2026-04-16"],
              "text": "one extra budget of 300 requests / 20 minutes (1,200 s), valid ONLY for the items "
                      "quotes_SPY_2026-04-16 and quotes_NEXA_2026-04-16; the heavy SPY day (trades_SPY_2025-04-07) is "
                      "skipped (its cost is extrapolated from measured seconds per page)"},
    "D-Q35": {"requests": 300, "seconds": 1500, "items": lambda cfg: p110_item_ids(cfg),
              "text": "gap budget (card P1.10): about 300 requests / 25 minutes for (1) a parallel-connections "
                      "throughput test of the trades endpoint at 1, 2 and 4 concurrent connections (SPY 2026-04-13 / "
                      "04-14 / 04-15, 4 time slices each) and (2) trades 09:30-11:30 for 10 more Stocks-in-Play "
                      "symbol-days chosen with a fixed seed"}}
SKIPPED_BY_DECISION = {"trades_SPY_2025-04-07": "D-Q34"}

# Card P1.10 (D-Q35): parallel-connections test + 10 more Stocks-in-Play symbol-days (docs/phase1_plan.md)
P110_SEED = 20261024
P110_EXCLUDE = (("2026-04-16", "NEXA"), ("2026-04-16", "ORCU"))
P110_SIP_N = 10
P110_SLICES = (("09:30:00", "10:59:59.999999"), ("11:00:00", "12:29:59.999999"),
               ("12:30:00", "13:59:59.999999"), ("14:00:00", "16:00:59.999999"))
P110_CONFIGS = (("c1", date(2026, 4, 13), 1, 666357), ("c2", date(2026, 4, 14), 2, 708768),
                ("c4", date(2026, 4, 15), 4, 708701))
# Result of p110_sip_pairs() on data/orbsip/selection (13,938 candidate pairs, 697 files), computed 2026-10-24 (A18);
# `plan --extension D-Q35` prints the live sample and says MATCH / MISMATCH against this list.
P110_SIP_PINNED = [
    ("2025-12-03", "BOX"),
    ("2024-07-30", "NEOG"),
    ("2026-05-15", "SPRY"),
    ("2024-03-28", "SMTC"),
    ("2025-01-02", "TMDX"),
    ("2026-02-13", "RXO"),
    ("2024-01-24", "EWBC"),
    ("2024-08-15", "STNE"),
    ("2025-09-19", "ZWS"),
    ("2026-07-08", "CORO"),
]
EARLY_CLOSE_BAR_FRACTION = 210.0 / 391.0      # A9
OVERRUN_BOUND_S = 120              # A11
CLIENT_TIMEOUT_S = 60              # A11
LISTING_EXCHANGE = {"SPY": "P", "QQQ": "Q"}      # A10

# ------------------------------------------------------------------------------------------------
# FAQ condition table (minute-bar rules). Source: docs/reference/alpaca_api.md section 4.2, which copies
# https://docs.alpaca.markets/us/docs/market-data-faq.md "How are bars aggregated?" (accessed 2026-10-19).
# Columns: code, Alpaca description, tapes, bar type (M minute, D daily, MD both), update open/close,
# update high/low, update volume.  G = updates, Y = updates open/close only if first trade of the bar,
# R = does not update.  "A trade can have more than one condition. In this case the strictest rule is
# applied." (same page).  The trade count n of a bar follows the volume rule.
# ------------------------------------------------------------------------------------------------
FAQ_TABLE = [
    (" ", "Regular Sale", "AB", "MD", "G", "G", "G"),
    ("@", "Regular Sale", "CO", "MD", "G", "G", "G"),
    ("A", "Acquisition", "C", "MD", "G", "G", "G"),
    ("B", "Average Price Trade", "AB", "MD", "R", "R", "G"),
    ("B", "Bunched Trade", "C", "MD", "G", "G", "G"),
    ("C", "Cash Sale", "ABCO", "MD", "R", "R", "G"),
    ("D", "Distribution", "C", "MD", "G", "G", "G"),
    ("E", "Automatic Execution", "AB", "MD", "G", "G", "G"),
    ("F", "Intermarket Sweep", "ABC", "MD", "G", "G", "G"),
    ("G", "Bunched Sold Trade", "C", "M", "R", "R", "G"),
    ("G", "Bunched Sold Trade", "C", "D", "Y", "G", "G"),
    ("H", "Price Variation Trade", "ABC", "MD", "R", "R", "G"),
    ("I", "Odd Lot Trade", "ABCO", "MD", "R", "R", "G"),
    ("K", "Rule 127 or Rule 155", "ABC", "MD", "G", "G", "G"),
    ("L", "Sold Last", "ABC", "MD", "G", "G", "G"),
    ("M", "Market Center Official Close", "ABC", "MD", "R", "R", "R"),
    ("N", "Next Day", "ABCO", "MD", "R", "R", "G"),
    ("O", "Market Center Opening Trade", "ABC", "MD", "G", "G", "G"),
    ("P", "Prior Reference Price", "ABCO", "M", "R", "R", "G"),
    ("P", "Prior Reference Price", "ABCO", "D", "Y", "G", "G"),
    ("Q", "Market Center Official Open", "ABC", "MD", "R", "R", "R"),
    ("R", "Seller", "ABCO", "MD", "R", "R", "G"),
    ("T", "Extended Hours Trade", "ABCO", "M", "G", "G", "G"),
    ("T", "Extended Hours Trade", "ABCO", "D", "R", "R", "G"),
    ("U", "Extended Trading Hours", "ABCO", "MD", "R", "R", "G"),
    ("V", "Contingent Trade", "ABC", "MD", "R", "R", "G"),
    ("W", "Average Price Trade", "CO", "MD", "R", "R", "G"),
    ("X", "Cross Trade", "ABC", "MD", "G", "G", "G"),
    ("Y", "Yellow Flag Regular Trade", "C", "MD", "G", "G", "G"),
    ("Z", "Sold Out Of Sequence", "ABC", "M", "R", "R", "G"),
    ("Z", "Sold Out Of Sequence", "ABC", "D", "Y", "G", "G"),
    ("4", "Derivatively Priced", "ABC", "M", "R", "R", "G"),
    ("4", "Derivatively Priced", "ABC", "D", "Y", "G", "G"),
    ("5", "Market Center Reopening Trade", "ABC", "MD", "G", "G", "G"),
    ("6", "Market Center Closing Trade", "ABC", "MD", "G", "G", "G"),
    ("7", "Qualified Contingent Trade", "ABC", "MD", "R", "R", "G"),
    ("9", "Corrected Consolidated Close", "ABC", "M", "R", "R", "R"),
    ("9", "Corrected Consolidated Close", "ABC", "D", "G", "G", "R"),
]
FAQ_CODES = frozenset(r[0] for r in FAQ_TABLE)
_BAD = {"G": 0, "Y": 1, "R": 2}
AUCTION_CODES = frozenset({"O", "5", "6"})          # A4
CLOSE_CODES = frozenset({"6", "M", "9"})


@lru_cache(maxsize=None)
def minute_rule(code, tape):
    """(open/close, high/low, volume) rule letters for a minute bar, or None for a code not in the table (A3)."""
    rows = [r for r in FAQ_TABLE if r[0] == code and "M" in r[3]]
    if not rows:
        return None
    by_tape = [r for r in rows if tape and tape in r[2]]
    r = (by_tape or rows)[0]
    return r[4], r[5], r[6]


# ------------------------------------------------------------------------------------------------
# Time helpers (America/New_York, DST aware)
# ------------------------------------------------------------------------------------------------
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def et_dt(d, hhmmss):
    return datetime.combine(d, dtime.fromisoformat(hhmmss), tzinfo=ET)


def et_rfc3339(d, hhmmss):
    """ET wall-clock time on date d -> RFC-3339 string with the New York offset of that date (-05:00 / -04:00)."""
    return et_dt(d, hhmmss).isoformat()


def et_ns(d, hhmmss):
    """ET wall-clock time -> integer nanoseconds since the Unix epoch (exact, microsecond input)."""
    return ((et_dt(d, hhmmss).astimezone(timezone.utc) - _EPOCH) // timedelta(microseconds=1)) * 1000


def ns_to_et(ns):
    return pd.Timestamp(int(ns), tz="UTC").tz_convert(ET).isoformat()


def parse_ts_ns(values):
    """RFC-3339 strings (any mix of fractional digits) -> int64 nanoseconds since the epoch."""
    values = list(values)
    if not values:
        return np.zeros(0, dtype=np.int64)
    s = pd.to_datetime(pd.Series(values), utc=True, format="ISO8601")
    return s.dt.tz_convert(None).to_numpy().astype("datetime64[ns]").astype("int64")


# ------------------------------------------------------------------------------------------------
# Config + items
# ------------------------------------------------------------------------------------------------
@dataclass
class Config:
    out_dir: Path = ROOT / "data" / "spike"
    full1m_dir: Path = ROOT / "data" / "orbsip" / "raw" / "full1m"
    top20_path: Path = ROOT / "data" / "orbsip" / "selection" / "top20_2026-04-16.parquet"
    daily_path: Path = ROOT / "data" / "orbsip" / "daily" / "daily_raw_spy_qqq.parquet"
    selection_dir: Path = ROOT / "data" / "orbsip" / "selection"
    limit: int = LIMIT


@dataclass
class Item:
    id: str
    kind: str                     # trades | quotes | bars | auctions | conditions
    url: str
    params: dict
    est_pages: int
    est_note: str
    role: str
    symbol: str = ""
    date: str = ""
    start_et: str = ""
    end_et: str = ""
    start_ns: int = 0
    end_ns: int = 0
    max_pages: int = 0            # 0 = no per-item cap
    group: str = ""               # P1.10 configuration (c1/c2/c4): items of one group run in a thread pool
    concurrency: int = 1
    ext_only: str = ""            # item belongs only to this budget extension (not part of the default sample)

    def describe(self):
        return {"id": self.id, "kind": self.kind, "url": self.url, "params": self.params,
                "est_pages": self.est_pages, "role": self.role}


def read_daily(cfg):
    p = Path(cfg.daily_path)
    if not p.is_file():
        return None
    df = pd.read_parquet(p)
    df = df.copy()
    df["date"] = df["date"].astype(str).str[:10]
    return df


def daily_n(daily, sym, d):
    if daily is not None:
        r = daily[(daily["symbol"] == sym) & (daily["date"] == d.isoformat())]
        if len(r):
            return int(r["n"].iloc[0]), "daily-bar n"
    v = FALLBACK_N.get((sym, d.isoformat()))
    return (v, "docs/phase1_plan.md fallback n") if v else (0, "no n")


def read_ranks(cfg):
    df = pd.read_parquet(cfg.top20_path, columns=["rank", "symbol"])
    out = {}
    for rk in (1, 20):
        rows = df[df["rank"] == rk]
        if len(rows) != 1:
            raise ValueError("rank %d not found exactly once in %s" % (rk, cfg.top20_path))
        out[rk] = str(rows["symbol"].iloc[0])
    return out


def _win_item(iid, kind, url, base, d, a, b, est, note, role, sym, max_pages=0, limit=LIMIT):
    params = dict(base)
    params.update({"start": et_rfc3339(d, a), "end": et_rfc3339(d, b), "limit": limit, "sort": "asc"})
    return Item(iid, kind, url, params, est, note, role, sym, d.isoformat(), a, b, et_ns(d, a), et_ns(d, b),
                max_pages)


def build_items(cfg):
    """The fixed sample of docs/phase1_plan.md, in run order (cheap/essential first, huge items last)."""
    ranks = read_ranks(cfg)
    r1, r20 = ranks[1], ranks[20]
    daily = read_daily(cfg)
    lim = cfg.limit
    items = []
    # f. condition maps (6 GETs)
    for tick, url in (("trade", CONDITIONS_TRADE_URL), ("quote", CONDITIONS_QUOTE_URL)):
        for tape in ("A", "B", "C"):
            items.append(Item("conditions_%s_%s" % (tick, tape), "conditions", url, {"tape": tape}, 1,
                              "one flat JSON object", "conditions"))
    # e. bar history check
    for d in (D_HIST, D_PRE):
        items.append(_win_item("barhist_%s" % d.isoformat(), "bars", BARS_URL,
                               {"symbols": "SPY,QQQ", "timeframe": "1Min", "adjustment": "raw"},
                               d, HIST_START, HIST_END, 1, "<= 20 bars", "history", "SPY,QQQ", limit=lim))
    # g. auctions
    for d in (D_NORMAL, D_HEAVY):
        items.append(Item("auctions_%s" % d.isoformat(), "auctions", AUCTIONS_URL,
                          {"symbols": "SPY,QQQ", "start": et_rfc3339(d, "00:00:00"),
                           "end": et_rfc3339(d, "23:59:59.999999"), "limit": lim, "sort": "asc"},
                          1, "2 symbols x 1 day", "auctions", "SPY,QQQ", d.isoformat(), "00:00:00",
                          "23:59:59.999999", et_ns(d, "00:00:00"), et_ns(d, "23:59:59.999999")))
    # symbol-days for a (full session) and b (09:30-11:30)
    sample = [("SPY", D_NORMAL, "spy_normal", FULL_START, FULL_END),
              ("SPY", D_HEAVY, "spy_heavy", FULL_START, FULL_END),
              ("QQQ", D_NORMAL, "qqq", FULL_START, FULL_END),
              ("QQQ", D_HEAVY, "qqq_heavy", FULL_START, FULL_END),          # bars only (Q9 needs its 15:59 bar)
              (r1, D_NORMAL, "sip_rank1", STOCK_START, STOCK_END),
              (r20, D_NORMAL, "sip_rank20", STOCK_START, STOCK_END)]
    # c. 1-min bars for every symbol-day
    for sym, d, role, a, b in sample:
        items.append(_win_item("bars_%s_%s" % (sym, d.isoformat()), "bars", BARS_URL,
                               {"symbols": sym, "timeframe": "1Min", "adjustment": "raw"},
                               d, a, b, 1, "<= 391 bars", role, sym, limit=lim))
    # a, b. trades: small first, heavy SPY day last
    order = ["sip_rank1", "sip_rank20", "qqq", "spy_normal", "spy_heavy"]
    for role in order:
        sym, d, _, a, b = [s for s in sample if s[2] == role][0]
        if role.startswith("sip"):
            est, note = EST_STOCK_PAGES, "A7 guess"
        else:
            n, src = daily_n(daily, sym, d)
            est, note = max(1, math.ceil(n / lim)), "%s=%d / limit (upper bound)" % (src, n)
        items.append(_win_item("trades_%s_%s" % (sym, d.isoformat()), "trades", TRADES_URL,
                               {"symbols": sym}, d, a, b, est, note, role, sym, limit=lim))
    # d. quotes (D-Q3 calibration sample)
    items.append(_win_item("quotes_SPY_%s" % D_NORMAL.isoformat(), "quotes", QUOTES_URL, {"symbols": "SPY"},
                           D_NORMAL, SPY_Q_START, SPY_Q_END, EST_QUOTE_PAGES["spy"], "A7 guess",
                           "calibration_spy", "SPY", max_pages=QUOTES_MAX_PAGES, limit=lim))
    items.append(_win_item("quotes_%s_%s" % (r1, D_NORMAL.isoformat()), "quotes", QUOTES_URL, {"symbols": r1},
                           D_NORMAL, STK_Q_START, STK_Q_END, EST_QUOTE_PAGES["stock"], "A7 guess",
                           "calibration_rank1", r1, max_pages=QUOTES_MAX_PAGES, limit=lim))
    return items


@lru_cache(maxsize=8)
def _sip_pairs_cached(dir_str, nfiles, last_mtime):
    pairs = []
    for f in sorted(Path(dir_str).glob("top20_*.parquet")):
        d = f.stem[len("top20_"):]
        pairs += [(d, str(x)) for x in pd.read_parquet(f, columns=["symbol"])["symbol"]]
    return sorted(pairs)


def p110_sip_pairs(selection_dir, n=P110_SIP_N, seed=P110_SEED):
    """The (date, symbol) pairs of the 10 extra Stocks-in-Play items, deterministically (A18). Returns
    (sample, number of candidate pairs, number of files)."""
    files = sorted(Path(selection_dir).glob("top20_*.parquet"))
    pairs = _sip_pairs_cached(str(selection_dir), len(files), files[-1].stat().st_mtime_ns if files else 0)
    pairs = [x for x in pairs if x not in P110_EXCLUDE]
    return random.Random(seed).sample(pairs, n), len(pairs), len(files)


def build_p110_items(cfg):
    """Card P1.10 items in run order: c1, c2, c4 slices (SPY), then the Stocks-in-Play items."""
    daily = read_daily(cfg)
    items = []
    for name, d, workers, n_fallback in P110_CONFIGS:
        n, src = daily_n(daily, "SPY", d)
        n = n or n_fallback
        for k, (a, b) in enumerate(P110_SLICES, 1):
            it = _win_item("trades_SPY_%s_s%d" % (d.isoformat(), k), "trades", TRADES_URL, {"symbols": "SPY"}, d, a, b,
                           max(1, math.ceil(n / cfg.limit / len(P110_SLICES))),
                           "%s=%d / limit / 4 slices (upper bound)" % (src, n), "p110_" + name, "SPY", limit=cfg.limit)
            it.group, it.concurrency, it.ext_only = name, workers, "D-Q35"
            items.append(it)
    sample, _, _ = p110_sip_pairs(cfg.selection_dir)
    for d, sym in sample:
        it = _win_item("trades_%s_%s" % (sym, d), "trades", TRADES_URL, {"symbols": sym}, date.fromisoformat(d),
                       STOCK_START, STOCK_END, EST_STOCK_PAGES, "A7 guess", "p110_sip", sym, limit=cfg.limit)
        it.ext_only = "D-Q35"
        items.append(it)
    return items


def p110_item_ids(cfg):
    return [i.id for i in build_p110_items(cfg)]


def build_all_items(cfg):
    return build_items(cfg) + build_p110_items(cfg)


def ext_items(name, cfg=None):
    """Item ids of an extension (a list, or a function of the config for P1.10, whose sample comes from the data)."""
    it = EXTENSIONS[name]["items"]
    return list(it(cfg) if callable(it) else it)


def shown_extensions(history):
    """Extensions reported in run_state / results: D-Q34 always (as before), others once they have been used."""
    used = {h.get("extension") for h in history if h.get("extension")}
    return sorted((used | {"D-Q34"}) & set(EXTENSIONS))


def select_items(items, only=None, extension=None, cfg=None):
    """Items in the order given by `only` (default: the base sample in build order, or the extension's items for an
    extension). Raises ValueError on an unknown id, or on an id outside the extension's items."""
    by_id = {i.id: i for i in items}
    if extension is not None:
        if extension not in EXTENSIONS:
            raise ValueError("unknown extension %r" % extension)
        allowed = ext_items(extension, cfg)
        if only is None:
            only = list(allowed)
        outside = [i for i in only if i not in allowed]
        if outside:
            raise ValueError("not items of extension %s: %s (allowed: %s)" % (extension, ", ".join(outside),
                                                                             ", ".join(allowed)))
    if only is None:
        return [i for i in items if not i.ext_only]
    unknown = [i for i in only if i not in by_id]
    if unknown:
        raise ValueError("unknown item id(s): %s" % ", ".join(unknown))
    if len(set(only)) != len(only):
        raise ValueError("duplicate item ids in --only")
    return [by_id[i] for i in only]


def extension_spent(history, extension):
    """(requests, seconds) already spent by invocations under `extension` (None = the base budget)."""
    h = [e for e in history if e.get("extension") == extension]
    return sum(int(e.get("requests") or 0) for e in h), sum(float(e.get("seconds") or 0) for e in h)


def applicable_caps(extension):
    if extension is None:
        return MAX_REQUESTS, MAX_SECONDS
    return EXTENSIONS[extension]["requests"], EXTENSIONS[extension]["seconds"]


def plan_text(cfg, only=None, extension=None):
    items = select_items(build_all_items(cfg), only, extension, cfg)
    lines = ["Phase 1 spike plan (no request is made). feed=sip and asof=- are forced by the client.",
             "All windows America/New_York, converted to RFC-3339 with the DST offset of that date.", ""]
    if extension is not None:
        cr, cs = applicable_caps(extension)
        sr, ss = extension_spent(load_run_state(cfg.out_dir)["history"], extension)
        lines += ["Budget extension %s: %s" % (extension, EXTENSIONS[extension]["text"]),
                  "  extension caps %d requests / %d s; already spent under it: %d requests / %.0f s; remaining "
                  "%d requests / %.0f s. The base caps stay spent." % (cr, cs, sr, ss, max(0, cr - sr), max(0, cs - ss)), ""]
    total = 0
    for k, it in enumerate(items, 1):
        p = {a: b for a, b in it.params.items() if a != "limit"}
        lines.append("%2d. %-34s %s%s" % (k, it.id, it.url.replace("https://data.alpaca.markets", ""),
                                          "   [config %s, %d concurrent connection(s)]" % (it.group, it.concurrency)
                                          if it.group else ""))
        lines.append("      params: %s%s" % (json.dumps(p, sort_keys=True),
                                              ", limit=%s" % it.params["limit"] if "limit" in it.params else ""))
        lines.append("      expected pages: %d (%s)%s" % (
            it.est_pages, it.est_note, "; capped at %d pages" % it.max_pages if it.max_pages else ""))
        total += it.est_pages
    if any(it.role == "p110_sip" for it in items):
        sample, npairs, nfiles = p110_sip_pairs(cfg.selection_dir)
        lines += ["", "Stocks-in-Play sample (random.Random(%d).sample(pairs, %d); pairs = %d sorted (date, symbol) over %d "
                      "top20_*.parquet files, excluding %s):" % (P110_SEED, P110_SIP_N, npairs, nfiles,
                                                                 ", ".join("(%s, %s)" % x for x in P110_EXCLUDE))]
        lines += ["  %2d. %s  %s" % (k, d, sym) for k, (d, sym) in enumerate(sample, 1)]
        if P110_SIP_PINNED is None:
            lines.append("  pinned list in the code: none")
        else:
            lines.append("  pinned list in the code (P110_SIP_PINNED): %s" % (
                "MATCH" if [tuple(x) for x in P110_SIP_PINNED] == sample else "MISMATCH (selection data changed?)"))
    lines.append("")
    cap_r, cap_s = applicable_caps(extension)
    lines.append("TOTAL request estimate: %d  (plan budget about %d, %scap %d requests / %d minutes; "
                 "at %d/min that is about %.1f minutes)" % (total, PLAN_BUDGET, "extension " if extension else "hard ",
                                                          cap_r, cap_s // 60, RATE_PER_MIN, total / RATE_PER_MIN))
    if total > PLAN_BUDGET and only is None:
        lines.append("WARNING: estimate is above the plan budget of about %d" % PLAN_BUDGET)
    return "\n".join(lines), total


# ------------------------------------------------------------------------------------------------
# Normalising API pages into compact frames (a heavy SPY day is 2.5M rows: never keep raw JSON around)
# ------------------------------------------------------------------------------------------------
TRADE_COLS = ["symbol", "t_ns", "p", "s", "x", "i", "c", "z", "u"]
QUOTE_COLS = ["symbol", "t_ns", "bid_p", "bid_s", "ask_p", "ask_s", "bx", "ax", "c", "z"]
BAR_COLS = ["symbol", "t_ns", "o", "h", "l", "c", "v", "n", "vw"]
_DTYPES = {
    "trades": {"symbol": object, "t_ns": "int64", "p": "float64", "s": "int64", "x": object, "i": "int64",
               "c": object, "z": object, "u": object},
    "quotes": {"symbol": object, "t_ns": "int64", "bid_p": "float64", "bid_s": "int64", "ask_p": "float64",
               "ask_s": "int64", "bx": object, "ax": object, "c": object, "z": object},
    "bars": {"symbol": object, "t_ns": "int64", "o": "float64", "h": "float64", "l": "float64", "c": "float64",
             "v": "int64", "n": "int64", "vw": "float64"},
}


def empty_frame(kind):
    return pd.DataFrame({k: pd.Series([], dtype=v) for k, v in _DTYPES[kind].items()})


def _cond(c):
    if c is None:
        return ""
    if isinstance(c, str):
        return c
    return ",".join(str(x) for x in c)


def normalize_page(kind, page):
    """One API page -> DataFrame chunk. Conditions are stored comma-joined (a blank code stays ' ')."""
    rows = []
    if kind == "trades":
        for sym, lst in (page.get("trades") or {}).items():
            for t in lst or []:
                rows.append((sym, t["t"], t["p"], t["s"], t.get("x", ""), t.get("i", 0), _cond(t.get("c")),
                             t.get("z", ""), t.get("u") or ""))
    elif kind == "quotes":
        for sym, lst in (page.get("quotes") or {}).items():
            for q in lst or []:
                rows.append((sym, q["t"], q.get("bp", 0), q.get("bs", 0), q.get("ap", 0), q.get("as", 0),
                             q.get("bx", ""), q.get("ax", ""), _cond(q.get("c")), q.get("z", "")))
    elif kind == "bars":
        for sym, lst in (page.get("bars") or {}).items():
            for b in lst or []:
                rows.append((sym, b["t"], b["o"], b["h"], b["l"], b["c"], b["v"], b["n"], b.get("vw", 0)))
    else:
        raise ValueError(kind)
    cols = {"trades": TRADE_COLS, "quotes": QUOTE_COLS, "bars": BAR_COLS}[kind]
    if not rows:
        return empty_frame(kind)
    df = pd.DataFrame(rows, columns=cols)
    df["t_ns"] = parse_ts_ns(df["t_ns"])
    return df.astype(_DTYPES[kind])


# ------------------------------------------------------------------------------------------------
# Cache
# ------------------------------------------------------------------------------------------------
def meta_path(out_dir, iid):
    return Path(out_dir) / (iid + ".meta.json")


def data_name(item):
    return item.id + (".parquet" if item.kind in ("trades", "quotes", "bars") else ".json")


def is_done(out_dir, item):
    mp = meta_path(out_dir, item.id)
    if not mp.is_file():
        return False
    try:
        meta = json.loads(mp.read_text(encoding="utf-8"))
    except ValueError:
        return False
    if meta.get("status") != "ok":
        return True
    return (Path(out_dir) / meta.get("cached_file", "?")).is_file()


def load_metas(out_dir):
    metas = {}
    for p in sorted(Path(out_dir).glob("*.meta.json")):
        try:
            m = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            continue
        metas[m["id"]] = m
    return metas


def load_df(out_dir, meta):
    return pd.read_parquet(Path(out_dir) / meta["cached_file"])


def load_pages(out_dir, meta):
    return json.loads((Path(out_dir) / meta["cached_file"]).read_text(encoding="utf-8"))["pages"]


# ------------------------------------------------------------------------------------------------
# Run
# ------------------------------------------------------------------------------------------------
class SpikeHalt(BaseException):
    """Raised by the transport guard. A BaseException so the client's `except Exception` retry handling cannot
    swallow it: the run halts at once."""

    def __init__(self, kind, reason):
        self.kind = kind
        self.reason = reason
        super().__init__(reason)


class TransportGuard:
    """Wraps the transport handed to AlpacaClient (A11, A16). Thread-safe: one lock protects the attempt counter,
    the halt flag and the attempt records. Counts every HTTP attempt, refuses attempts beyond the request budget
    or after the deadline, and halts on the first HTTP 429. Once any thread has set the halt (429, cap, deadline,
    or Runner.request_halt after another stop) EVERY later attempt of every thread is refused with the same
    SpikeHalt, so no thread issues a further request.

    Guaranteed under concurrency: attempts never exceed max_attempts (the check and the increment are one atomic
    step); `attempts` equals the number of attempts that reached the inner transport; each such attempt has exactly
    one record (t0, t1, status, bytes, tag, thread) even when the inner transport raised (status None)."""

    def __init__(self, inner, clock=time.monotonic):
        self.inner = inner
        self.clock = clock
        self.attempts = 0
        self.n429 = 0
        self.max_attempts = None
        self.deadline = None
        self.halt = None
        self.inflight = 0
        self.max_inflight = 0
        self.records = []
        self._lock = threading.Lock()
        self._tl = threading.local()

    def set_tag(self, tag):
        self._tl.tag = tag

    def thread_counts(self):
        """(attempts, bytes received) so far by the calling thread."""
        return getattr(self._tl, "attempts", 0), getattr(self._tl, "bytes", 0)

    def request_halt(self, kind, reason):
        with self._lock:
            if self.halt is None:
                self.halt = SpikeHalt(kind, reason)

    def __call__(self, method, url, headers, timeout):
        with self._lock:
            if self.halt is None:
                if self.max_attempts is not None and self.attempts >= self.max_attempts:
                    self.halt = SpikeHalt("budget_requests", "request cap reached: no HTTP attempt allowed beyond the "
                                                             "cumulative cap")
                elif self.deadline is not None and self.clock() > self.deadline:
                    self.halt = SpikeHalt("budget_time", "wall-time cap reached: no HTTP attempt allowed after the "
                                                         "cumulative deadline")
            if self.halt is not None:
                raise SpikeHalt(self.halt.kind, self.halt.reason)
            self.attempts += 1
            self.inflight += 1
            self.max_inflight = max(self.max_inflight, self.inflight)
        self._tl.attempts = getattr(self._tl, "attempts", 0) + 1
        tag = getattr(self._tl, "tag", None)
        thread = threading.get_ident()
        t0 = self.clock()
        try:
            res = self.inner(method, url, headers, timeout)
        except BaseException as e:
            t1 = self.clock()
            with self._lock:
                self.inflight -= 1
                self.records.append({"tag": tag, "thread": thread, "t0": t0, "t1": t1, "status": None, "bytes": 0,
                                     "error": type(e).__name__})
            raise
        t1 = self.clock()
        nbytes = len(res[2] or b"")
        self._tl.bytes = getattr(self._tl, "bytes", 0) + nbytes
        with self._lock:
            self.inflight -= 1
            self.records.append({"tag": tag, "thread": thread, "t0": t0, "t1": t1, "status": res[0], "bytes": nbytes})
            if res[0] == 429:
                self.n429 += 1                               # the client never sees this response: count it here
                if self.halt is None:
                    self.halt = SpikeHalt("unexplained_429", "HTTP 429 received; our limiter holds %d requests/min so "
                                          "the 429 is unexplained; stopped at once without any retry wait" % RATE_PER_MIN)
        if res[0] == 429:
            raise SpikeHalt(self.halt.kind, self.halt.reason)
        return res


def build_client(transport=None, guard_clock=time.monotonic, timeout=CLIENT_TIMEOUT_S, **kw):
    """The client used by `run`: AlpacaClient with the guarded transport. `transport` defaults to the real urllib
    transport of ofl.alpaca_client; kw (keys, clock, sleep, ...) go to AlpacaClient unchanged."""
    guard = TransportGuard(transport if transport is not None else ac._urllib_transport, guard_clock)
    client = AlpacaClient(transport=guard, timeout=timeout, **kw)
    client.spike_guard = guard
    return client


def load_run_state(out_dir):
    p = Path(out_dir) / "run_state.json"
    if p.is_file():
        try:
            st = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(st.get("history"), list):
                return st
        except ValueError:
            pass
    return {"history": [], "cumulative": {"requests": 0, "seconds": 0.0, "invocations": 0}}


def entry_aborted(h):
    """All aborted items of a history entry (older entries have the single `aborted_item`)."""
    if h.get("aborted_items"):
        return list(h["aborted_items"])
    return [h["aborted_item"]] if h.get("aborted_item") else []


class StopRun(Exception):
    def __init__(self, kind, reason):
        self.kind = kind
        self.reason = reason
        super().__init__(reason)


class BudgetExceeded(StopRun):
    pass


class Runner:
    """Runs the selected items. Items without a `group` run one after another in the calling thread. Consecutive
    items with the same `group` (a P1.10 configuration) run together in a thread pool of `concurrency` workers,
    one configuration at a time (A16)."""

    def __init__(self, cfg, client, clock=time.monotonic, max_requests=None, max_seconds=None,
                 out=print, wallclock=None, only=None, extension=None):
        self.cfg, self.client, self.clock = cfg, client, clock
        self.extension = extension
        self.only = only
        select_items(build_all_items(cfg), only, extension, cfg)      # validates ids / subset before any request
        cap_r, cap_s = applicable_caps(extension)
        self.max_requests = cap_r if max_requests is None else min(max_requests, cap_r)
        self.max_seconds = cap_s if max_seconds is None else min(max_seconds, cap_s)
        self.out = out
        self.guard = getattr(client, "spike_guard", None)
        self.wallclock = wallclock or (lambda: datetime.now(timezone.utc))
        prev = load_run_state(cfg.out_dir)
        self.history = list(prev["history"])
        # spent so far under the SAME budget (base, or this extension); other budgets do not count (A12, D-Q34)
        self.prior_requests, self.prior_seconds = extension_spent(self.history, extension)
        self.aborted_before = Counter()
        for h in self.history:
            for ab in entry_aborted(h):
                self.aborted_before[ab["id"]] += int(ab["requests"])
        self.t0 = None
        self.start_wall = None
        self.fetched, self.skipped, self.not_available = [], [], []
        self.stop = None
        self.aborted_list = []
        self._first_stop = None
        self._lock = threading.RLock()

    # -- budget (cumulative over all invocations, A12) ---------------------------------------------
    def requests(self):
        """HTTP attempts made by this invocation, all threads (guard count; client count if no guard)."""
        return self.guard.attempts if self.guard is not None else self.client.stats()["requests"]

    def _tcounts(self):
        """(attempts, bytes) of the calling thread: per-item accounting stays exact under concurrency."""
        if self.guard is not None:
            return self.guard.thread_counts()
        return self.client.thread_requests(), self.client.stats()["bytes_received"]

    def _check_budget(self):
        if self.prior_requests + self.requests() >= self.max_requests:
            raise BudgetExceeded("budget_requests", "request cap reached: %d requests in total (cap %d, %d from "
                                 "earlier invocations)" % (self.prior_requests + self.requests(), self.max_requests,
                                                          self.prior_requests))
        spent = self.prior_seconds + (self.clock() - self.t0)
        if spent > self.max_seconds:
            raise BudgetExceeded("budget_time", "wall-time cap reached: %.0f s in total (cap %d s, %.0f s from "
                                 "earlier invocations)" % (spent, self.max_seconds, self.prior_seconds))

    # -- one item -----------------------------------------------------------------------------------
    def _fetch(self, item, r0, b0):
        c = self.client
        t0 = self.clock()
        chunks, truncated, npages = [], False, 0
        self._check_budget()
        if item.kind == "conditions":
            chunks.append(c.get(item.url, item.params))
            npages = 1
        else:
            for page in c.paginate(item.url, item.params):
                npages += 1
                chunks.append(page if item.kind == "auctions" else normalize_page(item.kind, page))
                if isinstance(page, dict) and page.get("next_page_token"):
                    if item.max_pages and npages >= item.max_pages:
                        truncated = True
                        break
                    self._check_budget()
        r1, b1 = self._tcounts()
        return chunks, npages, truncated, r1 - r0, b1 - b0, self.clock() - t0

    def _base_meta(self, item):
        m = {"id": item.id, "kind": item.kind, "role": item.role, "symbol": item.symbol, "date": item.date,
             "start_et": item.start_et, "end_et": item.end_et, "start_ns": item.start_ns, "end_ns": item.end_ns,
             "url": item.url, "params": item.params, "est_pages": item.est_pages}
        if item.group:
            m.update({"group": item.group, "concurrency": item.concurrency})
        return m

    def _store(self, item, chunks, npages, truncated, nreq, nbytes, secs):
        out = Path(self.cfg.out_dir)
        meta = self._base_meta(item)
        fname = data_name(item)
        if item.kind in ("trades", "quotes", "bars"):
            df = pd.concat(chunks, ignore_index=True) if chunks else empty_frame(item.kind)
            if len(df) == 0:
                df = empty_frame(item.kind)
            size = atomic_write_parquet(df, out / fname)
            rows = int(len(df))
            meta["first_t_ns"] = int(df["t_ns"].min()) if rows else None
            meta["last_t_ns"] = int(df["t_ns"].max()) if rows else None
        else:
            atomic_write_text(out / fname, json.dumps({"pages": chunks}))
            size = (out / fname).stat().st_size
            rows = len(chunks)
        before = int(self.aborted_before.get(item.id, 0))
        meta.update({"status": "ok", "pages": npages, "requests": nreq, "seconds": round(secs, 3),
                     "requests_aborted_earlier": before, "requests_incl_aborted_earlier": nreq + before,
                     "rows": rows, "bytes_received": nbytes, "cached_file": fname,
                     "cached_mb": round(size / MB, 6), "truncated": bool(truncated)})
        atomic_write_text(meta_path(out, item.id), json.dumps(meta, indent=1))     # written last = done marker
        return meta

    def _store_na(self, item, err, nreq, nbytes, secs):
        meta = self._base_meta(item)
        meta.update({"status": "not_available", "http_status": err.status, "error": err.message,
                     "requests": nreq, "seconds": round(secs, 3), "bytes_received": nbytes, "rows": 0,
                     "pages": 0, "cached_mb": 0.0, "truncated": False,
                     "requests_aborted_earlier": 0, "requests_incl_aborted_earlier": nreq})
        atomic_write_text(meta_path(self.cfg.out_dir, item.id), json.dumps(meta, indent=1))
        return meta

    # -- state --------------------------------------------------------------------------------------
    def _entry(self, status):
        secs = (self.clock() - self.t0) if self.t0 is not None else 0.0
        st = self.client.stats()
        statuses = dict(st["statuses"])
        if self.guard is not None and self.guard.n429:
            statuses["429"] = statuses.get("429", 0) + self.guard.n429
        with self._lock:
            ab = list(self.aborted_list)
            fetched, skipped, na = list(self.fetched), list(self.skipped), list(self.not_available)
        return {"invocation": len(self.history) + 1, "extension": self.extension, "start_utc": self.start_wall,
                "end_utc": self.wallclock().isoformat(), "status": status,
                "stop_kind": self.stop.kind if self.stop else None,
                "stop_reason": self.stop.reason if self.stop else None,
                "requests": self.requests(), "seconds": round(secs, 3),
                "seconds_over_cap": round(max(0.0, self.prior_seconds + secs - self.max_seconds), 3),
                "bytes_received": st["bytes_received"], "http_statuses": statuses,
                "caps": {"max_requests": self.max_requests, "max_seconds": self.max_seconds},
                "items_fetched": fetched, "items_skipped_cached": skipped,
                "items_quotes_not_available": na, "aborted_item": ab[0] if ab else None, "aborted_items": ab,
                "max_concurrent_attempts": self.guard.max_inflight if self.guard is not None else None}

    def _save_state(self, status):
        with self._lock:
            e = self._entry(status)
            hist = self.history + [e]
            by_ext = {}
            for ext in sorted({h.get("extension") for h in hist if h.get("extension")}):
                r, sec = extension_spent(hist, ext)
                by_ext[ext] = {"requests": r, "seconds": round(sec, 3)}
            br, bs = extension_spent(hist, None)
            cum = {"requests": sum(int(h.get("requests") or 0) for h in hist),
                   "seconds": round(sum(float(h.get("seconds") or 0) for h in hist), 3), "invocations": len(hist),
                   "caps": {"max_requests": MAX_REQUESTS, "max_seconds": MAX_SECONDS},
                   "base": {"requests": br, "seconds": round(bs, 3)}, "by_extension": by_ext,
                   "extension_caps": {k: {"requests": EXTENSIONS[k]["requests"], "seconds": EXTENSIONS[k]["seconds"],
                                          "items": ext_items(k, self.cfg)} for k in shown_extensions(hist)}}
            atomic_write_text(Path(self.cfg.out_dir) / "run_state.json",
                              json.dumps({"history": hist, "cumulative": cum}, indent=1))
            return e, cum

    def _note_abort(self, item, r0):
        n = self._tcounts()[0] - r0
        if n > 0:
            with self._lock:
                self.aborted_list.append({"id": item.id, "requests": n})

    def _signal_stop(self, stop):
        """Record the FIRST stop of the invocation and make every other thread stop requesting."""
        with self._lock:
            if self._first_stop is None:
                self._first_stop = stop
        if self.guard is not None:
            self.guard.request_halt(stop.kind, stop.reason)

    # -- one item, in the calling thread ------------------------------------------------------------
    def _process(self, item):
        """Fetch and store one item. Returns None (stored, or quotes NOT AVAILABLE) or the StopRun that ended it.
        A partial item is never saved. A BaseException in the main thread (Ctrl-C) is accounted and re-raised;
        in a worker thread it is returned as a stop."""
        if self.guard is not None:
            self.guard.set_tag(item.id)
        r0, b0 = self._tcounts()
        ts = self.clock()
        stop = None
        try:
            chunks, npages, truncated, nreq, nbytes, secs = self._fetch(item, r0, b0)
            meta = self._store(item, chunks, npages, truncated, nreq, nbytes, secs)
            with self._lock:
                self.fetched.append(item.id)
                self.out("fetch  %-34s pages=%d requests=%d rows=%d %.1fs%s" % (
                    item.id, meta["pages"], meta["requests"], meta["rows"], meta["seconds"],
                    " TRUNCATED" if truncated else ""))
                self._save_state("running")
            return None
        except SpikeHalt as e:
            stop = StopRun(e.kind, "%s (during %s)" % (e.reason, item.id))
        except BudgetExceeded as e:
            stop = e
        except AuthError as e:
            if item.kind == "quotes" and e.status == 403:
                r1, b1 = self._tcounts()
                self._store_na(item, e, r1 - r0, b1 - b0, self.clock() - ts)
                with self._lock:
                    self.not_available.append(item.id)
                    self.out("NOT AVAILABLE  %s: HTTP 403 on the quotes endpoint (answer 6); continuing" % item.id)
                    self._save_state("running")
                return None
            stop = StopRun("auth", "HTTP %s on %s (%s): %s" % (e.status, item.id, item.url, e.message))
        except RetriesExhausted as e:
            stop = StopRun("retries_exhausted", "RetriesExhausted on %s: %s" % (item.id, e))
        except ApiError as e:
            stop = StopRun("api_error", "ApiError on %s: %s" % (item.id, e))
        except Exception as e:                                           # keep cached items, report, stop
            stop = StopRun("error", "%s on %s: %s" % (type(e).__name__, item.id, scrub(e)[:300]))
        except BaseException as e:                                       # KeyboardInterrupt, SystemExit, ...
            stop = StopRun("interrupted", "%s during %s" % (type(e).__name__, item.id))
            self._note_abort(item, r0)
            self._signal_stop(stop)
            if threading.current_thread() is threading.main_thread():
                self.stop = stop
                self._save_state("interrupted")                          # attempts + time of the in-flight item count
                raise
            return stop
        self._note_abort(item, r0)
        self._signal_stop(stop)
        return stop

    # -- one P1.10 configuration: its items in a pool of `workers` threads --------------------------
    def _run_config(self, items):
        name, workers = items[0].group, max(1, items[0].concurrency)
        todo = []
        for it in items:
            if is_done(self.cfg.out_dir, it):
                self.skipped.append(it.id)
                self.out("skip   %s (cached)" % it.id)
            else:
                todo.append(it)
        if not todo:
            return None
        g = self.guard
        rec0 = len(g.records) if g is not None else 0
        self.out("config %s: %d item(s), %d concurrent connection(s)" % (name, len(todo), workers))
        stops = []
        if workers == 1 or len(todo) == 1:
            for it in todo:
                s = self._process(it)
                if s is not None:
                    stops.append(s)
                    break
        else:
            ex = ThreadPoolExecutor(max_workers=workers)
            futs = [ex.submit(self._process, it) for it in todo]
            try:
                for f in futs:
                    s = f.result()
                    if s is not None:
                        stops.append(s)
            except BaseException as e:                                   # Ctrl-C while waiting on the workers
                stop = StopRun("interrupted", "%s while config %s was running" % (type(e).__name__, name))
                self._signal_stop(stop)
                ex.shutdown(wait=True, cancel_futures=True)               # in-flight attempts finish, none new start
                with self._lock:
                    self.stop = self._first_stop
                self._write_config_measure(name, workers, items, rec0)
                self._save_state("interrupted")
                raise
            ex.shutdown(wait=True)
        self._write_config_measure(name, workers, items, rec0)
        return self._first_stop

    def _write_config_measure(self, name, workers, items, rec0):
        """Per-attempt timing of this configuration (cache for `analyze`): one JSON per configuration, one entry per
        invocation (a configuration interrupted and resumed keeps both)."""
        g = self.guard
        if g is None:
            return
        ids = {it.id for it in items}
        with g._lock:
            recs = [dict(r) for r in g.records[rec0:] if r["tag"] in ids]
        if not recs:
            return
        base = min(r["t0"] for r in recs)
        path = Path(self.cfg.out_dir) / ("p110_cfg_%s.json" % name)
        doc = {"config": name, "concurrency": workers, "items": [it.id for it in items], "invocations": []}
        if path.is_file():
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                pass
        doc["invocations"].append({
            "invocation": len(self.history) + 1,
            "attempts": [{"tag": r["tag"], "thread": r["thread"], "t0": round(r["t0"] - base, 6),
                          "t1": round(r["t1"] - base, 6), "status": r["status"], "bytes": r["bytes"],
                          "error": r.get("error")} for r in recs]})
        atomic_write_text(path, json.dumps(doc, indent=1))

    # -- loop ---------------------------------------------------------------------------------------
    def run(self):
        items = select_items(build_all_items(self.cfg), self.only, self.extension, self.cfg)
        Path(self.cfg.out_dir).mkdir(parents=True, exist_ok=True)
        self.t0 = self.clock()
        self.start_wall = self.wallclock().isoformat()
        if self.guard is not None:
            self.guard.clock = self.clock
            self.guard.max_attempts = max(0, self.max_requests - self.prior_requests)
            self.guard.deadline = self.t0 + max(0.0, self.max_seconds - self.prior_seconds)
        self._save_state("running")
        units = []
        for it in items:
            if it.group and units and units[-1][0] == "config" and units[-1][1][0].group == it.group:
                units[-1][1].append(it)
            elif it.group:
                units.append(("config", [it]))
            else:
                units.append(("item", it))
        for kind, u in units:
            if kind == "item":
                if is_done(self.cfg.out_dir, u):
                    self.skipped.append(u.id)
                    self.out("skip   %s (cached)" % u.id)
                    continue
                stop = self._process(u)
            else:
                stop = self._run_config(u)
            if stop is not None:
                self.stop = self._first_stop or stop
                break
        return self._finish()

    def _finish(self):
        e, cum = self._save_state("stopped" if self.stop else "completed")
        state = dict(e)
        state.update({"requests_this_run": e["requests"], "elapsed_s": e["seconds"],
                      "cumulative_requests": cum["requests"], "cumulative_seconds": cum["seconds"],
                      "invocations": cum["invocations"]})
        return state


# ------------------------------------------------------------------------------------------------
# Measurement building blocks
# ------------------------------------------------------------------------------------------------
def condition_code_counts(c):
    """Counter of every condition code over all trades (a trade with several codes counts in each)."""
    cnt = Counter()
    for cs, n in pd.Series(c).value_counts().items():
        for code in (cs.split(",") if cs != "" else ["(none)"]):
            cnt[code] += int(n)
    return cnt


def classify_conditions(c, z):
    """Per trade: vol_ok (updates minute-bar volume), price_ok (updates open/close and high/low),
    auction (O/5/6), unknown (codes not in the FAQ table). Strictest rule across a trade's codes."""
    keys = pd.DataFrame({"c": np.asarray(c, dtype=object), "z": np.asarray(z, dtype=object)})
    if len(keys) == 0:
        return pd.DataFrame({"vol_ok": [], "price_ok": [], "auction": [], "unknown": []}).astype(
            {"vol_ok": bool, "price_ok": bool, "auction": bool, "unknown": object})
    uniq = keys.drop_duplicates()
    rows = []
    for cs, zz in zip(uniq["c"], uniq["z"]):
        oc = hl = vol = 0
        unknown = []
        codes = cs.split(",") if cs != "" else []
        for code in codes:
            r = minute_rule(code, zz)
            if r is None:
                unknown.append(code)                                 # A3: treated as G
                continue
            oc, hl, vol = max(oc, _BAD[r[0]]), max(hl, _BAD[r[1]]), max(vol, _BAD[r[2]])
        rows.append((cs, zz, vol == 0, oc == 0 and hl == 0, any(k in AUCTION_CODES for k in codes),
                     ",".join(unknown)))
    look = pd.DataFrame(rows, columns=["c", "z", "vol_ok", "price_ok", "auction", "unknown"])
    merged = keys.merge(look, on=["c", "z"], how="left")
    return merged[["vol_ok", "price_ok", "auction", "unknown"]].reset_index(drop=True)


def tick_rule(prices):
    """D-Q3 tick rule: +1 up-tick, -1 down-tick vs the previous price; a zero tick carries the last
    non-zero direction; the first trade (and zero ticks before any direction exists) is 0 = unclassified."""
    p = np.asarray(prices, dtype=float)
    n = len(p)
    if n == 0:
        return np.zeros(0, dtype=np.int8)
    d = np.zeros(n)
    d[1:] = np.sign(np.diff(p))
    s = pd.Series(d).replace(0.0, np.nan).ffill().fillna(0.0)
    return s.to_numpy().astype(np.int8)


Q_DECIDED, Q_NO_QUOTE, Q_BAD, Q_LOCKED, Q_UNDECIDED = 0, 1, 2, 3, 4
QUOTE_VARIANTS = ("spec", "lee_ready")
MID_TOL = 1e-9                                                  # A13


def quote_rule(trade_t_ns, trade_p, q_t_ns, q_bid, q_ask, variant="spec"):
    """Quote-based classification with an as-of join on the latest quote STRICTLY BEFORE the trade (A13).
    variant "spec"      : price >= ask buy, price <= bid sell, strictly inside -> undecided (tick-rule fallback)
    variant "lee_ready" : price > midpoint buy, < midpoint sell, == midpoint -> undecided (tick-rule fallback)
    Returns (side, reason, age_ns). side: +1 buy, -1 sell, 0 = not decided by the quote. reason: Q_DECIDED,
    Q_NO_QUOTE (no quote before the trade), Q_BAD (bid <= 0, ask <= 0 or bid > ask), Q_LOCKED (bid == ask),
    Q_UNDECIDED (inside the spread / at the midpoint). age_ns = trade time - time of that quote (-1: no quote)."""
    if variant not in QUOTE_VARIANTS:
        raise ValueError(variant)
    t = np.asarray(trade_t_ns, dtype=np.int64)
    p = np.asarray(trade_p, dtype=float)
    qt = np.asarray(q_t_ns, dtype=np.int64)
    if len(qt) == 0 or len(t) == 0:
        return (np.zeros(len(t), dtype=np.int8), np.full(len(t), Q_NO_QUOTE, dtype=np.int8),
                np.full(len(t), -1, dtype=np.int64))
    order = np.argsort(qt, kind="stable")
    qt = qt[order]
    qb = np.asarray(q_bid, dtype=float)[order]
    qa = np.asarray(q_ask, dtype=float)[order]
    idx = np.searchsorted(qt, t, side="left") - 1                # last quote with qt < t
    has = idx >= 0
    safe = np.where(has, idx, 0)
    bid, ask = qb[safe], qa[safe]
    valid = has & (bid > 0) & (ask > 0) & (bid <= ask)
    locked = valid & (bid == ask)
    ok = valid & ~locked
    reason = np.full(len(t), Q_UNDECIDED, dtype=np.int8)
    reason[~has] = Q_NO_QUOTE
    reason[has & ~valid] = Q_BAD
    reason[locked] = Q_LOCKED
    if variant == "spec":
        buy, sell = ok & (p >= ask), ok & (p <= bid)
    else:
        mid = (bid + ask) / 2.0
        buy, sell = ok & (p - mid > MID_TOL), ok & (p - mid < -MID_TOL)
    side = np.zeros(len(t), dtype=np.int8)
    side[buy] = 1
    side[sell] = -1
    reason[buy | sell] = Q_DECIDED
    age = np.where(has, t - qt[safe], -1)
    return side, reason, age


def prepare_trades(tr):
    """Sort (stable, by time), add condition flags, tick class and the volume sets used everywhere."""
    tr = tr.sort_values("t_ns", kind="stable").reset_index(drop=True)
    fl = classify_conditions(tr["c"], tr["z"])
    tr = pd.concat([tr, fl], axis=1)
    tr["u_empty"] = (tr["u"] == "").to_numpy()
    tr["clean"] = tr["vol_ok"].to_numpy() & tr["u_empty"].to_numpy()                       # A5
    tr["tick_elig"] = tr["clean"].to_numpy() & tr["price_ok"].to_numpy() & ~tr["auction"].to_numpy()   # A4
    side = np.zeros(len(tr), dtype=np.int8)
    m = tr["tick_elig"].to_numpy()
    if m.any():
        side[m] = tick_rule(tr["p"].to_numpy()[m])
    tr["tick_side"] = side
    # extended population (Phase 1 addendum): also the volume-only / price-non-updating trades, still no `u`, no auction
    tr["tick_elig_ext"] = tr["clean"].to_numpy() & ~tr["auction"].to_numpy()
    side = np.zeros(len(tr), dtype=np.int8)
    m = tr["tick_elig_ext"].to_numpy()
    if m.any():
        side[m] = tick_rule(tr["p"].to_numpy()[m])
    tr["tick_side_ext"] = side
    tr["rule_class"] = rule_classes(tr)
    return tr


RULE_CLASSES = ("price+volume", "volume-only", "no-update", "auction", "u-flagged", "unknown-code")


def rule_classes(tr):
    """One mutually exclusive class per trade, first match wins:
    u-flagged (non-empty `u`) > no-update (strictest rule: volume not updated, e.g. M/Q/9) > unknown-code (a code not
    in the FAQ table) > auction (O/5/6) > volume-only (volume updated, price not: I, C, R, ...) > price+volume."""
    conds = [~tr["u_empty"].to_numpy(), ~tr["vol_ok"].to_numpy(), (tr["unknown"] != "").to_numpy(),
             tr["auction"].to_numpy(), ~tr["price_ok"].to_numpy()]
    names = ["u-flagged", "no-update", "unknown-code", "auction", "volume-only"]
    return np.select(conds, names, default="price+volume")


def trade_composition(tr):
    """Volume and trade count per condition-code tuple (sorted codes of the trade) and per rule class, with shares of
    the total volume of the item."""
    total = int(tr["s"].sum())
    ntr = int(len(tr))
    key = tr["c"].map(lambda cs: ",".join(sorted(cs.split(","))) if cs != "" else "(none)")
    g = tr.assign(_k=key.to_numpy()).groupby("_k")["s"].agg(["sum", "count"])
    by_tuple = {k: {"volume": int(r["sum"]), "trades": int(r["count"]), "volume_share": _ratio(r["sum"], total)}
                for k, r in g.sort_values("sum", ascending=False).iterrows()}
    g2 = tr.groupby("rule_class")["s"].agg(["sum", "count"])
    by_class = {}
    for cl in RULE_CLASSES:
        v, n = (int(g2.loc[cl, "sum"]), int(g2.loc[cl, "count"])) if cl in g2.index else (0, 0)
        by_class[cl] = {"volume": v, "trades": n, "volume_share": _ratio(v, total), "trades_share": _ratio(n, ntr)}
    return {"total_volume": total, "total_trades": ntr, "by_rule_class": by_class, "by_condition_tuple": by_tuple,
            "class_definitions": "first match wins: u-flagged > no-update > unknown-code > auction (O/5/6) > "
                                 "volume-only (volume rule G, price rule R) > price+volume"}


def rollup_minutes(tr):
    """1-minute order-flow roll-up of the `clean` trades: volume, trade count, tick-rule buy/sell/unclassified."""
    c = tr[tr["clean"]]
    if len(c) == 0:
        return pd.DataFrame({"minute": pd.to_datetime([], utc=True), "volume": pd.Series([], dtype="int64"),
                             "trades": pd.Series([], dtype="int64"), "buy_vol": pd.Series([], dtype="int64"),
                             "sell_vol": pd.Series([], dtype="int64"), "unclassified_vol": pd.Series([], dtype="int64")})
    m = c["t_ns"].to_numpy() - c["t_ns"].to_numpy() % NS_MIN
    s = c["s"].to_numpy().astype("int64")
    side = c["tick_side"].to_numpy()
    df = pd.DataFrame({"m": m, "volume": s, "trades": 1, "buy_vol": np.where(side == 1, s, 0),
                       "sell_vol": np.where(side == -1, s, 0), "unclassified_vol": np.where(side == 0, s, 0)})
    g = df.groupby("m", sort=True).sum().reset_index()
    g["minute"] = pd.to_datetime(g["m"], utc=True)
    g = g.drop(columns="m")
    return g[["minute", "volume", "trades", "buy_vol", "sell_vol", "unclassified_vol"]].astype(
        {"volume": "int64", "trades": "int64", "buy_vol": "int64", "sell_vol": "int64", "unclassified_vol": "int64"})


def valid_minutes_mask(minute_ns, start_ns, end_ns):
    """A2: minute fully inside [start, end] (1 microsecond tolerance at the end)."""
    m = np.asarray(minute_ns, dtype=np.int64)
    return (m >= start_ns) & (m + NS_MIN - 1000 <= end_ns)


def _per_minute(t_ns, s, mask):
    t = np.asarray(t_ns, dtype=np.int64)[mask]
    sz = np.asarray(s, dtype=np.int64)[mask]
    if len(t) == 0:
        return pd.Series([], dtype="int64"), pd.Series([], dtype="int64")
    m = t - t % NS_MIN
    df = pd.DataFrame({"m": m, "s": sz})
    g = df.groupby("m")["s"].agg(["sum", "count"])
    return g["sum"].astype("int64"), g["count"].astype("int64")


def compare_variant(tr, mask, bars, start_ns, end_ns):
    """Per-minute trade volume / count vs the bars' v / n for one trade subset (Q5)."""
    tv, tn = _per_minute(tr["t_ns"].to_numpy(), tr["s"].to_numpy(), mask)
    bt = bars["t_ns"].to_numpy(dtype=np.int64)
    bv = pd.Series(bars["v"].to_numpy(dtype=np.int64), index=bt)
    bn = pd.Series(bars["n"].to_numpy(dtype=np.int64), index=bt)
    idx = np.union1d(tv.index.to_numpy(dtype=np.int64), bv.index.to_numpy(dtype=np.int64))
    idx = idx[valid_minutes_mask(idx, start_ns, end_ns)]
    tv, tn = tv.reindex(idx, fill_value=0), tn.reindex(idx, fill_value=0)
    bv, bn = bv.reindex(idx, fill_value=0), bn.reindex(idx, fill_value=0)
    diff = (tv - bv).to_numpy()
    out = {"minutes_compared": int(len(idx)),
           "trades_volume": int(tv.sum()), "bars_volume": int(bv.sum()),
           "volume_ratio_vs_bars": _ratio(tv.sum(), bv.sum()),
           "trades_count": int(tn.sum()), "bars_count": int(bn.sum()),
           "count_ratio_vs_bars": _ratio(tn.sum(), bn.sum()),
           "minutes_volume_exact": int((diff == 0).sum()),
           "minutes_volume_and_count_exact": int(((diff == 0) & ((tn - bn).to_numpy() == 0)).sum()),
           "minutes_only_in_trades": int(((tv.to_numpy() > 0) & (bv.to_numpy() == 0)).sum()),
           "minutes_only_in_bars": int(((tv.to_numpy() == 0) & (bv.to_numpy() > 0)).sum())}
    if len(idx):
        w = int(np.argmax(np.abs(diff)))
        out["worst_minute"] = {"minute_et": ns_to_et(idx[w]), "trades_volume": int(tv.iloc[w]),
                               "bars_volume": int(bv.iloc[w]), "diff_shares": int(diff[w]),
                               "rel_diff": _ratio(diff[w], bv.iloc[w]) if bv.iloc[w] else None,
                               "trades_count": int(tn.iloc[w]), "bars_count": int(bn.iloc[w])}
    else:
        out["worst_minute"] = None
    return out


def _ratio(a, b):
    return float(a) / float(b) if b else None


def _pct(a, q):
    return float(np.percentile(a, q)) if len(a) else None


def _variant_block(vol, tick, side, reason, pop_total, window_total, variant):
    names = {Q_NO_QUOTE: "no_quote_before_trade", Q_BAD: "crossed_or_zero_quote", Q_LOCKED: "locked_quote",
             Q_UNDECIDED: "inside_spread" if variant == "spec" else "at_midpoint"}
    decided = reason == Q_DECIDED
    tickc = tick != 0
    both = decided & tickc
    agree = both & (tick == side)
    vb = int(vol[both].sum())
    hybrid = np.where(decided, side, tick)
    hb = (hybrid != 0) & tickc
    return {
        "definition": ("price >= ask buy; price <= bid sell; strictly inside the spread -> tick rule" if variant == "spec"
                       else "price > midpoint buy; < midpoint sell; == midpoint -> tick rule")
                      + "; locked quote, crossed/zero quote and no earlier quote -> tick rule",
        "decided_by_quote_volume": int(vol[decided].sum()),
        "decided_share_of_population_volume": _ratio(vol[decided].sum(), pop_total),
        "fallback_to_tick_volume": int(vol[~decided].sum()),
        "fallback_share_of_population_volume": _ratio(vol[~decided].sum(), pop_total),
        "fallback_to_tick_by_reason": {nm: {"volume": int(vol[reason == k].sum()),
                                            "share_of_population_volume": _ratio(vol[reason == k].sum(), pop_total)}
                                       for k, nm in names.items()},
        "volume_both_classify": vb, "volume_agree": int(vol[agree].sum()),
        "agree_share_of_both_classified_volume": _ratio(vol[agree].sum(), vb),
        "coverage_both_classify_share_of_population_volume": _ratio(vb, pop_total),
        "coverage_both_classify_share_of_window_total_volume": _ratio(vb, window_total),
        "hybrid_classified_volume": int(vol[hybrid != 0].sum()),
        "hybrid_classified_share_of_population_volume": _ratio(vol[hybrid != 0].sum(), pop_total),
        "hybrid_equals_tick_share_of_both_classified_volume": _ratio(vol[hb & (hybrid == tick)].sum(), vol[hb].sum()),
    }


def q7_window(tr, quotes, start_ns, end_ns, population="a4"):
    """Tick rule vs both quote-rule variants on one calibration window (Q7). `tr` = prepare_trades() of the whole
    item. population "a4": tick-eligible trades (price-updating); "ext": also volume-only trades (still no `u`, no
    auction)."""
    t = tr["t_ns"].to_numpy()
    elig, tcol = ("tick_elig", "tick_side") if population == "a4" else ("tick_elig_ext", "tick_side_ext")
    inwin = (t >= start_ns) & (t <= end_ns)
    sel = tr[elig].to_numpy() & inwin
    window_total = int(tr["s"].to_numpy()[inwin].sum())
    pop = tr[sel]
    vol = pop["s"].to_numpy().astype("int64")
    tick = pop[tcol].to_numpy()
    total = int(vol.sum())
    out = {"window_start_et": ns_to_et(start_ns), "window_end_et": ns_to_et(end_ns),
           "population": population, "window_total_volume": window_total,
           "volume_share_of_window_total": _ratio(total, window_total),
           "eligible_trades": int(len(pop)), "eligible_volume": total,
           "volume_tick_unclassified": int(vol[tick == 0].sum()),
           "tick_unclassified_share": _ratio(vol[tick == 0].sum(), total)}
    variants = {}
    age = None
    for v in QUOTE_VARIANTS:
        side, reason, age = quote_rule(pop["t_ns"].to_numpy(), pop["p"].to_numpy(), quotes["t_ns"].to_numpy(),
                                       quotes["bid_p"].to_numpy(), quotes["ask_p"].to_numpy(), v)
        variants[v] = _variant_block(vol, tick, side, reason, total, window_total, v)
    out["quote_rule_variants"] = variants
    ok = (age[age >= 0] / 1e6) if age is not None else np.zeros(0)
    out["quote_age_ms"] = {"n": int(len(ok)), "median": _pct(ok, 50), "p90": _pct(ok, 90), "p99": _pct(ok, 99),
                           "max": float(ok.max()) if len(ok) else None}
    qin = quotes[(quotes["t_ns"] >= start_ns) & (quotes["t_ns"] <= end_ns)]
    out["quotes_in_window"] = int(len(qin))
    out["quote_condition_counts"] = dict(condition_code_counts(qin["c"]))
    return out


# ------------------------------------------------------------------------------------------------
# Analysis (offline; cached files only)
# ------------------------------------------------------------------------------------------------
def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return None if (math.isnan(f) or math.isinf(f)) else f
    if isinstance(o, np.bool_):
        return bool(o)
    if isinstance(o, (Path,)):
        return str(o)
    return o


def _item_row(m):
    return {"status": m.get("status"), "role": m.get("role"), "requests": m.get("requests"),
            "requests_incl_aborted_earlier": m.get("requests_incl_aborted_earlier"),
            "pages": m.get("pages"), "seconds": m.get("seconds"), "rows": m.get("rows"),
            "bytes_received": m.get("bytes_received"), "cached_mb": m.get("cached_mb"),
            "truncated": m.get("truncated"), "est_pages": m.get("est_pages")}


def _ok(metas, iid):
    m = metas.get(iid)
    return m if m and m.get("status") == "ok" else None


def analyze_q5(cfg, metas):
    out = {}
    tot = {}
    for iid, m in metas.items():
        if m["kind"] != "trades" or m.get("status") != "ok":
            continue
        bm = _ok(metas, "bars_" + iid[len("trades_"):])
        if bm is None:
            out[iid] = "NOT COMPUTED: matching bars item missing"
            continue
        tr = prepare_trades(load_df(cfg.out_dir, m))
        bars = load_df(cfg.out_dir, bm)
        s, e = m["start_ns"], m["end_ns"]
        n = len(tr)
        masks = {"i_all_trades": np.ones(n, dtype=bool),
                 "ii_faq_volume_rule": tr["vol_ok"].to_numpy(),
                 "iii_faq_volume_rule_without_u": tr["clean"].to_numpy()}
        blk = {"window_et": [m["start_et"], m["end_et"]], "trades_rows": int(n), "bars_rows": int(len(bars)),
               "variants": {}}
        for name, mask in masks.items():
            blk["variants"][name] = compare_variant(tr, mask, bars, s, e)
            agg = tot.setdefault(name, [0, 0, 0, 0])
            v = blk["variants"][name]
            agg[0] += v["trades_volume"]; agg[1] += v["bars_volume"]; agg[2] += v["trades_count"]; agg[3] += v["bars_count"]
        blk["u_counts"] = dict(Counter(tr["u"].map(lambda x: x if x else "(missing)")))
        blk["condition_code_counts"] = dict(condition_code_counts(tr["c"]))
        unk = Counter()
        for k, v in tr["unknown"].value_counts().items():
            for code in k.split(","):
                if code != "":
                    unk[code] += int(v)
        blk["unknown_codes_not_in_faq_table"] = dict(unk)
        blk["trades_not_updating_volume"] = int((~tr["vol_ok"]).sum())
        blk["trades_with_u"] = int((~tr["u_empty"]).sum())
        out[iid] = blk
    out["_overall"] = {k: {"trades_volume": v[0], "bars_volume": v[1], "volume_ratio": _ratio(v[0], v[1]),
                           "trades_count": v[2], "bars_count": v[3], "count_ratio": _ratio(v[2], v[3])}
                       for k, v in tot.items()}
    return out


def analyze_q4(cfg, metas):
    iid = "trades_SPY_%s" % D_NORMAL.isoformat()
    m = _ok(metas, iid)
    if m is None:
        return "NOT COMPUTED: %s not cached" % iid
    tr = prepare_trades(load_df(cfg.out_dir, m))
    ru = rollup_minutes(tr)
    p = Path(cfg.out_dir) / ("rollup_1min_%s.parquet" % iid)
    size = atomic_write_parquet(ru, p)
    return {"item": iid, "requests": m["requests"], "pages": m["pages"], "seconds": m["seconds"], "rows": m["rows"],
            "raw_mb_parquet": m["cached_mb"], "payload_mb_received": round(m["bytes_received"] / MB, 3),
            "rollup_file": p.name, "rollup_rows": int(len(ru)), "rollup_mb": round(size / MB, 6),
            "rollup_over_raw": _ratio(size / MB, m["cached_mb"]),
            "rollup_columns": list(ru.columns),
            "rollup_total_volume": int(ru["volume"].sum()), "rollup_buy_vol": int(ru["buy_vol"].sum()),
            "rollup_sell_vol": int(ru["sell_vol"].sum()), "rollup_unclassified_vol": int(ru["unclassified_vol"].sum()),
            "note": "roll-up trades = FAQ volume rule and no `u` (A5); buy/sell by the tick rule on tick-eligible "
                    "trades (A4). Raw MB = parquet of the normalised rows; payload MB = JSON bytes received."}


def _rollup_sizes(cfg, metas):
    """Write a roll-up parquet for every cached trades item; return {id: (rows, mb)}."""
    sizes = {}
    for iid, m in metas.items():
        if m["kind"] != "trades" or m.get("status") != "ok":
            continue
        ru = rollup_minutes(prepare_trades(load_df(cfg.out_dir, m)))
        sz = atomic_write_parquet(ru, Path(cfg.out_dir) / ("rollup_1min_%s.parquet" % iid))
        sizes[iid] = (int(len(ru)), sz / MB)
    return sizes


def per_minute_quote_stats(q_t_ns, start_ns, end_ns):
    """Quotes per whole minute of [start, end), zero-quote minutes included (A14)."""
    nmin = int((end_ns - start_ns) // NS_MIN)
    if nmin <= 0:
        return None
    t = np.asarray(q_t_ns, dtype=np.int64)
    idx = (t - start_ns) // NS_MIN
    m = (t >= start_ns) & (idx < nmin)
    counts = np.bincount(idx[m], minlength=nmin)
    return {"minutes": nmin, "quotes_counted": int(counts.sum()), "mean": float(counts.mean()),
            "median": float(np.median(counts)), "p90": float(np.percentile(counts, 90)), "max": int(counts.max()),
            "minutes_with_zero_quotes": int((counts == 0).sum())}


def analyze_q6(cfg, metas):
    qs = {i: m for i, m in metas.items() if m["kind"] == "quotes"}
    if not qs:
        return "NOT COMPUTED: no quotes item cached"
    out = {"status": "NOT AVAILABLE" if all(m.get("status") != "ok" for m in qs.values()) else "AVAILABLE",
           "windows": {}}
    for iid, m in qs.items():
        if m.get("status") != "ok":
            out["windows"][iid] = {"status": "NOT AVAILABLE", "http_status": m.get("http_status"),
                                   "error": m.get("error"), "requests": m.get("requests")}
            continue
        q = load_df(cfg.out_dir, m)
        covered_end = min(m["end_ns"], int(q["t_ns"].max())) if len(q) and m.get("truncated") else m["end_ns"]
        pm = per_minute_quote_stats(q["t_ns"].to_numpy(), m["start_ns"], covered_end)
        ext = None
        if pm is not None:
            ext_quotes = pm["mean"] * REGULAR_MINUTES
            ext = {"assumed_minutes": REGULAR_MINUTES, "quotes": ext_quotes,
                   "requests_per_symbol_day": math.ceil(ext_quotes / cfg.limit),
                   "caveat": "extrapolated from a 10-minute window (mean per minute x 390); quote rates are not "
                             "stationary over the session"}
        out["windows"][iid] = {"status": "AVAILABLE", "quotes": int(len(q)), "pages": m["pages"],
                               "requests": m["requests"], "seconds": m["seconds"], "cached_mb": m["cached_mb"],
                               "bytes_received": m["bytes_received"], "truncated": m["truncated"],
                               "quotes_per_minute_all_minutes_incl_zero": pm,
                               "extrapolated_full_session": ext,
                               "quote_condition_counts": dict(condition_code_counts(q["c"])),
                               "quote_size_units_note": "quote sizes changed units on 2025-11-03 (round lots "
                                                        "before, shares after); these windows are after that date"}
    return out


def analyze_q7(cfg, metas):
    qs = {i: m for i, m in metas.items() if m["kind"] == "quotes"}
    if not qs:
        return "NOT COMPUTED: no quotes item cached"
    out = {"windows": {}, "note": "quote sizes changed units on 2025-11-03 (round lots before, shares after) - the "
                                  "windows are after that date. Quote rule: latest quote strictly before the trade; "
                                  "Tick rule per D-Q3. Two quote-rule variants are measured side by side (A13): spec "
                                  "(>= ask buy, <= bid sell, inside -> tick) and lee_ready (> mid buy, < mid sell, == mid "
                                  "-> tick). Two populations (A4): a4_population = price-updating trades; "
                                  "extended_population_incl_volume_only = also volume-only trades (still no `u`, no "
                                  "auction prints), with its own tick-rule run."}
    for iid, m in qs.items():
        if m.get("status") != "ok":
            out["windows"][iid] = "NOT AVAILABLE (quotes endpoint)"
            continue
        tm = _ok(metas, "trades_" + iid[len("quotes_"):])
        if tm is None:
            out["windows"][iid] = "NOT COMPUTED: matching trades item missing"
            continue
        q = load_df(cfg.out_dir, m)
        tr = prepare_trades(load_df(cfg.out_dir, tm))
        end = m["end_ns"]
        if m.get("truncated") and len(q):
            end = min(end, int(q["t_ns"].max()))
        a4 = q7_window(tr, q, m["start_ns"], end)
        ext = q7_window(tr, q, m["start_ns"], end, population="ext")
        out["windows"][iid] = {
            "truncated_quotes": bool(m.get("truncated")),
            "a4_population": a4, "extended_population_incl_volume_only": ext,
            "population_volume_shares": {"a4_price_updating_only": a4["volume_share_of_window_total"],
                                         "extended_incl_volume_only": ext["volume_share_of_window_total"]}}
    return out


def analyze_q8(cfg, metas):
    out = {"by_symbol": {}}
    earliest = {}
    for iid, m in metas.items():
        if not iid.startswith("barhist_"):
            continue
        if m.get("status") != "ok":
            continue
        df = load_df(cfg.out_dir, m)
        for sym in ("SPY", "QQQ"):
            d = df[df["symbol"] == sym]
            first = ns_to_et(d["t_ns"].min()) if len(d) else "none"
            out["by_symbol"].setdefault(sym, {})[m["date"]] = {"earliest_bar": first, "bars_found": int(len(d)),
                                                                "window_et": [m["start_et"], m["end_et"]]}
            if len(d):
                earliest[sym] = min(earliest.get(sym, 1 << 62), int(d["t_ns"].min()))
    out["earliest_bar_overall"] = {s: ns_to_et(v) for s, v in earliest.items()} or "none"
    if not out["by_symbol"]:
        return "NOT COMPUTED: no barhist item cached"
    out["bars_exist_on_2016_01_04"] = all(
        out["by_symbol"].get(s, {}).get(D_HIST.isoformat(), {}).get("bars_found", 0) > 0 for s in ("SPY", "QQQ"))
    return out


def _auction_days(page):
    a = page.get("auctions") if isinstance(page, dict) else None
    if a is None and isinstance(page, dict):
        for k, v in page.items():
            if k not in ("next_page_token", "currency") and isinstance(v, dict):
                a = v
                break
    return a or {}


def _bps(diff, ref):
    return diff / ref * 1e4 if ref else None


def analyze_q9(cfg, metas):
    am = {i: m for i, m in metas.items() if m["kind"] == "auctions" and m.get("status") == "ok"}
    if not am:
        return "NOT COMPUTED: no auctions item cached"
    daily = read_daily(cfg)
    out = {"assumption_A10": "primary closing print = the one from the listing exchange (SPY -> P NYSE Arca, "
                             "QQQ -> Q Nasdaq); condition 6 preferred"}
    for iid, m in sorted(am.items()):
        d = m["date"]
        days = {}
        for page in load_pages(cfg.out_dir, m):
            for sym, lst in _auction_days(page).items():
                for day in lst or []:
                    if str(day.get("d", ""))[:10] == d:
                        days[sym] = day
        for sym in ("SPY", "QQQ"):
            blk = {"auction_found": sym in days}
            day = days.get(sym)
            bm = _ok(metas, "bars_%s_%s" % (sym, d))
            bar1559 = bar1600 = None
            if bm is not None:
                b = load_df(cfg.out_dir, bm)
                t1559 = et_ns(date.fromisoformat(d), "15:59:00")
                t1600 = et_ns(date.fromisoformat(d), "16:00:00")
                r = b[b["t_ns"] == t1559]
                bar1559 = float(r["c"].iloc[0]) if len(r) else None
                r = b[b["t_ns"] == t1600]
                bar1600 = {"close": float(r["c"].iloc[0]), "volume": int(r["v"].iloc[0]),
                           "trades": int(r["n"].iloc[0])} if len(r) else None
            blk["bar_1559_close"] = bar1559 if bm is not None else "n/a: no 1-min bars item for %s %s in the sample" % (sym, d)
            blk["bar_1600"] = bar1600 if bm is not None else "n/a"
            dc = None
            if daily is not None:
                r = daily[(daily["symbol"] == sym) & (daily["date"] == d)]
                dc = float(r["c"].iloc[0]) if len(r) else None
            blk["daily_close_file"] = dc
            if day is None:
                out["%s_%s" % (sym, d)] = blk
                continue
            closes = day.get("c") or []

            def diffs(price):
                ap = float(price)
                return {"vs_bar_1559_close": None if bar1559 is None else {
                            "ref": bar1559, "diff_usd": ap - bar1559, "diff_bps": _bps(ap - bar1559, bar1559)},
                        "vs_daily_close_file": None if dc is None else {
                            "ref": dc, "diff_usd": ap - dc, "diff_bps": _bps(ap - dc, dc)}}

            blk["closing_items"] = [dict({"price": x.get("p"), "condition": x.get("c"), "exchange": x.get("x"),
                                          "size": x.get("s"), "time_utc": x.get("t")}, **diffs(x["p"]))
                                    for x in closes if x.get("p") is not None]
            blk["opening_items_count"] = len(day.get("o") or [])
            listing = LISTING_EXCHANGE[sym]
            on_listing = [x for x in closes if x.get("x") == listing]
            primary = next((x for x in on_listing if x.get("c") == "6"), on_listing[0] if on_listing else None)
            blk["listing_exchange"] = listing
            blk["listing_exchange_print_missing"] = primary is None
            blk["primary_is_fallback"] = False
            if primary is None:
                primary = next((x for x in closes if x.get("c") == "6"), closes[0] if closes else None)
                blk["primary_is_fallback"] = primary is not None
            blk["official_close_used"] = ({"price": primary.get("p"), "condition": primary.get("c"),
                                           "exchange": primary.get("x")} if primary else None)
            if primary is not None:
                blk.update(diffs(primary["p"]))
            # closing-condition trades (6 / M / 9) in the cached trades, if that day was fetched
            tm = _ok(metas, "trades_%s_%s" % (sym, d))
            if tm is not None:
                tr = load_df(cfg.out_dir, tm)
                has = tr["c"].map(lambda cs: any(k in CLOSE_CODES for k in cs.split(",")))
                tc = tr[has & (tr["t_ns"] >= et_ns(date.fromisoformat(d), "15:59:00"))]
                blk["trades_with_closing_conditions_after_1559"] = {
                    "count": int(len(tc)),
                    "first": [{"time_et": ns_to_et(r.t_ns), "price": float(r.p), "size": int(r.s), "c": r.c}
                              for r in tc.head(10).itertuples()]}
            out["%s_%s" % (sym, d)] = blk
    return out


def _live_map(page):
    if isinstance(page, dict) and isinstance(page.get("conditions"), dict):
        return page["conditions"]
    return page if isinstance(page, dict) else {}


def analyze_conditions(cfg, metas):
    """F6: the cached live condition maps vs the codes seen in the cached trades and the FAQ table."""
    maps = {"trade": {}, "quote": {}}
    for tick in maps:
        for tape in ("A", "B", "C"):
            m = _ok(metas, "conditions_%s_%s" % (tick, tape))
            if m is not None:
                pages = load_pages(cfg.out_dir, m)
                maps[tick][tape] = _live_map(pages[0]) if pages else {}
    if not maps["trade"]:
        return "NOT COMPUTED: no trade condition map cached"
    seen = {}
    for iid, m in sorted(metas.items()):
        if m["kind"] != "trades" or m.get("status") != "ok":
            continue
        tr = load_df(cfg.out_dir, m)
        g = tr.groupby("c")["s"].agg(["sum", "count"])
        for cs, r in g.iterrows():
            for code in (cs.split(",") if cs != "" else []):
                e = seen.setdefault(code, {"trades": 0, "volume": 0, "items": set()})
                e["trades"] += int(r["count"])
                e["volume"] += int(r["sum"])
                e["items"].add(iid)
    names = lambda code: {tape: mp.get(code) for tape, mp in maps["trade"].items()}
    seen_not_faq = {c: {"trades": e["trades"], "volume": e["volume"], "items": sorted(e["items"]),
                        "live_name_by_tape": names(c)} for c, e in sorted(seen.items()) if c not in FAQ_CODES}
    live_codes = set()
    for mp in maps["trade"].values():
        live_codes |= set(mp)
    live_not_faq = {c: names(c) for c in sorted(live_codes) if c not in FAQ_CODES}
    out = {"trade_map_tapes_cached": sorted(maps["trade"]), "quote_map_tapes_cached": sorted(maps["quote"]),
           "trade_codes_seen_in_cached_trades_not_in_faq_table": seen_not_faq,
           "live_trade_map_codes_not_in_faq_table": live_not_faq,
           "faq_codes_missing_from_every_cached_live_trade_map": sorted(c for c in FAQ_CODES if c not in live_codes),
           "trade_codes_seen_not_in_any_live_map": sorted(c for c in seen if c not in live_codes),
           "live_trade_map_names": maps["trade"], "live_quote_map_names": maps["quote"]}
    qseen = {}
    for iid, m in sorted(metas.items()):
        if m["kind"] == "quotes" and m.get("status") == "ok":
            for code, n in condition_code_counts(load_df(cfg.out_dir, m)["c"]).items():
                qseen[code] = qseen.get(code, 0) + n
    out["quote_codes_seen_with_live_names"] = {c: {"count": n, "live_name_by_tape": {
        tape: mp.get(c) for tape, mp in maps["quote"].items()}} for c, n in sorted(qseen.items())}
    return out


def _count_selection_symbol_days(sel_dir):
    import pyarrow.parquet as pq
    n, files = 0, 0
    for p in sorted(Path(sel_dir).glob("top20_*.parquet")):
        n += pq.ParquetFile(p).metadata.num_rows
        files += 1
    return n, files


def trading_days(a, b):
    """(sessions, early closes) between a and b inclusive: weekdays that are not NYSE holidays (A9)."""
    c = cal.load_calendar()
    cal.check_coverage(a)
    cal.check_coverage(b)
    n = early = 0
    d = a
    while d <= b:
        if d.weekday() < 5 and c.get(d) != cal.HOLIDAY:
            n += 1
            early += c.get(d) == cal.EARLY
        d += timedelta(days=1)
    return n, early


def _req_hours(requests, rate=RATE_PER_MIN):
    return requests / rate / 60.0


def seconds_per_page(metas):
    """Measured seconds per page (= per request, retries excluded) for each endpoint kind, from the cached items'
    meta: sum(seconds) / sum(pages) over the ok items of that kind. None where nothing was measured."""
    out = {}
    for kind in ("trades", "bars", "quotes"):
        ms = [m for m in metas.values() if m["kind"] == kind and m.get("status") == "ok" and (m.get("pages") or 0) > 0]
        pages = sum(m["pages"] for m in ms)
        out[kind] = {"seconds_per_page": (sum(m["seconds"] for m in ms) / pages) if pages else None,
                     "items": len(ms), "pages": pages}
    return out


def _times(requests, kind, spp):
    """Hours for `requests` sequential requests: at the measured seconds per page of `kind`, and the 180/min floor."""
    sp_ = (spp.get(kind) or {}).get("seconds_per_page")
    floor = _req_hours(requests)
    return {"hours_at_measured_rate": (requests * sp_ / 3600.0) if sp_ is not None else None,
            "hours_at_180_per_min_floor": floor, "hours_at_180_per_min": floor}


def analyze_q10(cfg, metas, rollups):
    daily = read_daily(cfg)
    spp = seconds_per_page(metas)
    out = {"rate_per_min": RATE_PER_MIN, "limit": cfg.limit, "measured_seconds_per_page_by_endpoint": spp,
           "formulas": {
               "hours": "sequential download: hours_at_measured_rate = requests * measured seconds per page of that "
                        "endpoint / 3600 (seconds per page = sum(item seconds) / sum(item pages) over the cached ok "
                        "items of the endpoint: trades, bars, quotes); hours_at_180_per_min_floor = requests / 180 / 60 "
                        "(the rate limit alone, a lower bound that the measured rate must not be replaced by)",
               "trades_SPY_QQQ": "per symbol: requests = sum over days of ceil(r * n_day / limit); r = rows fetched in "
                                 "the 09:30-16:00:59 window / daily-bar n, measured on that symbol's sample day(s); "
                                 "n_day from the daily file; hours = requests / 180 / 60; raw MB = rows * measured "
                                 "parquet bytes per row; rolled-up MB = days * measured MB of the 1-min roll-up",
               "stocks_in_play": "requests = symbol_days * pages per symbol-day (measured on rank 1 and rank 20: "
                                 "low = min, mid = mean, high = max); raw MB = symbol_days * measured MB per symbol-day; "
                                 "rolled-up MB = symbol_days * measured roll-up MB (120 one-minute rows)",
               "bars_SPY_QQQ": "A) one request per day with both symbols (window 09:30-16:00:59): requests = days; "
                               "B) one continuous range query: requests = ceil(2 * days * bars_per_day / limit) - a "
                               "range query also returns extended-hours bars that are not measured here, so B is a "
                               "lower bound; days = weekdays minus NYSE holidays from ofl.calendar_nyse (A9), early-close days "
                               "scaled by 210/391; MB = bars * measured bytes per bar"},
           "assumptions": ["A9: trading days from ofl.calendar_nyse; early-close days count as sessions"]}
    # --- measured seconds per request
    tot_req = sum(m.get("requests") or 0 for m in metas.values() if m.get("status") == "ok")
    tot_sec = sum(m.get("seconds") or 0 for m in metas.values() if m.get("status") == "ok")
    out["measured_seconds_per_request"] = _ratio(tot_sec, tot_req)
    # --- SPY / QQQ trades
    lo, hi = Q10_TRADES_RANGE
    syms = {}
    for sym in ("SPY", "QQQ"):
        samples = [m for m in metas.values() if m["kind"] == "trades" and m.get("status") == "ok" and m["symbol"] == sym]
        if not samples or daily is None:
            syms[sym] = "NOT COMPUTED: no trades sample or no daily file"
            continue
        rows = sum(m["rows"] for m in samples)
        nsum = 0
        for m in samples:
            r = daily[(daily["symbol"] == sym) & (daily["date"] == m["date"])]
            nsum += int(r["n"].iloc[0]) if len(r) else 0
        if nsum == 0:
            syms[sym] = "NOT COMPUTED: sample days not in the daily file"
            continue
        r_ratio = rows / nsum
        dd = daily[(daily["symbol"] == sym) & (daily["date"] >= lo.isoformat()) & (daily["date"] <= hi.isoformat())]
        reqs = int(sum(math.ceil(r_ratio * float(n) / cfg.limit) for n in dd["n"]))
        cal_days, cal_early = trading_days(lo, hi)
        est_rows = r_ratio * float(dd["n"].sum())
        bpr = sum(m["cached_mb"] for m in samples) * MB / rows if rows else None
        ru_mb = None
        if rollups:
            ru = [rollups[m["id"]][1] for m in samples if m["id"] in rollups]
            ru_mb = float(np.mean(ru)) if ru else None
        syms[sym] = {"days_in_range": int(len(dd)), "calendar_trading_days_in_range": cal_days,
                     "calendar_early_closes_in_range": cal_early, "sum_daily_n": float(dd["n"].sum()), "r_rows_per_daily_n": r_ratio,
                     "sample_days_used": [m["date"] for m in samples], "est_rows": est_rows, "requests": reqs,
                     **_times(reqs, "trades", spp),
                     "raw_parquet_bytes_per_row": bpr, "raw_mb": est_rows * bpr / MB if bpr else None,
                     "rolled_up_mb": ru_mb * len(dd) if ru_mb is not None else None}
    out["trades_SPY_QQQ_%s_to_%s" % (lo, hi)] = syms
    if all(isinstance(v, dict) for v in syms.values()):
        r = sum(v["requests"] for v in syms.values())
        out["trades_SPY_QQQ_total"] = {"requests": r, **_times(r, "trades", spp),
                                       "raw_mb": sum(v["raw_mb"] or 0 for v in syms.values()),
                                       "rolled_up_mb": sum(v["rolled_up_mb"] or 0 for v in syms.values())}
    # --- Stocks in Play
    sip = [m for m in metas.values() if m["kind"] == "trades" and m.get("status") == "ok" and m["role"] in ("sip_rank1", "sip_rank20")]
    if len(sip) == 2 and Path(cfg.selection_dir).is_dir():
        sd, nfiles = _count_selection_symbol_days(cfg.selection_dir)
        pg = [m["pages"] for m in sip]
        mb = float(np.mean([m["cached_mb"] for m in sip]))
        rus = [rollups[m["id"]][1] for m in sip if m["id"] in rollups]
        ru_mb = float(np.mean(rus)) if rus else None
        out["trades_stocks_in_play_0930_1130"] = {
            "symbol_days": sd, "selection_files": nfiles,
            "pages_per_symbol_day": {m["role"]: m["pages"] for m in sip},
            "requests": {"low": sd * min(pg), "mid": sd * float(np.mean(pg)), "high": sd * max(pg)},
            "hours_at_180_per_min": {"low": _req_hours(sd * min(pg)), "mid": _req_hours(sd * float(np.mean(pg))),
                                     "high": _req_hours(sd * max(pg))},
            "hours_at_measured_rate": {k: _times(v, "trades", spp)["hours_at_measured_rate"] for k, v in (
                ("low", sd * min(pg)), ("mid", sd * float(np.mean(pg))), ("high", sd * max(pg)))},
            "raw_mb_mid": sd * mb, "rolled_up_mb_mid": sd * ru_mb if ru_mb is not None else None}
    else:
        out["trades_stocks_in_play_0930_1130"] = "NOT COMPUTED: need both stock trades items and the selection dir"
    # --- bars
    bars = [m for m in metas.values() if m["kind"] == "bars" and m.get("status") == "ok" and m["symbol"] in ("SPY", "QQQ")
            and m["role"] in ("spy_normal", "spy_heavy", "qqq", "qqq_heavy")]
    if bars:
        bpd = float(np.mean([m["rows"] for m in bars]))
        bpb = sum(m["cached_mb"] for m in bars) * MB / sum(m["rows"] for m in bars)
        blo, bhi = Q10_BARS_RANGE
        days, early = trading_days(blo, bhi)
        eff_days = (days - early) + early * EARLY_CLOSE_BAR_FRACTION
        a_req = days
        b_req = math.ceil(2 * eff_days * bpd / cfg.limit)
        out["bars_SPY_QQQ_%s_to_%s" % (blo, bhi)] = {
            "bars_per_symbol_day_measured": bpd, "trading_days_from_calendar": days, "of_which_early_close": early,
            "early_close_bar_fraction_assumed": EARLY_CLOSE_BAR_FRACTION,
            "A_one_request_per_day": dict({"requests": a_req}, **_times(a_req, "bars", spp)),
            "B_continuous_range_lower_bound": dict({"requests": b_req}, **_times(b_req, "bars", spp)),
            "bars_total": 2 * eff_days * bpd, "parquet_bytes_per_bar": bpb, "mb": 2 * eff_days * bpd * bpb / MB,
            "note": "1-min bars are already the rolled-up form; MB is the same raw or rolled up"}
    else:
        out["bars_SPY_QQQ"] = "NOT COMPUTED: no SPY/QQQ bars items"
    # --- the heavy SPY day skipped by D-Q34: cost extrapolated from the measured seconds per trades page
    hid = "trades_SPY_2025-04-07"
    if hid not in metas and daily is not None:
        spy_s = [m for m in metas.values() if m["kind"] == "trades" and m.get("status") == "ok" and m["symbol"] == "SPY"]
        r = daily[(daily["symbol"] == "SPY") & (daily["date"] == D_HEAVY.isoformat())]
        sp_ = spp["trades"]["seconds_per_page"]
        if spy_s and len(r) and sp_ is not None:
            ratio = sum(m["rows"] for m in spy_s) / sum(
                int(daily[(daily["symbol"] == "SPY") & (daily["date"] == m["date"])]["n"].iloc[0]) for m in spy_s)
            pages = math.ceil(ratio * float(r["n"].iloc[0]) / cfg.limit)
            out["skipped_heavy_day_trades_SPY_2025-04-07"] = {
                "status": "not fetched - skipped by D-Q34", "daily_n": int(r["n"].iloc[0]), "rows_per_daily_n": ratio,
                "estimated_pages": pages, "estimated_seconds_at_measured_rate": pages * sp_,
                "formula": "pages = ceil(rows/daily-n ratio of the fetched SPY day(s) * daily n / limit); seconds = "
                           "pages * measured seconds per trades page"}
    return out


QUESTIONS_ELSEWHERE = {
    "q1": "answered by the unit tests: .venv\\Scripts\\python.exe -B -m unittest discover -s tests -v (card P1.2/P1.5)",
    "q2": "answered by data\\orbsip\\MANIFEST.json (SHA-256 per copied file, card P1.3)",
    "q3": "answered by docs\\reference\\alpaca_api.md (raw Alpaca docs, card P1.4)",
}


def assumption_list():
    """The A1..A20 blocks of the module docstring, one string each."""
    body = __doc__.split("ASSUMPTION list", 1)[1]
    blocks = re.split(r"\n  (?=A\d+\s)", "\n" + body)
    return [" ".join(b.split()) for b in blocks if re.match(r"\s*A\d+\s", b)]


# ------------------------------------------------------------------------------------------------
# Card P1.10 / D-Q35 analysis (cache only)
# ------------------------------------------------------------------------------------------------
def is_p110(m):
    return str(m.get("role", "")).startswith("p110")


def max_concurrent(attempts):
    """Largest number of attempts whose [t0, t1] intervals overlap (sweep over the recorded times)."""
    ev = sorted([(a["t0"], 1) for a in attempts] + [(a["t1"], -1) for a in attempts], key=lambda x: (x[0], x[1]))
    cur = best = 0
    for _, d in ev:
        cur += d
        best = max(best, cur)
    return best


def config_metrics(invocations):
    """Measurements of one configuration from its recorded attempts (all invocations; walls are summed)."""
    atts = [a for inv in invocations for a in inv["attempts"]]
    ok = [a for a in atts if a["status"] == 200]
    wall = sum(max(a["t1"] for a in inv["attempts"]) - min(a["t0"] for a in inv["attempts"])
               for inv in invocations if inv["attempts"])
    lat = np.array([a["t1"] - a["t0"] for a in ok], dtype=float)
    nbytes = sum(a["bytes"] for a in atts)
    return {"invocations": len(invocations), "attempts": len(atts), "pages_ok": len(ok),
            "errors": len(atts) - len(ok), "wall_seconds": wall,
            "pages_per_min": (len(ok) / wall * 60.0) if wall > 0 else None,
            "bytes": nbytes, "mb_per_s": (nbytes / MB / wall) if wall > 0 else None,
            "page_latency_s": {"median": _pct(lat, 50), "p90": _pct(lat, 90),
                               "max": float(lat.max()) if len(lat) else None},
            "max_concurrent_observed": max(max_concurrent(inv["attempts"]) for inv in invocations if inv["attempts"])
            if atts else 0}


def sip_check_vs_full1m(cfg, m):
    """Q5-style check of one Stocks-in-Play item against the cached orb-sip 1-min bars of the same day."""
    f = Path(cfg.full1m_dir) / ("%s.parquet" % m["date"])
    if not f.is_file():
        return "NOT COMPUTED: %s not found" % f.name
    b = pd.read_parquet(f)
    b = b[b["symbol"] == m["symbol"]]
    if len(b) == 0:
        return "NOT COMPUTED: no %s bars in %s" % (m["symbol"], f.name)
    bars = pd.DataFrame({"t_ns": b["t"].dt.tz_convert(None).to_numpy().astype("datetime64[ns]").astype("int64"),
                         "v": b["v"].to_numpy().astype("int64"), "n": b["n"].to_numpy().astype("int64")})
    tr = prepare_trades(load_df(cfg.out_dir, m))
    s_ns, e_ns = m["start_ns"], m["end_ns"]
    out = {"bars_file": f.name, "bars_rows": int(len(bars)), "trades_rows": int(len(tr)),
           "note": "bars are raw/unadjusted like the trades; minutes 09:30-11:29 ET compared"}
    for name, mask in (("i_all_trades", np.ones(len(tr), dtype=bool)), ("ii_faq_volume_rule", tr["vol_ok"].to_numpy()),
                       ("iii_faq_volume_rule_without_u", tr["clean"].to_numpy())):
        out[name] = compare_variant(tr, mask, bars, s_ns, e_ns)
    return out


def analyze_p110(cfg, metas):
    """results["p1_10"]: None when no P1.10 item is cached."""
    mine = {k: m for k, m in metas.items() if is_p110(m)}
    if not mine:
        return None
    out = {"decision": EXTENSIONS["D-Q35"]["text"] if "D-Q35" in EXTENSIONS else "D-Q35", "configs": {}}
    for name, d, workers, _ in P110_CONFIGS:
        ids = ["trades_SPY_%s_s%d" % (d.isoformat(), k) for k in range(1, len(P110_SLICES) + 1)]
        have = [metas[i] for i in ids if i in metas and metas[i].get("status") == "ok"]
        blk = {"day": d.isoformat(), "concurrency_configured": workers, "items": ids, "items_cached_ok": len(have),
               "items_complete": len(have) == len(ids), "pages": sum(m["pages"] for m in have),
               "rows": sum(m["rows"] for m in have), "cached_mb": sum(m["cached_mb"] for m in have)}
        f = Path(cfg.out_dir) / ("p110_cfg_%s.json" % name)
        if f.is_file():
            doc = json.loads(f.read_text(encoding="utf-8"))
            blk.update(config_metrics(doc["invocations"]))
        else:
            blk["measurement"] = "NOT COMPUTED: no p110_cfg_%s.json (config not run)" % name
        out["configs"][name] = blk
    sip = sorted((m for m in mine.values() if m.get("role") == "p110_sip" and m.get("status") == "ok"),
                 key=lambda m: (m["date"], m["symbol"]))
    out["sip_pairs_pinned_in_code"] = P110_SIP_PINNED
    out["sip_symbol_days"] = [{"date": m["date"], "symbol": m["symbol"], "id": m["id"], "pages": m["pages"],
                               "requests": m["requests"], "seconds": m["seconds"], "rows": m["rows"],
                               "cached_mb": m["cached_mb"], "check_vs_full1m": sip_check_vs_full1m(cfg, m)}
                              for m in sip]
    # --- revised S1 download estimate from all 12 measured stock symbol-days
    old = [m for m in metas.values() if m.get("role") in ("sip_rank1", "sip_rank20") and m["kind"] == "trades"
           and m.get("status") == "ok"]
    twelve = sip + old
    est = {"symbol_days_measured": len(twelve), "from_new": len(sip), "from_base": len(old),
           "formulas": {
               "requests": "all selection symbol-days (09:30-11:30) x pages per symbol-day (mean of the measured "
                           "symbol-days; median and p90 shown too)",
               "hours_sequential": "requests x sequential seconds per page / 3600; sequential s/page = sum(item seconds) / "
                                   "sum(item pages) over the measured stock symbol-days",
               "hours_parallel": "requests x (60 / best measured pages-per-minute of c1/c2/c4) / 3600, never below the "
                                 "180/min floor; the SPY page rate is applied to smaller stock pages (A19)",
               "hours_floor_180_per_min": "requests / 180 / 60"}}
    if twelve and Path(cfg.selection_dir).is_dir():
        pages = np.array([m["pages"] for m in twelve], dtype=float)
        sd, nfiles = _count_selection_symbol_days(cfg.selection_dir)
        seq = sum(m["seconds"] for m in twelve) / max(1.0, float(pages.sum()))
        ppms = [b["pages_per_min"] for b in out["configs"].values() if b.get("pages_per_min")]
        best = max(ppms) if ppms else None
        par = max(60.0 / best, 60.0 / RATE_PER_MIN) if best else None
        reqs = sd * float(pages.mean())
        est.update({"pages_per_symbol_day": {"median": float(np.median(pages)), "p90": float(np.percentile(pages, 90)),
                                             "mean": float(pages.mean()), "min": float(pages.min()),
                                             "max": float(pages.max()), "values": [float(x) for x in pages]},
                    "selection_symbol_days": sd, "selection_files": nfiles,
                    "requests_on_mean": reqs, "requests_on_median": sd * float(np.median(pages)),
                    "requests_on_p90": sd * float(np.percentile(pages, 90)),
                    "sequential_seconds_per_page": seq, "hours_sequential_on_mean": reqs * seq / 3600.0,
                    "best_parallel_pages_per_min": best, "parallel_seconds_per_page": par,
                    "hours_parallel_on_mean": (reqs * par / 3600.0) if par else None,
                    "hours_floor_180_per_min_on_mean": _req_hours(reqs)})
    else:
        est["status"] = "NOT COMPUTED: no measured stock symbol-days or no selection dir"
    out["s1_download_estimate"] = est
    return out


def analyze(cfg, out=print):
    cfg.out_dir = Path(cfg.out_dir)
    metas_all = load_metas(cfg.out_dir)
    metas = {k: m for k, m in metas_all.items() if not is_p110(m)}        # A20: existing blocks ignore P1.10 items
    res = {"sample_items": {iid: _item_row(m) for iid, m in sorted(metas_all.items())},
           "assumptions": assumption_list(),
           "units": "MB = 10^6 bytes; times are America/New_York unless suffixed _utc"}
    st = load_run_state(cfg.out_dir)
    ext_usage = {}
    for ext in shown_extensions(st["history"]):
        spec = EXTENSIONS[ext]
        r, sec = extension_spent(st["history"], ext)
        try:
            items_of_ext = ext_items(ext, cfg)
        except Exception:                                              # P1.10 items need the selection files
            items_of_ext = []
        ext_usage[ext] = {"caps": {"requests": spec["requests"], "seconds": spec["seconds"]}, "items": items_of_ext,
                          "spent": {"requests": r, "seconds": round(sec, 3)},
                          "remaining": {"requests": max(0, spec["requests"] - r),
                                        "seconds": round(max(0.0, spec["seconds"] - sec), 3)},
                          "decision": spec["text"]}
    br, bs = extension_spent(st["history"], None)
    res["run"] = {"cumulative_over_all_invocations": st.get("cumulative"), "per_invocation": st["history"],
                  "base_budget": {"caps": {"requests": MAX_REQUESTS, "seconds": MAX_SECONDS},
                                  "spent": {"requests": br, "seconds": round(bs, 3)}},
                  "extensions": ext_usage,
                  "caps_apply_cumulatively": {"max_requests": MAX_REQUESTS, "max_seconds": MAX_SECONDS},
                  "wall_time_overrun_bound_s": OVERRUN_BOUND_S,
                  "note": "request counts are HTTP attempts (retries and aborted unsaved attempts included); wall time "
                          "counts time inside `run` only; per-item numbers are in sample_items"} \
        if st["history"] else "no run_state.json (run not executed here)"
    res.update(QUESTIONS_ELSEWHERE)
    try:
        planned = [i.id for i in build_items(cfg)]
    except Exception:                                                  # the item list needs the top20 file
        planned = []
    res["not_fetched"] = {iid: ("not fetched - skipped by %s" % SKIPPED_BY_DECISION[iid]
                                if iid in SKIPPED_BY_DECISION else "not fetched (not in the cache)")
                          for iid in planned if iid not in metas}
    res["trade_composition"] = {iid: trade_composition(prepare_trades(load_df(cfg.out_dir, m)))
                                for iid, m in sorted(metas.items()) if m["kind"] == "trades" and m.get("status") == "ok"}
    res["conditions"] = analyze_conditions(cfg, metas)
    res["q4"] = analyze_q4(cfg, metas)
    res["q5"] = analyze_q5(cfg, metas)
    res["q6"] = analyze_q6(cfg, metas)
    res["q7"] = analyze_q7(cfg, metas)
    res["q8"] = analyze_q8(cfg, metas)
    res["q9"] = analyze_q9(cfg, metas)
    rollups = _rollup_sizes(cfg, metas)
    res["q10"] = analyze_q10(cfg, metas, rollups)
    p110 = analyze_p110(cfg, metas_all)
    if p110 is not None:
        res["p1_10"] = p110
    res = _clean(res)
    atomic_write_text(cfg.out_dir / "results.json", json.dumps(res, indent=1, sort_keys=False))
    return res


# ------------------------------------------------------------------------------------------------
# CLI
# ------------------------------------------------------------------------------------------------
def _summary(state, res, cfg, out):
    out("")
    out("==== Phase 1 spike summary ====")
    out("status           : %s" % state["status"])
    if state.get("extension"):
        out("budget extension : %s (caps %d requests / %d s; the base budget stays spent)" % (
            state["extension"], state["caps"]["max_requests"], state["caps"]["max_seconds"]))
    if state["status"] == "stopped":
        out("STOP            : [%s] %s" % (state["stop_kind"], state["stop_reason"]))
    out("requests (run)  : %d this invocation, %d cumulative (cap %d)" % (
        state["requests_this_run"], state["cumulative_requests"], state["caps"]["max_requests"]))
    out("elapsed         : %.1f s this invocation, %.1f s cumulative (cap %d s)" % (
        state["elapsed_s"], state["cumulative_seconds"], state["caps"]["max_seconds"]))
    out("items fetched   : %d, skipped (cached): %d" % (len(state["items_fetched"]), len(state["items_skipped_cached"])))
    if state["items_quotes_not_available"]:
        out("quotes          : NOT AVAILABLE (%s)" % ", ".join(state["items_quotes_not_available"]))
    out("results         : %s" % (Path(cfg.out_dir) / "results.json"))


def main(argv=None, client_factory=None, clock=time.monotonic, out=print):
    ap = argparse.ArgumentParser(description="Phase 1 data spike (P1.5)")
    ap.add_argument("command", choices=["plan", "run", "analyze"])
    ap.add_argument("--out-dir", default=str(Config.out_dir))
    ap.add_argument("--top20", default=str(Config.top20_path))
    ap.add_argument("--daily", default=str(Config.daily_path))
    ap.add_argument("--selection-dir", default=str(Config.selection_dir))
    ap.add_argument("--full1m-dir", default=str(Config.full1m_dir))
    ap.add_argument("--max-requests", type=int, default=None)
    ap.add_argument("--max-seconds", type=float, default=None)
    ap.add_argument("--only", nargs="+", metavar="ID", default=None, help="run only these item ids, in this order")
    ap.add_argument("--extension", choices=sorted(EXTENSIONS), default=None,
                    help="use a budget extension from the EXTENSIONS table (run only)")
    ap.add_argument("--dry-run", action="store_true", help="with run: behave like plan, construct no client")
    a = ap.parse_args(argv)
    if a.extension is not None and a.command == "analyze":
        ap.error("--extension is only valid with plan and run")
    if a.only is not None and a.command == "analyze":
        ap.error("--only is only valid with plan and run")
    cap_r, cap_s = applicable_caps(a.extension)
    if (a.max_requests is not None and a.max_requests > cap_r) or (a.max_seconds is not None and a.max_seconds > cap_s):
        ap.error("the caps may only be lowered: the limits here are %d requests and %d seconds" % (cap_r, cap_s))
    cfg = Config(out_dir=Path(a.out_dir), top20_path=Path(a.top20), daily_path=Path(a.daily),
                 selection_dir=Path(a.selection_dir), full1m_dir=Path(a.full1m_dir))
    if a.command in ("plan", "run"):
        try:
            select_items(build_all_items(cfg), a.only, a.extension, cfg)       # unknown ids -> exit 2 before any client exists
        except ValueError as e:
            ap.error(str(e))
    if a.command == "plan" or (a.command == "run" and a.dry_run):
        out(plan_text(cfg, a.only, a.extension)[0])
        return 0
    if a.command == "analyze":
        analyze(cfg)
        out("wrote %s" % (cfg.out_dir / "results.json"))
        return 0
    # run: the ONLY place a client is constructed
    try:
        client = client_factory() if client_factory is not None else build_client()
    except ac.MissingKeys as e:
        out("cannot start: %s" % scrub(e))
        return 1
    runner = Runner(cfg, client, clock=clock, max_requests=a.max_requests, max_seconds=a.max_seconds, out=out,
                    only=a.only, extension=a.extension)
    state = runner.run()
    res = None
    try:
        res = analyze(cfg)
    except Exception as e:                                                # partial cache must not hide the stop reason
        out("analysis failed: %s: %s" % (type(e).__name__, scrub(e)[:300]))
    _summary(state, res, cfg, out)
    return 0 if state["status"] == "completed" else 2


if __name__ == "__main__":
    sys.exit(main())
