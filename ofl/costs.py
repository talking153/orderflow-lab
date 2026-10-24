# Copied from orb-sip orb/costs.py (working tree, 2026-10-19), sha256 636996463283
"""Trading costs (decision 2026-10-14, docs/phase3_design.md section 3).

  (a) paper: commission 0.0035 $/share on each order (entry and exit); no minimum, no fees.
  (b) full:  commission max(0.35, 0.0035 * shares) per order, plus on the SELL order of the round trip
             (long exit, short entry) the SEC Section 31 fee and the FINRA TAF at the rates effective on
             the trade date (docs/reference/regulatory_fees.csv). Slippage lives in the fill prices.

ASSUMPTION: the trade date is the SEC "charge date" (not confirmed in docs/reference/sources.md).
ASSUMPTION: fees are not rounded to cents.
Not modelled: the TAF low-price exclusion (price below the per-share rate); prices here are > $5.
"""
import csv
from datetime import date
from functools import lru_cache

from .config import PROJECT_ROOT, to_date

FEES_CSV = PROJECT_ROOT / "docs" / "reference" / "regulatory_fees.csv"
COMMISSION_PER_SHARE = 0.0035
COMMISSION_MIN_B = 0.35
VERSIONS = ("a", "b")
SEC = "sec31"
TAF = "finra_taf"


@lru_cache(maxsize=None)
def _load(path):
    rows = []
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            rows.append({
                "fee": r["fee"].strip(),
                "from": date.fromisoformat(r["effective_from"].strip()),
                "to": date.fromisoformat(r["effective_to"].strip()) if r["effective_to"].strip() else None,
                "rate": float(r["rate"]),
                "max": float(r["max_per_trade"]) if r["max_per_trade"].strip() else None,
            })
    return tuple(rows)


def load_fees(path=None):
    """The regulatory fee table (tuple of dict rows) from the reference CSV."""
    return _load(str(path or FEES_CSV))


def _row(fee, d, fees):
    d = to_date(d)
    hits = [r for r in (fees if fees is not None else load_fees())
            if r["fee"] == fee and r["from"] <= d and (r["to"] is None or d <= r["to"])]
    if len(hits) != 1:
        raise ValueError("%s: %d fee rows match %s (expected exactly 1)" % (fee, len(hits), d))
    return hits[0]


def check_version(version):
    if version not in VERSIONS:
        raise ValueError("version must be 'a' or 'b', got %r" % (version,))


def commission(shares, version):
    check_version(version)
    c = COMMISSION_PER_SHARE * shares
    return max(COMMISSION_MIN_B, c) if version == "b" else c


def sec_rate(d, fees=None):
    """SEC Section 31 rate in dollars per $1,000,000 of sales, effective on trade date d."""
    return _row(SEC, d, fees)["rate"]


def sec_fee(sale_notional, d, fees=None):
    return sale_notional * sec_rate(d, fees) / 1_000_000.0


def taf_terms(d, fees=None):
    """(rate per share sold, max per trade) of the FINRA TAF effective on trade date d."""
    r = _row(TAF, d, fees)
    return r["rate"], r["max"]


def taf_fee(shares_sold, d, fees=None):
    rate, cap = taf_terms(d, fees)
    return min(rate * shares_sold, cap)


def trade_costs(side, shares, entry_fill, exit_fill, d, version, fees=None):
    """Costs of one round trip: {'commission', 'sec_fee', 'taf_fee'} (all >= 0, not rounded)."""
    check_version(version)
    if side not in ("long", "short"):
        raise ValueError("side must be 'long' or 'short', got %r" % (side,))
    out = {"commission": 2.0 * commission(shares, version), "sec_fee": 0.0, "taf_fee": 0.0}
    if version == "b":
        sell_fill = exit_fill if side == "long" else entry_fill       # the sell leg of the round trip
        out["sec_fee"] = sec_fee(sell_fill * shares, d, fees)
        out["taf_fee"] = taf_fee(shares, d, fees)
    return out
