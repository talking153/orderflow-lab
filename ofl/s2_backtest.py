"""S2 backtest (Phase 3, card P3.3): last-30-minutes momentum on SPY + QQQ, Baltussen et al. (2021).

Purpose
  Pure functions that turn cached 1-minute SIP bars (`symbol, t_ns, o, h, l, c, v, n, vw`; two frames per symbol set,
  `adjustment=raw` and `adjustment=all`; extended-hours bars may be present) into a per-session table, the S2-base /
  S2-ATR signal, a $25,000 SPY+QQQ portfolio simulation with costs, the benchmarks and the SSR information count.
  No file I/O, no network, no global mutable state; pandas / numpy / stdlib plus ofl.costs and ofl.calendar_nyse only
  (ofl.metrics consumes the `daily` / `trades` frames unchanged, D-Q56). Research only: no order code (D-Q23).

Timing convention (all clock times are America/New_York wall time; a 1-minute bar is labelled by its START)
  previous close   = close of day t-1's LAST regular-session bar (15:59; 12:59 if t-1 was an early close)   D-Q16, D-Q18
  signal price     = close of day t's 15:29 bar                                                           D-Q18
  entry            = OPEN of day t's 15:30 bar  + side x slippage_ticks x $0.01                           D-Q18, D-Q21
  exit             = CLOSE of day t's 15:59 bar - side x slippage_ticks x $0.01 (no 16:00 auction price)  D-Q18, D-Q21
  Regular session  = bars starting 09:30 .. 15:59 (09:30 .. 12:59 on an early close, D-Q19/D-Q53). Everything outside
  (04:00-09:29, 16:00 and later, and on an early close everything from 13:00) is ignored by every column.
  Causality: day t's signal uses day t's 15:29 close and day t-1's close; day t's size uses the 15:29 close and the
  previous day's closing equity; the ATR uses sessions BEFORE t only (shifted window). Day t's 15:30 open and 15:59
  close are used only as fills. Nothing after the 15:29 bar of day t, and no later session, reaches day t's signal or size.

Function -> decision row / Foreman ruling
  session_table  D-Q16 (previous close), D-Q18 (the three prices), D-Q19 (early-close and day-after flags, early-close
                 prices NaN), D-Q52 (raw series for fills, adjusted series for r_ROD on ex-dividend days and for the ATR, see D-Q60), D-Q53 (adjusted regular-session
                 H, L, C), D-Q54 (`missing`); R1 (sessions before `start` feed the first row), R2 (`missing` not evaluated
                 on early-close days and the day after), R3 (absent in EITHER series counts, listed once), R6 (raw
                 `min_l_before_1530`, `prev_close_raw`), R7 (strings "prev_1559", "t_1529", "t_1530", "t_1559"), R8
                 (no previous close only when no earlier bar of the symbol exists in the data).
  atr14_pct      D-Q17 (SMA over the 14 sessions BEFORE t of TR / previous close), D-Q53 (TR on the adjusted daily OHLC,
                 early-close sessions included, NaN until 14 earlier TRs exist).
  signal         D-Q17 (S2-base = sign of r_ROD; S2-ATR = |r_ROD| >= 0.5 x ATR14%), D-Q19, D-Q52 as amended by D-Q60 +
                 ERRATUM (r_ROD from the RAW pair on ordinary days, from the ADJUSTED pair on ex-dividend days; boolean
                 column `ex_dividend`, R11), D-Q54, D-Q59 (r_ROD exactly 0, judged on that r_ROD -> side 0, "zero
                 move"); R2, R7, R8, R9 (reason precedence), R11.
  run            D-Q20 (one portfolio, 50 % of start-of-day equity per instrument, no leverage), D-Q21/D-Q30 (1 tick per
                 side, costs.trade_costs version "b"), D-Q55 (shares = floor(0.5 x E_open / raw 15:29 close)), D-Q56
                 (daily frame over every day of the range, one trade per instrument-day, separate runs start at
                 `capital`); R1, R4 ("zero shares"), R6 (shapes), R7.
  benchmarks     D-Q27/D-Q57: buy-and-hold SPY from the adjusted closes (first day's c_adj = base, no costs, 1x) and
                 Always Long (= `run` with every S2-base-eligible instrument-day forced long, R5/R10; zero-move days included).
  ssr_short_days D-Q58 (information only: short trades with a raw regular-session low <= 0.9 x previous raw close at any
                 bar before 15:30); R6.

ASSUMPTIONS (also in the P3.3 report)
  * D-Q60: a row with finite adjusted but NaN raw price inputs (only possible in a hand-made table, `missing` empty)
    has r_rod NaN and is skipped with "missing bar"; the `ex_dividend` flag is False wherever an input is NaN.
  * A needed bar is "present" if a row with that start time exists in the frame (no check of its values).
  * `c_adj` is the close of the 15:59 (12:59) bar; if that bar is absent it is NaN, so the next day's previous close and
    TR are NaN as well, and an ATR window containing a NaN TR is NaN ("atr not available"). No substitute close is used.
  * Always Long uses S2-base's eligibility rules only (R5/R10): D-Q19, D-Q54, "zero shares"; a "zero move" day (D-Q59,
    a sign rule) IS traded, long.
  * A day with side != 0 whose raw c1529 / o1530 / c1559 is NaN although `missing` is empty (an inconsistent table) is
    skipped with "missing bar" rather than traded.
  * Buy-and-hold carries the previous equity forward on a day whose c_adj is NaN, and starts from the first finite c_adj.
  * `tables` passed to run/benchmarks hold consecutive trading days (as session_table produces them); the ATR window is
    the 14 previous ROWS.
"""
import math
from datetime import date, timedelta

