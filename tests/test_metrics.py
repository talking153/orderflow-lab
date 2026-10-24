# Copied from orb-sip tests/test_metrics.py (working tree, 2026-10-19), sha256 f9cb4b5ce199
# Removed: class ReportAssets (tests orb.backtest / orb.report_assets, not copied per D-Q24)
"""Offline tests for ofl.metrics on hand-computed series."""
import math
import unittest
from datetime import date

import pandas as pd

from ofl import metrics

DAILY = pd.DataFrame({
    "date": [date(2024, 12, 30), date(2024, 12, 31), date(2025, 1, 2), date(2025, 1, 3)],
    "E_open": [25000.0, 25500.0, 25245.0, 25245.0],
    "day_pnl": [500.0, -255.0, 0.0, 252.45],
    "E_close": [25500.0, 25245.0, 25245.0, 25497.45],
    "n_trades": [2, 1, 0, 1],
})
TRADES = pd.DataFrame({
    "date": [date(2024, 12, 30), date(2024, 12, 30), date(2024, 12, 31), date(2025, 1, 3)],
    "side": ["long", "short", "long", "short"],
    "net_pnl": [300.0, 200.0, -255.0, 252.45],
})


class Primitives(unittest.TestCase):
    def test_sharpe_sample_std_and_sqrt252(self):
        # returns .01,-.01,.02,0 : mean .005, var(ddof=1)=5e-4/3 -> .005/.0129099*sqrt(252) = 6.14817
        self.assertAlmostEqual(metrics.sharpe([0.01, -0.01, 0.02, 0.0]), 6.14817, places=4)

    def test_sharpe_degenerate(self):
        self.assertTrue(math.isnan(metrics.sharpe([0.01])))
        self.assertTrue(math.isnan(metrics.sharpe([0.01, 0.01, 0.01])))   # zero std
        self.assertTrue(math.isnan(metrics.sharpe([])))

    def test_max_drawdown_includes_start_equity(self):
        # 25000 -> 26000 (peak) -> 24700 (-5 %) -> 25500 -> 23400 (-10 %) -> 27000
        eq = [25000, 26000, 24700, 25500, 23400, 27000]
        self.assertAlmostEqual(metrics.max_drawdown(eq), 0.10, places=12)

    def test_max_drawdown_from_the_start_when_equity_only_falls(self):
        self.assertAlmostEqual(metrics.max_drawdown([25000, 24000, 22500]), 0.10, places=12)

    def test_max_drawdown_monotone_up_is_zero(self):
        self.assertEqual(metrics.max_drawdown([25000, 25100, 25200]), 0.0)

    def test_profit_factor(self):
        self.assertAlmostEqual(metrics.profit_factor([100, -50, 200, -100, 0]), 2.0)     # 300 / 150
        self.assertEqual(metrics.profit_factor([10, 20]), math.inf)
        self.assertTrue(math.isnan(metrics.profit_factor([])))
        self.assertEqual(metrics.profit_factor([-5, -5]), 0.0)

    def test_win_rate_avg_win_avg_loss(self):
        pnl = [100, -50, 200, -100, 0]
        self.assertAlmostEqual(metrics.win_rate(pnl), 0.4)          # zero is not a win
        self.assertAlmostEqual(metrics.avg_win(pnl), 150.0)
        self.assertAlmostEqual(metrics.avg_loss(pnl), -75.0)

    def test_total_return_and_cagr(self):
        self.assertAlmostEqual(metrics.total_return(25000, 30000), 0.2)
        # 2024-01-01 open .. 2024-12-31 close = 366 calendar days (ASSUMPTION: /365.25)
        self.assertAlmostEqual(metrics.cagr(25000, 30000, date(2024, 1, 1), date(2024, 12, 31)),
                               1.2 ** (365.25 / 366) - 1, places=12)


