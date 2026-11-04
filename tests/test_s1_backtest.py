"""Offline unit tests for ofl.s1_backtest (P4.5, TESTS FIRST; spec: docs/phase4_plan.md "S1 backtester API
contract" + rulings S1-R1..S1-R5 and decisions.md D-Q1, D-Q2, D-Q6, D-Q8-D-Q15, D-Q21, D-Q22, D-Q30, D-Q41, D-Q42,
D-Q47, D-Q50, D-Q51, D-Q62, D-Q64-D-Q66, D-Q68, D-Q69).

Every expected value is derived by hand from the spec (arithmetic in the comments); none was read off an
implementation. The input frames are hand-built order-flow frames (1-min `of1` with minute/o/h/l/c/bar_volume/
vwap/bar_delta, 5-min `of5` with bucket/o/h/l/c/bar_delta/absorption_ratio/absorption). `vwap` is always filled
(carried forward over minutes without a bar, as the engine does), so "VWAP of the previous 1-min row" is
unambiguous in the fixtures. Prices are cents; 1 tick = $0.01.

Shapes that the contract leaves open are read TOLERANTLY (helpers `_res`, `_g`): first_signal / simulate_trade may
return the object directly, or (None, reason) when there is no signal / trade; the object may be a dict or an
attribute object (names: side, bucket, extreme, stop / entry_time, entry_fill, exit_time, exit_fill, exit_reason,
risk_per_share or risk). The exact reason strings of the contract ("opening range incomplete", "no breakout",
"breakout without failure", "both sides", "no entry bar", "zero shares") are asserted through run()'s `skipped`
DataFrame (date, symbol, reason) and, when first_signal / simulate_trade return a reason, there too.

Hand-computed cost examples (fee table docs/reference/regulatory_fees.csv; commission max($0.35, $0.0035 x shares)
per order, 2 orders; SEC = sale notional x rate / 1e6 on the SELL leg (long: exit, short: entry); TAF = min(rate x
shares, cap)):
  2025-04-01, 04-03 (SEC 27.80, TAF 0.000166, cap 8.30)     short, 403 / 396 / 408 shares
  2025-06-16 (SEC 0.00, TAF 0.000166)                      long, 595 shares
  2025-11-28 early close (SEC 0.00, TAF 0.000166)          short, 403 shares
  2026-04-07 (SEC 20.60, TAF 0.000195, cap 9.79)           short, 304 shares; 64,516 shares (TAF cap)
"""
import math
import unittest
from datetime import date

import numpy as np
import pandas as pd

from ofl import calendar_nyse
from ofl import metrics
from ofl import s1_backtest as s1b

NAN = float("nan")
ET = "America/New_York"
D0 = date(2025, 4, 1)               # a normal Tuesday; the first_signal / simulate_trade tests are date-free

DAILY_COLS = ["date", "E_open", "day_pnl", "E_close"]
TRADE_COLS = ["date", "symbol", "rank", "side", "signal_bucket", "entry_time", "entry_fill", "stop", "exit_time",
              "exit_fill", "exit_reason", "shares", "gross_pnl", "commission", "sec_fee", "taf_fee", "net_pnl",
              "r_multiple"]
SKIPPED_COLS = ["date", "symbol", "reason"]


# ----------------------------------------------------------------------------------------------------------
# generic helpers
# ----------------------------------------------------------------------------------------------------------
def ts(d, hm):
    return pd.Timestamp("%s %s" % (d.isoformat(), hm), tz=ET)


def _d(x):
    return pd.Timestamp(x).date()


