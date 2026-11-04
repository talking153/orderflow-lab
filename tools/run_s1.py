"""Card P4.7 - the S1 runner: `run_s1.py is` (check only) and `run_s1.py oos` (the verdict, run ONCE).

Launched by the Foreman from a frozen, committed tree. Research only, no order code (D-Q23); no network. Modelled on
tools/run_s2.py including its P3.3d hardening (the guard functions are copied, not imported, so that this file is
self-contained and its sha256 covers them).

Periods (D-Q2, D-Q62, D-Q66): IS 2024-01-02 -> 2025-03-31 (check only, D-Q28); OOS 2025-04-01 -> END (END = the `end` of
data/s1/run_config.json = 2026-10-12). Separate runs, each from $25,000.

Inputs (all read-only; the data/ tree root is injectable)
  data/derived/s1/manifest.parquet (13,940 rows, every status "ok", ONE engine sha256 equal to the current
  ofl/orderflow_engine.py) and data/derived/s1/orderflow/{1min,5min}/<D>/<SYMBOL>.parquet (D-Q50 masked order-flow
  frames); data/orbsip/selection/top20_<D>.parquet (rank, rvol); data/orbsip/raw/daily_raw/*.parquet (SSR, D-Q22);
  data/s2/bars/all/<YYYY-MM>.parquet (SPY adjusted last-regular-minute closes, D-Q69); for the Lee-Ready comparison
  (D-Q68, S1-R5) docs/reference/s1_leeready_sample.csv, data/s1/ticks/<D>.parquet, data/s1/quotes/<D>_<SYM>.parquet and
  data/orbsip/raw/full1m/<D>.parquet.

Runs per period (ofl.s1_backtest): MAIN (1 tick) with ofl.metrics.compute_metrics / evaluate_criteria, labelled
"check only - not a verdict" (IS) / "VERDICT" (OOS); STRESS (2 ticks, D-Q21) and SSR diagnostic (1 tick; `exclude` removes
SHORT trades whose symbol-day has ssr_active at the entry, S1-R4, D-Q22) with metrics as information; buy-and-hold SPY
(D-Q69); the Lee-Ready comparison on the D-Q68 sample symbol-days inside the period (signal side/bucket and r_multiple
under tick-rule vs Lee-Ready sides, no sizing, not judged).

Pre-registration guards (every refusal exits with code 2 and writes nothing):
  * clean tree for tracked files AND nothing untracked/modified under ofl/ tools/ tests/ docs/; a git error is a refusal;
  * results/<period> must not exist (a period runs once); `oos` needs a readable results/is/summary.json recording the same
    HEAD and the same sha256 of ofl/s1_backtest.py, ofl/orderflow_engine.py, tools/run_s1.py, the manifest and
    data/s1/run_config.json;
  * the manifest must be complete (row count, all "ok", one engine sha256 = the current engine file);
  * every input listed above must exist; rank and rvol of top20 must agree with the manifest;
  * INPUT FINGERPRINT (P4.7b): before any computation both `is` and `oos` hash (streaming sha256) EVERY file the runner reads
    for the UNION of both periods - all order-flow files of the union's symbol-days, the manifest, run_config.json, the
    top-20 files, every daily_raw file, the data/s2 month files, the Lee-Ready sample CSV and, for the sample days, the tick,
    quote and full1m files - into a sorted list of (relative path, sha256) and one combined sha256. The list goes to
    results/<period>/input_fingerprint.json, the combined hash and file count to summary.json; `oos` refuses unless its
    combined hash equals the IS run's, so no input can change between the two runs.
Output: data/s1/results/<period>/summary.json, input_fingerprint.json plus CSVs; written into a temporary directory renamed
on success; a failed write leaves neither a partial period nor an empty results/.

Git access is an injectable function `git(args) -> stdout`.
Run: .venv\\Scripts\\python.exe -B tools\\run_s1.py is | oos
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ofl import calendar_nyse, metrics                                     # noqa: E402
from ofl import orderflow_engine as eng                                    # noqa: E402
from ofl import orderflow_io as oio                                        # noqa: E402
from ofl import s1_backtest as s1b                                         # noqa: E402
from ofl.config import ET, atomic_write_text, to_date                      # noqa: E402

DATA_ROOT = ROOT / "data"
SAMPLE_CSV = ROOT / "docs" / "reference" / "s1_leeready_sample.csv"
EXPECTED_ROWS = 13940
CAPITAL = 25000.0
FINGERPRINT_THREADS = 4
IS_START, IS_END = date(2024, 1, 2), date(2025, 3, 31)       # D-Q2
OOS_START = date(2025, 4, 1)                                  # D-Q2 (END = data/s1/run_config.json end, D-Q62)
LABELS = {"is": "check only - not a verdict", "oos": "VERDICT"}
GIT_STATUS = ["status", "--porcelain", "--untracked-files=no"]
GIT_UNTRACKED = ["status", "--porcelain", "--", "ofl", "tools", "tests", "docs"]
GIT_HEAD = ["rev-parse", "HEAD"]
OF1_COLS = ["minute", "o", "h", "l", "c", "vwap", "n_trades"]
OF5_COLS = ["bucket", "o", "h", "l", "c", "bar_delta", "absorption_ratio"]
RANK_BUCKETS = (("1-5", 1, 5), ("6-10", 6, 10), ("11-15", 11, 15), ("16-20", 16, 20))
CODE_FILES = {"ofl/s1_backtest.py": "ofl/s1_backtest.py", "ofl/orderflow_engine.py": "ofl/orderflow_engine.py",
              "tools/run_s1.py": "tools/run_s1.py"}


class Refusal(Exception):
    """A pre-registration guard or a missing input: the run is refused (exit code 2) and nothing is written."""


# ----------------------------------------------------------------------------------------------- layout
class Layout(object):
    """Paths below the (injectable) data root and the repo root."""

    def __init__(self, data_root, root, sample_csv=None):
        self.data_root, self.root = Path(data_root), Path(root)
        self.derived = self.data_root / "derived" / "s1"
        self.manifest = self.derived / "manifest.parquet"
        self.orderflow = self.derived / "orderflow"
        self.s1 = self.data_root / "s1"
        self.config = self.s1 / "run_config.json"
        self.ticks, self.quotes = self.s1 / "ticks", self.s1 / "quotes"
        self.results = self.s1 / "results"
        self.orbsip = self.data_root / "orbsip"
        self.selection = self.orbsip / "selection"
        self.daily_raw = self.orbsip / "raw" / "daily_raw"
        self.full1m = self.orbsip / "raw" / "full1m"
        self.s2_all = self.data_root / "s2" / "bars" / "all"
        self.sample_csv = Path(sample_csv) if sample_csv else self.root / "docs" / "reference" / "s1_leeready_sample.csv"

    def flow(self, level, day, symbol):
        return self.orderflow / level / day / ("%s.parquet" % symbol)


# ----------------------------------------------------------------------------------------------- git / hashing
def default_git(args):
    """Run `git <args>` in the repository and return stdout (raises on a non-zero exit)."""
    res = subprocess.run(["git", *args], cwd=str(ROOT), capture_output=True, text=True, check=True)
    return res.stdout


def file_sha256(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError as e:
        raise Refusal("cannot read %s (%s)" % (path, type(e).__name__))
    return h.hexdigest()


def _git(git, args):
    try:
        return git(list(args))
    except Exception as e:                      # CalledProcessError, OSError (git missing), a fake that raises ...
        raise Refusal("git %s failed: %s: %s" % (" ".join(args), type(e).__name__, e))


def check_clean_tree(git):
    """Refuse unless no tracked file is modified or staged and nothing is untracked or modified under ofl/ tools/ tests/
    docs/; returns HEAD."""
    status = _git(git, GIT_STATUS)
    if status.strip():
        raise Refusal("git working tree is not clean for tracked files (commit first):\n" + status.rstrip())
    untracked = _git(git, GIT_UNTRACKED)
    if untracked.strip():
        raise Refusal("untracked or modified files under ofl/ tools/ tests/ docs/ (commit or remove them):\n"
                      + untracked.rstrip())
    head = _git(git, GIT_HEAD).strip()
    if not head:
        raise Refusal("git rev-parse HEAD returned nothing")
    return head


def current_hashes(lay):
    h = {k: file_sha256(lay.root / v) for k, v in CODE_FILES.items()}
    h["data/derived/s1/manifest.parquet"] = file_sha256(lay.manifest)
    h["data/s1/run_config.json"] = file_sha256(lay.config)
    return h


def check_is_summary(path, head, hashes):
    """`oos` guard: the IS run exists, is readable and was made at the same HEAD with the same file hashes."""
    path = Path(path)
    if not path.is_file():
        raise Refusal("oos refused: %s does not exist (run `is` first)" % path)
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rec, dict) or not isinstance(rec.get("sha256"), dict) or not isinstance(rec.get("git_head"), str):
            raise ValueError("no git_head / sha256 record")
    except (OSError, ValueError) as e:
        raise Refusal("oos refused: %s is unreadable or corrupt (%s: %s)" % (path, type(e).__name__, e))
    if rec["git_head"] != head:
        raise Refusal("oos refused: the IS run was made at HEAD %s, HEAD is now %s" % (rec["git_head"], head))
    for k, v in hashes.items():
        if rec["sha256"].get(k) != v:
            raise Refusal("oos refused: sha256 of %s differs from the IS run (%s now, %s then)"
                          % (k, v, rec["sha256"].get(k)))


# ----------------------------------------------------------------------------------------------- inputs
def load_config(lay):
    if not lay.config.is_file():
        raise Refusal("missing %s" % lay.config)
    try:
        cfg = json.loads(lay.config.read_text(encoding="utf-8"))
        to_date(cfg["start"])
        to_date(cfg["end"])
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Refusal("run_config.json is unreadable or incomplete (%s: %s)" % (type(e).__name__, e))
    return cfg


def period_bounds(end):
    """{"is": (start, end), "oos": (start, end)} - D-Q2 / D-Q62; `end` is the END of data/s1/run_config.json."""
    return {"is": (IS_START, IS_END), "oos": (OOS_START, to_date(end))}


def load_manifest(lay, expected_rows, engine_sha):
    """The manifest, refused unless it has `expected_rows` rows, every status "ok" and ONE engine sha256 that equals
    the sha256 of the current ofl/orderflow_engine.py."""
    if not lay.manifest.is_file():
        raise Refusal("missing %s" % lay.manifest)
    try:
        m = pd.read_parquet(lay.manifest)
    except Exception as e:                                                     # noqa: BLE001
        raise Refusal("manifest unreadable (%s: %s)" % (type(e).__name__, e))
    problems = []
    for c in ("date", "symbol", "rank", "rvol", "status", "engine_sha256"):
        if c not in m.columns:
            problems.append("column %s missing" % c)
    if problems:
        raise Refusal("manifest incomplete: " + "; ".join(problems))
    if len(m) != expected_rows:
        problems.append("%d rows, expected %d" % (len(m), expected_rows))
    bad = m[m["status"] != "ok"]
    if len(bad):
        problems.append("%d rows with status != ok (first: %s %s: %s)" % (
            len(bad), pd.Timestamp(bad.iloc[0]["date"]).date(), bad.iloc[0]["symbol"], bad.iloc[0]["status"]))
    shas = sorted(set(m["engine_sha256"].dropna()))
    if len(shas) != 1:
        problems.append("%d distinct engine sha256 values" % len(shas))
    elif shas[0] != engine_sha:
        problems.append("engine sha256 %s differs from ofl/orderflow_engine.py now (%s)" % (shas[0], engine_sha))
    if m.duplicated(["date", "symbol"]).any():
        problems.append("duplicate (date, symbol) rows")
    if problems:
        raise Refusal("manifest incomplete: " + "; ".join(problems))
    return m


def _day(x):
    return pd.Timestamp(x).date()


def _same_float(a, b):
    return (math.isnan(a) and math.isnan(b)) or math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-12)


def read_sample(lay):
    if not lay.sample_csv.is_file():
        raise Refusal("missing %s" % lay.sample_csv)
    try:
        s = pd.read_csv(lay.sample_csv, comment="#")
        out = [(_day(d), str(sym)) for d, sym in zip(s["date"], s["symbol"])]
    except Exception as e:                                                     # noqa: BLE001
        raise Refusal("Lee-Ready sample unreadable (%s: %s)" % (type(e).__name__, e))
    return out


def _months(first, last):
    out, y, m = [], first.year, first.month
    while (y, m) <= (last.year, last.month):
        out.append("%04d-%02d" % (y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def check_inputs(lay, scope, months, sample_days):
    """Existence of every input of the UNION of both periods (scope = manifest rows inside it, months = the s2 month
    files, sample_days = the Lee-Ready sample symbol-days); raises one Refusal listing the missing files."""
    missing = []
    for d in sorted({_day(x) for x in scope["date"]}):
        if not (lay.selection / ("top20_%s.parquet" % d)).is_file():
            missing.append("top20_%s.parquet" % d)
    for _, r in scope.iterrows():
        d = _day(r["date"])
        for level in ("1min", "5min"):
            if not lay.flow(level, str(d), r["symbol"]).is_file():
                missing.append("orderflow/%s/%s/%s.parquet" % (level, d, r["symbol"]))
    if not list(lay.daily_raw.glob("*.parquet")):
        missing.append("data/orbsip/raw/daily_raw/*.parquet")
    for month in months:
        if not (lay.s2_all / ("%s.parquet" % month)).is_file():
            missing.append("data/s2/bars/all/%s.parquet" % month)
    for d, sym in sample_days:
        for p in (lay.ticks / ("%s.parquet" % d), lay.quotes / ("%s_%s.parquet" % (d, sym)),
                  lay.full1m / ("%s.parquet" % d)):
            if not p.is_file():
                missing.append(str(p.relative_to(lay.data_root)))
    if missing:
        uniq = sorted(set(missing))
        raise Refusal("missing input files (%d): %s" % (len(uniq), ", ".join(uniq[:12])))


def load_symbol_days(lay, scope):
    """The symbol-day dicts of the period (rank/rvol from the top-20 files, cross-checked with the manifest)."""
    sds = []
    tops = {}
    for _, r in scope.sort_values(["date", "rank", "symbol"], kind="stable").iterrows():
        d = _day(r["date"])
        if d not in tops:
            try:
                t = pd.read_parquet(lay.selection / ("top20_%s.parquet" % d))
                tops[d] = {s: (int(k), float(v)) for s, k, v in zip(t["symbol"], t["rank"], t["rvol"])}
            except Exception as e:                                             # noqa: BLE001
                raise Refusal("top20_%s.parquet unreadable (%s: %s)" % (d, type(e).__name__, e))
        got = tops[d].get(r["symbol"])
        if got is None or got[0] != int(r["rank"]) or not _same_float(got[1], float(r["rvol"])):
            raise Refusal("top20_%s.parquet disagrees with the manifest for %s (rank/rvol %s vs %s/%s)"
                          % (d, r["symbol"], got, int(r["rank"]), float(r["rvol"])))
        try:
            of1 = pd.read_parquet(lay.flow("1min", str(d), r["symbol"]), columns=OF1_COLS)
            of5 = pd.read_parquet(lay.flow("5min", str(d), r["symbol"]), columns=OF5_COLS)
        except Exception as e:                                                 # noqa: BLE001
            raise Refusal("order-flow file unreadable for %s %s (%s: %s)" % (d, r["symbol"], type(e).__name__, e))
        sds.append({"date": d, "symbol": r["symbol"], "rank": got[0], "rvol": got[1], "of1": of1, "of5": of5})
    return sds


def load_daily_by_symbol(lay, symbols, end):
    """Raw daily bars (symbol, date, l, c) of `symbols` before/at `end`, one sorted frame per symbol."""
    frames = []
    for f in sorted(lay.daily_raw.glob("*.parquet")):
        try:
            d = pd.read_parquet(f, columns=["symbol", "date", "l", "c"])
        except Exception as e:                                                 # noqa: BLE001
            raise Refusal("daily_raw %s unreadable (%s: %s)" % (f.name, type(e).__name__, e))
        frames.append(d[d["symbol"].isin(symbols)])
    allb = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["symbol", "date", "l", "c"])
    allb = allb.assign(_d=pd.to_datetime(allb["date"])).sort_values(["symbol", "_d"], kind="stable")
    return {s: g.drop(columns="_d").reset_index(drop=True) for s, g in allb.groupby("symbol", sort=False)}


def load_spy_closes(lay, start, end):
    """DataFrame(date, c_adj): SPY adjusted close of the last regular 1-minute bar (15:59, 12:59 on early closes) for every
    trading day of [start, end]; NaN where the bar is absent."""
    cal = calendar_nyse.load_calendar()
    days = [d for d in pd.date_range(start, end).date if d.weekday() < 5 and cal.get(d) != calendar_nyse.HOLIDAY]
    frames = []
    for month in _months(start, end):
        d = pd.read_parquet(lay.s2_all / ("%s.parquet" % month), columns=["symbol", "t_ns", "c"])
        frames.append(d[d["symbol"] == "SPY"])
    b = pd.concat(frames, ignore_index=True)
    t = pd.to_datetime(b["t_ns"].to_numpy(dtype="int64"), unit="ns", utc=True).tz_convert(ET)
    day = pd.Series(t.date, index=b.index)
    mm = pd.Series(t.hour * 60 + t.minute, index=b.index)
    early = day.map(lambda x: cal.get(x) == calendar_nyse.EARLY)
    last = np.where(early.to_numpy(), 12 * 60 + 59, 15 * 60 + 59)
    sel = b[(mm.to_numpy() == last)]
    close = dict(zip(day[sel.index], sel["c"]))
    return pd.DataFrame({"date": days, "c_adj": [close.get(d, np.nan) for d in days]})


# ----------------------------------------------------------------------------------------------- input fingerprint
def _rel(lay, path):
    path = Path(path)
    for base, prefix in ((lay.data_root, "data/"), (lay.root, "")):
        try:
            return prefix + path.relative_to(base).as_posix()
        except ValueError:
            continue
    return "external/" + path.name


def input_paths(lay, union, months, sample_days):
    """Every file the runner reads for the union of both periods (the P4.7b list)."""
    paths = {lay.manifest, lay.config, lay.sample_csv}
    for d in {_day(x) for x in union["date"]}:
        paths.add(lay.selection / ("top20_%s.parquet" % d))
    for _, r in union.iterrows():
        for level in ("1min", "5min"):
            paths.add(lay.flow(level, str(_day(r["date"])), r["symbol"]))
    paths.update(lay.daily_raw.glob("*.parquet"))
    for month in months:
        paths.add(lay.s2_all / ("%s.parquet" % month))
    for d, sym in sample_days:
        paths.update((lay.ticks / ("%s.parquet" % d), lay.quotes / ("%s_%s.parquet" % (d, sym)),
                      lay.full1m / ("%s.parquet" % d)))
    return paths


def combined_sha256(pairs):
    h = hashlib.sha256()
    for rel, sha in pairs:
        h.update(("%s\t%s\n" % (rel, sha)).encode("utf-8"))
    return h.hexdigest()


def compute_fingerprint(lay, union, months, sample_days):
    """{"combined_sha256", "n_files", "files": [[relative path, sha256], ...]} sorted by path (streaming sha256)."""
    paths = sorted(input_paths(lay, union, months, sample_days), key=lambda p: _rel(lay, p))
    with ThreadPoolExecutor(max_workers=FINGERPRINT_THREADS) as ex:            # local reads only; the result is sorted
        shas = list(ex.map(file_sha256, paths))
    pairs = sorted(zip((_rel(lay, p) for p in paths), shas))
    return {"combined_sha256": combined_sha256(pairs), "n_files": len(pairs), "files": [list(x) for x in pairs]}


def check_fingerprint(is_dir, fp):
    """`oos` guard: the input fingerprint of this run must equal the IS run's (same files, same bytes)."""
    try:
        rec = json.loads((Path(is_dir) / "summary.json").read_text(encoding="utf-8"))
        want = rec["input_fingerprint"]["combined_sha256"]
        if not isinstance(want, str):
            raise ValueError("combined_sha256 is not a string")
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Refusal("oos refused: the IS summary has no readable input fingerprint (%s: %s)" % (type(e).__name__, e))
    if want == fp["combined_sha256"]:
        return
    detail = ""
    try:
        old = {k: v for k, v in json.loads((Path(is_dir) / "input_fingerprint.json").read_text(encoding="utf-8"))["files"]}
        new = {k: v for k, v in fp["files"]}
        diff = sorted([k for k in new if k in old and old[k] != new[k]] + [k + " (new)" for k in new if k not in old]
                      + [k + " (removed)" for k in old if k not in new])
        detail = "; differing files (%d): %s" % (len(diff), ", ".join(diff[:6]))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    raise Refusal("oos refused: the input fingerprint differs from the IS run (%s now, %s then)%s"
                  % (fp["combined_sha256"], want, detail))


