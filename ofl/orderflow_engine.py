"""Order-flow engine: trade classification, 1-min / 5-min order-flow bars, VWAP bands, Absorption_Ratio.

Purpose
-------
Pure, causal functions that turn one symbol-day of cached Alpaca trades (and, for the Lee-Ready robustness
add-on, quotes) plus Alpaca 1-minute bars into 1-minute and 5-minute order-flow bars: Buy / Sell / Unclassified
volume, Bar_Delta, CVD, VWAP with +-1 sigma / +-2 sigma bands and Absorption_Ratio. No I/O, no network, no
global mutable state; pandas / numpy / stdlib only. Contract: docs/phase2_plan.md ("Engine API contract").

Timing convention
-----------------
Every value in a 1-min row (cvd, vwap, vwap_sd, bands) is the value AS OF THE END of that minute: it uses only
trades / bars whose minute is that row's minute or earlier. A 5-min row is as of the END of its bucket
(its cvd / vwap / bands are those of the bucket's last minute). Absorption_Ratio of a 5-min bar uses that bar
plus the medians of the same day's EARLIER 5-min bars. Nothing looks at later rows (no centred windows, no
global statistics): output rows ending at or before T are identical whether or not data after T is present.

Functions and the decision rows they implement (docs/decisions.md)
------------------------------------------------------------------
condition_class(c, tape)      D-Q39 (strictest rule over all codes), D-Q33 (odd lot = classified, other volume-only
                              codes get delta 0), D-Q45 (blank and "@" are regular on every tape; unlisted tape =
                              rule of the other listings if they agree), D-Q46 (label precedence). The Alpaca FAQ
                              table is transcribed in _FAQ_TABLE below (docs/reference/alpaca_api.md section 4.2).
tick_rule_sides(prices)       D-Q3 (tick rule, zero tick carries the last non-zero side, first trade unclassified).
prepare_trades(trades, date)  D-Q51 (corrected rows: volume kept, side 0, not a tick reference; flagged in a
                              `corrected` column), D-Q48 (amends D-Q3: u = "canceled" / "incorrect" rows dropped, u = "corrected" rows
                              KEPT and judged by their condition codes, empty / missing u valid, any other u value
                              raises ValueError), D-Q39 (drop no-update rows, attach `cls`), D-Q40 (SIP `t` in
                              ET, window [09:30:00, close), early closes via ofl.calendar_nyse), D-Q33 / D-Q39
                              (tick rule over the classified rows only; other rows side 0 and do not move the
                              reference price).
lee_ready_sides(prepared, q)  D-Q51 (corrected rows get 0, no tick fallback), D-Q32 (textbook Lee-Ready: > mid buy, < mid sell; = mid, locked, crossed, zero or
                              missing quote -> tick side), D-Q43 (latest quote strictly before the trade, every
                              quote as returned, quote condition codes and sizes ignored), D-Q38 (robustness only).
normalize_bars(bars)          D-Q41 (bars from either cached format -> t_ns, o h l c, v, vw).
orderflow_1min(...)           D-Q4 (CVD from 09:30, one session per call), D-Q5 (VWAP / sigma / bands from the
                              1-min bars' v and vw), D-Q40 (one row per session minute, empty ones included),
                              D-Q41 (OHLC / vw / bar_volume from bars, NaN where there is no bar; flow from ticks),
                              D-Q44 (column set).
rollup_5min(of1)              D-Q40 (09:30, 09:35, ... buckets), D-Q41 (5-min OHLC from the 1-min bars), D-Q44.
add_absorption_ratio(of5)     D-Q6 (option A, same-day earlier-bar medians, threshold 2.0), D-Q42 (NaN edges,
                              $0.01 floors), D-Q47 (buckets without OHLC are left out of both medians and of the
                              "3 earlier bars" count).

ASSUMPTIONS (not fixed by a decision row; listed for the Foreman)
-----------------------------------------------------------------
* `rollup_5min` also reports `vw` for a bucket as sum(vw * bar_volume) / sum(bar_volume) over the bucket's bars
  (NaN if the bucket has no bar), and `bar_volume` as the sum of the bucket's bar volumes (NaN if none).
* `orderflow_1min` ignores prepared rows / bars whose minute lies outside the session minutes, and raises
  ValueError if two bars fall in the same minute (bad input is not guessed at).
* Lee-Ready compares price with the midpoint in integer units of $1e-6 (exact for US tick sizes) so that a price
  exactly at the midpoint is never misread because of binary floating point noise.
"""
from datetime import datetime, time
from types import MappingProxyType

