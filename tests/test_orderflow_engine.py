"""Offline tests for ofl.orderflow_engine, written BEFORE the module exists (P2.1, tests first).

Source of every expected value: docs/phase2_plan.md ("Engine API contract"), docs/decisions.md rows
D-Q3, D-Q4, D-Q5, D-Q6, D-Q32, D-Q33, D-Q39 ... D-Q44, docs/orderflow_engine_spec.md and the Alpaca FAQ
bar-update table transcribed in docs/reference/alpaca_api.md section 4.2. All numbers are derived by hand
(arithmetic is shown in the comments) and never from running the engine. No files are read or written, no
network. No case is skipped: former ambiguities were settled by D-Q45, D-Q46, D-Q47 (P2.1b).

Conventions used by the fixtures below:
* trade codes are the comma-joined strings as cached, e.g. " ,I", " ,4,I", " ,F"; a blank code is " ".
* ET = America/New_York; a trade time is built from an ET wall-clock string (fixtures only) or from explicit
  UTC literals (DST tests).
* hand-built "prepared" frames carry t_ns, p, s, cls, minute (tz-aware ET), side.
* bars handed to orderflow_1min are in the normalize_bars output format: t_ns, o, h, l, c, v, vw.
"""
import math
import random
import unittest
from datetime import date

import numpy as np
import pandas as pd

from ofl import orderflow_engine as oe

ET = "America/New_York"
NORMAL_DAY = date(2024, 3, 11)        # Monday, EDT (UTC-4), regular 16:00 close
EST_DAY = date(2024, 3, 8)            # Friday, EST (UTC-5), regular close (DST starts 2024-03-10)
EARLY_DAY = date(2024, 11, 29)        # Friday after Thanksgiving, early close 13:00 (nyse_calendar.csv)


# ----------------------------------------------------------------------------------------------- fixtures
def ns(day, hms, nanos=0):
    """UTC nanoseconds of an ET wall-clock time (fixture helper only)."""
    return pd.Timestamp("%s %s" % (day, hms), tz=ET).value + nanos


def et(day, hms):
    return pd.Timestamp("%s %s" % (day, hms), tz=ET)


def tr(hms, p, s=100, c=" ", z="A", u="", i=None, nanos=0):
    return {"hms": hms, "p": p, "s": s, "c": c, "z": z, "u": u, "i": i, "nanos": nanos}


def trades_df(day, rows):
    """Raw cached-trade frame from tr() dicts (ids default to 1000 + position)."""
    out = []
    for k, r in enumerate(rows):
        out.append({"t_ns": ns(day, r["hms"], r["nanos"]), "p": float(r["p"]), "s": int(r["s"]), "x": "P",
                    "i": 1000 + k if r["i"] is None else r["i"], "c": r["c"], "z": r["z"], "u": r["u"]})
    return pd.DataFrame(out)


def prep_df(day, rows):
    """Hand-built 'prepared' frame. rows: (hms, p, s, cls, side[, nanos])."""
    recs = []
    for k, r in enumerate(rows):
        hms, p, s, cls, side = r[:5]
        nanos = r[5] if len(r) > 5 else 0
        t = ns(day, hms, nanos)
        recs.append({"t_ns": t, "p": float(p), "s": int(s), "i": k, "cls": cls, "side": side,
                     "minute": pd.Timestamp(t, tz="UTC").tz_convert(ET).floor("min")})
    df = pd.DataFrame(recs, columns=["t_ns", "p", "s", "i", "cls", "side", "minute"])
    df = df.astype({"t_ns": "int64", "p": "float64", "s": "int64", "i": "int64", "side": "int8"})
    df["cls"] = df["cls"].astype(object)
    df["minute"] = pd.DatetimeIndex(df["minute"]) if recs else pd.DatetimeIndex([], tz=ET)
    return df


def bars_df(day, rows):
    """Normalized bars. rows: (hhmm, o, h, l, c, v, vw)."""
    recs = [{"t_ns": ns(day, hhmm + ":00"), "o": o, "h": h, "l": l, "c": c, "v": v, "vw": vw}
            for (hhmm, o, h, l, c, v, vw) in rows]
    df = pd.DataFrame(recs, columns=["t_ns", "o", "h", "l", "c", "v", "vw"])
    return df.astype({"t_ns": "int64", "o": "float64", "h": "float64", "l": "float64", "c": "float64",
                      "v": "int64", "vw": "float64"})


def get_row(df, day, hhmm, col="minute"):
    sel = df[df[col] == et(day, hhmm + ":00")]
    assert len(sel) == 1, "expected exactly one row for %s %s, got %d" % (day, hhmm, len(sel))
    return sel.iloc[0]


ZERO_COLS = ["vol_classified", "vol_auction", "vol_other_volume_only", "vol_unknown_code",
             "buy_volume", "sell_volume", "unclassified_volume", "bar_delta", "n_trades", "n_unknown_code"]
VWAP_COLS = ["vwap", "vwap_sd", "band_up1", "band_dn1", "band_up2", "band_dn2"]
OF1_COLS = (["minute", "o", "h", "l", "c", "bar_volume", "vw"] + ZERO_COLS[:4] + ZERO_COLS[4:7]
            + ["bar_delta", "cvd"] + VWAP_COLS + ["n_trades", "n_unknown_code"])


class Base(unittest.TestCase):
    def assertNaN(self, x, msg=None):
        self.assertTrue(x is None or (isinstance(x, float) and math.isnan(x)) or bool(pd.isna(x)),
                        msg or "expected NaN, got %r" % (x,))

    def assertSeriesNaNEqual(self, a, b):
        np.testing.assert_array_equal(np.asarray(a, dtype=float), np.asarray(b, dtype=float))


# ======================================================================================== 1. condition_class
class ConditionClass(Base):
    def test_blank_code_is_regular_classified(self):
        # D-Q39 / FAQ row "` ` Regular Sale | AB | G G G"
        for tape in ("A", "B"):
            self.assertEqual(oe.condition_class(" ", tape), "classified", tape)
        # the plan: "a blank code = regular"; an empty list of codes (empty string) has no restricting code
        self.assertEqual(oe.condition_class("", "A"), "classified")

    def test_return_values_are_the_five_class_names(self):
        # Engine API contract: one of five strings
        got = {oe.condition_class(c, "A") for c in (" ", " ,O", " ,4", " ,M", " ,S")}
        self.assertEqual(got, {"classified", "auction", "other_volume_only", "no_update", "unknown_code"})

    def test_tape_a_and_b_single_codes(self):
        # FAQ table rows valid for tape AB (all minute-bar columns): G G G -> classified; R R G -> other_volume_only;
        # R R R -> no_update; O/5/6 are G G G but are auction prints (D-Q39); I is volume-only but classified (D-Q33)
        expected = {
            " ": "classified",          # row " " Regular Sale AB G G G
            "E": "classified",          # row E Automatic Execution AB G G G
            "F": "classified",          # row F Intermarket Sweep ABC G G G
            "K": "classified",          # row K Rule 127 or Rule 155 ABC G G G
            "L": "classified",          # row L Sold Last ABC G G G
            "T": "classified",          # row T Extended Hours Trade ABCO, bar type M: G G G
            "X": "classified",          # row X Cross Trade ABC G G G
            "I": "classified",          # row I Odd Lot ABCO R R G, but D-Q33: odd lots are classified
            "B": "other_volume_only",   # row B Average Price Trade AB R R G
            "C": "other_volume_only",   # row C Cash Sale ABCO R R G
            "H": "other_volume_only",   # row H Price Variation ABC R R G
            "N": "other_volume_only",   # row N Next Day ABCO R R G
            "P": "other_volume_only",   # row P Prior Reference Price ABCO, bar type M: R R G
            "R": "other_volume_only",   # row R Seller ABCO R R G
            "U": "other_volume_only",   # row U Extended Trading Hours ABCO R R G
            "V": "other_volume_only",   # row V Contingent Trade ABC R R G
            "Z": "other_volume_only",   # row Z Sold Out Of Sequence ABC, bar type M: R R G
            "4": "other_volume_only",   # row 4 Derivatively Priced ABC, bar type M: R R G
            "7": "other_volume_only",   # row 7 Qualified Contingent ABC R R G
            "M": "no_update",           # row M Market Center Official Close ABC R R R
            "Q": "no_update",           # row Q Market Center Official Open ABC R R R
            "9": "no_update",           # row 9 Corrected Consolidated Close ABC, bar type M: R R R
            "O": "auction",             # row O Market Center Opening Trade ABC G G G (D-Q39 auction code)
            "5": "auction",             # row 5 Market Center Reopening Trade ABC G G G
            "6": "auction",             # row 6 Market Center Closing Trade ABC G G G
        }
        for tape in ("A", "B"):
            for code, cls in expected.items():
                with self.subTest(tape=tape, code=code):
                    self.assertEqual(oe.condition_class(code, tape), cls)

    def test_tape_c_single_codes(self):
        # FAQ table rows valid for tape C (minute bar type)
        expected = {
            "@": "classified",          # row @ Regular Sale CO G G G
            "A": "classified",          # row A Acquisition C G G G
            "B": "classified",          # row B Bunched Trade C G G G  (differs from tape A/B, see next test)
            "D": "classified",          # row D Distribution C G G G
            "F": "classified",          # row F ABC
            "K": "classified", "L": "classified", "T": "classified", "X": "classified",
            "Y": "classified",          # row Y Yellow Flag Regular Trade C G G G
            "I": "classified",          # D-Q33
            "C": "other_volume_only",   # row C ABCO R R G
            "G": "other_volume_only",   # row G Bunched Sold Trade C, bar type M: R R G
            "H": "other_volume_only", "N": "other_volume_only", "P": "other_volume_only",
            "R": "other_volume_only", "U": "other_volume_only", "V": "other_volume_only",
            "W": "other_volume_only",   # row W Average Price Trade CO R R G
            "Z": "other_volume_only", "4": "other_volume_only", "7": "other_volume_only",
            "M": "no_update", "Q": "no_update", "9": "no_update",
            "O": "auction", "5": "auction", "6": "auction",
        }
        for code, cls in expected.items():
            with self.subTest(code=code):
                self.assertEqual(oe.condition_class(code, "C"), cls)

    def test_code_B_differs_by_tape(self):
        # FAQ: "| `B` | Average Price Trade | AB | MD | R | R | G |" vs "| `B` | Bunched Trade | C | MD | G | G | G |"
        self.assertEqual(oe.condition_class("B", "A"), "other_volume_only")
        self.assertEqual(oe.condition_class("B", "B"), "other_volume_only")
        self.assertEqual(oe.condition_class("B", "C"), "classified")
        self.assertEqual(oe.condition_class(" ,B", "A"), "other_volume_only")
        self.assertEqual(oe.condition_class("@,B", "C"), "classified")

    def test_code_W_on_tape_c_is_volume_only(self):
        # FAQ: "| `W` | Average Price Trade | CO | MD | R | R | G |"
        self.assertEqual(oe.condition_class("W", "C"), "other_volume_only")
        self.assertEqual(oe.condition_class("@,W", "C"), "other_volume_only")

    def test_multi_code_odd_lot_with_regular_is_classified(self):
        # D-Q33/D-Q39: only price-updating codes and/or I -> classified (spike string " ,I")
        self.assertEqual(oe.condition_class(" ,I", "A"), "classified")
        self.assertEqual(oe.condition_class(" ,F,I", "A"), "classified")
        self.assertEqual(oe.condition_class(" ,F", "A"), "classified")
        self.assertEqual(oe.condition_class("I", "A"), "classified")
        self.assertEqual(oe.condition_class("@,F,T,I", "C"), "classified")   # R-TR example conditions

    def test_multi_code_volume_only_code_beats_odd_lot_and_regular(self):
        # D-Q39: any volume-only code other than I -> delta 0, no reference update (spike strings " ,4,I", " ,4,B")
        self.assertEqual(oe.condition_class(" ,4,I", "A"), "other_volume_only")
        self.assertEqual(oe.condition_class(" ,4,B", "A"), "other_volume_only")
        self.assertEqual(oe.condition_class(" ,7,V", "A"), "other_volume_only")
        self.assertEqual(oe.condition_class(" ,4", "A"), "other_volume_only")
        self.assertEqual(oe.condition_class("I,4", "A"), "other_volume_only")      # order of codes irrelevant
        self.assertEqual(oe.condition_class(" ,F,Z", "B"), "other_volume_only")

    def test_no_update_code_wins_over_everything(self):
        # D-Q39 "any no-update code (e.g. M, Q, 9) -> excluded"; FAQ "the strictest rule is applied"
        self.assertEqual(oe.condition_class(" ,Q", "A"), "no_update")             # spike string " ,Q"
        self.assertEqual(oe.condition_class(" ,M", "A"), "no_update")
        self.assertEqual(oe.condition_class("4,M", "A"), "no_update")             # beats volume-only
        self.assertEqual(oe.condition_class("6,M", "A"), "no_update")             # beats auction (6 + M = closing print)
        self.assertEqual(oe.condition_class("O,Q", "A"), "no_update")             # beats auction (O + Q = opening print)
        self.assertEqual(oe.condition_class(" ,I,9", "A"), "no_update")           # beats classified / odd lot
        self.assertEqual(oe.condition_class("S,M", "A"), "no_update")             # beats an unknown code
        self.assertEqual(oe.condition_class("M,@", "C"), "no_update")

    def test_auction_codes(self):
        # D-Q39 "any auction code O/5/6 -> volume, delta 0"; spike string " ,O"
        for code in ("O", "5", "6"):
            with self.subTest(code=code):
                self.assertEqual(oe.condition_class(code, "A"), "auction")
                self.assertEqual(oe.condition_class(" ," + code, "A"), "auction")
                self.assertEqual(oe.condition_class(" ,F," + code, "A"), "auction")
                self.assertEqual(oe.condition_class(" ,I," + code, "A"), "auction")   # I does not rescue an auction print

    def test_code_absent_from_faq_table_is_unknown(self):
        # D-Q39: "a code not in the FAQ table -> volume, delta 0, counted in a QA column"
        # S, J, 1 and 8 do not appear in the 38-row table (alpaca_api.md 4.2) on any tape
        for tape in ("A", "B", "C"):
            for code in ("S", "J", "1", "8"):
                with self.subTest(tape=tape, code=code):
                    self.assertEqual(oe.condition_class(code, tape), "unknown_code")
        self.assertEqual(oe.condition_class(" ,S", "A"), "unknown_code")          # unknown + regular
        self.assertEqual(oe.condition_class(" ,I,S", "A"), "unknown_code")        # unknown + odd lot

    def test_blank_and_at_sign_are_regular_on_every_tape(self):
        # D-Q45(a): the blank code (FAQ: "| ` ` | Regular Sale | AB | MD | G | G | G |") and `@`
        # (FAQ: "| `@` | Regular Sale | CO | MD | G | G | G |") both mean regular sale on every tape -> classified
        for tape in ("A", "B", "C"):
            for code in (" ", "@"):
                with self.subTest(tape=tape, code=code):
                    self.assertEqual(oe.condition_class(code, tape), "classified")
        self.assertEqual(oe.condition_class(" ", "C"), "classified")          # blank on tape C (listed for AB only)
        self.assertEqual(oe.condition_class("@", "A"), "classified")          # `@` on tape A (listed for CO only)
        self.assertEqual(oe.condition_class("@,F", "B"), "classified")
        self.assertEqual(oe.condition_class(" ,I", "C"), "classified")
        self.assertEqual(oe.condition_class("@,4", "A"), "other_volume_only")  # regular sale does not rescue a 4

    def test_code_on_unlisted_tape_uses_rule_of_its_other_listings(self):
        # D-Q45(b): a code seen on a tape the table does not list it for takes the rule of its other listings when
        # they all agree.
        # W: "| `W` | Average Price Trade | CO | MD | R | R | G |"  -> volume only, also on tape A and B
        self.assertEqual(oe.condition_class("W", "A"), "other_volume_only")
        self.assertEqual(oe.condition_class("W", "B"), "other_volume_only")
        # G: "| `G` | Bunched Sold Trade | C | M | R | R | G |" -> volume only on tape A
        self.assertEqual(oe.condition_class("G", "A"), "other_volume_only")
        # A: "| `A` | Acquisition | C | MD | G | G | G |", D: "| `D` | Distribution | C | MD | G | G | G |",
        # Y: "| `Y` | Yellow Flag Regular Trade | C | MD | G | G | G |" -> price-updating, classified on tape A
        for code in ("A", "D", "Y"):
            with self.subTest(code=code):
                self.assertEqual(oe.condition_class(code, "A"), "classified")
        # E: "| `E` | Automatic Execution | AB | MD | G | G | G |" -> classified on tape C
        self.assertEqual(oe.condition_class("E", "C"), "classified")
        # multi-code: W (volume only) + regular on tape A
        self.assertEqual(oe.condition_class(" ,W", "A"), "other_volume_only")
        self.assertEqual(oe.condition_class("A,F", "B"), "classified")

    def test_code_on_unlisted_tape_with_disagreeing_listings_is_unknown(self):
        # D-Q45(b): other listings disagree -> unknown_code. B has two listings with different minute-bar rules:
        # "| `B` | Average Price Trade | AB | MD | R | R | G |" (volume only) vs
        # "| `B` | Bunched Trade | C | MD | G | G | G |" (price-updating). On tape O (OTC, listed for neither) it is unknown.
        self.assertEqual(oe.condition_class("B", "O"), "unknown_code")
        self.assertEqual(oe.condition_class(" ,B", "O"), "unknown_code")
        # while on the tapes the table does list, B stays tape-specific (D-Q45(b) last sentence)
        self.assertEqual(oe.condition_class("B", "A"), "other_volume_only")
        self.assertEqual(oe.condition_class("B", "C"), "classified")

    def test_mixed_class_precedence_chain(self):
        # D-Q46: no_update > unknown_code > auction > other_volume_only > classified
        # (codes: M no_update, S unknown, O auction, 4 volume-only, F classified; tape A)
        self.assertEqual(oe.condition_class("M,S,O,4,F", "A"), "no_update")
        self.assertEqual(oe.condition_class("S,O,4,F", "A"), "unknown_code")
        self.assertEqual(oe.condition_class("O,4,F", "A"), "auction")
        self.assertEqual(oe.condition_class("4,F", "A"), "other_volume_only")
        self.assertEqual(oe.condition_class("F", "A"), "classified")

    def test_auction_plus_volume_only_is_auction(self):
        # D-Q46: auction ranks above other_volume_only (FAQ O/5/6: G G G; 4/Z/V: R R G)
        self.assertEqual(oe.condition_class("O,4", "A"), "auction")
        self.assertEqual(oe.condition_class("6,Z", "A"), "auction")
        self.assertEqual(oe.condition_class("4,5", "C"), "auction")
        self.assertEqual(oe.condition_class(" ,V,6,I", "B"), "auction")

    def test_unknown_plus_auction_or_volume_only_is_unknown(self):
        # D-Q46: unknown_code ranks above auction and other_volume_only (never hidden from the QA count)
        self.assertEqual(oe.condition_class("S,O", "A"), "unknown_code")
        self.assertEqual(oe.condition_class("6,S", "A"), "unknown_code")
        self.assertEqual(oe.condition_class("S,4", "A"), "unknown_code")
        self.assertEqual(oe.condition_class(" ,Z,J", "C"), "unknown_code")

    def test_no_update_still_beats_unknown(self):
        # D-Q46: no_update is the top of the order
        self.assertEqual(oe.condition_class("S,Q", "A"), "no_update")
        self.assertEqual(oe.condition_class("9,J,O", "C"), "no_update")