# ----------------------------------------------------------------------------------------------- statistics
def _r_stats(r):
    r = np.asarray(r, dtype=float)
    if not len(r):
        return {"n": 0, "mean": None, "median": None, "p10": None, "p90": None}
    return {"n": int(len(r)), "mean": float(r.mean()), "median": float(np.median(r)),
            "p10": float(np.percentile(r, 10)), "p90": float(np.percentile(r, 90))}


def _stats(t):
    p = t["net_pnl"].astype(float)
    return {"n": int(len(t)), "net_pnl": float(p.sum()), "gross_pnl": float(t["gross_pnl"].astype(float).sum()),
            "profit_factor": metrics.profit_factor(p), "win_rate": metrics.win_rate(p),
            "r_multiple": _r_stats(t["r_multiple"].astype(float))}


def costs_block(trades):
    if not len(trades):
        return {"gross_pnl": 0.0, "costs": 0.0, "net_pnl": 0.0, "costs_over_gross": None}
    gross = float(trades["gross_pnl"].astype(float).sum())
    costs = float((trades["commission"].astype(float) + trades["sec_fee"].astype(float)
                   + trades["taf_fee"].astype(float)).sum())
    return {"gross_pnl": gross, "costs": costs, "net_pnl": float(trades["net_pnl"].astype(float).sum()),
            "costs_over_gross": (costs / gross) if gross > 0 else None}