import numpy as np
import pandas as pd

from . import calendar_nyse
from .config import ET, to_date
from .costs import trade_costs

TICK = 0.01
CAPITAL = 25000.0
ATR_WINDOW = 14
ATR_K = 0.5
EX_DIVIDEND_STEP = 0.0005
HYPOTHESES = ("base", "atr")

REASON_EARLY = "early close"
REASON_AFTER = "after early close"
REASON_MISSING = "missing bar"
REASON_NO_PREV = "no previous close"
REASON_ATR_BELOW = "below atr threshold"
REASON_ATR_NAN = "atr not available"
REASON_ZERO_MOVE = "zero move"
REASON_ZERO_SHARES = "zero shares"
MISS_PREV, MISS_1529, MISS_1530, MISS_1559 = "prev_1559", "t_1529", "t_1530", "t_1559"

TABLE_COLS = ["date", "early_close", "after_early_close", "c1529", "o1530", "c1559", "prev_close_adj", "c1529_adj",
              "h_adj", "l_adj", "c_adj", "missing", "min_l_before_1530", "prev_close_raw"]
DAILY_COLS = ["date", "E_open", "day_pnl", "E_close"]
TRADE_COLS = ["date", "symbol", "side", "shares", "entry_fill", "exit_fill", "gross_pnl", "commission", "sec_fee",
              "taf_fee", "net_pnl", "exposure"]
SKIPPED_COLS = ["date", "symbol", "reason"]
SSR_COLS = ["date", "symbol", "min_price_before_1530", "prev_close_raw"]

_DAY_NS = 86_400 * 10 ** 9
_MIN_NS = 60 * 10 ** 9
_EPOCH_ORD = date(1970, 1, 1).toordinal()
_OPEN_MIN = 9 * 60 + 30            # 09:30
_LAST_REGULAR_MIN = 15 * 60 + 59   # 15:59
_LAST_EARLY_MIN = 12 * 60 + 59     # 12:59
_MIN_1529 = 15 * 60 + 29
_MIN_1530 = 15 * 60 + 30


