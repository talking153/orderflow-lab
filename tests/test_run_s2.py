"""Offline tests for tools/run_s2.py (cards P3.5/P3.6 runner): guards, periods, separate starts, metrics wiring, stress
run, output files. Synthetic bars in a temp dir (June-July 2024, includes the 2024-07-03 early close and 2024-07-05, the
day after); a fake git function; nothing touches data/ or the network."""
import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import run_s2                                              # noqa: E402
from ofl import calendar_nyse, metrics                     # noqa: E402

HIST_START, END = date(2024, 5, 31), date(2024, 7, 19)
PERIODS = {"is": (date(2024, 6, 3), date(2024, 6, 28)), "oos": (date(2024, 7, 1), END)}
EX_DIV_DAY = date(2024, 6, 12)                            # adjusted factor 0.995 before this day, 1.0 from it on


def _ns(d, hm):
    h, m = hm.split(":")
    return int(pd.Timestamp(d.isoformat(), tz="America/New_York").value) + (int(h) * 60 + int(m)) * 60 * 10 ** 9


def _trading_days(first, last):
    cal = calendar_nyse.load_calendar()
    out, d = [], first
    while d <= last:
        if d.weekday() < 5 and cal.get(d) != calendar_nyse.HOLIDAY:
            out.append(d)
        d = date.fromordinal(d.toordinal() + 1)
    return out


def make_bars(data_dir):
    """Few bars per day (09:29 junk, 09:30, 10:00, 15:29, 15:30, 15:59 or 12:59, 16:00 junk), a random walk per symbol."""
    cal = calendar_nyse.load_calendar()
    rng = np.random.default_rng(7)
    rows_raw, rows_adj = {}, {}
    for sym, p0 in (("SPY", 500.0), ("QQQ", 450.0)):
        p = p0
        for d in _trading_days(HIST_START, END):
            early = cal.get(d) == calendar_nyse.EARLY
            f = 0.995 if d < EX_DIV_DAY else 1.0
            p *= 1.0 + rng.normal(0.0, 0.006)
            mins = {"09:29": p * 0.5, "09:30": p, "10:00": p * 0.998,
                    "12:59": p * 1.001 if early else None,
                    "15:29": None if early else round(p * (1 + rng.normal(0, 0.003)), 2),
                    "15:30": None if early else round(p * (1 + rng.normal(0, 0.001)), 2),
                    "15:59": None if early else round(p * (1 + rng.normal(0, 0.003)), 2), "16:00": p * 2.0}
            for hm, v in mins.items():
                if v is None:
                    continue
                v = float(v)
                t = _ns(d, hm)
                month = d.strftime("%Y-%m")
                rows_raw.setdefault(month, []).append((sym, t, v, v + 0.05, v - 0.05, v, 100, 5, v))
                rows_adj.setdefault(month, []).append((sym, t, v * f, (v + 0.05) * f, (v - 0.05) * f, v * f, 100, 5,
                                                       v * f))
    for adj, by_month in (("raw", rows_raw), ("all", rows_adj)):
        d_ = Path(data_dir) / "bars" / adj
        d_.mkdir(parents=True, exist_ok=True)
        for month, rows in by_month.items():                  # monthly files, like the real cache
            df = pd.DataFrame(rows, columns=["symbol", "t_ns", "o", "h", "l", "c", "v", "n", "vw"])
            df = df.astype({"t_ns": "int64", "v": "int64", "n": "int64"}).sort_values("t_ns").reset_index(drop=True)
            df.to_parquet(d_ / ("%s.parquet" % month), index=False)
    (Path(data_dir) / "run_config.json").write_text(
        json.dumps({"start": HIST_START.isoformat(), "end": END.isoformat(), "symbols": ["SPY", "QQQ"]}), encoding="utf-8")


class FakeGit(object):
    def __init__(self, head="a" * 40, dirty="", untracked="", error=None):
        self.head, self.dirty, self.untracked, self.error, self.calls = head, dirty, untracked, error, []

    def __call__(self, args):
        self.calls.append(list(args))
        if self.error is not None:
            raise self.error
        if list(args) == ["status", "--porcelain", "--", "ofl", "tools", "tests", "docs"]:
            return self.untracked
        if list(args) == ["status", "--porcelain", "--untracked-files=no"]:
            return self.dirty
        if list(args) == ["rev-parse", "HEAD"]:
            return self.head + "\n"
        raise AssertionError("unexpected git call %r" % (args,))


class RunnerBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="run_s2_test_"))
        cls.template = cls.tmp / "template"
        make_bars(cls.template)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.dir = self.tmp / self.id().split(".")[-1]
        shutil.copytree(self.template, self.dir)
        self.out = []

    def go(self, cmd, git=None):
        git = git or FakeGit()
        code = run_s2.main([cmd], data_dir=self.dir, root=ROOT, git=git, out=self.out.append, periods=PERIODS)
        return code, git

    def res(self, period):
        return self.dir / "results" / period

    def summary(self, period):
        return json.loads((self.res(period) / "summary.json").read_text(encoding="utf-8"))


class Guards(RunnerBase):
    def test_dirty_tree_refuses_and_writes_nothing(self):
        code, git = self.go("is", FakeGit(dirty=" M ofl/s2_backtest.py\n"))
        self.assertEqual(code, 2)
        self.assertFalse((self.dir / "results").exists())
        self.assertEqual(git.calls[0], ["status", "--porcelain", "--untracked-files=no"])
        self.assertTrue(any("not clean" in o for o in self.out))

    def test_dirty_tree_refuses_oos_too(self):
        self.assertEqual(self.go("is")[0], 0)
        code, _ = self.go("oos", FakeGit(dirty="M  tools/run_s2.py\n"))
        self.assertEqual(code, 2)
        self.assertFalse(self.res("oos").exists())

    def test_oos_before_is_is_refused(self):
        code, _ = self.go("oos")
        self.assertEqual(code, 2)
        self.assertFalse(self.res("oos").exists())

    def test_oos_refused_when_head_differs_from_the_is_run(self):
        self.assertEqual(self.go("is", FakeGit(head="a" * 40))[0], 0)
        code, _ = self.go("oos", FakeGit(head="b" * 40))
        self.assertEqual(code, 2)
        self.assertFalse(self.res("oos").exists())

    def test_oos_runs_with_the_same_head_and_is_never_overwritten(self):
        self.assertEqual(self.go("is")[0], 0)
        self.assertEqual(self.go("oos")[0], 0)
        before = (self.res("oos") / "summary.json").read_bytes()
        code, _ = self.go("oos")
        self.assertEqual(code, 2)
        self.assertEqual((self.res("oos") / "summary.json").read_bytes(), before)

    def test_is_is_never_overwritten(self):
        self.assertEqual(self.go("is")[0], 0)
        before = (self.res("is") / "summary.json").read_bytes()
        code, _ = self.go("is")
        self.assertEqual(code, 2)
        self.assertEqual((self.res("is") / "summary.json").read_bytes(), before)

    def test_missing_run_config_is_refused(self):
        (self.dir / "run_config.json").unlink()
        self.assertEqual(self.go("is")[0], 2)
        self.assertFalse(self.res("is").exists())

    def test_no_temporary_directory_is_left_behind(self):
        self.assertEqual(self.go("is")[0], 0)
        self.assertEqual([p.name for p in (self.dir / "results").iterdir()], ["is"])


