"""Offline tests for tools/run_s1.py (ticket P4.7): guards, periods, separate $25,000 starts, metrics wiring, 2x stress,
SSR exclusion (shorts only), Lee-Ready comparison, outputs, reproducibility.

Everything runs on a tiny synthetic data tree in a temp directory: 9 sessions (2024-01-02 .. 2024-01-12) x 4 symbols whose
ticks and bars are generated here and turned into the derived order-flow files and the manifest by the REAL tools/
build_s1_orderflow.py and engine. A fake git function is used; no real data, no network.

Symbols (every day): AAA rank 1, upside failed breakout in bucket 10:00 (a short: target hit, or stop on every third
day); BBB rank 2, downside failed breakout in bucket 10:30 (a long held to the close); CCC rank 3, no breakout; DDD rank 4,
price level +50, upside failed breakout in bucket 10:20 held to the close (a short).
"""
import json
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import build_s1_orderflow as builder                          # noqa: E402
import run_s1                                                 # noqa: E402
from ofl import metrics                                       # noqa: E402
from ofl import orderflow_io as oio                           # noqa: E402
from ofl.config import ET                                     # noqa: E402

DAYS = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-08", "2024-01-09", "2024-01-10",
        "2024-01-11", "2024-01-12"]
PERIODS = {"is": (date(2024, 1, 2), date(2024, 1, 5)), "oos": (date(2024, 1, 8), date(2024, 1, 12))}
SYMBOLS = [("AAA", 1, 5.0), ("BBB", 2, 4.0), ("CCC", 3, 3.0), ("DDD", 4, 2.0)]
N_ROWS = len(DAYS) * len(SYMBOLS)


# ----------------------------------------------------------------------------------------------- synthetic bars / ticks
def et_ns(day, h, m, s=0):
    d = datetime.fromisoformat(day)
    return int(datetime(d.year, d.month, d.day, h, m, s, tzinfo=ET).timestamp()) * 10 ** 9


def minute_prices(kind, sh, variant="target"):
    """{minute index since 09:30: (o, h, l, c)} for the whole session of one symbol-day (390 one-minute bars)."""
    base = 100.0 + sh
    d = {k: (base,) * 4 for k in range(390)}
    d[5] = (base, base + 1.0, base, base)                           # opening-range high (09:35)
    d[6] = (base, base, base - 1.0, base)                           # opening-range low (09:36)
    r2 = lambda x: round(x, 2)                                       # noqa: E731
    if kind in ("short", "short_hold"):
        s = 30 if kind == "short" else 50                            # bucket 10:00 / 10:20
        d[s] = (base, r2(base + 1.8), base, r2(base + 1.5))
        d[s + 1] = (r2(base + 1.5), r2(base + 1.5), r2(base + 0.9), r2(base + 0.95))
        for k in (2, 3, 4):
            d[s + k] = (r2(base + 0.9),) * 4
        d[s + 5] = (r2(base + 1.2), r2(base + 1.3), r2(base + 1.0), r2(base + 1.1))      # entry bar
        for k in range(s + 6, 390):
            d[k] = (r2(base + 1.1),) * 4
        if kind == "short" and variant == "target":
            d[s + 12] = (r2(base + 1.1), r2(base + 1.1), r2(base - 0.5), r2(base + 0.5))
            for k in range(s + 13, 390):
                d[k] = (r2(base + 0.5),) * 4
        if kind == "short" and variant == "stop":
            d[s + 8] = (r2(base + 1.3), r2(base + 1.9), r2(base + 1.2), r2(base + 1.8))
    elif kind == "long":
        s = 60                                                       # bucket 10:30
        d[s] = (base, base, r2(base - 1.7), r2(base - 1.5))
        d[s + 1] = (r2(base - 1.5), r2(base - 0.8), r2(base - 1.5), r2(base - 0.8))
        for k in (2, 3, 4):
            d[s + k] = (r2(base - 0.8),) * 4
        d[s + 5] = (r2(base - 1.3), r2(base - 1.2), r2(base - 1.4), r2(base - 1.25))     # entry bar
        for k in range(s + 6, 390):
            d[k] = (r2(base - 1.25),) * 4
    return d


def tick_sizes(kind):
    sizes = {k: 100 for k in range(120)}
    if kind == "short":
        sizes[30] = 10
    elif kind == "short_hold":
        sizes[50] = 10
    elif kind == "long":
        sizes[60] = 10
    return sizes


def symbol_day(day, sym, kind, sh, variant):
    bars_px = minute_prices(kind, sh, variant)
    sizes = tick_sizes(kind)
    bars, ticks = [], []
    for k in range(390):
        h, m = divmod(9 * 60 + 30 + k, 60)
        o, hi, lo, c = bars_px[k]
        ts = pd.Timestamp(datetime.fromisoformat(day).replace(hour=h, minute=m, tzinfo=ET)).tz_convert("UTC")
        bars.append({"symbol": sym, "t": ts, "o": o, "h": hi, "l": lo, "c": c, "v": 100.0, "n": 1.0, "vw": c})
        if k < 120:                                                  # ticks stop at 11:30 (09:30-11:29)
            ticks.append({"symbol": sym, "t_ns": et_ns(day, h, m, 10), "p": c, "s": sizes[k], "x": "D",
                          "i": 1000 * (SYMBOLS_IDX[sym]) + k, "c": " ", "z": "A", "u": ""})
    return ticks, bars