# ----------------------------------------------------------------------------------------------------------
# calendar helpers
# ----------------------------------------------------------------------------------------------------------
def _sessions(start, end, cal):
    """NYSE trading days in [start, end] (weekday and not a calendar holiday); raises outside the coverage."""
    calendar_nyse.check_coverage(start)
    calendar_nyse.check_coverage(end)
    out, d = [], start
    while d <= end:
        if d.weekday() < 5 and cal.get(d) != calendar_nyse.HOLIDAY:
            out.append(d)
        d += timedelta(days=1)
    return out


def _prev_session(d, cal):
    """The trading day before d, or None if it would fall before the calendar coverage."""
    p = d - timedelta(days=1)
    while p >= calendar_nyse.COVERAGE_START:
        if p.weekday() < 5 and cal.get(p) != calendar_nyse.HOLIDAY:
            return p
        p -= timedelta(days=1)
    return None


def _dates(table):
    """The table's date column as a list of datetime.date."""
    return [pd.Timestamp(x).date() for x in table["date"]]


def _epoch_day(d):
    return d.toordinal() - _EPOCH_ORD


# ----------------------------------------------------------------------------------------------------------
# 1. session_table
# ----------------------------------------------------------------------------------------------------------
def _wall_ns(t_ns):
    """UTC epoch ns -> America/New_York wall-clock ns since 1970-01-01 (DST handled by the tz database)."""
    idx = pd.DatetimeIndex(t_ns, tz="UTC").tz_convert(ET).tz_localize(None)
    return idx.values.astype("datetime64[ns]").astype(np.int64)