def concurrency_block(trades, daily):
    """Max number of positions open at an entry (entry <= t <= exit, S1-R9) and the max open entry notional / E_open."""
    e_open = {_day(d): float(e) for d, e in zip(daily["date"], daily["E_open"])}
    best_n, best_ratio = 0, 0.0
    for d, g in trades.groupby("date"):
        et, xt = list(g["entry_time"]), list(g["exit_time"])
        nt = (g["shares"].astype(float) * g["entry_fill"].astype(float)).tolist()
        for i in range(len(g)):
            idx = [j for j in range(len(g)) if et[j] <= et[i] <= xt[j]]
            best_n = max(best_n, len(idx))
            best_ratio = max(best_ratio, sum(nt[j] for j in idx) / e_open[_day(d)])
    return {"max_concurrent_positions": int(best_n),
            "max_open_notional_over_E_open": float(best_ratio) if len(trades) else None}


def skipped_counts(skipped):
    return {k: int(v) for k, v in skipped["reason"].value_counts().items()}


def run_block(daily, trades, skipped, criteria_key, label=None):
    m = metrics.compute_metrics(daily, trades)
    blk = {"metrics": m, "n_trades": int(len(trades)), "skipped": skipped_counts(skipped),
           "costs": costs_block(trades), **concurrency_block(trades, daily)}
    blk[criteria_key] = metrics.evaluate_criteria(m)
    if label:
        blk["verdict_label"] = label
    by_exit, by_side, by_year, by_rank, per_month = {}, {}, {}, {}, {}
    if len(trades):
        for k, g in trades.groupby("exit_reason"):
            by_exit[str(k)] = _stats(g)
        for k, g in trades.groupby("side"):
            by_side[str(k)] = _stats(g)
        ts = pd.to_datetime(trades["date"])
        for y, g in trades.groupby(ts.dt.year):
            by_year[str(int(y))] = _stats(g)
        for name, lo, hi in RANK_BUCKETS:
            g = trades[(trades["rank"] >= lo) & (trades["rank"] <= hi)]
            by_rank[name] = _stats(g)
        per_month = {str(k): int(v) for k, v in trades.groupby(ts.dt.strftime("%Y-%m")).size().items()}
    blk.update({"trades_by_exit_reason": by_exit, "trades_by_side": by_side, "trades_by_year": by_year,
                "trades_by_rank_bucket": by_rank, "r_multiple": _r_stats(trades["r_multiple"].astype(float)),
                "trades_per_month": per_month})
    return blk