SYMBOLS_IDX = {s: i + 1 for i, (s, _, _) in enumerate(SYMBOLS)}


def build_tree(root):
    """The synthetic data tree below `root` (= the data root)."""
    root = Path(root)
    ticks_dir, full1m, sel = root / "s1" / "ticks", root / "orbsip" / "raw" / "full1m", root / "orbsip" / "selection"
    quotes = root / "s1" / "quotes"
    for p in (ticks_dir, full1m, sel, quotes):
        p.mkdir(parents=True, exist_ok=True)
    for i, day in enumerate(DAYS):
        variant = "stop" if i % 3 == 2 else "target"
        spec = {"AAA": ("short", 0.0, variant), "BBB": ("long", 0.0, "x"), "CCC": ("none", 0.0, "x"),
                "DDD": ("short_hold", 50.0, "x")}
        t, b = [], []
        for sym, (kind, sh, var) in spec.items():
            tt, bb = symbol_day(day, sym, kind, sh, var)
            t += tt
            b += bb
        pd.DataFrame(t, columns=["symbol", "t_ns", "p", "s", "x", "i", "c", "z", "u"]).astype(
            {"t_ns": "int64", "p": "float64", "s": "int64", "i": "int64"}).to_parquet(ticks_dir / ("%s.parquet" % day),
                                                                                       index=False)
        pd.DataFrame(b).to_parquet(full1m / ("%s.parquet" % day), index=False)
        pd.DataFrame({"date": pd.Timestamp(day), "rank": [r for _, r, _ in SYMBOLS], "symbol": [s for s, _, _ in SYMBOLS],
                      "rvol": [v for _, _, v in SYMBOLS]}).to_parquet(sel / ("top20_%s.parquet" % day), index=False)
    # derived order-flow files + manifest with the real builder / engine
    paths = builder.make_paths(out=root / "derived" / "s1", ticks_dir=ticks_dir, full1m_dir=full1m, selection_dir=sel)
    engine_sha = oio.sha256_file(ROOT / "ofl" / "orderflow_engine.py")
    for day in DAYS:
        res = builder.build_day(day, paths, engine_sha)
        assert res["day_error"] is None, res["day_error"]
    manifest = builder.assemble_manifest(paths)
    assert len(manifest) == N_ROWS and (manifest["status"] == "ok").all(), manifest["status"].unique()
    # run config
    (root / "s1" / "run_config.json").write_text(json.dumps({"start": DAYS[0], "end": DAYS[-1]}), encoding="utf-8")
    # raw daily bars; AAA and BBB have a "SSR" day-t-1 low on 2024-01-04 and 2024-01-08 (l 85 <= 0.9 x 100)
    daily_dir = root / "orbsip" / "raw" / "daily_raw"
    daily_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for d in pd.bdate_range("2023-12-27", "2024-01-12").date:
        for sym, _, _ in SYMBOLS:
            low = 85.0 if (sym in ("AAA", "BBB") and d in (date(2024, 1, 4), date(2024, 1, 8))) else 99.0
            rows.append({"symbol": sym, "date": d, "o": 100.0, "h": 101.0, "l": low, "c": 100.0, "v": 1e6, "n": 1e4,
                         "vw": 100.0})
    pd.DataFrame(rows).to_parquet(daily_dir / "chunk_000.parquet", index=False)
    # SPY adjusted bars: the 15:59 close of day i is 470 + i; junk bars at 15:58 and a QQQ decoy
    s2 = root / "s2" / "bars" / "all"
    s2.mkdir(parents=True, exist_ok=True)
    rows = []
    for i, day in enumerate(DAYS):
        rows.append(("SPY", et_ns(day, 15, 59), 1.0, 1.0, 1.0, 470.0 + i, 1, 1, 1.0))
        rows.append(("SPY", et_ns(day, 15, 58), 1.0, 1.0, 1.0, 1.0, 1, 1, 1.0))
        rows.append(("QQQ", et_ns(day, 15, 59), 1.0, 1.0, 1.0, 9999.0, 1, 1, 1.0))
    pd.DataFrame(rows, columns=["symbol", "t_ns", "o", "h", "l", "c", "v", "n", "vw"]).to_parquet(s2 / "2024-01.parquet",
                                                                                                 index=False)
    # Lee-Ready sample (+ one row outside both periods) and the quotes of the sample symbol-days
    csv = root / "sample.csv"
    csv.write_text("# synthetic D-Q68 sample\norder,date,symbol\n1,2024-01-03,AAA\n2,2024-01-04,BBB\n"
                   "3,2024-01-09,AAA\n4,2025-06-02,ZZZ\n", encoding="utf-8")
    for day, sym in (("2024-01-03", "AAA"), ("2024-01-04", "BBB"), ("2024-01-09", "AAA")):
        # AAA: bid 99 / ask 101 (mid 100): trades above 100 are Lee-Ready buys ; BBB: zero quote -> tick-rule fallback
        bid, ask = (99.0, 101.0) if sym == "AAA" else (0.0, 0.0)
        pd.DataFrame({"t_ns": [et_ns(day, 9, 0), et_ns(day, 9, 29)], "bid_p": [bid, bid], "bid_s": [1, 1],
                      "ask_p": [ask, ask], "ask_s": [1, 1], "bx": ["Q", "Q"], "ax": ["Q", "Q"], "c": ["R", "R"],
                      "z": ["C", "C"]}).to_parquet(quotes / ("%s_%s.parquet" % (day, sym)), index=False)
    return csv


