"""S1 backtest (Phase 4, card P4.6): fade of failed 15-minute opening-range breakouts back toward VWAP.

Purpose
  Pure functions that turn the derived order-flow frames of one symbol-day (`of1` = 1-minute rows 09:30 .. last
  regular minute, `of5` = 5-minute buckets, written by tools/build_s1_orderflow.py with the Phase 2 engine) into the
  opening range, the failed-breakout signal, one simulated trade per symbol-day, and a $25,000 multi-symbol portfolio
  with costs. No file I/O, no network, no global mutable state; pandas / numpy / stdlib plus ofl.costs and
  ofl.calendar_nyse (ofl.metrics consumes the `daily` / `trades` frames unchanged, D-Q66). Research only (D-Q23).

Input columns used
  of1: minute (tz-aware ET row start), o h l c (NaN when the minute has no Alpaca bar), vwap (carried forward over
       minutes without a bar, as the engine does, so "the VWAP of the previous 1-min row" is the previous POSITIONAL row),
       n_trades (trade-derived, NaN after 11:29 by D-Q50).
  of5: bucket (tz-aware ET), h l c, bar_delta, absorption_ratio (trade-derived, NaN where masked or undefined, D-Q42).
  A symbol-day is a dict {date, symbol, rank, rvol, of1, of5}; rank 1 = highest RVOL.

Timing convention (ET wall clock; a row/bucket is labelled by its START)
  signal bucket 09:45 .. 11:25 (D-Q8), known at its END; entry at the OPEN of the first 1-minute row with OHLC that starts
  at or after that end and no later than end + 5 min and 11:30 (D-Q11, D-Q64); stop active from the entry bar itself
  (D-Q65); target checked from the bar AFTER entry against the VWAP of the previous row (D-Q13); otherwise exit at the
  close of the last regular row with OHLC (D-Q13, S1-R8). Nothing after the signal bucket reaches the signal; nothing
  after the exit reaches the trade; the size uses only the start-of-day equity and the entry/stop prices.

Function -> decision row / Foreman ruling
  opening_range   D-Q9 (high/low of the 15 rows 09:30-09:44), D-Q64 (None unless all 15 rows have OHLC).
  first_signal    D-Q8 (buckets 09:45-11:25), D-Q9 (first breakout bucket per side, wick counts, strict >/<, bucket
                  breaking both levels before any signal -> "both sides", S1-R1), D-Q10 + D-Q6 + D-Q42 + D-Q47 (failure
                  test; NaN absorption ratio is not absorption), D-Q12 (stop = extreme -/+ 1 tick), D-Q14 (first passing
                  breakout in time is THE signal), D-Q64 (bucket without OHLC cannot break out); S1-R10 shapes/reasons.
  simulate_trade  D-Q11 (entry at the next row's open +/- slippage, skip rules on the RAW open against the previous row's
                  VWAP, S1-R2), D-Q12 (stop fill at the worse of stop and open +/- slippage, stop first in a shared bar),
                  D-Q13 + D-Q41 + D-Q49 (target: trade-through by 1 tick of the previous row's VWAP, filled at that VWAP
                  +/- slippage; close exit), D-Q21 (slippage_ticks), D-Q64, D-Q65, S1-R3 (risk per share from the entry
                  FILL), S1-R8, S1-R10.
  run             D-Q15 (1 % risk of start-of-day equity, caps of 4x equity per position and on the open gross notional,
                  entry-time order then rank, < 1 share skipped), S1-R3, S1-R9 (a position is open at a later entry if its
                  exit_time >= that entry_time), D-Q30 (ofl.costs.trade_costs, version "b"), D-Q66 (daily frame over every
                  NYSE trading day, E_open = previous E_close, one trade = one symbol-day), D-Q14, D-Q22/S1-R4 (`exclude`
                  hook, applied to every candidate before sizing), S1-R6 (r_multiple), S1-R7 ("no trades"), S1-R10.
  ssr_active      D-Q22 (day t-1 low <= 0.9 x day t-2 close, or a 1-min low before the entry <= 0.9 x day t-1 close).
  benchmark_buy_hold_spy  D-Q69 (adjusted closes, first day's close = base, no costs, 1x).

ASSUMPTIONS (also in the P4.6 report)
  * Prices are cents on a tick grid; strict comparisons against a "price - 1 tick" threshold use a tolerance of 1e-9, and
    the stop is rounded to 8 decimals, so that float noise cannot flip a cent-exact comparison.
  * A frame without an `n_trades` column, or with only NaN/0 in 09:30-11:29, is "no trades" (S1-R7).
  * Rows are in time order. `of5` bucket and `of1` minute are tz-aware ET (a naive timestamp is read as ET).
  * When the entry skip rules "beyond stop" and "at or past vwap" both hold, "entry beyond stop" is reported.
  * Candidates that fail a skip rule never reach `exclude`; `exclude` is called once per remaining candidate, in
    (entry_time, rank) order, before sizing; an excluded trade frees its notional (it is never "open").
  * benchmark_buy_hold_spy takes a DataFrame of daily adjusted closes (date + one of c_adj / c / close) because the module
    does no I/O; like the S2 benchmark the first day in the period is the base (E_close = capital) and a NaN close
    carries the previous equity forward.
"""
import math
from datetime import timedelta