def _extract(df, symbol, ext_days, last_min, want_min_l):
    """Per extended-day aggregates of the REGULAR-session bars of one symbol in one frame.

    ext_days: sorted int64 epoch days (ET) of the sessions needed; last_min: last regular minute of each (779 / 959).
    Returns arrays aligned to ext_days (NaN / False where a bar is absent) and `first_day`, the ET epoch day of the
    symbol's earliest bar in the whole frame (None if it has none).
    """
    n = len(ext_days)
    res = {k: np.full(n, np.nan) for k in ("h", "l", "c_last", "c1529", "o1530", "min_l")}
    for k in ("has1529", "has1530", "has_last"):
        res[k] = np.zeros(n, dtype=bool)
    res["first_day"] = None
    if n == 0 or len(df) == 0:
        return res
    sym = df["symbol"].to_numpy() == symbol
    t_all = df["t_ns"].to_numpy(dtype=np.int64)[sym]
    if t_all.size == 0:
        return res
    res["first_day"] = int(_wall_ns(np.array([t_all.min()], dtype=np.int64))[0] // _DAY_NS)
    lo = (int(ext_days[0]) - 2) * _DAY_NS
    hi = (int(ext_days[-1]) + 3) * _DAY_NS
    keep = (t_all >= lo) & (t_all <= hi)
    if not keep.any():
        return res
    rows = np.flatnonzero(sym)[keep]
    wall = _wall_ns(t_all[keep])
    day = wall // _DAY_NS
    minute = (wall - day * _DAY_NS) // _MIN_NS
    pos = np.minimum(np.searchsorted(ext_days, day), n - 1)
    reg = (ext_days[pos] == day) & (minute >= _OPEN_MIN) & (minute <= last_min[pos])
    if not reg.any():
        return res
    rows, pos, minute = rows[reg], pos[reg], minute[reg]
    o = df["o"].to_numpy(dtype=float)[rows]
    h = df["h"].to_numpy(dtype=float)[rows]
    lo_ = df["l"].to_numpy(dtype=float)[rows]
    c = df["c"].to_numpy(dtype=float)[rows]

    g = pd.DataFrame({"p": pos, "h": h, "l": lo_}).groupby("p")
    gh, gl = g["h"].max(), g["l"].min()
    res["h"][gh.index.to_numpy()] = gh.to_numpy()
    res["l"][gl.index.to_numpy()] = gl.to_numpy()

    s = minute == _MIN_1529
    res["c1529"][pos[s]] = c[s]
    res["has1529"][pos[s]] = True
    s = minute == _MIN_1530
    res["o1530"][pos[s]] = o[s]
    res["has1530"][pos[s]] = True
    s = minute == last_min[pos]
    res["c_last"][pos[s]] = c[s]
    res["has_last"][pos[s]] = True
    if want_min_l:
        s = minute <= _MIN_1529
        if s.any():
            gm = pd.DataFrame({"p": pos[s], "l": lo_[s]}).groupby("p")["l"].min()
            res["min_l"][gm.index.to_numpy()] = gm.to_numpy()
    return res


def session_table(bars_raw, bars_all, symbol, start, end):
    """One row per NYSE trading day in [start, end] for `symbol` (see the module docstring and the P3 contract).

    Columns: date, early_close, after_early_close, c1529, o1530, c1559 (raw; NaN on early-close days), prev_close_adj,
    c1529_adj, h_adj, l_adj, c_adj (adjusted), missing (list of D-Q54 bars absent in either series), and the R6
    columns min_l_before_1530 (raw regular-session low 09:30-15:29) and prev_close_raw.
    """
    start, end = to_date(start), to_date(end)
    cal = calendar_nyse.load_calendar()
    days = _sessions(start, end, cal)
    if not days:
        return pd.DataFrame({c: [] for c in TABLE_COLS}, columns=TABLE_COLS)
    prev0 = _prev_session(days[0], cal)
    ext = ([prev0] if prev0 is not None else []) + days
    off = 1 if prev0 is not None else 0
    early = np.array([cal.get(d) == calendar_nyse.EARLY for d in ext], dtype=bool)
    last_min = np.where(early, _LAST_EARLY_MIN, _LAST_REGULAR_MIN).astype(np.int64)
    ext_days = np.array([_epoch_day(d) for d in ext], dtype=np.int64)
    raw = _extract(bars_raw, symbol, ext_days, last_min, True)
    adj = _extract(bars_all, symbol, ext_days, last_min, False)
    firsts = [x for x in (raw["first_day"], adj["first_day"]) if x is not None]
    first_day = min(firsts) if firsts else None

    recs = []
    for i, d in enumerate(days):
        j = i + off
        prev_j = j - 1 if j >= 1 else None
        is_early = bool(early[j])
        after = prev_j is not None and bool(early[prev_j])
        has_earlier = first_day is not None and first_day < ext_days[j]
        if prev_j is not None and has_earlier:
            pc_adj, pc_raw = adj["c_last"][prev_j], raw["c_last"][prev_j]
            prev_present = bool(raw["has_last"][prev_j] and adj["has_last"][prev_j])
        else:
            pc_adj = pc_raw = np.nan
            prev_present = True                      # R8: no earlier session in the data: not "missing"
        has1529 = bool(raw["has1529"][j] and adj["has1529"][j])
        has1530 = bool(raw["has1530"][j] and adj["has1530"][j])
        has_last = bool(raw["has_last"][j] and adj["has_last"][j])
        if is_early or after:
            miss = []                                # R2: D-Q19 takes precedence, `missing` not evaluated
        else:
            miss = [m for m, ok in ((MISS_PREV, prev_present), (MISS_1529, has1529), (MISS_1530, has1530),
                                    (MISS_1559, has_last)) if not ok]
        if is_early:                                 # D-Q18/D-Q19: not traded, NaN trade prices
            c1529 = o1530 = c1559 = c1529_adj = min_l = np.nan
        else:
            c1529, o1530, c1559 = raw["c1529"][j], raw["o1530"][j], raw["c_last"][j]
            c1529_adj, min_l = adj["c1529"][j], raw["min_l"][j]
        recs.append((d, is_early, after, c1529, o1530, c1559, pc_adj, c1529_adj, adj["h"][j], adj["l"][j],
                     adj["c_last"][j], miss, min_l, pc_raw))
    return pd.DataFrame.from_records(recs, columns=TABLE_COLS)


# ----------------------------------------------------------------------------------------------------------
# 2. atr14_pct
# ----------------------------------------------------------------------------------------------------------
def atr14_pct(table):
    """ATR14% aligned to `table`: mean over the 14 PREVIOUS rows of TR / previous close (D-Q17, D-Q53).

    TR = max(H - L, |H - C-1|, |L - C-1|) on the adjusted daily OHLC with C-1 = the row's prev_close_adj. NaN until 14
    earlier rows with a TR exist, and NaN whenever any TR in the window is NaN.
    """
    h = table["h_adj"].to_numpy(dtype=float)
    lo = table["l_adj"].to_numpy(dtype=float)
    pc = table["prev_close_adj"].to_numpy(dtype=float)
    with np.errstate(invalid="ignore", divide="ignore"):
        tr = np.maximum(np.maximum(h - lo, np.abs(h - pc)), np.abs(lo - pc))     # NaN propagates
        trp = tr / pc
    trp[~np.isfinite(trp)] = np.nan
    n = len(trp)
    out = np.full(n, np.nan)
    if n > ATR_WINDOW:
        win = np.lib.stride_tricks.sliding_window_view(trp, ATR_WINDOW)          # window k = rows k .. k+13
        out[ATR_WINDOW:] = win.mean(axis=1)[:n - ATR_WINDOW]                     # row i <- rows i-14 .. i-1
    return pd.Series(out, index=table.index, name="atr14_pct")


# ----------------------------------------------------------------------------------------------------------
# 3. signal
# ----------------------------------------------------------------------------------------------------------
def _missing_list(m):
    if m is None or (isinstance(m, float) and math.isnan(m)):
        return []
    return list(m)


def signal(table, hypothesis):
    """r_rod, side (+1 / -1 / 0) and reason per row of `table`; hypothesis in {"base", "atr"} (D-Q17).

    D-Q60 ERRATUM: f_t = c1529_adj / c1529, f_t-1 = prev_close_adj / prev_close_raw; `ex_dividend` (bool, R11) is
    |f_t / f_t-1 - 1| > 0.0005 (strict; False when any input is NaN). r_rod = c1529_adj / prev_close_adj - 1 on
    ex-dividend days (D-Q52), c1529 / prev_close_raw - 1 on every other day (cent rounding of the adjusted series
    cannot flip a sign or create a zero). The ATR is unchanged (adjusted series). side 0 with a reason, in this order of precedence: early close,
    after early close (D-Q19, R2); a non-empty `missing` (D-Q54); no previous close (R8); no r_rod; r_rod exactly 0
    (D-Q59, R9); for "atr" additionally ATR14% unavailable or |r_rod| < 0.5 x ATR14% (D-Q17). Traded rows have reason "".
    """
    if hypothesis not in HYPOTHESES:
        raise ValueError("hypothesis must be one of %r, got %r" % (HYPOTHESES, hypothesis))
    prev = table["prev_close_adj"].to_numpy(dtype=float)
    c = table["c1529_adj"].to_numpy(dtype=float)
    prev_raw = table["prev_close_raw"].to_numpy(dtype=float)
    c_raw = table["c1529"].to_numpy(dtype=float)
    with np.errstate(invalid="ignore", divide="ignore"):
        step = (c / c_raw) / (prev / prev_raw) - 1.0            # f_t / f_t-1 - 1, f = adjusted / raw (D-Q60 ERRATUM)
        ex_div = np.abs(step) > EX_DIVIDEND_STEP                  # NaN compares False: not an ex-dividend day
        r = np.where(ex_div, c / prev, c_raw / prev_raw) - 1.0    # ex-dividend: adjusted pair, else raw pair
    r[~np.isfinite(r)] = np.nan
    atr = atr14_pct(table).to_numpy(dtype=float) if hypothesis == "atr" else None
    early = [bool(x) for x in table["early_close"]]
    after = [bool(x) for x in table["after_early_close"]]
    miss = [_missing_list(m) for m in table["missing"]]
    n = len(table)
    side = np.zeros(n, dtype=np.int64)
    reason = [""] * n
    for i in range(n):
        if early[i]:
            reason[i] = REASON_EARLY
        elif after[i]:
            reason[i] = REASON_AFTER
        elif miss[i]:
            reason[i] = REASON_MISSING
        elif math.isnan(prev[i]):
            reason[i] = REASON_NO_PREV
        elif math.isnan(r[i]):
            reason[i] = REASON_MISSING
        elif r[i] == 0.0:
            reason[i] = REASON_ZERO_MOVE
        elif atr is not None and math.isnan(atr[i]):
            reason[i] = REASON_ATR_NAN
        elif atr is not None and abs(r[i]) < ATR_K * atr[i]:
            reason[i] = REASON_ATR_BELOW
        else:
            side[i] = 1 if r[i] > 0 else -1
    return pd.DataFrame({"r_rod": r, "side": side, "reason": reason, "ex_dividend": ex_div.astype(bool)},
                        index=table.index)


# ----------------------------------------------------------------------------------------------------------
# 4. run
# ----------------------------------------------------------------------------------------------------------
def _simulate(tables, sigs, start, end, capital, slippage_ticks, version):
    """Portfolio loop shared by run() and the Always Long benchmark. sigs: {symbol: signal frame aligned to its table}."""
    start, end = to_date(start), to_date(end)
    syms = list(tables)
    per = {}
    all_days = set()
    for s in syms:
        t, sg = tables[s], sigs[s]
        idx = {d: i for i, d in enumerate(_dates(t)) if start <= d <= end}
        per[s] = (idx, t["c1529"].to_numpy(dtype=float), t["o1530"].to_numpy(dtype=float),
                  t["c1559"].to_numpy(dtype=float), sg["side"].to_numpy(dtype=np.int64), list(sg["reason"]))
        all_days.update(idx)
    slip = slippage_ticks * TICK
    daily, trades, skipped = [], [], []
    e_open = float(capital)
    for d in sorted(all_days):
        day_pnl = 0.0
        for s in syms:
            idx, c1529, o1530, c1559, side, reason = per[s]
            i = idx.get(d)
            if i is None:
                skipped.append((d, s, REASON_MISSING))
                continue
            sd = int(side[i])
            if sd == 0:
                skipped.append((d, s, reason[i]))
                continue
            sig_px, o30, c59 = c1529[i], o1530[i], c1559[i]
            if not (math.isfinite(sig_px) and math.isfinite(o30) and math.isfinite(c59)) or sig_px <= 0:
                skipped.append((d, s, REASON_MISSING))
                continue
            shares = int(math.floor(0.5 * e_open / sig_px))                      # D-Q55
            if shares < 1:
                skipped.append((d, s, REASON_ZERO_SHARES))                       # R4
                continue
            entry = o30 + sd * slip
            exit_ = c59 - sd * slip
            gross = sd * shares * (exit_ - entry)
            side_name = "long" if sd > 0 else "short"
            cost = trade_costs(side_name, shares, entry, exit_, d, version)
            net = gross - (cost["commission"] + cost["sec_fee"] + cost["taf_fee"])
            trades.append((d, s, side_name, shares, entry, exit_, gross, cost["commission"], cost["sec_fee"],
                           cost["taf_fee"], net, shares * entry / e_open))
            day_pnl += net
        e_close = e_open + day_pnl
        daily.append((d, e_open, day_pnl, e_close))
        e_open = e_close
    return (pd.DataFrame.from_records(daily, columns=DAILY_COLS),
            pd.DataFrame.from_records(trades, columns=TRADE_COLS),
            pd.DataFrame.from_records(skipped, columns=SKIPPED_COLS))


def run(tables, hypothesis, start, end, capital=CAPITAL, slippage_ticks=1, version="b"):
    """Simulate S2 on {"SPY": table, "QQQ": table} over the trading days in [start, end].

    Sessions before `start` in the tables supply the first day's previous close and ATR history (R1). Returns
    (daily, trades, skipped) in the contract's shapes; `daily` feeds ofl.metrics unchanged.
    """
    sigs = {s: signal(t, hypothesis) for s, t in tables.items()}
    return _simulate(tables, sigs, start, end, capital, slippage_ticks, version)


# ----------------------------------------------------------------------------------------------------------
# 5. benchmarks
# ----------------------------------------------------------------------------------------------------------
def benchmarks(tables, start, end, capital=CAPITAL, slippage_ticks=1, version="b"):
    """{"buy_hold_spy": DataFrame(date, E_close), "always_long": (daily, trades, skipped)} (D-Q57, R5, R6).

    Buy-and-hold: capital x c_adj / (first day's c_adj) from the adjusted SPY closes of [start, end], no costs, 1x.
    Always Long: `run` with the S2-base ELIGIBILITY rules only and the sign forced long (same fills and costs as S2),
    R10: D-Q19 (early close, day after), D-Q54 (missing bars incl. no previous close / missing previous 15:59) and
    "zero shares" skip a day; D-Q59's "zero move" is a sign rule, not an eligibility rule, so zero-move days ARE traded.
    """
    start_d, end_d = to_date(start), to_date(end)
    t = tables["SPY"]
    ds = _dates(t)
    c = t["c_adj"].to_numpy(dtype=float)
    sel = [i for i, d in enumerate(ds) if start_d <= d <= end_d]
    out_d, out_e = [], []
    base, last = None, float(capital)
    for i in sel:
        if base is None and math.isfinite(c[i]):
            base = c[i]
        if base is not None and math.isfinite(c[i]):
            last = capital * c[i] / base
        out_d.append(ds[i])
        out_e.append(last)
    bh = pd.DataFrame({"date": out_d, "E_close": out_e}, columns=["date", "E_close"])
    sigs = {}
    for s, tab in tables.items():
        sg = signal(tab, "base")
        traded = (sg["side"].to_numpy() != 0) | (sg["reason"].to_numpy() == REASON_ZERO_MOVE)     # R10
        sg["side"] = np.where(traded, 1, 0).astype(np.int64)
        sigs[s] = sg
    return {"buy_hold_spy": bh, "always_long": _simulate(tables, sigs, start_d, end_d, capital, slippage_ticks, version)}


# ----------------------------------------------------------------------------------------------------------
# 6. ssr_short_days
# ----------------------------------------------------------------------------------------------------------
def ssr_short_days(tables, trades):
    """Short trades on days when the raw price was <= 0.9 x the previous raw close at any regular bar before 15:30
    (D-Q58, information only). DataFrame(date, symbol, min_price_before_1530, prev_close_raw), one row per such trade."""
    lookup = {}
    for s, t in tables.items():
        lookup[s] = {d: i for i, d in enumerate(_dates(t))}, t["min_l_before_1530"].to_numpy(dtype=float), \
            t["prev_close_raw"].to_numpy(dtype=float)
    rows = []
    for d, s, side in zip(trades["date"], trades["symbol"], trades["side"]):
        if side != "short" or s not in lookup:
            continue
        idx, min_l, prev = lookup[s]
        i = idx.get(pd.Timestamp(d).date())
        if i is None or not (math.isfinite(min_l[i]) and math.isfinite(prev[i])):
            continue
        if min_l[i] <= 0.9 * prev[i]:
            rows.append((d, s, float(min_l[i]), float(prev[i])))
    return pd.DataFrame.from_records(rows, columns=SSR_COLS)