# ======================================================================================== 2. tick_rule_sides
class TickRule(Base):
    def test_first_trade_is_zero_and_up_down(self):
        # D-Q3: first element 0; > previous -> +1; < previous -> -1
        out = oe.tick_rule_sides([10.00, 10.01, 10.00, 9.99, 10.05])
        self.assertEqual(list(out), [0, 1, -1, -1, 1])

    def test_zero_tick_carries_last_non_zero_side(self):
        # D-Q3: prices 10, 11 (+1), 11 (zero -> +1), 11 (+1), 10 (-1), 10 (-1), 10 (-1), 12 (+1)
        out = oe.tick_rule_sides([10.0, 11.0, 11.0, 11.0, 10.0, 10.0, 10.0, 12.0])
        self.assertEqual(list(out), [0, 1, 1, 1, -1, -1, -1, 1])

    def test_leading_zero_ticks_stay_zero(self):
        # D-Q3: 0 until a non-zero direction exists
        out = oe.tick_rule_sides([5.0, 5.0, 5.0, 6.0, 6.0])
        self.assertEqual(list(out), [0, 0, 0, 1, 1])

    def test_single_and_dtype(self):
        # contract: int8 array
        self.assertEqual(list(oe.tick_rule_sides([7.5])), [0])
        out = oe.tick_rule_sides([1.0, 2.0, 1.0])
        self.assertEqual(np.asarray(out).dtype, np.int8)
        self.assertEqual(len(oe.tick_rule_sides([])), 0)

    def test_accepts_pandas_series(self):
        # contract: "prices"; the engine passes a column
        out = oe.tick_rule_sides(pd.Series([3.0, 3.5, 3.5, 3.0]))
        self.assertEqual(list(out), [0, 1, 1, -1])


