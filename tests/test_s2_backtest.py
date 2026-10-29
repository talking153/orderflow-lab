"""Offline unit tests for ofl.s2_backtest (P3.2, TESTS FIRST; spec: docs/phase3_plan.md "Backtester API
contract" + decisions.md D-Q1, D-Q2, D-Q16-D-Q21, D-Q27, D-Q28, D-Q30, D-Q36, D-Q52-D-Q58; D-Q59 is OPEN).

Every expected value below is derived by hand from the spec (arithmetic shown in comments); none was read off
the implementation. Bars are tiny hand-made frames in the cached format (symbol, t_ns, o, h, l, c, v, n, vw)
built from ET clock times, with extended-hours "junk" bars (04:00, 08:00, 09:29, 16:00, 17:00, 19:59) that a
correct implementation must ignore. No network, no files.

Interface rulings of the Foreman (P3.2b, binding) are encoded exactly:
  R1 sessions before `start` in the tables/frames supply the first row's previous close and the ATR history;
  R2 early close / day after: reason "early close" / "after early close", `missing` stays empty (D-Q19 > D-Q54);
  R3 a D-Q54 bar is missing if absent in EITHER the raw or the adjusted series, listed once;
  R4 floor(...) = 0 shares -> no trade, `skipped` reason "zero shares";
  R5/R10 Always Long applies only the eligibility rules (D-Q19, D-Q54 incl. no previous close, zero shares) with
     the sign forced long; a D-Q59 "zero move" day is a sign case, so Always Long TRADES it;
  R6 shapes: `skipped` is a DataFrame (date, symbol, reason); benchmarks() -> {"buy_hold_spy": DataFrame(date,
     E_close), "always_long": (daily, trades, skipped)}; ssr_short_days() -> DataFrame(date, symbol,
     min_price_before_1530, prev_close_raw); session_table adds raw `min_l_before_1530` and `prev_close_raw`;
  R7 reason strings and `missing` entries are the exact strings below (REASON_*, MISS_*).
  R8 "no previous close" only for the first row of the data; an earlier session whose 15:59 bar is absent
     (either series) gives "missing bar" and "prev_1559" in `missing`.
Dates may be date / Timestamp in the outputs (normalized by `_d`). The only open case is D-Q59 (skipped).

Hand-computed cost examples (fee table: docs/reference/regulatory_fees.csv; commission max($0.35, $0.0035 x
shares) per order, 2 orders per round trip; SEC fee = sale notional x rate / 1e6 on the SELL leg (long: exit,
short: entry); TAF = min(rate x shares, cap)):
  2020-06-02 and 2020-11-25 : SEC 22.10 per $1M (2020-02-18..2021-02-24), TAF 0.000119/share, cap 5.95
  2024-05-21                : SEC  8.00 per $1M (2023-02-27..2024-05-21), TAF 0.000166/share, cap 8.30
  2024-05-22, 2024-06-17..21: SEC 27.80 per $1M (2024-05-22..2025-05-13), TAF 0.000166/share, cap 8.30
  2025-06-16                : SEC  0.00 per $1M (2025-05-14..2026-04-03), TAF 0.000166/share, cap 8.30
"""
import math
import unittest
from datetime import date, timedelta

import numpy as np
import pandas as pd

from ofl import calendar_nyse
from ofl import metrics
from ofl import s2_backtest as sb

NAN = float("nan")

# R7: exact strings
REASON_EARLY = "early close"                  # D-Q19 early-close day
REASON_AFTER = "after early close"            # D-Q19 day after an early close
REASON_MISSING = "missing bar"                # D-Q54 a needed bar is absent
REASON_NO_PREV = "no previous close"          # first row of the data
REASON_ATR_BELOW = "below atr threshold"      # D-Q17 |r_rod| < 0.5 x ATR14%
REASON_ATR_NAN = "atr not available"          # D-Q17 ATR14% not available yet
REASON_ZERO_MOVE = "zero move"                # D-Q59 (open) r_rod exactly 0
REASON_ZERO_SHARES = "zero shares"            # R4
# `missing` entries (R7)
MISS_PREV, MISS_1529, MISS_1530, MISS_1559 = "prev_1559", "t_1529", "t_1530", "t_1559"
# R8: "no previous close" ONLY for the first row of the data (no earlier session at all); whenever an earlier session
# exists but its 15:59 bar is absent (either series), the reason is "missing bar" and `missing` has "prev_1559".


# ----------------------------------------------------------------------------------------------------------
# generic helpers
# ----------------------------------------------------------------------------------------------------------
def _d(x):
    """Any date-like -> datetime.date."""
    return pd.Timestamp(x).date()


def _ml(m):
    """`missing` cell -> python list."""
    if m is None or (isinstance(m, float) and math.isnan(m)):
        return []
    return list(m)


def _reason(sig, i):
    return str(sig["reason"].iloc[i])


def _tdays(start, n):
    """The first n NYSE trading days (weekday, not a calendar holiday) from `start` on."""
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5 and not calendar_nyse.is_holiday(d):
            out.append(d)
        d += timedelta(days=1)
    return out


def _idx(table, d):
    ds = [_d(x) for x in table["date"]]
    return ds.index(d)


def _row(table, d):
    return table.iloc[_idx(table, d)]


def _trade(trades, d, sym):
    hit = [i for i, (x, s) in enumerate(zip(trades["date"], trades["symbol"])) if _d(x) == d and s == sym]
    return trades.iloc[hit[0]] if len(hit) == 1 else None


def _daily_row(daily, d):
    hit = [i for i, x in enumerate(daily["date"]) if _d(x) == d]
    return daily.iloc[hit[0]] if len(hit) == 1 else None


def _skipped(sk):
    """`skipped` is a DataFrame (date, symbol, reason) (R6) -> list of (date, symbol, reason)."""
    assert isinstance(sk, pd.DataFrame), type(sk)
    assert list(sk.columns) == ["date", "symbol", "reason"], list(sk.columns)
    return [(_d(r["date"]), r["symbol"], str(r["reason"])) for _, r in sk.iterrows()]


# ----------------------------------------------------------------------------------------------------------
# bar-frame builder (cached format) from ET clock times
# ----------------------------------------------------------------------------------------------------------
BAR_COLS = ["symbol", "t_ns", "o", "h", "l", "c", "v", "n", "vw"]
JUNK = {"04:00": 1.0, "08:00": 77.0, "16:00": 200.0, "17:00": 250.0, "19:59": 300.0}   # extended hours
_MIDNIGHT = {}