import numpy as np
import pandas as pd

from .calendar_nyse import last_minute
from .config import ET, to_date

__all__ = ["condition_class", "tick_rule_sides", "prepare_trades", "lee_ready_sides", "normalize_bars",
           "orderflow_1min", "rollup_5min", "add_absorption_ratio"]

_MIN_NS = 60_000_000_000
_FIVE_MIN_NS = 5 * _MIN_NS
_SESSION_OPEN = time(9, 30)
_U_VALID = frozenset({"", "corrected"})           # D-Q48: kept
_U_DROPPED = frozenset({"canceled", "incorrect"})  # D-Q48: dropped
_AR_THRESHOLD = 2.0          # D-Q6
_AR_FLOOR = 0.01              # D-Q6 / D-Q42: range floor, $
_AR_MIN_EARLIER = 3           # D-Q6 / D-Q42: at least 3 earlier 5-min bars

CLASSIFIED = "classified"
AUCTION = "auction"
OTHER_VOLUME_ONLY = "other_volume_only"
NO_UPDATE = "no_update"
UNKNOWN_CODE = "unknown_code"

# ------------------------------------------------------------------------------------------------ FAQ table
# Alpaca market-data FAQ, "How are bars aggregated?" (https://docs.alpaca.markets/us/docs/market-data-faq.md,
# page updatedAt 2026-09-21), as transcribed in docs/reference/alpaca_api.md section 4.2 (38 rows). Only the
# MINUTE-bar rule matters here (rows of bar type M or MD). Rule letters:
#   P  = updates open/close, high/low and volume (green, green, green)             -> price-updating
#   V  = does not update price but updates volume (red, red, green)                -> volume only
#   N  = updates nothing (red, red, red)                                           -> no-update
#   I  = odd lot: FAQ says R R G (volume only), but D-Q33 classifies and uses it   -> classified
#   A  = auction code O / 5 / 6: FAQ says G G G, D-Q39 gives volume with delta 0   -> auction
# Tuple = (code, tapes the FAQ lists it for, rule, Alpaca description). The blank code is the string " ".
_FAQ_TABLE = (
    (" ", "AB", "P", "Regular Sale"),
    ("@", "CO", "P", "Regular Sale"),
    ("A", "C", "P", "Acquisition"),
    ("B", "AB", "V", "Average Price Trade"),
    ("B", "C", "P", "Bunched Trade"),
    ("C", "ABCO", "V", "Cash Sale"),
    ("D", "C", "P", "Distribution"),
    ("E", "AB", "P", "Automatic Execution"),
    ("F", "ABC", "P", "Intermarket Sweep"),
    ("G", "C", "V", "Bunched Sold Trade (minute bar: R R G)"),
    ("H", "ABC", "V", "Price Variation Trade"),
    ("I", "ABCO", "I", "Odd Lot Trade (FAQ R R G; D-Q33 classifies it)"),
    ("K", "ABC", "P", "Rule 127 or Rule 155"),
    ("L", "ABC", "P", "Sold Last"),
    ("M", "ABC", "N", "Market Center Official Close"),
    ("N", "ABCO", "V", "Next Day"),
    ("O", "ABC", "A", "Market Center Opening Trade (auction, D-Q39)"),
    ("P", "ABCO", "V", "Prior Reference Price (minute bar: R R G)"),
    ("Q", "ABC", "N", "Market Center Official Open"),
    ("R", "ABCO", "V", "Seller"),
    ("T", "ABCO", "P", "Extended Hours Trade (minute bar: G G G)"),
    ("U", "ABCO", "V", "Extended Trading Hours"),
    ("V", "ABC", "V", "Contingent Trade"),
    ("W", "CO", "V", "Average Price Trade"),
    ("X", "ABC", "P", "Cross Trade"),
    ("Y", "C", "P", "Yellow Flag Regular Trade"),
    ("Z", "ABC", "V", "Sold Out Of Sequence (minute bar: R R G)"),
    ("4", "ABC", "V", "Derivatively Priced (minute bar: R R G)"),
    ("5", "ABC", "A", "Market Center Reopening Trade (auction, D-Q39)"),
    ("6", "ABC", "A", "Market Center Closing Trade (auction, D-Q39)"),
    ("7", "ABC", "V", "Qualified Contingent Trade"),
    ("9", "ABC", "N", "Corrected Consolidated Close (minute bar: R R R)"),
)
_RULE_TO_CLASS = MappingProxyType({"P": CLASSIFIED, "I": CLASSIFIED, "V": OTHER_VOLUME_ONLY,
                                   "N": NO_UPDATE, "A": AUCTION})