# ======================================================================================== 3. prepare_trades
class PrepareTrades(Base):
    def prep(self, rows, day=NORMAL_DAY, drop_cols=()):
        df = trades_df(day, rows)
        if drop_cols:
            df = df.drop(columns=list(drop_cols))
        out = oe.prepare_trades(df, day)
        return out.reset_index(drop=True)

    def test_output_columns(self):
        # contract: adds cls, minute, side
        out = self.prep([tr("09:30:05", 10.0)])
        for col in ("t_ns", "p", "s", "cls", "minute", "side"):
            self.assertIn(col, out.columns)
        self.assertEqual(out["cls"].tolist(), ["classified"])
        self.assertEqual(np.asarray(out["side"]).dtype, np.int8)

    def test_canceled_and_incorrect_rows_are_dropped_and_do_not_move_reference(self):
        # D-Q48: u = "canceled" or "incorrect" -> dropped; empty or missing u = valid.
        # The dropped prices (12.00, 9.00) must not act as tick reference: 10.00 (0) -> 10.10 (+1) -> 10.20 (+1)
        rows = [tr("09:31:00", 10.00, 100, i=1),
                tr("09:31:01", 12.00, 101, u="canceled", i=2),
                tr("09:31:03", 9.00, 103, u="incorrect", i=4),
                tr("09:31:04", 10.10, 104, u=None, i=5),
                tr("09:31:05", 10.20, 105, u="", i=6)]
        out = self.prep(rows)
        self.assertEqual(out["s"].tolist(), [100, 104, 105])
        self.assertEqual(out["side"].tolist(), [0, 1, 1])

    def test_corrected_row_is_kept_with_side_zero_and_does_not_move_reference(self):
        # D-Q51 (amends D-Q48): a corrected row counts in volume (kept, class from its codes) but is not
        # tick-classified (side 0) and does not move the reference price.
        # 10.00 (first, 0); corrected classified 10.30 (side 0, reference stays 10.00); regular 10.20 -> +1 (vs 10.00).
        # (if the corrected row had moved the reference to 10.30, 10.20 would be -1)
        rows = [tr("09:31:00", 10.00, 100, i=1),
                tr("09:31:01", 10.30, 102, u="corrected", i=2),
                tr("09:31:02", 10.20, 103, i=3)]
        out = self.prep(rows)
        self.assertEqual(out["s"].tolist(), [100, 102, 103])
        self.assertEqual(out["cls"].tolist(), ["classified"] * 3)
        self.assertEqual(out["side"].tolist(), [0, 0, 1])

    def test_corrected_row_is_not_the_first_trade_of_the_day(self):
        # D-Q51: a corrected row sets no reference price, so the first REGULAR classified trade is the first trade (0)
        # corrected 10.00 (0); regular 10.10 (no reference yet -> 0); regular 10.20 (+1)
        rows = [tr("09:31:00", 10.00, 50, u="corrected", i=1),
                tr("09:31:01", 10.10, 100, i=2),
                tr("09:31:02", 10.20, 100, i=3)]
        out = self.prep(rows)
        self.assertEqual(out["s"].tolist(), [50, 100, 100])
        self.assertEqual(out["side"].tolist(), [0, 0, 1])

    def test_corrected_row_with_volume_only_code_counts_with_side_zero(self):
        # D-Q48 + D-Q39: a corrected row coded " ,4" is other_volume_only: kept (volume), side 0, no reference update.
        # 10.00 (first, 0); corrected " ,4" at 9.00 (side 0, reference stays 10.00); regular 9.98 vs 10.00 -> -1.
        rows = [tr("09:31:00", 10.00, 100, i=1),
                tr("09:31:01", 9.00, 50, c=" ,4", u="corrected", i=2),
                tr("09:31:02", 9.98, 103, i=3)]
        out = self.prep(rows)
        self.assertEqual(out["s"].tolist(), [100, 50, 103])
        self.assertEqual(out["cls"].tolist(), ["classified", "other_volume_only", "classified"])
        # (if the 9.00 row had moved the reference, 9.98 would be +1)
        self.assertEqual(out["side"].tolist(), [0, 0, -1])

    def test_corrected_row_with_no_update_code_is_dropped_by_its_code(self):
        # D-Q48: a corrected row "is then treated like any other row by its condition codes" -> " ,Q" is no_update
        rows = [tr("09:31:00", 10.00, 100, i=1), tr("09:31:01", 11.00, 50, c=" ,Q", u="corrected", i=2)]
        out = self.prep(rows)
        self.assertEqual(out["s"].tolist(), [100])

    def test_corrected_row_is_ordered_at_its_original_time(self):
        # D-Q48 (original time) + D-Q51 (delta 0). The corrected row arrives last in the input but is earlier in
        # time: sorted order 10.00 (09:31:00, 0), corrected 10.50 (09:31:02, side 0, no reference), 10.20 (09:31:05):
        # vs reference 10.00 -> +1.
        rows = [tr("09:31:00", 10.00, 1, i=1),
                tr("09:31:05", 10.20, 3, i=3),
                tr("09:31:02", 10.50, 2, u="corrected", i=9)]
        out = self.prep(rows)
        self.assertEqual(out["s"].tolist(), [1, 2, 3])
        self.assertEqual(out["side"].tolist(), [0, 0, 1])

    def test_unexpected_u_value_raises_value_error(self):
        # D-Q48 lists only "corrected", "canceled", "incorrect" (and empty/missing). Foreman ruling (P2.1c): any other
        # non-empty u value fails loudly instead of being guessed.
        for bad in ("cancelled", "bogus", "C"):
            with self.subTest(u=bad):
                with self.assertRaises(ValueError):
                    self.prep([tr("09:31:00", 10.0, 1, i=1), tr("09:31:01", 10.1, 2, u=bad, i=2)])

    def test_unexpected_u_value_raises_even_outside_the_session_window(self):
        # Foreman ruling (P2.1c, extended P2.1d), D-Q48 lists only corrected / canceled / incorrect: an unexpected
        # non-empty u raises ValueError even when its row would be dropped anyway by the session window.
        for hms in ("08:00:00", "16:00:00"):
            with self.subTest(hms=hms):
                with self.assertRaises(ValueError):
                    self.prep([tr("09:31:00", 10.0, 1, i=1), tr(hms, 10.1, 2, u="bogus", i=2)])

    def test_prepare_trades_rejects_non_trading_days(self):
        # Foreman ruling (P2.1d, fail loudly): session_date must be a trading day. 2024-03-09 is a Saturday,
        # 2024-03-10 a Sunday, 2024-12-25 an NYSE holiday (docs/reference/nyse_calendar.csv: "2024-12-25,holiday").
        for day in (date(2024, 3, 9), date(2024, 3, 10), date(2024, 12, 25)):
            with self.subTest(day=str(day)):
                raw = trades_df(day, [tr("09:31:00", 10.0, 1), tr("09:31:01", 10.1, 2)])
                with self.assertRaises(ValueError):
                    oe.prepare_trades(raw, day)

    def test_missing_u_column_means_all_valid(self):
        # plan: "`u` (empty string or missing = valid)"
        out = self.prep([tr("09:31:00", 10.0), tr("09:31:01", 10.5)], drop_cols=["u"])
        self.assertEqual(out["side"].tolist(), [0, 1])

    def test_missing_i_column_is_allowed(self):
        # plan: "`i` (trade id, optional)"
        out = self.prep([tr("09:31:00", 10.0), tr("09:31:01", 10.5)], drop_cols=["i"])
        self.assertEqual(out["p"].tolist(), [10.0, 10.5])

    def test_no_update_rows_are_dropped(self):
        # D-Q39: any no-update code (M, Q, 9) -> out of volume and delta, i.e. not in the prepared frame
        rows = [tr("09:31:00", 10.0, 10, c=" "),
                tr("09:31:01", 11.0, 11, c=" ,Q"),
                tr("09:31:02", 12.0, 12, c="M"),
                tr("09:31:03", 13.0, 13, c=" ,I,9"),
                tr("09:31:04", 10.5, 14, c=" ,F")]
        out = self.prep(rows)
        self.assertEqual(out["s"].tolist(), [10, 14])
        self.assertEqual(out["cls"].tolist(), ["classified", "classified"])
        self.assertEqual(out["side"].tolist(), [0, 1])        # 10.5 > 10.0; dropped prices never entered the rule

    def test_cls_labels_follow_condition_class_and_tape(self):
        # D-Q39 classes attached per row, tape taken from column z
        rows = [tr("09:31:00", 10.0, 1, c=" ", z="A"),
                tr("09:31:01", 10.0, 2, c=" ,I", z="A"),
                tr("09:31:02", 10.0, 3, c=" ,4,I", z="A"),
                tr("09:31:03", 10.0, 4, c=" ,O", z="A"),
                tr("09:31:04", 10.0, 5, c=" ,S", z="A"),
                tr("09:31:05", 10.0, 6, c="B", z="A"),       # tape A: Average Price Trade, volume only
                tr("09:31:06", 10.0, 7, c="B", z="C")]       # tape C: Bunched Trade, classified
        out = self.prep(rows)
        self.assertEqual(out["cls"].tolist(), ["classified", "classified", "other_volume_only", "auction",
                                               "unknown_code", "other_volume_only", "classified"])

    def test_session_window_normal_day(self):
        # D-Q40: kept window is [09:30:00, 16:00:00) ET
        rows = [tr("04:00:00", 9.0, 1),
                tr("09:29:59", 9.5, 2, nanos=999999999),     # one nanosecond before the open: dropped
                tr("09:30:00", 10.0, 3),                      # exactly 09:30:00.000000000: kept
                tr("12:00:00", 10.5, 4),
                tr("15:59:59", 10.6, 5, nanos=999999999),     # last nanosecond of the session: kept
                tr("16:00:00", 10.7, 6, c=" ,6"),             # closing auction at 16:00:00.000000000: dropped
                tr("16:00:00", 10.8, 7, nanos=1),
                tr("17:30:00", 10.9, 8)]
        out = self.prep(rows)
        self.assertEqual(out["s"].tolist(), [3, 4, 5])

    def test_trade_exactly_at_open_is_in_first_minute(self):
        # D-Q40: first minute is 09:30
        out = self.prep([tr("09:30:00", 10.0, 3)])
        self.assertEqual(out["minute"].iloc[0], et(NORMAL_DAY, "09:30:00"))

    def test_session_window_early_close_day(self):
        # D-Q40: early-close day (2024-11-29 in nyse_calendar.csv) ends at 13:00 ET, exclusive
        rows = [tr("09:30:00", 10.0, 1),
                tr("12:59:59", 10.1, 2),                      # kept
                tr("12:59:59", 10.2, 3, nanos=999999999),     # kept
                tr("13:00:00", 10.3, 4),                      # dropped
                tr("13:00:00", 10.4, 5, c=" ,6"),             # early-close closing auction: dropped
                tr("14:30:00", 10.5, 6),                      # dropped
                tr("15:59:00", 10.6, 7)]                      # dropped
        out = self.prep(rows, day=EARLY_DAY)
        self.assertEqual(out["s"].tolist(), [1, 2, 3])

    def test_normal_day_keeps_the_trade_at_13_00(self):
        # D-Q40: the 13:00 cut-off applies to early-close days only
        out = self.prep([tr("13:00:00", 10.0, 9), tr("13:30:00", 10.1, 8)])
        self.assertEqual(out["s"].tolist(), [9, 8])

    def test_dst_est_day_utc_to_et(self):
        # D-Q40 ("SIP timestamp t (UTC ns) -> America/New_York"). 2024-03-08 is EST (UTC-5): 09:30 ET = 14:30Z.
        utc = lambda s: pd.Timestamp(s).value
        raw = pd.DataFrame({
            "t_ns": [utc("2024-03-08T13:30:00Z"),     # 08:30 EST: pre-market -> dropped (a fixed UTC-4 offset would keep it)
                     utc("2024-03-08T14:30:00Z"),     # 09:30:00 EST -> kept, minute 09:30
                     utc("2024-03-08T14:31:30Z"),     # 09:31:30 EST -> minute 09:31
                     utc("2024-03-08T20:59:59Z"),     # 15:59:59 EST -> kept
                     utc("2024-03-08T21:00:00Z")],    # 16:00:00 EST -> dropped
            "p": [9.0, 10.0, 10.5, 10.6, 10.7], "s": [1, 2, 3, 4, 5], "x": "P", "i": [1, 2, 3, 4, 5],
            "c": " ", "z": "A", "u": ""})
        out = oe.prepare_trades(raw, EST_DAY).reset_index(drop=True)
        self.assertEqual(out["s"].tolist(), [2, 3, 4])
        self.assertEqual(out["minute"].iloc[0], pd.Timestamp("2024-03-08T14:30:00Z"))
        self.assertEqual(out["minute"].iloc[1], pd.Timestamp("2024-03-08T14:31:00Z"))
        self.assertEqual((out["minute"].iloc[0].hour, out["minute"].iloc[0].minute), (9, 30))

    def test_dst_edt_day_utc_to_et(self):
        # D-Q40. 2024-03-11 is EDT (UTC-4): 09:30 ET = 13:30Z, 16:00 ET = 20:00Z.
        utc = lambda s: pd.Timestamp(s).value
        raw = pd.DataFrame({
            "t_ns": [utc("2024-03-11T13:29:59Z"),     # 09:29:59 EDT -> dropped (a fixed UTC-5 offset would keep it)
                     utc("2024-03-11T13:30:00Z"),     # 09:30:00 EDT -> kept
                     utc("2024-03-11T14:00:20Z"),     # 10:00:20 EDT -> minute 10:00
                     utc("2024-03-11T19:59:59Z"),     # 15:59:59 EDT -> kept
                     utc("2024-03-11T20:00:00Z")],    # 16:00:00 EDT -> dropped
            "p": [9.0, 10.0, 10.5, 10.6, 10.7], "s": [1, 2, 3, 4, 5], "x": "P", "i": [1, 2, 3, 4, 5],
            "c": " ", "z": "A", "u": ""})
        out = oe.prepare_trades(raw, NORMAL_DAY).reset_index(drop=True)
        self.assertEqual(out["s"].tolist(), [2, 3, 4])
        self.assertEqual(out["minute"].iloc[0], pd.Timestamp("2024-03-11T13:30:00Z"))
        self.assertEqual(out["minute"].iloc[1], pd.Timestamp("2024-03-11T14:00:00Z"))
        self.assertEqual(str(out["minute"].dt.tz), ET)

    def test_minute_is_floored_and_tz_aware_et(self):
        # D-Q40: minute = floor to the minute, tz-aware America/New_York
        rows = [tr("09:30:00", 10.0, 1),
                tr("09:30:59", 10.0, 2, nanos=999999999),
                tr("09:31:00", 10.0, 3),
                tr("09:44:30", 10.0, 4)]
        out = self.prep(rows)
        self.assertEqual(str(out["minute"].dt.tz), ET)
        self.assertEqual(list(out["minute"]), [et(NORMAL_DAY, "09:30:00"), et(NORMAL_DAY, "09:30:00"),
                                               et(NORMAL_DAY, "09:31:00"), et(NORMAL_DAY, "09:44:00")])

    def test_stable_sort_by_time_then_trade_id(self):
        # plan: stable sort by (t_ns, i). Input shuffled; ties on t_ns are ordered by i.
        rows = [tr("09:31:02", 10.3, 3, i=30),
                tr("09:31:01", 10.2, 2, i=21),      # same t_ns as the next row, larger id
                tr("09:31:01", 10.1, 1, i=20),
                tr("09:31:00", 10.0, 0, i=50)]
        out = self.prep(rows)
        self.assertEqual(out["s"].tolist(), [0, 1, 2, 3])
        # tick sides follow the SORTED order: 10.0 (first) -> 10.1 (+1) -> 10.2 (+1) -> 10.3 (+1)
        self.assertEqual(out["side"].tolist(), [0, 1, 1, 1])

    def test_sort_is_stable_without_trade_id(self):
        # plan: stable sort -> equal t_ns keep input order when there is no `i`
        rows = [tr("09:31:01", 10.0, 1), tr("09:31:01", 10.4, 2), tr("09:31:01", 10.2, 3)]
        out = self.prep(rows, drop_cols=["i"])
        self.assertEqual(out["s"].tolist(), [1, 2, 3])
        self.assertEqual(out["side"].tolist(), [0, 1, -1])

    def test_side_is_zero_for_first_classified_trade_and_ignores_premarket(self):
        # D-Q40: "first trade of the day = first classified-class trade at or after 09:30:00"; the 08:00 print is out
        rows = [tr("08:00:00", 5.0, 1),
                tr("09:30:00", 20.0, 2, c=" ,O"),          # opening auction print: not classified, side 0
                tr("09:30:01", 10.0, 3),                    # first classified trade of the day -> 0
                tr("09:30:02", 10.5, 4)]                    # +1
        out = self.prep(rows)
        self.assertEqual(out["cls"].tolist(), ["auction", "classified", "classified"])
        self.assertEqual(out["side"].tolist(), [0, 0, 1])

    def test_non_classified_rows_do_not_move_reference_price(self):
        # D-Q33/D-Q39: other_volume_only / auction / unknown rows get side 0 and do not move the reference price.
        # Classified 10.00 (first, 0) ... [oov 10.50] [auction 9.00] [unknown 12.00] ... classified 10.20.
        # Reference must still be 10.00 -> 10.20 is +1. (If any odd row had moved it, the result would be -1.)
        rows = [tr("09:31:00", 10.00, 1),
                tr("09:31:01", 10.50, 2, c=" ,4"),
                tr("09:31:02", 9.00, 3, c=" ,6"),
                tr("09:31:03", 12.00, 4, c=" ,S"),
                tr("09:31:04", 10.20, 5)]
        out = self.prep(rows)
        self.assertEqual(out["cls"].tolist(), ["classified", "other_volume_only", "auction", "unknown_code",
                                               "classified"])
        self.assertEqual(out["side"].tolist(), [0, 0, 0, 0, 1])

    def test_zero_tick_across_a_non_classified_row_carries_direction(self):
        # D-Q3 + D-Q33: 10.0 (0), 10.5 (+1), [oov 9.0 -> 0], 10.5 is a zero tick vs reference 10.5 -> carries +1
        rows = [tr("09:31:00", 10.0, 1), tr("09:31:01", 10.5, 2), tr("09:31:02", 9.0, 3, c="C"),
                tr("09:31:03", 10.5, 4)]
        out = self.prep(rows)
        self.assertEqual(out["side"].tolist(), [0, 1, 0, 1])

    def test_odd_lot_moves_reference_price_and_is_classified(self):
        # D-Q33: odd lots (I) are classified and set the reference price.
        # 10.00 (0); odd lot 9.90 -> -1, reference becomes 9.90; regular 9.95 -> +1 (vs 9.90).
        # (if the odd lot had NOT moved the reference, 9.95 vs 10.00 would be -1)
        rows = [tr("09:31:00", 10.00, 1), tr("09:31:01", 9.90, 2, c=" ,I"), tr("09:31:02", 9.95, 3)]
        out = self.prep(rows)
        self.assertEqual(out["cls"].tolist(), ["classified"] * 3)
        self.assertEqual(out["side"].tolist(), [0, -1, 1])

    def test_multi_code_4_I_does_not_move_reference(self):
        # D-Q39: " ,4,I" is other_volume_only (strictest rule) even though it contains I
        rows = [tr("09:31:00", 10.00, 1), tr("09:31:01", 9.90, 2, c=" ,4,I"), tr("09:31:02", 10.05, 3)]
        out = self.prep(rows)
        self.assertEqual(out["cls"].tolist(), ["classified", "other_volume_only", "classified"])
        self.assertEqual(out["side"].tolist(), [0, 0, 1])

    def test_leading_zero_ticks_after_prepare(self):
        # D-Q3: leading zero ticks stay 0 until a direction exists
        out = self.prep([tr("09:31:00", 5.0, 1), tr("09:31:01", 5.0, 2), tr("09:31:02", 6.0, 3)])
        self.assertEqual(out["side"].tolist(), [0, 0, 1])

    def test_all_rows_dropped_gives_empty_frame_with_columns(self):
        # edge: nothing left after filtering
        out = self.prep([tr("08:00:00", 5.0, 1), tr("09:31:00", 6.0, 2, c="M")])
        self.assertEqual(len(out), 0)
        for col in ("cls", "minute", "side"):
            self.assertIn(col, out.columns)


