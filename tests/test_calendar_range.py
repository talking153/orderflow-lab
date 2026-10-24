"""Offline tests for P1.9 (D-Q31): calendar and fee coverage of 2016-01-01..2026-12-31.

Values below come from docs/reference/sources_calendar_fees_2016.md (ICE/NYSE releases, SEC orders,
FINRA notices); they are hand-copied, not derived from the CSVs.
"""
import csv
import unittest
from datetime import date, datetime, time, timedelta

from ofl import calendar_nyse, costs

START = date(2016, 1, 1)
END = date(2026, 12, 31)


def _calendar_rows():
    with open(calendar_nyse.CALENDAR_CSV, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


class CoverageConstants(unittest.TestCase):
    def test_constants(self):
        self.assertEqual(calendar_nyse.COVERAGE_START, START)
        self.assertEqual(calendar_nyse.COVERAGE_END, END)


class Guard(unittest.TestCase):
    def test_below_range_raises(self):
        for fn in (calendar_nyse.is_holiday, calendar_nyse.last_minute, calendar_nyse.check_coverage):
            for d in (date(2015, 12, 31), date(2015, 12, 24), date(2000, 1, 3), "2015-12-31"):
                with self.assertRaises(ValueError, msg="%s %s" % (fn.__name__, d)):
                    fn(d)

    def test_above_range_raises(self):
        for fn in (calendar_nyse.is_holiday, calendar_nyse.last_minute, calendar_nyse.check_coverage):
            for d in (date(2027, 1, 1), date(2027, 1, 4), date(2030, 6, 3), "2027-01-01"):
                with self.assertRaises(ValueError, msg="%s %s" % (fn.__name__, d)):
                    fn(d)

    def test_datetime_outside_range_raises(self):
        with self.assertRaises(ValueError):
            calendar_nyse.is_holiday(datetime(2027, 1, 4, 10, 0))
        with self.assertRaises(ValueError):
            calendar_nyse.last_minute(datetime(2015, 12, 31, 10, 0))

    def test_guard_applies_with_explicit_cal(self):
        with self.assertRaises(ValueError):
            calendar_nyse.is_holiday(date(2027, 1, 4), cal={})
        with self.assertRaises(ValueError):
            calendar_nyse.last_minute(date(2015, 12, 31), cal={})

    def test_boundaries_inside(self):
        # 2016-01-01 is New Year's Day (holiday); 2026-12-31 is a Thursday, normal session.
        self.assertTrue(calendar_nyse.is_holiday(START))
        with self.assertRaises(ValueError):
            calendar_nyse.last_minute(START)                      # holiday, still ValueError (no session)
        self.assertFalse(calendar_nyse.is_holiday(END))
        self.assertEqual(calendar_nyse.last_minute(END), time(15, 59))
        self.assertEqual(calendar_nyse.check_coverage(START), START)
        self.assertEqual(calendar_nyse.check_coverage(END), END)
        # first normal session in the range
        self.assertEqual(calendar_nyse.last_minute(date(2016, 1, 4)), time(15, 59))

    def test_behaviour_inside_range_unchanged(self):
        self.assertEqual(calendar_nyse.last_minute(date(2024, 1, 2)), time(15, 59))
        self.assertEqual(calendar_nyse.last_minute(date(2024, 7, 3)), time(12, 59))
        self.assertTrue(calendar_nyse.is_holiday("2025-01-09"))


class CalendarCsv(unittest.TestCase):
    def test_all_dates_inside_range(self):
        for r in _calendar_rows():
            d = date.fromisoformat(r["date"])
            self.assertTrue(START <= d <= END, r["date"])

    def test_no_duplicate_dates_and_sorted(self):
        dates = [r["date"] for r in _calendar_rows()]
        self.assertEqual(len(dates), len(set(dates)))
        self.assertEqual(dates, sorted(dates))

    def test_known_types_only(self):
        for r in _calendar_rows():
            self.assertIn(r["type"], (calendar_nyse.HOLIDAY, calendar_nyse.EARLY), r["date"])

    def test_every_row_has_https_source(self):
        for r in _calendar_rows():
            self.assertTrue(r["source_url"].startswith("https://"), r["date"])

    def test_no_holiday_or_early_close_on_weekend(self):
        for r in _calendar_rows():
            self.assertLess(date.fromisoformat(r["date"]).weekday(), 5, r["date"])

    def test_counts_per_year(self):
        # (holidays, early closes) per year, counted by hand from the ICE/NYSE releases.
        want = {2016: (9, 1), 2017: (9, 2), 2018: (10, 3), 2019: (9, 3), 2020: (9, 2), 2021: (9, 1),
                2022: (9, 1), 2023: (10, 2), 2024: (10, 3), 2025: (11, 3), 2026: (10, 2)}
        got = {y: [0, 0] for y in want}
        for r in _calendar_rows():
            d = date.fromisoformat(r["date"])
            got[d.year][0 if r["type"] == calendar_nyse.HOLIDAY else 1] += 1
        self.assertEqual({y: tuple(v) for y, v in got.items()}, want)

    def test_spot_checks_added_rows(self):
        cal = calendar_nyse.load_calendar()
        for d in ("2016-12-26", "2017-01-02", "2018-12-05", "2020-07-03", "2021-12-24", "2022-06-20",
                  "2022-12-26", "2023-01-02", "2023-06-19", "2026-11-26", "2026-12-25"):
            self.assertEqual(cal.get(date.fromisoformat(d)), calendar_nyse.HOLIDAY, d)
        for d in ("2016-11-25", "2017-07-03", "2018-12-24", "2019-07-03", "2019-12-24", "2020-12-24",
                  "2021-11-26", "2022-11-25", "2023-07-03", "2023-11-24", "2026-11-27", "2026-12-24"):
            self.assertEqual(cal.get(date.fromisoformat(d)), calendar_nyse.EARLY, d)
        # normal sessions that look like holidays but are not: 2021-12-31 (Jan 1 2022 was a Saturday, no
        # holiday observed), 2021-06-18 (Juneteenth not yet an NYSE holiday), 2020-07-02, 2022-07-01.
        for d in ("2021-12-31", "2021-06-18", "2020-07-02", "2022-07-01", "2016-12-23", "2017-12-22"):
            self.assertNotIn(date.fromisoformat(d), cal, d)
            self.assertEqual(calendar_nyse.last_minute(d), time(15, 59), d)
        self.assertTrue(calendar_nyse.is_holiday("2018-12-05"))
        self.assertEqual(calendar_nyse.last_minute("2018-12-24"), time(12, 59))


class FeeCoverage(unittest.TestCase):
    def test_exactly_one_row_per_fee_per_day(self):
        fees = costs.load_fees()
        d = START
        while d <= END:
            # _row raises unless exactly one row matches; call it through the public lookups too.
            self.assertGreaterEqual(costs.sec_rate(d, fees), 0.0, str(d))
            rate, cap = costs.taf_terms(d, fees)
            self.assertGreaterEqual(rate, 0.0, str(d))
            self.assertGreaterEqual(cap, 0.0, str(d))
            d += timedelta(days=1)

    def test_independent_overlap_count(self):
        fees = costs.load_fees()
        for fee in (costs.SEC, costs.TAF):
            d = START
            while d <= END:
                n = sum(1 for r in fees if r["fee"] == fee and r["from"] <= d and (r["to"] is None or d <= r["to"]))
                self.assertEqual(n, 1, "%s %s" % (fee, d))
                d += timedelta(days=1)

    def test_rows_contiguous_per_fee(self):
        fees = costs.load_fees()
        for fee in (costs.SEC, costs.TAF):
            rows = sorted((r for r in fees if r["fee"] == fee), key=lambda r: r["from"])
            for a, b in zip(rows, rows[1:]):
                self.assertIsNotNone(a["to"], fee)
                self.assertEqual(a["to"] + timedelta(days=1), b["from"], "%s %s" % (fee, b["from"]))
            for r in rows:
                if r["to"] is not None:
                    self.assertLessEqual(r["from"], r["to"])

    def test_sec_spot_checks(self):
        # (date, $ per $1,000,000): both sides of every change, from the SEC orders.
        want = [("2016-01-01", 18.40), ("2016-02-15", 18.40), ("2016-02-16", 21.80), ("2017-07-03", 21.80),
                ("2017-07-04", 23.10), ("2018-05-21", 23.10), ("2018-05-22", 13.00), ("2019-04-15", 13.00),
                ("2019-04-16", 20.70), ("2020-02-17", 20.70), ("2020-02-18", 22.10), ("2021-02-24", 22.10),
                ("2021-02-25", 5.10), ("2022-05-13", 5.10), ("2022-05-14", 22.90), ("2023-02-26", 22.90),
                ("2023-02-27", 8.00)]
        for d, rate in want:
            self.assertAlmostEqual(costs.sec_rate(d), rate, msg=d)
        # a hand-computed fee: $50,000 sold on 2020-06-01 at $22.10 per million = $1.105
        self.assertAlmostEqual(costs.sec_fee(50_000, "2020-06-01"), 1.105)

    def test_taf_spot_checks(self):
        self.assertEqual(costs.taf_terms("2016-01-01"), (0.000119, 5.95))
        self.assertEqual(costs.taf_terms("2021-12-31"), (0.000119, 5.95))
        self.assertEqual(costs.taf_terms("2022-01-01"), (0.000130, 6.49))
        self.assertEqual(costs.taf_terms("2022-12-31"), (0.000130, 6.49))
        self.assertEqual(costs.taf_terms("2023-01-01"), (0.000145, 7.27))
        # 1,000 shares sold in 2019: 1000 * 0.000119 = 0.119 (cap 5.95 not reached)
        self.assertAlmostEqual(costs.taf_fee(1000, "2019-03-04"), 0.119)
        # 100,000 shares sold in 2022: 13.0 uncapped, capped at 6.49
        self.assertAlmostEqual(costs.taf_fee(100_000, "2022-03-04"), 6.49)


if __name__ == "__main__":
    unittest.main()
