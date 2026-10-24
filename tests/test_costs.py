# Copied from orb-sip tests/test_costs.py (working tree, 2026-10-19), sha256 b12a1702a9a0
"""Offline tests for ofl.costs and ofl.calendar_nyse (hand-computed values)."""
import unittest
from datetime import date, time

from ofl import calendar_nyse, costs


class Commission(unittest.TestCase):
    def test_version_a_has_no_minimum(self):
        self.assertAlmostEqual(costs.commission(10, "a"), 0.035)
        self.assertAlmostEqual(costs.commission(500, "a"), 1.75)

    def test_version_b_minimum_is_35_cents(self):
        self.assertAlmostEqual(costs.commission(10, "b"), 0.35)       # 0.035 < 0.35
        self.assertAlmostEqual(costs.commission(100, "b"), 0.35)      # exactly 0.35
        self.assertAlmostEqual(costs.commission(101, "b"), 0.3535)    # just above the minimum
        self.assertAlmostEqual(costs.commission(500, "b"), 1.75)

    def test_unknown_version_rejected(self):
        with self.assertRaises(ValueError):
            costs.commission(10, "c")


class SecRates(unittest.TestCase):
    def test_rate_by_effective_date_incl_boundaries(self):
        cases = [
            (date(2023, 12, 1), 8.00), (date(2024, 5, 21), 8.00),
            (date(2024, 5, 22), 27.80), (date(2025, 5, 13), 27.80),
            (date(2025, 5, 14), 0.00), (date(2026, 4, 3), 0.00),
            (date(2026, 4, 4), 20.60), (date(2026, 10, 12), 20.60),
        ]
        for d, rate in cases:
            self.assertAlmostEqual(costs.sec_rate(d), rate, msg=str(d))

    def test_sec_fee_is_notional_times_rate_per_million_not_rounded(self):
        # 50,495 * 8.00 / 1e6 = 0.40396
        self.assertAlmostEqual(costs.sec_fee(50495.0, date(2024, 1, 2)), 0.40396, places=9)
        # 50,495 * 27.80 / 1e6 = 1.403761
        self.assertAlmostEqual(costs.sec_fee(50495.0, date(2024, 6, 3)), 1.403761, places=9)
        self.assertEqual(costs.sec_fee(50495.0, date(2025, 6, 2)), 0.0)

    def test_date_outside_the_table_raises(self):
        with self.assertRaises(ValueError):
            costs.sec_rate(date(2015, 2, 13))  # was 2022-01-03; moved before the table start after the D-Q31 extension (P1.9)


class TafRates(unittest.TestCase):
    def test_terms_by_date(self):
        self.assertEqual(costs.taf_terms(date(2024, 1, 2)), (0.000166, 8.30))
        self.assertEqual(costs.taf_terms(date(2025, 12, 31)), (0.000166, 8.30))
        self.assertEqual(costs.taf_terms(date(2026, 1, 2)), (0.000195, 9.79))
        self.assertEqual(costs.taf_terms(date(2026, 9, 30)), (0.000195, 9.79))
        self.assertEqual(costs.taf_terms(date(2026, 10, 1)), (0.0, 0.0))
        self.assertEqual(costs.taf_terms(date(2026, 10, 12)), (0.0, 0.0))

    def test_taf_below_cap(self):
        self.assertAlmostEqual(costs.taf_fee(500, date(2024, 1, 2)), 0.083, places=9)

    def test_taf_cap_binds(self):
        # 100,000 sh * 0.000166 = 16.60 -> capped at 8.30 ; 2026: 19.50 -> 9.79
        self.assertAlmostEqual(costs.taf_fee(100000, date(2024, 1, 2)), 8.30, places=9)
        self.assertAlmostEqual(costs.taf_fee(100000, date(2026, 3, 2)), 9.79, places=9)
        # exactly at the cap boundary: 50,000 * 0.000166 = 8.30
        self.assertAlmostEqual(costs.taf_fee(50000, date(2024, 1, 2)), 8.30, places=9)

    def test_taf_fee_holiday_is_zero(self):
        self.assertEqual(costs.taf_fee(100000, date(2026, 10, 5)), 0.0)


class TradeCosts(unittest.TestCase):
    D = date(2024, 1, 2)

    def test_version_a_commission_only(self):
        c = costs.trade_costs("long", 500, 100.0, 101.0, self.D, "a")
        self.assertAlmostEqual(c["commission"], 3.5)
        self.assertEqual(c["sec_fee"], 0.0)
        self.assertEqual(c["taf_fee"], 0.0)

    def test_version_b_long_charges_fees_on_the_exit_sale(self):
        c = costs.trade_costs("long", 500, 100.01, 100.99, self.D, "b")
        self.assertAlmostEqual(c["commission"], 3.5)                  # 2 * 1.75
        self.assertAlmostEqual(c["sec_fee"], 100.99 * 500 * 8.0 / 1e6, places=9)   # 0.40396
        self.assertAlmostEqual(c["taf_fee"], 0.083, places=9)

    def test_version_b_short_charges_fees_on_the_entry_sale(self):
        c = costs.trade_costs("short", 500, 98.99, 98.01, self.D, "b")
        self.assertAlmostEqual(c["sec_fee"], 98.99 * 500 * 8.0 / 1e6, places=9)    # 0.39596 (entry leg)
        self.assertAlmostEqual(c["taf_fee"], 0.083, places=9)

    def test_fees_use_the_trade_date_rate(self):
        c1 = costs.trade_costs("long", 500, 100.0, 100.0, date(2024, 5, 21), "b")
        c2 = costs.trade_costs("long", 500, 100.0, 100.0, date(2024, 5, 22), "b")
        self.assertAlmostEqual(c1["sec_fee"], 50000 * 8.0 / 1e6, places=9)         # 0.40
        self.assertAlmostEqual(c2["sec_fee"], 50000 * 27.8 / 1e6, places=9)        # 1.39
        c3 = costs.trade_costs("long", 500, 100.0, 100.0, date(2026, 10, 6), "b")
        self.assertEqual(c3["taf_fee"], 0.0)

    def test_bad_side_rejected(self):
        with self.assertRaises(ValueError):
            costs.trade_costs("flat", 1, 1.0, 1.0, self.D, "b")


class Calendar(unittest.TestCase):
    def test_last_minute_regular_and_early_close(self):
        self.assertEqual(calendar_nyse.last_minute(date(2024, 1, 2)), time(15, 59))
        for d in [date(2024, 7, 3), date(2024, 11, 29), date(2024, 12, 24),
                  date(2025, 7, 3), date(2025, 11, 28), date(2025, 12, 24)]:
            self.assertEqual(calendar_nyse.last_minute(d), time(12, 59), str(d))

    def test_holiday_is_flagged_and_has_no_session(self):
        self.assertTrue(calendar_nyse.is_holiday(date(2025, 1, 9)))
        self.assertFalse(calendar_nyse.is_holiday(date(2024, 1, 2)))
        with self.assertRaises(ValueError):
            calendar_nyse.last_minute(date(2025, 1, 9))


if __name__ == "__main__":
    unittest.main()