class FakeGit(object):
    def __init__(self, head="a" * 40, dirty="", untracked="", error=None):
        self.head, self.dirty, self.untracked, self.error, self.calls = head, dirty, untracked, error, []

    def __call__(self, args):
        self.calls.append(list(args))
        if self.error is not None:
            raise self.error
        if list(args) == ["status", "--porcelain", "--untracked-files=no"]:
            return self.dirty
        if list(args) == ["status", "--porcelain", "--", "ofl", "tools", "tests", "docs"]:
            return self.untracked
        if list(args) == ["rev-parse", "HEAD"]:
            return self.head + "\n"
        raise AssertionError("unexpected git call %r" % (args,))


class RunnerBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="run_s1_test_"))
        cls.template = cls.tmp / "template"
        build_tree(cls.template)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.dir = self.tmp / self.id().split(".")[-1]
        shutil.copytree(self.template, self.dir)
        self.out = []

    def go(self, cmd, git=None, expected_rows=N_ROWS):
        git = git or FakeGit()
        code = run_s1.main([cmd], data_root=self.dir, root=ROOT, git=git, out=self.out.append, periods=PERIODS,
                           sample_csv=self.dir / "sample.csv", expected_rows=expected_rows)
        return code, git

    def refused(self, cmd="is", git=None, expected_rows=N_ROWS):
        code, _ = self.go(cmd, git, expected_rows)
        self.assertEqual(code, 2, "\n".join(self.out))
        self.assertFalse((self.dir / "s1" / "results" / cmd).exists())
        return "\n".join(self.out)

    def res(self, period):
        return self.dir / "s1" / "results" / period

    def summary(self, period):
        return json.loads((self.res(period) / "summary.json").read_text(encoding="utf-8"))

    def csv(self, period, name):
        return pd.read_csv(self.res(period) / name)