import numpy as np
import pandas as pd

from . import calendar_nyse
from .config import ET, to_date
from .costs import trade_costs

TICK = 0.01
CAPITAL = 25000.0
RISK_FRACTION = 0.01
NOTIONAL_CAP = 4.0
AR_THRESHOLD = 2.0
EPS = 1e-9

REASON_NO_TRADES = "no trades"
REASON_OR_INCOMPLETE = "opening range incomplete"
REASON_NO_BREAKOUT = "no breakout"
REASON_NO_FAILURE = "breakout without failure"
REASON_BOTH = "both sides"
REASON_NO_ENTRY = "no entry bar"
REASON_BEYOND_STOP = "entry beyond stop"
REASON_PAST_VWAP = "entry at or past vwap"
REASON_ZERO_SHARES = "zero shares"
REASON_EXCLUDED = "excluded"

DAILY_COLS = ["date", "E_open", "day_pnl", "E_close"]
TRADE_COLS = ["date", "symbol", "rank", "side", "signal_bucket", "entry_time", "entry_fill", "stop", "exit_time",
              "exit_fill", "exit_reason", "shares", "gross_pnl", "commission", "sec_fee", "taf_fee", "net_pnl",
              "r_multiple"]
SKIPPED_COLS = ["date", "symbol", "reason"]

_OR_FIRST, _OR_LAST = 9 * 60 + 30, 9 * 60 + 44          # opening-range rows 09:30 .. 09:44
_SIG_FIRST, _SIG_LAST = 9 * 60 + 45, 11 * 60 + 25       # signal buckets 09:45 .. 11:25
_ENTRY_LAST = 11 * 60 + 30                              # no entries after 11:30
_WINDOW_LAST = 11 * 60 + 29                             # trade window for the "no trades" test (S1-R7)
_BUCKET_MIN = 5


# ----------------------------------------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------------------------------------
def _clock(x):
    """Wall-clock minute of day (ET) of a Series / DatetimeIndex / Timestamp-like; naive values are read as ET."""
    if isinstance(x, (pd.Series, pd.DatetimeIndex)):
        s = pd.Series(pd.to_datetime(x))
        if s.dt.tz is not None:
            s = s.dt.tz_convert(ET)
        return (s.dt.hour.to_numpy() * 60 + s.dt.minute.to_numpy()).astype(np.int64)
    t = pd.Timestamp(x)
    if t.tzinfo is not None:
        t = t.tz_convert(ET)
    return t.hour * 60 + t.minute


def _prep1(of1):
    """Arrays of a 1-minute frame (positional rows)."""
    f = lambda c: of1[c].to_numpy(dtype=float) if c in of1.columns else np.full(len(of1), np.nan)   # noqa: E731
    o, h, lo, c = f("o"), f("h"), f("l"), f("c")
    return {"mm": _clock(of1["minute"]), "minute": of1["minute"], "o": o, "h": h, "l": lo, "c": c,
            "vwap": f("vwap"), "n": f("n_trades"),
            "ohlc": np.isfinite(o) & np.isfinite(h) & np.isfinite(lo) & np.isfinite(c)}


def _prep5(of5):
    f = lambda c: of5[c].to_numpy(dtype=float) if c in of5.columns else np.full(len(of5), np.nan)   # noqa: E731
    return {"mm": _clock(of5["bucket"]), "bucket": of5["bucket"], "h": f("h"), "l": f("l"), "c": f("c"),
            "o": f("o"), "delta": f("bar_delta"), "ar": f("absorption_ratio")}


