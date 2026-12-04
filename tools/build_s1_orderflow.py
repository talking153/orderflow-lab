"""Build the S1 order-flow bars for every symbol-day (ticket P4.4).

Purpose
-------
For each trading day D that has a downloaded tick file and each of that day's top-20 symbols:

    prepared = prepare_trades(ticks of the symbol, D)            (engine, unchanged)
    bars     = normalize_bars(orb-sip full1m rows of the symbol)
    of1      = orderflow_1min(prepared, bars, D)
    of5      = add_absorption_ratio(rollup_5min(of1))

and write both frames with the D-Q50 masking (trade window 09:30-11:29 = 120 one-minute rows; 5-minute buckets
09:30-11:25) through ofl/orderflow_io.py, self-checked in memory and again on the file read back. A manifest has
one row per symbol-day. There is NO strategy logic here: no opening-range level, breakout, signal, entry or P&L.
`or_complete` is only the D-Q64 data-availability flag (all 15 one-minute bars 09:30-09:44 present).

Commands
--------
    build [--days D ...] [--start D] [--end D] [--out DIR] [--orderflow-dir DIR] [--workers N<=4] [--force]
    qa    [--out DIR]

Layout under --out (default data/derived/s1)
    manifest.parquet              one row per symbol-day (assembled from manifest_parts/, deterministic)
    manifest_parts/<D>.parquet    one shard per day, written atomically after the day's files
    orderflow/{1min,5min}/<D>/<SYMBOL>.parquet   (override the directory with --orderflow-dir)
    build_timings.json            timings of the last `build` invocation (not deterministic)
    build_qa.json                 written by `qa`

Inputs are read only: data/s1/ticks/<D>.parquet, data/orbsip/raw/full1m/<D>.parquet,
data/orbsip/selection/top20_<D>.parquet. Nothing else is read; no network; .env is never touched.

Resumable: a symbol-day is skipped when its manifest row has status "ok", the sha256 of the three day source
files and of the engine file equal the row's, and both output files exist (`--force` rebuilds everything).
Outputs are deterministic (no timestamp is written into a parquet file or the manifest).

Manifest columns
    date, symbol, rank, rvol                       from the top-20 file
    n_trades_prepared                              rows of prepare_trades (after the D-Q48 u rule / no-update drop)
    or_complete                                    all 15 one-minute bars 09:30-09:44 present (D-Q64)
    bars_present, bars_in_window                   one-minute bars in the whole session / in 09:30-11:29
    minutes_trades_no_bar                          minutes 09:30-11:29 with prepared trades but no bar
    volume_exact_minutes, volume_mismatched_minutes  engine total volume (vol_classified + vol_auction +
                                                   vol_other_volume_only + vol_unknown_code) vs bar volume on the
                                                   minutes 09:30-11:29 that have a bar
    trade_window_minutes                           K (120)
    status                                         "ok" or the error text (such a row has no files)
    ticks_sha256, bars_sha256, top20_sha256, engine_sha256   provenance / resume key
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ofl import orderflow_engine as eng                                   # noqa: E402
from ofl import orderflow_io as oio                                       # noqa: E402
from ofl.config import atomic_write_parquet, atomic_write_text            # noqa: E402

DEFAULT_OUT = ROOT / "data" / "derived" / "s1"
DEFAULT_TICKS = ROOT / "data" / "s1" / "ticks"
DEFAULT_FULL1M = ROOT / "data" / "orbsip" / "raw" / "full1m"
DEFAULT_SELECTION = ROOT / "data" / "orbsip" / "selection"
ENGINE_FILE = ROOT / "ofl" / "orderflow_engine.py"

MAX_WORKERS = 4
OR_MINUTES = 15                     # 09:30 ... 09:44
TRADE_WINDOW_LABEL = "09:30-11:29 (ticks stop at 11:30)"
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
VOL_COLS = ("vol_classified", "vol_auction", "vol_other_volume_only", "vol_unknown_code")

MANIFEST_COLUMNS = ("date", "symbol", "rank", "rvol", "n_trades_prepared", "or_complete", "bars_present",
                    "bars_in_window", "minutes_trades_no_bar", "volume_exact_minutes",
                    "volume_mismatched_minutes", "trade_window_minutes", "status", "ticks_sha256",
                    "bars_sha256", "top20_sha256", "engine_sha256")
_INT_COLS = ("n_trades_prepared", "bars_present", "bars_in_window", "minutes_trades_no_bar",
             "volume_exact_minutes", "volume_mismatched_minutes", "trade_window_minutes")

# Tick QA of the download (docs/decisions.md / internal work log row 212), quoted by the ticket as the expectation.
TICK_QA_REFERENCE = {"mismatched_minutes": 26, "symbol_days_with_mismatch": 24}


class Paths(NamedTuple):
    ticks_dir: Path
    full1m_dir: Path
    selection_dir: Path
    out_dir: Path
    orderflow_dir: Path

    @property
    def parts_dir(self):
        return self.out_dir / "manifest_parts"

    @property
    def manifest_path(self):
        return self.out_dir / "manifest.parquet"


def make_paths(out=None, orderflow_dir=None, ticks_dir=None, full1m_dir=None, selection_dir=None) -> Paths:
    out = Path(out) if out else DEFAULT_OUT
    return Paths(Path(ticks_dir) if ticks_dir else DEFAULT_TICKS,
                 Path(full1m_dir) if full1m_dir else DEFAULT_FULL1M,
                 Path(selection_dir) if selection_dir else DEFAULT_SELECTION,
                 out,
                 Path(orderflow_dir) if orderflow_dir else out / "orderflow")


def flow_path(paths: Paths, level: str, day: str, symbol: str) -> Path:
    return paths.orderflow_dir / level / day / f"{symbol}.parquet"


# ------------------------------------------------------------------------------------------------ manifest rows
def _empty_row(day, symbol, rank, rvol, status, shas):
    row = {"date": pd.Timestamp(day), "symbol": symbol, "rank": int(rank), "rvol": float(rvol),
           "n_trades_prepared": None, "or_complete": None, "bars_present": None, "bars_in_window": None,
           "minutes_trades_no_bar": None, "volume_exact_minutes": None, "volume_mismatched_minutes": None,
           "trade_window_minutes": None, "status": status}
    row.update(shas)
    return row


def rows_to_frame(rows) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=list(MANIFEST_COLUMNS))
    df["date"] = pd.to_datetime(df["date"]).astype("datetime64[ns]")
    df["symbol"] = df["symbol"].astype(object)
    df["rank"] = df["rank"].astype("int64")
    df["rvol"] = df["rvol"].astype("float64")
    for c in _INT_COLS:
        df[c] = df[c].astype("Int64")
    df["or_complete"] = df["or_complete"].astype("boolean")
    for c in ("status", "ticks_sha256", "bars_sha256", "top20_sha256", "engine_sha256"):
        df[c] = df[c].astype(object)
    return df.sort_values(["date", "rank", "symbol"], kind="stable").reset_index(drop=True)


def flow_stats(of1: pd.DataFrame, k: int) -> dict:
    """Manifest numbers from an (unmasked) 1-min engine frame; k = trade-window minutes."""
    has_bar = of1["bar_volume"].notna().to_numpy()
    eng_vol = sum(of1[c].to_numpy(dtype="int64") for c in VOL_COLS)
    bar_vol = of1["bar_volume"].fillna(0).to_numpy(dtype="int64")
    n_tr = of1["n_trades"].to_numpy(dtype="int64")
    w = slice(0, k)
    exact = has_bar[w] & (eng_vol[w] == bar_vol[w])
    mism = has_bar[w] & (eng_vol[w] != bar_vol[w])
    return {
        "bars_present": int(has_bar.sum()),
        "bars_in_window": int(has_bar[w].sum()),
        "or_complete": bool(len(has_bar) >= OR_MINUTES and has_bar[:OR_MINUTES].all()),
        "minutes_trades_no_bar": int((~has_bar[w] & (n_tr[w] > 0)).sum()),
        "volume_exact_minutes": int(exact.sum()),
        "volume_mismatched_minutes": int(mism.sum()),
    }


def build_symbol_day(day, symbol, rank, rvol, ticks_sym, bars_sym, paths: Paths, shas: dict) -> dict:
    """Engine + D-Q50 writes for one symbol-day; returns its manifest row. Never raises for data problems: any
    exception (engine ValueError, failed self-check, I/O) becomes the row's `status` and the symbol-day's files are
    removed so that the files on disk are exactly the status == "ok" rows."""
    p1, p5 = flow_path(paths, "1min", day, symbol), flow_path(paths, "5min", day, symbol)
    try:
        prepared = eng.prepare_trades(ticks_sym, day)
        bars = eng.normalize_bars(bars_sym)
        of1 = eng.orderflow_1min(prepared, bars, day)
        of5 = eng.add_absorption_ratio(eng.rollup_5min(of1))
        k = min(oio.WINDOW_MINUTES_STOCK, len(of1))
        stats = flow_stats(of1, k)
        meta = {"ofl.engine_sha256": shas["engine_sha256"], "ofl.symbol": symbol, "ofl.date": day,
                "ofl.rank": int(rank), "ofl.trade_window": TRADE_WINDOW_LABEL, "ofl.window_minutes": k,
                "ofl.masked_outside_trade_window": "true",
                "ofl.ticks_sha256": shas["ticks_sha256"], "ofl.bars_sha256": shas["bars_sha256"],
                "ofl.top20_sha256": shas["top20_sha256"], "ofl.built_by": "tools/build_s1_orderflow.py",
                "ofl.note": "OHLC/vw/bands from bars (D-Q41); flow columns from ticks; D-Q50: trade-derived "
                            "columns are missing (NA/NaN) on rows not wholly inside the trade window"}
        oio.write_checked(of1, "1min", k, True, p1, meta)
        oio.write_checked(of5, "5min", k, True, p5, meta)
        row = _empty_row(day, symbol, rank, rvol, "ok", shas)
        row.update(stats)
        row["n_trades_prepared"] = int(len(prepared))
        row["trade_window_minutes"] = int(k)
        return row
    except Exception as e:                                               # noqa: BLE001 - recorded, not hidden
        for p in (p1, p5):
            try:
                p.unlink()
            except FileNotFoundError:
                pass
        return _empty_row(day, symbol, rank, rvol, ("%s: %s" % (type(e).__name__, e))[:300], shas)


# ------------------------------------------------------------------------------------------------ one day
def _day_files(paths: Paths, day: str):
    return (paths.ticks_dir / f"{day}.parquet", paths.full1m_dir / f"{day}.parquet",
            paths.selection_dir / f"top20_{day}.parquet")


def _row_current(row: pd.Series, shas: dict, paths: Paths) -> bool:
    if row["status"] != "ok":
        return False
    for key in ("ticks_sha256", "bars_sha256", "top20_sha256", "engine_sha256"):
        if row[key] != shas[key]:
            return False
    day = row["date"].strftime("%Y-%m-%d")
    return all(flow_path(paths, lv, day, row["symbol"]).exists() for lv in ("1min", "5min"))


def build_day(day: str, paths: Paths, engine_sha: str, force: bool = False) -> dict:
    """Builds one day (what a pool worker runs). Returns {"day", "rows", "timings", "skipped", "day_error",
    "seconds"}. Writes the day's shard only when no day-level error happened."""
    t_day = time.perf_counter()
    f_ticks, f_bars, f_top = _day_files(paths, day)
    out = {"day": day, "rows": [], "timings": {}, "skipped": [], "day_error": None, "seconds": 0.0}
    try:
        for f in (f_ticks, f_bars, f_top):
            if not f.exists():
                raise FileNotFoundError("missing input file %s" % f)
        shas = {"ticks_sha256": oio.sha256_file(f_ticks), "bars_sha256": oio.sha256_file(f_bars),
                "top20_sha256": oio.sha256_file(f_top), "engine_sha256": engine_sha}
        top = pd.read_parquet(f_top).sort_values(["rank", "symbol"], kind="stable").reset_index(drop=True)
        if top["symbol"].duplicated().any():
            raise ValueError("duplicate symbols in %s" % f_top.name)

        old = {}
        shard = paths.parts_dir / f"{day}.parquet"
        if shard.exists() and not force:
            try:
                prev = pd.read_parquet(shard)
                old = {r["symbol"]: r for _, r in prev.iterrows() if _row_current(r, shas, paths)}
            except Exception:                                            # noqa: BLE001 - unreadable shard: rebuild
                old = {}
        todo = [r for _, r in top.iterrows() if r["symbol"] not in old]

        ticks_by, bars_by = {}, {}
        if todo:
            ticks = pd.read_parquet(f_ticks)
            bars = pd.read_parquet(f_bars)
            ticks_by = {s: g for s, g in ticks.groupby("symbol", sort=False)}
            bars_by = {s: g for s, g in bars.groupby("symbol", sort=False)}
            empty_t, empty_b = ticks.iloc[0:0], bars.iloc[0:0]

        rows = []
        for _, r in top.iterrows():
            sym = r["symbol"]
            if sym in old:
                rows.append(old[sym].to_dict())
                out["skipped"].append(sym)
                continue
            t0 = time.perf_counter()
            rows.append(build_symbol_day(day, sym, r["rank"], r["rvol"], ticks_by.get(sym, empty_t),
                                         bars_by.get(sym, empty_b), paths, shas))
            out["timings"][sym] = time.perf_counter() - t0
        out["rows"] = rows
        atomic_write_parquet(rows_to_frame(rows), paths.parts_dir / f"{day}.parquet")
    except Exception as e:                                               # noqa: BLE001
        out["day_error"] = ("%s: %s" % (type(e).__name__, e))[:300]
        out["rows"] = []
    out["seconds"] = time.perf_counter() - t_day
    return out