# ======================================================================================== 4. lee_ready_sides
class LeeReady(Base):
    # Fixture: two classified trades. Row 0 at 09:30:10 with price p0 (its tick side is 0, first trade).
    # A quote arrives 1 s later; row 1 trades at 09:30:12 with price p1; tick side of row 1 is +1 if p1 > p0,
    # -1 if p1 < p0 (0 on equal prices). p0 is chosen so that the tick side is the OPPOSITE of the quote-rule
    # side, which makes a wrong fallback visible.
    def run_case(self, p0, p1, bid, ask, quote_extra=None, cls1="classified", quote_ns_offset=1_000_000_000):
        tick1 = 0 if p1 == p0 else (1 if p1 > p0 else -1)
        prepared = prep_df(NORMAL_DAY, [("09:30:10", p0, 100, "classified", 0),
                                        ("09:30:12", p1, 100, cls1, tick1 if cls1 == "classified" else 0)])
        q = [{"t_ns": ns(NORMAL_DAY, "09:30:10") + quote_ns_offset, "bid_p": bid, "ask_p": ask}]
        if quote_extra:
            q = quote_extra + q
        quotes = pd.DataFrame(q, columns=["t_ns", "bid_p", "ask_p"])
        out = oe.lee_ready_sides(prepared, quotes)
        self.assertEqual(len(out), 2)
        self.assertEqual(np.asarray(out).dtype, np.int8)
        return list(out), tick1

    def test_above_midpoint_is_buy(self):
        # D-Q32: bid 10.0, ask 10.5, mid 10.25; 10.375 > mid -> +1 although the tick (11.0 -> 10.375) is -1
        out, tick = self.run_case(11.0, 10.375, 10.0, 10.5)
        self.assertEqual(tick, -1)
        self.assertEqual(out, [0, 1])      # row 0 has no earlier quote -> its tick side 0

    def test_below_midpoint_is_sell(self):
        # D-Q32: 10.125 < mid 10.25 -> -1 although the tick (9.0 -> 10.125) is +1
        out, tick = self.run_case(9.0, 10.125, 10.0, 10.5)
        self.assertEqual(tick, 1)
        self.assertEqual(out[1], -1)

    def test_at_midpoint_falls_back_to_tick_side(self):
        # D-Q32: price = mid 10.25 -> that row's tick side
        out, tick = self.run_case(11.0, 10.25, 10.0, 10.5)
        self.assertEqual((tick, out[1]), (-1, -1))
        out, tick = self.run_case(9.0, 10.25, 10.0, 10.5)
        self.assertEqual((tick, out[1]), (1, 1))
        out, tick = self.run_case(10.25, 10.25, 10.0, 10.5)         # zero tick right after the first trade: side 0
        self.assertEqual((tick, out[1]), (0, 0))

    def test_locked_quote_falls_back_to_tick_side(self):
        # D-Q32: bid = ask = 10.0 (locked). 10.125 > mid would be a buy, but locked -> tick side -1 (11.0 -> 10.125)
        out, tick = self.run_case(11.0, 10.125, 10.0, 10.0)
        self.assertEqual((tick, out[1]), (-1, -1))

    def test_crossed_quote_falls_back_to_tick_side(self):
        # D-Q32: bid 10.5 > ask 10.0 (crossed), mid 10.25: 10.375 > mid would be a buy -> tick side -1 instead
        out, tick = self.run_case(11.0, 10.375, 10.5, 10.0)
        self.assertEqual((tick, out[1]), (-1, -1))

    def test_zero_bid_falls_back_to_tick_side(self):
        # D-Q32: bid 0 -> quote unusable. (mid would be 5.25 and 10.375 a buy) -> tick side -1
        out, tick = self.run_case(11.0, 10.375, 0.0, 10.5)
        self.assertEqual((tick, out[1]), (-1, -1))

    def test_zero_ask_falls_back_to_tick_side(self):
        # D-Q32: ask 0 -> quote unusable (also crossed). Mid would be 5.0 and 10.125 a buy; tick side is -1 (11.0 -> 10.125)
        out, tick = self.run_case(11.0, 10.125, 10.0, 0.0)
        self.assertEqual((tick, out[1]), (-1, -1))

    def test_no_earlier_quote_falls_back_to_tick_side(self):
        # D-Q32: missing quote -> tick rule. Only quote is AFTER both trades.
        prepared = prep_df(NORMAL_DAY, [("09:30:10", 11.0, 100, "classified", 0),
                                        ("09:30:12", 10.375, 100, "classified", -1)])
        quotes = pd.DataFrame([{"t_ns": ns(NORMAL_DAY, "09:30:20"), "bid_p": 10.0, "ask_p": 10.5}])
        self.assertEqual(list(oe.lee_ready_sides(prepared, quotes)), [0, -1])
        # and with an empty quote frame
        empty = pd.DataFrame({"t_ns": pd.Series([], dtype="int64"), "bid_p": pd.Series([], dtype="float64"),
                              "ask_p": pd.Series([], dtype="float64")})
        self.assertEqual(list(oe.lee_ready_sides(prepared, empty)), [0, -1])

    def test_quote_with_same_timestamp_is_not_used(self):
        # D-Q32/D-Q43: "latest quote strictly before the trade". Row 1 at 09:30:12.
        # Earlier quote (bid 10.0 ask 10.5, mid 10.25) says 10.375 is a buy (+1);
        # a quote with the SAME t_ns (bid 11.0 ask 11.5, mid 11.25) would say sell (-1) and must be ignored.
        t1 = ns(NORMAL_DAY, "09:30:12")
        prepared = prep_df(NORMAL_DAY, [("09:30:10", 11.0, 100, "classified", 0),
                                        ("09:30:12", 10.375, 100, "classified", -1)])
        quotes = pd.DataFrame([{"t_ns": t1 - 1000, "bid_p": 10.0, "ask_p": 10.5},
                               {"t_ns": t1, "bid_p": 11.0, "ask_p": 11.5}])
        self.assertEqual(list(oe.lee_ready_sides(prepared, quotes))[1], 1)

    def test_quote_one_nanosecond_before_is_used(self):
        # D-Q43: strictly before means t_ns - 1 qualifies
        t1 = ns(NORMAL_DAY, "09:30:12")
        prepared = prep_df(NORMAL_DAY, [("09:30:10", 11.0, 100, "classified", 0),
                                        ("09:30:12", 10.375, 100, "classified", -1)])
        quotes = pd.DataFrame([{"t_ns": t1 - 1, "bid_p": 10.0, "ask_p": 10.5}])
        self.assertEqual(list(oe.lee_ready_sides(prepared, quotes))[1], 1)

    def test_same_timestamp_quote_only_means_no_quote(self):
        # D-Q43: the only quote has the same t_ns -> no earlier quote -> tick side (-1)
        t1 = ns(NORMAL_DAY, "09:30:12")
        prepared = prep_df(NORMAL_DAY, [("09:30:10", 11.0, 100, "classified", 0),
                                        ("09:30:12", 10.375, 100, "classified", -1)])
        quotes = pd.DataFrame([{"t_ns": t1, "bid_p": 10.0, "ask_p": 10.5}])
        self.assertEqual(list(oe.lee_ready_sides(prepared, quotes))[1], -1)

    def test_latest_earlier_quote_is_used(self):
        # D-Q43: "every quote as returned; the latest strictly before". Quotes: 10.0/10.5 then (later) 12.0/12.5
        # (mid 12.25). 10.375 < 12.25 -> -1; the older quote would have given +1. Tick side is +1 (9.0 -> 10.375).
        t0 = ns(NORMAL_DAY, "09:30:10")
        extra = [{"t_ns": t0 + 500_000_000, "bid_p": 10.0, "ask_p": 10.5}]
        out, tick = self.run_case(9.0, 10.375, 12.0, 12.5, quote_extra=extra)
        self.assertEqual((tick, out[1]), (1, -1))

    def test_quotes_out_of_time_order_give_the_same_result(self):
        # D-Q43: "latest quote strictly before the trade" is about time, not input order.
        # Same facts as test_latest_earlier_quote_is_used, quotes handed over newest first (and a quote AFTER both
        # trades first of all): at row 1 (09:30:12, price 10.375) the latest earlier quote is 12.0/12.5 (mid 12.25)
        # -> -1 ; row 0 has no earlier quote -> tick side 0.
        t0 = ns(NORMAL_DAY, "09:30:10")
        prepared = prep_df(NORMAL_DAY, [("09:30:10", 9.0, 100, "classified", 0),
                                        ("09:30:12", 10.375, 100, "classified", 1)])
        q_after = {"t_ns": ns(NORMAL_DAY, "09:30:20"), "bid_p": 20.0, "ask_p": 20.5}
        q_late = {"t_ns": t0 + 1_000_000_000, "bid_p": 12.0, "ask_p": 12.5}
        q_early = {"t_ns": t0 + 500_000_000, "bid_p": 10.0, "ask_p": 10.5}
        shuffled = pd.DataFrame([q_after, q_late, q_early], columns=["t_ns", "bid_p", "ask_p"])
        in_order = pd.DataFrame([q_early, q_late, q_after], columns=["t_ns", "bid_p", "ask_p"])
        self.assertEqual(list(oe.lee_ready_sides(prepared, shuffled)), [0, -1])
        self.assertEqual(list(oe.lee_ready_sides(prepared, in_order)), [0, -1])

    def test_shuffled_quotes_equal_sorted_quotes_on_a_synthetic_day(self):
        # D-Q43: input order of quotes is irrelevant (relation test; no hand values)
        trades, _ = synthetic_day()
        prepared = oe.prepare_trades(trades, NORMAL_DAY).reset_index(drop=True)
        qrnd = random.Random(11)
        mid, qs = 20.0, []
        for k in range(900):
            mid = round(mid + qrnd.choice([-0.01, 0.0, 0.01]), 2)
            qs.append({"t_ns": ns(NORMAL_DAY, "09:29:00") + k * 5_000_000_000, "bid_p": round(mid - 0.01, 2),
                       "ask_p": round(mid + 0.02, 2)})
        sorted_q = pd.DataFrame(qs)
        shuffled_q = sorted_q.sample(frac=1.0, random_state=3).reset_index(drop=True)
        self.assertFalse(shuffled_q["t_ns"].is_monotonic_increasing)
        a = np.asarray(oe.lee_ready_sides(prepared, sorted_q))
        b = np.asarray(oe.lee_ready_sides(prepared, shuffled_q))
        np.testing.assert_array_equal(a, b)
        self.assertTrue((a != 0).any())

    def test_corrected_classified_row_gets_side_zero_in_lee_ready_too(self):
        # D-Q51 applies to both tick and Lee-Ready sides. Prepared frame built by prepare_trades from raw rows:
        #  09:30:10 regular 11.00 (no earlier quote -> tick side 0)
        #  09:30:12 corrected classified 10.375 ; quote 10.0/10.5 (mid 10.25) at 09:30:11 would make it a buy (+1),
        #           but corrected rows get side 0 -> 0
        #  09:30:14 regular 10.125 < mid 10.25 -> -1
        raw = trades_df(NORMAL_DAY, [tr("09:30:10", 11.0, 100, i=1),
                                     tr("09:30:12", 10.375, 60, u="corrected", i=2),
                                     tr("09:30:14", 10.125, 100, i=3)])
        prepared = oe.prepare_trades(raw, NORMAL_DAY).reset_index(drop=True)
        quotes = pd.DataFrame([{"t_ns": ns(NORMAL_DAY, "09:30:11"), "bid_p": 10.0, "ask_p": 10.5}])
        out = oe.lee_ready_sides(prepared, quotes)
        self.assertEqual(np.asarray(out).dtype, np.int8)
        self.assertEqual(list(out), [0, 0, -1])

    def test_non_classified_rows_are_zero(self):
        # contract: "other rows 0" (auction / other_volume_only / unknown_code), even with a usable quote
        prepared = prep_df(NORMAL_DAY, [("09:30:10", 11.0, 100, "classified", 0),
                                        ("09:30:12", 10.375, 100, "auction", 0),
                                        ("09:30:13", 10.375, 100, "other_volume_only", 0),
                                        ("09:30:14", 10.375, 100, "unknown_code", 0),
                                        ("09:30:15", 10.375, 100, "classified", -1)])
        quotes = pd.DataFrame([{"t_ns": ns(NORMAL_DAY, "09:30:11"), "bid_p": 10.0, "ask_p": 10.5}])
        out = oe.lee_ready_sides(prepared, quotes)
        self.assertEqual(list(out), [0, 0, 0, 0, 1])

    def test_aligned_with_prepared_and_int8(self):
        # contract: int8 array aligned to prepared
        prepared = prep_df(NORMAL_DAY, [("09:30:10", 10.0, 1, "classified", 0),
                                        ("09:30:12", 10.4, 1, "classified", 1),
                                        ("09:30:14", 10.1, 1, "classified", -1)])
        quotes = pd.DataFrame([{"t_ns": ns(NORMAL_DAY, "09:30:11"), "bid_p": 10.0, "ask_p": 10.5},
                               {"t_ns": ns(NORMAL_DAY, "09:30:13"), "bid_p": 10.0, "ask_p": 10.5}])
        out = oe.lee_ready_sides(prepared, quotes)
        self.assertEqual(len(out), 3)
        self.assertEqual(np.asarray(out).dtype, np.int8)
        # row0: no earlier quote -> tick 0; row1: 10.4 > 10.25 -> +1; row2: 10.1 < 10.25 -> -1
        self.assertEqual(list(out), [0, 1, -1])