def _trading_days(start, end):
    calendar_nyse.check_coverage(start)
    calendar_nyse.check_coverage(end)
    cal = calendar_nyse.load_calendar()
    out, d = [], start
    while d <= end:
        if d.weekday() < 5 and cal.get(d) != calendar_nyse.HOLIDAY:
            out.append(d)
        d += timedelta(days=1)
    return out


# ----------------------------------------------------------------------------------------------------------
# 1. opening_range
# ----------------------------------------------------------------------------------------------------------
def _opening_range(p):
    mm = p["mm"]
    sel = (mm >= _OR_FIRST) & (mm <= _OR_LAST)
    if int(sel.sum()) != _OR_LAST - _OR_FIRST + 1 or len(np.unique(mm[sel])) != _OR_LAST - _OR_FIRST + 1:
        return None
    if not p["ohlc"][sel].all():
        return None
    return float(p["h"][sel].max()), float(p["l"][sel].min())


def opening_range(of1):
    """(or_high, or_low) from the 15 one-minute rows 09:30 .. 09:44 (D-Q9), or None unless all 15 rows exist and have
    OHLC (D-Q64, reason "opening range incomplete")."""
    return _opening_range(_prep1(of1))


# ----------------------------------------------------------------------------------------------------------
# 2. first_signal
# ----------------------------------------------------------------------------------------------------------
def _first_signal(p5, or_high, or_low):
    mm, h, lo, c = p5["mm"], p5["h"], p5["l"], p5["c"]
    delta, ar = p5["delta"], p5["ar"]
    up_seen = dn_seen = False
    for i in np.flatnonzero((mm >= _SIG_FIRST) & (mm <= _SIG_LAST)):
        if not (math.isfinite(h[i]) and math.isfinite(lo[i]) and math.isfinite(c[i])):
            continue                                              # D-Q64: a bucket without OHLC cannot break out
        up, dn = h[i] > or_high, lo[i] < or_low
        if up and dn:
            return None, REASON_BOTH                              # S1-R1: ends the day (no signal so far)
        if up and not up_seen:
            up_seen = True
            d, a = delta[i], ar[i]
            absorption = d > 0 and a >= AR_THRESHOLD              # NaN compares False
            divergence = d <= 0
            if c[i] <= or_high and (absorption or divergence):
                extreme = float(h[i])
                return {"side": "short", "bucket": pd.Timestamp(p5["bucket"].iloc[i]), "extreme": extreme,
                        "stop": round(extreme + TICK, 8)}, ""
        elif dn and not dn_seen:
            dn_seen = True
            d, a = delta[i], ar[i]
            absorption = d < 0 and a >= AR_THRESHOLD
            divergence = d >= 0
            if c[i] >= or_low and (absorption or divergence):
                extreme = float(lo[i])
                return {"side": "long", "bucket": pd.Timestamp(p5["bucket"].iloc[i]), "extreme": extreme,
                        "stop": round(extreme - TICK, 8)}, ""
    return None, (REASON_NO_FAILURE if (up_seen or dn_seen) else REASON_NO_BREAKOUT)


def first_signal(of1, of5, or_high, or_low):
    """(signal, reason). signal = {side, bucket, extreme, stop} for the first breakout bucket in time (09:45-11:25) that
    passes its failure test (D-Q10); "short" for an upside sweep, "long" for a downside sweep; stop = extreme +/- 1 tick.
    Otherwise (None, "no breakout" | "breakout without failure" | "both sides"). `of1` is not needed (the signal uses the
    5-minute buckets only) and is accepted for the contract's signature."""
    return _first_signal(_prep5(of5), or_high, or_low)