def _build_day_star(args):
    return build_day(*args)


# ------------------------------------------------------------------------------------------------ build / qa
def list_days(paths: Paths):
    return sorted(p.stem for p in paths.ticks_dir.glob("*.parquet") if DAY_RE.match(p.stem))


def select_days(paths: Paths, days=None, start=None, end=None):
    avail = list_days(paths)
    if days:
        bad = [d for d in days if d not in set(avail)]
        if bad:
            raise SystemExit("no tick file for requested day(s): %s" % ", ".join(bad))
        return sorted(set(days))
    return [d for d in avail if (start is None or d >= start) and (end is None or d <= end)]


def assemble_manifest(paths: Paths) -> pd.DataFrame:
    parts = sorted(paths.parts_dir.glob("*.parquet")) if paths.parts_dir.exists() else []
    frames = [pd.read_parquet(p) for p in parts]
    df = rows_to_frame([]) if not frames else rows_to_frame(pd.concat(frames, ignore_index=True).to_dict("records"))
    atomic_write_parquet(df, paths.manifest_path)
    return df


def run_build(paths: Paths, days, engine_sha: str, workers: int = 1, force: bool = False, log=print) -> dict:
    if not 1 <= workers <= MAX_WORKERS:
        raise ValueError("workers must be 1..%d" % MAX_WORKERS)
    t0 = time.perf_counter()
    jobs = [(d, paths, engine_sha, force) for d in days]
    results = {}
    if workers == 1 or len(jobs) <= 1:
        for j in jobs:
            results[j[0]] = _build_day_star(j)
            _log_day(results[j[0]], log)
    else:
        with cf.ProcessPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(_build_day_star, j): j[0] for j in jobs}
            for fut in cf.as_completed(futs):
                results[futs[fut]] = fut.result()
                _log_day(results[futs[fut]], log)
    manifest = assemble_manifest(paths)
    wall = time.perf_counter() - t0
    sym_secs = [s for r in results.values() for s in r["timings"].values()]
    summary = {
        "days_requested": len(days), "workers": workers, "wall_seconds": wall,
        "symbol_days_built": len(sym_secs), "symbol_days_skipped": sum(len(r["skipped"]) for r in results.values()),
        "mean_seconds_per_built_symbol_day": float(np.mean(sym_secs)) if sym_secs else None,
        "day_errors": {d: r["day_error"] for d, r in sorted(results.items()) if r["day_error"]},
        "symbol_day_errors": sum(1 for r in results.values() for x in r["rows"] if x["status"] != "ok"),
        "manifest_rows": int(len(manifest)),
    }
    timings = {"generated_utc": datetime.now(timezone.utc).isoformat(), "summary": summary,
               "days": {d: {"seconds": r["seconds"], "skipped": r["skipped"], "day_error": r["day_error"],
                            "symbol_seconds": r["timings"]} for d, r in sorted(results.items())}}
    atomic_write_text(paths.out_dir / "build_timings.json", json.dumps(timings, indent=1))
    return summary