# ======================================================================================== 5. normalize_bars
class NormalizeBars(Base):
    COLS = ["t_ns", "o", "h", "l", "c", "v", "vw"]

    def test_both_formats_give_identical_output(self):
        # contract: either bar format -> t_ns, o h l c, v (int), vw, sorted
        t = [pd.Timestamp("2024-03-11T13:31:00Z"), pd.Timestamp("2024-03-11T13:30:00Z"),
             pd.Timestamp("2024-03-11T13:33:00Z")]                    # deliberately unsorted
        o = [10.2, 10.0, 11.0]; h = [10.6, 10.5, 11.5]; l = [10.1, 9.9, 10.9]; c = [10.4, 10.2, 11.2]
        v = [300, 1500, 700]; vw = [10.3, 10.1, 11.1]
        spike = pd.DataFrame({"symbol": "AAA", "t_ns": [x.value for x in t], "o": o, "h": h, "l": l, "c": c,
                              "v": v, "n": [3, 15, 7], "vw": vw})
        orbsip = pd.DataFrame({"symbol": "AAA", "t": pd.to_datetime(t, utc=True), "o": o, "h": h, "l": l, "c": c,
                               "v": [float(x) for x in v], "n": [3.0, 15.0, 7.0], "vw": vw})
        a = oe.normalize_bars(spike).reset_index(drop=True)
        b = oe.normalize_bars(orbsip).reset_index(drop=True)
        for col in self.COLS:
            self.assertIn(col, a.columns)
            self.assertIn(col, b.columns)
        pd.testing.assert_frame_equal(a[self.COLS], b[self.COLS])
        # hand-checked content: sorted by time, first bar is the 13:30Z one
        self.assertEqual(a["t_ns"].tolist(), sorted(x.value for x in t))
        self.assertEqual(a["v"].tolist(), [1500, 300, 700])
        self.assertEqual(a["o"].tolist(), [10.0, 10.2, 11.0])
        self.assertEqual(a["vw"].tolist(), [10.1, 10.3, 11.1])

    def test_dtypes(self):
        # contract: t_ns int64, v integer
        orbsip = pd.DataFrame({"t": pd.to_datetime(["2024-03-11T13:30:00Z"], utc=True), "o": [1.0], "h": [1.0],
                               "l": [1.0], "c": [1.0], "v": [250.0], "n": [2.0], "vw": [1.0]})
        out = oe.normalize_bars(orbsip)
        self.assertEqual(out["t_ns"].dtype, np.int64)
        self.assertTrue(pd.api.types.is_integer_dtype(out["v"]))
        self.assertEqual(int(out["v"].iloc[0]), 250)
        self.assertEqual(int(out["t_ns"].iloc[0]), pd.Timestamp("2024-03-11T13:30:00Z").value)


# ======================================================================================== 6. orderflow_1min
def scenario_prepared():
    # minute 09:30: classified 100 buy, 40 sell, 10 side-0 ; auction 30
    # minute 09:31: nothing
    # minute 09:32: classified 30 buy, 50 sell ; other_volume_only 7 and 5 ; unknown_code 3
    # minute 09:33: classified 25 buy (this minute has NO bar)
    # minute 09:34: classified 60 sell ; auction 20
    return prep_df(NORMAL_DAY, [
        ("09:30:01", 10.0, 100, "classified", 1),
        ("09:30:10", 10.0, 40, "classified", -1),
        ("09:30:20", 10.0, 10, "classified", 0),
        ("09:30:30", 10.0, 30, "auction", 0),
        ("09:32:01", 11.0, 30, "classified", 1),
        ("09:32:02", 11.0, 50, "classified", -1),
        ("09:32:03", 11.0, 7, "other_volume_only", 0),
        ("09:32:04", 11.0, 3, "unknown_code", 0),
        ("09:32:05", 11.0, 5, "other_volume_only", 0),
        ("09:33:10", 12.0, 25, "classified", 1),
        ("09:34:10", 13.0, 60, "classified", -1),
        ("09:34:20", 13.0, 20, "auction", 0),
    ])


def scenario_bars():
    # Bar volumes (100, 100, 200) are deliberately independent of the trade volumes above: VWAP uses the bar's
    # own v and vw (D-Q5, D-Q41). Minutes 09:31 and 09:33 have no bar.
    return bars_df(NORMAL_DAY, [
        ("09:30", 10.0, 10.6, 9.8, 10.4, 100, 10.0),
        ("09:32", 10.4, 12.3, 10.2, 12.1, 100, 12.0),
        ("09:34", 12.1, 14.2, 12.0, 13.9, 200, 14.0),
    ])