# D-Q46 precedence (higher wins): no_update > unknown_code > auction > other_volume_only > classified
_CLASS_NAMES = (CLASSIFIED, OTHER_VOLUME_ONLY, AUCTION, UNKNOWN_CODE, NO_UPDATE)      # index = rank
_CLASS_RANK = MappingProxyType({name: k for k, name in enumerate(_CLASS_NAMES)})


def _build_listings():
    out = {}
    for code, tapes, rule, _desc in _FAQ_TABLE:
        out.setdefault(code, []).append((frozenset(tapes), _RULE_TO_CLASS[rule]))
    return MappingProxyType({k: tuple(v) for k, v in out.items()})


_LISTINGS = _build_listings()


# ------------------------------------------------------------------------------------------------ helpers
def _dt_to_ns(x):
    """int64 UTC nanoseconds of a datetime Series / Index (tz-aware or naive-UTC)."""
    idx = pd.DatetimeIndex(x)
    if idx.tz is not None:
        idx = idx.tz_convert("UTC").tz_localize(None)
    return idx.as_unit("ns").asi8


def _ns_to_et(ns):
    """tz-aware America/New_York DatetimeIndex from int64 UTC nanoseconds."""
    return pd.to_datetime(np.asarray(ns, dtype="int64"), unit="ns", utc=True).tz_convert(ET)