def _log_day(res, log):
    n_err = sum(1 for x in res["rows"] if x["status"] != "ok")
    log("%s  built=%2d skipped=%2d errors=%d %s  %.1fs" % (
        res["day"], len(res["timings"]), len(res["skipped"]), n_err,
        ("DAY ERROR: " + res["day_error"]) if res["day_error"] else "", res["seconds"]))


def run_qa(paths: Paths) -> dict:
    mp = paths.manifest_path
    if not mp.exists():
        raise SystemExit("no manifest at %s (run `build` first)" % mp)
    m = pd.read_parquet(mp)
    ok = m["status"] == "ok"
    mok = m[ok]
    per_day = m.groupby("date").size()
    missing_files = []
    for _, r in mok.iterrows():
        d = r["date"].strftime("%Y-%m-%d")
        for lv in ("1min", "5min"):
            if not flow_path(paths, lv, d, r["symbol"]).exists():
                missing_files.append("%s/%s/%s" % (lv, d, r["symbol"]))
    mism = mok["volume_mismatched_minutes"].astype("int64")
    exact = mok["volume_exact_minutes"].astype("int64")
    avail = list_days(paths) if paths.ticks_dir.exists() else []
    mdays = {d.strftime("%Y-%m-%d") for d in m["date"].unique()}
    errors = [{"date": r["date"].strftime("%Y-%m-%d"), "symbol": r["symbol"], "status": r["status"]}
              for _, r in m[~ok].iterrows()]
    qa = {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "out_dir": str(paths.out_dir), "manifest_rows": int(len(m)),
        "counts": {
            "days_in_manifest": len(mdays), "days_with_tick_file": len(avail),
            "days_without_manifest_rows": sorted(set(avail) - mdays)[:50],
            "days_without_manifest_rows_n": len(set(avail) - mdays),
            "symbol_days": int(len(m)), "ok": int(ok.sum()), "error": int((~ok).sum()),
            "days_not_20_rows": {d.strftime("%Y-%m-%d"): int(n) for d, n in per_day.items() if n != 20},
            "zero_trade_symbol_days": int((mok["n_trades_prepared"] == 0).sum()),
            "missing_output_files_for_ok_rows": missing_files[:50], "missing_output_files_n": len(missing_files),
        },
        "or_complete": {"true": int((mok["or_complete"] == True).sum()),            # noqa: E712
                        "false": int((mok["or_complete"] == False).sum())},         # noqa: E712
        "volume_vs_bars_minutes_0930_1129": {
            "exact": int(exact.sum()), "mismatched": int(mism.sum()),
            "compared": int(exact.sum() + mism.sum()), "symbol_days_with_mismatch": int((mism > 0).sum()),
            "minutes_trades_no_bar": int(mok["minutes_trades_no_bar"].astype("int64").sum()),
            "tick_qa_reference": TICK_QA_REFERENCE,
            "matches_tick_qa_reference": bool(int(mism.sum()) == TICK_QA_REFERENCE["mismatched_minutes"]
                                              and int((mism > 0).sum())
                                              == TICK_QA_REFERENCE["symbol_days_with_mismatch"]),
        },
        "bars_present": ({"min": int(mok["bars_present"].min()), "median": float(mok["bars_present"].median()),
                          "max": int(mok["bars_present"].max())} if len(mok) else None),
        "engine_sha256_values": sorted(m["engine_sha256"].dropna().unique().tolist()),
        "errors_n": len(errors), "errors": errors[:200],
    }
    atomic_write_text(paths.out_dir / "build_qa.json", json.dumps(qa, indent=1))
    return qa