class OrderflowOneMin(Base):
    @classmethod
    def setUpClass(cls):
        cls.of1 = oe.orderflow_1min(scenario_prepared(), scenario_bars(), NORMAL_DAY).reset_index(drop=True)

    def row(self, hhmm):
        return get_row(self.of1, NORMAL_DAY, hhmm)

    def test_columns_per_d_q44(self):
        # D-Q44 / plan column list
        for col in OF1_COLS:
            self.assertIn(col, self.of1.columns)

    def test_390_rows_for_a_normal_day(self):
        # D-Q40: one row per minute 09:30 ... 15:59, empty minutes included
        self.assertEqual(len(self.of1), 390)
        self.assertEqual(self.of1["minute"].iloc[0], et(NORMAL_DAY, "09:30:00"))
        self.assertEqual(self.of1["minute"].iloc[-1], et(NORMAL_DAY, "15:59:00"))
        self.assertEqual(str(self.of1["minute"].dt.tz), ET)
        self.assertTrue((self.of1["minute"].diff().dropna() == pd.Timedelta("1min")).all())

    def test_390_rows_without_any_trades_or_bars(self):
        # D-Q40: all minutes present even when everything is empty
        empty_prepared = prep_df(NORMAL_DAY, [])
        empty_bars = bars_df(NORMAL_DAY, [])
        out = oe.orderflow_1min(empty_prepared, empty_bars, NORMAL_DAY).reset_index(drop=True)
        self.assertEqual(len(out), 390)
        for col in ZERO_COLS + ["cvd"]:
            self.assertTrue((out[col] == 0).all(), col)
        for col in ("o", "h", "l", "c", "vw") + tuple(VWAP_COLS):
            self.assertTrue(out[col].isna().all(), col)

    def test_early_close_day_has_210_rows(self):
        # D-Q40: early close 09:30 ... 12:59 (2024-11-29)
        out = oe.orderflow_1min(prep_df(EARLY_DAY, []), bars_df(EARLY_DAY, []), EARLY_DAY).reset_index(drop=True)
        self.assertEqual(len(out), 210)
        self.assertEqual(out["minute"].iloc[0], et(EARLY_DAY, "09:30:00"))
        self.assertEqual(out["minute"].iloc[-1], et(EARLY_DAY, "12:59:00"))

    def test_est_day_minutes_and_bar_alignment(self):
        # D-Q40: on an EST day 09:30 ET = 14:30Z; a bar stamped 14:30Z belongs to the 09:30 row
        bars = pd.DataFrame({"t_ns": [pd.Timestamp("2024-03-08T14:30:00Z").value,
                                      pd.Timestamp("2024-03-08T14:31:00Z").value],
                             "o": [1.0, 2.0], "h": [1.5, 2.5], "l": [0.5, 1.5], "c": [1.2, 2.2],
                             "v": [100, 50], "vw": [1.1, 2.1]})
        out = oe.orderflow_1min(prep_df(EST_DAY, []), bars, EST_DAY).reset_index(drop=True)
        self.assertEqual(len(out), 390)
        self.assertEqual(out["minute"].iloc[0], pd.Timestamp("2024-03-08T14:30:00Z"))
        self.assertEqual(out["o"].iloc[0], 1.0)
        self.assertEqual(out["o"].iloc[1], 2.0)
        self.assertEqual(out["minute"].iloc[-1], pd.Timestamp("2024-03-08T20:59:00Z"))

    def test_buy_sell_unclassified_and_delta_by_hand(self):
        # D-Q3/D-Q44. 09:30: buy 100, sell 40, side-0 classified 10 -> unclassified 10; delta = 100 - 40 = 60
        r = self.row("09:30")
        self.assertEqual((r.buy_volume, r.sell_volume, r.unclassified_volume, r.bar_delta), (100, 40, 10, 60))
        # 09:32: buy 30, sell 50 -> delta -20
        r = self.row("09:32")
        self.assertEqual((r.buy_volume, r.sell_volume, r.unclassified_volume, r.bar_delta), (30, 50, 0, -20))
        # 09:34: sell 60 -> delta -60 ; the auction 20 does not count in delta
        r = self.row("09:34")
        self.assertEqual((r.buy_volume, r.sell_volume, r.unclassified_volume, r.bar_delta), (0, 60, 0, -60))

    def test_volume_by_class_columns(self):
        # D-Q44 trade volumes by class. 09:30: classified 100+40+10 = 150, auction 30
        r = self.row("09:30")
        self.assertEqual((r.vol_classified, r.vol_auction, r.vol_other_volume_only, r.vol_unknown_code),
                         (150, 30, 0, 0))
        # 09:32: classified 30+50 = 80, other_volume_only 7+5 = 12, unknown_code 3
        r = self.row("09:32")
        self.assertEqual((r.vol_classified, r.vol_auction, r.vol_other_volume_only, r.vol_unknown_code),
                         (80, 0, 12, 3))
        # 09:34: classified 60, auction 20
        r = self.row("09:34")
        self.assertEqual((r.vol_classified, r.vol_auction, r.vol_other_volume_only, r.vol_unknown_code),
                         (60, 20, 0, 0))

    def test_classified_volume_is_buy_plus_sell_plus_unclassified(self):
        # plan: buy/sell/unclassified = "classified rows by side; side 0 -> unclassified"
        s = self.of1
        self.assertEqual((s.vol_classified - s.buy_volume - s.sell_volume - s.unclassified_volume).abs().sum(), 0)
        self.assertEqual((s.bar_delta - (s.buy_volume - s.sell_volume)).abs().sum(), 0)

    def test_qa_counts(self):
        # plan: QA counts n_trades (rows in the minute) and n_unknown_code
        self.assertEqual((self.row("09:30").n_trades, self.row("09:30").n_unknown_code), (4, 0))
        self.assertEqual((self.row("09:32").n_trades, self.row("09:32").n_unknown_code), (5, 1))
        self.assertEqual((self.row("09:31").n_trades, self.row("09:31").n_unknown_code), (0, 0))

    def test_empty_minute_present_with_zeros_and_nan_ohlc(self):
        # D-Q40/D-Q41: 09:31 has neither trades nor a bar
        r = self.row("09:31")
        for col in ZERO_COLS:
            self.assertEqual(r[col], 0, col)
        for col in ("o", "h", "l", "c", "vw"):
            self.assertNaN(r[col], col)

    def test_bar_volume_is_nan_where_there_is_no_bar(self):
        # plan table: "o h l c bar_volume vw (from bars, NaN where no bar - D-Q41)"
        self.assertNaN(self.row("09:31").bar_volume)
        self.assertEqual(self.row("09:30").bar_volume, 100)
        self.assertEqual(self.row("09:34").bar_volume, 200)

    def test_bar_ohlc_vw_copied_from_bars(self):
        # D-Q41: OHLC and vw come from the bars
        r = self.row("09:32")
        self.assertEqual((r.o, r.h, r.l, r.c, r.vw), (10.4, 12.3, 10.2, 12.1, 12.0))
        r = self.row("09:34")
        self.assertEqual((r.o, r.h, r.l, r.c, r.vw), (12.1, 14.2, 12.0, 13.9, 14.0))

    def test_minute_with_trades_but_no_bar_keeps_volume_and_delta(self):
        # D-Q41: 09:33 has trades, no bar -> volumes/delta kept, OHLC NaN
        r = self.row("09:33")
        self.assertEqual((r.vol_classified, r.buy_volume, r.sell_volume, r.bar_delta), (25, 25, 0, 25))
        for col in ("o", "h", "l", "c", "vw"):
            self.assertNaN(r[col], col)

    def test_cvd_is_cumulative_and_carried_to_session_end(self):
        # D-Q4: running sum of bar_delta from 09:30. Deltas: 60, 0, -20, +25, -60 -> 60, 60, 40, 65, 5, then flat
        self.assertEqual([self.row(m).cvd for m in ("09:30", "09:31", "09:32", "09:33", "09:34")],
                         [60, 60, 40, 65, 5])
        self.assertEqual(self.of1["cvd"].iloc[-1], 5)
        self.assertEqual(self.row("12:00").cvd, 5)
        # cvd equals cumsum of bar_delta everywhere
        self.assertEqual((self.of1["cvd"] - self.of1["bar_delta"].cumsum()).abs().sum(), 0)

    def test_cvd_resets_for_each_call(self):
        # D-Q4: "reset every day" - one session per call: a second call on another day starts from 0
        day2 = date(2024, 3, 12)
        prepared2 = prep_df(day2, [("09:30:05", 20.0, 70, "classified", -1), ("09:45:00", 20.0, 10, "classified", 1)])
        out2 = oe.orderflow_1min(prepared2, bars_df(day2, []), day2).reset_index(drop=True)
        self.assertEqual(out2["cvd"].iloc[0], -70)               # not 5 - 70
        self.assertEqual(get_row(out2, day2, "09:45").cvd, -60)
        self.assertEqual(out2["cvd"].iloc[-1], -60)
        # the first call is unaffected by the second
        self.assertEqual(self.of1["cvd"].iloc[-1], 5)

    def test_corrected_row_volume_is_in_its_original_minute(self):
        # D-Q48 + D-Q51 through prepare_trades + orderflow_1min. The corrected row is stamped 09:31:30 (original time)
        # although it arrives after the 09:35 trade in the input; its "incorrect" twin at 13:13:18 is dropped.
        #  09:31: regular 100 (first, side 0) + corrected classified 60 (side 0, D-Q51) -> vol_classified 160,
        #         buy 0, sell 0, unclassified 160, delta 0
        #  09:32: corrected " ,4" 7 shares -> vol_other_volume_only 7, delta 0
        #  09:35: regular 40 at 10.10 vs reference 10.00 (the corrected 10.20 did not move it) -> +1 -> buy 40,
        #         delta +40 (if it had moved the reference: -1)
        #  13:13: nothing (the incorrect twin is out). cvd: 0 until 09:34, 40 from 09:35 to the end.
        raw = trades_df(NORMAL_DAY, [
            tr("09:31:10", 10.00, 100, i=1),
            tr("09:35:10", 10.10, 40, i=5),
            tr("09:31:30", 10.20, 60, u="corrected", i=7),
            tr("09:32:05", 9.00, 7, c=" ,4", u="corrected", i=8),
            tr("13:13:18", 10.20, 60, u="incorrect", i=9)])
        prepared = oe.prepare_trades(raw, NORMAL_DAY)
        out = oe.orderflow_1min(prepared, bars_df(NORMAL_DAY, []), NORMAL_DAY).reset_index(drop=True)
        r = get_row(out, NORMAL_DAY, "09:31")
        self.assertEqual((r.vol_classified, r.buy_volume, r.sell_volume, r.unclassified_volume, r.bar_delta),
                         (160, 0, 0, 160, 0))
        r = get_row(out, NORMAL_DAY, "09:32")
        self.assertEqual((r.vol_classified, r.vol_other_volume_only, r.bar_delta, r.cvd), (0, 7, 0, 0))
        r = get_row(out, NORMAL_DAY, "09:35")
        self.assertEqual((r.vol_classified, r.buy_volume, r.sell_volume, r.bar_delta, r.cvd), (40, 40, 0, 40, 40))
        r = get_row(out, NORMAL_DAY, "13:13")
        self.assertEqual((r.vol_classified, r.n_trades), (0, 0))
        self.assertEqual(out["vol_classified"].sum(), 200)
        self.assertEqual(out["cvd"].iloc[-1], 40)

    def test_bars_and_trades_outside_the_session_are_ignored(self):
        # D-Q40: rows exist for 09:30 ... 15:59 only. Inputs carry a 09:29 and a 16:00 bar and a 09:29 and a 16:00
        # trade row (built directly, bypassing prepare_trades). None of them may appear in or change any row.
        # In-session: bar 09:30 (v=100, vw=10) and bar 15:59 (v=100, vw=12); one buy of 10 at 09:30:05.
        # Out of session: bars with v=1000 and vw=50 (09:29) / vw=99 (16:00); buys of 500 (09:29:30) / 700 (16:00:00).
        # Expected: 390 rows; vol_classified total 10; final cvd 10;
        #   vwap at 09:30 = 10 (not (1000*50+100*10)/1100); at 15:59 = (100*10 + 100*12)/200 = 11, sd = 1.
        prepared = prep_df(NORMAL_DAY, [("09:29:30", 9.0, 500, "classified", 1),
                                        ("09:30:05", 10.0, 10, "classified", 1),
                                        ("16:00:00", 13.0, 700, "classified", 1)])
        bars = bars_df(NORMAL_DAY, [("09:29", 50.0, 51.0, 49.0, 50.5, 1000, 50.0),
                                    ("09:30", 10.0, 10.5, 9.5, 10.2, 100, 10.0),
                                    ("15:59", 12.0, 12.5, 11.5, 12.2, 100, 12.0),
                                    ("16:00", 99.0, 100.0, 98.0, 99.5, 1000, 99.0)])
        out = oe.orderflow_1min(prepared, bars, NORMAL_DAY).reset_index(drop=True)
        self.assertEqual(len(out), 390)
        self.assertEqual(out["minute"].iloc[0], et(NORMAL_DAY, "09:30:00"))
        self.assertEqual(out["minute"].iloc[-1], et(NORMAL_DAY, "15:59:00"))
        self.assertEqual(out["vol_classified"].sum(), 10)
        self.assertEqual(out["buy_volume"].sum(), 10)
        self.assertEqual(out["cvd"].iloc[-1], 10)
        first, last = out.iloc[0], out.iloc[-1]
        self.assertEqual((first.o, first.h, first.l, first.c, first.bar_volume), (10.0, 10.5, 9.5, 10.2, 100))
        self.assertEqual((first.vol_classified, first.buy_volume, first.n_trades), (10, 10, 1))
        self.assertAlmostEqual(first.vwap, 10.0, places=9)
        self.assertEqual((last.o, last.c, last.bar_volume, last.vol_classified, last.n_trades), (12.0, 12.2, 100, 0, 0))
        self.assertAlmostEqual(last.vwap, 11.0, places=9)
        self.assertAlmostEqual(last.vwap_sd, 1.0, places=9)
        # same frame as without the out-of-session inputs
        clean = oe.orderflow_1min(prepared.iloc[[1]].reset_index(drop=True), bars.iloc[[1, 2]].reset_index(drop=True),
                                  NORMAL_DAY).reset_index(drop=True)
        pd.testing.assert_frame_equal(out, clean)

    def test_orderflow_1min_rejects_non_trading_days(self):
        # Foreman ruling (P2.1d, fail loudly): Saturday 2024-03-09, Sunday 2024-03-10, NYSE holiday 2024-12-25
        for day in (date(2024, 3, 9), date(2024, 3, 10), date(2024, 12, 25)):
            with self.subTest(day=str(day)):
                with self.assertRaises(ValueError):
                    oe.orderflow_1min(prep_df(day, []), bars_df(day, []), day)

    def test_side_col_parameter_selects_the_side_column(self):
        # contract: side_col="side" default, can be pointed at another side column (Lee-Ready robustness)
        p = prep_df(NORMAL_DAY, [("09:30:05", 10.0, 100, "classified", 1), ("09:30:06", 10.0, 40, "classified", -1)])
        p["lr_side"] = np.array([-1, 0], dtype="int8")
        out = oe.orderflow_1min(p, bars_df(NORMAL_DAY, []), NORMAL_DAY, side_col="lr_side").reset_index(drop=True)
        r = out.iloc[0]
        # lr_side: 100 sell, 40 unclassified -> buy 0, sell 100, unclassified 40, delta -100
        self.assertEqual((r.buy_volume, r.sell_volume, r.unclassified_volume, r.bar_delta), (0, 100, 40, -100))
        out_default = oe.orderflow_1min(p, bars_df(NORMAL_DAY, []), NORMAL_DAY).reset_index(drop=True)
        self.assertEqual(out_default.iloc[0].bar_delta, 60)       # 100 buy - 40 sell

    def test_vwap_and_bands_by_hand(self):
        # D-Q5/D-Q41. Bars: (v=100, vw=10), (v=100, vw=12), (v=200, vw=14); values as of the END of each minute.
        # 09:30: vwap = 100*10/100 = 10 ; sd = sqrt(100*(10-10)^2/100) = 0
        r = self.row("09:30")
        self.assertAlmostEqual(r.vwap, 10.0, places=9)
        self.assertAlmostEqual(r.vwap_sd, 0.0, places=9)
        for b in ("band_up1", "band_dn1", "band_up2", "band_dn2"):
            self.assertAlmostEqual(r[b], 10.0, places=9)
        # 09:32: vwap = (100*10 + 100*12)/200 = 11 ; sd = sqrt((100*1 + 100*1)/200) = 1
        #        bands 12 / 10 / 13 / 9
        r = self.row("09:32")
        self.assertAlmostEqual(r.vwap, 11.0, places=9)
        self.assertAlmostEqual(r.vwap_sd, 1.0, places=9)
        self.assertAlmostEqual(r.band_up1, 12.0, places=9)
        self.assertAlmostEqual(r.band_dn1, 10.0, places=9)
        self.assertAlmostEqual(r.band_up2, 13.0, places=9)
        self.assertAlmostEqual(r.band_dn2, 9.0, places=9)
        # 09:34: V = 400 ; sum(vw*v) = 1000 + 1200 + 2800 = 5000 -> vwap = 12.5
        #        sum(v*(vw-12.5)^2) = 100*6.25 + 100*0.25 + 200*2.25 = 625 + 25 + 450 = 1100
        #        sd = sqrt(1100/400) = sqrt(2.75)
        r = self.row("09:34")
        s = math.sqrt(2.75)
        self.assertAlmostEqual(r.vwap, 12.5, places=9)
        self.assertAlmostEqual(r.vwap_sd, s, places=9)
        self.assertAlmostEqual(r.band_up1, 12.5 + s, places=9)
        self.assertAlmostEqual(r.band_dn1, 12.5 - s, places=9)
        self.assertAlmostEqual(r.band_up2, 12.5 + 2 * s, places=9)
        self.assertAlmostEqual(r.band_dn2, 12.5 - 2 * s, places=9)

    def test_vwap_is_carried_through_minutes_without_a_bar(self):
        # plan: sums over "bars up to and incl. this minute" -> a minute without a bar keeps the running values
        for hhmm, vwap, sd in (("09:31", 10.0, 0.0), ("09:33", 11.0, 1.0)):
            r = self.row(hhmm)
            self.assertAlmostEqual(r.vwap, vwap, places=9, msg=hhmm)
            self.assertAlmostEqual(r.vwap_sd, sd, places=9, msg=hhmm)
            self.assertAlmostEqual(r.band_up2, vwap + 2 * sd, places=9, msg=hhmm)
        # and to the end of the session (no more bars after 09:34)
        r = self.of1.iloc[-1]
        self.assertAlmostEqual(r.vwap, 12.5, places=9)
        self.assertAlmostEqual(r.vwap_sd, math.sqrt(2.75), places=9)

    def test_vwap_is_nan_before_the_first_bar(self):
        # plan: vwap = sum(vw*v)/sum(v) over bars so far; with no bar yet the sums are empty -> NaN.
        # Bars start at 09:31; the 09:30 row has trades (volumes kept) but no vwap.
        prepared = prep_df(NORMAL_DAY, [("09:30:05", 10.0, 10, "classified", 1)])
        bars = bars_df(NORMAL_DAY, [("09:31", 10.0, 10.5, 9.5, 10.2, 100, 10.0)])
        out = oe.orderflow_1min(prepared, bars, NORMAL_DAY).reset_index(drop=True)
        r0, r1 = out.iloc[0], out.iloc[1]
        for col in VWAP_COLS:
            self.assertNaN(r0[col], col)
        self.assertEqual(r0.buy_volume, 10)
        self.assertAlmostEqual(r1.vwap, 10.0, places=9)

    def test_vwap_uses_bar_volume_not_trade_volume(self):
        # D-Q5/D-Q41: weights are the bars' v. One minute of two bars with v 100 and 300 and vw 10 and 14:
        # vwap = (1000 + 4200)/400 = 13 ; sd = sqrt((100*9 + 300*1)/400) = sqrt(3) ; trade volume in the fixture differs
        prepared = prep_df(NORMAL_DAY, [("09:30:05", 10.0, 999, "classified", 1)])
        bars = bars_df(NORMAL_DAY, [("09:30", 10.0, 10.5, 9.5, 10.2, 100, 10.0),
                                    ("09:31", 14.0, 14.5, 13.5, 14.2, 300, 14.0)])
        out = oe.orderflow_1min(prepared, bars, NORMAL_DAY).reset_index(drop=True)
        r = out.iloc[1]
        self.assertAlmostEqual(r.vwap, 13.0, places=9)
        self.assertAlmostEqual(r.vwap_sd, math.sqrt(3.0), places=9)
        self.assertAlmostEqual(r.band_up1, 13.0 + math.sqrt(3.0), places=9)