def _bench_metrics(daily):
    empty = pd.DataFrame({"date": [], "side": [], "net_pnl": []})
    m = metrics.compute_metrics(daily, empty)
    keep = ("start_equity", "end_equity", "first_day", "last_day", "n_days", "total_return", "cagr", "sharpe",
            "max_drawdown", "by_year")
    return {k: m[k] for k in keep}


def _daily_from_equity(bh):
    e_close = bh["E_close"].astype(float).to_numpy()
    e_open = np.r_[e_close[:1], e_close[:-1]]
    return pd.DataFrame({"date": bh["date"], "E_open": e_open, "day_pnl": e_close - e_open, "E_close": e_close})


# ----------------------------------------------------------------------------------------------- Lee-Ready (D-Q68)
def _variant(of1, of5, slippage_ticks=1):
    """opening_range -> first_signal -> simulate_trade on one pair of frames, no sizing (S1-R5)."""
    out = {"status": "", "side": "", "bucket": "", "r_multiple": np.nan}
    n = of1["n_trades"].astype(float).to_numpy()
    hm = pd.to_datetime(of1["minute"]).dt.tz_convert(ET)
    mm = (hm.dt.hour * 60 + hm.dt.minute).to_numpy()
    if not (np.nansum(n[(mm >= 9 * 60 + 30) & (mm <= 11 * 60 + 29)]) > 0):
        out["status"] = s1b.REASON_NO_TRADES
        return out
    rng = s1b.opening_range(of1)
    if rng is None:
        out["status"] = s1b.REASON_OR_INCOMPLETE
        return out
    sig, reason = s1b.first_signal(of1, of5, rng[0], rng[1])
    if sig is None:
        out["status"] = reason
        return out
    out["side"], out["bucket"] = sig["side"], str(sig["bucket"])
    trade, reason = s1b.simulate_trade(of1, sig, slippage_ticks)
    if trade is None:
        out["status"] = reason
        return out
    move = (trade["entry_fill"] - trade["exit_fill"]) if sig["side"] == "short" else \
        (trade["exit_fill"] - trade["entry_fill"])
    out["status"] = "trade"
    out["r_multiple"] = float(move / trade["risk_per_share"])
    return out