def _session_bounds(session_date):
    """(open_ns, close_ns, n_minutes): [09:30, close) ET; close 16:00 or 13:00 on early-close days (D-Q40).
    Fails loudly (ValueError) when `session_date` is not an NYSE trading day: a Saturday or Sunday (checked here),
    an NYSE holiday, or a date outside 2016-01-01..2026-12-31 (both raised by ofl.calendar_nyse and propagated).
    Used by prepare_trades and orderflow_1min."""
    d = to_date(session_date)
    if d.weekday() >= 5:
        raise ValueError("%s is a %s: not an NYSE trading day" % (d, d.strftime("%A")))
    last = last_minute(d)
    open_ns = pd.Timestamp(datetime.combine(d, _SESSION_OPEN), tz=ET).value
    close_ns = pd.Timestamp(datetime.combine(d, last), tz=ET).value + _MIN_NS
    return open_ns, close_ns, int((close_ns - open_ns) // _MIN_NS)


def _split_codes(c):
    """List of single condition codes of a trade's code field. A blank / whitespace-only token is the blank
    (regular sale) code " "; an empty field has no code at all."""
    if c is None:
        return []
    if isinstance(c, float) and np.isnan(c):
        return []
    if isinstance(c, (list, tuple, np.ndarray)):
        tokens = [str(x) for x in c]
    else:
        text = str(c)
        if text == "":
            return []
        tokens = text.split(",")
    return [t.strip() or " " for t in tokens]


def _class_of_code(code, tape):
    """Class name of ONE code on one tape (D-Q39 / D-Q45)."""
    listings = _LISTINGS.get(code)
    if listings is None:
        return UNKNOWN_CODE
    for tapes, cls in listings:
        if tape in tapes:
            return cls
    # D-Q45(b): tape not listed for this code -> rule of its other listings if they all agree, else unknown
    classes = {cls for _tapes, cls in listings}
    return next(iter(classes)) if len(classes) == 1 else UNKNOWN_CODE


# ------------------------------------------------------------------------------------------------ 1. classes
def condition_class(c, tape):
    """Class of a trade from its code string `c` (e.g. " ,I") and tape (D-Q39, D-Q33, D-Q45, D-Q46).

    Returns "classified" | "auction" | "other_volume_only" | "no_update" | "unknown_code". The strictest class
    over all codes wins (precedence no_update > unknown_code > auction > other_volume_only > classified). A trade
    with no code is regular. The `u` flag is not part of this function.
    """
    tape = "" if tape is None or (isinstance(tape, float) and np.isnan(tape)) else str(tape).strip()
    rank = 0
    for code in _split_codes(c):
        rank = max(rank, _CLASS_RANK[_class_of_code(code, tape)])
    return _CLASS_NAMES[rank]


def _class_ranks(c_series, z_series):
    """int8 rank array (index into _CLASS_NAMES) for many trades; evaluates each distinct (c, z) pair once."""
    n = len(c_series)
    if n == 0:
        return np.zeros(0, dtype=np.int8)
    ci, cu = pd.factorize(c_series.astype(object).where(c_series.notna(), ""))
    zi, zu = pd.factorize(z_series.astype(object).where(z_series.notna(), ""))
    nz = max(len(zu), 1)
    combo = ci.astype(np.int64) * nz + zi.astype(np.int64)
    uniq, inverse = np.unique(combo, return_inverse=True)
    ranks = np.empty(len(uniq), dtype=np.int8)
    for k, v in enumerate(uniq):
        ranks[k] = _CLASS_RANK[condition_class(cu[v // nz], zu[v % nz] if len(zu) else "")]
    return ranks[inverse]


# ------------------------------------------------------------------------------------------------ 2. tick rule
def tick_rule_sides(prices):
    """int8 sides by the tick rule (D-Q3): first element 0; +1 if price > previous, -1 if <; a zero tick repeats
    the last non-zero side (0 until one exists)."""
    p = np.asarray(prices, dtype="float64")
    n = len(p)
    raw = np.zeros(n, dtype=np.int8)
    if n > 1:
        raw[1:] = np.where(p[1:] > p[:-1], 1, np.where(p[1:] < p[:-1], -1, 0))
        idx = np.where(raw != 0, np.arange(n), 0)
        np.maximum.accumulate(idx, out=idx)
        return raw[idx]          # raw[0] == 0, so "no direction yet" maps to 0
    return raw


# ------------------------------------------------------------------------------------------------ 3. prepare
def prepare_trades(trades, session_date):
    """Prepared trade frame for one symbol-day (D-Q3, D-Q33, D-Q39, D-Q40, D-Q48, D-Q51).

    Raises ValueError if session_date is not an NYSE trading day (weekend, holiday, outside calendar coverage).
    Drops rows with u = "canceled" or "incorrect" (D-Q48; u = "corrected" rows are kept, empty / missing u is
    valid, any other u value raises ValueError), rows whose class is no_update, and rows outside [09:30:00, close) ET
    (close 16:00, or 13:00 on early-close days); stable-sorts by (t_ns, i if present); adds `cls`, `minute`
    (tz-aware America/New_York, floored), `side` (int8: tick rule over the classified, non-corrected rows only,
    in order; every other row 0 and it does not move the reference price) and `corrected` (bool, u == "corrected").
    D-Q51: a corrected row keeps the class of its condition codes (so it counts in the vol_* columns; a
    classified one lands in unclassified_volume) but has side 0 and is not a tick reference. The index is reset.
    """
    open_ns, close_ns, _n = _session_bounds(session_date)
    t_all = trades["t_ns"].to_numpy(dtype="int64")
    keep = (t_all >= open_ns) & (t_all < close_ns)
    corr_all = np.zeros(len(trades), dtype=bool)
    if "u" in trades.columns:
        # D-Q48: "" / missing = valid; "corrected" = the valid replacement (kept, judged by its codes like any
        # row); "canceled" and "incorrect" are dropped; any other value fails loudly (Foreman ruling, no guessing).
        u = trades["u"].fillna("").astype(str).str.strip()
        bad = ~u.isin(_U_VALID | _U_DROPPED)
        if bad.any():
            raise ValueError("unexpected `u` value(s): %s" % sorted(u[bad].unique().tolist())[:10])
        keep &= ~u.isin(_U_DROPPED).to_numpy()
        corr_all = (u == "corrected").to_numpy()
    sub = trades.loc[keep]
    corrected = corr_all[keep]

    n_sub = len(sub)
    c_ser = sub["c"] if "c" in sub.columns else pd.Series([""] * n_sub, index=sub.index, dtype=object)
    z_ser = sub["z"] if "z" in sub.columns else pd.Series([""] * n_sub, index=sub.index, dtype=object)
    ranks = _class_ranks(c_ser, z_ser)

    live = ranks != _CLASS_RANK[NO_UPDATE]
    sub = sub.iloc[np.flatnonzero(live)]
    ranks = ranks[live]
    corrected = corrected[live]

    t = sub["t_ns"].to_numpy(dtype="int64")
    if "i" in sub.columns:
        order = np.lexsort((sub["i"].to_numpy(), t))
    else:
        order = np.argsort(t, kind="stable")
    out = sub.iloc[order].reset_index(drop=True)
    ranks = ranks[order]
    corrected = corrected[order]
    t = t[order]

    names = np.array(_CLASS_NAMES, dtype=object)
    out["cls"] = names[ranks] if len(out) else pd.Series([], dtype=object)
    out["minute"] = _ns_to_et((t // _MIN_NS) * _MIN_NS)
    side = np.zeros(len(out), dtype=np.int8)
    # D-Q51: a corrected row counts in volume (its class from its codes) but gets delta 0 and is no tick
    # reference: only classified rows that are NOT corrected enter the tick rule.
    is_cls = (ranks == _CLASS_RANK[CLASSIFIED]) & ~corrected
    if is_cls.any():
        side[is_cls] = tick_rule_sides(out["p"].to_numpy(dtype="float64")[is_cls])
    out["side"] = side
    out["corrected"] = corrected
    return out


# ------------------------------------------------------------------------------------------------ 4. Lee-Ready
def lee_ready_sides(prepared, quotes):
    """int8 sides aligned to `prepared` by textbook Lee-Ready (D-Q32, D-Q43).

    For classified rows that are not corrected (`corrected` column, absent = none; D-Q51 gives corrected rows
    side 0, not a tick fallback): the latest quote with t_ns strictly before the trade's; price above the midpoint ->
    +1, below -> -1; at the midpoint, or a locked / crossed / zero-bid / zero-ask / missing quote -> the row's
    tick side (`side` column of `prepared`). Other rows 0. Quote sizes and condition codes are not used.
    """
    n = len(prepared)
    out = np.zeros(n, dtype=np.int8)
    if n == 0:
        return out
    is_cls = prepared["cls"].to_numpy(dtype=object) == CLASSIFIED
    if "corrected" in prepared.columns:
        is_cls &= ~prepared["corrected"].to_numpy(dtype=bool)
    tick = prepared["side"].to_numpy().astype(np.int8)
    result = np.where(is_cls, tick, 0).astype(np.int8)

    if len(quotes):
        q_t = quotes["t_ns"].to_numpy(dtype="int64")
        q_order = np.argsort(q_t, kind="stable")                 # equal timestamps keep the order as returned
        q_t = q_t[q_order]
        bid = quotes["bid_p"].to_numpy(dtype="float64")[q_order]
        ask = quotes["ask_p"].to_numpy(dtype="float64")[q_order]
        t = prepared["t_ns"].to_numpy(dtype="int64")
        idx = np.searchsorted(q_t, t, side="left") - 1            # last quote with t_ns < trade t_ns
        have = idx >= 0
        j = np.where(have, idx, 0)
        b, a = bid[j], ask[j]
        usable = have & np.isfinite(b) & np.isfinite(a) & (b > 0) & (a > 0) & (b < a)
        # integer micro-dollars: exact comparison of price with the midpoint (2*price vs bid + ask)
        with np.errstate(invalid="ignore"):
            p2 = np.rint(prepared["p"].to_numpy(dtype="float64") * 1e6)
            ba = np.rint(np.where(usable, b, 0.0) * 1e6) + np.rint(np.where(usable, a, 0.0) * 1e6)
        above = usable & (2.0 * p2 > ba)
        below = usable & (2.0 * p2 < ba)
        result = np.where(is_cls & above, 1, np.where(is_cls & below, -1, result)).astype(np.int8)
    return result


# ------------------------------------------------------------------------------------------------ 5. bars
def normalize_bars(bars):
    """Bars in either cached format (spike: t_ns, o h l c v n vw; orb-sip full1m: tz-aware `t`, float v) ->
    columns t_ns (int64 UTC ns), o h l c (float), v (int64), vw (float), sorted by t_ns, index reset."""
    if "t_ns" in bars.columns:
        t = bars["t_ns"].to_numpy(dtype="int64")
    elif "t" in bars.columns:
        t = _dt_to_ns(pd.to_datetime(bars["t"], utc=True))
    else:
        raise ValueError("bars need a `t_ns` or a `t` column")
    out = pd.DataFrame({
        "t_ns": np.asarray(t, dtype="int64"),
        "o": bars["o"].to_numpy(dtype="float64"),
        "h": bars["h"].to_numpy(dtype="float64"),
        "l": bars["l"].to_numpy(dtype="float64"),
        "c": bars["c"].to_numpy(dtype="float64"),
        "v": np.rint(bars["v"].to_numpy(dtype="float64")).astype("int64"),
        "vw": bars["vw"].to_numpy(dtype="float64"),
    })
    return out.sort_values("t_ns", kind="stable").reset_index(drop=True)


# ------------------------------------------------------------------------------------------------ 6. 1-min
def _vwap_and_bands(v, vw):
    """Running VWAP, sigma and bands per minute from bar volume `v` (0 where no bar) and bar vwap `vw`.

    vwap_k = sum_{j<=k} vw_j v_j / sum_{j<=k} v_j ; sd_k = sqrt(sum_{j<=k} v_j (vw_j - vwap_k)^2 / sum v_j),
    i.e. D-Q5 with this row's vwap, computed in two passes (n x n, n <= 390) to avoid cancellation. NaN until
    the first bar with volume."""
    n = len(v)
    cum_v = np.cumsum(v)
    cum_wv = np.cumsum(v * vw)
    has = cum_v > 0
    safe_v = np.where(has, cum_v, 1.0)
    vwap = np.where(has, cum_wv / safe_v, np.nan)
    ref = np.where(has, vwap, 0.0)
    dev2 = (vw[None, :] - ref[:, None]) ** 2 * v[None, :]
    ssq = np.where(np.tri(n, dtype=bool), dev2, 0.0).sum(axis=1)
    sd = np.where(has, np.sqrt(ssq / safe_v), np.nan)
    return vwap, sd


def orderflow_1min(prepared, bars, session_date, side_col="side"):
    """One row per session minute 09:30 ... last minute (D-Q40), empty minutes included. Raises ValueError if
    session_date is not an NYSE trading day (weekend, holiday, outside calendar coverage). Values are as of the
    END of the minute. Columns (D-Q44): minute, o h l c bar_volume vw (from bars, NaN where no bar - D-Q41),
    vol_classified vol_auction vol_other_volume_only vol_unknown_code, buy_volume sell_volume
    unclassified_volume (classified rows by `side_col`; side 0 -> unclassified), bar_delta (= buy - sell),
    cvd (cumulative from 09:30 - D-Q4), vwap vwap_sd band_up1 band_dn1 band_up2 band_dn2 (D-Q5, from the bars'
    v and vw up to and including this minute), n_trades (all prepared rows), n_unknown_code."""
    open_ns, _close_ns, n = _session_bounds(session_date)

    # ---- flow from ticks
    zeros_i = np.zeros(n, dtype=np.int64)
    flows = {k: zeros_i.copy() for k in ("vol_classified", "vol_auction", "vol_other_volume_only",
                                         "vol_unknown_code", "buy_volume", "sell_volume",
                                         "unclassified_volume", "n_trades", "n_unknown_code")}
    if len(prepared):
        if "minute" in prepared.columns:
            m_ns = _dt_to_ns(prepared["minute"])
        else:
            m_ns = (prepared["t_ns"].to_numpy(dtype="int64") // _MIN_NS) * _MIN_NS
        k = (m_ns - open_ns) // _MIN_NS
        ok = (k >= 0) & (k < n)
        k = k[ok].astype(np.int64)
        s = prepared["s"].to_numpy(dtype="float64")[ok]
        cls = prepared["cls"].to_numpy(dtype=object)[ok]
        side = prepared[side_col].to_numpy()[ok]

        def vol(mask):
            return np.rint(np.bincount(k[mask], weights=s[mask], minlength=n)).astype(np.int64)

        is_c = cls == CLASSIFIED
        flows["vol_classified"] = vol(is_c)
        flows["vol_auction"] = vol(cls == AUCTION)
        flows["vol_other_volume_only"] = vol(cls == OTHER_VOLUME_ONLY)
        unk = cls == UNKNOWN_CODE
        flows["vol_unknown_code"] = vol(unk)
        flows["buy_volume"] = vol(is_c & (side > 0))
        flows["sell_volume"] = vol(is_c & (side < 0))
        flows["unclassified_volume"] = vol(is_c & (side == 0))
        flows["n_trades"] = np.bincount(k, minlength=n).astype(np.int64)
        flows["n_unknown_code"] = np.bincount(k[unk], minlength=n).astype(np.int64)
    bar_delta = flows["buy_volume"] - flows["sell_volume"]
    cvd = np.cumsum(bar_delta)

    # ---- OHLC / vw / volume from bars
    cols = {c: np.full(n, np.nan) for c in ("o", "h", "l", "c", "bar_volume", "vw")}
    v_bar = np.zeros(n)
    vw_bar = np.zeros(n)
    nb = normalize_bars(bars)
    if len(nb):
        kb = (nb["t_ns"].to_numpy(dtype="int64") - open_ns) // _MIN_NS
        okb = (kb >= 0) & (kb < n)
        kb = kb[okb].astype(np.int64)
        if len(np.unique(kb)) != len(kb):
            raise ValueError("two bars fall into the same minute")
        sel = nb.loc[okb]
        for src, dst in (("o", "o"), ("h", "h"), ("l", "l"), ("c", "c"), ("vw", "vw")):
            cols[dst][kb] = sel[src].to_numpy(dtype="float64")
        cols["bar_volume"][kb] = sel["v"].to_numpy(dtype="float64")
        v_bar[kb] = sel["v"].to_numpy(dtype="float64")
        vw_bar[kb] = sel["vw"].to_numpy(dtype="float64")
    vwap, sd = _vwap_and_bands(v_bar, vw_bar)

    out = pd.DataFrame({"minute": _ns_to_et(open_ns + np.arange(n, dtype=np.int64) * _MIN_NS)})
    for c in ("o", "h", "l", "c", "bar_volume", "vw"):
        out[c] = cols[c]
    for c in ("vol_classified", "vol_auction", "vol_other_volume_only", "vol_unknown_code",
              "buy_volume", "sell_volume", "unclassified_volume"):
        out[c] = flows[c]
    out["bar_delta"] = bar_delta
    out["cvd"] = cvd
    out["vwap"] = vwap
    out["vwap_sd"] = sd
    out["band_up1"] = vwap + sd
    out["band_dn1"] = vwap - sd
    out["band_up2"] = vwap + 2.0 * sd
    out["band_dn2"] = vwap - 2.0 * sd
    out["n_trades"] = flows["n_trades"]
    out["n_unknown_code"] = flows["n_unknown_code"]
    return out


# ------------------------------------------------------------------------------------------------ 7. 5-min
_SUM_COLS = ("vol_classified", "vol_auction", "vol_other_volume_only", "vol_unknown_code", "buy_volume",
             "sell_volume", "unclassified_volume", "bar_delta", "n_trades", "n_unknown_code")
_LAST_COLS = ("cvd", "vwap", "vwap_sd", "band_up1", "band_dn1", "band_up2", "band_dn2")
_OF5_COLS = (["bucket", "o", "h", "l", "c", "bar_volume", "vw"] + list(_SUM_COLS[:7]) + ["bar_delta", "cvd"]
             + list(_LAST_COLS[1:]) + ["n_trades", "n_unknown_code"])


def rollup_5min(of1):
    """5-min order-flow bars from the 1-min frame (D-Q40, D-Q41, D-Q44): buckets 09:30, 09:35, ... (column
    `bucket`, tz-aware ET). o = first non-NaN, h = max, l = min, c = last non-NaN of the 1-min bars (NaN if
    none); volumes, deltas and QA counts are sums; bar_volume = sum of bar volumes (NaN if no bar); vw =
    volume-weighted mean of the bars' vw (NaN if no bar); cvd, vwap, vwap_sd and the bands are those of the
    bucket's LAST minute (as of the end of the bucket)."""
    df = of1.sort_values("minute", kind="stable").reset_index(drop=True)
    if len(df) == 0:
        return pd.DataFrame({c: [] for c in _OF5_COLS})
    b_ns = (_dt_to_ns(df["minute"]) // _FIVE_MIN_NS) * _FIVE_MIN_NS
    wv = (df["vw"] * df["bar_volume"]).to_numpy(dtype="float64")
    work = pd.DataFrame({"o": df["o"], "h": df["h"], "l": df["l"], "c": df["c"], "bar_volume": df["bar_volume"],
                         "wv": wv})
    for c in _SUM_COLS:
        work[c] = df[c]
    g = work.groupby(b_ns, sort=True)
    agg = pd.DataFrame({"o": g["o"].first(), "h": g["h"].max(), "l": g["l"].min(), "c": g["c"].last()})
    bv = g["bar_volume"].sum(min_count=1)
    wvs = g["wv"].sum(min_count=1)
    agg["bar_volume"] = bv
    agg["vw"] = (wvs / bv).where(bv > 0)
    for c in _SUM_COLS:
        agg[c] = g[c].sum()
    is_last = (df.groupby(b_ns, sort=True).cumcount(ascending=False) == 0).to_numpy()
    last = df.loc[is_last, list(_LAST_COLS)].copy()
    last.index = b_ns[is_last]
    for c in _LAST_COLS:
        agg[c] = last[c]
    agg.insert(0, "bucket", _ns_to_et(agg.index.to_numpy(dtype="int64")))
    agg = agg.reset_index(drop=True)
    return agg[_OF5_COLS]


# ------------------------------------------------------------------------------------------------ 8. AR
def add_absorption_ratio(of5):
    """Adds `absorption_ratio` and `absorption` (D-Q6 option A, D-Q42, D-Q47) to the 5-min frame.

    AR_t = (|Bar_Delta_t| / M_delta) / (max(H_t - L_t, 0.01) / max(M_range, 0.01)), with M_delta / M_range the
    medians of |Bar_Delta| / (H - L) over the same day's EARLIER 5-min bars that have OHLC (buckets without OHLC
    are left out of both medians and of the count). NaN when the bar has no OHLC, when fewer than 3 such
    earlier bars exist, or when M_delta is 0. `absorption` = AR >= 2.0 (False when NaN)."""
    out = of5.copy()
    n = len(out)
    ar = np.full(n, np.nan)
    if n:
        bucket = out["bucket"]
        day = bucket.dt.date.to_numpy() if hasattr(bucket, "dt") else np.zeros(n)
        delta = np.abs(out["bar_delta"].to_numpy(dtype="float64"))
        h = out["h"].to_numpy(dtype="float64")
        l = out["l"].to_numpy(dtype="float64")
        rng = h - l
        valid = np.isfinite(h) & np.isfinite(l)
        order = np.argsort(_dt_to_ns(bucket), kind="stable")
        hist_delta, hist_range, cur_day = [], [], None
        for pos in order:
            if day[pos] != cur_day:
                cur_day, hist_delta, hist_range = day[pos], [], []
            if valid[pos] and len(hist_delta) >= _AR_MIN_EARLIER:
                m_delta = float(np.median(hist_delta))
                if m_delta > 0.0:
                    m_range = max(float(np.median(hist_range)), _AR_FLOOR)
                    own_range = max(rng[pos], _AR_FLOOR)
                    ar[pos] = (delta[pos] / m_delta) / (own_range / m_range)
            if valid[pos]:
                hist_delta.append(delta[pos])
                hist_range.append(rng[pos])
    out["absorption_ratio"] = ar
    out["absorption"] = ar >= _AR_THRESHOLD       # NaN compares False
    return out
