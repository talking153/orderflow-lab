"""Writer helpers for the derived order-flow files: D-Q50 masking, one schema, self-check, atomic parquet write.

Purpose
-------
The engine (ofl/orderflow_engine.py) does no I/O. These helpers turn its unmasked 1-min / 5-min frames into the
files that downstream code reads, so the tool that builds all symbol-days (tools/build_s1_orderflow.py) and any
later consumer import ONE implementation of the D-Q50 rule:

* trade-derived columns (volumes by class, buy/sell/unclassified, bar_delta, cvd, n_trades, n_unknown_code,
  absorption_ratio, absorption) are NA/NaN on every row that is not wholly inside the trades' time window
  (stocks: ticks stop at 11:30, so 1-min rows from 11:30 and 5-min buckets from 11:30 are masked);
* bar-derived columns (o h l c bar_volume vw vwap vwap_sd bands) are never masked;
* the dtype schema is the same for every file: trade-derived integers = pandas nullable Int64, `absorption` =
  nullable boolean, `absorption_ratio` = float64.

PROVENANCE (copies, do not edit independently)
----------------------------------------------
TRADE_INT_COLS, TRADE_FLOAT_COLS, TRADE_BOOL_COLS, _trade_cols, inside_window_flags, mask_outside_trade_window,
selfcheck_masked, write_parquet and sha256_file are copies of the functions of the same name in
tools/validate_engine.py (the P2.3 validation script, D-Q50 writer), whose sha256 at the time of copying was
    74c72b67969dd821faec6e0309c6c117a0313b2669e3a3bc8b42d9e986ffd8bd
The logic is unchanged; only (a) two over-long assert lines of selfcheck_masked were re-wrapped and (b) the
assertion messages were left as they were. tests/test_build_s1_orderflow.py compares the copies with the originals
on constructed frames. `write_checked` is new (self-check in memory and again on the file read back, written
through a temporary file and renamed only after both checks passed).
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

__all__ = ["TRADE_INT_COLS", "TRADE_FLOAT_COLS", "TRADE_BOOL_COLS", "WINDOW_MINUTES_STOCK", "sha256_file",
           "inside_window_flags", "mask_outside_trade_window", "selfcheck_masked", "write_parquet",
           "write_checked"]

# 09:30-11:29 = 120 one-minute rows hold ticks for the S1 stocks (D-Q8 / D-Q50). Not part of the copied code.
WINDOW_MINUTES_STOCK = 120


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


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
            assert np.array_equal(written[c].to_numpy(float)[inside], u.to_numpy(float)[inside],
                                  equal_nan=True), f"{c}: in-window values differ from the engine output"
        else:
            assert not written[c][inside].isna().any(), f"{c}: missing value inside the trade window"
            assert np.array_equal(written[c][inside].to_numpy(dtype="int64" if c in TRADE_INT_COLS else bool),
                                  u[inside].to_numpy(dtype="int64" if c in TRADE_INT_COLS else bool)), \
                f"{c}: in-window values differ from the engine output"
    for c in written.columns:
        if c in tc:
            continue
        a, b = written[c], unmasked[c]
        if pd.api.types.is_float_dtype(b):
            assert np.array_equal(a.to_numpy(float), b.to_numpy(float), equal_nan=True), \
                f"{c}: bar-derived column changed"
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


# ------------------------------------------------------------------------------------------------ new
def write_checked(unmasked, level, K, masked, path: Path, meta: dict):
    """D-Q50 write of one engine frame: mask a copy, self-check it in memory, write it to a temporary file
    next to `path`, read the temporary file back and self-check that too, and only then rename it to `path`.
    Any AssertionError (or I/O error) leaves `path` untouched and removes the temporary file; the exception is
    re-raised. Returns {"in_memory": summary, "read_back": summary}. Deterministic: no timestamp is written."""
    path = Path(path)
    written = mask_outside_trade_window(unmasked, level, K, masked)
    in_mem = selfcheck_masked(written, unmasked, level, K, masked)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-%d" % os.getpid())
    try:
        tab = pa.Table.from_pandas(written, preserve_index=False)
        md = dict(tab.schema.metadata or {})
        md.update({k.encode(): str(v).encode() for k, v in meta.items()})
        pq.write_table(tab.replace_schema_metadata(md), tmp, compression="snappy")
        back = selfcheck_masked(pd.read_parquet(tmp), unmasked, level, K, masked)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return {"in_memory": in_mem, "read_back": back}