def leeready_frames(lay, day, symbol):
    """Lee-Ready order-flow frames of one sample symbol-day: the engine rebuilt with sides from lee_ready_sides (D-Q51
    applies inside the engine), then the D-Q50 masking, exactly like the derived tick-rule files."""
    ticks = pd.read_parquet(lay.ticks / ("%s.parquet" % day))
    ticks = ticks[ticks["symbol"] == symbol]
    quotes = pd.read_parquet(lay.quotes / ("%s_%s.parquet" % (day, symbol)))
    bars = pd.read_parquet(lay.full1m / ("%s.parquet" % day))
    bars = bars[bars["symbol"] == symbol]
    prepared = eng.prepare_trades(ticks, str(day))
    prepared = prepared.assign(lr_side=eng.lee_ready_sides(prepared, quotes))
    of1 = eng.orderflow_1min(prepared, eng.normalize_bars(bars), str(day), side_col="lr_side")
    of5 = eng.add_absorption_ratio(eng.rollup_5min(of1))
    k = min(oio.WINDOW_MINUTES_STOCK, len(of1))
    return (oio.mask_outside_trade_window(of1, "1min", k, True), oio.mask_outside_trade_window(of5, "5min", k, True))


def leeready_comparison(lay, sample_in_period, sds):
    """Per sample symbol-day: signal side/bucket and r_multiple under the tick-rule frames (the derived files) and the
    Lee-Ready frames, plus agreement counts. Information only (not judged)."""
    by_key = {(sd["date"], sd["symbol"]): sd for sd in sds}
    rows = []
    for d, sym in sample_in_period:
        sd = by_key[(d, sym)]
        tick = _variant(sd["of1"], sd["of5"])
        lr1, lr5 = leeready_frames(lay, d, sym)
        lr = _variant(lr1, lr5)
        same = bool(tick["side"] and tick["side"] == lr["side"] and tick["bucket"] == lr["bucket"])
        rows.append({"date": d, "symbol": sym, "tick_status": tick["status"], "tick_side": tick["side"],
                     "tick_bucket": tick["bucket"], "tick_r_multiple": tick["r_multiple"], "lr_status": lr["status"],
                     "lr_side": lr["side"], "lr_bucket": lr["bucket"], "lr_r_multiple": lr["r_multiple"],
                     "same_signal": same})
    cols = ["date", "symbol", "tick_status", "tick_side", "tick_bucket", "tick_r_multiple", "lr_status", "lr_side",
            "lr_bucket", "lr_r_multiple", "same_signal"]
    df = pd.DataFrame.from_records(rows, columns=cols)
    tt, lt = df["tick_status"] == "trade", df["lr_status"] == "trade"
    ts_, ls_ = df["tick_side"] != "", df["lr_side"] != ""
    summary = {
        "n_sample_symbol_days": int(len(df)),
        "signal_both": int((ts_ & ls_).sum()), "signal_tick_only": int((ts_ & ~ls_).sum()),
        "signal_lr_only": int((~ts_ & ls_).sum()), "signal_neither": int((~ts_ & ~ls_).sum()),
        "same_side_and_bucket": int(df["same_signal"].sum()),
        "trade_both": int((tt & lt).sum()), "trade_tick_only": int((tt & ~lt).sum()),
        "trade_lr_only": int((~tt & lt).sum()),
        "r_multiple_tick": _r_stats(df.loc[tt, "tick_r_multiple"]),
        "r_multiple_lr": _r_stats(df.loc[lt, "lr_r_multiple"]),
        "note": "S1-R5 / D-Q68: per symbol-day, no portfolio sizing; reported next to the main result, not judged"}
    return summary, df


