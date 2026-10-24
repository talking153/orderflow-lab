# Copied from orb-sip orb/calendar_nyse.py (working tree, 2026-10-19), sha256 87468ac17f35
# Modified in orderflow-lab P1.9 (D-Q31): coverage guard
"""NYSE holidays and early closes from docs/reference/nyse_calendar.csv (sources in docs/reference/sources.md).

Only the scheduled early closes (13:00 ET) and the full-day closures in the data window are listed; every
other weekday is a normal session. The last regular-session 1-minute bar starts at 15:59 ET, or at 12:59
ET on an early-close day (decision 2026-10-14).

Coverage (D-Q31): the CSV lists every holiday and early close from COVERAGE_START to COVERAGE_END (sources in
docs/reference/sources_calendar_fees_2016.md). A weekday not listed is a normal session ONLY inside that
range; every per-date lookup raises ValueError outside it instead of guessing.
"""
import csv
from datetime import date, time
from functools import lru_cache

from .config import PROJECT_ROOT, to_date

CALENDAR_CSV = PROJECT_ROOT / "docs" / "reference" / "nyse_calendar.csv"
REGULAR_LAST = time(15, 59)
EARLY_LAST = time(12, 59)
EARLY = "early_close_1300"
HOLIDAY = "holiday"
COVERAGE_START = date(2016, 1, 1)
COVERAGE_END = date(2026, 12, 31)


@lru_cache(maxsize=None)
def _load(path):
    cal = {}
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            kind = row["type"].strip()
            if kind not in (EARLY, HOLIDAY):
                raise ValueError("unknown calendar type %r in %s" % (kind, path))
            cal[date.fromisoformat(row["date"].strip())] = kind
    return cal


def load_calendar(path=None):
    """{date: 'holiday' | 'early_close_1300'} from the reference CSV."""
    return dict(_load(str(path or CALENDAR_CSV)))


def check_coverage(d):
    """The date d (date, datetime or ISO string) if inside [COVERAGE_START, COVERAGE_END]; else ValueError."""
    d = to_date(d)
    if not COVERAGE_START <= d <= COVERAGE_END:
        raise ValueError("%s is outside the NYSE calendar coverage %s..%s" % (d, COVERAGE_START, COVERAGE_END))
    return d


def is_holiday(d, cal=None):
    d = check_coverage(d)
    return (cal if cal is not None else load_calendar()).get(d) == HOLIDAY


def last_minute(d, cal=None):
    """Start time of the last regular-session 1-minute bar of day d: 15:59, or 12:59 on an early close."""
    d = check_coverage(d)
    kind = (cal if cal is not None else load_calendar()).get(d)
    if kind == HOLIDAY:
        raise ValueError("%s is an NYSE holiday: no regular session" % d)
    return EARLY_LAST if kind == EARLY else REGULAR_LAST