class ComputeMetrics(unittest.TestCase):
    def setUp(self):
        self.m = metrics.compute_metrics(DAILY, TRADES)

    def test_headline_numbers(self):
        m = self.m
        self.assertEqual(m["n_trades"], 4)
        self.assertEqual(m["n_days"], 4)
        self.assertAlmostEqual(m["start_equity"], 25000.0)
        self.assertAlmostEqual(m["end_equity"], 25497.45)
        self.assertAlmostEqual(m["total_return"], 497.45 / 25000.0, places=12)
        # zero-trade day 2025-01-02 is INCLUDED: returns .02,-.01,0,.01 -> 6.14817
        self.assertAlmostEqual(m["sharpe"], 6.14817, places=4)
        self.assertAlmostEqual(m["max_drawdown"], 255.0 / 25500.0, places=12)
        self.assertAlmostEqual(m["profit_factor"], 752.45 / 255.0, places=9)
        self.assertAlmostEqual(m["win_rate"], 0.75)
        self.assertAlmostEqual(m["avg_win"], 752.45 / 3, places=9)
        self.assertAlmostEqual(m["avg_loss"], -255.0)

    def test_by_year(self):
        by = self.m["by_year"]
        self.assertEqual(sorted(by), ["2024", "2025"])
        self.assertAlmostEqual(by["2024"]["return"], 245.0 / 25000.0, places=12)      # 25245/25000-1
        self.assertAlmostEqual(by["2025"]["return"], 252.45 / 25245.0, places=12)     # = 0.01
        self.assertEqual(by["2024"]["trades"], 3)
        self.assertEqual(by["2025"]["trades"], 1)
        self.assertAlmostEqual(by["2024"]["sharpe"], 3.7417, places=3)   # returns .02,-.01
        self.assertAlmostEqual(by["2025"]["sharpe"], 11.2250, places=3)  # returns 0,.01

    def test_by_side(self):
        s = self.m["by_side"]
        self.assertEqual(s["long"]["trades"], 2)
        self.assertAlmostEqual(s["long"]["net_pnl"], 45.0)
        self.assertAlmostEqual(s["long"]["profit_factor"], 300.0 / 255.0, places=9)
        self.assertAlmostEqual(s["long"]["win_rate"], 0.5)
        self.assertEqual(s["short"]["trades"], 2)
        self.assertAlmostEqual(s["short"]["net_pnl"], 452.45)
        self.assertEqual(s["short"]["profit_factor"], math.inf)
        self.assertAlmostEqual(s["short"]["win_rate"], 1.0)

    def test_monthly_returns(self):
        mr = metrics.monthly_returns(DAILY)
        self.assertAlmostEqual(mr.loc[2024, 12], 245.0 / 25000.0, places=12)
        self.assertAlmostEqual(mr.loc[2025, 1], 252.45 / 25245.0, places=12)
        self.assertTrue(math.isnan(mr.loc[2024, 11]))

    def test_no_trades(self):
        d = DAILY.copy()
        d["day_pnl"] = 0.0
        d["E_open"] = 25000.0
        d["E_close"] = 25000.0
        m = metrics.compute_metrics(d, TRADES.iloc[0:0])
        self.assertEqual(m["n_trades"], 0)
        self.assertEqual(m["total_return"], 0.0)
        self.assertTrue(math.isnan(m["profit_factor"]))


class Criteria(unittest.TestCase):
    def base(self):
        return {"sharpe": 1.0, "profit_factor": 1.2, "max_drawdown": 0.20, "n_trades": 200,
                "by_year": {"2024": {"return": 0.01}, "2025": {"return": 0.02}, "2026": {"return": 0.001}}}

    def test_boundaries_pass(self):
        r = metrics.evaluate_criteria(self.base())
        self.assertTrue(r["pass"])
        self.assertEqual(r["verdict"], "PASS")

    def test_each_criterion_alone_fails_the_run(self):
        for key, bad in [("sharpe", 0.99), ("profit_factor", 1.19), ("max_drawdown", 0.2001),
                         ("n_trades", 199)]:
            m = self.base()
            m[key] = bad
            r = metrics.evaluate_criteria(m)
            self.assertFalse(r["pass"], key)
            self.assertEqual(r["verdict"], "FAIL")
            self.assertFalse(r[key]["pass"], key)

    def test_a_negative_or_zero_year_fails(self):
        for v in (-0.0001, 0.0):
            m = self.base()
            m["by_year"]["2026"]["return"] = v
            r = metrics.evaluate_criteria(m)
            self.assertFalse(r["pass"])
            self.assertFalse(r["positive_each_year"]["pass"])

    def test_nan_metric_fails(self):
        m = self.base()
        m["sharpe"] = float("nan")
        self.assertFalse(metrics.evaluate_criteria(m)["pass"])


if __name__ == "__main__":
    unittest.main()