def _hm(m):
    return "%02d:%02d" % (m // 60, m % 60)


def _mm(hm):
    h, m = hm.split(":")
    return int(h) * 60 + int(m)


def _quad(v):
    if isinstance(v, (int, float)):
        return (float(v),) * 4
    o, h, l, c = v
    return (float(o), float(h), float(l), float(c))


def _res(res):
    """S1-R10: first_signal -> (signal dict | None, reason); simulate_trade -> (trade dict | None, reason)."""
    assert isinstance(res, tuple) and len(res) == 2, res
    obj, reason = res
    assert obj is None or isinstance(obj, dict), type(obj)
    assert isinstance(reason, str), reason
    if obj is None:
        assert reason.strip() != "", "a missing signal / trade needs a reason"
    return obj, reason


def _g(obj, name, *_ignored):
    """Dict access (S1-R10: signal and trade are dicts)."""
    assert isinstance(obj, dict), type(obj)
    return obj[name]


def _skipped(sk):
    assert isinstance(sk, pd.DataFrame), type(sk)
    assert list(sk.columns) == SKIPPED_COLS, list(sk.columns)
    return [(_d(r["date"]), r["symbol"], str(r["reason"])) for _, r in sk.iterrows()]


def _trade(trades, d, sym):
    hit = [i for i, (x, s) in enumerate(zip(trades["date"], trades["symbol"])) if _d(x) == d and s == sym]
    return trades.iloc[hit[0]] if len(hit) == 1 else None


# ----------------------------------------------------------------------------------------------------------
# frame builders
# ----------------------------------------------------------------------------------------------------------
def make_of1(d, px=100.0, bars=None, vwap=None, v0=100.0, last="15:59", orh=101.0, orl=99.0, ntr="normal"):
    """1-min order-flow frame 09:30 .. `last`. Minutes 09:30-09:44 form the opening range (flat at the midpoint,
    high orh at 09:35, low orl at 09:36); later minutes are flat at `px`. `bars`: {"HH:MM": price | (o,h,l,c) |
    None (no bar)}; `vwap`: {"HH:MM": value as of the END of that minute}, carried forward; v0 = initial vwap.
    `ntr` (column n_trades; trade-derived, masked after 11:29 by D-Q50): "normal" = 10 per minute 09:30-11:29;
    "zero" = 0 there; "nan" = NaN everywhere; a dict {"HH:MM": n} = 0 per minute except the given values (also
    allowed after 11:29). All variants are NaN after 11:29 unless given in the dict."""
    bars, vwap = dict(bars or {}), dict(vwap or {})
    mid = (orh + orl) / 2.0
    rows, cur = [], v0
    for m in range(_mm("09:30"), _mm(last) + 1):
        hm = _hm(m)
        if hm in vwap:
            cur = vwap[hm]
        if hm in bars:
            spec = bars[hm]
        elif hm == "09:35":
            spec = (mid, orh, mid, mid)
        elif hm == "09:36":
            spec = (mid, mid, orl, mid)
        elif m < _mm("09:45"):
            spec = mid
        else:
            spec = px
        if spec is None:
            o = h = l = c = NAN
            vol = NAN
        else:
            o, h, l, c = _quad(spec)
            vol = 100.0
        if isinstance(ntr, dict):
            n = ntr.get(hm, 0.0 if m <= _mm("11:29") else NAN)
        elif ntr == "nan" or m > _mm("11:29"):
            n = NAN
        else:
            n = 10.0 if ntr == "normal" else 0.0
        rows.append(dict(minute=ts(d, hm), o=o, h=h, l=l, c=c, bar_volume=vol, vwap=cur, bar_delta=0.0,
                         n_trades=n))
    return pd.DataFrame(rows)


def bk(o, h, l, c, delta=0.0, ar=1.0):
    """A 5-min bucket override."""
    return dict(o=o, h=h, l=l, c=c, delta=delta, ar=ar)


def bk_none(delta=0.0, ar=1.0):
    """A bucket without OHLC (no 1-min bar in it)."""
    return dict(o=NAN, h=NAN, l=NAN, c=NAN, delta=delta, ar=ar)


def make_of5(d, over=None, orh=101.0, orl=99.0, last="12:00"):
    """5-min frame 09:30 .. `last`; default buckets are inert (flat at the opening-range midpoint, delta 0,
    AR 1.0). Columns: bucket, o, h, l, c, bar_volume, bar_delta, absorption_ratio, absorption."""
    over = dict(over or {})
    mid = (orh + orl) / 2.0
    rows = []
    for m in range(_mm("09:30"), _mm(last) + 1, 5):
        hm = _hm(m)
        spec = over.get(hm)
        if spec is None:
            spec = bk(mid, mid, mid, mid)
            if hm == "09:35":
                spec = bk(mid, orh, orl, mid)
        ar = spec["ar"]
        rows.append(dict(bucket=ts(d, hm), o=spec["o"], h=spec["h"], l=spec["l"], c=spec["c"],
                         bar_volume=500.0, bar_delta=spec["delta"], absorption_ratio=ar,
                         absorption=bool(ar >= 2.0) if not (isinstance(ar, float) and math.isnan(ar)) else False))
    return pd.DataFrame(rows)


def sdict(d, sym, rank, of1, of5, rvol=3.0):
    return dict(date=d, symbol=sym, rank=rank, rvol=rvol, of1=of1, of5=of5)


def fs(over, orh=101.0, orl=99.0, of1=None, d=D0):
    """first_signal on a hand-built 5-min frame -> (signal or None, reason or None)."""
    of5 = make_of5(d, over, orh=orh, orl=orl)
    of1 = of1 if of1 is not None else make_of1(d, orh=orh, orl=orl)
    return _res(s1b.first_signal(of1, of5, orh, orl))


def mk_signal(side, bucket_hm, extreme, d=D0):
    """A real signal object from first_signal (orh 101 / orl 99): "short" = upside sweep, "long" = downside."""
    if side == "short":
        over = {bucket_hm: bk(101.0, extreme, 100.6, 100.9, delta=-1.0)}
    else:
        over = {bucket_hm: bk(99.0, 99.4, extreme, 99.2, delta=1.0)}
    sig, reason = fs(over, d=d)
    assert sig is not None, reason
    return sig


ENTRY_S = (101.20, 101.30, 101.00, 101.10)      # short entry bar at 10:05 (signal bucket 10:00, stop 101.81)
ENTRY_L = (98.70, 98.80, 98.60, 98.75)          # long entry bar at 10:35 (signal bucket 10:30, stop 98.29)


def sim_short(bars=None, vwap=None, v0=100.40, bucket="10:00", extreme=101.80, last="15:59", ticks=1, px=101.10,
              entry=ENTRY_S):
    b = {"10:05": entry}
    b.update(bars or {})
    of1 = make_of1(D0, px=px, bars=b, vwap=vwap, v0=v0, last=last)
    sig = mk_signal("short", bucket, extreme)
    return _res(s1b.simulate_trade(of1, sig, slippage_ticks=ticks))


def sim_long(bars=None, vwap=None, v0=99.60, bucket="10:30", extreme=98.30, last="15:59", ticks=1, px=98.75,
             entry=ENTRY_L):
    b = {"10:35": entry}
    b.update(bars or {})
    of1 = make_of1(D0, px=px, bars=b, vwap=vwap, v0=v0, last=last)
    sig = mk_signal("long", bucket, extreme)
    return _res(s1b.simulate_trade(of1, sig, slippage_ticks=ticks))


def short_day(d, sym, rank, orh, bucket, extreme, bars=None, vwap=None, v0=100.0, px=None, last="15:59",
              delta=-500.0, c_off=0.1):
    """A symbol-day with an upside failed breakout in 5-min bucket `bucket` (bucket o = orh, h = extreme,
    l = orh - 0.4, c = orh - c_off, delta)."""
    orl = orh - 2.0
    of5 = make_of5(d, {bucket: bk(orh, extreme, orh - 0.4, orh - c_off, delta=delta)}, orh=orh, orl=orl)
    of1 = make_of1(d, px=orh if px is None else px, bars=bars, vwap=vwap, v0=v0, last=last, orh=orh, orl=orl)
    return sdict(d, sym, rank, of1, of5)


def long_day(d, sym, rank, orl, bucket, extreme, bars=None, vwap=None, v0=100.0, px=None, last="15:59",
             delta=300.0):
    orh = orl + 2.0
    of5 = make_of5(d, {bucket: bk(orl, orl + 0.4, extreme, orl + 0.2, delta=delta)}, orh=orh, orl=orl)
    of1 = make_of1(d, px=orl if px is None else px, bars=bars, vwap=vwap, v0=v0, last=last, orh=orh, orl=orl)
    return sdict(d, sym, rank, of1, of5)


# ==========================================================================================================
# 1. opening_range
# ==========================================================================================================
class OpeningRange(unittest.TestCase):
    def test_complete_range_exact_levels(self):  # D-Q9, API contract
        hi, lo = s1b.opening_range(make_of1(D0, orh=101.0, orl=99.0))
        self.assertAlmostEqual(float(hi), 101.0)
        self.assertAlmostEqual(float(lo), 99.0)

    def test_levels_come_from_the_first_and_the_last_range_minute(self):  # D-Q9 (09:30 ... 09:44, 15 bars)
        bars = {"09:30": (100.0, 100.0, 98.40, 100.0), "09:44": (100.0, 102.25, 100.0, 100.0)}
        hi, lo = s1b.opening_range(make_of1(D0, bars=bars))
        self.assertAlmostEqual(float(hi), 102.25)       # high at 09:44 counts
        self.assertAlmostEqual(float(lo), 98.40)        # low at 09:30 counts

    def test_minutes_from_0945_on_are_not_part_of_the_range(self):  # D-Q9
        bars = {"09:45": (100.0, 150.0, 50.0, 100.0), "10:30": (100.0, 200.0, 10.0, 100.0)}
        hi, lo = s1b.opening_range(make_of1(D0, bars=bars))
        self.assertAlmostEqual(float(hi), 101.0)
        self.assertAlmostEqual(float(lo), 99.0)

    def test_one_minute_without_a_bar_gives_none(self):  # D-Q64 (opening range incomplete)
        for hm in ("09:30", "09:40", "09:44"):
            self.assertIsNone(s1b.opening_range(make_of1(D0, bars={hm: None})), hm)

    def test_a_missing_row_gives_none(self):  # D-Q64: all 15 rows must exist
        of1 = make_of1(D0)
        of1 = of1[of1["minute"] != ts(D0, "09:41")].reset_index(drop=True)
        self.assertIsNone(s1b.opening_range(of1))

    def test_the_extreme_minute_missing_still_gives_none(self):  # D-Q64 (not "range of the bars we have")
        # the minute that carries the high (09:35) has no bar
        self.assertIsNone(s1b.opening_range(make_of1(D0, bars={"09:35": None})))


# ==========================================================================================================
# 2. first_signal
# ==========================================================================================================
class FirstSignal(unittest.TestCase):
    def assertReason(self, reason, expected):
        self.assertEqual(reason, expected)

    def assertSignal(self, sig, side, hm, extreme, stop):
        self.assertIsNotNone(sig)
        self.assertEqual(set(sig), {"side", "bucket", "extreme", "stop"})
        self.assertIsInstance(sig["bucket"], pd.Timestamp)
        self.assertIsNotNone(sig["bucket"].tzinfo)
        self.assertEqual(_g(sig, "side"), side)
        self.assertEqual(pd.Timestamp(_g(sig, "bucket", "signal_bucket")), ts(D0, hm))
        self.assertAlmostEqual(float(_g(sig, "extreme", "sweep_extreme", "sweep")), extreme)
        self.assertAlmostEqual(float(_g(sig, "stop")), stop)

    def test_reason_is_empty_when_a_signal_exists(self):  # S1-R10
        sig, reason = fs({"10:00": bk(101.0, 101.80, 100.6, 100.9, delta=-300.0)})
        self.assertIsNotNone(sig)
        self.assertEqual(reason, "")

    # -- no breakout ---------------------------------------------------------------------------------------
    def test_no_breakout(self):  # D-Q9, API contract
        sig, reason = fs({})
        self.assertIsNone(sig)
        self.assertReason(reason, "no breakout")

    def test_high_equal_to_or_high_is_not_a_breakout(self):  # D-Q9 (h > or_high, strict)
        sig, reason = fs({"10:00": bk(101.0, 101.0, 100.6, 100.9, delta=-1.0)})
        self.assertIsNone(sig)
        self.assertReason(reason, "no breakout")

    def test_low_equal_to_or_low_is_not_a_breakout(self):  # D-Q9 (l < or_low, strict)
        sig, reason = fs({"10:00": bk(99.0, 99.4, 99.0, 99.2, delta=1.0)})
        self.assertIsNone(sig)
        self.assertReason(reason, "no breakout")

    # -- upside --------------------------------------------------------------------------------------------
    def test_upside_divergence_gives_short_with_stop_one_tick_above_the_high(self):  # D-Q9, D-Q10, D-Q12
        sig, _ = fs({"10:00": bk(101.0, 101.80, 100.6, 100.9, delta=-300.0, ar=1.0)})
        self.assertSignal(sig, "short", "10:00", 101.80, 101.81)

    def test_upside_delta_exactly_zero_is_divergence(self):  # D-Q10 (Bar_Delta <= 0)
        sig, _ = fs({"10:00": bk(101.0, 101.80, 100.6, 100.9, delta=0.0, ar=1.0)})
        self.assertSignal(sig, "short", "10:00", 101.80, 101.81)

    def test_upside_absorption_with_ar_exactly_two(self):  # D-Q10, D-Q6 (AR >= 2.0)
        sig, _ = fs({"10:00": bk(101.0, 101.80, 100.6, 100.9, delta=250.0, ar=2.0)})
        self.assertSignal(sig, "short", "10:00", 101.80, 101.81)

    def test_upside_positive_delta_with_ar_below_two_is_no_failure(self):  # D-Q10
        sig, reason = fs({"10:00": bk(101.0, 101.80, 100.6, 100.9, delta=250.0, ar=1.99)})
        self.assertIsNone(sig)
        self.assertReason(reason, "breakout without failure")

    def test_upside_positive_delta_with_ar_nan_is_no_failure(self):  # D-Q10, D-Q42 (NaN AR is not absorption)
        sig, reason = fs({"10:00": bk(101.0, 101.80, 100.6, 100.9, delta=250.0, ar=NAN)})
        self.assertIsNone(sig)
        self.assertReason(reason, "breakout without failure")

    def test_upside_close_equal_to_or_high_passes(self):  # D-Q10 (close <= OR high)
        sig, _ = fs({"10:00": bk(101.0, 101.80, 100.6, 101.0, delta=-1.0)})
        self.assertSignal(sig, "short", "10:00", 101.80, 101.81)

    def test_upside_close_above_or_high_fails(self):  # D-Q10 (back inside the range required in every case)
        sig, reason = fs({"10:00": bk(101.0, 101.80, 100.6, 101.01, delta=-1.0)})
        self.assertIsNone(sig)
        self.assertReason(reason, "breakout without failure")
        sig, _ = fs({"10:00": bk(101.0, 101.80, 100.6, 101.50, delta=300.0, ar=5.0)})     # absorption does not help
        self.assertIsNone(sig)

    def test_upside_wick_counts(self):  # D-Q9 ("the wick counts")
        sig, _ = fs({"10:00": bk(100.5, 103.00, 100.4, 100.6, delta=-5.0)})
        self.assertSignal(sig, "short", "10:00", 103.00, 103.01)

    def test_upside_extreme_is_the_bucket_high(self):  # D-Q12
        sig, _ = fs({"10:05": bk(101.0, 101.37, 100.6, 100.9, delta=-5.0)})
        self.assertAlmostEqual(float(_g(sig, "extreme", "sweep_extreme", "sweep")), 101.37)
        self.assertAlmostEqual(float(_g(sig, "stop")), 101.38)

    # -- downside (mirror) ---------------------------------------------------------------------------------
    def test_downside_divergence_gives_long_with_stop_one_tick_below_the_low(self):  # D-Q9, D-Q10, D-Q12
        sig, _ = fs({"10:00": bk(99.0, 99.4, 98.30, 99.2, delta=300.0, ar=1.0)})
        self.assertSignal(sig, "long", "10:00", 98.30, 98.29)

    def test_downside_delta_exactly_zero_is_divergence(self):  # D-Q10 (Bar_Delta >= 0)
        sig, _ = fs({"10:00": bk(99.0, 99.4, 98.30, 99.2, delta=0.0, ar=1.0)})
        self.assertSignal(sig, "long", "10:00", 98.30, 98.29)

    def test_downside_absorption_with_ar_exactly_two(self):  # D-Q10, D-Q6
        sig, _ = fs({"10:00": bk(99.0, 99.4, 98.30, 99.2, delta=-250.0, ar=2.0)})
        self.assertSignal(sig, "long", "10:00", 98.30, 98.29)

    def test_downside_negative_delta_with_ar_below_two_is_no_failure(self):  # D-Q10
        sig, reason = fs({"10:00": bk(99.0, 99.4, 98.30, 99.2, delta=-250.0, ar=1.99)})
        self.assertIsNone(sig)
        self.assertReason(reason, "breakout without failure")
        sig, _ = fs({"10:00": bk(99.0, 99.4, 98.30, 99.2, delta=-250.0, ar=NAN)})
        self.assertIsNone(sig)

    def test_downside_close_equal_to_or_low_passes_and_below_fails(self):  # D-Q10 (close >= OR low)
        sig, _ = fs({"10:00": bk(99.0, 99.4, 98.30, 99.0, delta=1.0)})
        self.assertSignal(sig, "long", "10:00", 98.30, 98.29)
        sig, reason = fs({"10:00": bk(99.0, 99.4, 98.30, 98.99, delta=1.0)})
        self.assertIsNone(sig)
        self.assertReason(reason, "breakout without failure")

    def test_downside_wick_counts(self):  # D-Q9
        sig, _ = fs({"10:00": bk(99.5, 99.6, 97.00, 99.4, delta=5.0)})
        self.assertSignal(sig, "long", "10:00", 97.00, 96.99)

    # -- one evaluation per side / ordering ---------------------------------------------------------------
    def test_each_side_is_evaluated_on_its_first_breakout_bucket_only(self):  # D-Q9, D-Q14
        # 10:00 is the first upside breakout and fails (close above the range); 10:10 would pass but is ignored
        sig, reason = fs({"10:00": bk(101.0, 101.80, 100.6, 101.50, delta=-1.0),
                          "10:10": bk(101.0, 101.90, 100.6, 100.9, delta=-1.0)})
        self.assertIsNone(sig)
        self.assertReason(reason, "breakout without failure")

    def test_later_side_signal_used_when_the_first_sides_breakout_failed(self):  # D-Q9, D-Q14
        sig, _ = fs({"10:00": bk(101.0, 101.80, 100.6, 101.50, delta=-1.0),         # upside fails
                     "10:20": bk(99.0, 99.4, 98.30, 99.2, delta=10.0)})               # downside passes
        self.assertSignal(sig, "long", "10:20", 98.30, 98.29)

    def test_first_passing_breakout_in_time_is_the_signal(self):  # D-Q14
        sig, _ = fs({"10:00": bk(101.0, 101.80, 100.6, 100.9, delta=-1.0),
                     "10:20": bk(99.0, 99.4, 98.30, 99.2, delta=10.0)})
        self.assertSignal(sig, "short", "10:00", 101.80, 101.81)
        sig, _ = fs({"10:00": bk(99.0, 99.4, 98.30, 99.2, delta=10.0),
                     "10:20": bk(101.0, 101.80, 100.6, 100.9, delta=-1.0)})
        self.assertSignal(sig, "long", "10:00", 98.30, 98.29)

    def test_a_later_bucket_of_the_same_side_is_never_used(self):  # D-Q9 (one evaluation per side)
        sig, _ = fs({"10:00": bk(101.0, 101.80, 100.6, 100.9, delta=-1.0),
                     "10:05": bk(101.0, 102.50, 100.6, 100.9, delta=-1.0)})
        self.assertSignal(sig, "short", "10:00", 101.80, 101.81)

    def test_first_bucket_0945_is_scanned(self):  # D-Q8 (signals from 09:45)
        sig, _ = fs({"09:45": bk(101.0, 101.80, 100.6, 100.9, delta=-1.0)})
        self.assertSignal(sig, "short", "09:45", 101.80, 101.81)

    def test_buckets_before_0945_are_not_scanned(self):  # D-Q8
        sig, reason = fs({"09:40": bk(101.0, 101.80, 100.6, 100.9, delta=-1.0)})
        self.assertIsNone(sig)
        self.assertReason(reason, "no breakout")

    # -- both sides (S1-R1) ---------------------------------------------------------------------------------
    def test_bucket_breaking_both_levels_before_any_signal_gives_both_sides(self):  # D-Q9, S1-R1
        sig, reason = fs({"10:00": bk(100.0, 101.50, 98.50, 100.0, delta=-1.0),
                          "10:20": bk(101.0, 101.80, 100.6, 100.9, delta=-1.0)})      # would pass, but the day is over
        self.assertIsNone(sig)
        self.assertReason(reason, "both sides")

    def test_both_sides_bucket_after_a_failed_first_breakout_still_ends_the_day(self):  # S1-R1 (before any signal)
        sig, reason = fs({"10:00": bk(101.0, 101.80, 100.6, 101.50, delta=-1.0),     # upside fails
                          "10:10": bk(100.0, 101.50, 98.50, 100.0, delta=-1.0),       # both levels
                          "10:20": bk(99.0, 99.4, 98.30, 99.2, delta=10.0)})
        self.assertIsNone(sig)
        self.assertReason(reason, "both sides")

    def test_both_sides_bucket_after_a_signal_does_not_matter(self):  # S1-R1, D-Q14
        sig, _ = fs({"10:00": bk(101.0, 101.80, 100.6, 100.9, delta=-1.0),
                     "10:30": bk(100.0, 101.50, 98.50, 100.0, delta=-1.0)})
        self.assertSignal(sig, "short", "10:00", 101.80, 101.81)

    def test_second_upside_breakout_alone_does_not_end_the_day(self):  # D-Q9, S1-R1
        sig, _ = fs({"10:00": bk(101.0, 101.80, 100.6, 101.50, delta=-1.0),         # upside fails
                     "10:10": bk(101.0, 102.00, 100.6, 100.9, delta=-1.0),           # upside again (ignored)
                     "10:20": bk(99.0, 99.4, 98.30, 99.2, delta=10.0)})
        self.assertSignal(sig, "long", "10:20", 98.30, 98.29)

    # -- buckets without OHLC / time window ----------------------------------------------------------------
    def test_bucket_without_ohlc_cannot_break_out(self):  # D-Q64
        sig, reason = fs({"10:00": bk_none(delta=-300.0, ar=5.0)})
        self.assertIsNone(sig)
        self.assertReason(reason, "no breakout")

    def test_bucket_without_ohlc_is_passed_over_and_a_later_signal_is_found(self):  # D-Q64
        sig, _ = fs({"10:00": bk_none(delta=-300.0), "10:10": bk(101.0, 101.80, 100.6, 100.9, delta=-1.0)})
        self.assertSignal(sig, "short", "10:10", 101.80, 101.81)

    def test_bucket_1125_is_the_last_one_scanned(self):  # D-Q8 (09:45 ... 11:25)
        sig, _ = fs({"11:25": bk(101.0, 101.80, 100.6, 100.9, delta=-1.0)})
        self.assertSignal(sig, "short", "11:25", 101.80, 101.81)

    def test_buckets_after_1125_are_ignored(self):  # D-Q8
        for hm in ("11:30", "11:35", "12:00"):
            sig, reason = fs({hm: bk(101.0, 101.80, 100.6, 100.9, delta=-1.0)})
            self.assertIsNone(sig, hm)
            self.assertReason(reason, "no breakout")

    def test_tick_is_one_cent_on_both_sides(self):  # D-Q12
        s_up, _ = fs({"10:00": bk(101.0, 105.55, 100.6, 100.9, delta=-1.0)})
        self.assertAlmostEqual(float(_g(s_up, "stop")) - float(_g(s_up, "extreme", "sweep_extreme", "sweep")), 0.01)
        s_dn, _ = fs({"10:00": bk(99.0, 99.4, 90.10, 99.2, delta=1.0)})
        self.assertAlmostEqual(float(_g(s_dn, "extreme", "sweep_extreme", "sweep")) - float(_g(s_dn, "stop")), 0.01)


# ==========================================================================================================
# 3. simulate_trade
# ==========================================================================================================
class SimulateTradeEntry(unittest.TestCase):
    """Short unless stated; signal bucket 10:00 (end 10:05), extreme 101.80, stop 101.81, VWAP 100.40."""

    def assertNoTrade(self, res, reason, expected):
        self.assertIsNone(res)
        self.assertEqual(reason, expected)

    def test_entry_at_the_open_of_the_bar_starting_at_the_bucket_end(self):  # D-Q11, D-Q64
        res, _ = sim_short()
        self.assertEqual(pd.Timestamp(_g(res, "entry_time")), ts(D0, "10:05"))
        self.assertAlmostEqual(float(_g(res, "entry_fill")), 101.19)        # open 101.20 - 1 tick (short sells)

    def test_risk_per_share_is_entry_fill_to_stop(self):  # S1-R3, D-Q15
        res, _ = sim_short()
        self.assertAlmostEqual(float(_g(res, "risk_per_share", "risk")), 0.62)    # |101.19 - 101.81|

    def test_long_entry_fill_is_open_plus_one_tick(self):  # D-Q11, D-Q21
        res, _ = sim_long()
        self.assertEqual(pd.Timestamp(_g(res, "entry_time")), ts(D0, "10:35"))
        self.assertAlmostEqual(float(_g(res, "entry_fill")), 98.71)         # open 98.70 + 1 tick (long buys)
        self.assertAlmostEqual(float(_g(res, "risk_per_share", "risk")), 0.42)     # |98.71 - 98.29|

    def test_slippage_ticks_two_moves_the_entry_fill_two_cents(self):  # D-Q21 (2x stress)
        res, _ = sim_short(ticks=2)
        self.assertAlmostEqual(float(_g(res, "entry_fill")), 101.18)
        self.assertAlmostEqual(float(_g(res, "risk_per_share", "risk")), 0.63)     # 101.81 - 101.18
        res, _ = sim_long(ticks=2)
        self.assertAlmostEqual(float(_g(res, "entry_fill")), 98.72)
        self.assertAlmostEqual(float(_g(res, "risk_per_share", "risk")), 0.43)     # 98.72 - 98.29

    def test_first_existing_bar_after_the_bucket_is_the_entry_bar(self):  # D-Q64
        # 10:05 .. 10:06 have no bar; 10:07 is the first existing bar (within 5 minutes of the end 10:05)
        res, _ = sim_short(bars={"10:05": None, "10:06": None, "10:07": (101.25, 101.30, 101.00, 101.10)})
        self.assertEqual(pd.Timestamp(_g(res, "entry_time")), ts(D0, "10:07"))
        self.assertAlmostEqual(float(_g(res, "entry_fill")), 101.24)

    def test_a_bar_exactly_five_minutes_after_the_end_still_qualifies(self):  # D-Q64 (<= end + 5 min)
        gap = {hm: None for hm in ("10:05", "10:06", "10:07", "10:08", "10:09")}
        gap["10:10"] = (101.25, 101.30, 101.00, 101.10)
        res, _ = sim_short(bars=gap)
        self.assertEqual(pd.Timestamp(_g(res, "entry_time")), ts(D0, "10:10"))

    def test_no_bar_within_five_minutes_gives_no_entry_bar(self):  # D-Q64
        gap = {hm: None for hm in ("10:05", "10:06", "10:07", "10:08", "10:09", "10:10")}
        res, reason = sim_short(bars=gap)             # the first existing bar is 10:11 (> end + 5 min)
        self.assertNoTrade(res, reason, "no entry bar")

    def test_bars_before_the_bucket_end_are_not_entry_bars(self):  # D-Q11 (the first bar AFTER the signal bar)
        res, _ = sim_short(bars={"10:04": (101.30, 101.35, 101.25, 101.30)})
        self.assertEqual(pd.Timestamp(_g(res, "entry_time")), ts(D0, "10:05"))

    def test_signal_bucket_1125_enters_at_1130(self):  # D-Q8 (no entries after 11:30)
        res, _ = sim_short(bucket="11:25", bars={"11:30": (101.20, 101.30, 101.00, 101.10)})
        self.assertEqual(pd.Timestamp(_g(res, "entry_time")), ts(D0, "11:30"))

    def test_signal_bucket_1125_without_a_1130_bar_has_no_entry(self):  # D-Q8: 11:31 is after 11:30
        res, reason = sim_short(bucket="11:25", bars={"11:30": None, "11:31": (101.20, 101.30, 101.00, 101.10)})
        self.assertNoTrade(res, reason, "no entry bar")

    # -- skip rules (D-Q11, S1-R2) ----------------------------------------------------------------------------
    def test_short_skipped_when_open_is_at_or_beyond_the_stop(self):  # D-Q11, S1-R2
        for o in (101.81, 101.90):
            res, reason = sim_short(bars={"10:05": (o, o + 0.1, o - 0.1, o)})
            self.assertNoTrade(res, reason, "entry beyond stop")

    def test_short_taken_when_open_is_just_below_the_stop(self):  # D-Q11
        res, _ = sim_short(bars={"10:05": (101.80, 101.80, 101.50, 101.60)})
        self.assertIsNotNone(res)
        self.assertAlmostEqual(float(_g(res, "entry_fill")), 101.79)

    def test_short_skipped_when_open_is_at_or_below_previous_rows_vwap(self):  # D-Q11, S1-R2
        for o in (100.40, 100.39, 99.00):
            res, reason = sim_short(bars={"10:05": (o, o + 0.1, o - 0.1, o)})
            self.assertNoTrade(res, reason, "entry at or past vwap")

    def test_short_taken_when_open_is_just_above_the_previous_rows_vwap(self):  # D-Q11
        res, _ = sim_short(bars={"10:05": (100.41, 100.45, 100.40, 100.42)})
        self.assertIsNotNone(res)
        self.assertAlmostEqual(float(_g(res, "entry_fill")), 100.40)

    def test_skip_rule_uses_the_previous_rows_vwap_not_the_entry_rows(self):  # S1-R2
        # vwap as of the end of 10:04 is 100.40; the entry row's own vwap (end of 10:05) is 101.50 (above the open)
        res, _ = sim_short(vwap={"10:05": 101.50})
        self.assertIsNotNone(res)         # open 101.20 > 100.40 (previous row), although < 101.50

    def test_skip_rule_is_tested_on_the_raw_open_not_the_slipped_fill(self):  # S1-R2
        # open 100.41: slipped fill 100.40 would equal the vwap, but the raw open is above it -> trade
        res, _ = sim_short(bars={"10:05": (100.41, 100.45, 100.40, 100.42)}, ticks=1)
        self.assertIsNotNone(res)
        # open 101.81 = stop: skipped even with... (raw open at the stop)
        res, reason = sim_short(bars={"10:05": (101.81, 101.90, 101.70, 101.80)})
        self.assertNoTrade(res, reason, "entry beyond stop")

    def test_long_skipped_when_open_is_at_or_below_the_stop(self):  # D-Q11, S1-R2 (mirror)
        for o in (98.28, 98.20):                  # (open == stop is not tested: 98.30 - 0.01 is not exact in float)
            res, reason = sim_long(bars={"10:35": (o, o + 0.1, o - 0.1, o)})
            self.assertNoTrade(res, reason, "entry beyond stop")
        res, reason = sim_long(extreme=98.29, bars={"10:35": (98.28, 98.38, 98.18, 98.28)})   # stop 98.28 exactly
        self.assertNoTrade(res, reason, "entry beyond stop")

    def test_long_skipped_when_open_is_at_or_above_previous_rows_vwap(self):  # D-Q11, S1-R2 (mirror)
        for o in (99.60, 99.61, 100.50):
            res, reason = sim_long(bars={"10:35": (o, o + 0.1, o - 0.1, o)})
            self.assertNoTrade(res, reason, "entry at or past vwap")

    def test_long_taken_between_stop_and_vwap(self):  # D-Q11
        res, _ = sim_long(bars={"10:35": (99.59, 99.60, 99.50, 99.55)})
        self.assertIsNotNone(res)
        self.assertAlmostEqual(float(_g(res, "entry_fill")), 99.60)


class SimulateTradeExits(unittest.TestCase):
    """Short: stop 101.81 (extreme 101.80), VWAP 100.40 (target threshold 100.40 - 0.01 = 100.39).
    Long : stop 98.29 (extreme 98.30), VWAP 99.60."""

    def assertExit(self, res, hm, fill, reason):
        self.assertIsNotNone(res)
        self.assertEqual(pd.Timestamp(_g(res, "exit_time")), ts(D0, hm))
        self.assertAlmostEqual(float(_g(res, "exit_fill")), fill)
        self.assertEqual(_g(res, "exit_reason"), reason)

    # -- stop ----------------------------------------------------------------------------------------------
    def test_short_stop_filled_at_the_stop_plus_one_tick(self):  # D-Q12 (max(stop, open) + tick)
        res, _ = sim_short(bars={"10:08": (101.30, 101.90, 101.20, 101.80)})
        self.assertExit(res, "10:08", 101.82, "stop")           # max(101.81, 101.30) + 0.01

    def test_short_gap_stop_filled_at_the_open_plus_one_tick(self):  # D-Q12 (worse of stop and open)
        res, _ = sim_short(bars={"10:07": (102.00, 102.10, 101.95, 102.05)})
        self.assertExit(res, "10:07", 102.01, "stop")           # max(101.81, 102.00) + 0.01

    def test_short_stop_triggers_when_high_equals_the_stop(self):  # D-Q12 (high >= stop)
        res, _ = sim_short(bars={"10:08": (101.30, 101.81, 101.20, 101.50)})
        self.assertExit(res, "10:08", 101.82, "stop")

    def test_short_high_one_cent_below_the_stop_does_not_trigger(self):  # D-Q12
        res, _ = sim_short(bars={"10:08": (101.30, 101.80, 101.20, 101.50)})
        self.assertEqual(_g(res, "exit_reason"), "close")

    def test_stop_is_active_in_the_entry_bar_itself(self):  # D-Q65
        res, _ = sim_short(entry=(101.20, 101.85, 101.00, 101.10))
        self.assertExit(res, "10:05", 101.82, "stop")           # max(101.81, 101.20) + 0.01

    def test_target_is_not_checked_in_the_entry_bar(self):  # D-Q13, D-Q65 (from the bar AFTER entry)
        res, _ = sim_short(entry=(101.20, 101.30, 100.00, 101.10))      # low far below vwap - tick
        self.assertEqual(_g(res, "exit_reason"), "close")

    def test_slippage_two_ticks_on_a_stop(self):  # D-Q21
        res, _ = sim_short(bars={"10:08": (101.30, 101.90, 101.20, 101.80)}, ticks=2)
        self.assertExit(res, "10:08", 101.83, "stop")           # 101.81 + 0.02

    def test_long_stop_filled_at_the_stop_minus_one_tick(self):  # D-Q12 mirror (min(stop, open) - tick)
        res, _ = sim_long(bars={"10:40": (98.60, 98.65, 98.20, 98.30)})
        self.assertExit(res, "10:40", 98.28, "stop")            # min(98.29, 98.60) - 0.01

    def test_long_gap_stop_filled_at_the_open_minus_one_tick(self):  # D-Q12 mirror
        res, _ = sim_long(bars={"10:40": (98.00, 98.10, 97.90, 98.05)})
        self.assertExit(res, "10:40", 97.99, "stop")            # min(98.29, 98.00) - 0.01

    def test_long_stop_triggers_when_low_equals_the_stop(self):  # D-Q12 mirror (low <= stop)
        # extreme 98.29 -> stop 98.28 (exactly representable as the literal); low 98.28 triggers
        res, _ = sim_long(extreme=98.29, bars={"10:40": (98.60, 98.65, 98.28, 98.30)})
        self.assertExit(res, "10:40", 98.27, "stop")            # min(98.28, 98.60) - 0.01

    def test_long_stop_in_the_entry_bar(self):  # D-Q65
        res, _ = sim_long(entry=(98.70, 98.80, 98.20, 98.30))
        self.assertExit(res, "10:35", 98.28, "stop")

    # -- target --------------------------------------------------------------------------------------------
    def test_short_target_filled_at_previous_vwap_plus_one_tick(self):  # D-Q13
        res, _ = sim_short(bars={"10:12": (101.10, 101.10, 100.30, 100.50)})
        self.assertExit(res, "10:12", 100.41, "target")         # vwap 100.40 + 0.01

    def test_short_target_needs_a_trade_through_of_one_tick(self):  # D-Q13 (low < vwap - 0.01, strict)
        res, _ = sim_short(bars={"10:12": (101.10, 101.10, 100.39, 100.50)})       # low = vwap - tick: no
        self.assertEqual(_g(res, "exit_reason"), "close")
        res, _ = sim_short(bars={"10:12": (101.10, 101.10, 100.40, 100.50)})       # low = vwap: no
        self.assertEqual(_g(res, "exit_reason"), "close")
        res, _ = sim_short(bars={"10:12": (101.10, 101.10, 100.38, 100.50)})       # low = vwap - 2 ticks: yes
        self.assertExit(res, "10:12", 100.41, "target")

    def test_short_target_uses_the_previous_rows_vwap(self):  # D-Q13 ("VWAP through the previous bar")
        # vwap as of the end of 10:09 is 100.40, as of the end of 10:10 it is 100.00; the 10:10 bar (low 100.20)
        # is judged against 100.40 - 0.01 -> target at 100.40 + 0.01 (not against its own 100.00)
        res, _ = sim_short(bars={"10:10": (101.10, 101.10, 100.20, 100.50)}, vwap={"10:10": 100.00})
        self.assertExit(res, "10:10", 100.41, "target")

    def test_short_target_not_triggered_by_a_falling_current_vwap(self):  # D-Q13
        # previous row's vwap 99.00 -> threshold 98.99 ; low 100.20 is far above it although current vwap would be 101
        res, _ = sim_short(bars={"10:10": (101.10, 101.10, 100.20, 100.50)}, vwap={"10:10": 101.00, "10:09": 99.00},
                           v0=99.00)
        self.assertEqual(_g(res, "exit_reason"), "close")

    def test_short_target_in_the_bar_after_entry(self):  # D-Q13, D-Q65
        res, _ = sim_short(bars={"10:06": (101.10, 101.10, 100.30, 100.50)})
        self.assertExit(res, "10:06", 100.41, "target")

    def test_long_target_filled_at_previous_vwap_minus_one_tick(self):  # D-Q13 mirror
        res, _ = sim_long(bars={"10:45": (98.80, 99.80, 98.70, 99.70)})
        self.assertExit(res, "10:45", 99.59, "target")          # high 99.80 > 99.61 ; fill 99.60 - 0.01

    def test_long_target_needs_a_trade_through(self):  # D-Q13 mirror (high > vwap + 0.01)
        res, _ = sim_long(bars={"10:45": (98.80, 99.60, 98.70, 99.50)})            # high = vwap: no
        self.assertEqual(_g(res, "exit_reason"), "close")

    def test_slippage_two_ticks_on_a_target(self):  # D-Q21
        res, _ = sim_short(bars={"10:12": (101.10, 101.10, 100.30, 100.50)}, ticks=2)
        self.assertExit(res, "10:12", 100.42, "target")         # 100.40 + 0.02
        res, _ = sim_long(bars={"10:45": (98.80, 99.80, 98.70, 99.70)}, ticks=2)
        self.assertExit(res, "10:45", 99.58, "target")

    # -- same bar -------------------------------------------------------------------------------------------
    def test_same_bar_stop_and_target_gives_the_stop(self):  # D-Q12
        res, _ = sim_short(bars={"10:09": (101.00, 101.95, 100.00, 100.50)})
        self.assertExit(res, "10:09", 101.82, "stop")           # max(101.81, 101.00) + 0.01
        res, _ = sim_long(bars={"10:40": (99.00, 100.00, 98.00, 99.00)})
        self.assertExit(res, "10:40", 98.28, "stop")            # min(98.29, 99.00) - 0.01

    # -- rows without OHLC ----------------------------------------------------------------------------------
    def test_rows_without_ohlc_are_skipped(self):  # API contract
        res, _ = sim_short(bars={"10:06": None, "10:07": None, "10:08": (101.30, 101.90, 101.20, 101.80)})
        self.assertExit(res, "10:08", 101.82, "stop")

    def test_target_after_a_barless_row_uses_the_carried_vwap(self):  # D-Q13 / D-Q41 (vwap carried over no-bar rows)
        res, _ = sim_short(bars={"10:06": None, "10:07": (101.10, 101.10, 100.30, 100.50)})
        self.assertExit(res, "10:07", 100.41, "target")

    # -- close ----------------------------------------------------------------------------------------------
    def test_close_exit_at_the_last_regular_bar(self):  # D-Q13
        res, _ = sim_short(bars={"15:59": (101.05, 101.08, 100.95, 101.00)})
        self.assertExit(res, "15:59", 101.01, "close")          # short buys back at close + tick
        res, _ = sim_long(bars={"15:59": (98.80, 98.95, 98.75, 98.90)})
        self.assertExit(res, "15:59", 98.89, "close")           # long sells at close - tick

    def test_close_exit_slippage_two_ticks(self):  # D-Q21
        res, _ = sim_short(bars={"15:59": (101.05, 101.08, 100.95, 101.00)}, ticks=2)
        self.assertExit(res, "15:59", 101.02, "close")
        res, _ = sim_long(bars={"15:59": (98.80, 98.95, 98.75, 98.90)}, ticks=2)
        self.assertExit(res, "15:59", 98.88, "close")

    def test_close_exit_on_an_early_close_day_is_at_1259(self):  # D-Q13 (real early-close day 2025-11-28)
        self.assertEqual(calendar_nyse.load_calendar()[date(2025, 11, 28)], "early_close_1300")
        d = date(2025, 11, 28)
        of1 = make_of1(d, px=101.10, bars={"10:05": ENTRY_S, "12:59": (101.05, 101.06, 100.95, 101.00)},
                       v0=100.40, last="12:59")
        sig = mk_signal("short", "10:00", 101.80, d=d)
        res, _ = _res(s1b.simulate_trade(of1, sig))
        self.assertEqual(pd.Timestamp(_g(res, "exit_time")), ts(d, "12:59"))
        self.assertAlmostEqual(float(_g(res, "exit_fill")), 101.01)
        self.assertEqual(_g(res, "exit_reason"), "close")

    def test_barless_last_row_exits_at_the_last_row_with_ohlc(self):  # S1-R8 (D-Q13 last regular bar)
        res, _ = sim_short(bars={"15:59": None, "15:58": (101.05, 101.08, 100.95, 101.00)})
        self.assertExit(res, "15:58", 101.01, "close")          # that row's close 101.00 + 1 tick
        res, _ = sim_short(bars={"15:59": None, "15:58": None})  # 15:57 is flat at 101.10
        self.assertExit(res, "15:57", 101.11, "close")
        res, _ = sim_long(bars={"15:59": None, "15:58": (98.80, 98.95, 98.75, 98.90)}, ticks=2)
        self.assertExit(res, "15:58", 98.88, "close")           # 98.90 - 2 ticks

    def test_barless_last_row_on_an_early_close_day(self):  # S1-R8 (12:59)
        d = date(2025, 11, 28)
        of1 = make_of1(d, px=101.10, bars={"10:05": ENTRY_S, "12:58": (101.05, 101.06, 100.95, 101.00), "12:59": None},
                       v0=100.40, last="12:59")
        res, _ = _res(s1b.simulate_trade(of1, mk_signal("short", "10:00", 101.80, d=d)))
        self.assertEqual(pd.Timestamp(res["exit_time"]), ts(d, "12:58"))
        self.assertAlmostEqual(res["exit_fill"], 101.01)
        self.assertEqual(res["exit_reason"], "close")

    # -- causality -------------------------------------------------------------------------------------------
    def test_bars_after_the_exit_do_not_change_the_trade(self):  # API contract / causality
        base = {"10:12": (101.10, 101.10, 100.30, 100.50)}
        r0, _ = sim_short(bars=base)
        wild = dict(base)
        for m in range(_mm("10:13"), _mm("15:59") + 1):
            wild[_hm(m)] = (500.0, 900.0, 1.0, 400.0)
        r1, _ = sim_short(bars=wild, vwap={"10:13": 1.0})
        for name in ("entry_time", "entry_fill", "exit_time", "exit_fill", "exit_reason"):
            self.assertEqual(_g(r0, name), _g(r1, name), name)

    def test_inputs_are_not_modified(self):  # purity
        of1 = make_of1(D0, px=101.10, bars={"10:05": ENTRY_S}, v0=100.40)
        sig = mk_signal("short", "10:00", 101.80)
        before = of1.copy()
        s1b.simulate_trade(of1, sig)
        pd.testing.assert_frame_equal(before, of1)


# ==========================================================================================================
# 4. run
# ==========================================================================================================
def scn_a(d, sym="AAA", rank=1, bars_extra=None):
    """Scenario A: upside failed breakout in bucket 10:00 (stop 101.81), entry 10:05 at open 101.20 (fill 101.19),
    VWAP 100.40, price 101.10 until the 10:12 bar (low 100.30 < 100.39) -> target at 100.41."""
    bars = {"10:05": ENTRY_S, "10:12": (101.10, 101.10, 100.30, 100.50)}
    bars.update(bars_extra or {})
    return short_day(d, sym, rank, 101.0, "10:00", 101.80, bars=bars, v0=100.40, px=101.10)


class RunScenarioA(unittest.TestCase):
    """2025-04-01 (SEC 27.80 per $1M, TAF 0.000166). Hand arithmetic:
      risk = 101.81 - 101.19 = 0.62 ; shares = floor(0.01 x 25000 / 0.62) = floor(403.23) = 403 ; cap 4E = 100,000:
      403 x 101.19 = 40,779.57 (no cut) ; exit 100.40 + 0.01 = 100.41 (10:12)
      gross = 403 x (101.19 - 100.41) = 403 x 0.78 = 314.34
      commission = 2 x max(0.35, 0.0035 x 403 = 1.4105) = 2.821
      SEC (SELL leg = entry) = 40,779.57 x 27.80 / 1e6 = 1.133672046 ; TAF = 0.000166 x 403 = 0.066898
      net = 314.34 - 2.821 - 1.133672046 - 0.066898 = 310.318429954"""

    @classmethod
    def setUpClass(cls):
        cls.daily, cls.trades, cls.skipped = s1b.run([scn_a(D0)], D0, D0)

    def test_output_columns(self):  # API contract
        self.assertEqual(list(self.daily.columns), DAILY_COLS)
        self.assertEqual(list(self.trades.columns), TRADE_COLS)
        self.assertEqual(list(self.skipped.columns), SKIPPED_COLS)

    def test_one_short_trade(self):  # D-Q14
        self.assertEqual(len(self.trades), 1)
        t = self.trades.iloc[0]
        self.assertEqual(_d(t["date"]), D0)
        self.assertEqual(t["symbol"], "AAA")
        self.assertEqual(t["side"], "short")
        self.assertEqual(int(t["rank"]), 1)

    def test_times_prices_and_reason(self):  # D-Q11, D-Q12, D-Q13
        t = self.trades.iloc[0]
        self.assertEqual(pd.Timestamp(t["signal_bucket"]), ts(D0, "10:00"))
        self.assertEqual(pd.Timestamp(t["entry_time"]), ts(D0, "10:05"))
        self.assertAlmostEqual(float(t["entry_fill"]), 101.19)
        self.assertAlmostEqual(float(t["stop"]), 101.81)
        self.assertEqual(pd.Timestamp(t["exit_time"]), ts(D0, "10:12"))
        self.assertAlmostEqual(float(t["exit_fill"]), 100.41)
        self.assertEqual(t["exit_reason"], "target")

    def test_sizing_from_risk(self):  # D-Q15, S1-R3
        self.assertEqual(int(self.trades.iloc[0]["shares"]), 403)

    def test_gross_and_costs(self):  # D-Q30, D-Q21
        t = self.trades.iloc[0]
        self.assertAlmostEqual(float(t["gross_pnl"]), 314.34, places=6)
        self.assertAlmostEqual(float(t["commission"]), 2.821, places=9)
        self.assertAlmostEqual(float(t["sec_fee"]), 1.133672046, places=9)
        self.assertAlmostEqual(float(t["taf_fee"]), 0.066898, places=9)
        self.assertAlmostEqual(float(t["net_pnl"]), 310.318429954, places=6)

    def test_daily_row(self):  # D-Q66
        self.assertEqual(len(self.daily), 1)
        r = self.daily.iloc[0]
        self.assertAlmostEqual(float(r["E_open"]), 25000.0)
        self.assertAlmostEqual(float(r["day_pnl"]), 310.318429954, places=6)
        self.assertAlmostEqual(float(r["E_close"]), 25310.318429954, places=6)

    def test_nothing_skipped(self):  # API contract
        self.assertEqual(len(self.skipped), 0)

    def test_r_multiple_short(self):  # S1-R6: (entry_fill - exit_fill) / risk, before costs, risk = |entry - stop|
        # (101.19 - 100.41) / 0.62 = 0.78 / 0.62 = 1.258064516...
        self.assertAlmostEqual(float(self.trades.iloc[0]["r_multiple"]), 0.78 / 0.62, places=9)

    def test_slippage_two_ticks(self):  # D-Q21 (2x stress), S1-R3
        # entry 101.18, exit 100.40 + 0.02 = 100.42 ; risk 101.81 - 101.18 = 0.63 -> floor(250 / 0.63) = 396
        # gross = 396 x (101.18 - 100.42) = 396 x 0.76 = 300.96 ; commission = 2 x max(0.35, 1.386) = 2.772
        # SEC = 101.18 x 396 = 40,067.28 x 27.80 / 1e6 = 1.113870384 ; TAF = 0.000166 x 396 = 0.065736
        # net = 300.96 - 2.772 - 1.113870384 - 0.065736 = 297.008393616
        _, tr, _ = s1b.run([scn_a(D0)], D0, D0, slippage_ticks=2)
        t = tr.iloc[0]
        self.assertAlmostEqual(float(t["r_multiple"]), 0.76 / 0.63, places=9)    # S1-R6: (101.18 - 100.42) / 0.63
        self.assertAlmostEqual(float(t["entry_fill"]), 101.18)
        self.assertAlmostEqual(float(t["exit_fill"]), 100.42)
        self.assertEqual(int(t["shares"]), 396)
        self.assertAlmostEqual(float(t["gross_pnl"]), 300.96, places=6)
        self.assertAlmostEqual(float(t["commission"]), 2.772, places=9)
        self.assertAlmostEqual(float(t["sec_fee"]), 1.113870384, places=9)
        self.assertAlmostEqual(float(t["taf_fee"]), 0.065736, places=9)
        self.assertAlmostEqual(float(t["net_pnl"]), 297.008393616, places=6)


class RunOtherFeeRegimes(unittest.TestCase):
    def test_long_close_exit_in_the_2025_06_sec_zero_regime(self):  # D-Q30, D-Q12 mirror
        # 2025-06-16: SEC 0.00, TAF 0.000166. Downside breakout bucket 10:30 (low 98.30, stop 98.29), entry 10:35 open
        # 98.70 -> fill 98.71, risk 0.42, shares floor(250 / 0.42) = 595, cap 98.71 x 595 = 58,732.45 < 100,000 ;
        # exit 15:59 close 98.90 - 0.01 = 98.89 ; gross = 595 x 0.18 = 107.10 ; commission 2 x 2.0825 = 4.165 ;
        # SEC 0 (rate 0.00) ; TAF 0.000166 x 595 = 0.09877 ; net = 107.10 - 4.165 - 0 - 0.09877 = 102.83623
        d = date(2025, 6, 16)
        day = long_day(d, "BBB", 1, 99.0, "10:30", 98.30, px=98.75, v0=99.60,
                       bars={"10:35": ENTRY_L, "15:59": (98.80, 98.95, 98.75, 98.90)})
        daily, trades, _ = s1b.run([day], d, d)
        t = trades.iloc[0]
        self.assertEqual(t["side"], "long")
        self.assertEqual(int(t["shares"]), 595)
        self.assertAlmostEqual(float(t["entry_fill"]), 98.71)
        self.assertAlmostEqual(float(t["stop"]), 98.29)
        self.assertEqual(pd.Timestamp(t["exit_time"]), ts(d, "15:59"))
        self.assertAlmostEqual(float(t["exit_fill"]), 98.89)
        self.assertEqual(t["exit_reason"], "close")
        self.assertAlmostEqual(float(t["gross_pnl"]), 107.10, places=6)
        self.assertAlmostEqual(float(t["commission"]), 4.165, places=9)
        self.assertEqual(float(t["sec_fee"]), 0.0)
        self.assertAlmostEqual(float(t["taf_fee"]), 0.09877, places=9)
        self.assertAlmostEqual(float(t["net_pnl"]), 102.83623, places=6)
        self.assertAlmostEqual(float(t["r_multiple"]), 0.18 / 0.42, places=9)    # S1-R6 long: (98.89 - 98.71) / 0.42
        self.assertAlmostEqual(float(daily["E_close"].iloc[0]), 25102.83623, places=6)

    def test_short_stopped_in_the_entry_bar_at_1130_in_the_2026_regime(self):  # D-Q65, D-Q8, D-Q30
        # 2026-04-07: SEC 20.60, TAF 0.000195 (cap 9.79). Upside bucket 11:25 (high 102.30, stop 102.31, delta 0),
        # entry bar 11:30 open 101.50 -> fill 101.49 ; its high 102.40 >= stop -> stopped in that bar at
        # max(102.31, 101.50) + 0.01 = 102.32. risk 102.31 - 101.49 = 0.82 ; shares floor(250 / 0.82) = 304 ;
        # gross = 304 x (101.49 - 102.32) = -252.32 ; commission 2 x max(0.35, 1.064) = 2.128 ;
        # SEC (entry sell) = 101.49 x 304 = 30,852.96 x 20.60 / 1e6 = 0.635570976 ; TAF 0.000195 x 304 = 0.05928 ;
        # net = -252.32 - 2.128 - 0.635570976 - 0.05928 = -255.142850976
        d = date(2026, 4, 7)
        day = short_day(d, "ZZZ", 1, 101.0, "11:25", 102.30, px=101.0, v0=100.40, delta=0.0,
                        bars={"11:30": (101.50, 102.40, 101.40, 101.60)})
        daily, trades, _ = s1b.run([day], d, d)
        t = trades.iloc[0]
        self.assertEqual(pd.Timestamp(t["entry_time"]), ts(d, "11:30"))
        self.assertAlmostEqual(float(t["entry_fill"]), 101.49)
        self.assertEqual(pd.Timestamp(t["exit_time"]), ts(d, "11:30"))
        self.assertAlmostEqual(float(t["exit_fill"]), 102.32)
        self.assertEqual(t["exit_reason"], "stop")
        self.assertEqual(int(t["shares"]), 304)
        self.assertAlmostEqual(float(t["gross_pnl"]), -252.32, places=6)
        self.assertAlmostEqual(float(t["commission"]), 2.128, places=9)
        self.assertAlmostEqual(float(t["sec_fee"]), 0.635570976, places=9)
        self.assertAlmostEqual(float(t["taf_fee"]), 0.05928, places=9)
        self.assertAlmostEqual(float(t["net_pnl"]), -255.142850976, places=6)
        self.assertAlmostEqual(float(t["r_multiple"]), -0.83 / 0.82, places=9)   # S1-R6 short: (101.49 - 102.32) / 0.82
        self.assertAlmostEqual(float(daily["E_close"].iloc[0]), 25000.0 - 255.142850976, places=6)

    def test_early_close_day_exits_at_1259(self):  # D-Q13 (real early-close day 2025-11-28; SEC 0.00, TAF 0.000166)
        # scenario A prices, no target/stop hit ; last bar 12:59 close 101.00 -> short exit 101.01
        # shares 403 ; gross = 403 x (101.19 - 101.01) = 72.54 ; commission 2.821 ; SEC 0 ; TAF 0.066898 ;
        # net = 72.54 - 2.821 - 0.066898 = 69.652102
        d = date(2025, 11, 28)
        day = short_day(d, "EC", 1, 101.0, "10:00", 101.80, px=101.10, v0=100.40, last="12:59",
                        bars={"10:05": ENTRY_S, "12:59": (101.05, 101.06, 100.95, 101.00)})
        daily, trades, _ = s1b.run([day], d, d)
        t = trades.iloc[0]
        self.assertEqual(pd.Timestamp(t["exit_time"]), ts(d, "12:59"))
        self.assertAlmostEqual(float(t["exit_fill"]), 101.01)
        self.assertEqual(t["exit_reason"], "close")
        self.assertEqual(int(t["shares"]), 403)
        self.assertAlmostEqual(float(t["gross_pnl"]), 72.54, places=6)
        self.assertEqual(float(t["sec_fee"]), 0.0)
        self.assertAlmostEqual(float(t["net_pnl"]), 69.652102, places=6)

    def test_taf_per_trade_cap(self):  # D-Q30 (TAF cap 9.79 in 2026)
        # scenario A prices on 2026-04-07 with capital 4,000,000 : shares floor(0.01 x 4e6 / 0.62) = 64,516 ;
        # cap 4E = 16e6 -> 64,516 x 101.19 = 6.53e6 fine ; TAF = min(0.000195 x 64,516 = 12.58, 9.79) = 9.79
        # gross = 64,516 x 0.78 = 50,322.48 ; commission = 2 x 0.0035 x 64,516 = 451.612 ;
        # SEC = 101.19 x 64,516 = 6,528,374.04 x 20.60 / 1e6 = 134.484505224 ;
        # net = 50,322.48 - 451.612 - 134.484505224 - 9.79 = 49,726.593494776
        d = date(2026, 4, 7)
        _, tr, _ = s1b.run([scn_a(d)], d, d, capital=4_000_000.0)
        t = tr.iloc[0]
        self.assertEqual(int(t["shares"]), 64516)
        self.assertAlmostEqual(float(t["commission"]), 451.612, places=6)
        self.assertAlmostEqual(float(t["sec_fee"]), 134.484505224, places=6)
        self.assertAlmostEqual(float(t["taf_fee"]), 9.79, places=9)
        self.assertAlmostEqual(float(t["net_pnl"]), 49726.593494776, places=4)

    def test_two_regimes_in_one_run(self):  # D-Q30 (rates by trade date)
        d1, d2 = date(2025, 4, 1), date(2025, 6, 16)       # SEC 27.80 vs 0.00 (both TAF 0.000166)
        daily, trades, _ = s1b.run([scn_a(d1), scn_a(d2)], d1, d2)
        self.assertAlmostEqual(float(_trade(trades, d1, "AAA")["sec_fee"]), 1.133672046, places=9)
        self.assertEqual(float(_trade(trades, d2, "AAA")["sec_fee"]), 0.0)


class RunEquityChain(unittest.TestCase):
    """2025-04-01 .. 04-04: scenario A on 04-01 and 04-03, nothing on 04-02 and 04-04.
    Day 3: E_open = 25,310.318429954 -> 0.01 x E = 253.10318429954 / 0.62 = 408.23 -> 408 shares ;
      gross = 408 x 0.78 = 318.24 ; commission 2 x 1.428 = 2.856 ; SEC = 101.19 x 408 = 41,285.52 x 27.80 / 1e6 =
      1.147737456 ; TAF = 0.000166 x 408 = 0.067728 ; net = 318.24 - 2.856 - 1.147737456 - 0.067728 = 314.168534544"""

    @classmethod
    def setUpClass(cls):
        cls.d = [date(2025, 4, x) for x in (1, 2, 3, 4)]
        days = [scn_a(cls.d[0]), scn_a(cls.d[2])]
        cls.daily, cls.trades, cls.skipped = s1b.run(days, cls.d[0], cls.d[3])

    def test_every_trading_day_is_a_row(self):  # D-Q66, API contract
        self.assertEqual([_d(x) for x in self.daily["date"]], self.d)

    def test_equity_chaining(self):  # D-Q66 / API contract (E_open = previous E_close, first = capital)
        e1 = 25000.0 + 310.318429954
        e3 = e1 + 314.168534544
        opens = [25000.0, e1, e1, e3]
        pnls = [310.318429954, 0.0, 314.168534544, 0.0]
        closes = [e1, e1, e3, e3]
        for i in range(4):
            self.assertAlmostEqual(float(self.daily["E_open"].iloc[i]), opens[i], places=6)
            self.assertAlmostEqual(float(self.daily["day_pnl"].iloc[i]), pnls[i], places=6)
            self.assertAlmostEqual(float(self.daily["E_close"].iloc[i]), closes[i], places=6)

    def test_second_trade_is_sized_from_the_compounded_equity(self):  # D-Q15
        t = _trade(self.trades, self.d[2], "AAA")
        self.assertEqual(int(t["shares"]), 408)
        self.assertAlmostEqual(float(t["gross_pnl"]), 318.24, places=6)
        self.assertAlmostEqual(float(t["commission"]), 2.856, places=9)
        self.assertAlmostEqual(float(t["sec_fee"]), 1.147737456, places=9)
        self.assertAlmostEqual(float(t["taf_fee"]), 0.067728, places=9)
        self.assertAlmostEqual(float(t["net_pnl"]), 314.168534544, places=6)

    def test_no_trade_days_have_zero_pnl(self):  # D-Q66
        for i in (1, 3):
            self.assertEqual(float(self.daily["day_pnl"].iloc[i]), 0.0)

    def test_metrics_wiring(self):  # D-Q66, API contract (feeds ofl.metrics unchanged)
        m = metrics.compute_metrics(self.daily, self.trades)
        self.assertEqual(m["n_trades"], 2)
        self.assertEqual(m["n_days"], 4)
        self.assertEqual(m["by_side"]["short"]["trades"], 2)
        self.assertEqual(m["by_side"]["long"]["trades"], 0)
        self.assertAlmostEqual(m["end_equity"], 25000.0 + 310.318429954 + 314.168534544, places=6)
        self.assertEqual(metrics.evaluate_criteria(m)["verdict"], "FAIL")      # 2 trades < 200

    def test_days_outside_start_end_are_ignored(self):  # API contract ([start, end])
        before = date(2025, 3, 31)
        daily, trades, _ = s1b.run([scn_a(before), scn_a(self.d[0])], self.d[0], self.d[0])
        self.assertEqual(len(trades), 1)
        self.assertEqual(_d(trades.iloc[0]["date"]), self.d[0])
        self.assertEqual(len(daily), 1)

    def test_holidays_are_not_rows(self):  # API contract (NYSE trading days only)
        a, b = date(2025, 4, 17), date(2025, 4, 21)        # 04-18 Good Friday (holiday), 04-19/20 weekend
        daily, trades, _ = s1b.run([], a, b)
        self.assertEqual([_d(x) for x in daily["date"]], [a, b])
        self.assertEqual(list(daily["E_close"]), [25000.0, 25000.0])
        self.assertEqual(len(trades), 0)
        self.assertEqual(list(trades.columns), TRADE_COLS)


class RunSkips(unittest.TestCase):
    """Every symbol-day without a trade is listed with its reason (date, symbol, reason)."""

    @classmethod
    def setUpClass(cls):
        d = date(2025, 4, 9)
        cls.d = d
        orh, orl = 101.0, 99.0
        days = []
        days.append(sdict(d, "ORX", 1, make_of1(d, bars={"09:40": None}), make_of5(d)))
        days.append(sdict(d, "NOB", 2, make_of1(d), make_of5(d)))
        days.append(sdict(d, "NOF", 3, make_of1(d), make_of5(d, {"10:00": bk(101.0, 101.80, 100.6, 101.50, -1.0)})))
        days.append(sdict(d, "BOTH", 4, make_of1(d), make_of5(d, {"10:00": bk(100.0, 101.50, 98.50, 100.0, -1.0)})))
        gap = {hm: None for hm in ("10:05", "10:06", "10:07", "10:08", "10:09", "10:10")}
        days.append(sdict(d, "NOE", 5, make_of1(d, px=101.10, bars=gap, v0=100.40),
                          make_of5(d, {"10:00": bk(101.0, 101.80, 100.6, 100.9, -1.0)})))
        days.append(sdict(d, "SKP", 6, make_of1(d, px=101.10, v0=100.40, bars={"10:05": (102.00, 102.10, 101.95, 102.05)}),
                          make_of5(d, {"10:00": bk(101.0, 101.80, 100.6, 100.9, -1.0)})))
        cls.daily, cls.trades, cls.skipped = s1b.run(days, d, d)
        cls.sk = {s: r for _, s, r in _skipped(cls.skipped)}

    def test_no_trades(self):  # D-Q64, D-Q9, D-Q11
        self.assertEqual(len(self.trades), 0)
        self.assertEqual(float(self.daily["day_pnl"].iloc[0]), 0.0)

    def test_every_symbol_day_is_listed_once(self):  # API contract
        self.assertEqual(sorted(self.sk), ["BOTH", "NOB", "NOE", "NOF", "ORX", "SKP"])
        self.assertEqual(len(self.skipped), 6)

    def test_reason_opening_range_incomplete(self):  # D-Q64
        self.assertEqual(self.sk["ORX"], "opening range incomplete")

    def test_reason_no_breakout(self):  # API contract
        self.assertEqual(self.sk["NOB"], "no breakout")

    def test_reason_breakout_without_failure(self):  # API contract
        self.assertEqual(self.sk["NOF"], "breakout without failure")

    def test_reason_both_sides(self):  # D-Q9, S1-R1
        self.assertEqual(self.sk["BOTH"], "both sides")

    def test_reason_no_entry_bar(self):  # D-Q64
        self.assertEqual(self.sk["NOE"], "no entry bar")

    def test_reason_entry_beyond_stop(self):  # D-Q11, S1-R2, S1-R10
        self.assertEqual(self.sk["SKP"], "entry beyond stop")

    def test_reason_entry_at_or_past_vwap(self):  # D-Q11, S1-R2, S1-R10
        d = self.d
        day = sdict(d, "VWP", 1, make_of1(d, px=101.10, v0=100.40, bars={"10:05": (100.40, 100.50, 100.30, 100.45)}),
                    make_of5(d, {"10:00": bk(101.0, 101.80, 100.6, 100.9, -1.0)}))
        _, trades, skipped = s1b.run([day], d, d)
        self.assertEqual(len(trades), 0)
        self.assertEqual(_skipped(skipped), [(d, "VWP", "entry at or past vwap")])


class RunNoTradesInWindow(unittest.TestCase):
    """S1-R7 (D-Q64): sum of n_trades over the 1-min rows 09:30-11:29 is 0 (or all missing) -> "no trades",
    checked BEFORE "opening range incomplete"."""

    d = date(2025, 4, 9)

    def _one(self, **kw):
        d = self.d
        day = sdict(d, "TT", 1, make_of1(d, **kw), make_of5(d))
        _, trades, skipped = s1b.run([day], d, d)
        self.assertEqual(len(trades), 0)
        return _skipped(skipped)

    def test_all_zero_in_the_window(self):  # S1-R7
        self.assertEqual(self._one(ntr="zero"), [(self.d, "TT", "no trades")])

    def test_all_missing(self):  # S1-R7
        self.assertEqual(self._one(ntr="nan"), [(self.d, "TT", "no trades")])

    def test_trades_only_after_1129_do_not_count(self):  # S1-R7 (window 09:30-11:29)
        self.assertEqual(self._one(ntr={"11:30": 7, "11:45": 5}), [(self.d, "TT", "no trades")])

    def test_a_single_trade_in_the_window_is_enough(self):  # S1-R7
        for hm in ("09:30", "11:29"):
            self.assertEqual(self._one(ntr={hm: 1}), [(self.d, "TT", "no breakout")], hm)

    def test_no_trades_is_checked_before_the_opening_range(self):  # S1-R7
        self.assertEqual(self._one(ntr="zero", bars={"09:40": None}), [(self.d, "TT", "no trades")])
        self.assertEqual(self._one(ntr="nan", bars={"09:40": None}), [(self.d, "TT", "no trades")])
        self.assertEqual(self._one(bars={"09:40": None}), [(self.d, "TT", "opening range incomplete")])


class RunSizingAndCaps(unittest.TestCase):
    D = date(2025, 4, 7)

    def test_zero_shares_when_the_risk_budget_is_below_one_share(self):  # D-Q15 (< 1 share is skipped)
        # capital 25: 0.01 x 25 = 0.25 / 0.62 = 0.40 -> 0 shares
        d = D0
        daily, trades, skipped = s1b.run([scn_a(d)], d, d, capital=25.0)
        self.assertEqual(len(trades), 0)
        self.assertEqual(_skipped(skipped), [(d, "AAA", "zero shares")])
        self.assertEqual(float(daily["day_pnl"].iloc[0]), 0.0)

    def test_per_position_notional_cap(self):  # D-Q15 (position notional <= 4 x equity)
        # stop 101.06 (extreme 101.05), entry open 101.00 -> fill 100.99, risk 0.07 -> floor(250 / 0.07) = 3571 ;
        # 3571 x 100.99 = 360,635 > 100,000 -> floor(100,000 / 100.99) = 990 (990 x 100.99 = 99,980.1)
        day = short_day(self.D, "CAP", 1, 101.0, "10:00", 101.05, v0=100.0,
                        bars={"10:05": (101.00, 101.02, 100.99, 101.00)}, px=101.00)
        _, trades, _ = s1b.run([day], self.D, self.D)
        t = trades.iloc[0]
        self.assertAlmostEqual(float(t["entry_fill"]), 100.99)
        self.assertEqual(int(t["shares"]), 990)

    def _three(self, s1_exit="10:15", s3_bucket="10:15"):
        """S1 rank 3 enters 10:05 (fill 30.00) and exits at `s1_exit` at a target ; S2 rank 2 enters 10:10 (fill 51.00)
        and stays to the close ; S3 rank 1 enters 5 minutes after `s3_bucket` (fill 41.00)."""
        d = self.D
        s1 = short_day(d, "S1", 3, 30.0, "10:00", 30.11, v0=29.50, px=30.00,
                       bars={"10:05": (30.01, 30.02, 30.00, 30.01), s1_exit: (30.00, 30.00, 29.40, 29.45)})
        s2 = short_day(d, "S2", 2, 51.0, "10:05", 51.11, v0=50.00, px=51.00,
                       bars={"10:10": (51.01, 51.02, 51.00, 51.01)})
        s3_entry = _hm(_mm(s3_bucket) + 5)
        s3 = short_day(d, "S3", 1, 41.0, s3_bucket, 41.11, v0=40.00, px=41.00,
                       bars={s3_entry: (41.01, 41.02, 41.00, 41.01)})
        return [s3, s1, s2]        # input order is irrelevant

    def test_total_open_notional_cap_with_overlap_and_one_closed_position(self):  # D-Q15, S1-R3
        # E = 25,000 -> total cap 100,000.
        # S1 (entry 10:05): risk 30.12 - 30.00 = 0.12 -> floor(250 / 0.12) = 2083 ; 2083 x 30.00 = 62,490 ; exits 10:15
        # S2 (entry 10:10): risk 0.12 -> 2083 ; per-position cap floor(100,000 / 51) = 1960 ; total: open 62,490 +
        #   this <= 100,000 -> floor(37,510 / 51) = 735 (735 x 51 = 37,485)
        # S3 (entry 10:20): S1 closed, S2 open (37,485): floor((100,000 - 37,485) / 41) = floor(1524.76) = 1524
        _, trades, _ = s1b.run(self._three(), self.D, self.D)
        self.assertEqual(int(_trade(trades, self.D, "S1")["shares"]), 2083)
        self.assertEqual(int(_trade(trades, self.D, "S2")["shares"]), 735)
        self.assertEqual(int(_trade(trades, self.D, "S3")["shares"]), 1524)

    def test_entry_times_of_the_cap_scenario(self):  # D-Q15 (time order; S3 has rank 1 but enters last)
        _, trades, _ = s1b.run(self._three(), self.D, self.D)
        want = {"S1": "10:05", "S2": "10:10", "S3": "10:20"}
        for sym, hm in want.items():
            self.assertEqual(pd.Timestamp(_trade(trades, self.D, sym)["entry_time"]), ts(self.D, hm), sym)

    def test_s1_exit_time_and_s2_close_exit(self):  # D-Q13 (setup of the cap scenario)
        _, trades, _ = s1b.run(self._three(), self.D, self.D)
        s1 = _trade(trades, self.D, "S1")
        self.assertEqual(pd.Timestamp(s1["exit_time"]), ts(self.D, "10:15"))
        self.assertEqual(s1["exit_reason"], "target")
        self.assertEqual(_trade(trades, self.D, "S2")["exit_reason"], "close")

    def test_same_entry_time_is_ordered_by_rank(self):  # D-Q15 (ties: higher RVOL rank = rank 1 first)
        # both enter 10:05 at fill 60.00, risk 0.12 -> 2083 ; per-position cap floor(100,000 / 60) = 1666
        # rank 1 takes 1666 (99,960) ; rank 2: remaining 40 -> floor(40 / 60) = 0 -> "zero shares"
        d = self.D
        ta = short_day(d, "TA", 2, 60.0, "10:00", 60.11, v0=59.0, px=60.00,
                       bars={"10:05": (60.01, 60.02, 60.00, 60.01)})
        tb = short_day(d, "TB", 1, 60.0, "10:00", 60.11, v0=59.0, px=60.00,
                       bars={"10:05": (60.01, 60.02, 60.00, 60.01)})
        _, trades, skipped = s1b.run([ta, tb], d, d)
        self.assertEqual(list(trades["symbol"]), ["TB"])
        self.assertEqual(int(trades.iloc[0]["shares"]), 1666)
        self.assertEqual(_skipped(skipped), [(d, "TA", "zero shares")])

    def test_rank_does_not_matter_when_entry_times_differ(self):  # D-Q15
        _, trades, _ = s1b.run(self._three(), self.D, self.D)
        self.assertEqual(int(_trade(trades, self.D, "S1")["rank"]), 3)
        self.assertEqual(int(_trade(trades, self.D, "S3")["rank"]), 1)

    def test_exclude_hook_removes_a_trade_and_frees_its_notional(self):  # D-Q22, S1-R4
        calls = []

        def exclude(sd, signal, entry_time):
            calls.append((sd["symbol"], _g(signal, "side"), pd.Timestamp(entry_time)))
            return sd["symbol"] == "S1"
        _, trades, skipped = s1b.run(self._three(), self.D, self.D, exclude=exclude)
        self.assertIn(("S1", "short", ts(self.D, "10:05")), calls)
        self.assertIsNone(_trade(trades, self.D, "S1"))
        # without S1: S2 = per-position cap 1960 (99,960) ; S3: remaining 40 -> floor(40 / 41) = 0 -> "zero shares"
        self.assertEqual(int(_trade(trades, self.D, "S2")["shares"]), 1960)
        sk = {s: r for _, s, r in _skipped(skipped)}
        self.assertEqual(sk["S3"], "zero shares")
        self.assertEqual(sk["S1"], "excluded")

    def test_exclude_false_changes_nothing(self):  # D-Q22
        _, t0, _ = s1b.run(self._three(), self.D, self.D)
        _, t1, _ = s1b.run(self._three(), self.D, self.D, exclude=lambda sd, sig, et: False)
        pd.testing.assert_frame_equal(t0.reset_index(drop=True), t1.reset_index(drop=True))

    def test_exclude_can_spare_longs_by_checking_the_side(self):  # S1-R4 (shorts only)
        d = self.D
        short = scn_a(d, "SH", 1)
        lng = long_day(d, "LG", 2, 99.0, "10:30", 98.30, px=98.75, v0=99.60,
                       bars={"10:35": ENTRY_L, "15:59": (98.80, 98.95, 98.75, 98.90)})
        _, trades, _ = s1b.run([short, lng], d, d, exclude=lambda sd, sig, et: _g(sig, "side") == "short")
        self.assertEqual(list(trades["symbol"]), ["LG"])
        self.assertEqual(trades.iloc[0]["side"], "long")

    def test_one_trade_per_symbol_day(self):  # D-Q14 (no second signal, no re-entry)
        d = self.D
        of5 = make_of5(d, {"10:00": bk(101.0, 101.80, 100.6, 100.9, -1.0),            # upside signal -> trade
                           "11:00": bk(99.0, 99.4, 98.30, 99.2, 10.0)})                # a later downside signal
        of1 = make_of1(d, px=101.10, v0=100.40,
                       bars={"10:05": ENTRY_S, "10:12": (101.10, 101.10, 100.30, 100.50)})
        _, trades, _ = s1b.run([sdict(d, "ONE", 1, of1, of5)], d, d)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades.iloc[0]["side"], "short")

    def test_position_exiting_in_the_entry_minute_still_counts_as_open(self):  # S1-R9 (exit_time >= entry_time)
        # S1 exits at 10:15, S3 enters at 10:15 (bucket 10:10): S1 (62,490) and S2 (37,485) are both open ->
        # remaining 100,000 - 62,490 - 37,485 = 25 -> floor(25 / 41) = 0 -> "zero shares"
        _, trades, skipped = s1b.run(self._three(s1_exit="10:15", s3_bucket="10:10"), self.D, self.D)
        self.assertEqual(pd.Timestamp(_trade(trades, self.D, "S1")["exit_time"]), ts(self.D, "10:15"))
        self.assertIsNone(_trade(trades, self.D, "S3"))
        sk = {s: r for _, s, r in _skipped(skipped)}
        self.assertEqual(sk["S3"], "zero shares")
        self.assertEqual(int(_trade(trades, self.D, "S2")["shares"]), 735)

    def test_position_exited_a_minute_before_the_entry_is_closed(self):  # S1-R9 (exit_time < entry_time)
        # S1 exits 10:14, S3 enters 10:15: only S2 (37,485) is open -> floor(62,515 / 41) = 1524
        _, trades, _ = s1b.run(self._three(s1_exit="10:14", s3_bucket="10:10"), self.D, self.D)
        self.assertEqual(pd.Timestamp(_trade(trades, self.D, "S1")["exit_time"]), ts(self.D, "10:14"))
        self.assertEqual(int(_trade(trades, self.D, "S3")["shares"]), 1524)