# ----------------------------------------------------------------------------------------------- one period
def compute_period(period, sds, daily_by_sym, closes, sample_in_period, lay, start, end, capital=CAPITAL):
    """All runs of one period. Returns (summary dict, {file name: DataFrame})."""
    files = {}
    summary = {"period": period, "label": LABELS.get(period, period), "start": str(start), "end": str(end),
               "capital": capital, "n_symbol_days": len(sds)}

    d, t, s = s1b.run(sds, start, end, capital=capital, slippage_ticks=1)
    files.update({"daily_main.csv": d, "trades_main.csv": t, "skipped_main.csv": s})
    summary["main"] = run_block(d, t, s, "criteria", LABELS.get(period, period))

    d, t, s = s1b.run(sds, start, end, capital=capital, slippage_ticks=2)
    files.update({"daily_stress.csv": d, "trades_stress.csv": t, "skipped_stress.csv": s})
    summary["stress_2_ticks"] = run_block(d, t, s, "criteria_info_only")

    empty = pd.DataFrame({"symbol": [], "date": [], "l": [], "c": []})

    def exclude(sd, signal, entry_time):                                    # S1-R4: shorts only
        if signal["side"] != "short":
            return False
        return s1b.ssr_active(daily_by_sym.get(sd["symbol"], empty), sd["symbol"], sd["date"], sd["of1"], entry_time)

    d, t, s = s1b.run(sds, start, end, capital=capital, slippage_ticks=1, exclude=exclude)
    files.update({"daily_ssr.csv": d, "trades_ssr.csv": t, "skipped_ssr.csv": s})
    blk = run_block(d, t, s, "criteria_info_only")
    blk["short_trades_excluded_by_ssr"] = int(blk["skipped"].get(s1b.REASON_EXCLUDED, 0))
    summary["ssr_excluded_diagnostic"] = blk

    bh = s1b.benchmark_buy_hold_spy(closes, start, end, capital)
    files["benchmark_buy_hold_spy.csv"] = bh
    bm = _bench_metrics(_daily_from_equity(bh))
    bm["days_without_close"] = int(closes["c_adj"].isna().sum())
    summary["benchmark_buy_hold_spy"] = bm

    lr_summary, lr_df = leeready_comparison(lay, sample_in_period, sds)
    files["leeready_comparison.csv"] = lr_df
    summary["leeready"] = lr_summary
    return summary, files