# ----------------------------------------------------------------------------------------------------------
# 3. simulate_trade
# ----------------------------------------------------------------------------------------------------------
def _simulate(p, sig, ticks):
    slip = ticks * TICK
    short = sig["side"] == "short"
    stop = float(sig["stop"])
    end_min = int(_clock(sig["bucket"])) + _BUCKET_MIN
    mm = p["mm"]
    cand = np.flatnonzero(p["ohlc"] & (mm >= end_min) & (mm <= min(end_min + _BUCKET_MIN, _ENTRY_LAST)))
    if cand.size == 0:
        return None, REASON_NO_ENTRY
    i = int(cand[0])
    o_i = p["o"][i]
    vprev = p["vwap"][i - 1] if i > 0 else np.nan
    if short:
        if o_i >= stop:
            return None, REASON_BEYOND_STOP
        if o_i <= vprev:
            return None, REASON_PAST_VWAP
        entry_fill = o_i - slip
    else:
        if o_i <= stop:
            return None, REASON_BEYOND_STOP
        if o_i >= vprev:
            return None, REASON_PAST_VWAP
        entry_fill = o_i + slip

    n = len(mm)
    h, lo, o, vw = p["h"][i:], p["l"][i:], p["o"][i:], p["vwap"]
    tgt = np.zeros(n - i, dtype=bool)
    with np.errstate(invalid="ignore"):
        if short:
            stop_hit = h >= stop
            if n - i > 1:
                tgt[1:] = lo[1:] < vw[i:n - 1] - TICK - EPS
        else:
            stop_hit = lo <= stop
            if n - i > 1:
                tgt[1:] = h[1:] > vw[i:n - 1] + TICK + EPS
    hit = np.flatnonzero(stop_hit | tgt)
    if hit.size:
        k = int(hit[0])
        j = i + k
        if stop_hit[k]:                                            # D-Q12: the stop wins a shared bar
            reason = "stop"
            fill = (max(stop, o[k]) + slip) if short else (min(stop, o[k]) - slip)
        else:
            reason = "target"
            fill = (vw[j - 1] + slip) if short else (vw[j - 1] - slip)
    else:
        j = int(np.flatnonzero(p["ohlc"])[-1])                     # S1-R8: last row with OHLC
        reason = "close"
        fill = (p["c"][j] + slip) if short else (p["c"][j] - slip)
    return {"entry_time": pd.Timestamp(p["minute"].iloc[i]), "entry_fill": float(entry_fill),
            "exit_time": pd.Timestamp(p["minute"].iloc[j]), "exit_fill": float(fill), "exit_reason": reason,
            "risk_per_share": abs(float(entry_fill) - stop)}, ""


def simulate_trade(of1, signal, slippage_ticks=1):
    """(trade, reason): trade = {entry_time, entry_fill, exit_time, exit_fill, exit_reason, risk_per_share} or
    (None, "no entry bar" | "entry beyond stop" | "entry at or past vwap"). See the module docstring for the rules."""
    return _simulate(_prep1(of1), signal, slippage_ticks)


# ----------------------------------------------------------------------------------------------------------
# 4. run
# ----------------------------------------------------------------------------------------------------------
def _candidate(sd, ticks):
    """(candidate dict | None, skip reason) for one symbol-day, before sizing."""
    p = _prep1(sd["of1"])
    win = (p["mm"] >= _OR_FIRST) & (p["mm"] <= _WINDOW_LAST)
    n = p["n"][win]
    if not (np.nansum(n) > 0):
        return None, REASON_NO_TRADES                               # S1-R7 (before the opening-range test)
    rng = _opening_range(p)
    if rng is None:
        return None, REASON_OR_INCOMPLETE
    sig, reason = _first_signal(_prep5(sd["of5"]), rng[0], rng[1])
    if sig is None:
        return None, reason
    trade, reason = _simulate(p, sig, ticks)
    if trade is None:
        return None, reason
    return {"sd": sd, "signal": sig, "trade": trade}, ""