# ----------------------------------------------------------------------------------------------- guards
class Guards(RunnerBase):
    def test_dirty_tree_refuses_and_writes_nothing(self):
        msg = self.refused("is", FakeGit(dirty=" M ofl/s1_backtest.py\n"))
        self.assertIn("not clean", msg)
        self.assertFalse((self.dir / "s1" / "results").exists())

    def test_untracked_file_under_a_code_dir_refuses(self):
        for u in ("?? ofl/x.py\n", "?? tools/x.py\n", "?? tests/x.py\n", "?? docs/x.md\n"):
            self.out = []
            self.assertIn("untracked", self.refused("is", FakeGit(untracked=u)))
        self.assertFalse((self.dir / "s1" / "results").exists())

    def test_git_error_is_a_clean_refusal(self):
        self.assertIn("git", self.refused("is", FakeGit(error=RuntimeError("fatal: not a git repository"))))

    def test_is_is_never_overwritten(self):
        self.assertEqual(self.go("is")[0], 0)
        before = (self.res("is") / "summary.json").read_bytes()
        code, _ = self.go("is")
        self.assertEqual(code, 2)
        self.assertEqual((self.res("is") / "summary.json").read_bytes(), before)

    def test_oos_before_is_is_refused(self):
        self.assertIn("does not exist", self.refused("oos"))

    def test_oos_refused_when_head_differs(self):
        self.assertEqual(self.go("is", FakeGit(head="a" * 40))[0], 0)
        self.assertIn("HEAD", self.refused("oos", FakeGit(head="b" * 40)))

    def test_oos_runs_with_the_same_head_and_is_never_overwritten(self):
        self.assertEqual(self.go("is")[0], 0)
        self.assertEqual(self.go("oos")[0], 0)
        before = (self.res("oos") / "summary.json").read_bytes()
        self.assertEqual(self.go("oos")[0], 2)
        self.assertEqual((self.res("oos") / "summary.json").read_bytes(), before)

    def test_oos_refused_when_a_recorded_hash_differs(self):
        self.assertEqual(self.go("is")[0], 0)
        path = self.res("is") / "summary.json"
        keys = ["ofl/s1_backtest.py", "ofl/orderflow_engine.py", "tools/run_s1.py", "data/derived/s1/manifest.parquet",
                "data/s1/run_config.json"]
        rec0 = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(sorted(rec0["sha256"]), sorted(keys))
        for key in keys:
            rec = json.loads(json.dumps(rec0))
            rec["sha256"][key] = "0" * 64
            path.write_text(json.dumps(rec), encoding="utf-8")
            self.out = []
            self.assertIn(key, self.refused("oos"))
        path.write_text(json.dumps(rec0), encoding="utf-8")
        self.assertEqual(self.go("oos")[0], 0)

    def test_oos_refused_when_run_config_or_manifest_changed_after_is(self):
        self.assertEqual(self.go("is")[0], 0)
        cfg = self.dir / "s1" / "run_config.json"
        cfg.write_text(json.dumps({"start": DAYS[0], "end": DAYS[-1], "note": "edited"}), encoding="utf-8")
        self.assertIn("run_config.json", self.refused("oos"))

    def test_corrupt_is_summary_is_a_clean_refusal(self):
        self.assertEqual(self.go("is")[0], 0)
        path = self.res("is") / "summary.json"
        for bad in (b"{not json", b"", b"[1, 2]", b'{"git_head": "' + b"a" * 40 + b'"}', b"\xff\xfe\x00bad"):
            path.write_bytes(bad)
            self.out = []
            self.refused("oos")

    def test_missing_run_config_is_refused(self):
        (self.dir / "s1" / "run_config.json").unlink()
        self.refused("is")

    # -- manifest
    def _manifest(self):
        return self.dir / "derived" / "s1" / "manifest.parquet"

    def test_manifest_row_count_must_match(self):
        self.assertIn("rows", self.refused("is", expected_rows=N_ROWS + 1))

    def test_manifest_with_a_non_ok_row_is_refused(self):
        m = pd.read_parquet(self._manifest())
        m.loc[3, "status"] = "ValueError: boom"
        m.to_parquet(self._manifest(), index=False)
        self.assertIn("status", self.refused("is"))

    def test_manifest_with_two_engine_hashes_is_refused(self):
        m = pd.read_parquet(self._manifest())
        m.loc[0, "engine_sha256"] = "f" * 64
        m.to_parquet(self._manifest(), index=False)
        self.assertIn("engine", self.refused("is"))

    def test_manifest_engine_hash_must_equal_the_current_engine(self):
        m = pd.read_parquet(self._manifest())
        m["engine_sha256"] = "e" * 64
        m.to_parquet(self._manifest(), index=False)
        self.assertIn("differs", self.refused("is"))

    def test_missing_manifest_is_refused(self):
        self._manifest().unlink()
        self.refused("is")

    # -- missing inputs
    def test_missing_orderflow_file_is_refused(self):
        (self.dir / "derived" / "s1" / "orderflow" / "5min" / "2024-01-03" / "AAA.parquet").unlink()
        self.assertIn("orderflow/5min/2024-01-03/AAA", self.refused("is"))

    def test_missing_top20_file_is_refused(self):
        (self.dir / "orbsip" / "selection" / "top20_2024-01-04.parquet").unlink()
        self.assertIn("top20_2024-01-04", self.refused("is"))

    def test_top20_rank_disagreeing_with_the_manifest_is_refused(self):
        p = self.dir / "orbsip" / "selection" / "top20_2024-01-04.parquet"
        t = pd.read_parquet(p)
        t["rank"] = t["rank"].iloc[::-1].to_numpy()
        t.to_parquet(p, index=False)
        self.assertIn("disagrees", self.refused("is"))

    def test_missing_daily_raw_is_refused(self):
        for f in (self.dir / "orbsip" / "raw" / "daily_raw").glob("*.parquet"):
            f.unlink()
        self.assertIn("daily_raw", self.refused("is"))

    def test_missing_spy_month_is_refused(self):
        (self.dir / "s2" / "bars" / "all" / "2024-01.parquet").unlink()
        self.assertIn("2024-01", self.refused("is"))

    def test_missing_leeready_inputs_are_refused(self):
        (self.dir / "s1" / "quotes" / "2024-01-03_AAA.parquet").unlink()
        self.assertIn("quotes", self.refused("is"))
        self.out = []
        shutil.rmtree(self.dir)
        shutil.copytree(self.template, self.dir)
        (self.dir / "s1" / "ticks" / "2024-01-03.parquet").unlink()
        self.assertIn("ticks", self.refused("is"))
        self.out = []
        (self.dir / "sample.csv").unlink()
        self.assertIn("sample", self.refused("is"))

    def test_leeready_sample_day_missing_in_the_manifest_is_refused(self):
        (self.dir / "sample.csv").write_text("order,date,symbol\n1,2024-01-03,NOPE\n", encoding="utf-8")
        self.assertIn("not in the manifest", self.refused("is"))

    def test_failed_write_leaves_no_results_folder(self):
        root = self.dir / "s1" / "results"
        with self.assertRaises(Exception):
            run_s1.write_results(root, "is", {"a": 1}, {"bad.csv": "not a dataframe"})
        self.assertFalse(root.exists())
        (root / "is").mkdir(parents=True)
        with self.assertRaises(Exception):
            run_s1.write_results(root, "oos", {"a": 1}, {"bad.csv": 5})
        self.assertEqual([p.name for p in root.iterdir()], ["is"])

    def test_every_refusal_leaves_no_results_folder_and_no_temp_dir(self):
        self.refused("is", FakeGit(dirty=" M x\n"))
        self.refused("oos")
        self.assertFalse((self.dir / "s1" / "results").exists())
        self.assertEqual(self.go("is")[0], 0)
        self.assertEqual([p.name for p in (self.dir / "s1" / "results").iterdir()], ["is"])