# ----------------------------------------------------------------------------------------------- output
def write_results(results_root, period, summary, files, texts=None):
    """Write everything into results/<period>.tmp-<pid>, then rename it to results/<period> (never overwrites).
    A failure removes the temporary directory and, if this call created results/, that empty folder too."""
    results_root = Path(results_root)
    final = results_root / period
    tmp = results_root / ("%s.tmp-%d" % (period, os.getpid()))
    if final.exists():
        raise Refusal("%s already exists: a period runs once and is never overwritten" % final)
    created_root = not results_root.exists()
    results_root.mkdir(parents=True, exist_ok=True)
    try:
        tmp.mkdir()
        for name, df in files.items():
            atomic_write_text(tmp / name, df.to_csv(index=False))
        for name, text in (texts or {}).items():
            atomic_write_text(tmp / name, text)
        atomic_write_text(tmp / "summary.json",
                          json.dumps(metrics.to_jsonable(summary), indent=1, ensure_ascii=False) + "\n")
        if final.exists():                      # lost a race
            raise Refusal("%s appeared during the run" % final)
        os.rename(tmp, final)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
        if created_root and results_root.exists() and not any(results_root.iterdir()):
            results_root.rmdir()
    return final


# ----------------------------------------------------------------------------------------------- main
def run_command(cmd, data_root=DATA_ROOT, root=ROOT, git=default_git, out=print, periods=None, sample_csv=None,
                expected_rows=EXPECTED_ROWS):
    """The guarded run of one period (`is` or `oos`). Raises Refusal on any guard; returns the results directory."""
    lay = Layout(data_root, root, sample_csv)
    final = lay.results / cmd

    head = check_clean_tree(git)
    if final.exists():
        raise Refusal("%s already exists: a period runs once and is never overwritten" % final)
    cfg = load_config(lay)
    hashes = current_hashes(lay)
    if cmd == "oos":
        check_is_summary(lay.results / "is" / "summary.json", head, hashes)
    manifest = load_manifest(lay, expected_rows, hashes["ofl/orderflow_engine.py"])

    bounds = periods if periods is not None else period_bounds(cfg["end"])
    start, end = bounds[cmd]
    ranges = [bounds["is"], bounds["oos"]]
    in_union = lambda d: any(a <= d <= b for a, b in ranges)                  # noqa: E731
    dates = manifest["date"].map(_day)
    union = manifest[dates.map(in_union).to_numpy()]
    scope = manifest[((dates >= start) & (dates <= end)).to_numpy()]
    if not len(scope):
        raise Refusal("no manifest rows inside %s..%s" % (start, end))
    sample_union = [(d, s) for d, s in read_sample(lay) if in_union(d)]
    sample_in_period = [(d, s) for d, s in sample_union if start <= d <= end]
    in_manifest = set(zip(union["date"].map(_day), union["symbol"]))
    absent = [(d, s) for d, s in sample_union if (d, s) not in in_manifest]
    if absent:
        raise Refusal("Lee-Ready sample symbol-days not in the manifest: %s" % ", ".join("%s %s" % x for x in absent[:6]))
    months = sorted({m for a, b in ranges for m in _months(a, b)})
    check_inputs(lay, union, months, sample_union)
    t0 = time.perf_counter()
    fingerprint = compute_fingerprint(lay, union, months, sample_union)           # before any computation (P4.7b)
    out("input fingerprint: %d files, %.1f s" % (fingerprint["n_files"], time.perf_counter() - t0))
    if cmd == "oos":
        check_fingerprint(lay.results / "is", fingerprint)

    sds = load_symbol_days(lay, scope)
    daily_by_sym = load_daily_by_symbol(lay, set(scope["symbol"]), end)
    closes = load_spy_closes(lay, start, end)
    summary, files = compute_period(cmd, sds, daily_by_sym, closes, sample_in_period, lay, start, end)
    summary.update({
        "git_head": head,
        "sha256": hashes,
        "run_config": cfg,
        "input_fingerprint": {"combined_sha256": fingerprint["combined_sha256"], "n_files": fingerprint["n_files"],
                              "file": "input_fingerprint.json",
                              "scope": "union of both periods (IS and OOS inputs hashed in both runs)"},
        "manifest": {"rows": int(len(manifest)), "rows_in_period": int(len(scope)),
                     "engine_sha256": hashes["ofl/orderflow_engine.py"]},
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "python": platform.python_version(), "pandas": pd.__version__, "numpy": np.__version__,
    })
    texts = {"input_fingerprint.json": json.dumps(fingerprint, indent=1) + "\n"}
    path = write_results(lay.results, cmd, summary, files, texts)
    out("%s: %s (HEAD %s)" % (cmd, summary["label"], head))
    out("  main (1 tick) %s: %s" % (summary["label"], summary["main"]["criteria"]["verdict"]))
    out("results: %s" % path)
    return path


def main(argv=None, data_root=DATA_ROOT, root=ROOT, git=default_git, out=print, periods=None, sample_csv=None,
         expected_rows=EXPECTED_ROWS):
    ap = argparse.ArgumentParser(description="S1 runner: is = in-sample check, oos = the verdict (runs once).")
    ap.add_argument("cmd", choices=("is", "oos"))
    args = ap.parse_args(argv)
    try:
        run_command(args.cmd, data_root=data_root, root=root, git=git, out=out, periods=periods,
                    sample_csv=sample_csv, expected_rows=expected_rows)
    except Refusal as e:
        out("REFUSED: %s" % e)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