def run(symbol_days, start, end, capital=CAPITAL, slippage_ticks=1, version="b", exclude=None):
    """Simulate S1 over the NYSE trading days in [start, end]. Returns (daily, trades, skipped) (see the contract).

    Per day: candidates from opening_range -> first_signal -> simulate_trade; `exclude(symbol_day, signal, entry_time)`
    -> True removes a candidate ("excluded"); the rest are sized in (entry_time, rank) order: shares = floor(0.01 x
    E_open / risk per share), cut so that shares x entry fill <= 4 x E_open and so that the entry notionals of the
    positions still open (exit_time >= this entry_time, S1-R9) plus this one <= 4 x E_open; < 1 share -> "zero shares".
    """
    start, end = to_date(start), to_date(end)
    by_day = {}
    for sd in symbol_days:
        d = to_date(sd["date"])
        if start <= d <= end:
            by_day.setdefault(d, []).append(sd)
    daily, trades, skipped = [], [], []
    e_open = float(capital)
    for d in _trading_days(start, end):
        cands = []
        for sd in by_day.get(d, ()):
            cand, reason = _candidate(sd, slippage_ticks)
            if cand is None:
                skipped.append((d, sd["symbol"], reason))
                continue
            if exclude is not None and exclude(sd, cand["signal"], cand["trade"]["entry_time"]):
                skipped.append((d, sd["symbol"], REASON_EXCLUDED))
                continue
            cands.append(cand)
        cands.sort(key=lambda c: (c["trade"]["entry_time"], c["sd"]["rank"], str(c["sd"]["symbol"])))
        taken, day_pnl = [], 0.0                                    # taken: (exit_time, notional)
        for c in cands:
            sd, sig, tr = c["sd"], c["signal"], c["trade"]
            entry, exit_ = tr["entry_fill"], tr["exit_fill"]
            shares = int(math.floor(RISK_FRACTION * e_open / tr["risk_per_share"]))
            shares = min(shares, int(math.floor(NOTIONAL_CAP * e_open / entry)))
            open_notional = sum(nt for xt, nt in taken if xt >= tr["entry_time"])
            room = NOTIONAL_CAP * e_open - open_notional
            shares = min(shares, int(math.floor(room / entry)) if room > 0 else 0)
            if shares < 1:
                skipped.append((d, sd["symbol"], REASON_ZERO_SHARES))
                continue
            short = sig["side"] == "short"
            per_share = (entry - exit_) if short else (exit_ - entry)
            gross = shares * per_share
            cost = trade_costs(sig["side"], shares, entry, exit_, d, version)
            net = gross - (cost["commission"] + cost["sec_fee"] + cost["taf_fee"])
            trades.append((d, sd["symbol"], sd["rank"], sig["side"], sig["bucket"], tr["entry_time"], entry,
                           sig["stop"], tr["exit_time"], exit_, tr["exit_reason"], shares, gross, cost["commission"],
                           cost["sec_fee"], cost["taf_fee"], net, per_share / tr["risk_per_share"]))
            taken.append((tr["exit_time"], shares * entry))
            day_pnl += net
        e_close = e_open + day_pnl
        daily.append((d, e_open, day_pnl, e_close))
        e_open = e_close
    return (pd.DataFrame.from_records(daily, columns=DAILY_COLS),
            pd.DataFrame.from_records(trades, columns=TRADE_COLS),
            pd.DataFrame.from_records(skipped, columns=SKIPPED_COLS))


# ----------------------------------------------------------------------------------------------------------
# 5. ssr_active, benchmark
# ----------------------------------------------------------------------------------------------------------
def ssr_active(daily_bars, symbol, date, of1, entry_time):
    """D-Q22: True if day t-1's low <= 0.9 x day t-2's close, or any 1-minute low on day t before `entry_time`
    <= 0.9 x day t-1's close. `daily_bars`: raw daily bars (symbol, date, o h l c v); t-1 / t-2 are the two latest
    bars of `symbol` before `date`. Missing history -> the conditions that need it are False."""
    day = to_date(date)
    d = daily_bars[daily_bars["symbol"] == symbol]
    dd = pd.to_datetime(d["date"]).dt.date
    d = d[(dd < day).to_numpy()]
    d = d.assign(_d=pd.to_datetime(d["date"])).sort_values("_d")
    if len(d) < 1:
        return False
    c1 = float(d["c"].iloc[-1])
    if len(d) >= 2 and float(d["l"].iloc[-1]) <= 0.9 * float(d["c"].iloc[-2]):
        return True
    mins = _clock(of1["minute"])
    lows = of1["l"].to_numpy(dtype=float)
    before = mins < int(_clock(entry_time))                           # minutes of day, same session
    with np.errstate(invalid="ignore"):
        return bool(np.any(before & (lows <= 0.9 * c1)))


def benchmark_buy_hold_spy(closes, start, end, capital=CAPITAL):
    """Buy-and-hold SPY (D-Q69): DataFrame(date, E_close) over the trading days of [start, end] present in `closes`
    (columns: date and one of c_adj / c / close = the adjusted 15:59 close). E_close = capital x close / first close
    (the first day is the base), no costs, 1x; a NaN close carries the previous equity forward."""
    start, end = to_date(start), to_date(end)
    col = next(c for c in ("c_adj", "c", "close") if c in closes.columns)
    dates = [pd.Timestamp(x).date() for x in closes["date"]]
    px = closes[col].to_numpy(dtype=float)
    out_d, out_e, base, last = [], [], None, float(capital)
    for d, v in sorted(zip(dates, px), key=lambda t: t[0]):
        if not (start <= d <= end):
            continue
        if math.isfinite(v):
            if base is None:
                base = v
            last = capital * v / base
        out_d.append(d)
        out_e.append(last)
    return pd.DataFrame({"date": out_d, "E_close": out_e}, columns=["date", "E_close"])
