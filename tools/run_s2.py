"""Cards P3.5 / P3.6 - the S2 runner: `run_s2.py is` (check only) and `run_s2.py oos` (the verdict, run ONCE).

Launched by the Foreman from a frozen, committed tree. Research only, no order code (D-Q23); no network.

Inputs (read-only): data/s2/run_config.json (END frozen at download time, D-Q58) and data/s2/bars/{raw,all}/*.parquet.
Both bar sets are loaded, the SPY and QQQ session tables (ofl.s2_backtest.session_table) are built from the config's
start (2016-01-04, history) to END, and each period is simulated on them.

Periods (D-Q36, D-Q2, D-Q56a): IS 2016-01-05 -> 2020-05-29 (check only, D-Q28); OOS 2020-06-01 -> END (the verdict, D-Q1).
Separate runs, each from $25,000. For each hypothesis ("base", "atr", D-Q17) the run is done with slippage 1 tick and 2
ticks (D-Q21 stress); benchmarks D-Q27/D-Q57 (buy-and-hold SPY; Always Long at 1 and 2 ticks); the SSR count D-Q58;
ofl.metrics.compute_metrics / evaluate_criteria on the 1-tick run (labelled "check only - not a verdict" for IS,
"VERDICT" for OOS); per-instrument and per-year statistics; skipped days by reason (incl. "zero move", D-Q59); the number
of ex-dividend days (D-Q60); the maximum exposure (D-Q55); costs as a share of gross P&L.

Pre-registration guards (every refusal exits with code 2 and writes nothing):
  * the git working tree must be clean for tracked files (`git status --porcelain --untracked-files=no` is empty) and
    there must be no untracked file under ofl/, tools/, tests/ or docs/ (`git status --porcelain -- ofl tools tests docs`
    is empty); data/ is gitignored, so results never make the tree dirty; a git error is a refusal;
  * HEAD (`git rev-parse HEAD`) and the sha256 of ofl/s2_backtest.py, tools/run_s2.py and run_config.json are recorded in
    summary.json;
  * `oos` refuses unless data/s2/results/is/summary.json exists, is readable, and records the SAME HEAD and the SAME three
    sha256 values as now;
  * `is` and `oos` refuse to run if their results directory already exists (a period runs once, never overwritten);
  * data completeness: a YYYY-MM.parquet for every month from the config start to END in both bars/raw and bars/all,
    both symbols present in both adjustments, and at least one bar for every NYSE session in [start, END] per symbol and
    adjustment (the calendar decides which days are sessions).
Output: data/s2/results/<period>/summary.json plus CSVs (daily, trades, skipped, ssr, signals per hypothesis x slippage,
and the benchmark series). All files are written (atomically, one by one) into a temporary directory that is renamed to
results/<period> only when everything is complete; a failed write leaves neither a partial period nor an empty results/.

Git access goes through an injectable function `git(args) -> stdout` so tests use a fake.
Run: .venv\\Scripts\\python.exe -B tools\\run_s2.py is | oos
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ofl import calendar_nyse, metrics                                     # noqa: E402
from ofl import s2_backtest as sb                                          # noqa: E402
from ofl.config import atomic_write_text, to_date                          # noqa: E402

DATA_DIR = ROOT / "data" / "s2"
SYMBOLS = ("SPY", "QQQ")
HYPOTHESES = ("base", "atr")
SLIPPAGES = (1, 2)
CAPITAL = 25000.0
IS_START, IS_END = date(2016, 1, 5), date(2020, 5, 29)       # D-Q36 / D-Q2
OOS_START = date(2020, 6, 1)                                  # D-Q2 (END comes from run_config.json)
LABELS = {"is": "check only - not a verdict", "oos": "VERDICT"}
BAR_COLUMNS = ["symbol", "t_ns", "o", "h", "l", "c"]
GIT_STATUS = ["status", "--porcelain", "--untracked-files=no"]
GIT_UNTRACKED = ["status", "--porcelain", "--", "ofl", "tools", "tests", "docs"]
GIT_HEAD = ["rev-parse", "HEAD"]
_HOUR_NS = 3_600_000_000_000


class Refusal(Exception):
    """A pre-registration guard or a missing input: the run is refused (exit code 2) and nothing is written."""


# ----------------------------------------------------------------------------------------------- git / hashing
def default_git(args):
    """Run `git <args>` in the repository and return stdout (raises on a non-zero exit)."""
    res = subprocess.run(["git", *args], cwd=str(ROOT), capture_output=True, text=True, check=True)
    return res.stdout


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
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


def check_is_summary(path, head, hashes):
    """`oos` guard: the IS run exists, is readable and was made at the same HEAD with the same three file hashes."""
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
def load_config(data_dir):
    path = Path(data_dir) / "run_config.json"
    if not path.is_file():
        raise Refusal("missing %s" % path)
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
        to_date(cfg["start"])
        to_date(cfg["end"])
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Refusal("run_config.json is unreadable or incomplete (%s: %s)" % (type(e).__name__, e))
    return cfg, path


def _months(first, last):
    out, y, m = [], first.year, first.month
    while (y, m) <= (last.year, last.month):
        out.append("%04d-%02d" % (y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def check_month_files(data_dir, start, end):
    """A YYYY-MM.parquet for every month from start's to end's month, in bars/raw and bars/all."""
    missing = []
    for adjustment in ("raw", "all"):
        for month in _months(to_date(start), to_date(end)):
            if not (Path(data_dir) / "bars" / adjustment / ("%s.parquet" % month)).is_file():
                missing.append("%s/%s" % (adjustment, month))
    if missing:
        raise Refusal("missing monthly bar files (%d): %s" % (len(missing), ", ".join(missing[:12])))


def load_bars(data_dir, adjustment):
    files = sorted((Path(data_dir) / "bars" / adjustment).glob("*.parquet"))
    if not files:
        raise Refusal("no bar files in %s" % (Path(data_dir) / "bars" / adjustment))
    try:
        return pd.concat([pd.read_parquet(f, columns=BAR_COLUMNS) for f in files], ignore_index=True)
    except Exception as e:
        raise Refusal("cannot read the %s bars (%s: %s)" % (adjustment, type(e).__name__, e))


def validate_bars(raw, adj, start, end):
    """Both symbols present in both frames, and >= 1 bar on every NYSE session in [start, end] per symbol and
    adjustment. Returns {symbol: number of sessions}; raises Refusal listing the problems otherwise."""
    start, end = to_date(start), to_date(end)
    sessions = sb._sessions(start, end, calendar_nyse.load_calendar())
    wanted = np.array([d.toordinal() - sb._EPOCH_ORD for d in sessions], dtype=np.int64)
    problems = []
    for name, df in (("raw", raw), ("all", adj)):
        syms = df["symbol"].to_numpy()
        t = df["t_ns"].to_numpy(dtype=np.int64)
        for s in SYMBOLS:
            ts = t[syms == s]
            if ts.size == 0:
                problems.append("%s: no bars for %s" % (name, s))
                continue
            hours = np.unique(ts // _HOUR_NS)                            # ET UTC-offsets are whole hours
            days = np.unique(sb._wall_ns(hours * _HOUR_NS) // sb._DAY_NS)
            absent = wanted[~np.isin(wanted, days)]
            if absent.size:
                shown = [str(date.fromordinal(int(x) + sb._EPOCH_ORD)) for x in absent[:8]]
                problems.append("%s: %s has no bars on %d session(s), e.g. %s" % (name, s, absent.size, ", ".join(shown)))
    if problems:
        raise Refusal("incomplete bar data:\n  " + "\n  ".join(problems))
    return {s: len(sessions) for s in SYMBOLS}


def build_tables(raw, adj, start, end):
    return {s: sb.session_table(raw, adj, s, start, end) for s in SYMBOLS}


def period_bounds(end):
    """{"is": (start, end), "oos": (start, end)} - D-Q36 / D-Q2; `end` is the frozen END of run_config.json."""
    return {"is": (IS_START, IS_END), "oos": (OOS_START, to_date(end))}


# ----------------------------------------------------------------------------------------------- statistics
def _stats(t):
    p = t["net_pnl"].astype(float)
    return {"n": int(len(t)), "net_pnl": float(p.sum()), "gross_pnl": float(t["gross_pnl"].astype(float).sum()),
            "profit_factor": metrics.profit_factor(p), "win_rate": metrics.win_rate(p)}


def instrument_block(trades, symbol):
    """Trade statistics of one instrument: totals, long / short split, per calendar year."""
    t = trades[trades["symbol"] == symbol]
    blk = _stats(t)
    blk["long"] = _stats(t[t["side"] == "long"])
    blk["short"] = _stats(t[t["side"] == "short"])
    by_year = {}
    if len(t):
        years = pd.to_datetime(t["date"]).dt.year
        for y in sorted(years.unique()):
            ty = t[years == y]
            by_year[str(int(y))] = {"n": int(len(ty)), "net_pnl": float(ty["net_pnl"].astype(float).sum())}
    blk["by_year"] = by_year
    return blk


def skipped_counts(skipped):
    total = {k: int(v) for k, v in skipped["reason"].value_counts().items()}
    by_symbol = {}
    for s, g in skipped.groupby("symbol"):
        by_symbol[str(s)] = {k: int(v) for k, v in g["reason"].value_counts().items()}
    return {"total": total, "by_symbol": by_symbol, "zero_move": int(total.get(sb.REASON_ZERO_MOVE, 0))}


def exposure_block(trades):
    """D-Q55: exposure = shares x entry / E_open per trade; > 0.5 after a fill above the signal price is allowed."""
    if not len(trades):
        return {"max_exposure": None, "max_excess_over_0.5": None, "max_daily_total_exposure": None}
    e = trades["exposure"].astype(float)
    daily_total = trades.assign(exposure=e).groupby("date")["exposure"].sum()
    return {"max_exposure": float(e.max()), "max_excess_over_0.5": float(max(0.0, e.max() - 0.5)),
            "max_daily_total_exposure": float(daily_total.max())}


def costs_block(trades):
    if not len(trades):
        return {"gross_pnl": 0.0, "costs": 0.0, "net_pnl": 0.0, "costs_over_gross": None}
    gross = float(trades["gross_pnl"].astype(float).sum())
    costs = float((trades["commission"].astype(float) + trades["sec_fee"].astype(float)
                   + trades["taf_fee"].astype(float)).sum())
    return {"gross_pnl": gross, "costs": costs, "net_pnl": float(trades["net_pnl"].astype(float).sum()),
            "costs_over_gross": (costs / gross) if gross > 0 else None}


def _run_block(daily, trades, skipped, ssr, with_criteria, criteria_key):
    m = metrics.compute_metrics(daily, trades)
    blk = {"metrics": m, "per_instrument": {s: instrument_block(trades, s) for s in SYMBOLS},
           "skipped": skipped_counts(skipped), "exposure": exposure_block(trades), "costs": costs_block(trades),
           "ssr_short_days": int(len(ssr))}
    if with_criteria:
        blk[criteria_key] = metrics.evaluate_criteria(m)
    return blk


def _daily_from_equity(bh):
    """buy_hold_spy (date, E_close) -> a daily frame for ofl.metrics (E_open = previous E_close; first = its own)."""
    e_close = bh["E_close"].astype(float).to_numpy()
    e_open = np.r_[e_close[:1], e_close[:-1]]
    return pd.DataFrame({"date": bh["date"], "E_open": e_open, "day_pnl": e_close - e_open, "E_close": e_close})


def _bench_metrics(daily, trades=None):
    empty = pd.DataFrame({"date": [], "side": [], "net_pnl": []})
    m = metrics.compute_metrics(daily, empty if trades is None else trades)
    keep = ("start_equity", "end_equity", "first_day", "last_day", "n_days", "n_trades", "total_return", "cagr",
            "sharpe", "max_drawdown", "profit_factor", "win_rate", "by_year")
    return {k: m[k] for k in keep}


# ----------------------------------------------------------------------------------------------- one period
def compute_period(tables, period, start, end, capital=CAPITAL):
    """Run one period from `capital`. Returns (summary dict, {file name: DataFrame}). Pure apart from the inputs."""
    start, end = to_date(start), to_date(end)
    files = {}
    summary = {"period": period, "label": LABELS.get(period, period), "start": str(start), "end": str(end),
               "capital": capital, "slippage_ticks": list(SLIPPAGES), "hypotheses": {}, "benchmarks": {}}

    # ex-dividend days (D-Q60) and the signal frames (information; no P&L)
    exdiv = {}
    for s in SYMBOLS:
        dates = pd.Series([pd.Timestamp(x).date() for x in tables[s]["date"]])
        inrange = ((dates >= start) & (dates <= end)).to_numpy()
        for hyp in HYPOTHESES:
            sg = sb.signal(tables[s], hyp)
            sel = sg[inrange].copy()
            sel.insert(0, "date", dates[inrange].to_numpy())
            files["signals_%s_%s.csv" % (hyp, s)] = sel.reset_index(drop=True)
            if hyp == "base":
                exdiv[s] = int(sel["ex_dividend"].sum())
    summary["ex_dividend_days"] = exdiv

    for hyp in HYPOTHESES:
        blk = {}
        for k in SLIPPAGES:
            daily, trades, skipped = sb.run(tables, hyp, start, end, capital=capital, slippage_ticks=k)
            ssr = sb.ssr_short_days(tables, trades)
            tag = "%s_slip%d" % (hyp, k)
            files["daily_%s.csv" % tag] = daily
            files["trades_%s.csv" % tag] = trades
            files["skipped_%s.csv" % tag] = skipped
            files["ssr_%s.csv" % tag] = ssr
            if k == 1:
                blk["slip1"] = _run_block(daily, trades, skipped, ssr, True, "criteria")
                blk["slip1"]["verdict_label"] = LABELS.get(period, period)
            else:
                blk["slip%d" % k] = _run_block(daily, trades, skipped, ssr, True, "criteria_stress_info")
        summary["hypotheses"][hyp] = blk

    for k in SLIPPAGES:
        res = sb.benchmarks(tables, start, end, capital=capital, slippage_ticks=k)
        al_daily, al_trades, al_skipped = res["always_long"]
        files["benchmark_always_long_daily_slip%d.csv" % k] = al_daily
        files["benchmark_always_long_trades_slip%d.csv" % k] = al_trades
        files["benchmark_always_long_skipped_slip%d.csv" % k] = al_skipped
        al = _bench_metrics(al_daily, al_trades)
        al["skipped"] = skipped_counts(al_skipped)
        al["costs"] = costs_block(al_trades)
        summary["benchmarks"]["always_long_slip%d" % k] = al
        if k == 1:
            bh = res["buy_hold_spy"]
            files["benchmark_buy_hold_spy.csv"] = bh
            summary["benchmarks"]["buy_hold_spy"] = _bench_metrics(_daily_from_equity(bh))
    return summary, files


# ----------------------------------------------------------------------------------------------- output
def write_results(results_root, period, summary, files):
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


def _verdict_lines(summary):
    lines = []
    for hyp, blk in summary["hypotheses"].items():
        c = blk["slip1"]["criteria"]
        lines.append("  %-4s (1 tick) %s: %s" % (hyp, summary["label"], c["verdict"]))
    return lines


# ----------------------------------------------------------------------------------------------- main
def run_command(cmd, data_dir=DATA_DIR, root=ROOT, git=default_git, out=print, periods=None):
    """The guarded run of one period (`is` or `oos`). Raises Refusal on any guard; returns the results directory."""
    data_dir, root = Path(data_dir), Path(root)
    results_root = data_dir / "results"
    final = results_root / cmd

    head = check_clean_tree(git)
    if final.exists():
        raise Refusal("%s already exists: a period runs once and is never overwritten" % final)
    cfg, cfg_path = load_config(data_dir)
    hashes = {"ofl/s2_backtest.py": file_sha256(root / "ofl" / "s2_backtest.py"),
              "tools/run_s2.py": file_sha256(root / "tools" / "run_s2.py"),
              "data/s2/run_config.json": file_sha256(cfg_path)}
    if cmd == "oos":
        check_is_summary(results_root / "is" / "summary.json", head, hashes)

    bounds = periods if periods is not None else period_bounds(cfg["end"])
    start, end = bounds[cmd]
    check_month_files(data_dir, cfg["start"], cfg["end"])
    raw, adj = load_bars(data_dir, "raw"), load_bars(data_dir, "all")
    sessions_checked = validate_bars(raw, adj, cfg["start"], cfg["end"])
    tables = build_tables(raw, adj, cfg["start"], cfg["end"])
    del raw, adj

    summary, files = compute_period(tables, cmd, start, end)
    summary.update({
        "git_head": head,
        "sha256": hashes,
        "data_checks": {"months_checked": len(_months(to_date(cfg["start"]), to_date(cfg["end"]))),
                        "sessions_with_bars": sessions_checked},
        "run_config": cfg,
        "history_start": str(cfg["start"]),
        "n_sessions": {s: int(len(t)) for s, t in tables.items()},
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "python": platform.python_version(), "pandas": pd.__version__, "numpy": np.__version__,
    })
    path = write_results(results_root, cmd, summary, files)
    out("%s: %s (HEAD %s)" % (cmd, summary["label"], head))
    for line in _verdict_lines(summary):
        out(line)
    out("results: %s" % path)
    return path


def main(argv=None, data_dir=DATA_DIR, root=ROOT, git=default_git, out=print, periods=None):
    ap = argparse.ArgumentParser(description="S2 runner: is = in-sample check, oos = the verdict (runs once).")
    ap.add_argument("cmd", choices=("is", "oos"))
    args = ap.parse_args(argv)
    try:
        run_command(args.cmd, data_dir=data_dir, root=root, git=git, out=out, periods=periods)
    except Refusal as e:
        out("REFUSED: %s" % e)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