class GuardsP33d(RunnerBase):
    """P3.3d: untracked files, IS-summary hashes / corruption, git errors, data completeness, no empty results/."""

    def refused(self, cmd="is", git=None):
        code, _ = self.go(cmd, git)
        self.assertEqual(code, 2)
        self.assertFalse(self.res(cmd).exists())
        return "\n".join(self.out)

    # (1) untracked files and hashes
    def test_untracked_file_under_a_code_dir_refuses(self):
        for untracked in ("?? ofl/scratch.py\n", "?? tools/x.py\n", "?? tests/test_new.py\n", "?? docs/notes.md\n"):
            self.out = []
            msg = self.refused("is", FakeGit(untracked=untracked))
            self.assertIn("untracked", msg)
            self.assertFalse((self.dir / "results").exists())

    def test_the_untracked_check_uses_the_pathspec_status_call(self):
        git = FakeGit(untracked="?? ofl/a.py\n")
        self.go("is", git)
        self.assertIn(["status", "--porcelain", "--", "ofl", "tools", "tests", "docs"], git.calls)

    def test_oos_refused_when_a_recorded_hash_differs(self):
        self.assertEqual(self.go("is")[0], 0)
        path = self.res("is") / "summary.json"
        for key in ("ofl/s2_backtest.py", "tools/run_s2.py", "data/s2/run_config.json"):
            rec = json.loads(path.read_text(encoding="utf-8"))
            good = rec["sha256"][key]
            rec["sha256"][key] = "0" * 64
            path.write_text(json.dumps(rec), encoding="utf-8")
            self.out = []
            msg = self.refused("oos")
            self.assertIn(key, msg)
            rec["sha256"][key] = good
            path.write_text(json.dumps(rec), encoding="utf-8")
        self.assertEqual(self.go("oos")[0], 0)                       # restored: runs

    def test_oos_refused_when_run_config_changed_after_the_is_run(self):
        self.assertEqual(self.go("is")[0], 0)
        cfg = json.loads((self.dir / "run_config.json").read_text(encoding="utf-8"))
        cfg["note"] = "edited"
        (self.dir / "run_config.json").write_text(json.dumps(cfg), encoding="utf-8")
        self.assertIn("run_config.json", self.refused("oos"))

    # (3) git error, corrupt IS summary
    def test_git_error_is_a_clean_refusal(self):
        msg = self.refused("is", FakeGit(error=RuntimeError("fatal: not a git repository")))
        self.assertIn("git", msg)
        self.assertFalse((self.dir / "results").exists())

    def test_corrupt_is_summary_is_a_clean_refusal(self):
        self.assertEqual(self.go("is")[0], 0)
        path = self.res("is") / "summary.json"
        for bad in (b"{not json", b"", b"[1, 2]", b'{"git_head": "' + b"a" * 40 + b'"}', b"\xff\xfe\x00bad"):
            path.write_bytes(bad)
            self.out = []
            self.refused("oos")

    # (2) data completeness
    def test_missing_month_file_refuses_for_either_adjustment(self):
        for adjustment in ("raw", "all"):
            shutil.rmtree(self.dir)
            shutil.copytree(self.template, self.dir)
            (self.dir / "bars" / adjustment / "2024-07.parquet").unlink()
            self.out = []
            msg = self.refused("is")
            self.assertIn("%s/2024-07" % adjustment, msg)

    def test_missing_symbol_refuses(self):
        for adjustment in ("raw", "all"):
            shutil.rmtree(self.dir)
            shutil.copytree(self.template, self.dir)
            for f in (self.dir / "bars" / adjustment).glob("*.parquet"):
                df = pd.read_parquet(f)
                df[df["symbol"] != "QQQ"].to_parquet(f, index=False)
            self.out = []
            msg = self.refused("is")
            self.assertIn("QQQ", msg)

    def test_session_without_any_bar_for_a_symbol_refuses(self):
        bad_day = date(2024, 6, 20)
        for adjustment in ("raw", "all"):
            shutil.rmtree(self.dir)
            shutil.copytree(self.template, self.dir)
            f = self.dir / "bars" / adjustment / "2024-06.parquet"
            df = pd.read_parquet(f)
            lo, hi = _ns(bad_day, "00:00"), _ns(bad_day, "23:59")
            df[~((df["symbol"] == "SPY") & (df["t_ns"] >= lo) & (df["t_ns"] <= hi))].to_parquet(f, index=False)
            self.out = []
            msg = self.refused("is")
            self.assertIn("SPY", msg)
            self.assertIn("2024-06-20", msg)

    def test_holiday_without_bars_is_not_a_missing_session(self):  # 2024-06-19 (Juneteenth) has no bars: fine
        self.assertEqual(self.go("is")[0], 0)

    # (4) no empty results/ folder after a failed write
    def test_failed_write_leaves_no_results_folder(self):
        root = self.dir / "results"
        with self.assertRaises(Exception):
            run_s2.write_results(root, "is", {"a": 1}, {"bad.csv": "not a dataframe"})
        self.assertFalse(root.exists())

    def test_failed_write_keeps_a_preexisting_results_folder_and_other_periods(self):
        root = self.dir / "results"
        (root / "is").mkdir(parents=True)
        (root / "is" / "summary.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(Exception):
            run_s2.write_results(root, "oos", {"a": 1}, {"bad.csv": 5})
        self.assertEqual([p.name for p in root.iterdir()], ["is"])

    def test_every_refusal_leaves_no_results_folder(self):
        self.refused("is", FakeGit(dirty=" M x\n"))
        self.assertFalse((self.dir / "results").exists())
        self.refused("oos")
        self.assertFalse((self.dir / "results").exists())


class Periods(unittest.TestCase):
    def test_default_period_bounds_are_the_registered_ones(self):  # D-Q36, D-Q2
        b = run_s2.period_bounds("2026-10-26")
        self.assertEqual(b["is"], (date(2016, 1, 5), date(2020, 5, 29)))
        self.assertEqual(b["oos"], (date(2020, 6, 1), date(2026, 10, 26)))


class Outputs(RunnerBase):
    @classmethod
    def setUpClass(cls):
        super(Outputs, cls).setUpClass()
        cls.run_dir = cls.tmp / "outputs_run"
        shutil.copytree(cls.template, cls.run_dir)
        cls.git = FakeGit(head="c" * 40)
        assert run_s2.main(["is"], data_dir=cls.run_dir, root=ROOT, git=cls.git, out=lambda s: None, periods=PERIODS) == 0
        assert run_s2.main(["oos"], data_dir=cls.run_dir, root=ROOT, git=cls.git, out=lambda s: None, periods=PERIODS) == 0

    def setUp(self):
        self.dir = self.run_dir

    def csv(self, period, name):
        return pd.read_csv(self.res(period) / name)

    def test_files_per_hypothesis_and_slippage(self):
        names = {p.name for p in self.res("is").iterdir()}
        for hyp in ("base", "atr"):
            for k in (1, 2):
                for kind in ("daily", "trades", "skipped", "ssr"):
                    self.assertIn("%s_%s_slip%d.csv" % (kind, hyp, k), names)
            for s in ("SPY", "QQQ"):
                self.assertIn("signals_%s_%s.csv" % (hyp, s), names)
        for n in ("summary.json", "benchmark_buy_hold_spy.csv", "benchmark_always_long_daily_slip1.csv",
                  "benchmark_always_long_trades_slip2.csv", "benchmark_always_long_skipped_slip1.csv"):
            self.assertIn(n, names)

    def test_provenance_is_recorded(self):
        s = self.summary("is")
        self.assertEqual(s["git_head"], "c" * 40)
        for rel, path in (("ofl/s2_backtest.py", ROOT / "ofl" / "s2_backtest.py"),
                          ("tools/run_s2.py", ROOT / "tools" / "run_s2.py"),
                          ("data/s2/run_config.json", self.dir / "run_config.json")):
            self.assertEqual(s["sha256"][rel], hashlib.sha256(path.read_bytes()).hexdigest(), rel)
        self.assertEqual(s["run_config"]["end"], END.isoformat())

    def test_period_bounds_and_labels(self):
        si, so = self.summary("is"), self.summary("oos")
        self.assertEqual(si["label"], "check only - not a verdict")
        self.assertEqual(so["label"], "VERDICT")
        d_is = self.csv("is", "daily_base_slip1.csv")
        d_oos = self.csv("oos", "daily_base_slip1.csv")
        self.assertEqual(d_is["date"].iloc[0], "2024-06-03")
        self.assertEqual(d_is["date"].iloc[-1], "2024-06-28")
        self.assertEqual(d_oos["date"].iloc[0], "2024-07-01")
        self.assertEqual(d_oos["date"].iloc[-1], END.isoformat())
        self.assertEqual(len(d_is), len(_trading_days(*PERIODS["is"])))      # every trading day is a row
        self.assertEqual(len(d_oos), len(_trading_days(*PERIODS["oos"])))

    def test_each_period_starts_from_25000_independently(self):  # D-Q56a
        for hyp in ("base", "atr"):
            for k in (1, 2):
                d_is = self.csv("is", "daily_%s_slip%d.csv" % (hyp, k))
                d_oos = self.csv("oos", "daily_%s_slip%d.csv" % (hyp, k))
                self.assertEqual(float(d_is["E_open"].iloc[0]), 25000.0)
                self.assertEqual(float(d_oos["E_open"].iloc[0]), 25000.0)
        d_is = self.csv("is", "daily_base_slip1.csv")
        self.assertNotEqual(float(d_is["E_close"].iloc[-1]), 25000.0)         # the IS path did not end flat

    def test_metrics_wiring_matches_ofl_metrics_on_the_csvs(self):
        for period in ("is", "oos"):
            s = self.summary(period)
            for hyp in ("base", "atr"):
                daily = self.csv(period, "daily_%s_slip1.csv" % hyp)
                trades = self.csv(period, "trades_%s_slip1.csv" % hyp)
                m = metrics.compute_metrics(daily, trades)
                got = s["hypotheses"][hyp]["slip1"]["metrics"]
                self.assertEqual(got["n_trades"], m["n_trades"])
                self.assertEqual(got["n_days"], len(daily))
                self.assertAlmostEqual(got["end_equity"], m["end_equity"], places=6)
                self.assertAlmostEqual(got["max_drawdown"], m["max_drawdown"], places=9)
                self.assertEqual(s["hypotheses"][hyp]["slip1"]["criteria"]["verdict"],
                                 metrics.evaluate_criteria(m)["verdict"])
                self.assertIn(s["hypotheses"][hyp]["slip1"]["verdict_label"], ("check only - not a verdict", "VERDICT"))

    def test_stress_run_uses_two_ticks(self):  # D-Q21
        t1 = self.csv("is", "trades_base_slip1.csv")
        t2 = self.csv("is", "trades_base_slip2.csv")
        self.assertGreater(len(t1), 3)
        self.assertEqual(len(t1), len(t2))
        self.assertTrue((t1["date"].to_numpy() == t2["date"].to_numpy()).all())
        sign = np.where(t1["side"] == "long", 1.0, -1.0)
        np.testing.assert_allclose(t2["entry_fill"].to_numpy() - t1["entry_fill"].to_numpy(), sign * 0.01, atol=1e-9)
        np.testing.assert_allclose(t1["exit_fill"].to_numpy() - t2["exit_fill"].to_numpy(), sign * 0.01, atol=1e-9)
        self.assertIn("slip2", self.summary("is")["hypotheses"]["base"])
        self.assertLess(self.summary("is")["hypotheses"]["base"]["slip2"]["metrics"]["end_equity"],
                        self.summary("is")["hypotheses"]["base"]["slip1"]["metrics"]["end_equity"])

    def test_benchmarks_present(self):
        b = self.summary("is")["benchmarks"]
        for k in ("buy_hold_spy", "always_long_slip1", "always_long_slip2"):
            self.assertIn(k, b)
        bh = self.csv("is", "benchmark_buy_hold_spy.csv")
        self.assertEqual(float(bh["E_close"].iloc[0]), 25000.0)
        self.assertEqual(len(bh), len(_trading_days(*PERIODS["is"])))

    def test_statistics_blocks(self):
        blk = self.summary("is")["hypotheses"]["base"]["slip1"]
        trades = self.csv("is", "trades_base_slip1.csv")
        for s in ("SPY", "QQQ"):
            n = int((trades["symbol"] == s).sum())
            self.assertEqual(blk["per_instrument"][s]["n"], n)
            self.assertEqual(blk["per_instrument"][s]["long"]["n"] + blk["per_instrument"][s]["short"]["n"], n)
            self.assertAlmostEqual(blk["per_instrument"][s]["net_pnl"], float(trades[trades["symbol"] == s]["net_pnl"].sum()),
                                   places=9)
        self.assertAlmostEqual(blk["exposure"]["max_exposure"], float(trades["exposure"].max()), places=12)
        self.assertGreaterEqual(blk["exposure"]["max_excess_over_0.5"], 0.0)
        c = blk["costs"]
        self.assertAlmostEqual(c["gross_pnl"] - c["costs"], c["net_pnl"], places=6)
        self.assertIn("2024", blk["metrics"]["by_year"])
        total_skipped = sum(blk["skipped"]["total"].values())
        self.assertEqual(total_skipped, len(self.csv("is", "skipped_base_slip1.csv")))
        self.assertEqual(blk["ssr_short_days"], len(self.csv("is", "ssr_base_slip1.csv")))

    def test_skipped_reasons_cover_the_early_close_days_in_oos(self):  # D-Q19: 2024-07-03 early close, 07-05 day after
        sk = self.csv("oos", "skipped_base_slip1.csv")
        got = {(r["date"], r["symbol"]): r["reason"] for _, r in sk.iterrows()}
        self.assertEqual(got[("2024-07-03", "SPY")], "early close")
        self.assertEqual(got[("2024-07-05", "QQQ")], "after early close")

    def test_ex_dividend_days_are_counted(self):  # D-Q60: the 0.995 -> 1.0 factor step on 2024-06-12
        s = self.summary("is")
        self.assertEqual(s["ex_dividend_days"], {"SPY": 1, "QQQ": 1})
        sig = self.csv("is", "signals_base_SPY.csv")
        self.assertEqual(list(sig.loc[sig["ex_dividend"], "date"]), [EX_DIV_DAY.isoformat()])
        self.assertEqual(self.summary("oos")["ex_dividend_days"], {"SPY": 0, "QQQ": 0})

    def test_summary_is_valid_json_with_no_nan_tokens(self):
        text = (self.res("is") / "summary.json").read_text(encoding="utf-8")
        self.assertNotIn("NaN", text)
        json.loads(text)


if __name__ == "__main__":
    unittest.main()