# ==========================================================================================================
# 5. ssr_active (D-Q22, S1-R4)
# ==========================================================================================================
class SsrActive(unittest.TestCase):
    T2, T1, T0 = "2025-04-01", "2025-04-02", "2025-04-03"        # t-2, t-1, t (daily_raw dates are ISO strings)

    def daily(self, c2=100.0, l1=95.0, c1=50.0):
        rows = [
            dict(symbol="SSRX", date=self.T2, o=100.0, h=101.0, l=99.0, c=c2, v=1e6),
            dict(symbol="SSRX", date=self.T1, o=c2, h=c2 + 1, l=l1, c=c1, v=1e6),
            dict(symbol="SSRX", date=self.T0, o=c1, h=c1 + 1, l=c1 - 1, c=c1, v=1e6),
            dict(symbol="OTHER", date=self.T1, o=10.0, h=11.0, l=1.0, c=1.0, v=1e6),         # decoy symbol
            dict(symbol="OTHER", date=self.T2, o=10.0, h=11.0, l=9.0, c=10.0, v=1e6),
        ]
        return pd.DataFrame(rows)

    def of1(self, bars=None):
        return make_of1(date(2025, 4, 3), px=50.0, bars=bars, v0=50.0, orh=51.0, orl=49.0)

    def call(self, daily, of1=None, entry="10:05"):
        return bool(s1b.ssr_active(daily, "SSRX", date(2025, 4, 3), of1 if of1 is not None else self.of1(),
                                   ts(date(2025, 4, 3), entry)))

    def test_inactive_when_neither_condition_holds(self):  # D-Q22
        self.assertFalse(self.call(self.daily()))

    def test_previous_day_low_at_90_percent_of_two_days_back_close(self):  # D-Q22 cond 1 (<=, 0.9 x 100.00 = 90.00)
        self.assertTrue(self.call(self.daily(l1=90.00)))

    def test_previous_day_low_below_the_threshold(self):  # D-Q22 cond 1
        self.assertTrue(self.call(self.daily(l1=85.00)))

    def test_previous_day_low_just_above_the_threshold(self):  # D-Q22 cond 1
        self.assertFalse(self.call(self.daily(l1=90.01)))

    def test_intraday_low_at_90_percent_of_previous_close_before_entry(self):  # D-Q22 cond 2 (0.9 x 50.00 = 45.00)
        self.assertTrue(self.call(self.daily(), self.of1({"09:50": (50.0, 50.0, 45.00, 50.0)})))

    def test_intraday_low_just_above_the_threshold(self):  # D-Q22 cond 2
        self.assertFalse(self.call(self.daily(), self.of1({"09:50": (50.0, 50.0, 45.01, 50.0)})))

    def test_intraday_low_at_or_after_the_entry_minute_does_not_count(self):  # D-Q22 ("before the entry time")
        of1 = self.of1({"10:05": (50.0, 50.0, 40.0, 50.0), "10:30": (50.0, 50.0, 40.0, 50.0)})
        self.assertFalse(self.call(self.daily(), of1, entry="10:05"))
        of1 = self.of1({"10:04": (50.0, 50.0, 40.0, 50.0)})
        self.assertTrue(self.call(self.daily(), of1, entry="10:05"))

    def test_rows_without_a_bar_are_ignored(self):  # D-Q22 / D-Q41
        self.assertFalse(self.call(self.daily(), self.of1({"09:50": None, "09:51": None})))

    def test_other_symbols_daily_bars_are_not_used(self):  # D-Q22
        # OTHER's day t-1 low 1.0 is far below 0.9 x its t-2 close 10.0 ; SSRX is unaffected
        self.assertFalse(self.call(self.daily()))

    def test_ssr_is_not_side_specific_and_the_diagnostic_removes_shorts_only(self):  # S1-R4
        d = date(2025, 4, 3)
        self.assertTrue(self.call(self.daily(l1=85.00)))        # the function itself says nothing about sides
        short = scn_a(d, "SHT", 1)
        lng = long_day(d, "LNG", 2, 99.0, "10:30", 98.30, px=98.75, v0=99.60,
                       bars={"10:35": ENTRY_L, "15:59": (98.80, 98.95, 98.75, 98.90)})
        flagged = {"SHT", "LNG"}                                 # SSR active for both symbol-days

        def exclude(sd, sig, entry_time):
            return _g(sig, "side") == "short" and sd["symbol"] in flagged
        _, trades, _ = s1b.run([short, lng], d, d, exclude=exclude)
        self.assertEqual(list(trades["symbol"]), ["LNG"])