def _hm(m):
    return "%02d:%02d" % (m // 60, m % 60)


def _ns(d, hm):
    """UTC ns of ET wall-clock `hm` on date d (EST/EDT handled by the tz database)."""
    if d not in _MIDNIGHT:
        _MIDNIGHT[d] = int(pd.Timestamp(d.isoformat(), tz="America/New_York").value)
    h, m = hm.split(":")
    return _MIDNIGHT[d] + (int(h) * 60 + int(m)) * 60 * 10 ** 9


def _quad(v):
    if isinstance(v, (int, float)):
        return (float(v),) * 4
    o, h, l, c = v
    return (float(o), float(h), float(l), float(c))


class Day(object):
    """One symbol-day of 1-min bars. Regular session 09:30..15:59 (09:30..12:59 if `early`) is flat at `base`
    except for `over` {"HH:MM": price | (o,h,l,c)}; `drop` removes bars; `extra` adds bars at any time (e.g.
    after an early close); `junk` adds extended-hours bars with prices that would corrupt any implementation that
    does not ignore them (premarket 09:29 bar with h=500 / l=1; 16:00 bar at 200; 19:59 bar at 300).
    `f` is the adjustment factor: the adjusted series = raw x f."""

    def __init__(self, d, base, over=None, drop=(), f=1.0, early=False, extra=None, junk=True, nobars=False,
                 round_adj=False):
        self.d, self.base, self.over, self.drop = d, base, dict(over or {}), set(drop)
        self.f, self.early, self.extra, self.junk, self.nobars = f, early, dict(extra or {}), junk, nobars
        self.round_adj = round_adj          # adjusted prices rounded to cents, like Alpaca's adjustment=all

    def items(self):
        if self.nobars:
            return {}
        last = 12 * 60 + 59 if self.early else 15 * 60 + 59
        bars = {_hm(m): _quad(self.base) for m in range(9 * 60 + 30, last + 1)}
        if self.junk:
            for k, v in JUNK.items():
                bars[k] = _quad(v)
            bars["09:29"] = (float(self.base), 500.0, 1.0, float(self.base))
        for k, v in self.extra.items():
            bars[k] = _quad(v)
        for k, v in self.over.items():
            bars[k] = _quad(v)
        for k in self.drop:
            bars.pop(k, None)
        return bars


def frames(symbol, days):
    """(raw frame, adjusted frame) for one symbol."""
    rr, aa = [], []
    for day in days:
        for hm, (o, h, l, c) in day.items().items():
            t = _ns(day.d, hm)
            f = day.f
            rr.append((symbol, t, o, h, l, c, 100, 5, c))
            adj_px = [x * f for x in (o, h, l, c)]
            if day.round_adj:
                adj_px = [round(x, 2) for x in adj_px]
            aa.append((symbol, t, adj_px[0], adj_px[1], adj_px[2], adj_px[3], 100, 5, adj_px[3]))

    def mk(rows):
        df = pd.DataFrame(rows, columns=BAR_COLS)
        df = df.astype({"t_ns": "int64", "v": "int64", "n": "int64"})
        return df.sort_values("t_ns").reset_index(drop=True)
    return mk(rr), mk(aa)


def both(sym_days):
    """{symbol: [Day]} -> (raw, adj) frames holding all symbols (like the cached monthly files)."""
    raws, adjs = [], []
    for sym, days in sym_days.items():
        r, a = frames(sym, days)
        raws.append(r)
        adjs.append(a)
    return (pd.concat(raws).sort_values("t_ns").reset_index(drop=True),
            pd.concat(adjs).sort_values("t_ns").reset_index(drop=True))


# ----------------------------------------------------------------------------------------------------------
# direct session-table builders (contract columns) for the signal / ATR / run / benchmark tests
# ----------------------------------------------------------------------------------------------------------
TABLE_COLS = ["date", "early_close", "after_early_close", "c1529", "o1530", "c1559", "prev_close_adj",
              "c1529_adj", "h_adj", "l_adj", "c_adj", "missing"]


TABLE_EXTRA = ["prev_close_raw"]        # raw previous close (day t-1's raw 15:59 close), needed by D-Q60


def mk_table(rows):
    recs = []
    for r in rows:
        rec = dict(date=None, early_close=False, after_early_close=False, c1529=NAN, o1530=NAN, c1559=NAN,
                   prev_close_adj=NAN, c1529_adj=NAN, h_adj=NAN, l_adj=NAN, c_adj=NAN, missing=[], prev_close_raw=NAN)
        rec.update(r)
        rec["missing"] = list(rec["missing"])
        recs.append(rec)
    return pd.DataFrame(recs, columns=TABLE_COLS + TABLE_EXTRA)


def srow(d, prev, c1529_adj, **kw):
    """A table row for signal tests (raw prices = adjusted prices; ATR inputs irrelevant for 'base')."""
    rec = dict(date=d, prev_close_adj=prev, prev_close_raw=prev, c1529_adj=c1529_adj, c1529=c1529_adj,
               o1530=c1529_adj, c1559=c1529_adj, h_adj=100.0, l_adj=99.0, c_adj=100.0)     # adjusted = raw (factor 1)
    rec.update(kw)
    return rec


def rrow(d, prev, c1529, o1530, c1559, missing=(), **kw):
    """A table row for run tests: adjusted = raw (factor 1). Missing bars become NaN (D-Q54)."""
    rec = dict(date=d, prev_close_adj=prev, prev_close_raw=prev, c1529=c1529, c1529_adj=c1529, o1530=o1530,
               c1559=c1559,
               h_adj=max(prev, c1529, o1530, c1559) + 0.5, l_adj=min(prev, c1529, o1530, c1559) - 0.5,
               c_adj=c1559, missing=list(missing))
    for m in missing:
        if m == "t_1529":
            rec["c1529"] = rec["c1529_adj"] = NAN
        elif m == "t_1530":
            rec["o1530"] = NAN
        elif m == "t_1559":
            rec["c1559"] = NAN
    rec.update(kw)
    return rec


def early_row(d, prev, c_adj, **kw):
    """An early-close table row: raw trade prices NaN (D-Q18/D-Q19)."""
    rec = dict(date=d, early_close=True, prev_close_adj=prev, prev_close_raw=prev, c1529_adj=c_adj, h_adj=c_adj + 1, l_adj=c_adj - 1,
               c_adj=c_adj)
    rec.update(kw)
    return rec


# ==========================================================================================================
# 1. session_table
# ==========================================================================================================
class SessionTableEDT(unittest.TestCase):
    """Three June-2020 sessions (EDT), SPY with adjustment factors 0.8 / 0.8 / 1.0, plus a QQQ decoy."""

    @classmethod
    def setUpClass(cls):
        cls.A, cls.B, cls.C = date(2020, 6, 1), date(2020, 6, 2), date(2020, 6, 3)
        spy = [
            Day(cls.A, 100.0, over={"15:59": 101.50}, f=0.8),
            Day(cls.B, 102.0, f=0.8, over={
                "10:00": (102.0, 102.0, 95.0, 102.0),        # day low 95.0
                "11:00": (102.0, 110.0, 102.0, 102.0),       # day high 110.0
                "15:28": 102.90,
                "15:29": (103.0, 103.3, 102.9, 103.25),      # signal bar: close 103.25
                "15:30": (103.40, 103.6, 103.3, 103.50),     # entry bar: open 103.40
                "15:31": 103.70,
                "15:59": (104.0, 104.2, 103.9, 104.10)}),    # exit bar: close 104.10
            Day(cls.C, 105.0, f=1.0, over={"15:29": 105.5, "15:30": 105.6, "15:59": 106.0}),
        ]
        qqq = [Day(cls.A, 200.0), Day(cls.B, 200.0), Day(cls.C, 200.0)]
        cls.raw, cls.adj = both({"SPY": spy, "QQQ": qqq})
        cls.table = sb.session_table(cls.raw, cls.adj, "SPY", cls.A, cls.C)

    def test_contract_columns_present(self):  # API contract: session_table columns (+ R6 raw SSR columns)
        for col in TABLE_COLS + ["min_l_before_1530", "prev_close_raw"]:
            self.assertIn(col, self.table.columns)

    def test_r6_raw_ssr_columns(self):  # R6 / D-Q58: raw min low 09:30-15:29, day t-1's raw 15:59 close
        b = _row(self.table, self.B)
        self.assertAlmostEqual(float(b["min_l_before_1530"]), 95.0)     # RAW low of 10:00 (not 95 x 0.8); premarket 1.0 excluded
        self.assertAlmostEqual(float(b["prev_close_raw"]), 101.50)      # A's raw 15:59 close (not the adjusted 81.20)
        self.assertAlmostEqual(float(_row(self.table, self.C)["prev_close_raw"]), 104.10)
        a = _row(self.table, self.A)
        self.assertAlmostEqual(float(a["min_l_before_1530"]), 100.0)    # regular bars only: base level
        self.assertTrue(pd.isna(a["prev_close_raw"]))

    def test_one_row_per_trading_day_in_range(self):  # API contract: one row per NYSE day in [start, end]
        self.assertEqual([_d(x) for x in self.table["date"]], [self.A, self.B, self.C])

    def test_end_bound_and_symbol_filter(self):  # API contract: [start, end] and `symbol`
        t = sb.session_table(self.raw, self.adj, "SPY", self.A, self.B)
        self.assertEqual([_d(x) for x in t["date"]], [self.A, self.B])
        q = sb.session_table(self.raw, self.adj, "QQQ", self.A, self.C)
        self.assertAlmostEqual(float(_row(q, self.B)["c1529"]), 200.0)       # QQQ decoy is 200 everywhere
        self.assertAlmostEqual(float(_row(self.table, self.B)["c1529"]), 103.25)

    def test_d_q18_prices_are_the_1529_close_1530_open_1559_close(self):  # D-Q18
        r = _row(self.table, self.B)
        self.assertAlmostEqual(float(r["c1529"]), 103.25)        # not the 15:28 close 102.90, not the 15:30 bar
        self.assertAlmostEqual(float(r["o1530"]), 103.40)        # open of the 15:30 bar (its close is 103.50)
        self.assertAlmostEqual(float(r["c1559"]), 104.10)        # close of 15:59; not the 16:00 (200) / 19:59 (300)

    def test_raw_prices_ignore_adjustment_factor(self):  # D-Q52 raw series for fills
        r = _row(self.table, self.B)
        self.assertAlmostEqual(float(r["c1529_adj"]), 103.25 * 0.8)      # 82.60 from the adjusted frame
        self.assertNotAlmostEqual(float(r["c1529"]), float(r["c1529_adj"]))

    def test_prev_close_adj_is_previous_days_1559_adjusted_close(self):  # D-Q16, D-Q52
        # day A 15:59 raw close 101.50 x f(A)=0.8 = 81.20 ; day B 15:59 raw 104.10 x 0.8 = 83.28
        self.assertAlmostEqual(float(_row(self.table, self.B)["prev_close_adj"]), 81.20)
        # C's previous close comes from the ADJUSTED series (83.28), not raw 104.10 x 1.0
        self.assertAlmostEqual(float(_row(self.table, self.C)["prev_close_adj"]), 83.28)

    def test_adjusted_regular_session_daily_high_low_close(self):  # D-Q53
        r = _row(self.table, self.B)
        # H = 110.0 x 0.8 = 88.0 (premarket 09:29 high 500 and the 16:00 / 19:59 bars are excluded)
        self.assertAlmostEqual(float(r["h_adj"]), 88.0)
        self.assertAlmostEqual(float(r["l_adj"]), 76.0)          # 95.0 x 0.8 (premarket low 1.0 excluded)
        self.assertAlmostEqual(float(r["c_adj"]), 83.28)         # 15:59 close 104.10 x 0.8
        c = _row(self.table, self.C)
        self.assertAlmostEqual(float(c["h_adj"]), 106.0)         # max over the day = the 15:59 bar
        self.assertAlmostEqual(float(c["l_adj"]), 105.0)         # base level
        self.assertAlmostEqual(float(c["c_adj"]), 106.0)

    def test_first_day_of_data_has_no_previous_close(self):  # API contract: first row has no previous close
        a = _row(self.table, self.A)
        self.assertTrue(pd.isna(a["prev_close_adj"]))
        self.assertNotIn(MISS_PREV, _ml(a["missing"]))           # R8: first row of the data
        self.assertEqual(_ml(a["missing"]), [])                  # its own three bars are all present
        # its own prices are still read: 15:29 close = base 100.0, 15:59 close 101.50
        self.assertAlmostEqual(float(a["c1529"]), 100.0)
        self.assertAlmostEqual(float(a["c1559"]), 101.50)
        self.assertAlmostEqual(float(a["h_adj"]), 101.50 * 0.8)
        self.assertAlmostEqual(float(a["l_adj"]), 100.0 * 0.8)

    def test_normal_days_flags_and_nothing_missing(self):  # D-Q19, D-Q54
        for d in (self.B, self.C):
            r = _row(self.table, d)
            self.assertFalse(bool(r["early_close"]))
            self.assertFalse(bool(r["after_early_close"]))
            self.assertEqual(_ml(r["missing"]), [])

    def test_prev_close_from_session_before_start(self):  # R1, D-Q36 (IS starts 2016-01-05, data from 2016-01-04)
        t = sb.session_table(self.raw, self.adj, "SPY", self.B, self.C)
        self.assertEqual([_d(x) for x in t["date"]], [self.B, self.C])
        self.assertAlmostEqual(float(_row(t, self.B)["prev_close_adj"]), 81.20)
        self.assertAlmostEqual(float(_row(t, self.B)["prev_close_raw"]), 101.50)
        self.assertEqual(_ml(_row(t, self.B)["missing"]), [])        # A's 15:59 exists: not missing


class SessionTableEST(unittest.TestCase):
    """2020-11-25 (EST, normal), 2020-11-27 (early close, real date from nyse_calendar.csv), 2020-11-30 (day after).
    2020-11-26 (Thanksgiving) is a holiday, 28/29 a weekend: none of them is a row."""

    @classmethod
    def setUpClass(cls):
        cls.N, cls.E, cls.A = date(2020, 11, 25), date(2020, 11, 27), date(2020, 11, 30)
        spy = [
            Day(cls.N, 300.0, over={"15:28": 299.0, "15:29": 300.7, "15:30": (300.8, 301.5, 300.5, 301.1),
                                    "15:31": 302.2, "15:59": 301.0}),
            Day(cls.E, 302.0, early=True,
                over={"11:00": (302.0, 302.0, 298.5, 302.0), "12:30": (302.0, 305.0, 302.0, 302.0),
                      "12:59": 303.2},
                # bars AFTER the 13:00 close (extended hours) must be ignored; 15:29/15:30/15:59 exist here
                extra={"13:00": 400.0, "14:00": (302.0, 999.0, 1.0, 302.0), "15:29": 777.0, "15:30": 778.0,
                       "15:59": 779.0}),
            Day(cls.A, 304.0, over={"15:29": 304.5, "15:30": 304.6, "15:59": 305.0}),
        ]
        cls.raw, cls.adj = both({"SPY": spy})
        cls.table = sb.session_table(cls.raw, cls.adj, "SPY", date(2020, 11, 23), date(2020, 11, 30))

    def test_holidays_and_weekends_are_not_rows(self):  # API contract: trading days only
        # 2020-11-23/24 have no bars at all (not in the frames) but ARE trading days -> rows with nothing
        got = [_d(x) for x in self.table["date"]]
        self.assertEqual(got, [date(2020, 11, 23), date(2020, 11, 24), self.N, self.E, self.A])
        self.assertNotIn(date(2020, 11, 26), got)       # Thanksgiving (holiday)
        self.assertNotIn(date(2020, 11, 28), got)       # Saturday
        self.assertNotIn(date(2020, 11, 29), got)       # Sunday

    def test_est_day_picks_the_right_bars(self):  # D-Q18 in standard time (UTC-5)
        r = _row(self.table, self.N)
        self.assertAlmostEqual(float(r["c1529"]), 300.7)         # 15:29 close (15:28 close is 299.0)
        self.assertAlmostEqual(float(r["o1530"]), 300.8)         # 15:30 open (its close is 301.1)
        self.assertAlmostEqual(float(r["c1559"]), 301.0)         # 15:59 close (16:00 bar is 200, 19:59 is 300)
        self.assertAlmostEqual(float(r["h_adj"]), 302.2)         # 15:31 flat bar; premarket 500 excluded
        self.assertAlmostEqual(float(r["l_adj"]), 299.0)         # 15:28 bar; premarket 1.0 excluded
        self.assertAlmostEqual(float(r["c_adj"]), 301.0)

    def test_early_close_day_flags_and_nan_trade_prices(self):  # D-Q19, D-Q18
        r = _row(self.table, self.E)
        self.assertTrue(bool(r["early_close"]))
        self.assertFalse(bool(r["after_early_close"]))
        for col in ("c1529", "o1530", "c1559"):       # not traded: NaN although bars exist at those clock times
            self.assertTrue(pd.isna(r[col]), col)

    def test_early_close_day_hlc_use_bars_through_1259(self):  # D-Q53
        r = _row(self.table, self.E)
        self.assertAlmostEqual(float(r["h_adj"]), 305.0)         # 12:30 bar; the 14:00 bar (999) is after the close
        self.assertAlmostEqual(float(r["l_adj"]), 298.5)         # 11:00 bar; 14:00 bar low 1.0 is after the close
        self.assertAlmostEqual(float(r["c_adj"]), 303.2)         # 12:59 close, not 15:59 (779) / 13:00 (400)
        self.assertAlmostEqual(float(r["prev_close_adj"]), 301.0)    # 11-26 holiday -> previous session is 11-25

    def test_day_after_early_close(self):  # D-Q19
        r = _row(self.table, self.A)
        self.assertTrue(bool(r["after_early_close"]))
        self.assertFalse(bool(r["early_close"]))
        # previous close = the early-close day's last regular-session (12:59) adjusted close
        self.assertAlmostEqual(float(r["prev_close_adj"]), 303.2)
        self.assertAlmostEqual(float(r["c1529"]), 304.5)         # its own D-Q18 bars are read normally
        self.assertAlmostEqual(float(r["o1530"]), 304.6)
        self.assertAlmostEqual(float(r["c1559"]), 305.0)
        self.assertFalse(bool(_row(self.table, self.N)["after_early_close"]))
        self.assertFalse(bool(_row(self.table, self.N)["early_close"]))

    def test_missing_is_not_evaluated_on_early_close_and_day_after(self):  # R2 (D-Q19 > D-Q54)
        self.assertEqual(_ml(_row(self.table, self.E)["missing"]), [])
        self.assertEqual(_ml(_row(self.table, self.A)["missing"]), [])
        # even when the day after lacks bars of its own, `missing` stays empty and the reasons are the D-Q19 ones
        raw, adj = both({"SPY": [Day(self.E, 302.0, early=True),
                                 Day(self.A, 304.0, drop={"15:30", "15:59"})]})
        t = sb.session_table(raw, adj, "SPY", self.E, self.A)
        self.assertEqual(_ml(t["missing"].iloc[0]), [])
        self.assertEqual(_ml(t["missing"].iloc[1]), [])
        sig = sb.signal(t, "base")
        self.assertEqual(_reason(sig, 0), REASON_EARLY)
        self.assertEqual(_reason(sig, 1), REASON_AFTER)
        self.assertEqual([int(x) for x in sig["side"]], [0, 0])


class SessionTableMissingBars(unittest.TestCase):
    """D-Q54: every absent bar S2 needs is listed (t-1 15:59; t 15:29, 15:30, 15:59); the instrument does not trade."""

    @classmethod
    def setUpClass(cls):
        ds = _tdays(date(2020, 6, 1), 8)       # 06-01 .. 06-10, no holiday in between
        cls.ds = ds
        days = [
            Day(ds[0], 100.0),                                  # A first row
            Day(ds[1], 100.0, drop={"15:29"}),                  # B: 15:29 absent
            Day(ds[2], 100.0, drop={"15:30"}),                  # C: 15:30 absent
            Day(ds[3], 100.0, drop={"15:59"}),                  # D: 15:59 absent
            Day(ds[4], 100.0),                                  # E: complete, but D's 15:59 (its t-1) is absent
            Day(ds[5], 100.0, over={"15:29": 100.5}),           # F: complete, previous day complete -> trades
            Day(ds[6], 100.0, nobars=True),                     # G: no bars at all (halt / no data)
            Day(ds[7], 100.0),                                  # H: complete, but G (its t-1) has no 15:59
        ]
        cls.raw, cls.adj = both({"SPY": days})
        cls.table = sb.session_table(cls.raw, cls.adj, "SPY", ds[0], ds[-1])

    def _miss(self, i):
        return _ml(self.table["missing"].iloc[i])

    def test_every_trading_day_is_a_row_even_without_bars(self):  # API contract
        self.assertEqual([_d(x) for x in self.table["date"]], self.ds)

    def test_missing_1529(self):  # D-Q54, R7
        self.assertEqual(self._miss(1), [MISS_1529])
        self.assertTrue(pd.isna(self.table["c1529"].iloc[1]))

    def test_missing_1530(self):  # D-Q54, R7
        self.assertEqual(self._miss(2), [MISS_1530])
        self.assertTrue(pd.isna(self.table["o1530"].iloc[2]))

    def test_missing_1559_of_the_day(self):  # D-Q54, R7
        self.assertEqual(self._miss(3), [MISS_1559])
        self.assertTrue(pd.isna(self.table["c1559"].iloc[3]))

    def test_missing_previous_days_1559(self):  # D-Q54, R7 (t-1 15:59)
        # E itself is complete; its previous day D lacks 15:59
        self.assertEqual(self._miss(4), [MISS_PREV])

    def test_complete_day_has_empty_missing(self):  # D-Q54
        self.assertEqual(self._miss(5), [])

    def test_day_without_any_bar_lists_its_three_bars(self):  # D-Q54, R7
        self.assertEqual(sorted(self._miss(6)), sorted([MISS_1529, MISS_1530, MISS_1559]))
        for col in ("c1529", "o1530", "c1559", "h_adj", "l_adj", "c_adj"):
            self.assertTrue(pd.isna(self.table[col].iloc[6]), col)

    def test_day_after_a_barless_day_lacks_its_previous_close(self):  # D-Q54, D-Q16, R7
        self.assertEqual(self._miss(7), [MISS_PREV])
        self.assertTrue(pd.isna(self.table["prev_close_adj"].iloc[7]))

    def test_signal_is_zero_for_every_missing_bar_day_and_trades_otherwise(self):  # D-Q54, R7 + signal contract
        sig = sb.signal(self.table, "base")
        for i in (1, 2, 3, 6):                     # B C D G: one of the day's own bars absent
            self.assertEqual(int(sig["side"].iloc[i]), 0, i)
            self.assertEqual(_reason(sig, i), REASON_MISSING)
        for i in (4, 7):                           # E, H: previous day's 15:59 absent (R8: "missing bar")
            self.assertEqual(int(sig["side"].iloc[i]), 0, i)
            self.assertEqual(_reason(sig, i), REASON_MISSING)
        # F: r_rod = 100.5 / 100.0 - 1 = +0.005 -> long
        self.assertEqual(int(sig["side"].iloc[5]), 1)
        self.assertAlmostEqual(float(sig["r_rod"].iloc[5]), 0.005)

    def test_first_row_has_no_signal(self):  # R1: the first row of the DATA has no previous close
        sig = sb.signal(self.table, "base")
        self.assertTrue(pd.isna(self.table["prev_close_adj"].iloc[0]))
        self.assertNotIn(MISS_PREV, self._miss(0))               # R8: no earlier session at all: not "missing"
        self.assertEqual(int(sig["side"].iloc[0]), 0)
        self.assertEqual(_reason(sig, 0), REASON_NO_PREV)          # R8: no earlier session at all


class SessionTableRawVsAdjusted(unittest.TestCase):
    """R3: a D-Q54 bar is missing if it is absent in EITHER the raw or the adjusted series; listed once; day skipped."""

    @staticmethod
    def _drop(df, d, hm):
        return df[df["t_ns"] != _ns(d, hm)].reset_index(drop=True)

    @classmethod
    def setUpClass(cls):
        ds = _tdays(date(2020, 6, 1), 10)       # 06-01 .. 06-12
        cls.ds = ds
        raw, adj = both({"SPY": [Day(d, 100.0, over={"15:29": 100.5}) for d in ds]})
        adj = cls._drop(adj, ds[1], "15:29")        # B: 15:29 absent in the ADJUSTED series only
        raw = cls._drop(raw, ds[2], "15:29")        # C: 15:29 absent in the RAW series only
        adj = cls._drop(adj, ds[3], "15:30")        # D: 15:30 absent in the adjusted series only
        adj = cls._drop(adj, ds[4], "15:59")        # E: 15:59 absent in the adjusted series only
        raw = cls._drop(raw, ds[6], "15:59")        # G: 15:59 absent in the raw series only
        cls.table = sb.session_table(raw, adj, "SPY", ds[0], ds[-1])
        cls.sig = sb.signal(cls.table, "base")

    def _miss(self, i):
        return _ml(self.table["missing"].iloc[i])

    def test_listed_once_when_absent_in_either_series(self):  # R3, R7
        self.assertEqual(self._miss(1), [MISS_1529])        # adjusted only
        self.assertEqual(self._miss(2), [MISS_1529])        # raw only
        self.assertEqual(self._miss(3), [MISS_1530])
        self.assertEqual(self._miss(4), [MISS_1559])
        self.assertEqual(self._miss(6), [MISS_1559])

    def test_previous_day_bar_absent_in_either_series(self):  # R3, R7
        self.assertEqual(self._miss(5), [MISS_PREV])        # E's adjusted 15:59 absent
        self.assertEqual(self._miss(7), [MISS_PREV])        # G's raw 15:59 absent
        self.assertEqual(self._miss(8), [])

    def test_the_day_is_skipped(self):  # R3
        for i in (1, 2, 3, 4, 6):
            self.assertEqual(int(self.sig["side"].iloc[i]), 0, i)
            self.assertEqual(_reason(self.sig, i), REASON_MISSING, i)
        self.assertEqual(int(self.sig["side"].iloc[7]), 0)      # prev raw 15:59 absent, adjusted prev present
        self.assertEqual(_reason(self.sig, 7), REASON_MISSING)
        self.assertEqual(_reason(self.sig, 5), REASON_MISSING)      # R8: earlier session exists, its 15:59 is absent
        self.assertEqual(int(self.sig["side"].iloc[8]), 1)      # complete day, complete previous day: trades
        self.assertEqual(int(self.sig["side"].iloc[9]), 1)


# ==========================================================================================================
# 2. atr14_pct
# ==========================================================================================================
ATR_HLC = [  # (h, l, c) of the adjusted daily bar; i = row index; previous close pc_i = c_{i-1}
    (101, 99, 100),    # 0   no previous close
    (102, 99, 100),    # 1   pc 100: HL 3, |H-pc| 2, |L-pc| 1                -> TR 3
    (106, 103, 105),   # 2   pc 100: HL 3, |H-pc| 6, |L-pc| 3  (gap up)        -> TR 6
    (106, 104, 104),   # 3   pc 105: HL 2, 1, 1                                -> TR 2
    (104, 99, 100),    # 4   pc 104: HL 5, 0, 5                                -> TR 5
    (98, 95, 96),      # 5   pc 100: HL 3, |H-pc| 2, |L-pc| 5  (gap down)      -> TR 5
    (99, 96, 98),      # 6   pc 96 : HL 3, 3, 0                                -> TR 3
    (99, 97, 98),      # 7   pc 98 : HL 2, 1, 1                                -> TR 2
    (100, 98, 99),     # 8   pc 98 : HL 2, 2, 0                                -> TR 2
    (101, 98, 100),    # 9   pc 99 : HL 3, 2, 1                                -> TR 3
    (103, 100, 102),   # 10  pc 100: HL 3, 3, 0                                -> TR 3
    (102, 99, 100),    # 11  pc 102: HL 3, 0, 3                                -> TR 3
    (101, 98, 99),     # 12  pc 100: HL 3, 1, 2                                -> TR 3
    (100, 97, 98),     # 13  pc 99 : HL 3, 1, 2                                -> TR 3
    (99, 96, 97),      # 14  pc 98 : HL 3, 1, 2                                -> TR 3
    (98, 95, 97),      # 15  pc 97 : HL 3, 1, 2                                -> TR 3
    (99, 97, 98),      # 16  pc 97 : HL 2, 2, 0                                -> TR 2
]
# TR_j / pc_j for j = 1..16 (hand values from the comments above)
TRPC = {1: 3 / 100, 2: 6 / 100, 3: 2 / 105, 4: 5 / 104, 5: 5 / 100, 6: 3 / 96, 7: 2 / 98, 8: 2 / 98, 9: 3 / 99,
        10: 3 / 100, 11: 3 / 102, 12: 3 / 100, 13: 3 / 99, 14: 3 / 98, 15: 3 / 97, 16: 2 / 97}


def atr_table(hlc=ATR_HLC, first_prev=NAN, flags=None, start=date(2024, 3, 4)):
    ds = _tdays(start, len(hlc))
    rows = []
    for i, (h, l, c) in enumerate(hlc):
        prev = first_prev if i == 0 else hlc[i - 1][2]
        rec = dict(date=ds[i], h_adj=float(h), l_adj=float(l), c_adj=float(c), prev_close_adj=float(prev),
                   prev_close_raw=float(prev))
        rec.update((flags or {}).get(i, {}))
        rows.append(rec)
    return mk_table(rows)


class Atr14(unittest.TestCase):
    def test_nan_until_14_earlier_sessions_with_a_true_range(self):  # D-Q17, D-Q53
        atr = sb.atr14_pct(atr_table())
        self.assertEqual(len(atr), 17)
        # row 0 has no previous close -> no TR; rows 1..14 give only 0..13 earlier TRs at row i<=14 -> NaN
        for i in range(0, 15):
            self.assertTrue(pd.isna(atr.iloc[i]), i)
        self.assertFalse(pd.isna(atr.iloc[15]))
        self.assertFalse(pd.isna(atr.iloc[16]))

    def test_hand_values_with_gap_up_and_gap_down(self):  # D-Q17, D-Q53
        atr = sb.atr14_pct(atr_table())
        # ATR[15] = mean over rows 1..14 of TR/pc
        #   = (3/100 + 6/100 + 2/105 + 5/104 + 5/100 + 3/96 + 2/98 + 2/98 + 3/99 + 3/100 + 3/102 + 3/100
        #      + 3/99 + 3/98) / 14
        e15 = (3 / 100 + 6 / 100 + 2 / 105 + 5 / 104 + 5 / 100 + 3 / 96 + 2 / 98 + 2 / 98 + 3 / 99 + 3 / 100
               + 3 / 102 + 3 / 100 + 3 / 99 + 3 / 98) / 14
        self.assertAlmostEqual(float(atr.iloc[15]), e15, places=12)
        # ATR[16] = same window moved by one: drop row 1 (3/100), add row 15 (3/97)
        e16 = e15 + (3 / 97 - 3 / 100) / 14
        self.assertAlmostEqual(float(atr.iloc[16]), e16, places=12)
        self.assertAlmostEqual(e15, 0.0331, places=3)          # sanity of the hand arithmetic (about 3.3 %)

    def test_true_range_cases(self):  # D-Q53: TR = max(H-L, |H-C-1|, |L-C-1|)
        # one valid ATR from a 15-row table whose rows 1..14 are all one TR shape
        gap_up = [(101, 99, 100)] + [(106, 103, 105)] * 14 + [(0, 0, 0)]       # alternating pc: 100 then 105
        # only check the first valid value, row 15: window rows 1..14.
        #   row 1: pc 100, (106,103): max(3, 6, 3) = 6 -> 6/100 ; rows 2..14: pc 105: max(3, 1, 2) = 3 -> 3/105
        t = atr_table(gap_up)
        atr = sb.atr14_pct(t)
        e = (6 / 100 + 13 * (3 / 105)) / 14
        self.assertAlmostEqual(float(atr.iloc[15]), e, places=12)

    def test_first_valid_value_when_row_zero_already_has_a_previous_close(self):  # D-Q53 / contract: 14 TRs
        # table that starts mid-data: row 0 has prev_close 100 -> TR_0 = max(2, |101-100|, |99-100|) = 2 -> 2/100
        atr = sb.atr14_pct(atr_table(first_prev=100.0))
        self.assertTrue(pd.isna(atr.iloc[13]))                 # only 13 earlier sessions (rows 0..12)
        e14 = (2 / 100 + TRPC[1] + TRPC[2] + TRPC[3] + TRPC[4] + TRPC[5] + TRPC[6] + TRPC[7] + TRPC[8] + TRPC[9]
               + TRPC[10] + TRPC[11] + TRPC[12] + TRPC[13]) / 14        # rows 0..13
        self.assertAlmostEqual(float(atr.iloc[14]), e14, places=12)

    def test_early_close_sessions_are_included(self):  # D-Q53
        flags = {7: {"early_close": True}, 8: {"after_early_close": True}}
        plain = sb.atr14_pct(atr_table())
        flagged = sb.atr14_pct(atr_table(flags=flags))
        self.assertAlmostEqual(float(flagged.iloc[15]), float(plain.iloc[15]), places=14)
        self.assertAlmostEqual(float(flagged.iloc[16]), float(plain.iloc[16]), places=14)
        self.assertFalse(pd.isna(flagged.iloc[15]))

    def test_uses_only_earlier_sessions(self):  # D-Q17: days before t only
        base = sb.atr14_pct(atr_table())
        alt = list(ATR_HLC)
        alt[15] = (120, 95, 97)          # day 15's own H and L changed (close kept at 97)
        changed = sb.atr14_pct(atr_table(alt))
        self.assertAlmostEqual(float(changed.iloc[15]), float(base.iloc[15]), places=14)     # own day: unchanged
        # day 16 now sees TR_15 = max(25, |120-97| = 23, |95-97| = 2) = 25 -> 25/97 instead of 3/97
        e16 = float(base.iloc[16]) + (25 / 97 - 3 / 97) / 14
        self.assertAlmostEqual(float(changed.iloc[16]), e16, places=12)

    def test_index_aligned_with_table(self):  # API contract: "Series aligned to table"
        t = atr_table()
        atr = sb.atr14_pct(t)
        self.assertTrue(atr.index.equals(t.index))


# ==========================================================================================================
# 3. signal
# ==========================================================================================================
def dyadic_table():
    """19 sessions, every adjusted bar (h 130, l 126, c 128, prev close 128): TR = max(4, 2, 2) = 4,
    TR/pc = 4/128 = 2**-5, so ATR14% = 2**-5 exactly from row 15 on and 0.5 x ATR = 2**-6 = 0.015625 exactly.
    The 15:29 close (c1529_adj) is overridden per row; all numbers are dyadic, so equality tests are exact."""
    ds = _tdays(date(2024, 6, 3), 19)
    c1529 = {i: 128.0 for i in range(19)}
    c1529.update({14: 140.0,       # r = 140/128 - 1 = +0.09375 (ATR NaN here)
                  15: 130.0,       # r = 130/128 - 1 = +0.015625 = exactly 0.5 x ATR  -> trades (>=)
                  16: 126.0,       # r = 126/128 - 1 = -0.015625 -> |r| = threshold -> short
                  17: 129.5,       # r = 129.5/128 - 1 = +0.01171875 < 0.015625 -> no trade
                  18: 130.25})     # r = 130.25/128 - 1 = +0.017578125 > threshold -> long
    rows = []
    for i in range(19):
        rec = dict(date=ds[i], h_adj=130.0, l_adj=126.0, c_adj=128.0,
                   prev_close_adj=NAN if i == 0 else 128.0, prev_close_raw=NAN if i == 0 else 128.0,
                   c1529_adj=c1529[i], c1529=c1529[i],
                   o1530=c1529[i], c1559=c1529[i] + 0.5)
        rows.append(rec)
    return mk_table(rows), ds


class SignalBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ds = _tdays(date(2024, 6, 3), 10)
        cls.ds = ds
        cls.table = mk_table([
            srow(ds[0], NAN, 100.0),                                                       # 0 no previous close
            srow(ds[1], 100.0, 101.0),                                                     # 1 r = +0.01
            srow(ds[2], 100.0, 99.0),                                                      # 2 r = -0.01
            srow(ds[3], 100.0, 101.0, early_close=True, c1529=NAN, o1530=NAN, c1559=NAN),  # 3 early close
            srow(ds[4], 100.0, 101.0, after_early_close=True),                             # 4 day after
            srow(ds[5], 100.0, 101.0, missing=["t_1530"], o1530=NAN),                       # 5 bar missing
            srow(ds[6], 100.0, NAN, missing=["t_1529"]),                                   # 6 no r_rod (15:29 absent)
            srow(ds[7], 200.0, 201.0),                                                     # 7 r = +0.005
            srow(ds[8], 100.0, 101.0, early_close=True, missing=["t_1530"]),               # 8 early close + missing
            srow(ds[9], 100.0, 101.0, after_early_close=True, missing=["t_1530"]),         # 9 day after + missing
        ])
        cls.sig = sb.signal(cls.table, "base")

    def test_output_shape_and_columns(self):  # API contract: r_rod, side, reason
        self.assertEqual(len(self.sig), len(self.table))
        for col in ("r_rod", "side", "reason", "ex_dividend"):         # R11 adds the boolean `ex_dividend`
            self.assertIn(col, self.sig.columns)
        self.assertEqual(self.sig["ex_dividend"].dtype, bool)
        self.assertFalse(self.sig["ex_dividend"].any())                 # all fixture rows have adjusted = raw

    def test_long_when_r_rod_positive(self):  # D-Q17 S2-base: sign of r_ROD
        self.assertEqual(int(self.sig["side"].iloc[1]), 1)
        self.assertAlmostEqual(float(self.sig["r_rod"].iloc[1]), 101.0 / 100.0 - 1.0)
        self.assertEqual(int(self.sig["side"].iloc[7]), 1)
        self.assertAlmostEqual(float(self.sig["r_rod"].iloc[7]), 201.0 / 200.0 - 1.0)

    def test_short_when_r_rod_negative(self):  # D-Q17 S2-base
        self.assertEqual(int(self.sig["side"].iloc[2]), -1)
        self.assertAlmostEqual(float(self.sig["r_rod"].iloc[2]), 99.0 / 100.0 - 1.0)

    def test_zero_on_early_close_day(self):  # D-Q19
        self.assertEqual(int(self.sig["side"].iloc[3]), 0)
        self.assertEqual(_reason(self.sig, 3), REASON_EARLY)

    def test_zero_on_day_after_early_close(self):  # D-Q19
        self.assertEqual(int(self.sig["side"].iloc[4]), 0)
        self.assertEqual(_reason(self.sig, 4), REASON_AFTER)

    def test_zero_when_a_bar_is_missing(self):  # D-Q54
        self.assertEqual(int(self.sig["side"].iloc[5]), 0)
        self.assertEqual(_reason(self.sig, 5), REASON_MISSING)

    def test_zero_without_previous_close(self):  # API contract: days without r_rod
        self.assertEqual(int(self.sig["side"].iloc[0]), 0)
        self.assertTrue(pd.isna(self.sig["r_rod"].iloc[0]))
        self.assertEqual(_reason(self.sig, 0), REASON_NO_PREV)

    def test_zero_without_signal_bar_close(self):  # API contract: days without r_rod; D-Q54
        self.assertEqual(int(self.sig["side"].iloc[6]), 0)
        self.assertTrue(pd.isna(self.sig["r_rod"].iloc[6]))
        self.assertEqual(_reason(self.sig, 6), REASON_MISSING)

    def test_d_q19_takes_precedence_over_d_q54(self):  # R2
        self.assertEqual(int(self.sig["side"].iloc[8]), 0)
        self.assertEqual(_reason(self.sig, 8), REASON_EARLY)
        self.assertEqual(int(self.sig["side"].iloc[9]), 0)
        self.assertEqual(_reason(self.sig, 9), REASON_AFTER)

    def test_every_zero_has_a_reason(self):  # API contract: "a reason column for every 0"
        for i in range(len(self.sig)):
            if int(self.sig["side"].iloc[i]) == 0:
                r = self.sig["reason"].iloc[i]
                self.assertTrue(isinstance(r, str) and len(r.strip()) > 0, (i, r))

    def test_unknown_hypothesis_is_rejected(self):  # API contract: hypothesis in {"base", "atr"}
        with self.assertRaises((ValueError, KeyError)):
            sb.signal(self.table, "cvd")

    def test_r_rod_exactly_zero_is_skipped(self):  # D-Q59: literal "sign of r_ROD" -> no trade
        t = mk_table([srow(date(2024, 6, 3), 100.0, 101.0), srow(date(2024, 6, 4), 100.0, 100.0)])
        sig = sb.signal(t, "base")
        self.assertEqual(float(sig["r_rod"].iloc[1]), 0.0)       # 100.0 / 100.0 - 1 = 0 exactly
        self.assertEqual(int(sig["side"].iloc[1]), 0)
        self.assertEqual(_reason(sig, 1), REASON_ZERO_MOVE)
        self.assertEqual(int(sig["side"].iloc[0]), 1)            # the day before (r = +0.01) still trades


class SignalDividend(unittest.TestCase):
    """D-Q52 as amended by D-Q60 + ERRATUM: on an ex-dividend day the RAW previous close still contains the dividend.
    A: raw 15:59 close 100.00, adjustment factor 0.995 (a $0.50 dividend goes ex on day B) -> adjusted 99.50.
    B: raw 15:29 close 99.70, factor 1.0. f_t-1 = 99.50 / 100.00 = 0.995, f_t = 99.70 / 99.70 = 1.0:
    |f_t / f_t-1 - 1| = 1 / 0.995 - 1 = 0.005025 > 0.0005 -> ex-dividend day -> r_ROD = ADJUSTED ratio.
    (Changed vs the D-Q52 version of this class: the expected values are unchanged, but the reason is now the
    ex-dividend rule, so the tests also assert `ex_dividend` / prev_close_raw and cite D-Q60; three tests added.)"""

    @classmethod
    def setUpClass(cls):
        a, b = date(2020, 6, 1), date(2020, 6, 2)
        cls.raw, cls.adj = both({"SPY": [Day(a, 100.0, f=0.995), Day(b, 99.70, f=1.0)]})
        cls.table = sb.session_table(cls.raw, cls.adj, "SPY", a, b)
        cls.sig = sb.signal(cls.table, "base")

    def test_prev_close_adj_differs_from_raw(self):  # D-Q52, D-Q60 (session_table supplies both series)
        self.assertAlmostEqual(float(self.table["prev_close_adj"].iloc[1]), 99.5)
        self.assertAlmostEqual(float(self.table["prev_close_raw"].iloc[1]), 100.0)
        self.assertAlmostEqual(float(self.table["c1529"].iloc[1]), 99.70)       # raw fill price

    def test_r_rod_uses_the_adjusted_series_on_the_ex_dividend_day(self):  # D-Q60 ERRATUM, D-Q52
        # adjusted: 99.70 / 99.50 - 1 = 0.2 / 99.5 = +0.0020100502... ; raw would be 99.70 / 100.00 - 1 = -0.003
        self.assertAlmostEqual(float(self.sig["r_rod"].iloc[1]), 0.2 / 99.5, places=12)
        self.assertGreater(float(self.sig["r_rod"].iloc[1]), 0.0)
        self.assertTrue(bool(self.sig["ex_dividend"].iloc[1]))                  # R11

    def test_side_follows_the_adjusted_sign_not_the_raw_sign_on_the_ex_dividend_day(self):  # D-Q60 ERRATUM
        self.assertLess(99.70 / 100.00 - 1.0, 0.0)               # raw ratio would say short
        self.assertEqual(int(self.sig["side"].iloc[1]), 1)       # adjusted says long

    def test_first_row_is_not_an_ex_dividend_day(self):  # D-Q60 (no previous factor)
        self.assertFalse(bool(self.sig["ex_dividend"].iloc[0]))
        self.assertEqual(self.sig["ex_dividend"].dtype, bool)

    def test_cent_rounded_factor_noise_through_session_table_is_not_a_dividend(self):  # D-Q60 (verifier's case)
        # f_t-1 = 0.8501 on day 1 (raw 100.00 -> adjusted 85.01), f_t = 0.84991 on day 2 (raw 100.01 -> 85.00 after
        # cent rounding: 100.01 x 0.84991 = 84.99951): |f_t / f_t-1 - 1| = 0.000224 <= 0.0005 -> ordinary day.
        # raw ratio 100.01 / 100.00 - 1 = +0.0001 (long); the adjusted ratio 85.00 / 85.01 - 1 = -0.000118 (short).
        a, b = date(2020, 6, 1), date(2020, 6, 2)
        raw, adj = both({"SPY": [Day(a, 100.00, f=0.8501, round_adj=True),
                                 Day(b, 100.01, f=0.84991, round_adj=True)]})
        t = sb.session_table(raw, adj, "SPY", a, b)
        self.assertAlmostEqual(float(t["prev_close_adj"].iloc[1]), 85.01)
        self.assertAlmostEqual(float(t["c1529_adj"].iloc[1]), 85.00)
        sig = sb.signal(t, "base")
        self.assertFalse(bool(sig["ex_dividend"].iloc[1]))
        self.assertAlmostEqual(float(sig["r_rod"].iloc[1]), 100.01 / 100.00 - 1.0, places=12)
        self.assertEqual(int(sig["side"].iloc[1]), 1)


def drow(d, prev_raw, prev_adj, c_raw, c_adj):
    """Table row with explicit raw and adjusted previous close / 15:29 close (the D-Q60 inputs)."""
    return dict(date=d, prev_close_raw=prev_raw, prev_close_adj=prev_adj, c1529=c_raw, c1529_adj=c_adj,
                o1530=c_raw, c1559=c_raw, h_adj=max(prev_adj, c_adj) + 1.0, l_adj=min(prev_adj, c_adj) - 1.0,
                c_adj=c_adj)


class SignalDQ60(unittest.TestCase):
    """D-Q60 + ERRATUM: f_t = c1529_adj / c1529_raw, f_t-1 = prev_close_adj / prev_close_raw;
    ex-dividend day <=> |f_t / f_t-1 - 1| > 0.0005 (strict); ex-dividend: r_ROD = c1529_adj / prev_close_adj - 1;
    every other day: r_ROD = c1529_raw / prev_close_raw - 1 (so cent rounding of Alpaca's adjusted prices cannot
    change the sign or create an exact zero). R11: boolean column `ex_dividend`."""

    @classmethod
    def setUpClass(cls):
        ds = _tdays(date(2024, 6, 3), 11)
        cls.ds = ds
        rows = [
            # 0  rounding would FLIP the sign: f_t-1 = 85.01/100.00 = 0.8501, f_t = 85.00/100.01 = 0.849915,
            #    step = 0.849915 / 0.8501 - 1 = -0.000218 (ordinary).  raw r = 100.01/100.00 - 1 = +0.0001 (long);
            #    adjusted r = 85.00/85.01 - 1 = -0.000118 (short); raw c1529 over ADJUSTED prev = 100.01/85.01 - 1 = +0.176
            drow(ds[0], 100.00, 85.01, 100.01, 85.00),
            # 1  rounding would create an exact ZERO: f_t-1 = 85.03/100.03, f_t = 85.03/100.04, step = -0.0001
            #    raw r = 100.04/100.03 - 1 = +0.0000999700... (long); adjusted r = 85.03/85.03 - 1 = 0 exactly
            drow(ds[1], 100.03, 85.03, 100.04, 85.03),
            # 2  raw ratio exactly 0 (D-Q59) while the adjusted ratio is +0.000118: f_t-1 = 0.85, f_t = 0.8501,
            #    step = +0.000118 (ordinary) -> "zero move"
            drow(ds[2], 100.00, 85.00, 100.00, 85.01),
            # 3  raw NEGATIVE (-0.0001) while the adjusted ratio is positive (+0.000118): f_t-1 = 0.8499,
            #    f_t = 85.00/99.99 = 0.850085, step = +0.000212 (ordinary) -> short
            drow(ds[3], 100.00, 84.99, 99.99, 85.00),
            # 4  plain factor 0.85 on both days (170.00 = 200.00 x 0.85, 170.85 = 201.00 x 0.85), step 0
            drow(ds[4], 200.00, 170.00, 201.00, 170.85),
            # 5  ex-dividend: f_t-1 = 0.995, f_t = 1.0, step = 1/0.995 - 1 = 0.005025 > 0.0005
            #    r = 99.70/99.50 - 1 = 0.2/99.5 (long); the raw ratio 99.70/100.00 - 1 = -0.003 would be short
            drow(ds[5], 100.00, 99.50, 99.70, 99.70),
            # 6  ex-dividend with factors != 1 on both days: f_t-1 = 80.00/100.00 = 0.8, f_t = 80.0784/99.60 = 0.804,
            #    step = 0.804/0.8 - 1 = 0.005 ; r = 80.0784/80.00 - 1 = +0.000980 (long); raw 99.60/100 - 1 = -0.004
            drow(ds[6], 100.00, 80.00, 99.60, 80.0784),
            # 7  ex-dividend with a NEGATIVE step (abs): f_t-1 = 1.0, f_t = 99.9002/100.10 = 0.998, step = -0.002
            #    r = 99.9002/100.00 - 1 = -0.000998 (short); the raw ratio 100.10/100.00 - 1 = +0.001 would be long
            drow(ds[7], 100.00, 100.00, 100.10, 99.9002),
            # 8  step EXACTLY 0.0005: f_t-1 = 1, f_t = 2001/2000 = 1.0005 -> NOT ex-dividend (strict >);
            #    raw ratio 2000/2000 - 1 = 0 exactly -> "zero move" (the adjusted ratio would be +0.0005 -> long)
            drow(ds[8], 2000.00, 2000.00, 2000.00, 2001.00),
            # 9  step 0.0006 (> 0.0005): f_t = 2001.2/2000 = 1.0006 -> ex-dividend: r = 2001.2/2000 - 1 = +0.0006 (long)
            drow(ds[9], 2000.00, 2000.00, 2000.00, 2001.20),
            # 10 step 0.0004 (< 0.0005): f_t = 1.0004 -> ordinary; raw ratio 0 -> "zero move"
            drow(ds[10], 2000.00, 2000.00, 2000.00, 2000.80),
        ]
        cls.table = mk_table(rows)
        cls.sig = sb.signal(cls.table, "base")

    def _r(self, i):
        return float(self.sig["r_rod"].iloc[i])

    def _side(self, i):
        return int(self.sig["side"].iloc[i])

    def _ex(self, i):
        return bool(self.sig["ex_dividend"].iloc[i])

    # (1) ordinary days with a factor != 1 that is the same on t-1 and t (within 0.05 %)
    def test_ordinary_day_rounding_would_flip_the_sign_uses_raw_prices(self):  # D-Q60 ERRATUM
        self.assertFalse(self._ex(0))
        self.assertAlmostEqual(self._r(0), 100.01 / 100.00 - 1.0, places=12)   # raw / raw, not adjusted, not mixed
        self.assertEqual(self._side(0), 1)

    def test_ordinary_day_rounding_would_create_an_exact_zero_uses_raw_prices(self):  # D-Q60 ERRATUM, D-Q59
        self.assertFalse(self._ex(1))
        self.assertAlmostEqual(self._r(1), 100.04 / 100.03 - 1.0, places=12)
        self.assertGreater(self._r(1), 0.0)
        self.assertEqual(self._side(1), 1)                         # NOT "zero move" although 85.03 / 85.03 - 1 = 0

    def test_ordinary_day_negative_raw_ratio_with_positive_adjusted_ratio(self):  # D-Q60 ERRATUM
        self.assertFalse(self._ex(3))
        self.assertAlmostEqual(self._r(3), 99.99 / 100.00 - 1.0, places=12)
        self.assertEqual(self._side(3), -1)

    def test_ordinary_day_with_factor_0_85_on_both_days(self):  # D-Q60 ERRATUM
        self.assertFalse(self._ex(4))
        self.assertAlmostEqual(self._r(4), 201.00 / 200.00 - 1.0, places=12)    # +0.005
        self.assertEqual(self._side(4), 1)

    # (4) D-Q59 zero move judged on the raw ratio on ordinary days
    def test_zero_move_is_judged_on_the_raw_ratio_on_ordinary_days(self):  # D-Q59, D-Q60 ERRATUM
        self.assertFalse(self._ex(2))
        self.assertEqual(self._r(2), 0.0)                          # 100.00 / 100.00 - 1
        self.assertEqual(self._side(2), 0)
        self.assertEqual(_reason(self.sig, 2), REASON_ZERO_MOVE)   # although the adjusted ratio is +0.000118

    # (2) ex-dividend days
    def test_ex_dividend_day_uses_the_adjusted_ratio(self):  # D-Q60 ERRATUM, D-Q52
        self.assertTrue(self._ex(5))
        self.assertAlmostEqual(self._r(5), 0.2 / 99.5, places=12)
        self.assertEqual(self._side(5), 1)

    def test_ex_dividend_day_with_factors_other_than_one(self):  # D-Q60 ERRATUM
        self.assertTrue(self._ex(6))
        self.assertAlmostEqual(self._r(6), 80.0784 / 80.00 - 1.0, places=12)
        self.assertEqual(self._side(6), 1)

    def test_ex_dividend_day_with_a_negative_step_uses_abs(self):  # D-Q60 ERRATUM (|f_t / f_t-1 - 1|)
        self.assertTrue(self._ex(7))
        self.assertAlmostEqual(self._r(7), 99.9002 / 100.00 - 1.0, places=12)
        self.assertEqual(self._side(7), -1)

    # (3) threshold edge
    def test_step_of_exactly_0_0005_is_not_ex_dividend(self):  # D-Q60 ERRATUM (strict >)
        self.assertFalse(self._ex(8))
        self.assertEqual(self._r(8), 0.0)                          # raw ratio, not the adjusted +0.0005
        self.assertEqual(self._side(8), 0)
        self.assertEqual(_reason(self.sig, 8), REASON_ZERO_MOVE)

    def test_step_slightly_above_0_0005_is_ex_dividend(self):  # D-Q60 ERRATUM
        self.assertTrue(self._ex(9))
        self.assertAlmostEqual(self._r(9), 2001.20 / 2000.00 - 1.0, places=12)
        self.assertEqual(self._side(9), 1)

    def test_step_slightly_below_0_0005_is_not_ex_dividend(self):  # D-Q60 ERRATUM
        self.assertFalse(self._ex(10))
        self.assertEqual(self._r(10), 0.0)
        self.assertEqual(_reason(self.sig, 10), REASON_ZERO_MOVE)

    def test_ex_dividend_column_is_boolean_and_marks_only_the_ex_days(self):  # R11
        self.assertEqual(self.sig["ex_dividend"].dtype, bool)
        self.assertEqual([self._ex(i) for i in range(11)],
                         [False, False, False, False, False, True, True, True, False, True, False])

    def test_atr_hypothesis_uses_the_same_r_rod(self):  # D-Q60 (ATR itself unchanged: adjusted series)
        s = sb.signal(self.table, "atr")
        for i in (0, 1, 3, 4, 5, 6, 7, 9):
            self.assertAlmostEqual(float(s["r_rod"].iloc[i]), self._r(i), places=14)
        for i in range(11):
            self.assertEqual(bool(s["ex_dividend"].iloc[i]), self._ex(i))


class SignalAtr(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.table, cls.ds = dyadic_table()
        cls.atr = sb.atr14_pct(cls.table)
        cls.sig = sb.signal(cls.table, "atr")
        cls.base = sb.signal(cls.table, "base")

    def test_fixture_atr_is_exactly_two_to_the_minus_five(self):  # D-Q53 (checks the fixture arithmetic)
        for i in (15, 16, 17, 18):
            self.assertEqual(float(self.atr.iloc[i]), 0.03125)

    def test_threshold_equality_trades(self):  # D-Q17 ">=": |r| = 0.5 x ATR14% exactly -> trade
        self.assertEqual(float(self.sig["r_rod"].iloc[15]), 0.015625)
        self.assertEqual(int(self.sig["side"].iloc[15]), 1)

    def test_threshold_equality_trades_on_the_short_side(self):  # D-Q17 ">="
        self.assertEqual(float(self.sig["r_rod"].iloc[16]), -0.015625)
        self.assertEqual(int(self.sig["side"].iloc[16]), -1)

    def test_below_threshold_is_zero_with_reason(self):  # D-Q17
        # |r| = 0.01171875 < 0.5 x 0.03125 = 0.015625
        self.assertEqual(int(self.sig["side"].iloc[17]), 0)
        self.assertEqual(_reason(self.sig, 17), REASON_ATR_BELOW)
        self.assertEqual(int(self.base["side"].iloc[17]), 1)          # S2-base would have traded it

    def test_above_threshold_trades(self):  # D-Q17
        # |r| = 0.017578125 > 0.015625
        self.assertEqual(int(self.sig["side"].iloc[18]), 1)

    def test_atr_nan_is_zero_with_reason_even_for_a_big_move(self):  # D-Q17, D-Q53
        self.assertTrue(pd.isna(self.atr.iloc[14]))
        self.assertAlmostEqual(float(self.sig["r_rod"].iloc[14]), 140.0 / 128.0 - 1.0)
        self.assertEqual(int(self.sig["side"].iloc[14]), 0)
        self.assertEqual(_reason(self.sig, 14), REASON_ATR_NAN)
        self.assertEqual(int(self.base["side"].iloc[14]), 1)          # S2-base trades the same day

    def test_zero_move_takes_precedence_over_below_threshold(self):  # D-Q59, R9
        t = dyadic_table()[0].copy()
        t.loc[17, "c1529_adj"] = 128.0           # r = 128 / 128 - 1 = 0 exactly; ATR14% = 0.03125 is defined here
        t.loc[17, "c1529"] = 128.0
        s = sb.signal(t, "atr")
        self.assertFalse(pd.isna(sb.atr14_pct(t).iloc[17]))
        self.assertEqual(float(s["r_rod"].iloc[17]), 0.0)
        self.assertEqual(int(s["side"].iloc[17]), 0)
        self.assertEqual(_reason(s, 17), REASON_ZERO_MOVE)      # not "below atr threshold"
        self.assertEqual(int(s["side"].iloc[18]), 1)             # neighbours unaffected
        b = sb.signal(t, "base")
        self.assertEqual(int(b["side"].iloc[17]), 0)
        self.assertEqual(_reason(b, 17), REASON_ZERO_MOVE)

    def test_atr_no_previous_close_row(self):  # API contract
        self.assertEqual(int(self.sig["side"].iloc[0]), 0)

    def test_atr_hypothesis_also_applies_the_skip_rules(self):  # D-Q19, D-Q54 under "atr"
        t = dyadic_table()[0].copy()
        t.loc[16, "early_close"] = True
        t.loc[17, "after_early_close"] = True
        t.at[18, "missing"] = ["t_1559"]
        s = sb.signal(t, "atr")
        self.assertEqual(int(s["side"].iloc[16]), 0)
        self.assertEqual(_reason(s, 16), REASON_EARLY)
        self.assertEqual(int(s["side"].iloc[17]), 0)
        self.assertEqual(_reason(s, 17), REASON_AFTER)
        self.assertEqual(int(s["side"].iloc[18]), 0)
        self.assertEqual(_reason(s, 18), REASON_MISSING)

    def test_atr_signal_uses_atr_of_earlier_sessions_only(self):  # D-Q17 causality through signal
        t = dyadic_table()[0].copy()
        t.loc[15, "h_adj"] = 500.0           # day 15's own range explodes: its ATR (and signal) must not move
        t.loc[15, "l_adj"] = 1.0
        s = sb.signal(t, "atr")
        self.assertEqual(int(s["side"].iloc[15]), 1)
        self.assertEqual(float(s["r_rod"].iloc[15]), 0.015625)


# ==========================================================================================================
# 4. run
# ==========================================================================================================
DAILY_COLS = ["date", "E_open", "day_pnl", "E_close"]
TRADE_COLS = ["date", "symbol", "side", "shares", "entry_fill", "exit_fill", "gross_pnl", "commission", "sec_fee",
              "taf_fee", "net_pnl", "exposure"]


class RunChain2024(unittest.TestCase):
    """Fee regime 2024-05-22..2025-05-13: SEC 27.80 per $1M, TAF 0.000166/share (cap 8.30). Version "b".

    Range 2024-06-17..2024-06-21; 2024-06-14 is in the tables but before `start`; 06-19 is a holiday.
      06-17  SPY long (prev 100.00, c1529 100.50, open 100.60, close 101.20)
             QQQ short (prev 200.00, c1529 199.00, open 198.90, close 197.50)
      06-18  SPY short (prev 101.20, c1529 101.00, open 100.95, close 100.30);  QQQ o1530 missing
      06-20  both missing c1529 (no trade day)
      06-21  QQQ long (prev 197.50, c1529 198.00, open 198.10, close 198.40);  SPY o1530 missing
    """

    @classmethod
    def setUpClass(cls):
        d14, d17, d18, d20, d21 = (date(2024, 6, x) for x in (14, 17, 18, 20, 21))
        cls.d14, cls.d17, cls.d18, cls.d20, cls.d21 = d14, d17, d18, d20, d21
        spy = mk_table([
            rrow(d14, 99.0, 99.5, 99.6, 99.9),
            rrow(d17, 100.00, 100.50, 100.60, 101.20),
            rrow(d18, 101.20, 101.00, 100.95, 100.30),
            rrow(d20, 100.30, 100.0, 100.4, 100.5, missing=["t_1529"]),
            rrow(d21, 100.50, 101.0, 101.1, 101.2, missing=["t_1530"]),
        ])
        qqq = mk_table([
            rrow(d14, 199.0, 199.5, 199.6, 199.9),
            rrow(d17, 200.00, 199.00, 198.90, 197.50),
            rrow(d18, 197.50, 197.0, 197.1, 197.2, missing=["t_1530"]),
            rrow(d20, 197.20, 197.0, 197.1, 197.2, missing=["t_1529"]),
            rrow(d21, 197.50, 198.00, 198.10, 198.40),
        ])
        cls.tables = {"SPY": spy, "QQQ": qqq}
        cls.daily, cls.trades, cls.skipped = sb.run(cls.tables, "base", d17, d21)

    # -- shapes -------------------------------------------------------------------------------------------
    def test_output_columns_match_the_contract(self):  # API contract: daily / trades columns
        self.assertEqual(list(self.daily.columns), DAILY_COLS)
        self.assertEqual(list(self.trades.columns), TRADE_COLS)

    def test_daily_has_every_trading_day_in_range_only(self):  # API contract
        # 06-14 (before start) is not a row; 06-19 is a holiday and not a row
        self.assertEqual([_d(x) for x in self.daily["date"]], [self.d17, self.d18, self.d20, self.d21])

    def test_one_trade_per_instrument_day(self):  # D-Q56(c)
        got = sorted((_d(d), s) for d, s in zip(self.trades["date"], self.trades["symbol"]))
        self.assertEqual(got, [(self.d17, "QQQ"), (self.d17, "SPY"), (self.d18, "SPY"), (self.d21, "QQQ")])

    # -- sizing, fills, gross -----------------------------------------------------------------------------
    def test_d_q55_sizing_floor_of_half_equity_over_signal_close(self):  # D-Q55
        # 06-17: E_open 25000 -> 0.5 x 25000 = 12500 ; SPY floor(12500 / 100.50) = floor(124.38) = 124 ;
        #        QQQ floor(12500 / 199.00) = floor(62.81) = 62
        self.assertEqual(int(_trade(self.trades, self.d17, "SPY")["shares"]), 124)
        self.assertEqual(int(_trade(self.trades, self.d17, "QQQ")["shares"]), 62)
        # 06-18: E_open 25155.189495028 -> 12577.594747514 / 101.00 = 124.53 -> 124
        self.assertEqual(int(_trade(self.trades, self.d18, "SPY")["shares"]), 124)
        # 06-21: E_open 25232.07295066 -> 12616.03647533 / 198.00 = 63.72 -> 63
        self.assertEqual(int(_trade(self.trades, self.d21, "QQQ")["shares"]), 63)

    def test_long_fills_plus_minus_one_tick(self):  # D-Q18, D-Q21
        t = _trade(self.trades, self.d17, "SPY")
        self.assertEqual(t["side"], "long")
        self.assertAlmostEqual(float(t["entry_fill"]), 100.61)       # 15:30 open 100.60 + 1 tick
        self.assertAlmostEqual(float(t["exit_fill"]), 101.19)        # 15:59 close 101.20 - 1 tick

    def test_short_fills_plus_minus_one_tick(self):  # D-Q18, D-Q21
        t = _trade(self.trades, self.d17, "QQQ")
        self.assertEqual(t["side"], "short")
        self.assertAlmostEqual(float(t["entry_fill"]), 198.89)       # open 198.90 - 1 tick (selling lower)
        self.assertAlmostEqual(float(t["exit_fill"]), 197.51)        # close 197.50 + 1 tick (buying back higher)

    def test_gross_pnl_long_and_short(self):  # D-Q20
        # SPY long : 124 x (101.19 - 100.61) = 124 x 0.58 = 71.92
        self.assertAlmostEqual(float(_trade(self.trades, self.d17, "SPY")["gross_pnl"]), 71.92)
        # QQQ short: -62 x (197.51 - 198.89) = 62 x 1.38 = 85.56
        self.assertAlmostEqual(float(_trade(self.trades, self.d17, "QQQ")["gross_pnl"]), 85.56)
        # SPY short 06-18: entry 100.94 (100.95 - .01), exit 100.31 (100.30 + .01): 124 x 0.63 = 78.12
        self.assertAlmostEqual(float(_trade(self.trades, self.d18, "SPY")["gross_pnl"]), 78.12)
        # QQQ long 06-21: entry 198.11, exit 198.39: 63 x 0.28 = 17.64
        self.assertAlmostEqual(float(_trade(self.trades, self.d21, "QQQ")["gross_pnl"]), 17.64)

    # -- costs (fee regime 27.80 / 0.000166 / cap 8.30) ---------------------------------------------------
    def test_costs_long_trade_sec_on_the_exit_leg(self):  # D-Q30, D-Q21
        t = _trade(self.trades, self.d17, "SPY")
        # commission 2 x max(0.35, 0.0035 x 124 = 0.434) = 0.868
        self.assertAlmostEqual(float(t["commission"]), 0.868)
        # SEC on the SELL leg = exit: 101.19 x 124 = 12547.56 ; x 27.80 / 1e6 = 0.348822168
        self.assertAlmostEqual(float(t["sec_fee"]), 0.348822168, places=9)
        # TAF = 0.000166 x 124 = 0.020584 (cap 8.30 not reached)
        self.assertAlmostEqual(float(t["taf_fee"]), 0.020584, places=9)
        # net = 71.92 - 0.868 - 0.348822168 - 0.020584 = 70.682593832
        self.assertAlmostEqual(float(t["net_pnl"]), 70.682593832, places=7)

    def test_costs_short_trade_sec_on_the_entry_leg_and_commission_minimum(self):  # D-Q30, D-Q21
        t = _trade(self.trades, self.d17, "QQQ")
        # 0.0035 x 62 = 0.217 < 0.35 -> minimum applies on both orders: 2 x 0.35 = 0.70
        self.assertAlmostEqual(float(t["commission"]), 0.70)
        # SEC on the SELL leg = ENTRY (short): 198.89 x 62 = 12331.18 ; x 27.80 / 1e6 = 0.342806804
        self.assertAlmostEqual(float(t["sec_fee"]), 0.342806804, places=9)
        # TAF = 0.000166 x 62 = 0.010292
        self.assertAlmostEqual(float(t["taf_fee"]), 0.010292, places=9)
        # net = 85.56 - 0.70 - 0.342806804 - 0.010292 = 84.506901196
        self.assertAlmostEqual(float(t["net_pnl"]), 84.506901196, places=7)

    def test_costs_second_short_and_second_long(self):  # D-Q30
        s = _trade(self.trades, self.d18, "SPY")        # short, 124 shares, entry 100.94
        # commission 0.868 ; SEC 100.94 x 124 = 12516.56 x 27.80 / 1e6 = 0.347960368 ; TAF 0.020584
        self.assertAlmostEqual(float(s["commission"]), 0.868)
        self.assertAlmostEqual(float(s["sec_fee"]), 0.347960368, places=9)
        self.assertAlmostEqual(float(s["taf_fee"]), 0.020584, places=9)
        # net = 78.12 - 0.868 - 0.347960368 - 0.020584 = 76.883455632
        self.assertAlmostEqual(float(s["net_pnl"]), 76.883455632, places=7)
        q = _trade(self.trades, self.d21, "QQQ")        # long, 63 shares, exit 198.39
        # commission 2 x max(0.35, 0.2205) = 0.70 ; SEC 198.39 x 63 = 12498.57 x 27.80 / 1e6 = 0.347460246
        self.assertAlmostEqual(float(q["commission"]), 0.70)
        self.assertAlmostEqual(float(q["sec_fee"]), 0.347460246, places=9)
        self.assertAlmostEqual(float(q["taf_fee"]), 0.010458, places=9)        # 0.000166 x 63
        # net = 17.64 - 0.70 - 0.347460246 - 0.010458 = 16.582081754
        self.assertAlmostEqual(float(q["net_pnl"]), 16.582081754, places=7)

    # -- equity chain -------------------------------------------------------------------------------------
    def test_first_e_open_is_capital(self):  # API contract / D-Q56(a)
        self.assertAlmostEqual(float(self.daily["E_open"].iloc[0]), 25000.0)

    def test_equity_chains_through_trade_and_no_trade_days(self):  # D-Q55, API contract
        # day 1: 70.682593832 + 84.506901196 = 155.189495028  -> E_close 25155.189495028
        # day 2: + 76.883455632               -> 25232.07295066
        # day 3 (06-20): nobody trades, day_pnl 0 -> 25232.07295066
        # day 4: + 16.582081754               -> 25248.655032414
        exp_pnl = [155.189495028, 76.883455632, 0.0, 16.582081754]
        exp_close = [25155.189495028, 25232.07295066, 25232.07295066, 25248.655032414]
        exp_open = [25000.0] + exp_close[:-1]
        for i in range(4):
            self.assertAlmostEqual(float(self.daily["day_pnl"].iloc[i]), exp_pnl[i], places=6)
            self.assertAlmostEqual(float(self.daily["E_close"].iloc[i]), exp_close[i], places=6)
            self.assertAlmostEqual(float(self.daily["E_open"].iloc[i]), exp_open[i], places=6)

    def test_no_trade_day_has_zero_pnl(self):  # API contract
        r = _daily_row(self.daily, self.d20)
        self.assertEqual(float(r["day_pnl"]), 0.0)
        self.assertAlmostEqual(float(r["E_close"]), float(r["E_open"]))

    def test_day_pnl_is_sum_of_net_pnl(self):  # API contract
        for d in (self.d17, self.d18, self.d20, self.d21):
            s = sum(float(x) for dd, x in zip(self.trades["date"], self.trades["net_pnl"]) if _d(dd) == d)
            self.assertAlmostEqual(float(_daily_row(self.daily, d)["day_pnl"]), s, places=9)

    def test_net_is_gross_minus_costs(self):  # API contract
        for _, t in self.trades.iterrows():
            self.assertAlmostEqual(float(t["net_pnl"]),
                                   float(t["gross_pnl"]) - float(t["commission"]) - float(t["sec_fee"])
                                   - float(t["taf_fee"]), places=9)

    # -- exposure, skipped -----------------------------------------------------------------------------------
    def test_exposure_is_shares_times_entry_over_e_open(self):  # API contract, D-Q55
        self.assertAlmostEqual(float(_trade(self.trades, self.d17, "SPY")["exposure"]), 124 * 100.61 / 25000.0)
        self.assertAlmostEqual(float(_trade(self.trades, self.d17, "QQQ")["exposure"]), 62 * 198.89 / 25000.0)
        self.assertAlmostEqual(float(_trade(self.trades, self.d18, "SPY")["exposure"]),
                               124 * 100.94 / 25155.189495028, places=9)

    def test_skipped_lists_every_zero_side_instrument_day(self):  # API contract
        got = _skipped(self.skipped)
        self.assertEqual(sorted((d, s) for d, s, _ in got),
                         [(self.d18, "QQQ"), (self.d20, "QQQ"), (self.d20, "SPY"), (self.d21, "SPY")])
        for d, s, reason in got:
            self.assertEqual(reason, REASON_MISSING)

    def test_metrics_wiring_counts_one_trade_per_instrument_day(self):  # D-Q56, API contract
        m = metrics.compute_metrics(self.daily, self.trades)
        self.assertEqual(m["n_trades"], 4)
        self.assertEqual(m["n_days"], 4)
        self.assertEqual(m["by_side"]["long"]["trades"], 2)        # SPY 06-17, QQQ 06-21
        self.assertEqual(m["by_side"]["short"]["trades"], 2)       # QQQ 06-17, SPY 06-18
        self.assertAlmostEqual(m["start_equity"], 25000.0)
        self.assertAlmostEqual(m["end_equity"], 25248.655032414, places=6)
        self.assertAlmostEqual(m["total_return"], 25248.655032414 / 25000.0 - 1.0, places=9)
        self.assertAlmostEqual(m["max_drawdown"], 0.0)             # equity never falls
        verdict = metrics.evaluate_criteria(m)
        self.assertEqual(verdict["verdict"], "FAIL")               # 4 trades < 200
        self.assertFalse(verdict["n_trades"]["pass"])


class RunFeeRegimes(unittest.TestCase):
    """The fee rates in force on the trade date (D-Q30), hand-computed in several regimes."""

    def _two(self, d, spy_row=None, qqq_row=None):
        spy = mk_table([spy_row if spy_row else rrow(d, 100.0, 100.0, 100.0, 100.0, missing=["t_1529"])])
        qqq = mk_table([qqq_row if qqq_row else rrow(d, 100.0, 100.0, 100.0, 100.0, missing=["t_1529"])])
        return {"SPY": spy, "QQQ": qqq}

    @staticmethod
    def _tables_2020_06_02():
        d = date(2020, 6, 2)
        return d, {"SPY": mk_table([rrow(d, 300.00, 301.00, 301.10, 302.00)]),
                   "QQQ": mk_table([rrow(d, 240.00, 239.00, 238.90, 237.80)])}

    def test_regime_2020_sec_22_10_taf_0_000119(self):  # D-Q30 (SEC 22.10, TAF 0.000119, 1-tick slippage)
        d, tables = self._tables_2020_06_02()
        daily, trades, _ = sb.run(tables, "base", d, d)
        s = _trade(trades, d, "SPY")           # long: floor(12500 / 301.00) = 41 shares
        self.assertEqual(int(s["shares"]), 41)
        self.assertAlmostEqual(float(s["entry_fill"]), 301.11)
        self.assertAlmostEqual(float(s["exit_fill"]), 301.99)
        self.assertAlmostEqual(float(s["gross_pnl"]), 36.08)                    # 41 x 0.88
        self.assertAlmostEqual(float(s["commission"]), 0.70)                    # 0.0035 x 41 = 0.1435 < 0.35
        self.assertAlmostEqual(float(s["sec_fee"]), 0.273633139, places=9)      # 301.99 x 41 = 12381.59 x 22.10 / 1e6
        self.assertAlmostEqual(float(s["taf_fee"]), 0.004879, places=9)         # 0.000119 x 41
        self.assertAlmostEqual(float(s["net_pnl"]), 35.101487861, places=7)     # 36.08 - 0.70 - 0.273633139 - 0.004879
        q = _trade(trades, d, "QQQ")           # short: floor(12500 / 239.00) = 52 shares
        self.assertEqual(int(q["shares"]), 52)
        self.assertAlmostEqual(float(q["entry_fill"]), 238.89)
        self.assertAlmostEqual(float(q["exit_fill"]), 237.81)
        self.assertAlmostEqual(float(q["gross_pnl"]), 56.16)                    # 52 x 1.08
        self.assertAlmostEqual(float(q["commission"]), 0.70)                    # 0.182 < 0.35
        self.assertAlmostEqual(float(q["sec_fee"]), 0.274532388, places=9)      # ENTRY 238.89 x 52 = 12422.28 x 22.10 / 1e6
        self.assertAlmostEqual(float(q["taf_fee"]), 0.006188, places=9)         # 0.000119 x 52
        self.assertAlmostEqual(float(q["net_pnl"]), 55.179279612, places=7)     # 56.16 - 0.70 - 0.274532388 - 0.006188
        self.assertAlmostEqual(float(daily["day_pnl"].iloc[0]), 90.280767473, places=6)
        self.assertAlmostEqual(float(daily["E_close"].iloc[0]), 25090.280767473, places=6)
        self.assertAlmostEqual(float(s["exposure"]), 41 * 301.11 / 25000.0)
        self.assertAlmostEqual(float(q["exposure"]), 52 * 238.89 / 25000.0)

    def test_slippage_ticks_2_doubles_the_slippage(self):  # D-Q21, D-Q30 (2x stress run)
        d, tables = self._tables_2020_06_02()
        daily, trades, _ = sb.run(tables, "base", d, d, slippage_ticks=2)
        s = _trade(trades, d, "SPY")
        self.assertEqual(int(s["shares"]), 41)                       # sizing price unchanged
        self.assertAlmostEqual(float(s["entry_fill"]), 301.12)       # 301.10 + 2 ticks
        self.assertAlmostEqual(float(s["exit_fill"]), 301.98)        # 302.00 - 2 ticks
        self.assertAlmostEqual(float(s["gross_pnl"]), 35.26)         # 41 x 0.86
        self.assertAlmostEqual(float(s["sec_fee"]), 0.273624078, places=9)      # 301.98 x 41 = 12381.18 x 22.10 / 1e6
        self.assertAlmostEqual(float(s["net_pnl"]), 34.281496922, places=7)     # 35.26 - 0.70 - 0.273624078 - 0.004879
        q = _trade(trades, d, "QQQ")
        self.assertAlmostEqual(float(q["entry_fill"]), 238.88)       # 238.90 - 2 ticks
        self.assertAlmostEqual(float(q["exit_fill"]), 237.82)        # 237.80 + 2 ticks
        self.assertAlmostEqual(float(q["gross_pnl"]), 55.12)         # 52 x 1.06
        self.assertAlmostEqual(float(q["sec_fee"]), 0.274520896, places=9)      # 238.88 x 52 = 12421.76 x 22.10 / 1e6
        self.assertAlmostEqual(float(q["net_pnl"]), 54.139291104, places=7)     # 55.12 - 0.70 - 0.274520896 - 0.006188
        self.assertAlmostEqual(float(daily["day_pnl"].iloc[0]), 34.281496922 + 54.139291104, places=6)

    def test_regime_2025_sec_rate_zero(self):  # D-Q30 (2025-05-14..2026-04-03 SEC rate 0.00; TAF 0.000166)
        d = date(2025, 6, 16)
        tables = self._two(d, spy_row=rrow(d, 500.00, 499.00, 498.90, 498.00))
        _, trades, _ = sb.run(tables, "base", d, d)
        t = _trade(trades, d, "SPY")          # short, floor(12500 / 499.00) = 25 shares
        self.assertEqual(int(t["shares"]), 25)
        self.assertAlmostEqual(float(t["entry_fill"]), 498.89)
        self.assertAlmostEqual(float(t["exit_fill"]), 498.01)
        self.assertAlmostEqual(float(t["gross_pnl"]), 22.00)         # 25 x 0.88
        self.assertAlmostEqual(float(t["commission"]), 0.70)         # 0.0875 < 0.35
        self.assertEqual(float(t["sec_fee"]), 0.0)                   # rate 0.00
        self.assertAlmostEqual(float(t["taf_fee"]), 0.00415, places=9)       # 0.000166 x 25
        self.assertAlmostEqual(float(t["net_pnl"]), 21.29585, places=7)      # 22.00 - 0.70 - 0 - 0.00415

    def test_rate_effective_on_each_trade_date_across_the_2024_05_22_change(self):  # D-Q30, D-Q21
        d1, d2 = date(2024, 5, 21), date(2024, 5, 22)
        spy = mk_table([rrow(d1, 99.0, 100.0, 100.0, 100.5), rrow(d2, 100.5, 101.0, 101.0, 101.5)])
        qqq = mk_table([rrow(d1, 200.0, 200.0, 200.0, 200.0, missing=["t_1529"]),
                        rrow(d2, 200.0, 200.0, 200.0, 200.0, missing=["t_1529"])])
        daily, trades, _ = sb.run({"SPY": spy, "QQQ": qqq}, "base", d1, d2)
        a, b = _trade(trades, d1, "SPY"), _trade(trades, d2, "SPY")
        # 05-21: SEC 8.00 ; 125 shares ; entry 100.01, exit 100.49 ; gross 125 x 0.48 = 60.00
        self.assertEqual(int(a["shares"]), 125)                                 # floor(12500 / 100.00)
        self.assertAlmostEqual(float(a["commission"]), 0.875)                   # 2 x max(0.35, 0.4375)
        self.assertAlmostEqual(float(a["sec_fee"]), 0.10049, places=9)          # 100.49 x 125 = 12561.25 x 8.00 / 1e6
        self.assertAlmostEqual(float(a["taf_fee"]), 0.02075, places=9)          # 0.000166 x 125
        self.assertAlmostEqual(float(a["net_pnl"]), 59.00376, places=7)         # 60 - 0.875 - 0.10049 - 0.02075
        self.assertAlmostEqual(float(a["exposure"]), 0.50005, places=9)         # 125 x 100.01 / 25000 > 0.5 (D-Q55)
        self.assertGreater(float(a["exposure"]), 0.5)
        # 05-22: SEC 27.80 ; E_open 25059.00376 -> floor(12529.50188 / 101.00) = 124 ; entry 101.01, exit 101.49
        self.assertEqual(int(b["shares"]), 124)
        self.assertAlmostEqual(float(b["gross_pnl"]), 59.52)                    # 124 x 0.48
        self.assertAlmostEqual(float(b["commission"]), 0.868)                   # 2 x 0.434
        self.assertAlmostEqual(float(b["sec_fee"]), 0.349856328, places=9)      # 101.49 x 124 = 12584.76 x 27.80 / 1e6
        self.assertAlmostEqual(float(b["taf_fee"]), 0.020584, places=9)
        self.assertAlmostEqual(float(b["net_pnl"]), 58.281559672, places=7)     # 59.52 - 0.868 - 0.349856328 - 0.020584
        self.assertAlmostEqual(float(daily["E_close"].iloc[1]), 25000.0 + 59.00376 + 58.281559672, places=6)

    def test_taf_per_trade_cap(self):  # D-Q30 (TAF cap 8.30 per trade from 2024-01-01)
        d = date(2024, 6, 17)
        tables = self._two(d, spy_row=rrow(d, 99.90, 100.00, 100.00, 100.50))
        _, trades, _ = sb.run(tables, "base", d, d, capital=20_000_000.0)
        t = _trade(trades, d, "SPY")
        # shares = floor(0.5 x 20,000,000 / 100.00) = 100,000 ; entry 100.01, exit 100.49
        self.assertEqual(int(t["shares"]), 100000)
        self.assertAlmostEqual(float(t["commission"]), 700.0)                   # 2 x 0.0035 x 100,000
        self.assertAlmostEqual(float(t["sec_fee"]), 279.3622, places=6)         # 10,049,000 x 27.80 / 1e6
        self.assertAlmostEqual(float(t["taf_fee"]), 8.30, places=9)             # min(0.000166 x 100,000 = 16.60, 8.30)
        self.assertAlmostEqual(float(t["net_pnl"]), 47012.3378, places=4)       # 48,000 - 700 - 279.3622 - 8.30

    def test_sizing_uses_the_raw_signal_close_and_fills_use_raw_prices(self):  # D-Q52, D-Q55
        d = date(2020, 6, 2)
        spy = rrow(d, 100.0, 100.00, 100.10, 100.60)
        spy.update(prev_close_adj=49.5, c1529_adj=50.00, c_adj=50.3, h_adj=51.0, l_adj=49.0)   # adjusted x 0.5
        tables = self._two(d, spy_row=spy)
        _, trades, _ = sb.run(tables, "base", d, d)
        t = _trade(trades, d, "SPY")
        self.assertEqual(t["side"], "long")                 # r_rod from the adjusted pair: 50/49.5 - 1 > 0
        self.assertEqual(int(t["shares"]), 125)             # floor(12500 / 100.00 raw), not 250 from the adjusted 50.00
        self.assertAlmostEqual(float(t["entry_fill"]), 100.11)
        self.assertAlmostEqual(float(t["exit_fill"]), 100.59)

    def test_no_signals_gives_empty_trades_with_the_contract_columns(self):  # API contract
        d1, d2 = date(2024, 6, 3), date(2024, 6, 4)
        miss = mk_table([rrow(d1, 100.0, 100.0, 100.0, 100.0, missing=["t_1529"]),
                         rrow(d2, 100.0, 100.0, 100.0, 100.0, missing=["t_1529"])])
        daily, trades, skipped = sb.run({"SPY": miss, "QQQ": miss.copy()}, "base", d1, d2)
        self.assertEqual(len(trades), 0)
        self.assertEqual(list(trades.columns), TRADE_COLS)
        self.assertEqual(list(daily["day_pnl"]), [0.0, 0.0])
        self.assertEqual(list(daily["E_close"]), [25000.0, 25000.0])
        sk = _skipped(skipped)
        self.assertEqual(len(sk), 4)
        self.assertTrue(all(r == REASON_MISSING for _, _, r in sk))
        m = metrics.compute_metrics(daily, trades)          # metrics accept an empty trades frame
        self.assertEqual(m["n_trades"], 0)

    def test_zero_move_day_is_no_trade_and_is_skipped(self):  # D-Q59
        d1, d2 = date(2024, 6, 17), date(2024, 6, 18)
        # SPY d1: prev 100.00, c1529 100.00 -> r_rod = 0 exactly -> no trade ; SPY d2: +0.5 % -> long
        spy = mk_table([rrow(d1, 100.00, 100.00, 100.10, 100.60), rrow(d2, 100.60, 101.10, 101.10, 101.60)])
        qqq = mk_table([rrow(d, 200.0, 200.0, 200.0, 200.0, missing=["t_1529"]) for d in (d1, d2)])
        daily, trades, skipped = sb.run({"SPY": spy, "QQQ": qqq}, "base", d1, d2)
        self.assertIsNone(_trade(trades, d1, "SPY"))
        self.assertIsNotNone(_trade(trades, d2, "SPY"))
        sk = {(d, s): r for d, s, r in _skipped(skipped)}
        self.assertEqual(sk[(d1, "SPY")], REASON_ZERO_MOVE)
        self.assertEqual(float(_daily_row(daily, d1)["day_pnl"]), 0.0)

    def test_zero_shares_is_no_trade_and_is_skipped(self):  # R4, D-Q55
        d = date(2024, 6, 17)
        # capital 100 -> 0.5 x 100 / 200.00 = 0.25 -> floor 0 shares (QQQ: floor(50 / 40.00) = 1 share trades)
        spy = mk_table([rrow(d, 199.0, 200.0, 200.0, 201.0)])
        qqq = mk_table([rrow(d, 39.0, 40.0, 40.0, 41.0)])
        daily, trades, skipped = sb.run({"SPY": spy, "QQQ": qqq}, "base", d, d, capital=100.0)
        self.assertIsNone(_trade(trades, d, "SPY"))
        q = _trade(trades, d, "QQQ")
        self.assertIsNotNone(q)
        self.assertEqual(int(q["shares"]), 1)
        self.assertEqual(_skipped(skipped), [(d, "SPY", REASON_ZERO_SHARES)])
        # a day where nobody trades because of zero shares has day_pnl 0
        d2, tr2, sk2 = sb.run({"SPY": spy, "QQQ": mk_table([rrow(d, 199.0, 200.0, 200.0, 201.0)])}, "base", d, d,
                              capital=100.0)
        self.assertEqual(len(tr2), 0)
        self.assertEqual(float(d2["day_pnl"].iloc[0]), 0.0)
        self.assertEqual(sorted(_skipped(sk2)), [(d, "QQQ", REASON_ZERO_SHARES), (d, "SPY", REASON_ZERO_SHARES)])


class RunAtr(unittest.TestCase):
    """S2-ATR through run(): the dyadic 19-row table (SPY); QQQ never trades (c1529 missing)."""

    @classmethod
    def setUpClass(cls):
        t, ds = dyadic_table()
        cls.ds = ds
        spy = t.copy()
        qqq_rows = []
        for i, d in enumerate(ds):
            qqq_rows.append(rrow(d, 128.0, 128.0, 128.0, 128.0, missing=["t_1529"],
                                 h_adj=130.0, l_adj=126.0, c_adj=128.0))
        qqq = mk_table(qqq_rows)
        cls.daily, cls.trades, cls.skipped = sb.run({"SPY": spy, "QQQ": qqq}, "atr", ds[0], ds[-1])

    def test_trades_only_from_the_first_day_with_an_atr(self):  # D-Q17, D-Q53
        got = {_d(d): s for d, s in zip(self.trades["date"], self.trades["side"])}
        self.assertEqual(got, {self.ds[15]: "long", self.ds[16]: "short", self.ds[18]: "long"})

    def test_skipped_days_carry_atr_reasons(self):  # D-Q17
        sk = {(d, s): r for d, s, r in _skipped(self.skipped)}
        spy_skipped = sorted(d for (d, s) in sk if s == "SPY")
        self.assertEqual(spy_skipped, sorted(self.ds[:15] + [self.ds[17]]))
        self.assertEqual(sk[(self.ds[14], "SPY")], REASON_ATR_NAN)
        self.assertEqual(sk[(self.ds[17], "SPY")], REASON_ATR_BELOW)

    def test_first_atr_trade_is_sized_from_capital(self):  # D-Q55 (no earlier trades: E_open = 25000)
        t = _trade(self.trades, self.ds[15], "SPY")
        self.assertEqual(int(t["shares"]), 96)               # floor(12500 / 130.00) = floor(96.15)
        self.assertAlmostEqual(float(_daily_row(self.daily, self.ds[15])["E_open"]), 25000.0)

    def test_daily_covers_every_day_of_the_range(self):  # API contract
        self.assertEqual(len(self.daily), 19)

    def test_zero_move_in_s2_atr_run_is_listed_as_zero_move(self):  # D-Q59, R9
        t, ds = dyadic_table()
        t = t.copy()
        t.loc[17, "c1529_adj"] = 128.0
        t.loc[17, "c1529"] = 128.0
        t.loc[17, "o1530"] = 128.0
        qqq = mk_table([rrow(d, 128.0, 128.0, 128.0, 128.0, missing=["t_1529"], h_adj=130.0, l_adj=126.0, c_adj=128.0)
                        for d in ds])
        _, trades, skipped = sb.run({"SPY": t, "QQQ": qqq}, "atr", ds[0], ds[-1])
        sk = {(d, s): r for d, s, r in _skipped(skipped)}
        self.assertEqual(sk[(ds[17], "SPY")], REASON_ZERO_MOVE)
        self.assertIsNone(_trade(trades, ds[17], "SPY"))

    def test_earlier_sessions_supply_the_atr_history(self):  # R1: tables may contain sessions before `start`
        t, ds = dyadic_table()
        qqq = mk_table([rrow(d, 128.0, 128.0, 128.0, 128.0, missing=["t_1529"], h_adj=130.0, l_adj=126.0, c_adj=128.0)
                        for d in ds])
        daily, trades, skipped = sb.run({"SPY": t, "QQQ": qqq}, "atr", ds[15], ds[-1])
        self.assertEqual([_d(x) for x in daily["date"]], ds[15:])              # only [start, end]
        got = {_d(d): s for d, s in zip(trades["date"], trades["side"])}
        self.assertEqual(got, {ds[15]: "long", ds[16]: "short", ds[18]: "long"})     # ATR already defined on day 15
        self.assertEqual(int(_trade(trades, ds[15], "SPY")["shares"]), 96)
        sk = {(d, s): r for d, s, r in _skipped(skipped)}
        self.assertEqual(sk[(ds[17], "SPY")], REASON_ATR_BELOW)
        self.assertFalse(any(d < ds[15] for d, _ in sk))


# ==========================================================================================================
# 5. benchmarks
# ==========================================================================================================
def _bench(res):
    """R6: benchmarks() -> {"buy_hold_spy": DataFrame(date, E_close), "always_long": (daily, trades, skipped)}."""
    assert isinstance(res, dict), type(res)
    assert set(res) == {"buy_hold_spy", "always_long"}, set(res)
    bh, al = res["buy_hold_spy"], res["always_long"]
    assert isinstance(bh, pd.DataFrame) and list(bh.columns) == ["date", "E_close"], list(getattr(bh, "columns", []))
    assert isinstance(al, tuple) and len(al) == 3
    return bh, al


class Benchmarks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.n, cls.e, cls.a = date(2020, 11, 25), date(2020, 11, 27), date(2020, 11, 30)
        n, e, a = cls.n, cls.e, cls.a
        # SPY: raw prices as in the 2020-06-02 fee example; ADJUSTED closes differ from raw/2 on purpose
        spy_n = rrow(n, 299.0, 301.00, 301.10, 302.00)
        spy_n.update(prev_close_adj=149.0, prev_close_raw=298.0, c1529_adj=150.5, c_adj=150.0, h_adj=151.0,
                     l_adj=148.5)       # factor 0.5 on both days: not an ex-dividend day, raw ratio 301/298 - 1 > 0
        spy_e = early_row(e, 150.0, 152.0)
        spy_a = rrow(a, 305.0, 303.0, 303.1, 303.0, after_early_close=True)
        spy_a.update(prev_close_adj=152.0, c1529_adj=151.8, c_adj=151.8, h_adj=152.5, l_adj=151.0)
        qqq_n = rrow(n, 240.0, 239.00, 238.90, 237.80)
        qqq_e = early_row(e, 237.8, 238.0)
        qqq_a = rrow(a, 238.0, 238.5, 238.6, 238.7, after_early_close=True)
        cls.tables = {"SPY": mk_table([spy_n, spy_e, spy_a]), "QQQ": mk_table([qqq_n, qqq_e, qqq_a])}
        cls.res = sb.benchmarks(cls.tables, n, a)
        cls.bh, cls.al = _bench(cls.res)

    def test_buy_and_hold_uses_adjusted_closes_first_to_last_day(self):  # D-Q57
        eq = [float(x) for x in self.bh["E_close"]]
        self.assertEqual([_d(x) for x in self.bh["date"]], [self.n, self.e, self.a])    # one row per trading day
        self.assertEqual(len(eq), 3)
        # 25000 x 151.8 / 150.0 = 25300.0  (raw closes 302.00 -> 303.00 would give a different number)
        self.assertAlmostEqual(eq[0], 25000.0, places=6)                        # starts from capital
        self.assertAlmostEqual(eq[1], 25000.0 * 152.0 / 150.0, places=6)        # 25333.33...
        self.assertAlmostEqual(eq[2], 25000.0 * 151.8 / 150.0, places=6)
        self.assertAlmostEqual(eq[2], 25300.0, places=6)

    def test_buy_and_hold_respects_the_period(self):  # D-Q57: same period as the strategy
        bh, _ = _bench(sb.benchmarks(self.tables, self.e, self.a))
        eq = [float(x) for x in bh["E_close"]]
        self.assertEqual(len(eq), 2)
        self.assertAlmostEqual(eq[0], 25000.0, places=6)
        self.assertAlmostEqual(eq[-1], 25000.0 * 151.8 / 152.0, places=6)         # base = the first day's c_adj

    def test_buy_and_hold_scales_with_capital(self):  # API contract: capital argument
        bh, al = _bench(sb.benchmarks(self.tables, self.n, self.a, capital=10000.0))
        eq = [float(x) for x in bh["E_close"]]
        self.assertAlmostEqual(eq[0], 10000.0, places=6)
        self.assertAlmostEqual(eq[-1], 10000.0 * 151.8 / 150.0, places=6)
        self.assertAlmostEqual(float(al[0]["E_open"].iloc[0]), 10000.0)

    def test_always_long_equals_forced_long_with_same_fills_and_costs(self):  # D-Q57
        daily, trades, skipped = self.al
        # only 2020-11-25 is eligible (11-27 early close, 11-30 day after, D-Q19). Fee regime as 2020-06-02.
        self.assertEqual(len(trades), 2)
        s = _trade(trades, self.n, "SPY")           # same as the S2 long: 41 shares, net 35.101487861
        self.assertEqual(int(s["shares"]), 41)
        self.assertAlmostEqual(float(s["net_pnl"]), 35.101487861, places=7)
        q = _trade(trades, self.n, "QQQ")           # forced LONG at c1529 239.00 -> 52 shares
        self.assertEqual(q["side"], "long")
        self.assertEqual(int(q["shares"]), 52)
        self.assertAlmostEqual(float(q["entry_fill"]), 238.91)       # open 238.90 + 1 tick
        self.assertAlmostEqual(float(q["exit_fill"]), 237.79)        # close 237.80 - 1 tick
        self.assertAlmostEqual(float(q["gross_pnl"]), -58.24)        # 52 x (237.79 - 238.91) = 52 x -1.12
        self.assertAlmostEqual(float(q["commission"]), 0.70)
        self.assertAlmostEqual(float(q["sec_fee"]), 0.273268268, places=9)     # EXIT 237.79 x 52 = 12365.08 x 22.10 / 1e6
        self.assertAlmostEqual(float(q["taf_fee"]), 0.006188, places=9)
        self.assertAlmostEqual(float(q["net_pnl"]), -59.219456268, places=7)   # -58.24 - 0.70 - 0.273268268 - 0.006188
        # equity: 25000 + 35.101487861 - 59.219456268 = 24975.882031593 ; flat afterwards
        eq = [float(x) for x in daily["E_close"]]
        self.assertEqual(len(eq), 3)
        for v in eq:
            self.assertAlmostEqual(v, 24975.882031593, places=6)

    def test_always_long_equals_run_when_every_eligible_day_is_long(self):  # D-Q57, API contract
        t = {k: v.copy() for k, v in self.tables.items()}
        t["QQQ"].loc[0, "prev_close_adj"] = 238.0           # r_rod > 0 on the only eligible day: base is long too
        t["QQQ"].loc[0, "c1529_adj"] = 239.0
        res_run = sb.run(t, "base", self.n, self.a)
        daily_al, trades_al, skipped_al = _bench(sb.benchmarks(t, self.n, self.a))[1]
        pd.testing.assert_frame_equal(res_run[0].reset_index(drop=True), daily_al.reset_index(drop=True),
                                      check_dtype=False)
        pd.testing.assert_frame_equal(res_run[1].reset_index(drop=True), trades_al.reset_index(drop=True),
                                      check_dtype=False)
        self.assertEqual(sorted(_skipped(res_run[2])), sorted(_skipped(skipped_al)))

    def test_always_long_skipped_list_has_the_d_q19_reasons(self):  # D-Q57, R5, R7
        sk = {(d, s): r for d, s, r in _skipped(self.al[2])}
        self.assertEqual(sk[(self.e, "SPY")], REASON_EARLY)
        self.assertEqual(sk[(self.e, "QQQ")], REASON_EARLY)
        self.assertEqual(sk[(self.a, "SPY")], REASON_AFTER)
        self.assertEqual(sk[(self.a, "QQQ")], REASON_AFTER)
        self.assertEqual(len(sk), 4)

    def test_always_long_has_the_same_eligibility_as_base_incl_missing_previous_close(self):  # R5, R8, D-Q54
        d0, d1, d2 = date(2024, 6, 3), date(2024, 6, 4), date(2024, 6, 5)
        first = rrow(d0, NAN, 100.0, 100.1, 100.5, h_adj=101.0, l_adj=99.0, c_adj=100.5)       # first row of the data
        after_gap = rrow(d1, NAN, 100.0, 100.1, 100.5, missing=["prev_1559"], h_adj=101.0, l_adj=99.0,
                         c_adj=100.5)                                                         # earlier 15:59 absent
        ok = rrow(d2, 100.5, 101.0, 101.0, 101.5)
        t = {"SPY": mk_table([first, after_gap, ok]), "QQQ": mk_table([dict(first), dict(after_gap), dict(ok)])}
        daily, trades, skipped = _bench(sb.benchmarks(t, d0, d2))[1]
        self.assertEqual(sorted(_d(x) for x in trades["date"]), [d2, d2])      # nothing traded on d0, d1
        self.assertEqual(float(_daily_row(daily, d0)["day_pnl"]), 0.0)
        self.assertEqual(float(_daily_row(daily, d1)["day_pnl"]), 0.0)
        got = {(d, s): r for d, s, r in _skipped(skipped)}
        self.assertEqual(got, {(d0, "SPY"): REASON_NO_PREV, (d0, "QQQ"): REASON_NO_PREV,
                               (d1, "SPY"): REASON_MISSING, (d1, "QQQ"): REASON_MISSING})
        _, tr_base, sk_base = sb.run(t, "base", d0, d2)
        self.assertEqual(sorted(_skipped(sk_base)), sorted(_skipped(skipped)))


class AlwaysLongZeroMove(unittest.TestCase):
    """R10: Always Long applies eligibility only; a zero-move day (D-Q59) is traded long. Fee regime of 2020-06-02 /
    2020-11-25 (SEC 22.10 per $1M, TAF 0.000119/share)."""

    def test_zero_move_day_is_traded_long_by_always_long_but_skipped_by_base(self):  # D-Q59, R10
        d = date(2020, 6, 2)
        # SPY: prev 301.00, c1529 301.00 -> r_rod = 0 exactly ; open 301.10, close 302.00. QQQ: 15:29 bar missing.
        spy = mk_table([rrow(d, 301.00, 301.00, 301.10, 302.00)])
        qqq = mk_table([rrow(d, 240.0, 239.0, 238.9, 237.8, missing=["t_1529"])])
        t = {"SPY": spy, "QQQ": qqq}
        # S2-base: no trade, listed as "zero move"
        _, tr_base, sk_base = sb.run(t, "base", d, d)
        self.assertIsNone(_trade(tr_base, d, "SPY"))
        self.assertEqual({(a, b): c for a, b, c in _skipped(sk_base)},
                         {(d, "SPY"): REASON_ZERO_MOVE, (d, "QQQ"): REASON_MISSING})
        # Always Long: SPY traded long, only QQQ (missing bar) is skipped
        daily, trades, skipped = _bench(sb.benchmarks(t, d, d))[1]
        self.assertEqual({(a, b): c for a, b, c in _skipped(skipped)}, {(d, "QQQ"): REASON_MISSING})
        s_ = _trade(trades, d, "SPY")
        self.assertIsNotNone(s_)
        self.assertEqual(len(trades), 1)
        self.assertEqual(s_["side"], "long")
        self.assertEqual(int(s_["shares"]), 41)                              # floor(12500 / 301.00) = floor(41.53)
        self.assertAlmostEqual(float(s_["entry_fill"]), 301.11)              # open 301.10 + 1 tick
        self.assertAlmostEqual(float(s_["exit_fill"]), 301.99)               # close 302.00 - 1 tick
        self.assertAlmostEqual(float(s_["gross_pnl"]), 36.08)                # 41 x 0.88
        self.assertAlmostEqual(float(s_["commission"]), 0.70)                # 0.1435 < 0.35 minimum, x2
        self.assertAlmostEqual(float(s_["sec_fee"]), 0.273633139, places=9)  # exit 301.99 x 41 = 12381.59 x 22.10 / 1e6
        self.assertAlmostEqual(float(s_["taf_fee"]), 0.004879, places=9)     # 0.000119 x 41
        self.assertAlmostEqual(float(s_["net_pnl"]), 35.101487861, places=7)  # 36.08 - 0.70 - 0.273633139 - 0.004879
        self.assertAlmostEqual(float(daily["E_close"].iloc[0]), 25035.101487861, places=6)
        self.assertAlmostEqual(float(s_["exposure"]), 41 * 301.11 / 25000.0)

    def test_zero_move_day_with_an_eligibility_skip_is_still_skipped(self):  # D-Q59, D-Q19, D-Q54, R10
        n, e, a = date(2020, 11, 25), date(2020, 11, 27), date(2020, 11, 30)
        spy_n = rrow(n, 299.0, 301.00, 301.10, 302.00)                       # normal, r > 0 (traded 41 shares)
        spy_e = early_row(e, 150.0, 150.0)                                   # early close AND r_rod = 150/150 - 1 = 0
        spy_a = rrow(a, 305.0, 305.0, 305.1, 305.5, after_early_close=True)  # day after AND r_rod = 0
        qqq_n = rrow(n, 240.0, 239.0, 238.9, 237.8, missing=["t_1529"])
        qqq_e = early_row(e, 238.0, 238.0)
        qqq_a = rrow(a, 238.0, 238.0, 238.1, 238.5, after_early_close=True)
        t = {"SPY": mk_table([spy_n, spy_e, spy_a]), "QQQ": mk_table([qqq_n, qqq_e, qqq_a])}
        daily, trades, skipped = _bench(sb.benchmarks(t, n, a))[1]
        got = {(d, s): r for d, s, r in _skipped(skipped)}
        self.assertEqual(got, {(e, "SPY"): REASON_EARLY, (e, "QQQ"): REASON_EARLY,
                               (a, "SPY"): REASON_AFTER, (a, "QQQ"): REASON_AFTER,
                               (n, "QQQ"): REASON_MISSING})
        self.assertEqual([( _d(x), s) for x, s in zip(trades["date"], trades["symbol"])], [(n, "SPY")])
        # base reports the same eligibility reasons (D-Q19 before D-Q59)
        _, _, sk_base = sb.run(t, "base", n, a)
        base = {(d, s): r for d, s, r in _skipped(sk_base)}
        self.assertEqual(base[(e, "SPY")], REASON_EARLY)
        self.assertEqual(base[(a, "SPY")], REASON_AFTER)

    def test_zero_move_day_with_a_missing_bar_is_still_skipped_by_always_long(self):  # D-Q59, D-Q54, R10
        d1, d2 = date(2024, 6, 17), date(2024, 6, 18)
        # d1: r_rod = 0 and the 15:30 bar is missing ; d2: r_rod = 0, complete -> traded long by Always Long
        spy = mk_table([rrow(d1, 100.0, 100.0, 100.1, 100.5, missing=["t_1530"]),
                        rrow(d2, 100.5, 100.5, 100.6, 101.0)])
        qqq = mk_table([rrow(d, 200.0, 200.0, 200.0, 200.0, missing=["t_1529"]) for d in (d1, d2)])
        _, trades, skipped = _bench(sb.benchmarks({"SPY": spy, "QQQ": qqq}, d1, d2))[1]
        got = {(d, s): r for d, s, r in _skipped(skipped)}
        self.assertEqual(got[(d1, "SPY")], REASON_MISSING)
        self.assertNotIn((d2, "SPY"), got)
        self.assertEqual([(_d(x), s) for x, s in zip(trades["date"], trades["symbol"])], [(d2, "SPY")])


# ==========================================================================================================
# 6. ssr_short_days
# ==========================================================================================================
class SsrShortDays(unittest.TestCase):
    """Previous raw 15:59 close is 100.00 every day, so the 0.9 x threshold is 90.00. A..I are consecutive sessions
    06-01..06-11; QQQ never trades (15:29 bar absent). Extended-hours junk bars on every day are at 1.0 / 77.0
    (below 90) and must never count as a regular-session bar."""

    @classmethod
    def setUpClass(cls):
        ds = _tdays(date(2020, 6, 1), 9)
        cls.ds = ds
        fin = {"15:59": 100.0}

        def day(i, over):
            o = dict(fin)
            o.update(over)
            return Day(ds[i], 100.0, over=o)
        spy = [
            day(0, {}),                                          # A first row: no previous close
            day(1, {"15:29": 99.0, "10:00": 89.90}),             # B short, regular bar 89.90 <= 90   -> counted
            day(2, {"15:29": 99.0, "15:45": 89.0}),              # C short, crash only at 15:45        -> not counted
            day(3, {"15:29": 99.0, "10:00": 90.0}),              # D short, bar exactly 0.9 x prev     -> counted (<=)
            day(4, {"15:29": 101.0, "10:00": 89.90}),            # E LONG day with a crash bar         -> never counted
            day(5, {"15:29": 99.0}),                             # F short, no crash                   -> not counted
            day(6, {"15:29": 99.0}),                             # G short, no crash (junk bars only)  -> not counted
            day(7, {"15:29": 99.0, "15:30": 89.0}),              # H short, crash bar AT 15:30         -> not counted
            day(8, {"15:29": 89.0}),                             # I short, crash bar at 15:29         -> counted
        ]
        qqq = [Day(d, 100.0, drop={"15:29"}, over=fin) for d in ds]
        cls.raw, cls.adj = both({"SPY": spy, "QQQ": qqq})
        cls.tables = {s: sb.session_table(cls.raw, cls.adj, s, ds[0], ds[-1]) for s in ("SPY", "QQQ")}
        cls.daily, cls.trades, cls.skipped = sb.run(cls.tables, "base", ds[0], ds[-1])
        cls.res = sb.ssr_short_days(cls.tables, cls.trades)

    def test_fixture_sides(self):  # D-Q17 base (checks the fixture)
        sides = {(_d(d), s): sd for d, s, sd in zip(self.trades["date"], self.trades["symbol"], self.trades["side"])}
        self.assertEqual(sides[(self.ds[4], "SPY")], "long")
        for i in (1, 2, 3, 5, 6, 7, 8):
            self.assertEqual(sides[(self.ds[i], "SPY")], "short", i)
        self.assertNotIn((self.ds[0], "SPY"), sides)

    def test_result_is_a_dataframe_with_the_contract_columns(self):  # R6
        self.assertIsInstance(self.res, pd.DataFrame)
        self.assertEqual(list(self.res.columns), ["date", "symbol", "min_price_before_1530", "prev_close_raw"])

    def test_short_days_with_an_early_regular_bar_at_or_below_90_percent_are_counted(self):  # D-Q58, R6
        # B: 89.90 <= 90.00 ; D: exactly 90.00 = 0.9 x 100.00 (<=) ; I: the 15:29 bar itself is "before 15:30"
        got = sorted((_d(r["date"]), r["symbol"]) for _, r in self.res.iterrows())
        self.assertEqual(got, [(self.ds[1], "SPY"), (self.ds[3], "SPY"), (self.ds[8], "SPY")])
        self.assertEqual(len(self.res), 3)                                     # count = len

    def test_row_values_are_the_raw_min_low_and_previous_raw_close(self):  # R6
        by = {_d(r["date"]): r for _, r in self.res.iterrows()}
        self.assertAlmostEqual(float(by[self.ds[1]]["min_price_before_1530"]), 89.90)
        self.assertAlmostEqual(float(by[self.ds[3]]["min_price_before_1530"]), 90.0)
        self.assertAlmostEqual(float(by[self.ds[8]]["min_price_before_1530"]), 89.0)
        for r in by.values():
            self.assertAlmostEqual(float(r["prev_close_raw"]), 100.0)

    def test_session_table_min_l_before_1530_excludes_1530_1545_and_extended_hours(self):  # R6, D-Q58
        t = self.tables["SPY"]
        self.assertAlmostEqual(float(t["min_l_before_1530"].iloc[7]), 99.0)    # H: crash bar is the 15:30 bar
        self.assertAlmostEqual(float(t["min_l_before_1530"].iloc[2]), 99.0)    # C: crash bar is the 15:45 bar
        self.assertAlmostEqual(float(t["min_l_before_1530"].iloc[5]), 99.0)    # F: junk bars at 1.0 / 77.0 ignored
        self.assertAlmostEqual(float(t["min_l_before_1530"].iloc[8]), 89.0)    # I: the 15:29 bar counts
        self.assertTrue(pd.isna(t["prev_close_raw"].iloc[0]))
        self.assertAlmostEqual(float(t["prev_close_raw"].iloc[1]), 100.0)

    def test_bars_at_1545_and_1530_and_extended_hours_do_not_count(self):  # D-Q58
        rows = [(_d(r["date"]), r["symbol"]) for _, r in self.res.iterrows()]
        for i in (2, 5, 6, 7):          # C (15:45), F/G (extended-hours junk only), H (15:30 bar)
            self.assertNotIn((self.ds[i], "SPY"), rows, i)

    def test_long_days_are_never_counted(self):  # D-Q58 (short trades only)
        rows = [(_d(r["date"]), r["symbol"]) for _, r in self.res.iterrows()]
        self.assertNotIn((self.ds[4], "SPY"), rows)

    def test_only_trades_are_considered(self):  # D-Q58: QQQ has no trades at all
        self.assertTrue(all(s == "SPY" for s in self.res["symbol"]))


# ==========================================================================================================
# 7. causality
# ==========================================================================================================
def causal_day(i, d, scale=1.0, late=False):
    """Session i (price level 100 + 0.5 i). `scale` multiplies every price of the day; `late` rewrites every bar
    after the 15:29 bar EXCEPT the 15:30 open and the 15:59 close, and appends bars after 15:59."""
    base = (100.0 + 0.5 * i) * scale
    o30 = base + 0.1 * scale
    c59 = base + 0.3 * scale * ((i % 3) - 1)
    over = {
        "10:00": (base, base, base - (1.0 + 0.1 * (i % 3)) * scale, base),
        "11:00": (base, base + (1.5 + 0.1 * (i % 4)) * scale, base, base),
        "15:29": base + (0.17 * ((i % 5) - 2) + 0.03) * scale,
        "15:30": (o30, o30 + 0.05 * scale, o30 - 0.05 * scale, o30 + 0.02 * scale),
        "15:59": (c59, c59 + 0.05 * scale, c59 - 0.05 * scale, c59),
    }
    extra = {}
    if late:
        over["15:30"] = (o30, 900.0, 2.0, 450.0)                    # open kept, h / l / c rewritten
        over["15:31"] = (900.0, 1000.0, 1.0, 500.0)
        over["15:45"] = 1.0
        over["15:58"] = (7.0, 8.0, 0.5, 7.0)
        over["15:59"] = (777.0, 888.0, 3.0, c59)                    # close kept, o / h / l rewritten
        extra = {"16:01": 5.0, "17:30": (9.0, 9999.0, 0.1, 9.0)}
    return Day(d, base, over=over, extra=extra)


class Causality(unittest.TestCase):
    T = 16        # index of the session under test (2020-06-23); ATR is available from index 15 on

    @classmethod
    def setUpClass(cls):
        cls.ds = _tdays(date(2020, 6, 1), 18)
        cls.dT = cls.ds[cls.T]
        cls.cache = {}

    @classmethod
    def tables(cls, variant):
        """variant: None | "late" (rewrite bars after 15:29 of day T) | "own" (day T's prices x 2)."""
        if variant in cls.cache:
            return cls.cache[variant]
        sym_days = {}
        for sym in ("SPY", "QQQ"):
            days = []
            for i, d in enumerate(cls.ds):
                scale = 2.0 if (variant == "own" and i == cls.T) else 1.0
                days.append(causal_day(i, d, scale=scale, late=(variant == "late" and i == cls.T)))
            sym_days[sym] = days
        raw, adj = both(sym_days)
        tabs = {s: sb.session_table(raw, adj, s, cls.ds[0], cls.ds[-1]) for s in ("SPY", "QQQ")}
        cls.cache[variant] = (raw, adj, tabs)
        return cls.cache[variant]

    def test_fixture_is_tradeable_with_an_atr_on_day_t(self):  # fixture check (D-Q17)
        _, _, tabs = self.tables(None)
        sig = sb.signal(tabs["SPY"], "atr")
        self.assertFalse(pd.isna(sb.atr14_pct(tabs["SPY"]).iloc[self.T]))
        self.assertNotEqual(float(sig["r_rod"].iloc[self.T]), 0.0)

    def test_bars_after_1529_do_not_change_signal_or_atr_of_day_t(self):  # API contract: causality
        _, _, base = self.tables(None)
        _, _, late = self.tables("late")
        t0, t1 = base["SPY"], late["SPY"]
        # the rewrite is visible in day T's own daily H/L (so the test can fail) ...
        self.assertNotAlmostEqual(float(t0["h_adj"].iloc[self.T]), float(t1["h_adj"].iloc[self.T]))
        # ... and the fill prices are intact
        self.assertAlmostEqual(float(t0["o1530"].iloc[self.T]), float(t1["o1530"].iloc[self.T]))
        self.assertAlmostEqual(float(t0["c1559"].iloc[self.T]), float(t1["c1559"].iloc[self.T]))
        self.assertAlmostEqual(float(t0["c1529"].iloc[self.T]), float(t1["c1529"].iloc[self.T]))
        for hyp in ("base", "atr"):
            s0, s1 = sb.signal(t0, hyp), sb.signal(t1, hyp)
            self.assertEqual(int(s0["side"].iloc[self.T]), int(s1["side"].iloc[self.T]), hyp)
            self.assertAlmostEqual(float(s0["r_rod"].iloc[self.T]), float(s1["r_rod"].iloc[self.T]), places=14)
        self.assertAlmostEqual(float(sb.atr14_pct(t0).iloc[self.T]), float(sb.atr14_pct(t1).iloc[self.T]), places=14)

    def test_late_bars_reach_only_later_days_atr(self):  # D-Q17: ATR of t+1 may use day t
        _, _, base = self.tables(None)
        _, _, late = self.tables("late")
        a0 = float(sb.atr14_pct(base["SPY"]).iloc[self.T + 1])
        a1 = float(sb.atr14_pct(late["SPY"]).iloc[self.T + 1])
        self.assertNotAlmostEqual(a0, a1)

    def test_bars_after_1529_do_not_change_shares(self):  # API contract: causality, D-Q55
        _, _, base = self.tables(None)
        _, _, late = self.tables("late")
        for hyp in ("base", "atr"):
            _, tr0, _ = sb.run(base, hyp, self.ds[0], self.ds[-1])
            _, tr1, _ = sb.run(late, hyp, self.ds[0], self.ds[-1])
            for sym in ("SPY", "QQQ"):
                a, b = _trade(tr0, self.dT, sym), _trade(tr1, self.dT, sym)
                if a is None:
                    self.assertIsNone(b, (hyp, sym))
                    continue
                self.assertIsNotNone(b, (hyp, sym))
                self.assertEqual(int(a["shares"]), int(b["shares"]), (hyp, sym))
                self.assertEqual(a["side"], b["side"])
                self.assertAlmostEqual(float(a["entry_fill"]), float(b["entry_fill"]))
                self.assertAlmostEqual(float(a["exit_fill"]), float(b["exit_fill"]))

    def test_day_t_run_trades_exist_in_the_fixture(self):  # fixture check
        _, _, base = self.tables(None)
        _, tr, _ = sb.run(base, "base", self.ds[0], self.ds[-1])
        self.assertIsNotNone(_trade(tr, self.dT, "SPY"))

    def test_changing_day_ts_own_bars_does_not_change_its_atr(self):  # D-Q17: days before t only
        _, _, base = self.tables(None)
        _, _, own = self.tables("own")
        a0 = sb.atr14_pct(base["SPY"])
        a1 = sb.atr14_pct(own["SPY"])
        self.assertAlmostEqual(float(a0.iloc[self.T]), float(a1.iloc[self.T]), places=14)
        # visible perturbation: day T's own high/low/close changed ...
        self.assertNotAlmostEqual(float(base["SPY"]["h_adj"].iloc[self.T]), float(own["SPY"]["h_adj"].iloc[self.T]))
        # ... and it does reach the NEXT day's ATR
        self.assertNotAlmostEqual(float(a0.iloc[self.T + 1]), float(a1.iloc[self.T + 1]))
        # earlier days are untouched
        for i in range(self.T):
            x, y = a0.iloc[i], a1.iloc[i]
            self.assertTrue((pd.isna(x) and pd.isna(y)) or abs(float(x) - float(y)) < 1e-14, i)

    def test_future_sessions_do_not_change_day_ts_signal_or_atr(self):  # API contract: causality
        raw, adj, base = self.tables(None)
        cut = _ns(self.ds[self.T + 1], "00:00")             # drop every bar of the sessions after T
        raw_t, adj_t = raw[raw["t_ns"] < cut], adj[adj["t_ns"] < cut]
        short = sb.session_table(raw_t, adj_t, "SPY", self.ds[0], self.dT)
        full = base["SPY"]
        self.assertAlmostEqual(float(sb.atr14_pct(short).iloc[self.T]), float(sb.atr14_pct(full).iloc[self.T]),
                               places=14)
        for hyp in ("base", "atr"):
            s_short, s_full = sb.signal(short, hyp), sb.signal(full, hyp)
            self.assertEqual(int(s_short["side"].iloc[self.T]), int(s_full["side"].iloc[self.T]), hyp)
            self.assertAlmostEqual(float(s_short["r_rod"].iloc[self.T]), float(s_full["r_rod"].iloc[self.T]),
                                   places=14)


if __name__ == "__main__":
    unittest.main()