# ======================================================================================== 7. rollup_5min
def build_of1(day, n_minutes, overrides):
    """Hand-built 1-min frame (all plan columns). `overrides`: {minute_index: {col: value}}.
    cvd and the vwap/band columns are carried forward when a minute does not override them."""
    start = et(day, "09:30:00")
    rows = []
    carry = {"cvd": 0}
    for col in VWAP_COLS:
        carry[col] = np.nan
    for k in range(n_minutes):
        row = {"minute": start + pd.Timedelta(minutes=k)}
        for col in ("o", "h", "l", "c", "bar_volume", "vw"):
            row[col] = np.nan
        for col in ZERO_COLS:
            row[col] = 0
        row.update(carry)
        row.update(overrides.get(k, {}))
        for col in ["cvd"] + VWAP_COLS:
            carry[col] = row[col]
        rows.append(row)
    return pd.DataFrame(rows)[OF1_COLS]


ROLLUP_OVERRIDES = {
    # bucket 0 = minutes 0..4 (09:30..09:34)
    0: dict(vol_classified=10, buy_volume=10, bar_delta=10, cvd=10, n_trades=1),                  # trades, no bar
    1: dict(o=10.0, h=10.5, l=9.8, c=10.2, bar_volume=100, vw=10.1, vol_classified=100, buy_volume=60,
            sell_volume=30, unclassified_volume=10, bar_delta=30, cvd=40, vwap=10.1, vwap_sd=0.2,
            band_up1=10.3, band_dn1=9.9, band_up2=10.5, band_dn2=9.7, n_trades=7),
    2: dict(o=10.2, h=11.0, l=10.1, c=10.9, bar_volume=80, vw=10.6, vol_classified=50, vol_auction=30,
            buy_volume=20, sell_volume=30, bar_delta=-10, cvd=30, vwap=10.3, vwap_sd=0.3,
            band_up1=10.6, band_dn1=10.0, band_up2=10.9, band_dn2=9.7, n_trades=4),
    3: dict(o=10.9, h=10.95, l=9.5, c=9.9, bar_volume=60, vw=10.2, vol_classified=60, buy_volume=10,
            sell_volume=50, bar_delta=-40, cvd=-10, vwap=10.2, vwap_sd=0.35,
            band_up1=10.55, band_dn1=9.85, band_up2=10.9, band_dn2=9.5, n_trades=6),
    4: dict(vol_classified=5, vol_other_volume_only=15, vol_unknown_code=2, sell_volume=5, bar_delta=-5, cvd=-15,
            vwap=10.0, vwap_sd=0.4, band_up1=10.4, band_dn1=9.6, band_up2=10.8, band_dn2=9.2,
            n_trades=9, n_unknown_code=1),                                                       # trades, no bar
    # bucket 1 = minutes 5..9: no bars at all, one minute of trades
    5: dict(vol_classified=40, buy_volume=40, bar_delta=40, cvd=25, n_trades=3),
    9: dict(vwap=10.05, vwap_sd=0.5, band_up1=10.55, band_dn1=9.55, band_up2=11.05, band_dn2=9.05),
}


class Rollup5Min(Base):
    @classmethod
    def setUpClass(cls):
        cls.of1 = build_of1(NORMAL_DAY, 390, ROLLUP_OVERRIDES)
        cls.of5 = oe.rollup_5min(cls.of1).reset_index(drop=True)
        cls.bc = "bucket"      # Foreman ruling (P2.1b): the 5-min start column is named `bucket`

    def test_78_buckets_on_a_normal_day(self):
        # D-Q40: 78 five-minute bars 09:30 ... 15:55
        self.assertEqual(len(self.of5), 78)
        self.assertEqual(self.of5[self.bc].iloc[0], et(NORMAL_DAY, "09:30:00"))
        self.assertEqual(self.of5[self.bc].iloc[1], et(NORMAL_DAY, "09:35:00"))
        self.assertEqual(self.of5[self.bc].iloc[-1], et(NORMAL_DAY, "15:55:00"))
        self.assertEqual(str(self.of5[self.bc].dt.tz), ET)

    def test_42_buckets_on_an_early_close_day(self):
        # D-Q40: early close 09:30 ... 12:59 -> 210 minutes -> 42 buckets, last 12:55
        of5 = oe.rollup_5min(build_of1(EARLY_DAY, 210, {})).reset_index(drop=True)
        self.assertEqual(len(of5), 42)
        self.assertEqual(of5["bucket"].iloc[-1], et(EARLY_DAY, "12:55:00"))

    def test_ohlc_first_max_min_last_non_nan(self):
        # plan: o first non-NaN, h max, l min, c last non-NaN of the 1-min bars. Bucket 0: minute 0 has no bar,
        # minutes 1..3 have bars, minute 4 has no bar.
        # o = 10.0 (minute 1), h = max(10.5, 11.0, 10.95) = 11.0, l = min(9.8, 10.1, 9.5) = 9.5, c = 9.9 (minute 3)
        r = self.of5.iloc[0]
        self.assertEqual((r.o, r.h, r.l, r.c), (10.0, 11.0, 9.5, 9.9))

    def test_bucket_without_bars_has_nan_ohlc_but_keeps_flow(self):
        # D-Q41/plan: NaN OHLC if no bar; volumes and delta still summed (bucket 1: only 40 classified buy)
        r = self.of5.iloc[1]
        for col in ("o", "h", "l", "c"):
            self.assertNaN(r[col], col)
        self.assertEqual((r.vol_classified, r.buy_volume, r.bar_delta), (40, 40, 40))

    def test_sums_of_volumes_and_deltas(self):
        # plan: sums. Bucket 0: vol_classified 10+100+50+60+5 = 225 ; vol_auction 30 ; other_volume_only 15 ;
        # unknown 2 ; buy 10+60+20+10+0 = 100 ; sell 0+30+30+50+5 = 115 ; unclassified 10 ;
        # bar_delta 10+30-10-40-5 = -15 (= 100 - 115) ; bar_volume 100+80+60 = 240
        r = self.of5.iloc[0]
        self.assertEqual((r.vol_classified, r.vol_auction, r.vol_other_volume_only, r.vol_unknown_code),
                         (225, 30, 15, 2))
        self.assertEqual((r.buy_volume, r.sell_volume, r.unclassified_volume, r.bar_delta), (100, 115, 10, -15))
        self.assertEqual(r.bar_volume, 240)

    def test_cvd_is_the_last_minutes_value(self):
        # plan: cvd = last 1-min cvd of the bucket. Bucket 0 -> -15 (minute 4); bucket 1 -> 25 (minute 9, carried)
        self.assertEqual(self.of5.iloc[0].cvd, -15)
        self.assertEqual(self.of5.iloc[1].cvd, 25)
        self.assertEqual(self.of5.iloc[-1].cvd, 25)

    def test_vwap_and_bands_come_from_the_last_minute(self):
        # plan: vwap / vwap_sd / bands = those of the bucket's last minute. Bucket 0 -> minute 4 values
        r = self.of5.iloc[0]
        self.assertEqual((r.vwap, r.vwap_sd, r.band_up1, r.band_dn1, r.band_up2, r.band_dn2),
                         (10.0, 0.4, 10.4, 9.6, 10.8, 9.2))
        # bucket 1 -> minute 9 values (a last minute WITHOUT a bar still reports the running values)
        r = self.of5.iloc[1]
        self.assertEqual((r.vwap, r.vwap_sd, r.band_up1, r.band_dn1, r.band_up2, r.band_dn2),
                         (10.05, 0.5, 10.55, 9.55, 11.05, 9.05))

    def test_empty_later_buckets(self):
        # no trades, no bars -> zeros and NaN OHLC
        r = self.of5.iloc[10]
        for col in ("o", "h", "l", "c"):
            self.assertNaN(r[col], col)
        for col in ("buy_volume", "sell_volume", "unclassified_volume", "bar_delta", "vol_classified"):
            self.assertEqual(r[col], 0, col)

    def test_total_flow_is_conserved(self):
        # sums of the 5-min bars equal sums of the 1-min bars
        for col in ("vol_classified", "vol_auction", "vol_other_volume_only", "vol_unknown_code", "buy_volume",
                    "sell_volume", "unclassified_volume", "bar_delta"):
            self.assertEqual(self.of5[col].sum(), self.of1[col].sum(), col)


# ======================================================================================== 8. add_absorption_ratio
def of5_df(rows):
    """5-min frame for add_absorption_ratio. rows: (bar_delta, range) ; range None = bar without OHLC.
    Low is 10.0, high = 10.0 + range, open/close in between."""
    recs = []
    start = et(NORMAL_DAY, "09:30:00")
    for k, (delta, rng) in enumerate(rows):
        r = {"bucket": start + pd.Timedelta(minutes=5 * k), "bar_delta": delta}
        if rng is None:
            r.update(o=np.nan, h=np.nan, l=np.nan, c=np.nan)
        else:
            r.update(o=10.0, h=10.0 + rng, l=10.0, c=10.0 + rng / 2)
        recs.append(r)
    return pd.DataFrame(recs)


# (signed bar_delta, range). Hand derivation in test_constructed_absorption_bar_and_threshold.
CONSTRUCTED = [(100, 1.0), (-200, 3.0), (300, 2.0), (-800, 0.5), (250, 1.5), (500, 1.5), (499, 1.5)]