# ==========================================================================================================
# 6. causality
# ==========================================================================================================
class Causality(unittest.TestCase):
    BASE = {"10:00": bk(101.0, 101.80, 100.6, 100.9, delta=-300.0, ar=1.0)}

    def _sig_tuple(self, over):
        sig, _ = fs(over)
        return (_g(sig, "side"), pd.Timestamp(_g(sig, "bucket", "signal_bucket")),
                round(float(_g(sig, "extreme", "sweep_extreme", "sweep")), 6), round(float(_g(sig, "stop")), 6))

    def test_buckets_after_the_signal_bucket_do_not_change_the_signal(self):  # API contract / S1-R1, D-Q14
        base = self._sig_tuple(self.BASE)
        for extra in (
            {"10:05": bk(101.0, 120.0, 80.0, 100.0, delta=999.0, ar=9.0)},        # both-sides bucket right after
            {"10:10": bk(99.0, 99.4, 90.0, 99.2, delta=5.0)},                      # a downside breakout
            {"10:15": bk_none(delta=7.0, ar=3.0)},                                 # a bucket without OHLC
            {"11:25": bk(101.0, 130.0, 100.0, 100.0, delta=-9.0)},
            {"11:30": bk(101.0, 130.0, 100.0, 100.0, delta=-9.0), "12:00": bk_none()},
        ):
            over = dict(self.BASE)
            over.update(extra)
            self.assertEqual(self._sig_tuple(over), base, extra)

    def test_one_minute_bars_after_the_signal_bucket_do_not_change_the_signal(self):  # API contract
        base = self._sig_tuple(self.BASE)
        wild = {_hm(m): (500.0, 900.0, 1.0, 400.0) for m in range(_mm("10:05"), _mm("15:59") + 1)}
        of5 = make_of5(D0, self.BASE)
        sig, _ = _res(s1b.first_signal(make_of1(D0, bars=wild), of5, 101.0, 99.0))
        self.assertEqual((_g(sig, "side"), pd.Timestamp(_g(sig, "bucket", "signal_bucket")),
                          round(float(_g(sig, "extreme", "sweep_extreme", "sweep")), 6),
                          round(float(_g(sig, "stop")), 6)), base)

    def test_flow_after_the_signal_bucket_does_not_change_the_signal(self):  # API contract (D-Q50 masked columns)
        of5 = make_of5(D0, self.BASE)
        base = self._sig_tuple(self.BASE)
        late = of5.copy()
        late.loc[late["bucket"] > ts(D0, "10:00"), ["bar_delta", "absorption_ratio"]] = NAN
        sig, _ = _res(s1b.first_signal(make_of1(D0), late, 101.0, 99.0))
        self.assertEqual((_g(sig, "side"), pd.Timestamp(_g(sig, "bucket", "signal_bucket")),
                          round(float(_g(sig, "extreme", "sweep_extreme", "sweep")), 6),
                          round(float(_g(sig, "stop")), 6)), base)

    def test_data_after_the_exit_does_not_change_the_run_trade(self):  # API contract
        wild = {_hm(m): (500.0, 900.0, 1.0, 400.0) for m in range(_mm("10:13"), _mm("15:59") + 1)}
        d = D0
        _, t0, _ = s1b.run([scn_a(d)], d, d)
        _, t1, _ = s1b.run([scn_a(d, bars_extra=wild)], d, d)
        pd.testing.assert_frame_equal(t0.reset_index(drop=True), t1.reset_index(drop=True))

    def test_data_after_the_entry_bar_does_not_change_sizing_or_entry(self):  # S1-R3, D-Q15
        wild = {_hm(m): (500.0, 900.0, 1.0, 400.0) for m in range(_mm("10:06"), _mm("15:59") + 1)}
        d = D0
        _, t0, _ = s1b.run([scn_a(d)], d, d)
        _, t1, _ = s1b.run([scn_a(d, bars_extra=wild)], d, d)
        for c in ("entry_time", "entry_fill", "stop", "shares"):
            self.assertEqual(t0.iloc[0][c], t1.iloc[0][c], c)


if __name__ == "__main__":
    unittest.main()