# ------------------------------------------------------------------------------------------------ CLI
def _parser():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("build", "qa"):
        p = sub.add_parser(name)
        p.add_argument("--out", default=None, help="output root (default data/derived/s1)")
        p.add_argument("--orderflow-dir", default=None, help="directory of the {1min,5min}/<D>/<SYMBOL>.parquet "
                                                              "files (default <out>/orderflow)")
        p.add_argument("--ticks-dir", default=None)
        p.add_argument("--full1m-dir", default=None)
        p.add_argument("--selection-dir", default=None)
        if name == "build":
            p.add_argument("--days", nargs="+", default=None, metavar="YYYY-MM-DD")
            p.add_argument("--start", default=None)
            p.add_argument("--end", default=None)
            p.add_argument("--workers", type=int, default=MAX_WORKERS, help="1..4")
            p.add_argument("--force", action="store_true", help="rebuild even when the manifest row is current")
    return ap


def main(argv=None) -> int:
    a = _parser().parse_args(argv)
    paths = make_paths(a.out, a.orderflow_dir, a.ticks_dir, a.full1m_dir, a.selection_dir)
    if a.cmd == "build":
        days = select_days(paths, a.days, a.start, a.end)
        engine_sha = oio.sha256_file(ENGINE_FILE)
        print("build: %d day(s), workers=%d, out=%s, orderflow=%s" % (len(days), a.workers, paths.out_dir,
                                                                         paths.orderflow_dir), flush=True)
        s = run_build(paths, days, engine_sha, a.workers, a.force, log=lambda x: print(x, flush=True))
        print(json.dumps(s, indent=1))
        return 1 if (s["day_errors"] or s["symbol_day_errors"]) else 0
    qa = run_qa(paths)
    print(json.dumps({k: qa[k] for k in ("counts", "or_complete", "volume_vs_bars_minutes_0930_1129",
                                         "errors_n")}, indent=1))
    return 1 if qa["errors_n"] else 0


if __name__ == "__main__":
    sys.exit(main())
