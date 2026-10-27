"""Ticket P2.3 - offline validation of ofl/orderflow_engine.py on the real cached data.

What it does (no network, no API call, no strategy signal of any kind):
  * runs the engine on every symbol-day that has cached trades (data/spike) and, where they exist, 1-min bars
    (data/spike/bars_* for SPY/QQQ 2026-04-16, data/orbsip/raw/full1m for the stocks);
  * writes the derived order-flow files (D-Q44):  data/derived/orderflow/{1min,5min}/<date>/<symbol>.parquet
  * writes data/derived/validation_phase2.json with, per symbol-day,
      (a) engine total volume vs Alpaca bar volume per minute,
      (b) class shares next to the spike's trade_composition (with an explicit bridge),
      (c) Lee-Ready vs tick rule on the two spike quote windows,
      (d) trade-level VWAP vs the bar vwap,
      (e) CVD and Absorption_Ratio counts / distribution (counts only).

Reads  : data/spike/*, data/orbsip/raw/full1m/*, data/orbsip/daily/* (read-only).
Writes : data/derived/ only.   Idempotent: re-running overwrites with identical content (except run times).
Imports: ofl.orderflow_engine and ofl.calendar_nyse only (spike/phase1_spike.py is NOT imported).
Run    : .venv\\Scripts\\python.exe -B tools\\validate_engine.py
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import sys
import time as _time
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ofl import orderflow_engine as eng          # noqa: E402
from ofl.calendar_nyse import last_minute        # noqa: E402

SPIKE = ROOT / "data" / "spike"
ORBSIP = ROOT / "data" / "orbsip"
DERIVED = ROOT / "data" / "derived"
OUT_JSON = DERIVED / "validation_phase2.json"

MIN_NS = 60_000_000_000
ET = eng.ET

# symbol, date, bars source ("spike" | "full1m" | None), trade window ("full" | "ticks_0930_1129"), trade kind
ITEMS = (
    [("SPY", "2026-04-16", "spike", "full", "file"), ("QQQ", "2026-04-16", "spike", "full", "file")]
    + [(s, d, "full1m", "ticks_0930_1129", "file") for s, d in [
        ("NEXA", "2026-04-16"), ("ORCU", "2026-04-16"),
        ("BOX", "2025-12-03"), ("NEOG", "2024-07-30"), ("SPRY", "2026-05-15"), ("SMTC", "2024-03-28"),
        ("TMDX", "2025-01-02"), ("RXO", "2026-02-13"), ("EWBC", "2024-01-24"), ("STNE", "2024-08-15"),
        ("ZWS", "2025-09-19"), ("CORO", "2026-07-08")]]
    + [("SPY", d, None, "full", "slices") for d in ("2026-04-13", "2026-04-14", "2026-04-15")]
)
QUOTE_WINDOWS = {  # symbol-day -> (start, end) ET, half-open [start, end)  (the spike's q7 windows)
    "SPY_2026-04-16": ("15:25", "15:35"),
    "NEXA_2026-04-16": ("09:40", "09:50"),
}
CLASS_NAMES = ("classified", "auction", "other_volume_only", "unknown_code")
I_RE = r"(?:^|,)\s*I\s*(?:,|$)"


# ------------------------------------------------------------------------------------------------ helpers
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def clean(o):
    """JSON-safe copy: numpy scalars -> python, NaN/inf -> None."""
    if isinstance(o, dict):
        return {str(k): clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return f if math.isfinite(f) else None
    if isinstance(o, (pd.Timestamp,)):
        return o.isoformat()
    return o


def git(*args):
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=60).stdout.strip()
    except Exception as e:  # pragma: no cover
        return "git failed: %r" % (e,)


def session_info(date_str):
    d = pd.Timestamp(date_str).date()
    last = last_minute(d)
    open_ns = pd.Timestamp(f"{date_str} 09:30", tz=ET).value
    n = (last.hour * 60 + last.minute) - (9 * 60 + 30) + 1
    return open_ns, open_ns + n * MIN_NS, n, last.strftime("%H:%M")


def et_ns(date_str, hhmm):
    return pd.Timestamp(f"{date_str} {hhmm}", tz=ET).value


def share(a, b):
    return float(a) / float(b) if b else None


# ------------------------------------------------------------------------------------------------ loading
def load_slices(sym, date_str):
    parts, checks = [], {"slices": []}
    prev_last = None
    rows_meta = 0
    for s in range(1, 5):
        df = pd.read_parquet(SPIKE / f"trades_{sym}_{date_str}_s{s}.parquet")
        meta = json.loads((SPIKE / f"trades_{sym}_{date_str}_s{s}.meta.json").read_text())
        rows_meta += int(meta["rows"])
        t = df["t_ns"].to_numpy()
        checks["slices"].append({
            "slice": s, "rows": len(df), "meta_rows": int(meta["rows"]), "rows_match_meta": len(df) == meta["rows"],
            "window_et": f'{meta["start_et"]}-{meta["end_et"]}', "meta_status": meta["status"],
            "meta_truncated": meta["truncated"],
            "inside_meta_window": bool((t >= meta["start_ns"]).all() and (t <= meta["end_ns"]).all()),
            "sorted_within_slice": bool((np.diff(t) >= 0).all()),
            "starts_after_previous_slice": None if prev_last is None else bool(t.min() > prev_last),
        })
        prev_last = int(t.max())
        parts.append(df)
    full = pd.concat(parts, ignore_index=True)
    key = ["t_ns", "x", "i", "p", "s", "c", "z", "u"]
    checks.update({
        "rows_total": len(full), "rows_sum_meta": rows_meta, "rows_total_matches_meta": len(full) == rows_meta,
        "duplicate_full_rows": int(full.duplicated(subset=key).sum()),
        "duplicate_x_i": int(full.duplicated(subset=["x", "i"]).sum()),
        "duplicate_i_only": int(full.duplicated(subset=["i"]).sum()),
        "duplicate_t_x_i": int(full.duplicated(subset=["t_ns", "x", "i"]).sum()),
        "monotonic_t_ns_in_slice_order": bool((np.diff(full["t_ns"].to_numpy()) >= 0).all()),
        "slice_overlap_found": any(sl["starts_after_previous_slice"] is False for sl in checks["slices"]),
    })
    return full, checks


def load_trades(sym, date_str, kind):
    if kind == "slices":
        return load_slices(sym, date_str)
    return pd.read_parquet(SPIKE / f"trades_{sym}_{date_str}.parquet"), None


def load_bars(sym, date_str, src):
    """(bars frame in a cached format, bar_n by t_ns, source description)."""
    if src is None:
        empty = pd.DataFrame({"t_ns": np.zeros(0, "int64"), "o": np.zeros(0), "h": np.zeros(0), "l": np.zeros(0),
                              "c": np.zeros(0), "v": np.zeros(0, "int64"), "vw": np.zeros(0)})
        return empty, None, "none cached"
    if src == "spike":
        b = pd.read_parquet(SPIKE / f"bars_{sym}_{date_str}.parquet")
        return b, b[["t_ns", "n"]].copy(), f"data/spike/bars_{sym}_{date_str}.parquet"
    b = pd.read_parquet(ORBSIP / "raw" / "full1m" / f"{date_str}.parquet")
    b = b[b["symbol"] == sym].reset_index(drop=True)
    tn = pd.DatetimeIndex(b["t"]).tz_convert("UTC").tz_localize(None).as_unit("ns").asi8
    return b, pd.DataFrame({"t_ns": tn, "n": b["n"].to_numpy()}), f"data/orbsip/raw/full1m/{date_str}.parquet [{sym}]"


def bars_crosscheck(sym, date_str):
    """NEXA / ORCU only: the spike bars (09:30-11:30) vs the full1m bars on the common minutes."""
    p = SPIKE / f"bars_{sym}_{date_str}.parquet"
    if not p.exists():
        return None
    a = pd.read_parquet(p)
    b, bn, _ = load_bars(sym, date_str, "full1m")
    bb = eng.normalize_bars(b).merge(bn, on="t_ns")
    aa = eng.normalize_bars(a)
    m = aa.merge(bb, on="t_ns", suffixes=("_s", "_f"))
    same = np.ones(len(m), bool)
    for c in ("o", "h", "l", "c", "v", "vw"):
        same &= np.isclose(m[c + "_s"], m[c + "_f"], rtol=0, atol=1e-9)
    return {"spike_bars": len(aa), "full1m_bars": len(bb), "common_minutes": len(m),
            "identical_o_h_l_c_v_vw": int(same.sum()), "spike_minutes_missing_in_full1m": int(len(aa) - len(m))}


# ------------------------------------------------------------------------------------------------ raw classes
def raw_classes(raw):
    """(class array via the engine's public condition_class, mixed-class flag array, per-code detail)."""
    c = raw["c"].where(raw["c"].notna(), "").astype(object)
    z = raw["z"].where(raw["z"].notna(), "").astype(object)
    key = pd.DataFrame({"c": c.to_numpy(), "z": z.to_numpy()})
    pairs = key.drop_duplicates().reset_index(drop=True)
    cls, mixed = [], []
    for a, b in zip(pairs["c"], pairs["z"]):
        cls.append(eng.condition_class(a, b))
        toks = [t.strip() or " " for t in a.split(",")] if a != "" else []
        per = {eng.condition_class(t, b) for t in toks}
        mixed.append(len(per) > 1)
    pairs["cls"], pairs["mixed"] = cls, mixed
    m = key.merge(pairs, on=["c", "z"], how="left")
    return m["cls"].to_numpy(dtype=object), m["mixed"].to_numpy(dtype=bool)


# ------------------------------------------------------------------------------------------------ metrics
def metric_a(of1, prep, bars_n, K, open_ns, bars_available, raw, raw_cls, raw_u):
    w = of1.iloc[:K]
    tot = (w["vol_classified"] + w["vol_auction"] + w["vol_other_volume_only"] + w["vol_unknown_code"]).to_numpy()
    out = {"window_minutes": K, "window": f'09:30-{(pd.Timestamp(w["minute"].iloc[-1])).strftime("%H:%M")} ET',
           "engine_total_volume_window": int(tot.sum()), "engine_trades_window": int(w["n_trades"].sum())}
    if not bars_available:
        out["status"] = "UNAVAILABLE: no cached 1-min bars for this symbol-day (nothing fetched)"
        return out
    bv = w["bar_volume"].to_numpy()
    has = ~np.isnan(bv)
    diff = tot - np.where(has, bv, 0.0)
    exact, mism = has & (diff == 0), has & (diff != 0)
    ntr = w["n_trades"].to_numpy()
    out.update({
        "minutes_with_bar": int(has.sum()), "minutes_exact": int(exact.sum()), "minutes_mismatched": int(mism.sum()),
        "sum_bar_volume_minutes_with_bar": int(np.nansum(bv)),
        "sum_engine_volume_minutes_with_bar": int(tot[has].sum()),
        "bar_volume_minus_engine_volume_in_bar_minutes": int(np.nansum(bv) - tot[has].sum()),
    })
    # trade-count check against the bar's own `n`
    if bars_n is not None:
        kb = ((bars_n["t_ns"].to_numpy() - open_ns) // MIN_NS).astype(int)
        nk = np.full(len(of1), np.nan)
        ok = (kb >= 0) & (kb < len(of1))
        nk[kb[ok]] = bars_n["n"].to_numpy(dtype=float)[ok]
        nk = nk[:K]
        out["trade_count_minutes_exact_vs_bar_n"] = int((has & (ntr == nk)).sum())
        out["trade_count_minutes_mismatched_vs_bar_n"] = int((has & (ntr != nk)).sum())
    # worst minute + all mismatched minutes with the raw rows that could explain them
    mm = []
    for k in np.flatnonzero(mism):
        mt = pd.Timestamp(w["minute"].iloc[k])
        lo, hi = open_ns + k * MIN_NS, open_ns + (k + 1) * MIN_NS
        inmin = (raw["t_ns"].to_numpy() >= lo) & (raw["t_ns"].to_numpy() < hi)
        u_rows = raw.loc[inmin & raw_u, ["c", "z", "u", "p", "s"]]
        nu_rows = raw.loc[inmin & ~raw_u & (raw_cls == "no_update"), ["c", "z", "p", "s"]]
        same_size = raw.loc[inmin & (raw["s"].to_numpy() == abs(int(diff[k]))), ["t_ns", "c", "z", "u", "p", "s"]]
        mm.append({
            "minute": mt.strftime("%H:%M"), "engine_total": int(tot[k]), "bar_volume": int(bv[k]),
            "engine_minus_bar": int(diff[k]), "engine_n_trades": int(ntr[k]),
            "raw_u_flagged_rows_in_minute": int(len(u_rows)), "raw_u_flagged_shares": int(u_rows["s"].sum()),
            "raw_u_flagged_rows": u_rows.head(5).to_dict("records"),
            "raw_no_update_rows_in_minute": int(len(nu_rows)), "raw_no_update_shares": int(nu_rows["s"].sum()),
            "raw_rows_with_size_equal_to_abs_diff": same_size.head(5).to_dict("records"),
        })
    mm.sort(key=lambda r: -abs(r["engine_minus_bar"]))
    out["worst_minute"] = mm[0] if mm else None
    out["mismatched_minutes_detail"] = mm[:25]
    # minutes with trades but no bar
    nobar = (~has) & (ntr > 0)
    # price-updating rows per minute: classified without an `I` code, or auction (FAQ: G G G)
    pu = ((prep["cls"] == "classified") & ~prep["_has_i"]) | (prep["cls"] == "auction")
    kp = ((prep["t_ns"].to_numpy() - open_ns) // MIN_NS).astype(int)
    pu_k = np.bincount(kp[pu.to_numpy() & (kp >= 0) & (kp < len(of1))], minlength=len(of1))[:K]
    nb_idx = np.flatnonzero(nobar)
    out["minutes_with_trades_but_no_bar"] = {
        "count": int(nobar.sum()), "engine_volume": int(tot[nobar].sum()), "engine_trades": int(ntr[nobar].sum()),
        "share_of_window_engine_volume": share(tot[nobar].sum(), tot.sum()),
        "minutes_with_no_price_updating_row (expected rule)": int((pu_k[nb_idx] == 0).sum()),
        "minutes_that_DO_contain_a_price_updating_row (finding)": int((pu_k[nb_idx] > 0).sum()),
        "those_minutes": [pd.Timestamp(w["minute"].iloc[k]).strftime("%H:%M") for k in nb_idx[:40]],
    }
    out["minutes_with_bar_but_zero_engine_trades"] = int((has & (ntr == 0)).sum())
    out["minutes_without_bar_and_without_trades"] = int(((~has) & (ntr == 0)).sum())
    return out


def bridge(raw, raw_cls, raw_u_any, raw_u, raw_has_i, prep, of1, open_ns, close_ns, spike_comp):
    """(b): class volumes / counts: spike definition rebuilt from raw with the engine's condition_class, the spike's
    own numbers, and the engine's, linked by the four named reasons."""
    s = raw["s"].to_numpy(dtype="int64")
    inwin = (raw["t_ns"].to_numpy() >= open_ns) & (raw["t_ns"].to_numpy() < close_ns)
    # `raw_u_any` = every non-empty u (the spike's "u-flagged"); `raw_u` = rows the engine drops (D-Q48:
    # canceled / incorrect). "corrected" rows are in the spike's u-flagged class but stay in the engine population.
    old_nou = np.select(
        [raw_cls == "no_update", raw_cls == "unknown_code", raw_cls == "auction", raw_cls == "other_volume_only",
         (raw_cls == "classified") & raw_has_i],
        ["no-update", "unknown-code", "auction", "volume-only", "volume-only"], default="price+volume")
    old = np.where(raw_u_any, "u-flagged", old_nou)
    eff = np.where(raw_u, "u-flagged", old_nou)       # classes as the engine (D-Q48) sees them
    old_names = ["price+volume", "volume-only", "no-update", "auction", "u-flagged", "unknown-code"]
    rebuilt = {k: {"volume": int(s[old == k].sum()), "trades": int((old == k).sum())} for k in old_names}
    tot_v, tot_n = int(s.sum()), len(s)
    res = {"raw_file_total_volume": tot_v, "raw_file_total_trades": tot_n, "old_scheme_rebuilt_from_raw": rebuilt}
    if spike_comp is not None:
        res["spike_trade_composition"] = {k: {"volume": spike_comp["by_rule_class"][k]["volume"],
                                              "trades": spike_comp["by_rule_class"][k]["trades"],
                                              "volume_share": spike_comp["by_rule_class"][k]["volume_share"]}
                                          for k in old_names}
        res["spike_total_volume"], res["spike_total_trades"] = spike_comp["total_volume"], spike_comp["total_trades"]
        res["rebuilt_minus_spike"] = {k: {"volume": rebuilt[k]["volume"] - spike_comp["by_rule_class"][k]["volume"],
                                          "trades": rebuilt[k]["trades"] - spike_comp["by_rule_class"][k]["trades"]}
                                      for k in old_names}
        res["rebuilt_reproduces_spike_exactly"] = bool(
            all(v["volume"] == 0 and v["trades"] == 0 for v in res["rebuilt_minus_spike"].values())
            and tot_v == spike_comp["total_volume"] and tot_n == spike_comp["total_trades"])
    # reasons (in-window parts)
    odd = (eff == "volume-only") & (raw_cls == "classified") & raw_has_i       # odd-lot rows moved by D-Q33
    other = (eff == "volume-only") & (raw_cls == "other_volume_only")
    pred = {
        "classified": {"volume": int(s[(eff == "price+volume") & inwin].sum() + s[odd & inwin].sum()),
                       "trades": int(((eff == "price+volume") & inwin).sum() + (odd & inwin).sum())},
        "other_volume_only": {"volume": int(s[other & inwin].sum()), "trades": int((other & inwin).sum())},
        "auction": {"volume": int(s[(eff == "auction") & inwin].sum()), "trades": int(((eff == "auction") & inwin).sum())},
        "unknown_code": {"volume": int(s[(eff == "unknown-code") & inwin].sum()),
                         "trades": int(((eff == "unknown-code") & inwin).sum())},
    }
    meas_v = {k: int(of1["vol_" + k].sum()) for k in CLASS_NAMES}
    meas_n = prep.groupby("cls").size().to_dict()
    measured = {k: {"volume": meas_v[k], "trades": int(meas_n.get(k, 0))} for k in CLASS_NAMES}
    res["reasons_in_volume"] = {
        "D-Q33_odd_lots_moved_volume_only_to_classified (in window)": {"volume": int(s[odd & inwin].sum()),
                                                                       "trades": int((odd & inwin).sum())},
        "D-Q33_odd_lots_share_of_old_volume_only_volume": share(s[odd].sum(), s[eff == "volume-only"].sum()),
        "D-Q33_odd_lots_share_of_raw_file_volume": share(s[odd].sum(), tot_v),
        "D-Q40_out_of_window_removed": {k: {"volume": int(s[(eff == k) & ~inwin].sum()), "trades": int(((eff == k) & ~inwin).sum())}
                                        for k in ("price+volume", "volume-only", "auction", "unknown-code")},
        "D-Q39_no_update_dropped (all, any time)": rebuilt["no-update"],
        "D-Q48_u_canceled_or_incorrect_dropped (all, any time)": {"volume": int(s[raw_u].sum()), "trades": int(raw_u.sum())},
        "D-Q48_u_corrected_KEPT (all rows, any time)": {"volume": int(s[raw_u_any & ~raw_u].sum()), "trades": int((raw_u_any & ~raw_u).sum())},
        "D-Q48_u_corrected_KEPT_in_engine_window": {"volume": int(s[raw_u_any & ~raw_u & inwin].sum()), "trades": int((raw_u_any & ~raw_u & inwin).sum())},
        "D-Q48_u_corrected_kept_by_engine_class (in window)": {c: int(s[raw_u_any & ~raw_u & inwin & (raw_cls == c)].sum()) for c in ("classified", "auction", "other_volume_only", "unknown_code")},
        "D-Q39/D-Q45_unknown_code_rows (in window)": pred["unknown_code"],
    }
    res["engine_predicted_from_raw"], res["engine_measured"] = pred, measured
    res["engine_measured_minus_predicted"] = {k: {"volume": measured[k]["volume"] - pred[k]["volume"],
                                                  "trades": measured[k]["trades"] - pred[k]["trades"]} for k in CLASS_NAMES}
    res["bridge_fully_explained"] = all(v["volume"] == 0 and v["trades"] == 0
                                        for v in res["engine_measured_minus_predicted"].values())
    eng_tot_v = sum(meas_v.values())
    eng_tot_n = sum(m["trades"] for m in measured.values())
    res["engine_total_volume"], res["engine_total_trades"] = eng_tot_v, eng_tot_n
    res["engine_shares_of_engine_total"] = {k: {"volume": share(measured[k]["volume"], eng_tot_v),
                                                "trades": share(measured[k]["trades"], eng_tot_n)} for k in CLASS_NAMES}
    res["engine_shares_of_raw_file_total"] = {k: {"volume": share(measured[k]["volume"], tot_v),
                                                  "trades": share(measured[k]["trades"], tot_n)} for k in CLASS_NAMES}
    res["old_scheme_shares_of_raw_file_total"] = {k: {"volume": share(rebuilt[k]["volume"], tot_v),
                                                      "trades": share(rebuilt[k]["trades"], tot_n)} for k in old_names}
    return res


def lee_ready_block(prep, quotes, sym_day, date_str, spike_q7):
    a, b = QUOTE_WINDOWS[sym_day]
    lo, hi = et_ns(date_str, a), et_ns(date_str, b)
    t0 = _time.perf_counter()
    lr = eng.lee_ready_sides(prep, quotes)
    lr_seconds = _time.perf_counter() - t0
    tick = prep["side"].to_numpy().astype(int)
    isc = (prep["cls"] == "classified").to_numpy()
    t = prep["t_ns"].to_numpy()
    w = (t >= lo) & (t < hi)
    sz = prep["s"].to_numpy(dtype="int64")
    # independent reference (pandas merge_asof, strictly-before quote, integer micro-dollars)
    q = quotes[["t_ns", "bid_p", "ask_p"]].copy()
    q["_o"] = np.arange(len(q))
    q = q.sort_values(["t_ns", "_o"], kind="stable")
    left = pd.DataFrame({"t_ns": t, "p": prep["p"].to_numpy(dtype="float64"), "_r": np.arange(len(t))}).sort_values("t_ns", kind="stable")
    mg = pd.merge_asof(left, q.rename(columns={"t_ns": "qt"}), left_on="t_ns", right_on="qt",
                       direction="backward", allow_exact_matches=False).sort_values("_r")
    bid, ask = mg["bid_p"].to_numpy(dtype="float64"), mg["ask_p"].to_numpy(dtype="float64")
    nq = ~np.isfinite(mg["qt"].to_numpy(dtype="float64"))
    bad = ~nq & ~(np.isfinite(bid) & np.isfinite(ask) & (bid > 0) & (ask > 0))
    bi = np.rint(np.where(np.isfinite(bid), bid, 0) * 1e6).astype("int64")
    ai = np.rint(np.where(np.isfinite(ask), ask, 0) * 1e6).astype("int64")
    pi = np.rint(prep["p"].to_numpy(dtype="float64") * 1e6).astype("int64")
    locked = ~nq & ~bad & (bi == ai)
    crossed = ~nq & ~bad & (bi > ai)
    good = ~nq & ~bad & ~locked & ~crossed
    above, below = good & (2 * pi > bi + ai), good & (2 * pi < bi + ai)
    atmid = good & ~above & ~below
    ref = np.where(isc & above, 1, np.where(isc & below, -1, np.where(isc, tick, 0)))
    decided = isc & (above | below)
    reason = {"no_quote_before_trade": isc & nq, "zero_or_missing_quote": isc & bad, "locked_quote": isc & locked,
              "crossed_quote": isc & crossed, "at_midpoint": isc & atmid}
    pop = w & isc
    vol = int(sz[pop].sum())
    dec_v = int(sz[pop & decided].sum())
    agree_v = int(sz[pop & decided & (lr == tick) & (tick != 0)].sum())
    block = {
        "window_et": f"{a}-{b} (half-open)", "quotes_in_file": len(quotes),
        "engine_lee_ready_seconds": lr_seconds,
        "engine_lee_ready_equals_independent_reference_rows": int((lr[w] == ref[w]).sum()),
        "engine_lee_ready_differs_from_independent_reference_rows (finding if >0)": int((lr[w] != ref[w]).sum()),
        "engine_lee_ready_nonzero_outside_classified_rows (finding if >0)": int(((lr != 0) & ~isc).sum()),
        "classified_population": {"volume": vol, "trades": int(pop.sum())},
        "other_rows_in_window": {c: {"volume": int(sz[w & (prep['cls'] == c).to_numpy()].sum()),
                                     "trades": int((w & (prep['cls'] == c).to_numpy()).sum())}
                                 for c in ("auction", "other_volume_only", "unknown_code")},
        "quote_decided_volume": dec_v, "quote_decided_share_of_classified_volume": share(dec_v, vol),
        "agree_volume (quote-decided, LR side == tick side)": agree_v,
        "agree_share_of_quote_decided_volume": share(agree_v, dec_v),
        "quote_decided_rows_with_tick_side_0": int((pop & decided & (tick == 0)).sum()),
        "disagree_volume": int(sz[pop & decided & (lr != tick)].sum()),
        "fallback_to_tick_volume": {k: int(sz[pop & m].sum()) for k, m in reason.items()},
        "fallback_to_tick_share_of_classified_volume": {k: share(sz[pop & m].sum(), vol) for k, m in reason.items()},
        "fallback_spike_naming_crossed_or_zero_quote_share": share(sz[pop & (reason['zero_or_missing_quote'] | reason['crossed_quote'])].sum(), vol),
        "classified_rows_with_tick_side_0_in_window": int((pop & (tick == 0)).sum()),
    }
    # population reconciliation with the spike
    isI = prep["_has_i"].to_numpy()
    oth = w & (prep["cls"] == "other_volume_only").to_numpy()
    unk = w & (prep["cls"] == "unknown_code").to_numpy()
    sw = spike_q7["windows"]["quotes_" + sym_day]
    a4, ext = sw["a4_population"], sw["extended_population_incl_volume_only"]
    eng_a4_vol = int(sz[pop & ~isI].sum())
    eng_ext_vol = int(sz[pop].sum() + sz[oth].sum() + sz[unk].sum())
    block["population_vs_spike"] = {
        "engine_classified_volume": vol,
        "engine_classified_odd_lot_volume (rows with an `I` code, D-Q33)": int(sz[pop & isI].sum()),
        "engine_classified_minus_odd_lots": eng_a4_vol,
        "spike_a4_eligible_volume": a4["eligible_volume"], "a4_difference (engine classified-without-I minus spike A4)": eng_a4_vol - a4["eligible_volume"],
        "engine_classified_trades_without_I": int((pop & ~isI).sum()), "spike_a4_eligible_trades": a4["eligible_trades"],
        "engine_classified_plus_other_volume_only_plus_unknown_volume": eng_ext_vol,
        "spike_ext_eligible_volume": ext["eligible_volume"], "ext_difference (engine minus spike ext)": eng_ext_vol - ext["eligible_volume"],
        "engine_classified_plus_other_trades": int(pop.sum() + oth.sum() + unk.sum()), "spike_ext_eligible_trades": ext["eligible_trades"],
        "engine_auction_volume_in_window": block["other_rows_in_window"]["auction"]["volume"],
    }
    # replay of the spike's two populations with the engine's PUBLIC tick_rule_sides and the independent quote
    # reference: a4 = classified rows without an `I` code (tick run over them only), ext = classified + all
    # volume-only rows (tick run over them all, volume-only rows move the reference price). Whole-day tick run,
    # statistics on the window (ASSUMPTION: that is how the spike ran its own tick rule).
    refdir = np.where(above, 1, np.where(below, -1, 0))
    pr = prep["p"].to_numpy(dtype="float64")
    cls_arr = prep["cls"].to_numpy(dtype=object)

    def replay(rowmask):
        idx = np.flatnonzero(rowmask)
        tk = eng.tick_rule_sides(pr[idx])
        sel = w[idx]
        s_, dec, tk_, rd = sz[idx][sel], (refdir[idx] != 0)[sel], tk[sel], refdir[idx][sel]
        both = dec & (tk_ != 0)
        agree = both & (rd == tk_)
        return {"population_volume": int(s_.sum()), "population_trades": int(sel.sum()),
                "decided_share_of_population_volume": share(s_[dec].sum(), s_.sum()),
                "agree_share_of_both_classified_volume": share(s_[agree].sum(), s_[both].sum())}

    rp_a4 = replay(isc & ~isI)
    rp_ext = replay(isc | (cls_arr == "other_volume_only") | (cls_arr == "unknown_code"))
    block["replay_of_spike_populations"] = {"a4": rp_a4, "ext": rp_ext}
    # spike's lee_ready numbers for the same window
    def sp(popu):
        v = popu["quote_rule_variants"]["lee_ready"]
        fb = v["fallback_to_tick_by_reason"]
        return {"decided_share_of_population_volume": v["decided_share_of_population_volume"],
                "agree_share_of_both_classified_volume": v["agree_share_of_both_classified_volume"],
                "fallback_share_by_reason": {k: x["share_of_population_volume"] for k, x in fb.items()},
                "population_volume": popu["eligible_volume"]}
    block["spike_lee_ready_a4"], block["spike_lee_ready_ext"] = sp(a4), sp(ext)
    for nm, rp, spk in (("a4", rp_a4, block["spike_lee_ready_a4"]), ("ext", rp_ext, block["spike_lee_ready_ext"])):
        block["replay_of_spike_populations"][nm]["minus_spike_decided_share"] = (
            rp["decided_share_of_population_volume"] - spk["decided_share_of_population_volume"])
        block["replay_of_spike_populations"][nm]["minus_spike_agree_share"] = (
            rp["agree_share_of_both_classified_volume"] - spk["agree_share_of_both_classified_volume"])
    return block


def vwap_block(prep, of1, K, open_ns):
    w = of1.iloc[:K]
    kp = ((prep["t_ns"].to_numpy() - open_ns) // MIN_NS).astype(int)
    ok = (kp >= 0) & (kp < len(of1))
    p, s = prep["p"].to_numpy(dtype="float64"), prep["s"].to_numpy(dtype="float64")
    pu = (((prep["cls"] == "classified") & ~prep["_has_i"]) | (prep["cls"] == "auction")).to_numpy()
    n = len(of1)
    out = {}
    for name, m in (("A_all_rows_counting_in_bar_volume", ok), ("B_price_updating_rows_only (classified w/o `I`, auction)", ok & pu)):
        sp_ = np.bincount(kp[m], weights=p[m] * s[m], minlength=n)
        sv_ = np.bincount(kp[m], weights=s[m], minlength=n)
        tl = np.where(sv_ > 0, sp_ / np.where(sv_ > 0, sv_, 1), np.nan)
        vw = of1["vw"].to_numpy()
        sel = np.zeros(n, bool)
        sel[:K] = (sv_[:K] > 0) & np.isfinite(vw[:K])
        d = np.abs(tl[sel] - vw[sel])
        bps = d / vw[sel] * 1e4
        res = {"minutes_compared": int(sel.sum())}
        if sel.sum():
            kmax = int(np.flatnonzero(sel)[np.argmax(d)])
            res.update({
                "per_minute_abs_diff_usd": {"max": float(d.max()), "median": float(np.median(d)), "mean": float(d.mean()),
                                            "p90": float(np.percentile(d, 90))},
                "per_minute_abs_diff_bps": {"max": float(bps.max()), "median": float(np.median(bps)), "mean": float(bps.mean()),
                                            "p90": float(np.percentile(bps, 90))},
                "per_minute_minutes_with_diff_gt_0.5_cent": int((d > 0.005).sum()),
                "per_minute_worst_minute": pd.Timestamp(of1["minute"].iloc[kmax]).strftime("%H:%M"),
            })
        # cumulative trade-level VWAP vs the engine's running (bar-based) vwap
        cp, cv = np.cumsum(sp_), np.cumsum(sv_)
        cum = np.where(cv > 0, cp / np.where(cv > 0, cv, 1), np.nan)
        ev = of1["vwap"].to_numpy()
        sel2 = np.zeros(n, bool)
        sel2[:K] = np.isfinite(cum[:K]) & np.isfinite(ev[:K])
        if sel2.sum():
            d2 = np.abs(cum[sel2] - ev[sel2])
            b2 = d2 / ev[sel2] * 1e4
            res["cumulative_vs_engine_vwap"] = {
                "minutes_compared": int(sel2.sum()),
                "abs_diff_usd": {"max": float(d2.max()), "median": float(np.median(d2)), "mean": float(d2.mean())},
                "abs_diff_bps": {"max": float(b2.max()), "median": float(np.median(b2)), "mean": float(b2.mean())},
            }
        out[name] = res
    return out


def metric_e(of1, of5, K, bars_available):
    w = of1.iloc[:K]
    cvd = w["cvd"].to_numpy()
    cl = int(w["vol_classified"].sum())
    out = {
        "final_cvd (end of trade window)": int(cvd[-1]), "cvd_min": int(cvd.min()), "cvd_max": int(cvd.max()),
        "cvd_range": int(cvd.max() - cvd.min()),
        "classified_volume": cl, "unclassified_volume": int(w["unclassified_volume"].sum()),
        "unclassified_share_of_classified_volume": share(w["unclassified_volume"].sum(), cl),
        "buy_volume": int(w["buy_volume"].sum()), "sell_volume": int(w["sell_volume"].sum()),
    }
    nb = (K + 4) // 5 if K % 5 else K // 5
    w5 = of5.iloc[:nb]
    ar = w5["absorption_ratio"].to_numpy(dtype="float64")
    fin = ar[np.isfinite(ar)]
    out.update({
        "five_min_buckets_in_trade_window": int(len(w5)),
        "ar_nan_buckets": int(np.isnan(ar).sum()), "ar_valid_buckets": int(len(fin)),
        "ar_ge_2.0_buckets": int((fin >= 2.0).sum()),
        "absorption_flag_true_buckets": int(w5["absorption"].sum()),
        "absorption_flag_consistent_with_ar>=2": bool((w5["absorption"].to_numpy() == (np.nan_to_num(ar, nan=-1) >= 2.0)).all()),
        "ar_distribution": ({"min": float(fin.min()), "median": float(np.median(fin)),
                             "p90": float(np.percentile(fin, 90)), "max": float(fin.max())} if len(fin) else None),
        "buckets_without_ohlc": int(w5["h"].isna().sum()),
    })
    if not bars_available:
        out["ar_note"] = "UNAVAILABLE: no bars -> no OHLC -> every AR is NaN (D-Q42)"
    return out


# ------------------------------------------------------------------------------------------------ writing
# ---- D-Q50: trade-derived columns are missing outside the trades' time window (bar-derived columns stay)
TRADE_INT_COLS = ["vol_classified", "vol_auction", "vol_other_volume_only", "vol_unknown_code", "buy_volume",
                  "sell_volume", "unclassified_volume", "bar_delta", "cvd", "n_trades", "n_unknown_code"]
TRADE_FLOAT_COLS = ["absorption_ratio"]          # 5-min only
TRADE_BOOL_COLS = ["absorption"]                 # 5-min only


def _trade_cols(df):
    return [c for c in TRADE_INT_COLS + TRADE_FLOAT_COLS + TRADE_BOOL_COLS if c in df.columns]


def inside_window_flags(n_rows, level, K):
    """Boolean array: True where the row lies wholly inside the first K session minutes (the trades' window).
    1-min row k is the minute k; 5-min bucket b covers minutes 5b .. 5b+4 and is inside only if 5b+4 < K."""
    k = np.arange(n_rows)
    if level == "1min":
        return k < K
    if level == "5min":
        return (5 * k + 4) < K
    raise ValueError(level)


def mask_outside_trade_window(df, level, K, masked):
    """Copy of df for writing (D-Q50): the same schema for every file - trade-derived integer columns become
    pandas nullable Int64, `absorption` nullable boolean, `absorption_ratio` float64 - and, if `masked`, the
    trade-derived columns are <NA>/NaN on rows not wholly inside the first K minutes. Bar-derived columns are
    untouched. The input is never modified."""
    out = df.copy()
    for c in TRADE_INT_COLS:
        if c in out.columns:
            out[c] = out[c].astype("Int64")
    for c in TRADE_FLOAT_COLS:
        if c in out.columns:
            out[c] = out[c].astype("float64")
    for c in TRADE_BOOL_COLS:
        if c in out.columns:
            out[c] = out[c].astype("boolean")
    if masked:
        outside = ~inside_window_flags(len(out), level, K)
        for c in _trade_cols(out):
            out.loc[outside, c] = pd.NA if str(out[c].dtype) in ("Int64", "boolean") else np.nan
    return out


def selfcheck_masked(written, unmasked, level, K, masked):
    """Asserts (raises AssertionError): (1) no non-missing trade-derived value outside the window when masked;
    (2) in-window trade-derived values equal the unmasked engine output exactly (and are never missing for the
    integer / boolean columns); (3) every other column equals the engine output everywhere (NaN == NaN); (4) the
    dtype schema is the D-Q50 one. Returns a small summary dict."""
    assert len(written) == len(unmasked), "row count differs"
    assert list(written.columns) == list(unmasked.columns), "column set / order differs"
    inside = inside_window_flags(len(written), level, K) if masked else np.ones(len(written), bool)
    tc = _trade_cols(written)
    for c in tc:
        want = {"Int64": "Int64", "boolean": "boolean", "float64": "float64"}[
            "Int64" if c in TRADE_INT_COLS else "boolean" if c in TRADE_BOOL_COLS else "float64"]
        assert str(written[c].dtype) == want, f"{c}: dtype {written[c].dtype}, expected {want}"
        if masked and (~inside).any():
            assert written[c][~inside].isna().all(), f"{c}: non-missing value outside the trade window"
        u = unmasked[c]
        if c in TRADE_FLOAT_COLS:
            assert np.array_equal(written[c].to_numpy(float)[inside], u.to_numpy(float)[inside], equal_nan=True),                 f"{c}: in-window values differ from the engine output"
        else:
            assert not written[c][inside].isna().any(), f"{c}: missing value inside the trade window"
            assert np.array_equal(written[c][inside].to_numpy(dtype="int64" if c in TRADE_INT_COLS else bool),
                                  u[inside].to_numpy(dtype="int64" if c in TRADE_INT_COLS else bool)),                 f"{c}: in-window values differ from the engine output"
    for c in written.columns:
        if c in tc:
            continue
        a, b = written[c], unmasked[c]
        if pd.api.types.is_float_dtype(b):
            assert np.array_equal(a.to_numpy(float), b.to_numpy(float), equal_nan=True), f"{c}: bar-derived column changed"
        else:
            assert (a.to_numpy() == b.to_numpy()).all(), f"{c}: column changed"
    return {"rows": len(written), "rows_inside_window": int(inside.sum()), "rows_masked": int((~inside).sum()),
            "trade_columns_checked": len(tc), "passed": True}


def write_parquet(df, path: Path, meta: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    tab = pa.Table.from_pandas(df, preserve_index=False)
    md = dict(tab.schema.metadata or {})
    md.update({k.encode(): str(v).encode() for k, v in meta.items()})
    tab = tab.replace_schema_metadata(md)
    tmp = path.with_suffix(".parquet.tmp")
    pq.write_table(tab, tmp, compression="snappy")
    tmp.replace(path)


# ------------------------------------------------------------------------------------------------ main
def main():
    DERIVED.mkdir(parents=True, exist_ok=True)
    spike_results = json.loads((SPIKE / "results.json").read_text())
    engine_path = ROOT / "ofl" / "orderflow_engine.py"
    versions = {"python": sys.version.split()[0], "pandas": pd.__version__, "numpy": np.__version__, "pyarrow": pa.__version__}
    result = {
        "meta": {
            "ticket": "P2.3", "git_head": git("rev-parse", "HEAD"),
            "engine_file": "ofl/orderflow_engine.py", "engine_sha256": sha256_file(engine_path),
            "engine_git_status": git("status", "--porcelain", "--", "ofl/orderflow_engine.py") or "(clean)",
            "validate_script_sha256": sha256_file(Path(__file__)), "versions": versions,
            "network_used": False,
        },
        "symbol_days": {},
    }
    summary_rows = []
    for sym, date_str, bsrc, win, tkind in ITEMS:
        key = f"{sym}_{date_str}"
        t_start = _time.perf_counter()
        raw, slice_checks = load_trades(sym, date_str, tkind)
        bars, bars_n, bars_desc = load_bars(sym, date_str, bsrc)
        open_ns, close_ns, n_sess, last_hhmm = session_info(date_str)
        K = 120 if win == "ticks_0930_1129" else n_sess
        masked_out = win == "ticks_0930_1129"          # D-Q50: only the stock days (ticks stop at 11:30)
        entry = {"symbol": sym, "date": date_str, "trades_source": "slices x4 concatenated" if tkind == "slices" else f"data/spike/trades_{sym}_{date_str}.parquet",
                 "bars_source": bars_desc, "session_minutes": n_sess, "last_session_minute": last_hhmm,
                 "trade_window": ("09:30-11:29 (ticks stop at 11:30)" if win == "ticks_0930_1129"
                                  else f"09:30-{last_hhmm} (full session)"),
                 "raw_trades_rows": len(raw), "raw_trades_volume": int(raw["s"].sum())}
        if slice_checks is not None:
            entry["slice_concat_checks"] = slice_checks
        if sym in ("NEXA", "ORCU"):
            entry["bars_crosscheck_spike_vs_full1m"] = bars_crosscheck(sym, date_str)

        # ---- the engine, timed (no I/O inside)
        t0 = _time.perf_counter()
        prep = eng.prepare_trades(raw, date_str)
        of1 = eng.orderflow_1min(prep, bars, date_str)
        of5 = eng.add_absorption_ratio(eng.rollup_5min(of1))
        engine_seconds = _time.perf_counter() - t0
        entry["engine_seconds"] = engine_seconds
        entry["engine_rows"] = {"1min": len(of1), "5min": len(of5), "prepared_trades": len(prep)}

        # ---- derived files (D-Q44)
        meta = {"ofl.engine_sha256": result["meta"]["engine_sha256"], "ofl.symbol": sym, "ofl.date": date_str,
                "ofl.trade_window": entry["trade_window"], "ofl.bars_source": bars_desc,
                "ofl.masked_outside_trade_window": "true" if masked_out else "false",
                "ofl.note": "OHLC/vw/bands from bars (D-Q41); flow columns from ticks; D-Q50: trade-derived columns are "
                            "missing (NA/NaN) on rows not wholly inside the trade window"}
        p1 = DERIVED / "orderflow" / "1min" / date_str / f"{sym}.parquet"
        p5 = DERIVED / "orderflow" / "5min" / date_str / f"{sym}.parquet"
        # D-Q50: write masked COPIES; of1 / of5 stay the unmasked engine output used by every metric below
        w1 = mask_outside_trade_window(of1, "1min", K, masked_out)
        w5 = mask_outside_trade_window(of5, "5min", K, masked_out)
        write_parquet(w1, p1, meta)
        write_parquet(w5, p5, meta)
        entry["masking_selfcheck"] = {
            "masked_outside_trade_window": masked_out, "window_minutes_K": K,
            "1min_in_memory": selfcheck_masked(w1, of1, "1min", K, masked_out),
            "5min_in_memory": selfcheck_masked(w5, of5, "5min", K, masked_out),
            "1min_read_back": selfcheck_masked(pd.read_parquet(p1), of1, "1min", K, masked_out),
            "5min_read_back": selfcheck_masked(pd.read_parquet(p5), of5, "5min", K, masked_out)}
        entry["files"] = {str(p.relative_to(ROOT)).replace("\\", "/"): {"bytes": p.stat().st_size, "sha256": sha256_file(p)} for p in (p1, p5)}

        # ---- raw-row helpers (my own, from the public condition_class)
        raw_cls, raw_mixed = raw_classes(raw)
        u_str = raw["u"].fillna("").astype(str).str.strip() if "u" in raw.columns else pd.Series([""] * len(raw))
        raw_u_any = u_str.ne("").to_numpy()                       # spike's "u-flagged" = every non-empty u
        raw_u = u_str.isin(["canceled", "incorrect"]).to_numpy()  # D-Q48: the rows the engine drops
        assert not (raw_u_any & ~raw_u & (u_str != "corrected").to_numpy()).any(), "unexpected u value"
        raw_has_i = raw["c"].fillna("").astype(str).str.contains(I_RE, regex=True).to_numpy()
        prep = prep.copy()
        prep["_has_i"] = prep["c"].fillna("").astype(str).str.contains(I_RE, regex=True).to_numpy()
        entry["mixed_class_trades_D-Q46"] = {
            "trades": int((raw_mixed & ~raw_u).sum()), "volume": int(raw.loc[raw_mixed & ~raw_u, "s"].sum()),
            "by_resulting_class": {c: int(((raw_cls == c) & raw_mixed & ~raw_u).sum()) for c in
                                   ("no_update", "unknown_code", "auction", "other_volume_only", "classified")}}
        entry["unknown_code_trades (D-Q39/D-Q45)"] = int((raw_cls == "unknown_code").sum())
        entry["u_flag_rows (canceled/incorrect dropped, corrected kept - D-Q48)"] = {
            str(v): {"rows": int((raw["u"].fillna("").astype(str).str.strip() == v).sum()),
                     "shares": int(raw.loc[raw["u"].fillna("").astype(str).str.strip() == v, "s"].sum())}
            for v in sorted(set(raw["u"].fillna("").astype(str).str.strip()) - {""})} if "u" in raw.columns else {}

        # ---- (a)..(e)
        bars_ok = bsrc is not None
        entry["a_volume_vs_bars"] = metric_a(of1, prep, bars_n, K, open_ns, bars_ok, raw, raw_cls, raw_u)
        spike_comp = spike_results["trade_composition"].get(f"trades_{sym}_{date_str}")
        entry["b_class_shares"] = bridge(raw, raw_cls, raw_u_any, raw_u, raw_has_i, prep, of1, open_ns, close_ns, spike_comp)
        if key in QUOTE_WINDOWS:
            quotes = pd.read_parquet(SPIKE / f"quotes_{sym}_{date_str}.parquet")
            entry["c_lee_ready_vs_tick"] = lee_ready_block(prep, quotes, key, date_str, spike_results["q7"])
        else:
            entry["c_lee_ready_vs_tick"] = "n/a: no cached quote window for this symbol-day"
        entry["d_trade_vwap_vs_bar_vwap"] = (vwap_block(prep, of1, K, open_ns) if bars_ok
                                             else "UNAVAILABLE: no cached bars (no bar vwap)")
        entry["e_cvd_ar"] = metric_e(of1, of5, K, bars_ok)
        entry["seconds_incl_io_and_metrics"] = _time.perf_counter() - t_start
        result["symbol_days"][key] = entry
        a = entry["a_volume_vs_bars"]
        e = entry["e_cvd_ar"]
        print(f"{key:18s} trades={len(raw):>7,} engine={engine_seconds:6.2f}s "
              f"a: bars={a.get('minutes_with_bar', '-')} exact={a.get('minutes_exact', '-')} mism={a.get('minutes_mismatched', '-')} "
              f"nobar_tr={a.get('minutes_with_trades_but_no_bar', {}).get('count', '-') if isinstance(a.get('minutes_with_trades_but_no_bar'), dict) else '-'} "
              f"| bridge_ok={entry['b_class_shares']['bridge_fully_explained']} "
              f"| cvd={e['final_cvd (end of trade window)']} ar_nan={e['ar_nan_buckets']} ar>=2={e['ar_ge_2.0_buckets']}", flush=True)

    tmp = OUT_JSON.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(clean(result), indent=1, allow_nan=False), encoding="utf-8")
    tmp.replace(OUT_JSON)
    print("wrote", OUT_JSON.relative_to(ROOT), OUT_JSON.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