class AbsorptionRatio(Base):
    def run_rows(self, rows):
        return oe.add_absorption_ratio(of5_df(rows)).reset_index(drop=True)

    def test_constructed_absorption_bar_and_threshold(self):
        # D-Q6: AR_t = (|delta_t| / median|delta| earlier) / (max(range_t, 0.01) / median range earlier)
        # bars 0,1,2: not enough history (< 3 earlier bars) -> NaN (D-Q42)
        # bar 3: earlier |delta| = [100,200,300] -> median 200 ; earlier range = [1,3,2] -> median 2
        #        AR = (800/200) / (0.5/2) = 4 / 0.25 = 16.0  -> absorption
        # bar 4: earlier |delta| = [100,200,300,800] -> median (200+300)/2 = 250 ; ranges [1,3,2,0.5] -> (1+2)/2 = 1.5
        #        AR = (250/250) / (1.5/1.5) = 1.0 -> normal bar, no absorption
        # bar 5: earlier |delta| = [100,200,300,800,250] -> 250 ; ranges [1,3,2,0.5,1.5] -> 1.5
        #        AR = (500/250) / (1.5/1.5) = 2.0 exactly -> absorption (>= 2.0)
        # bar 6: earlier |delta| = [100,200,300,800,250,500] -> (250+300)/2 = 275 ; ranges [1,3,2,.5,1.5,1.5] -> 1.5
        #        AR = (499/275) / 1 = 1.81454... -> no absorption
        out = self.run_rows(CONSTRUCTED)
        for k in (0, 1, 2):
            self.assertNaN(out["absorption_ratio"].iloc[k], "bar %d" % k)
            self.assertFalse(bool(out["absorption"].iloc[k]), "bar %d" % k)
        self.assertAlmostEqual(out["absorption_ratio"].iloc[3], 16.0, places=9)
        self.assertAlmostEqual(out["absorption_ratio"].iloc[4], 1.0, places=9)
        self.assertAlmostEqual(out["absorption_ratio"].iloc[5], 2.0, places=9)
        self.assertAlmostEqual(out["absorption_ratio"].iloc[6], 499.0 / 275.0, places=9)
        self.assertEqual([bool(x) for x in out["absorption"]], [False, False, False, True, False, True, False])

    def test_original_columns_are_kept(self):
        # contract: "Adds absorption_ratio ... and absorption"
        out = self.run_rows(CONSTRUCTED)
        for col in ("bucket", "o", "h", "l", "c", "bar_delta", "absorption_ratio", "absorption"):
            self.assertIn(col, out.columns)
        self.assertEqual(out["bar_delta"].tolist(), [d for d, _ in CONSTRUCTED])
        self.assertEqual(len(out), len(CONSTRUCTED))

    def test_nan_when_fewer_than_three_earlier_bars(self):
        # D-Q42: needs >= 3 earlier 5-min bars: bars 0..2 NaN, bar 3 (first with 3 earlier) defined
        out = self.run_rows([(100, 1.0)] * 4)
        self.assertTrue(out["absorption_ratio"].iloc[:3].isna().all())
        self.assertFalse(pd.isna(out["absorption_ratio"].iloc[3]))
        # 4 identical bars: AR = (100/100)/(1/1) = 1.0
        self.assertAlmostEqual(out["absorption_ratio"].iloc[3], 1.0, places=9)
        # a two-bar day is all NaN
        out2 = self.run_rows([(100, 1.0), (900, 0.1)])
        self.assertTrue(out2["absorption_ratio"].isna().all())
        self.assertFalse(out2["absorption"].any())

    def test_nan_when_median_abs_delta_of_earlier_bars_is_zero(self):
        # D-Q42. Bars: (0,1) (0,1) (10,1) (20,1) (30,1)
        # bar 3: earlier |delta| [0,0,10] -> median 0 -> NaN, no absorption
        # bar 4: earlier |delta| [0,0,10,20] -> median (0+10)/2 = 5 ; ranges all 1 -> AR = (30/5)/(1/1) = 6.0
        out = self.run_rows([(0, 1.0), (0, 1.0), (10, 1.0), (20, 1.0), (30, 1.0)])
        self.assertNaN(out["absorption_ratio"].iloc[3])
        self.assertFalse(bool(out["absorption"].iloc[3]))
        self.assertAlmostEqual(out["absorption_ratio"].iloc[4], 6.0, places=9)
        self.assertTrue(bool(out["absorption"].iloc[4]))

    def test_nan_when_the_bar_has_no_ohlc(self):
        # D-Q42: no OHLC -> NaN, absorption False, even with a huge delta
        out = self.run_rows([(100, 1.0)] * 4 + [(5000, None)])
        self.assertNaN(out["absorption_ratio"].iloc[4])
        self.assertFalse(bool(out["absorption"].iloc[4]))

    def test_zero_range_bar_uses_the_one_cent_floor(self):
        # D-Q6: bar range floored at $0.01. Earlier 3 bars (100, 1.0): medians 100 and 1.0.
        # bar 3 high = low (range 0): AR = (100/100) / (0.01/1.0) = 100.0 ; bar 4 range 0.004 -> also floored to 0.01.
        # (bar 4: earlier |delta| all 100 -> 100 ; earlier ranges [1,1,1,0] -> median 1.0 -> AR = 1/0.01 = 100.0)
        out = self.run_rows([(100, 1.0)] * 3 + [(100, 0.0), (100, 0.004)])
        self.assertAlmostEqual(out["absorption_ratio"].iloc[3], 100.0, places=6)
        self.assertAlmostEqual(out["absorption_ratio"].iloc[4], 100.0, places=6)
        self.assertTrue(bool(out["absorption"].iloc[3]))
        self.assertTrue(bool(out["absorption"].iloc[4]))

    def test_zero_median_range_uses_the_one_cent_floor(self):
        # D-Q42: median range of the earlier bars floored at $0.01. Earlier ranges [0,0,0] -> 0.01.
        # bar 3: |delta| 100 vs median 100 -> ratio 1 ; range 0.02 / 0.01 = 2 -> AR = 1/2 = 0.5 (finite, not inf/NaN)
        out = self.run_rows([(100, 0.0)] * 3 + [(100, 0.02)])
        self.assertAlmostEqual(out["absorption_ratio"].iloc[3], 0.5, places=6)
        self.assertFalse(bool(out["absorption"].iloc[3]))

    def test_zero_median_range_and_zero_bar_range(self):
        # both floors apply: range 0 -> 0.01 and median 0 -> 0.01 -> range ratio 1 -> AR = |delta| ratio = 3 -> absorption
        # earlier |delta| [100,100,100] -> median 100 ; bar |delta| 300 -> 3.0
        out = self.run_rows([(100, 0.0)] * 3 + [(300, 0.0)])
        self.assertAlmostEqual(out["absorption_ratio"].iloc[3], 3.0, places=6)
        self.assertTrue(bool(out["absorption"].iloc[3]))

    def test_medians_use_earlier_bars_only(self):
        # D-Q6: "bars ... that ended before bar t". Changing later bars must not change an earlier bar's AR.
        base = self.run_rows(CONSTRUCTED)
        changed_rows = CONSTRUCTED[:5] + [(99999, 77.0), (-123456, 0.0)]
        changed = self.run_rows(changed_rows)
        self.assertSeriesNaNEqual(base["absorption_ratio"].iloc[:5], changed["absorption_ratio"].iloc[:5])
        self.assertEqual([bool(x) for x in base["absorption"].iloc[:5]],
                         [bool(x) for x in changed["absorption"].iloc[:5]])
        # a bar's own delta/range do not enter its own medians: bar 3 above would not be 16.0 otherwise
        self.assertAlmostEqual(changed["absorption_ratio"].iloc[3], 16.0, places=9)

    def test_absorption_flag_is_boolean_and_false_when_nan(self):
        out = self.run_rows(CONSTRUCTED)
        self.assertEqual(out["absorption"].dtype, bool)
        self.assertFalse(out.loc[out["absorption_ratio"].isna(), "absorption"].any())

    def test_bucket_without_ohlc_does_not_count_toward_three_earlier_bars(self):
        # D-Q47: an earlier bucket without OHLC is not one of the "3 earlier bars". Rows (bar_delta, range):
        # b0 (100,1.0) b1 (0,none) b2 (0,none) b3 (100,1.0) b4 (100,1.0) b5 (100,1.0)
        # b3: earlier rows = 3, but only b0 has OHLC (1 valid)            -> NaN   (counting rows would give a value)
        # b4: valid earlier = b0, b3 (2)                                  -> NaN   (counting rows would give a value)
        # b5: valid earlier = b0, b3, b4 (3): |delta| median 100, range median 1 -> AR = (100/100)/(1/1) = 1.0
        out = self.run_rows([(100, 1.0), (0, None), (0, None), (100, 1.0), (100, 1.0), (100, 1.0)])
        for k in range(5):
            self.assertNaN(out["absorption_ratio"].iloc[k], "bar %d" % k)
            self.assertFalse(bool(out["absorption"].iloc[k]), "bar %d" % k)
        self.assertAlmostEqual(out["absorption_ratio"].iloc[5], 1.0, places=9)

    def test_bucket_without_ohlc_is_left_out_of_both_medians(self):
        # D-Q47. Rows (bar_delta, range): b0 (100,1.0) b1 (50,none) b2 (200,3.0) b3 (50,none) b4 (300,2.0) b5 (800,0.5)
        # b1/b3 are buckets with trades but no bar (delta 50, no OHLC). b5 has 3 valid earlier bars (b0, b2, b4):
        #   |delta| [100,200,300] -> median 200 ; ranges [1,3,2] -> median 2 -> AR = (800/200)/(0.5/2) = 16.0
        # (if the empty buckets' deltas were in the median: [100,50,200,50,300] -> 100 -> AR would be 32.0)
        # b2 (1 valid earlier) and b4 (2 valid earlier) are NaN.
        out = self.run_rows([(100, 1.0), (50, None), (200, 3.0), (50, None), (300, 2.0), (800, 0.5)])
        for k in range(5):
            self.assertNaN(out["absorption_ratio"].iloc[k], "bar %d" % k)
        self.assertAlmostEqual(out["absorption_ratio"].iloc[5], 16.0, places=9)
        self.assertTrue(bool(out["absorption"].iloc[5]))

    def test_empty_bucket_with_zero_delta_does_not_make_the_delta_median_zero(self):
        # D-Q47: zero-delta empty buckets (no trades, no bar) are left out of the |delta| median.
        # Rows: (100,1.0) (0,none) (0,none) (0,none) (100,1.0) (100,1.0) (300,1.0)
        # last bar: valid earlier = b0, b4, b5 -> |delta| [100,100,100] median 100 (NOT 0 -> not NaN), ranges median 1
        #           AR = (300/100)/(1/1) = 3.0 -> absorption
        out = self.run_rows([(100, 1.0), (0, None), (0, None), (0, None), (100, 1.0), (100, 1.0), (300, 1.0)])
        self.assertAlmostEqual(out["absorption_ratio"].iloc[6], 3.0, places=9)
        self.assertTrue(bool(out["absorption"].iloc[6]))


# ======================================================================================== 9. causality
def synthetic_day(day=NORMAL_DAY, minutes=75, seed=20241127):
    """Deterministic pseudo-random trades 09:30 ... (09:30 + minutes) and bars built from them (fixture only;
    no expected value is derived from it - the tests compare the engine with itself on a prefix)."""
    rnd = random.Random(seed)
    codes = [" ", " ", " ", " ,I", " ,F", " ,F,I", " ,4", " ,4,I", " ,O", " ,S", " ,Q", " ,7", " ,B"]
    price = 20.00
    rows = []
    tid = 1
    t0 = ns(day, "09:30:00")
    for m in range(minutes):
        stamps = sorted(rnd.randrange(0, 60_000_000_000) for _ in range(9))
        for off in stamps:
            price = round(price + rnd.choice([-0.02, -0.01, 0.0, 0.0, 0.01, 0.02]), 2)
            rows.append({"t_ns": t0 + m * 60_000_000_000 + off, "p": price, "s": rnd.choice([1, 50, 100, 100, 300]),
                         "x": "P", "i": tid, "c": rnd.choice(codes), "z": "A", "u": ""})
            tid += 1
    trades = pd.DataFrame(rows)
    # bars from price-updating trades only (blank / F codes)
    upd = trades[trades["c"].isin([" ", " ,F"])]
    bars = []
    for m in range(minutes):
        lo, hi = t0 + m * 60_000_000_000, t0 + (m + 1) * 60_000_000_000
        g = upd[(upd["t_ns"] >= lo) & (upd["t_ns"] < hi)]
        if len(g):
            bars.append({"t_ns": lo, "o": g["p"].iloc[0], "h": g["p"].max(), "l": g["p"].min(), "c": g["p"].iloc[-1],
                         "v": int(g["s"].sum()), "vw": float((g["p"] * g["s"]).sum() / g["s"].sum())})
    return trades, pd.DataFrame(bars)


class Causality(Base):
    # T = 10:00:00 ET. 1-min rows 09:30 ... 09:59 (30 rows) and 5-min buckets 09:30 ... 09:55 (6 rows) end at or
    # before T and must not change when later trades / bars are present.
    T_HMS = "10:00:00"

    def pipeline(self, trades, bars):
        prepared = oe.prepare_trades(trades, NORMAL_DAY)
        of1 = oe.orderflow_1min(prepared, bars, NORMAL_DAY).reset_index(drop=True)
        of5 = oe.add_absorption_ratio(oe.rollup_5min(of1)).reset_index(drop=True)
        return prepared.reset_index(drop=True), of1, of5

    def test_outputs_before_T_do_not_depend_on_later_data(self):
        # plan "Causality requirement"
        trades, bars = synthetic_day()
        T = ns(NORMAL_DAY, self.T_HMS)
        short_trades = trades[trades["t_ns"] < T].reset_index(drop=True)
        short_bars = bars[bars["t_ns"] < T].reset_index(drop=True)
        self.assertGreater(len(trades), len(short_trades))
        self.assertGreater(len(bars), len(short_bars))
        _, of1_s, of5_s = self.pipeline(short_trades, short_bars)
        _, of1_l, of5_l = self.pipeline(trades, bars)
        pd.testing.assert_frame_equal(of1_s.iloc[:30], of1_l.iloc[:30], check_exact=False, rtol=1e-12)
        pd.testing.assert_frame_equal(of5_s.iloc[:6], of5_l.iloc[:6], check_exact=False, rtol=1e-12)
        # sanity: the prefix really contains flow, so the comparison is not vacuous
        self.assertGreater(of1_s.iloc[:30]["vol_classified"].sum(), 0)
        self.assertGreater(of1_s.iloc[:30]["bar_volume"].sum(), 0)
        self.assertTrue(of5_s.iloc[:6]["absorption_ratio"].notna().any())

    def test_prepare_trades_sides_before_T_do_not_depend_on_later_data(self):
        # D-Q3/D-Q33: tick sides of earlier trades are unchanged by appended later trades
        trades, _ = synthetic_day()
        T = ns(NORMAL_DAY, self.T_HMS)
        short_trades = trades[trades["t_ns"] < T].reset_index(drop=True)
        prep_s = oe.prepare_trades(short_trades, NORMAL_DAY).reset_index(drop=True)
        prep_l = oe.prepare_trades(trades, NORMAL_DAY).reset_index(drop=True)
        n = len(prep_s)
        self.assertGreater(len(prep_l), n)
        pd.testing.assert_frame_equal(prep_s, prep_l.iloc[:n].reset_index(drop=True))

    def test_lee_ready_sides_before_T_do_not_depend_on_later_data(self):
        # D-Q32/D-Q43: later quotes and trades do not change the sides of earlier trades
        trades, _ = synthetic_day()
        T = ns(NORMAL_DAY, self.T_HMS)
        qrnd = random.Random(5)
        qs = []
        mid = 20.0
        for k in range(900):
            mid = round(mid + qrnd.choice([-0.01, 0.0, 0.01]), 2)
            qs.append({"t_ns": ns(NORMAL_DAY, "09:29:00") + k * 5_000_000_000, "bid_p": round(mid - 0.01, 2),
                       "ask_p": round(mid + 0.02, 2)})
        quotes = pd.DataFrame(qs)
        prep_s = oe.prepare_trades(trades[trades["t_ns"] < T].reset_index(drop=True), NORMAL_DAY).reset_index(drop=True)
        prep_l = oe.prepare_trades(trades, NORMAL_DAY).reset_index(drop=True)
        n = len(prep_s)
        lr_s = np.asarray(oe.lee_ready_sides(prep_s, quotes[quotes["t_ns"] < T].reset_index(drop=True)))
        lr_l = np.asarray(oe.lee_ready_sides(prep_l, quotes))
        np.testing.assert_array_equal(lr_s, lr_l[:n])
        self.assertTrue((lr_s != 0).any())

    def test_cvd_and_vwap_at_T_minus_one_minute_ignore_the_future(self):
        # D-Q4/D-Q5: the 09:59 row is the same value whether or not 10:00+ data are present (explicit single-row check)
        trades, bars = synthetic_day()
        T = ns(NORMAL_DAY, self.T_HMS)
        _, of1_s, _ = self.pipeline(trades[trades["t_ns"] < T].reset_index(drop=True),
                                    bars[bars["t_ns"] < T].reset_index(drop=True))
        _, of1_l, _ = self.pipeline(trades, bars)
        a, b = get_row(of1_s, NORMAL_DAY, "09:59"), get_row(of1_l, NORMAL_DAY, "09:59")
        for col in ["cvd", "bar_delta"] + VWAP_COLS:
            self.assertAlmostEqual(float(a[col]), float(b[col]), places=12, msg=col)


if __name__ == "__main__":
    unittest.main()