# ----------------------------------------------------------------------------------------------- runs
class Fingerprint(RunnerBase):
    """P4.7b: the input fingerprint (every file the runner reads, union of both periods) must be identical in `is` and
    `oos`; any change between the two runs is refused."""

    def _mutate(self, path, col=None, csv_append=None):
        path = self.dir / path
        if csv_append is not None:
            path.write_text(path.read_text(encoding="utf-8") + csv_append, encoding="utf-8")
            return
        df = pd.read_parquet(path)
        if col == "extra":
            df["extra"] = 1.0
        else:
            df.loc[df.index[0], col] = float(df[col].iloc[0]) + 1.0
        df.to_parquet(path, index=False)

    def test_unchanged_inputs_proceed_with_an_identical_fingerprint(self):
        self.assertEqual(self.go("is")[0], 0)
        self.assertEqual(self.go("oos")[0], 0)
        a, b = self.summary("is")["input_fingerprint"], self.summary("oos")["input_fingerprint"]
        self.assertEqual(a, b)
        self.assertEqual((self.res("is") / "input_fingerprint.json").read_bytes(),
                         (self.res("oos") / "input_fingerprint.json").read_bytes())

    def test_fingerprint_content(self):
        self.assertEqual(self.go("is")[0], 0)
        s = self.summary("is")["input_fingerprint"]
        fp = json.loads((self.res("is") / "input_fingerprint.json").read_text(encoding="utf-8"))
        # 1 manifest + 1 run_config + 72 order-flow files + 9 top20 + 1 daily_raw + 1 s2 month + 1 sample csv
        # + 3 sample days x (ticks + quotes + full1m)
        self.assertEqual(fp["n_files"], 1 + 1 + 72 + 9 + 1 + 1 + 1 + 9)
        self.assertEqual(s["n_files"], fp["n_files"])
        self.assertEqual(s["combined_sha256"], fp["combined_sha256"])
        files = fp["files"]
        self.assertEqual(len(files), fp["n_files"])
        self.assertEqual(files, sorted(files))
        self.assertEqual(len({f[0] for f in files}), len(files))
        self.assertEqual(run_s1.combined_sha256([tuple(f) for f in files]), fp["combined_sha256"])
        names = {f[0] for f in files}
        for want in ("data/derived/s1/manifest.parquet", "data/s1/run_config.json",
                     "data/derived/s1/orderflow/1min/2024-01-12/DDD.parquet",
                     "data/derived/s1/orderflow/5min/2024-01-02/AAA.parquet",
                     "data/orbsip/selection/top20_2024-01-09.parquet", "data/orbsip/raw/daily_raw/chunk_000.parquet",
                     "data/s2/bars/all/2024-01.parquet", "data/sample.csv", "data/s1/ticks/2024-01-09.parquet",
                     "data/s1/quotes/2024-01-04_BBB.parquet", "data/orbsip/raw/full1m/2024-01-03.parquet"):
            self.assertIn(want, names)
        self.assertNotIn("data/s1/ticks/2024-01-02.parquet", names)           # not a sample day: not read
        from ofl.orderflow_io import sha256_file
        for rel, sha in files:
            self.assertEqual(sha, sha256_file(self.dir / rel[len("data/"):]), rel)

    def test_the_fingerprint_is_deterministic(self):
        lay = run_s1.Layout(self.dir, ROOT, self.dir / "sample.csv")
        man = pd.read_parquet(lay.manifest)
        sample = [(date(2024, 1, 3), "AAA"), (date(2024, 1, 4), "BBB"), (date(2024, 1, 9), "AAA")]
        a = run_s1.compute_fingerprint(lay, man, ["2024-01"], sample)
        b = run_s1.compute_fingerprint(lay, man.sample(frac=1.0, random_state=3), ["2024-01"], list(reversed(sample)))
        self.assertEqual(a, b)
        shutil.copytree(self.dir, self.tmp / "fp_copy")
        lay2 = run_s1.Layout(self.tmp / "fp_copy", ROOT, self.tmp / "fp_copy" / "sample.csv")
        self.assertEqual(run_s1.compute_fingerprint(lay2, man, ["2024-01"], sample), a)

    def test_a_changed_input_between_is_and_oos_is_refused(self):
        cases = [
            ("is-day 1min order-flow file", "derived/s1/orderflow/1min/2024-01-03/AAA.parquet", "o", None),
            ("oos-day 5min order-flow file", "derived/s1/orderflow/5min/2024-01-10/BBB.parquet", "o", None),
            ("daily_raw", "orbsip/raw/daily_raw/chunk_000.parquet", "c", None),
            ("top20 of an oos day", "orbsip/selection/top20_2024-01-11.parquet", "extra", None),
            ("s2 month", "s2/bars/all/2024-01.parquet", "c", None),
            ("sample ticks", "s1/ticks/2024-01-09.parquet", "p", None),
            ("sample quotes", "s1/quotes/2024-01-09_AAA.parquet", "bid_p", None),
            ("sample full1m", "orbsip/raw/full1m/2024-01-09.parquet", "o", None),
            ("sample csv", "sample.csv", None, "5,2025-07-01,YYY\n"),
        ]
        for label, rel, col, csv_append in cases:
            shutil.rmtree(self.dir)
            shutil.copytree(self.template, self.dir)
            self.out = []
            self.assertEqual(self.go("is")[0], 0, label)
            self._mutate(rel, col, csv_append)
            msg = self.refused("oos")
            self.assertIn("input fingerprint", msg, label)
            self.assertIn("data/" + rel, msg, label)

    def test_a_changed_input_never_blocks_is_but_changes_its_fingerprint(self):
        self.assertEqual(self.go("is")[0], 0)
        h1 = self.summary("is")["input_fingerprint"]["combined_sha256"]
        shutil.rmtree(self.dir)
        shutil.copytree(self.template, self.dir)
        self._mutate("orbsip/raw/daily_raw/chunk_000.parquet", "c")
        self.assertEqual(self.go("is")[0], 0)
        self.assertNotEqual(self.summary("is")["input_fingerprint"]["combined_sha256"], h1)

    def test_oos_refused_when_the_is_summary_has_no_fingerprint(self):
        self.assertEqual(self.go("is")[0], 0)
        path = self.res("is") / "summary.json"
        rec = json.loads(path.read_text(encoding="utf-8"))
        del rec["input_fingerprint"]
        path.write_text(json.dumps(rec), encoding="utf-8")
        self.assertIn("fingerprint", self.refused("oos"))

    def test_is_refuses_when_an_oos_only_input_is_missing(self):  # the union is fingerprinted in both runs
        (self.dir / "s1" / "quotes" / "2024-01-09_AAA.parquet").unlink()
        self.assertIn("quotes", self.refused("is"))

    def test_top20_rvol_must_agree_with_the_manifest(self):
        p = self.dir / "orbsip" / "selection" / "top20_2024-01-04.parquet"
        t = pd.read_parquet(p)
        t["rvol"] = t["rvol"] + 1.0
        t.to_parquet(p, index=False)
        self.assertIn("disagrees", self.refused("is"))


class Runs(RunnerBase):
    @classmethod
    def setUpClass(cls):
        super(Runs, cls).setUpClass()
        cls.run_dir = cls.tmp / "runs"
        shutil.copytree(cls.template, cls.run_dir)
        cls.git = FakeGit(head="c" * 40)
        for cmd in ("is", "oos"):
            code = run_s1.main([cmd], data_root=cls.run_dir, root=ROOT, git=cls.git, out=lambda s: None, periods=PERIODS,
                               sample_csv=cls.run_dir / "sample.csv", expected_rows=N_ROWS)
            assert code == 0, cmd

    def setUp(self):
        self.dir = self.run_dir

    # -- files / provenance
    def test_files_and_provenance(self):
        names = {p.name for p in self.res("is").iterdir()}
        for n in ("summary.json", "daily_main.csv", "trades_main.csv", "skipped_main.csv", "daily_stress.csv",
                  "trades_stress.csv", "skipped_stress.csv", "daily_ssr.csv", "trades_ssr.csv", "skipped_ssr.csv",
                  "benchmark_buy_hold_spy.csv", "leeready_comparison.csv"):
            self.assertIn(n, names)
        s = self.summary("is")
        self.assertEqual(s["git_head"], "c" * 40)
        self.assertEqual(s["sha256"]["tools/run_s1.py"], oio.sha256_file(ROOT / "tools" / "run_s1.py"))
        self.assertEqual(s["sha256"]["ofl/s1_backtest.py"], oio.sha256_file(ROOT / "ofl" / "s1_backtest.py"))
        self.assertEqual(s["sha256"]["ofl/orderflow_engine.py"], oio.sha256_file(ROOT / "ofl" / "orderflow_engine.py"))
        self.assertEqual(s["manifest"]["rows"], N_ROWS)
        self.assertEqual(s["manifest"]["rows_in_period"], 16)
        self.assertEqual(self.summary("oos")["manifest"]["rows_in_period"], 20)

    def test_default_period_bounds_are_the_registered_ones(self):  # D-Q2, D-Q62
        b = run_s1.period_bounds("2026-10-12")
        self.assertEqual(b["is"], (date(2024, 1, 2), date(2025, 3, 31)))
        self.assertEqual(b["oos"], (date(2025, 4, 1), date(2026, 10, 12)))

    def test_period_bounds_labels_and_separate_starts(self):  # D-Q66
        self.assertEqual(self.summary("is")["label"], "check only - not a verdict")
        self.assertEqual(self.summary("oos")["label"], "VERDICT")
        d_is, d_oos = self.csv("is", "daily_main.csv"), self.csv("oos", "daily_main.csv")
        self.assertEqual(list(d_is["date"]), DAYS[:4])
        self.assertEqual(list(d_oos["date"]), DAYS[4:])
        for name in ("daily_main.csv", "daily_stress.csv", "daily_ssr.csv"):
            self.assertEqual(float(self.csv("is", name)["E_open"].iloc[0]), 25000.0)
            self.assertEqual(float(self.csv("oos", name)["E_open"].iloc[0]), 25000.0)
        self.assertNotEqual(float(d_is["E_close"].iloc[-1]), 25000.0)

    # -- main run content
    def test_main_run_trades(self):
        t = self.csv("is", "trades_main.csv")
        self.assertEqual(len(t), 12)                                  # AAA, BBB, DDD on each of the 4 IS days
        self.assertEqual(sorted(set(t["symbol"])), ["AAA", "BBB", "DDD"])
        a0 = t[(t["date"] == "2024-01-02") & (t["symbol"] == "AAA")].iloc[0]
        self.assertEqual(a0["side"], "short")
        self.assertEqual(int(a0["shares"]), 403)                      # floor(250 / (101.81 - 101.19))
        self.assertAlmostEqual(float(a0["entry_fill"]), 101.19)
        self.assertEqual(a0["exit_reason"], "target")
        a2 = t[(t["date"] == "2024-01-04") & (t["symbol"] == "AAA")].iloc[0]
        self.assertEqual(a2["exit_reason"], "stop")
        b0 = t[(t["date"] == "2024-01-02") & (t["symbol"] == "BBB")].iloc[0]
        self.assertEqual(b0["side"], "long")
        self.assertEqual(b0["exit_reason"], "close")
        sk = self.csv("is", "skipped_main.csv")
        self.assertEqual(set(sk[sk["symbol"] == "CCC"]["reason"]), {"no breakout"})

    def test_metrics_wiring_and_labels(self):
        for period, label in (("is", "check only - not a verdict"), ("oos", "VERDICT")):
            s = self.summary(period)["main"]
            daily, trades = self.csv(period, "daily_main.csv"), self.csv(period, "trades_main.csv")
            m = metrics.compute_metrics(daily, trades)
            self.assertEqual(s["verdict_label"], label)
            self.assertEqual(s["metrics"]["n_trades"], m["n_trades"])
            self.assertEqual(s["metrics"]["n_days"], len(daily))
            self.assertAlmostEqual(s["metrics"]["end_equity"], m["end_equity"], places=6)
            self.assertEqual(s["criteria"]["verdict"], metrics.evaluate_criteria(m)["verdict"])
            self.assertEqual(s["n_trades"], len(trades))
        self.assertIn("criteria_info_only", self.summary("is")["stress_2_ticks"])
        self.assertIn("criteria_info_only", self.summary("is")["ssr_excluded_diagnostic"])
        self.assertNotIn("criteria", self.summary("is")["stress_2_ticks"])

    def test_report_blocks(self):
        s = self.summary("is")["main"]
        trades = self.csv("is", "trades_main.csv")
        self.assertEqual(sum(v["n"] for v in s["trades_by_exit_reason"].values()), len(trades))
        self.assertEqual(sum(v["n"] for v in s["trades_by_side"].values()), len(trades))
        self.assertEqual(s["trades_by_side"]["short"]["n"], int((trades["side"] == "short").sum()))
        self.assertEqual(sorted(s["trades_by_rank_bucket"]), ["1-5", "11-15", "16-20", "6-10"])
        self.assertEqual(s["trades_by_rank_bucket"]["1-5"]["n"], len(trades))          # ranks 1..4
        self.assertEqual(s["trades_by_rank_bucket"]["6-10"]["n"], 0)
        self.assertEqual(s["trades_by_year"]["2024"]["n"], len(trades))
        self.assertEqual(s["trades_per_month"], {"2024-01": len(trades)})
        r = s["r_multiple"]
        self.assertAlmostEqual(r["mean"], float(trades["r_multiple"].mean()), places=9)
        self.assertAlmostEqual(r["median"], float(trades["r_multiple"].median()), places=9)
        self.assertAlmostEqual(r["p10"], float(np.percentile(trades["r_multiple"], 10)), places=9)
        self.assertAlmostEqual(r["p90"], float(np.percentile(trades["r_multiple"], 90)), places=9)
        c = s["costs"]
        self.assertAlmostEqual(c["gross_pnl"] - c["costs"], c["net_pnl"], places=6)
        self.assertAlmostEqual(c["costs_over_gross"], c["costs"] / c["gross_pnl"], places=9)
        self.assertEqual(s["skipped"]["no breakout"], 4)
        self.assertGreaterEqual(s["max_concurrent_positions"], 2)              # BBB (10:35) overlaps DDD (held to close)
        self.assertGreater(s["max_open_notional_over_E_open"], 1.0)
        self.assertLessEqual(s["max_open_notional_over_E_open"], 4.0)

    def test_stress_run_uses_two_ticks(self):  # D-Q21
        t1, t2 = self.csv("is", "trades_main.csv"), self.csv("is", "trades_stress.csv")
        a1 = t1[(t1["date"] == "2024-01-02") & (t1["symbol"] == "AAA")].iloc[0]
        a2 = t2[(t2["date"] == "2024-01-02") & (t2["symbol"] == "AAA")].iloc[0]
        self.assertAlmostEqual(float(a1["entry_fill"]) - float(a2["entry_fill"]), 0.01, places=9)   # short sells lower
        self.assertLess(float(a2["net_pnl"]), float(a1["net_pnl"]))
        s = self.summary("is")
        self.assertLess(s["stress_2_ticks"]["metrics"]["end_equity"], s["main"]["metrics"]["end_equity"])

    # -- SSR diagnostic
    def test_ssr_diagnostic_removes_short_trades_only(self):  # D-Q22, S1-R4
        t_main, t_ssr = self.csv("is", "trades_main.csv"), self.csv("is", "trades_ssr.csv")
        key = lambda df: set(zip(df["date"], df["symbol"]))                    # noqa: E731
        # 2024-01-05: AAA and BBB both have SSR active (day t-1 low 85 <= 0.9 x 100); AAA is a short, BBB a long
        self.assertIn(("2024-01-05", "AAA"), key(t_main))
        self.assertNotIn(("2024-01-05", "AAA"), key(t_ssr))
        self.assertIn(("2024-01-05", "BBB"), key(t_ssr))
        self.assertIn(("2024-01-05", "DDD"), key(t_ssr))                        # not flagged
        self.assertEqual(len(t_ssr), len(t_main) - 1)
        sk = self.csv("is", "skipped_ssr.csv")
        self.assertEqual(sk[sk["reason"] == "excluded"][["date", "symbol"]].values.tolist(), [["2024-01-05", "AAA"]])
        self.assertEqual(self.summary("is")["ssr_excluded_diagnostic"]["short_trades_excluded_by_ssr"], 1)
        self.assertEqual(self.summary("oos")["ssr_excluded_diagnostic"]["short_trades_excluded_by_ssr"], 1)   # 01-09 AAA

    # -- benchmark
    def test_buy_and_hold_spy_uses_the_last_regular_close(self):  # D-Q69
        bh = self.csv("is", "benchmark_buy_hold_spy.csv")
        self.assertEqual(list(bh["date"]), DAYS[:4])
        np.testing.assert_allclose(bh["E_close"].to_numpy(), [25000.0 * (470.0 + i) / 470.0 for i in range(4)])
        b = self.summary("oos")["benchmark_buy_hold_spy"]
        self.assertAlmostEqual(b["end_equity"], 25000.0 * 478.0 / 474.0, places=6)           # base = first OOS day
        self.assertEqual(b["days_without_close"], 0)

    # -- Lee-Ready comparison
    def test_leeready_comparison(self):  # D-Q68, S1-R5
        df = self.csv("is", "leeready_comparison.csv").fillna("")
        self.assertEqual(df[["date", "symbol"]].values.tolist(), [["2024-01-03", "AAA"], ["2024-01-04", "BBB"]])
        a, b = df.iloc[0], df.iloc[1]
        self.assertEqual((a["tick_status"], a["tick_side"], a["tick_bucket"][-14:-9]), ("trade", "short", "10:00"))
        self.assertEqual(a["lr_status"], "breakout without failure")             # LR deltas are positive, AR undefined
        self.assertEqual(a["lr_side"], "")
        self.assertFalse(bool(a["same_signal"]))
        self.assertEqual((b["tick_status"], b["tick_side"], b["lr_status"], b["lr_side"]), ("trade", "long", "trade", "long"))
        self.assertTrue(bool(b["same_signal"]))
        self.assertAlmostEqual(float(b["tick_r_multiple"]), float(b["lr_r_multiple"]), places=12)
        lr = self.summary("is")["leeready"]
        self.assertEqual(lr["n_sample_symbol_days"], 2)
        self.assertEqual((lr["signal_both"], lr["signal_tick_only"], lr["signal_lr_only"], lr["signal_neither"]), (1, 1, 0, 0))
        self.assertEqual((lr["same_side_and_bucket"], lr["trade_both"], lr["trade_tick_only"], lr["trade_lr_only"]),
                         (1, 1, 1, 0))
        # the tick-rule trade of the AAA sample day is the main run's trade (same frames, same rules): r_multiple agrees
        t = self.csv("is", "trades_main.csv")
        a_tr = t[(t["date"] == "2024-01-03") & (t["symbol"] == "AAA")].iloc[0]
        self.assertAlmostEqual(float(a["tick_r_multiple"]), float(a_tr["r_multiple"]), places=9)

    def test_leeready_only_uses_sample_days_inside_the_period(self):
        df = self.csv("oos", "leeready_comparison.csv")
        self.assertEqual(df[["date", "symbol"]].values.tolist(), [["2024-01-09", "AAA"]])      # 2025-06-02 ZZZ ignored
        self.assertEqual(self.summary("oos")["leeready"]["n_sample_symbol_days"], 1)


class Reproducibility(RunnerBase):
    def test_two_runs_give_identical_files(self):
        other = self.tmp / "repro_other"
        shutil.copytree(self.template, other)
        self.assertEqual(self.go("is")[0], 0)
        git = FakeGit()
        self.assertEqual(run_s1.main(["is"], data_root=other, root=ROOT, git=git, out=lambda s: None, periods=PERIODS,
                                     sample_csv=other / "sample.csv", expected_rows=N_ROWS), 0)
        a, b = self.res("is"), other / "s1" / "results" / "is"
        self.assertEqual(sorted(p.name for p in a.iterdir()), sorted(p.name for p in b.iterdir()))
        for p in a.iterdir():
            if p.name == "summary.json":
                sa, sb = json.loads(p.read_text(encoding="utf-8")), json.loads((b / p.name).read_text(encoding="utf-8"))
                for s in (sa, sb):
                    s.pop("generated_utc")
                self.assertEqual(sa, sb)
            else:
                self.assertEqual(p.read_bytes(), (b / p.name).read_bytes(), p.name)


if __name__ == "__main__":
    unittest.main()
