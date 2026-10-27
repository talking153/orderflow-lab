"""Offline tests for spike/phase1_spike.py. No network, no keys: the Alpaca client is always built with a fake
transport and fake keys, and everything is written to a temporary directory."""
import contextlib
import io
import json
import random
import tempfile
import threading
import time
import unittest
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from ofl import alpaca_client as ac
from spike import phase1_spike as sp

KEYS = {"ALPACA_API_KEY": "PKTESTFAKEKEY0002", "ALPACA_SECRET_KEY": "SECRETFAKE0000000003"}
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def iso_ns(ns):
    """int ns -> RFC-3339 'Z' string with 9 fractional digits."""
    sec, frac = divmod(int(ns), 10 ** 9)
    return datetime.fromtimestamp(sec, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + ".%09dZ" % frac


def to_ns(s):
    dt = datetime.fromisoformat(s)
    return ((dt - EPOCH) // timedelta(microseconds=1)) * 1000


# ------------------------------------------------------------------------------ synthetic exchange
# One pattern per anchor minute: (offset seconds, price, size, conditions, u)
PATTERN = [(5, 100.00, 100, ["@"], ""), (10, 100.02, 50, ["@", "F"], ""), (20, 100.02, 30, ["I"], ""),
           (65, 99.99, 70, ["@"], ""), (70, 100.00, 10, ["M"], ""), (80, 100.01, 5, ["@"], "canceled")]
ANCHORS = ["09:30:00", "09:41:00", "15:26:00", "15:59:00", "16:00:00"]
CLOSING = ("16:00:00.200000", 100.05, 1000, ["6"], "")


def day_of(ns):
    return pd.Timestamp(ns, tz="UTC").tz_convert(sp.ET).date()


def gen_trades(sym, start_ns, end_ns):
    d = day_of(start_ns)
    out = []
    for a in ANCHORS:
        base = sp.et_ns(d, a)
        for off, p, s, c, u in PATTERN:
            out.append((base + off * 10 ** 9, p, s, c, u))
    out.append((sp.et_ns(d, CLOSING[0]), CLOSING[1], CLOSING[2], CLOSING[3], CLOSING[4]))
    out = [t for t in sorted(out) if start_ns <= t[0] <= end_ns]
    return [{"t": iso_ns(t), "p": p, "s": s, "x": "N", "i": k + 1, "c": c, "z": "A", **({"u": u} if u else {})}
            for k, (t, p, s, c, u) in enumerate(out)]


def gen_bars(trades):
    """Independent re-implementation: bars follow the FAQ volume rule (only M/Q/9 excluded in this data)."""
    by = {}
    for t in trades:
        if "M" in t["c"]:
            continue
        ns = to_ns(t["t"][:19] + "+00:00")
        mn = ns - ns % sp.NS_MIN
        b = by.setdefault(mn, {"v": 0, "n": 0, "c": None})
        b["v"] += t["s"]
        b["n"] += 1
        if "I" not in t["c"]:
            b["c"] = t["p"]
    return [{"t": iso_ns(mn), "o": b["c"] or 1, "h": b["c"] or 1, "l": b["c"] or 1, "c": b["c"] or 1,
             "v": b["v"], "n": b["n"], "vw": b["c"] or 1} for mn, b in sorted(by.items())]


def gen_quotes(start_ns, end_ns):
    out = []
    t = start_ns
    while t <= end_ns:
        out.append({"t": iso_ns(t), "bp": 99.99, "bs": 5, "ap": 100.01, "as": 5, "bx": "N", "ax": "N", "c": ["R"],
                    "z": "A"})
        t += 30 * 10 ** 9
    return out


class FakeAlpaca:
    """Transport: routes by URL path; `fail` maps kind -> HTTP status to return instead of data."""
    PAGE = 4

    def __init__(self, fail=None, hook=None, latency=0.0, fail_nth=None):
        self.calls = []
        self.fail = fail or {}
        self.hook = hook
        self.latency = latency
        self.fail_nth = fail_nth or {}                 # {(kind, n): status}: only the n-th call of that kind fails
        self.inflight = 0
        self.max_inflight = 0
        self.kind_count = {}
        self._lock = threading.Lock()

    def kinds(self):
        return [self._kind(u) for u in self.calls]

    @staticmethod
    def _kind(url):
        path = urllib.parse.urlsplit(url).path
        if "/meta/conditions/" in path:
            return "conditions"
        return path.rsplit("/", 1)[1]

    def __call__(self, method, url, headers, timeout):
        assert method == "GET"
        with self._lock:
            self.calls.append(url)
            self.inflight += 1
            self.max_inflight = max(self.max_inflight, self.inflight)
        try:
            if self.latency:
                time.sleep(self.latency)
            return self._respond(url)
        finally:
            with self._lock:
                self.inflight -= 1

    def _respond(self, url):
        if self.hook:
            self.hook()
        kind = self._kind(url)
        with self._lock:
            self.kind_count[kind] = self.kind_count.get(kind, 0) + 1
            nth = self.fail_nth.get((kind, self.kind_count[kind]))
        if nth:
            return nth, {}, json.dumps({"message": "fake failure"}).encode()
        if kind in self.fail:
            return self.fail[kind], {}, json.dumps({"message": "fake failure"}).encode()
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()}
        if kind == "conditions":
            return 200, {}, json.dumps({"@": "Regular Sale", "I": "Odd Lot Trade", "ZQ": "Zeta Q (fake live-only)"}).encode()
        s_ns, e_ns = to_ns(q["start"]), to_ns(q["end"])
        if kind == "auctions":
            d = day_of(s_ns).isoformat()
            def closes(sym):
                c = [{"c": "6", "p": 100.04, "s": 5000, "t": d + "T20:00:00.2Z", "x": "P"},
                     {"c": "M", "p": 100.04, "s": 0, "t": d + "T20:00:00.3Z", "x": "P"}]
                if sym == "QQQ" and d == "2026-04-16":          # Nasdaq print exists on this day only
                    c.append({"c": "6", "p": 100.03, "s": 7000, "t": d + "T20:00:00.25Z", "x": "Q"})
                return c
            body = {"auctions": {sym: [{"d": d, "o": [{"c": "O", "p": 100.0, "s": 1, "t": d + "T13:30:00.1Z", "x": "Q"}],
                                        "c": closes(sym)}]
                                 for sym in q["symbols"].split(",")}, "next_page_token": None}
            return 200, {}, json.dumps(body).encode()
        rows = {}
        for sym in q["symbols"].split(","):
            if kind == "trades":
                rows[sym] = gen_trades(sym, s_ns, e_ns)
            elif kind == "quotes":
                rows[sym] = gen_quotes(s_ns, e_ns)
            else:   # bars
                if day_of(s_ns).year == 2015:
                    rows[sym] = []
                elif day_of(s_ns).year == 2016:
                    rows[sym] = [{"t": iso_ns(s_ns + k * sp.NS_MIN), "o": 1, "h": 1, "l": 1, "c": 1, "v": 10, "n": 1,
                                  "vw": 1} for k in range(3)]
                else:
                    rows[sym] = gen_bars(gen_trades(sym, s_ns, e_ns))
        flat = [(sym, r) for sym, lst in rows.items() for r in lst]
        start = int(q["page_token"]) if "page_token" in q else 0
        chunk = flat[start:start + self.PAGE]
        grouped = {}
        for sym, r in chunk:
            grouped.setdefault(sym, []).append(r)
        nxt = str(start + self.PAGE) if start + self.PAGE < len(flat) else None
        body = {kind: grouped if grouped else ({} if kind != "bars" else None), "next_page_token": nxt}
        return 200, {}, json.dumps(body).encode()


def make_client(transport):
    """The same client `run` uses (guarded transport), with fake keys, clock and sleep."""
    fc = FakeClock()
    client = sp.build_client(transport=transport, keys=KEYS, clock=fc.now, sleep=fc.sleep, wallclock=lambda: 1.7e9,
                             rng=random.Random(1))
    client.fc = fc
    return client


class Env:
    """Temp dir with a synthetic top20 file, daily file and selection dir."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.out = self.root / "spike"
        sel = self.root / "selection"
        sel.mkdir()
        syms = ["AAA"] + ["S%02d" % k for k in range(2, 20)] + ["ZZZ"]
        top = pd.DataFrame({"date": pd.Timestamp("2026-04-16"), "rank": range(1, 21), "symbol": syms})
        top.to_parquet(sel / "top20_2026-04-16.parquet", index=False)
        top.to_parquet(sel / "top20_2026-04-17.parquet", index=False)
        rows = []
        for sym, base in (("SPY", 600000), ("QQQ", 500000)):
            for d in ("2024-01-02", "2024-01-03", "2025-04-07", "2026-04-16", "2026-10-12"):
                rows.append((sym, d, 1, 1, 1, 100.0, 1.0, base if d != "2025-04-07" else base * 4, 1.0))
        self.daily = self.root / "daily.parquet"
        pd.DataFrame(rows, columns=["symbol", "date", "o", "h", "l", "c", "v", "n", "vw"]).to_parquet(self.daily, index=False)
        self.full1m = self.root / "full1m"
        self.cfg = sp.Config(out_dir=self.out, top20_path=sel / "top20_2026-04-16.parquet", daily_path=self.daily,
                             selection_dir=sel, full1m_dir=self.full1m)

    def argv(self, cmd, *extra):
        return [cmd, "--out-dir", str(self.out), "--top20", str(self.cfg.top20_path), "--daily", str(self.daily),
                "--selection-dir", str(self.cfg.selection_dir), "--full1m-dir", str(self.full1m), *extra]

    def close(self):
        self.tmp.cleanup()


def run_all(env, transport=None, **kw):
    tr = transport or FakeAlpaca()
    runner = sp.Runner(env.cfg, make_client(tr), out=lambda *_: None, **kw)
    state = runner.run()
    return tr, state


class Base(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.addCleanup(self.env.close)


# ------------------------------------------------------------------------------------- pure functions
class TestTickRule(unittest.TestCase):
    def test_up_down_zero_and_first_trade(self):
        side = sp.tick_rule([10, 10, 11, 11, 10.5, 10.5, 10.5, 10.6])
        # first trade 0; zero tick before any direction 0; up +1; zero tick carries +1; down -1 and carried twice; up +1
        self.assertEqual(list(side), [0, 0, 1, 1, -1, -1, -1, 1])

    def test_single_and_empty(self):
        self.assertEqual(list(sp.tick_rule([5.0])), [0])
        self.assertEqual(list(sp.tick_rule([])), [])


class TestQuoteRule(unittest.TestCase):
    QT = [100, 200]
    BID = [10.00, 10.10]
    ASK = [10.02, 10.12]
    T = [50, 100, 150, 150, 150, 150, 200, 250, 250]
    P = [10.0, 10.0, 10.02, 10.00, 10.01, 10.015, 10.12, 10.12, 10.09]
    D, NQ, BAD, LK, UN = sp.Q_DECIDED, sp.Q_NO_QUOTE, sp.Q_BAD, sp.Q_LOCKED, sp.Q_UNDECIDED

    def test_spec_variant_asof_strictly_before_inside_spread_falls_back(self):
        side, reason, age = sp.quote_rule(self.T, self.P, self.QT, self.BID, self.ASK, "spec")
        self.assertEqual(list(side), [0, 0, 1, -1, 0, 0, 1, 1, -1])
        self.assertEqual(list(reason), [self.NQ, self.NQ, self.D, self.D, self.UN, self.UN, self.D, self.D, self.D])
        # t=50 and t=100: nothing strictly before (a quote at the same instant is NOT used)
        self.assertEqual(list(age), [-1, -1, 50, 50, 50, 50, 100, 50, 50])

    def test_lee_ready_variant_uses_the_midpoint(self):
        side, reason, age = sp.quote_rule(self.T, self.P, self.QT, self.BID, self.ASK, "lee_ready")
        # quote 1 midpoint 10.01: 10.02 buy, 10.00 sell, 10.01 == midpoint -> fallback, 10.015 > midpoint buy;
        # quote 2 midpoint 10.11: 10.12 buy, 10.09 sell
        self.assertEqual(list(side), [0, 0, 1, -1, 0, 1, 1, 1, -1])
        self.assertEqual(list(reason), [self.NQ, self.NQ, self.D, self.D, self.UN, self.D, self.D, self.D, self.D])
        self.assertEqual(list(age), [-1, -1, 50, 50, 50, 50, 100, 50, 50])

    def test_locked_crossed_zero_and_missing_quotes_are_reported_separately(self):
        for variant in sp.QUOTE_VARIANTS:
            # one trade per quote; every quote is the latest strictly before its trade
            side, reason, _ = sp.quote_rule([110, 210, 310, 410], [10.0] * 4, [100, 200, 300, 400],
                                            [10.0, 11.0, 0.0, 10.0], [10.0, 10.5, 10.1, 10.2], variant)
            self.assertEqual(list(reason), [self.LK, self.BAD, self.BAD, self.D])
            self.assertEqual(list(side), [0, 0, 0, -1])         # 4th quote 10.0/10.2: price 10.0 <= bid and < midpoint
            side, reason, age = sp.quote_rule([5], [1.0], [], [], [], variant)
            self.assertEqual((list(side), list(reason), list(age)), ([0], [self.NQ], [-1]))

    def test_unsorted_quotes_and_latest_unusable_quote_is_not_skipped(self):
        # sorted: t=100 ok (10.0/10.1), t=120 crossed (11/10.5), t=150 bid 0
        qt, bid, ask = [150, 100, 120], [0, 10.0, 11.0], [10.0, 10.1, 10.5]
        _, reason, _ = sp.quote_rule([130], [10.0], qt, bid, ask)
        self.assertEqual(list(reason), [self.BAD])            # latest strictly before 130 is the crossed quote
        side, reason, _ = sp.quote_rule([110], [10.0], qt, bid, ask)
        self.assertEqual((list(side), list(reason)), ([-1], [self.D]))      # t=100 quote, price 10.0 <= bid 10.0

    def test_unknown_variant_rejected(self):
        with self.assertRaises(ValueError):
            sp.quote_rule([1], [1.0], [0], [1.0], [2.0], "nope")


class TestConditionFilter(unittest.TestCase):
    def cls(self, rows):
        c = [r[0] for r in rows]
        z = [r[1] for r in rows]
        return sp.classify_conditions(c, z)

    def test_faq_table_is_complete(self):
        self.assertEqual(len(sp.FAQ_TABLE), 38)
        self.assertEqual(len(sp.FAQ_CODES), 31)       # 30 codes + the blank code
        for code in ("M", "Q", "9"):
            self.assertEqual(sp.minute_rule(code, "A")[2], "R")

    def test_single_and_multi_condition_trades_strictest_rule(self):
        fl = self.cls([("@", "C"), ("M", "A"), ("Q", "C"), ("9", "A"), ("I", "A"), ("@,M", "A"), ("F,I", "A"),
                       ("@,F,T,I", "A"), ("", "A"), (" ", "A"), ("6", "A"), ("O", "C"), ("C", "B")])
        self.assertEqual(list(fl["vol_ok"]), [True, False, False, False, True, False, True, True, True, True, True,
                                              True, True])
        self.assertEqual(list(fl["price_ok"]), [True, False, False, False, False, False, False, False, True, True,
                                                True, True, False])
        self.assertEqual(list(fl["auction"]), [False] * 10 + [True, True, False])

    def test_tape_dependent_rule_and_unknown_codes(self):
        fl = self.cls([("B", "A"), ("B", "C"), ("ZZ", "A"), ("@,ZZ", "C")])
        self.assertEqual(list(fl["price_ok"]), [False, True, True, True])       # B: avg price (A/B) vs bunched (C)
        self.assertEqual(list(fl["vol_ok"]), [True, True, True, True])          # unknown code treated as G (A3)
        self.assertEqual(list(fl["unknown"]), ["", "", "ZZ", "ZZ"])

    def test_condition_code_counts(self):
        cnt = sp.condition_code_counts(pd.Series(["@", "@,F", "@,F,T,I", ""]))
        self.assertEqual(dict(cnt), {"@": 3, "F": 2, "T": 1, "I": 1, "(none)": 1})


def trades_df(rows):
    """rows: (t_ns, price, size, conditions, u, tape)."""
    return pd.DataFrame({"symbol": "X", "t_ns": [r[0] for r in rows], "p": [float(r[1]) for r in rows],
                         "s": [r[2] for r in rows], "x": "N", "i": range(len(rows)), "c": [r[3] for r in rows],
                         "z": [r[5] if len(r) > 5 else "A" for r in rows], "u": [r[4] for r in rows]})


S = 10 ** 9
M0 = 1_800_000_000 * S - (1_800_000_000 * S) % sp.NS_MIN        # a minute boundary


class TestUFilterRollupAndBars(unittest.TestCase):
    def setUp(self):
        rows = [(M0 + 5 * S, 10.0, 100, "@", ""), (M0 + 10 * S, 10.1, 50, "@,F", ""),
                (M0 + 20 * S, 10.1, 30, "I", ""), (M0 + 30 * S, 10.2, 7, "@", "canceled"),
                (M0 + 40 * S, 10.2, 3, "@", "corrected"),
                (M0 + 65 * S, 10.0, 70, "@", ""), (M0 + 70 * S, 10.0, 10, "M", "")]
        self.tr = sp.prepare_trades(trades_df(rows))

    def test_u_filtering_and_flags(self):
        self.assertEqual(list(self.tr["u_empty"]), [True, True, True, False, False, True, True])
        self.assertEqual(list(self.tr["vol_ok"]), [True, True, True, True, True, True, False])
        self.assertEqual(list(self.tr["clean"]), [True, True, True, False, False, True, False])
        # tick-eligible: clean and price-updating -> not the odd lot (I)
        self.assertEqual(list(self.tr["tick_elig"]), [True, True, False, False, False, True, False])
        self.assertEqual(list(self.tr["tick_side"]), [0, 1, 0, 0, 0, -1, 0])

    def test_rollup_minutes(self):
        ru = sp.rollup_minutes(self.tr)
        self.assertEqual(len(ru), 2)
        a, b = ru.iloc[0], ru.iloc[1]
        self.assertEqual((a.volume, a.trades, a.buy_vol, a.sell_vol, a.unclassified_vol), (180, 3, 50, 0, 130))
        self.assertEqual((b.volume, b.trades, b.buy_vol, b.sell_vol, b.unclassified_vol), (70, 1, 0, 70, 0))
        self.assertTrue((ru["volume"] == ru["buy_vol"] + ru["sell_vol"] + ru["unclassified_vol"]).all())

    def test_compare_to_bars_three_variants(self):
        # Alpaca-like bars: minute 0 v=190 (100+50+30+7+3) n=5; minute 1 v=70 n=1 (M excluded)
        bars = pd.DataFrame({"t_ns": [M0, M0 + sp.NS_MIN], "v": [190, 70], "n": [5, 1]})
        s, e = M0, M0 + 2 * sp.NS_MIN - 1000
        ii = sp.compare_variant(self.tr, self.tr["vol_ok"].to_numpy(), bars, s, e)
        self.assertEqual((ii["trades_volume"], ii["bars_volume"], ii["minutes_volume_exact"]), (260, 260, 2))
        self.assertEqual(ii["minutes_volume_and_count_exact"], 2)
        self.assertEqual(ii["volume_ratio_vs_bars"], 1.0)
        self.assertEqual(ii["worst_minute"]["diff_shares"], 0)
        i = sp.compare_variant(self.tr, np.ones(7, dtype=bool), bars, s, e)
        self.assertEqual(i["trades_volume"], 270)
        self.assertEqual(i["minutes_volume_exact"], 1)
        self.assertEqual(i["worst_minute"]["diff_shares"], 10)
        self.assertAlmostEqual(i["worst_minute"]["rel_diff"], 10 / 70)
        iii = sp.compare_variant(self.tr, self.tr["clean"].to_numpy(), bars, s, e)
        self.assertEqual(iii["trades_volume"], 250)
        self.assertEqual(iii["worst_minute"]["diff_shares"], -10)
        self.assertEqual(iii["minutes_volume_exact"], 1)
        self.assertAlmostEqual(iii["volume_ratio_vs_bars"], 250 / 260)

    def test_partial_last_minute_is_not_compared(self):
        bars = pd.DataFrame({"t_ns": [M0, M0 + sp.NS_MIN], "v": [190, 70], "n": [5, 1]})
        r = sp.compare_variant(self.tr, self.tr["vol_ok"].to_numpy(), bars, M0, M0 + sp.NS_MIN)   # ends exactly at 2nd minute start
        self.assertEqual(r["minutes_compared"], 1)


class TestComposition(unittest.TestCase):
    def setUp(self):
        rows = [(M0 + 1 * S, 10.0, 100, "@", ""), (M0 + 2 * S, 10.1, 40, "@,F", ""), (M0 + 3 * S, 10.1, 30, "I", ""),
                (M0 + 4 * S, 10.1, 20, "I,@", ""), (M0 + 5 * S, 10.1, 10, "M", ""), (M0 + 6 * S, 10.2, 1000, "6", ""),
                (M0 + 7 * S, 10.2, 7, "ZZ", ""), (M0 + 8 * S, 10.2, 5, "@", "canceled"), (M0 + 9 * S, 10.2, 3, "I", "corrected"),
                (M0 + 10 * S, 10.2, 2, "F,@", "")]
        self.tr = sp.prepare_trades(trades_df(rows))

    def test_rule_classes_first_match_wins(self):
        self.assertEqual(list(self.tr["rule_class"]), ["price+volume", "price+volume", "volume-only", "volume-only",
                                                       "no-update", "auction", "unknown-code", "u-flagged", "u-flagged",
                                                       "price+volume"])

    def test_composition_by_class_and_sorted_condition_tuple(self):
        comp = sp.trade_composition(self.tr)
        self.assertEqual(comp["total_volume"], 1217)
        bc = comp["by_rule_class"]
        self.assertEqual((bc["price+volume"]["volume"], bc["price+volume"]["trades"]), (142, 3))
        self.assertEqual(bc["volume-only"]["volume"], 50)
        self.assertEqual(bc["no-update"]["volume"], 10)
        self.assertEqual(bc["auction"]["volume"], 1000)
        self.assertEqual(bc["unknown-code"]["volume"], 7)
        self.assertEqual(bc["u-flagged"]["volume"], 8)
        self.assertEqual(sum(v["volume"] for v in bc.values()), 1217)
        self.assertAlmostEqual(sum(v["volume_share"] for v in bc.values()), 1.0)
        self.assertAlmostEqual(bc["volume-only"]["volume_share"], 50 / 1217)
        bt = comp["by_condition_tuple"]
        self.assertEqual(bt["@,F"], {"volume": 42, "trades": 2, "volume_share": 42 / 1217})   # "F,@" and "@,F" are one tuple
        self.assertEqual(bt["@,I"]["volume"], 20)                                            # "I,@" sorted
        self.assertEqual(bt["I"]["trades"], 2)
        self.assertEqual(bt["ZZ"]["volume"], 7)

    def test_extended_tick_population_includes_volume_only(self):
        # a4 population: clean + price-updating + not auction; ext: clean + not auction
        self.assertEqual(list(self.tr["tick_elig"]), [True, True, False, False, False, False, True, False, False, True])
        self.assertEqual(list(self.tr["tick_elig_ext"]), [True, True, True, True, False, False, True, False, False, True])
        # ext prices: 10.0, 10.1, 10.1, 10.1, 10.2, 10.2 -> 0, +1, +1(zero tick), +1, +1, +1
        self.assertEqual(list(self.tr["tick_side_ext"][self.tr["tick_elig_ext"]]), [0, 1, 1, 1, 1, 1])


class TestPerMinuteQuoteStats(unittest.TestCase):
    def test_zero_quote_minutes_are_included(self):
        st = sp.per_minute_quote_stats([M0 + 5 * S, M0 + 10 * S, M0 + 200 * S, M0 + 5 * sp.NS_MIN], M0, M0 + 5 * sp.NS_MIN)
        # minutes [2, 0, 0, 1, 0]; the quote exactly at the window end is not in a whole minute of [start, end)
        self.assertEqual(st["minutes"], 5)
        self.assertEqual(st["quotes_counted"], 3)
        self.assertAlmostEqual(st["mean"], 0.6)
        self.assertEqual(st["median"], 0.0)
        self.assertAlmostEqual(st["p90"], 1.6)
        self.assertEqual((st["max"], st["minutes_with_zero_quotes"]), (2, 3))

    def test_empty_and_degenerate(self):
        self.assertEqual(sp.per_minute_quote_stats([], M0, M0 + 2 * sp.NS_MIN)["mean"], 0.0)
        self.assertIsNone(sp.per_minute_quote_stats([], M0, M0 + 30 * S))


class TestTimeConversion(unittest.TestCase):
    def test_est_and_edt_offsets(self):
        self.assertEqual(sp.et_rfc3339(date(2016, 1, 4), "09:30:00"), "2016-01-04T09:30:00-05:00")        # EST
        self.assertEqual(sp.et_rfc3339(date(2026, 4, 16), "09:30:00"), "2026-04-16T09:30:00-04:00")       # EDT
        self.assertEqual(sp.et_rfc3339(date(2026, 4, 16), "16:00:59.999999"), "2026-04-16T16:00:59.999999-04:00")
        self.assertEqual(sp.et_rfc3339(date(2025, 4, 7), "09:30:00"), "2025-04-07T09:30:00-04:00")
        self.assertEqual(sp.et_rfc3339(date(2015, 12, 31), "09:40:00"), "2015-12-31T09:40:00-05:00")
        # day of the DST change (2026-03-08): 09:30 is already EDT; a day later in November it is EST again
        self.assertEqual(sp.et_rfc3339(date(2026, 3, 8), "09:30:00"), "2026-03-08T09:30:00-04:00")
        self.assertEqual(sp.et_rfc3339(date(2026, 11, 2), "09:30:00"), "2026-11-02T09:30:00-05:00")

    def test_same_wall_clock_is_one_hour_apart_in_utc(self):
        est = sp.et_ns(date(2026, 3, 6), "09:30:00")      # Friday before: EST -> 14:30 UTC
        edt = sp.et_ns(date(2026, 3, 9), "09:30:00")      # Monday after: EDT -> 13:30 UTC
        self.assertEqual(est % (86400 * S), (14 * 3600 + 30 * 60) * S)
        self.assertEqual(edt % (86400 * S), (13 * 3600 + 30 * 60) * S)

    def test_parse_mixed_fractional_strings(self):
        ns = sp.parse_ts_ns(["2026-04-16T13:30:00Z", "2026-04-16T13:30:00.086175744Z", "2026-04-16T13:30:01.5Z"])
        self.assertEqual(list(ns - ns[0]), [0, 86175744, 10 ** 9 + 500_000_000 - 0])


# ------------------------------------------------------------------------------------ items / plan
class TestItems(Base):
    def test_sample_matches_the_plan(self):
        items = sp.build_items(self.env.cfg)
        ids = [i.id for i in items]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(sum(i.kind == "conditions" for i in items), 6)
        self.assertEqual(sum(i.kind == "trades" for i in items), 5)
        self.assertEqual(sum(i.kind == "bars" and i.role not in ("history",) for i in items), 6)
        self.assertIn("bars_QQQ_2025-04-07", [i.id for i in items])
        self.assertEqual(sum(i.kind == "quotes" for i in items), 2)
        self.assertEqual(sum(i.kind == "auctions" for i in items), 2)
        for want in ("trades_SPY_2026-04-16", "trades_SPY_2025-04-07", "trades_QQQ_2026-04-16", "trades_AAA_2026-04-16",
                     "trades_ZZZ_2026-04-16", "quotes_SPY_2026-04-16", "quotes_AAA_2026-04-16", "barhist_2016-01-04",
                     "barhist_2015-12-31", "auctions_2025-04-07", "bars_ZZZ_2026-04-16"):
            self.assertIn(want, ids)
        by = {i.id: i for i in items}
        p = by["trades_SPY_2026-04-16"].params
        self.assertEqual((p["start"], p["end"], p["limit"], p["sort"]), (
            "2026-04-16T09:30:00-04:00", "2026-04-16T16:00:59.999999-04:00", 10000, "asc"))
        p = by["trades_AAA_2026-04-16"].params
        self.assertEqual((p["start"], p["end"]), ("2026-04-16T09:30:00-04:00", "2026-04-16T11:30:00-04:00"))
        p = by["quotes_SPY_2026-04-16"].params
        self.assertEqual((p["start"], p["end"]), ("2026-04-16T15:25:00-04:00", "2026-04-16T15:35:00-04:00"))
        p = by["quotes_AAA_2026-04-16"].params
        self.assertEqual((p["start"], p["end"]), ("2026-04-16T09:40:00-04:00", "2026-04-16T09:50:00-04:00"))
        p = by["barhist_2016-01-04"].params
        self.assertEqual((p["start"], p["end"]), ("2016-01-04T09:30:00-05:00", "2016-01-04T09:40:00-05:00"))
        self.assertEqual(by["bars_SPY_2025-04-07"].params["adjustment"], "raw")
        self.assertEqual(by["bars_SPY_2025-04-07"].params["timeframe"], "1Min")
        self.assertEqual(by["trades_SPY_2025-04-07"].est_pages, 240)       # synthetic daily n = 2,400,000

    def test_every_item_is_accepted_by_the_client_allowlist(self):
        for it in sp.build_items(self.env.cfg):
            self.assertIn(it.url, ac.ALLOWED_URLS)
            ac.AlpacaClient._prepare_params(it.url, it.params)              # raises on any disallowed parameter
            self.assertNotIn("feed", it.params)
            self.assertNotIn("asof", it.params)
            self.assertNotEqual(it.url, ac.ASSETS_URL)

    def test_plan_constructs_no_client_and_writes_nothing(self):
        boom = mock.Mock(side_effect=AssertionError("client constructed"))
        buf = []
        with mock.patch.object(sp, "AlpacaClient", boom), mock.patch.object(ac, "load_keys", boom), \
                mock.patch.object(ac, "_urllib_transport", boom):
            self.assertEqual(sp.main(self.env.argv("plan"), out=buf.append), 0)
            self.assertEqual(sp.main(self.env.argv("run", "--dry-run"), out=buf.append), 0)
        boom.assert_not_called()
        text = "\n".join(buf)
        self.assertIn("TOTAL request estimate:", text)
        self.assertIn("trades_SPY_2026-04-16", text)
        self.assertFalse(self.env.out.exists())

    def test_plan_total_matches_the_item_estimates(self):
        text, total = sp.plan_text(self.env.cfg)
        self.assertEqual(total, sum(i.est_pages for i in sp.build_items(self.env.cfg)))
        self.assertIn("TOTAL request estimate: %d" % total, text)


# ------------------------------------------------------------------------------------------ the run
class TestRun(Base):
    def test_full_run_writes_cache_and_results(self):
        tr, state = run_all(self.env)
        self.assertEqual(state["status"], "completed")
        n_items = len(sp.build_items(self.env.cfg))
        self.assertEqual(len(state["items_fetched"]), n_items)
        self.assertEqual(state["requests_this_run"], len(tr.calls))
        metas = sp.load_metas(self.env.out)
        self.assertEqual(len(metas), n_items)
        m = metas["trades_SPY_2026-04-16"]
        self.assertEqual((m["status"], m["kind"]), ("ok", "trades"))
        self.assertGreater(m["pages"], 1)
        self.assertEqual(m["requests"], m["pages"])
        self.assertTrue((self.env.out / m["cached_file"]).is_file())
        df = pd.read_parquet(self.env.out / m["cached_file"])
        self.assertEqual(len(df), m["rows"])
        # the final call of the main entry runs analyze and writes results.json
        res = sp.analyze(self.env.cfg)
        self.assertTrue((self.env.out / "results.json").is_file())
        for q in ("q4", "q5", "q6", "q7", "q8", "q9", "q10"):
            self.assertIn(q, res)
        self.assertEqual(res["q4"]["requests"], m["requests"])
        self.assertGreater(res["q4"]["rollup_rows"], 0)
        self.assertTrue((self.env.out / res["q4"]["rollup_file"]).is_file())

    def test_requests_use_get_with_the_sample_windows(self):
        tr, _ = run_all(self.env)
        first_trades = [u for u in tr.calls if "/v2/stocks/trades" in u and "page_token" not in u]
        self.assertEqual(len(first_trades), 5)
        for u in tr.calls:
            self.assertTrue(u.startswith("https://data.alpaca.markets/v2/stocks/"), u)

    def test_resumable_cached_items_are_not_fetched_again(self):
        tr1, s1 = run_all(self.env)
        self.assertGreater(len(tr1.calls), 20)
        tr2, s2 = run_all(self.env)
        self.assertEqual(tr2.calls, [])
        self.assertEqual(s2["requests_this_run"], 0)
        self.assertEqual(len(s2["items_skipped_cached"]), len(sp.build_items(self.env.cfg)))
        self.assertEqual(s2["items_fetched"], [])
        # delete one item's meta -> only that item is fetched again
        (self.env.out / "trades_QQQ_2026-04-16.meta.json").unlink()
        tr3, s3 = run_all(self.env)
        self.assertEqual(s3["items_fetched"], ["trades_QQQ_2026-04-16"])
        self.assertEqual(set(tr3.kinds()), {"trades"})

    def test_request_cap_constants_and_abort(self):
        self.assertEqual(sp.MAX_REQUESTS, 800)
        self.assertEqual(sp.MAX_SECONDS, 15 * 60)
        cap = 23     # the 16 conditions/history/auction/bars items cost 21 requests; trades_AAA needs 3 pages
        tr, state = run_all(self.env, max_requests=cap)
        self.assertEqual(state["status"], "stopped")
        self.assertEqual(state["stop_kind"], "budget_requests")
        self.assertEqual(len(tr.calls), cap)                        # never one request over the cap
        metas = sp.load_metas(self.env.out)
        self.assertIn("conditions_trade_A", metas)                  # cached items stay
        self.assertIn("bars_SPY_2026-04-16", metas)
        self.assertIn("bars_QQQ_2025-04-07", metas)
        self.assertEqual(len(metas), 16)
        self.assertNotIn("trades_AAA_2026-04-16", metas)            # aborted mid-item (page 3 of 3 not requested)
        self.assertEqual(tr.kinds()[-2:], ["trades", "trades"])
        # a later run with a normal cap resumes and finishes
        tr2, s2 = run_all(self.env)
        self.assertEqual(s2["status"], "completed")
        self.assertEqual(len(s2["items_skipped_cached"]), 16)

    def test_retries_cannot_push_the_request_count_over_the_cap(self):
        tr, state = run_all(self.env, transport=FakeAlpaca(fail={"conditions": 500}), max_requests=3)
        self.assertEqual(len(tr.calls), 3)                          # 6 retries would be allowed by the client
        self.assertEqual((state["status"], state["stop_kind"]), ("stopped", "budget_requests"))
        self.assertEqual(state["requests_this_run"], 3)

    def test_first_429_stops_at_once_without_any_wait(self):
        tr = FakeAlpaca(fail={"trades": 429})
        client = make_client(tr)
        runner = sp.Runner(self.env.cfg, client, out=lambda *_: None)
        state = runner.run()
        self.assertEqual((state["status"], state["stop_kind"]), ("stopped", "unexplained_429"))
        self.assertIn("trades_AAA_2026-04-16", state["stop_reason"])
        self.assertEqual(tr.kinds().count("trades"), 1)             # no retry
        self.assertEqual(client.fc.sleeps, [])                      # and no back-off / rate-limit wait
        self.assertEqual(state["requests_this_run"], len(tr.calls))  # the 429 attempt is counted
        self.assertEqual(state["aborted_item"], {"id": "trades_AAA_2026-04-16", "requests": 1})
        for kind in ("bars", "auctions", "conditions"):
            with self.subTest(kind=kind):
                env = Env()
                self.addCleanup(env.close)
                tr2, st2 = run_all(env, transport=FakeAlpaca(fail={kind: 429}))
                self.assertEqual(st2["stop_kind"], "unexplained_429")
                self.assertEqual(tr2.kinds().count(kind), 1)

    def test_429_is_counted_in_the_reported_status_counts(self):
        tr, state = run_all(self.env, transport=FakeAlpaca(fail={"trades": 429}))
        self.assertEqual(state["http_statuses"].get("429"), 1)
        self.assertEqual(sum(state["http_statuses"].values()), state["requests_this_run"])
        st = json.loads((self.env.out / "run_state.json").read_text(encoding="utf-8"))
        self.assertEqual(st["history"][-1]["http_statuses"]["429"], 1)

    def test_keyboard_interrupt_mid_item_is_accounted_and_resumed(self):
        tr = FakeAlpaca()
        calls = []

        def hook():
            if tr.kinds()[-1] == "trades":
                calls.append(1)
                if len(calls) == 3:                                   # page 3 of trades_AAA
                    raise KeyboardInterrupt
        tr.hook = hook
        runner = sp.Runner(self.env.cfg, make_client(tr), out=lambda *_: None)
        with self.assertRaises(KeyboardInterrupt):
            runner.run()
        st = json.loads((self.env.out / "run_state.json").read_text(encoding="utf-8"))
        h = st["history"][0]
        self.assertEqual(h["status"], "interrupted")
        self.assertEqual(h["stop_kind"], "interrupted")
        self.assertEqual(h["requests"], len(tr.calls))               # guard count, incl. the interrupted attempt
        self.assertEqual(h["aborted_item"], {"id": "trades_AAA_2026-04-16", "requests": 3})
        self.assertEqual(st["cumulative"]["requests"], len(tr.calls))
        self.assertGreaterEqual(h["seconds"], 0)
        self.assertNotIn("trades_AAA_2026-04-16", sp.load_metas(self.env.out))
        tr2, s2 = run_all(self.env)                                  # resume
        self.assertEqual(s2["status"], "completed")
        self.assertEqual(s2["cumulative_requests"], len(tr.calls) + len(tr2.calls))
        m = sp.load_metas(self.env.out)["trades_AAA_2026-04-16"]
        self.assertEqual((m["requests"], m["requests_aborted_earlier"], m["requests_incl_aborted_earlier"]), (3, 3, 6))

    def test_overrun_bound_is_documented_and_reported(self):
        self.assertEqual(sp.OVERRUN_BOUND_S, 120)
        self.assertEqual(sp.CLIENT_TIMEOUT_S, 60)
        run_all(self.env)
        self.assertEqual(sp.analyze(self.env.cfg)["run"]["wall_time_overrun_bound_s"], 120)

    def test_cumulative_accounting_across_invocations(self):
        tr1, s1 = run_all(self.env, max_requests=23)
        self.assertEqual((s1["stop_kind"], s1["requests_this_run"]), ("budget_requests", 23))
        self.assertEqual(s1["aborted_item"], {"id": "trades_AAA_2026-04-16", "requests": 2})
        # invocation 2: the cap is a cumulative total of 30, so only 7 more attempts are allowed
        tr2, s2 = run_all(self.env, max_requests=30)
        self.assertEqual(len(tr2.calls), 7)
        self.assertEqual((s2["stop_kind"], s2["requests_this_run"], s2["cumulative_requests"]),
                         ("budget_requests", 7, 30))
        self.assertEqual(s2["aborted_item"], {"id": "trades_QQQ_2026-04-16", "requests": 1})
        st = json.loads((self.env.out / "run_state.json").read_text(encoding="utf-8"))
        self.assertEqual([h["requests"] for h in st["history"]], [23, 7])
        self.assertEqual(st["cumulative"]["requests"], 30)
        self.assertEqual(st["history"][0]["stop_kind"], "budget_requests")
        metas = sp.load_metas(self.env.out)
        a = metas["trades_AAA_2026-04-16"]                          # finished in invocation 2 after 2 aborted attempts
        self.assertEqual((a["requests"], a["requests_aborted_earlier"], a["requests_incl_aborted_earlier"]), (3, 2, 5))
        # the cumulative cap is used up: a new invocation makes no request at all
        tr3, s3 = run_all(self.env, max_requests=30)
        self.assertEqual(tr3.calls, [])
        self.assertEqual((s3["stop_kind"], s3["cumulative_requests"]), ("budget_requests", 30))
        # invocation 4 with the normal cap finishes; history is appended, never overwritten
        tr4, s4 = run_all(self.env)
        self.assertEqual(s4["status"], "completed")
        st = json.loads((self.env.out / "run_state.json").read_text(encoding="utf-8"))
        self.assertEqual(len(st["history"]), 4)
        self.assertEqual([h["requests"] for h in st["history"][:3]], [23, 7, 0])
        self.assertEqual(st["cumulative"]["requests"], sum(h["requests"] for h in st["history"]))
        self.assertEqual(sp.load_metas(self.env.out)["trades_QQQ_2026-04-16"]["requests_aborted_earlier"], 1)
        res = sp.analyze(self.env.cfg)
        self.assertEqual(len(res["run"]["per_invocation"]), 4)
        self.assertEqual(res["run"]["cumulative_over_all_invocations"]["requests"], st["cumulative"]["requests"])
        self.assertEqual(res["sample_items"]["trades_AAA_2026-04-16"]["requests_incl_aborted_earlier"], 5)

    def test_wall_time_cap_is_cumulative_over_invocations(self):
        def stepping():
            t = [0.0]

            def hook():
                t[0] += 100.0
            return t, FakeAlpaca(hook=hook)
        t1, tr1 = stepping()
        r1 = sp.Runner(self.env.cfg, make_client(tr1), clock=lambda: t1[0], max_seconds=500, out=lambda *_: None)
        s1 = r1.run()
        self.assertEqual(s1["stop_kind"], "budget_time")
        self.assertGreaterEqual(s1["elapsed_s"], 500)
        t2, tr2 = stepping()                                         # a fresh clock: only run time counts
        r2 = sp.Runner(self.env.cfg, make_client(tr2), clock=lambda: t2[0], max_seconds=500, out=lambda *_: None)
        s2 = r2.run()
        self.assertEqual(tr2.calls, [])
        self.assertEqual(s2["stop_kind"], "budget_time")
        self.assertGreaterEqual(s2["cumulative_seconds"], 500)

    def test_wall_time_cap_aborts(self):
        t = [0.0]

        def hook():
            t[0] += 700.0
        tr = FakeAlpaca(hook=hook)
        runner = sp.Runner(self.env.cfg, make_client(tr), clock=lambda: t[0], max_seconds=900, out=lambda *_: None)
        state = runner.run()
        self.assertEqual(state["status"], "stopped")
        self.assertEqual(state["stop_kind"], "budget_time")
        self.assertEqual(len(tr.calls), 2)

    def test_quotes_403_is_not_available_and_run_continues(self):
        tr, state = run_all(self.env, transport=FakeAlpaca(fail={"quotes": 403}))
        self.assertEqual(state["status"], "completed")
        self.assertEqual(sorted(state["items_quotes_not_available"]), ["quotes_AAA_2026-04-16", "quotes_SPY_2026-04-16"])
        m = sp.load_metas(self.env.out)["quotes_SPY_2026-04-16"]
        self.assertEqual((m["status"], m["http_status"]), ("not_available", 403))
        self.assertTrue(sp.is_done(self.env.out, [i for i in sp.build_items(self.env.cfg) if i.id == m["id"]][0]))
        res = sp.analyze(self.env.cfg)
        self.assertEqual(res["q6"]["status"], "NOT AVAILABLE")
        self.assertIn("NOT AVAILABLE", res["q7"]["windows"]["quotes_SPY_2026-04-16"])
        self.assertIsInstance(res["q5"]["trades_SPY_2026-04-16"], dict)       # everything else still measured

    def test_401_on_trades_stops_the_run(self):
        tr, state = run_all(self.env, transport=FakeAlpaca(fail={"trades": 401}))
        self.assertEqual(state["status"], "stopped")
        self.assertEqual(state["stop_kind"], "auth")
        self.assertNotIn("quotes", tr.kinds())
        self.assertEqual(tr.kinds().count("trades"), 1)
        self.assertNotIn("trades_AAA_2026-04-16", sp.load_metas(self.env.out))

    def test_401_or_403_elsewhere_stops_the_run(self):
        for kind, status in (("quotes", 401), ("bars", 403), ("auctions", 403), ("conditions", 401)):
            with self.subTest(kind=kind, status=status):
                env = Env()
                self.addCleanup(env.close)
                tr, state = run_all(env, transport=FakeAlpaca(fail={kind: status}))
                self.assertEqual((state["status"], state["stop_kind"]), ("stopped", "auth"))
                self.assertEqual(state["items_quotes_not_available"], [])

    def test_retries_exhausted_stops_and_reports(self):
        tr, state = run_all(self.env, transport=FakeAlpaca(fail={"trades": 500}))
        self.assertEqual(state["stop_kind"], "retries_exhausted")
        self.assertEqual(tr.kinds().count("trades"), 6)
        self.assertIn("trades_AAA_2026-04-16", state["stop_reason"])

    def test_caps_cannot_be_raised_and_missing_keys_do_not_traceback(self):
        factory = mock.Mock(side_effect=AssertionError("client constructed"))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            sp.main(self.env.argv("run", "--max-requests", "801"), client_factory=factory, out=lambda *_: None)
        factory.assert_not_called()
        buf = []
        rc = sp.main(self.env.argv("run"), client_factory=mock.Mock(side_effect=ac.MissingKeys("missing key(s)")),
                     out=buf.append)
        self.assertEqual(rc, 1)
        self.assertIn("cannot start", buf[0])

    def test_main_run_prints_summary_and_returns_2_when_stopped(self):
        buf = []
        rc = sp.main(self.env.argv("run", "--max-requests", "3"),
                     client_factory=lambda: make_client(FakeAlpaca()), out=buf.append)
        self.assertEqual(rc, 2)
        self.assertIn("==== Phase 1 spike summary ====", "\n".join(buf))
        self.assertIn("request cap reached", "\n".join(buf))
        for line in buf:
            self.assertNotIn(KEYS["ALPACA_API_KEY"], str(line))
            self.assertNotIn(KEYS["ALPACA_SECRET_KEY"], str(line))
        self.assertTrue((self.env.out / "results.json").is_file())          # partial results are still written


class TestConditionsAnalysis(Base):
    def test_unknown_codes_seen_and_live_map_codes_not_in_faq_table(self):
        out = self.env.out
        out.mkdir(parents=True)
        tr = trades_df([(M0 + S, 10.0, 100, "@", ""), (M0 + 2 * S, 10.0, 30, "ZQ", ""), (M0 + 3 * S, 10.0, 5, "I,ZQ", ""),
                        (M0 + 4 * S, 10.0, 7, "ZZ", "")])
        sp.atomic_write_parquet(tr, out / "trades_XYZ_2026-04-16.parquet")
        sp.atomic_write_text(out / "trades_XYZ_2026-04-16.meta.json", json.dumps(
            {"id": "trades_XYZ_2026-04-16", "kind": "trades", "status": "ok", "cached_file": "trades_XYZ_2026-04-16.parquet"}))
        maps = {"A": {"@": "Regular Sale", "ZQ": "Zeta A", "XX": "Live only"}, "B": {"@": "Regular Sale", "XX": "Live only"},
                "C": {"@": "Regular Sale", "ZQ": "Zeta C", "I": "Odd Lot Trade"}}
        for tape, mp in maps.items():
            sp.atomic_write_text(out / ("conditions_trade_%s.json" % tape), json.dumps({"pages": [mp]}))
            sp.atomic_write_text(out / ("conditions_trade_%s.meta.json" % tape), json.dumps(
                {"id": "conditions_trade_%s" % tape, "kind": "conditions", "status": "ok",
                 "cached_file": "conditions_trade_%s.json" % tape}))
        c = sp.analyze_conditions(self.env.cfg, sp.load_metas(out))
        seen = c["trade_codes_seen_in_cached_trades_not_in_faq_table"]
        self.assertEqual(sorted(seen), ["ZQ", "ZZ"])
        self.assertEqual((seen["ZQ"]["trades"], seen["ZQ"]["volume"]), (2, 35))
        self.assertEqual(seen["ZQ"]["live_name_by_tape"], {"A": "Zeta A", "B": None, "C": "Zeta C"})
        self.assertEqual(seen["ZZ"]["live_name_by_tape"], {"A": None, "B": None, "C": None})
        live = c["live_trade_map_codes_not_in_faq_table"]
        self.assertEqual(sorted(live), ["XX", "ZQ"])
        self.assertEqual(live["XX"], {"A": "Live only", "B": "Live only", "C": None})
        self.assertEqual(c["trade_codes_seen_not_in_any_live_map"], ["ZZ"])
        self.assertNotIn("@", c["faq_codes_missing_from_every_cached_live_trade_map"])


# ------------------------------------------------------------------------------ D-Q34 extension / --only
EXT_ITEMS = ["quotes_SPY_2026-04-16", "quotes_AAA_2026-04-16"]        # the synthetic env's rank-1 stock is AAA


def ext_table(requests=300, seconds=1200):
    return {"D-Q34": {"requests": requests, "seconds": seconds, "items": list(EXT_ITEMS), "text": "test"}}


def write_state(env, entries):
    env.out.mkdir(parents=True, exist_ok=True)
    sp.atomic_write_text(env.out / "run_state.json", json.dumps({"history": entries, "cumulative": {}}))


def spent_base(requests=800, seconds=900.0):
    return {"invocation": 1, "extension": None, "requests": requests, "seconds": seconds, "status": "stopped",
            "aborted_item": None}


class TestExtensionAndOnly(Base):
    def test_the_real_extension_table(self):
        e = sp.EXTENSIONS["D-Q34"]
        self.assertEqual((e["requests"], e["seconds"]), (300, 1200))
        self.assertEqual(e["items"], ["quotes_SPY_2026-04-16", "quotes_NEXA_2026-04-16"])
        self.assertEqual(sp.SKIPPED_BY_DECISION, {"trades_SPY_2025-04-07": "D-Q34"})
        self.assertEqual((sp.MAX_REQUESTS, sp.MAX_SECONDS), (800, 900))

    def test_spent_base_caps_and_no_extension_stop_at_once(self):
        write_state(self.env, [spent_base()])
        tr, state = run_all(self.env)
        self.assertEqual(tr.calls, [])
        self.assertEqual((state["status"], state["stop_kind"]), ("stopped", "budget_requests"))
        self.assertIsNone(state["extension"])

    def test_extension_uses_its_own_caps_not_the_spent_base(self):
        write_state(self.env, [spent_base()])
        with mock.patch.dict(sp.EXTENSIONS, ext_table()):
            tr = FakeAlpaca()
            runner = sp.Runner(self.env.cfg, make_client(tr), out=lambda *_: None, extension="D-Q34")
            self.assertEqual((runner.max_requests, runner.max_seconds), (300, 1200))
            self.assertEqual((runner.prior_requests, runner.prior_seconds), (0, 0.0))
            state = runner.run()
        self.assertEqual(state["status"], "completed")
        self.assertEqual(sorted(state["items_fetched"]), sorted(EXT_ITEMS))
        self.assertEqual(set(tr.kinds()), {"quotes"})               # only the extension's items were requested
        self.assertEqual(state["extension"], "D-Q34")
        st = json.loads((self.env.out / "run_state.json").read_text(encoding="utf-8"))
        self.assertEqual([h["extension"] for h in st["history"]], [None, "D-Q34"])
        cum = st["cumulative"]
        self.assertEqual(cum["base"], {"requests": 800, "seconds": 900.0})
        self.assertEqual(cum["by_extension"]["D-Q34"]["requests"], len(tr.calls))
        self.assertEqual(cum["requests"], 800 + len(tr.calls))

    def test_extension_caps_are_enforced_and_reusable_while_budget_remains(self):
        write_state(self.env, [spent_base()])
        with mock.patch.dict(sp.EXTENSIONS, ext_table(requests=10)):
            tr1, s1 = run_all(self.env, extension="D-Q34", max_requests=4)     # lowering a cap is allowed
            self.assertEqual((len(tr1.calls), s1["stop_kind"]), (4, "budget_requests"))
            # second use: 10 - 4 = 6 requests remain under the extension (quotes_SPY needs exactly 6 pages)
            tr2, s2 = run_all(self.env, extension="D-Q34")
            self.assertEqual(len(tr2.calls), 6)
            self.assertEqual((s2["stop_kind"], s2["cumulative_requests"]), ("budget_requests", 800 + 10))
            self.assertEqual(s2["items_fetched"], ["quotes_SPY_2026-04-16"])
            # the extension is used up: no further request, and the base is still spent
            tr3, s3 = run_all(self.env, extension="D-Q34")
            self.assertEqual(tr3.calls, [])
            self.assertEqual(s3["stop_kind"], "budget_requests")
            tr4, s4 = run_all(self.env)
            self.assertEqual(tr4.calls, [])

    def test_extension_prior_seconds_are_counted_per_budget(self):
        write_state(self.env, [spent_base(),
                               {"invocation": 2, "extension": "D-Q34", "requests": 5, "seconds": 1000.0,
                                "status": "stopped", "aborted_item": None}])
        with mock.patch.dict(sp.EXTENSIONS, ext_table()):
            r = sp.Runner(self.env.cfg, make_client(FakeAlpaca()), out=lambda *_: None, extension="D-Q34")
        self.assertEqual((r.prior_requests, r.prior_seconds), (5, 1000.0))
        t = [0.0]

        def hook():
            t[0] += 100.0
        with mock.patch.dict(sp.EXTENSIONS, ext_table()):
            tr = FakeAlpaca(hook=hook)
            state = sp.Runner(self.env.cfg, make_client(tr), clock=lambda: t[0], out=lambda *_: None,
                              extension="D-Q34").run()
        self.assertEqual(state["stop_kind"], "budget_time")          # only 200 s of the 1,200 s remain
        self.assertLessEqual(len(tr.calls), 4)

    def test_429_and_auth_rules_apply_under_an_extension(self):
        write_state(self.env, [spent_base()])
        with mock.patch.dict(sp.EXTENSIONS, ext_table()):
            tr, st = run_all(self.env, transport=FakeAlpaca(fail={"quotes": 429}), extension="D-Q34")
            self.assertEqual((st["stop_kind"], st["http_statuses"].get("429")), ("unexplained_429", 1))
            self.assertEqual(len(tr.calls), 1)
            env2 = Env()
            self.addCleanup(env2.close)
            write_state(env2, [spent_base()])
            tr, st = run_all(env2, transport=FakeAlpaca(fail={"quotes": 401}), extension="D-Q34")
            self.assertEqual(st["stop_kind"], "auth")
            env3 = Env()
            self.addCleanup(env3.close)
            write_state(env3, [spent_base()])
            tr, st = run_all(env3, transport=FakeAlpaca(fail={"quotes": 403}), extension="D-Q34")
            self.assertEqual(st["status"], "completed")              # 403 on quotes = NOT AVAILABLE, as before
            self.assertEqual(sorted(st["items_quotes_not_available"]), sorted(EXT_ITEMS))

    def test_extension_items_subset_is_checked(self):
        factory = mock.Mock(side_effect=AssertionError("client constructed"))
        with mock.patch.dict(sp.EXTENSIONS, ext_table()):
            for only in (["trades_QQQ_2026-04-16"], ["quotes_SPY_2026-04-16", "bars_SPY_2026-04-16"]):
                with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as cm:
                    sp.main(self.env.argv("run", "--extension", "D-Q34", "--only", *only), client_factory=factory,
                            out=lambda *_: None)
                self.assertEqual(cm.exception.code, 2)
                self.assertIn("not items of extension", err.getvalue())
            with self.assertRaises(ValueError):
                sp.Runner(self.env.cfg, make_client(FakeAlpaca()), extension="D-Q34", only=["trades_QQQ_2026-04-16"])
            # a subset, in a chosen order, is accepted
            tr = FakeAlpaca()
            buf = []
            rc = sp.main(self.env.argv("run", "--extension", "D-Q34", "--only", "quotes_AAA_2026-04-16"),
                         client_factory=lambda: make_client(tr), out=buf.append)
            self.assertEqual(rc, 0)
            self.assertEqual(set(tr.kinds()), {"quotes"})
            self.assertEqual(sp.load_metas(self.env.out).keys() - {"quotes_AAA_2026-04-16"}, set())
        factory.assert_not_called()

    def test_extension_cannot_be_set_from_the_cli_and_caps_cannot_be_raised(self):
        factory = mock.Mock(side_effect=AssertionError("client constructed"))
        for argv in (["run", "--extension", "D-Q99"], ["analyze", "--extension", "D-Q34"],
                     ["run", "--extension", "D-Q34", "--max-requests", "301"],
                     ["run", "--extension", "D-Q34", "--max-seconds", "1201"], ["run", "--max-requests", "801"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                sp.main(self.env.argv(*argv), client_factory=factory, out=lambda *_: None)
            self.assertEqual(cm.exception.code, 2)
        factory.assert_not_called()

    def test_only_runs_the_given_ids_in_the_given_order_and_rejects_unknown_ids(self):
        tr = FakeAlpaca()
        buf = []
        rc = sp.main(self.env.argv("run", "--only", "conditions_trade_C", "conditions_trade_A"),
                     client_factory=lambda: make_client(tr), out=buf.append)
        self.assertEqual(rc, 0)
        self.assertEqual([urllib.parse.parse_qs(urllib.parse.urlsplit(u).query)["tape"][0] for u in tr.calls], ["C", "A"])
        self.assertEqual(sorted(sp.load_metas(self.env.out)), ["conditions_trade_A", "conditions_trade_C"])
        factory = mock.Mock(side_effect=AssertionError("client constructed"))
        with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as cm:
            sp.main(self.env.argv("run", "--only", "conditions_trade_A", "nope_item"), client_factory=factory,
                    out=lambda *_: None)
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("nope_item", err.getvalue())
        factory.assert_not_called()

    def test_dry_run_with_extension_constructs_no_client_and_prints_the_budget(self):
        boom = mock.Mock(side_effect=AssertionError("client constructed"))
        buf = []
        with mock.patch.dict(sp.EXTENSIONS, ext_table()), mock.patch.object(sp, "AlpacaClient", boom):
            rc = sp.main(self.env.argv("run", "--only", "quotes_AAA_2026-04-16", "quotes_SPY_2026-04-16",
                                       "--extension", "D-Q34", "--dry-run"), out=buf.append)
        self.assertEqual(rc, 0)
        boom.assert_not_called()
        text = "\n".join(buf)
        self.assertIn("Budget extension D-Q34", text)
        self.assertIn("remaining 300 requests / 1200 s", text)
        self.assertLess(text.index("quotes_AAA_2026-04-16"), text.index("quotes_SPY_2026-04-16"))
        self.assertNotIn("trades_SPY", text)
        self.assertFalse(self.env.out.exists())


class TestAnalysisWithMissingItems(Base):
    def test_analyze_without_the_heavy_day_and_q10_measured_rate(self):
        run_all(self.env)
        heavy = "trades_SPY_2025-04-07"
        for suffix in (".meta.json", ".parquet"):
            (self.env.out / (heavy + suffix)).unlink()
        # give every cached item a known duration: 5 s per page for trades, 1 s for bars, 2 s for quotes
        per = {"trades": 5.0, "bars": 1.0, "quotes": 2.0}
        for mp in self.env.out.glob("*.meta.json"):
            m = json.loads(mp.read_text(encoding="utf-8"))
            if m["kind"] in per:
                m["seconds"] = m["pages"] * per[m["kind"]]
                mp.write_text(json.dumps(m), encoding="utf-8")
        res = sp.analyze(self.env.cfg)
        self.assertEqual(res["not_fetched"], {heavy: "not fetched - skipped by D-Q34"})
        self.assertNotIn(heavy, res["q5"])
        self.assertNotIn(heavy, res["trade_composition"])
        self.assertIsInstance(res["q6"]["windows"]["quotes_SPY_2026-04-16"], dict)
        self.assertIn("a4_population", res["q7"]["windows"]["quotes_SPY_2026-04-16"])
        q10 = res["q10"]
        spp = q10["measured_seconds_per_page_by_endpoint"]
        self.assertEqual([spp[k]["seconds_per_page"] for k in ("trades", "bars", "quotes")], [5.0, 1.0, 2.0])
        spy = q10["trades_SPY_QQQ_2024-01-02_to_2026-10-12"]["SPY"]
        self.assertAlmostEqual(spy["hours_at_measured_rate"], spy["requests"] * 5.0 / 3600)
        self.assertAlmostEqual(spy["hours_at_180_per_min_floor"], spy["requests"] / 180 / 60)
        self.assertGreater(spy["hours_at_measured_rate"], spy["hours_at_180_per_min_floor"])
        sip = q10["trades_stocks_in_play_0930_1130"]
        self.assertAlmostEqual(sip["hours_at_measured_rate"]["mid"], sip["requests"]["mid"] * 5.0 / 3600)
        self.assertAlmostEqual(sip["hours_at_180_per_min"]["mid"], sip["requests"]["mid"] / 180 / 60)
        bars = q10["bars_SPY_QQQ_2016-01-04_to_2026-10-12"]
        self.assertAlmostEqual(bars["A_one_request_per_day"]["hours_at_measured_rate"],
                               bars["A_one_request_per_day"]["requests"] * 1.0 / 3600)
        self.assertIn("measured", q10["formulas"]["hours"])
        h = q10["skipped_heavy_day_trades_SPY_2025-04-07"]
        self.assertEqual(h["status"], "not fetched - skipped by D-Q34")
        self.assertAlmostEqual(h["estimated_seconds_at_measured_rate"], h["estimated_pages"] * 5.0)

    def test_seconds_per_page_and_times_on_synthetic_meta(self):
        metas = {"a": {"kind": "trades", "status": "ok", "pages": 10, "seconds": 50.0},
                 "b": {"kind": "trades", "status": "ok", "pages": 30, "seconds": 100.0},
                 "c": {"kind": "bars", "status": "ok", "pages": 2, "seconds": 3.0},
                 "d": {"kind": "quotes", "status": "not_available", "pages": 0, "seconds": 0.5}}
        spp = sp.seconds_per_page(metas)
        self.assertAlmostEqual(spp["trades"]["seconds_per_page"], 150.0 / 40)
        self.assertAlmostEqual(spp["bars"]["seconds_per_page"], 1.5)
        self.assertIsNone(spp["quotes"]["seconds_per_page"])
        t = sp._times(360, "trades", spp)
        self.assertAlmostEqual(t["hours_at_measured_rate"], 360 * 3.75 / 3600)
        self.assertAlmostEqual(t["hours_at_180_per_min_floor"], 360 / 180 / 60)
        self.assertIsNone(sp._times(10, "quotes", spp)["hours_at_measured_rate"])

    def test_results_show_base_and_extension_usage_separately(self):
        write_state(self.env, [spent_base(800, 900.0),
                               {"invocation": 2, "extension": "D-Q34", "requests": 7, "seconds": 30.0,
                                "status": "stopped", "aborted_item": None}])
        res = sp.analyze(self.env.cfg)
        run = res["run"]
        self.assertEqual(run["base_budget"]["spent"], {"requests": 800, "seconds": 900.0})
        e = run["extensions"]["D-Q34"]
        self.assertEqual((e["spent"]["requests"], e["remaining"]["requests"], e["remaining"]["seconds"]), (7, 293, 1170.0))
        self.assertEqual(e["caps"], {"requests": 300, "seconds": 1200})
        self.assertIn("not fetched", " ".join(res["not_fetched"].values()))


# ------------------------------------------------------------------------------ card P1.10 / D-Q35
REAL_P110_EXCLUDE = sp.P110_EXCLUDE                                 # before any test patches it
P110_SYNTH_EXCLUDE = (("2026-04-16", "AAA"), ("2026-04-16", "ZZZ"))      # keep the synthetic sample off the base ids
C_IDS = {c: ["trades_SPY_%s_s%d" % (d, k) for k in range(1, 5)]
         for c, d in (("c1", "2026-04-13"), ("c2", "2026-04-14"), ("c4", "2026-04-15"))}


class P110Base(Base):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(sp, "P110_EXCLUDE", P110_SYNTH_EXCLUDE)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run35(self, transport=None, **kw):
        tr = transport or FakeAlpaca(latency=0.01)
        client = make_client(tr)
        runner = sp.Runner(self.env.cfg, client, out=lambda *_: None, extension="D-Q35", **kw)
        return tr, client, runner.run()


class TestP110Items(P110Base):
    def test_sample_is_deterministic_and_excludes_the_two_pairs(self):
        sel = Path(self.env.cfg.selection_dir)
        extra = pd.DataFrame({"date": pd.Timestamp("2026-04-16"), "rank": [1, 20], "symbol": ["NEXA", "ORCU"]})
        extra.to_parquet(sel / "top20_2026-04-16.parquet", index=False)         # rank 1 / 20 of the real day
        pairs = sorted(set((d, sym) for d in ("2026-04-16", "2026-04-17")
                           for sym in pd.read_parquet(sel / ("top20_%s.parquet" % d), columns=["symbol"])["symbol"]))
        pairs = sorted((d, sym) for d, sym in pairs if (d, sym) not in (("2026-04-16", "NEXA"), ("2026-04-16", "ORCU")))
        with mock.patch.object(sp, "P110_EXCLUDE", (("2026-04-16", "NEXA"), ("2026-04-16", "ORCU"))):
            a = sp.p110_sip_pairs(sel)
            b = sp.p110_sip_pairs(sel)
        self.assertEqual(a, b)
        sample, npairs, nfiles = a
        self.assertEqual((npairs, nfiles), (len(pairs), 2))
        self.assertEqual(sample, random.Random(20261024).sample(pairs, 10))          # the documented recipe
        self.assertEqual(len(set(sample)), 10)
        for ex in (("2026-04-16", "NEXA"), ("2026-04-16", "ORCU")):
            self.assertNotIn(ex, sample)
            self.assertNotIn(ex, pairs)
        self.assertEqual(sp.P110_SEED, 20261024)
        self.assertEqual(REAL_P110_EXCLUDE, (("2026-04-16", "NEXA"), ("2026-04-16", "ORCU")))

    @unittest.skipUnless((sp.ROOT / "data" / "orbsip" / "selection").is_dir(), "real selection data not present")
    def test_pinned_sample_matches_the_real_selection_files(self):
        with mock.patch.object(sp, "P110_EXCLUDE", (("2026-04-16", "NEXA"), ("2026-04-16", "ORCU"))):
            sample, npairs, nfiles = sp.p110_sip_pairs(sp.ROOT / "data" / "orbsip" / "selection")
        self.assertEqual(sample, [tuple(x) for x in sp.P110_SIP_PINNED])
        self.assertEqual(len(sp.P110_SIP_PINNED), 10)
        self.assertEqual((npairs, nfiles), (13938, 697))

    def test_extension_table_items_windows_and_order(self):
        e = sp.EXTENSIONS["D-Q35"]
        self.assertEqual((e["requests"], e["seconds"]), (300, 1500))
        ids = sp.ext_items("D-Q35", self.env.cfg)
        self.assertEqual(ids[:12], C_IDS["c1"] + C_IDS["c2"] + C_IDS["c4"])
        sample, _, _ = sp.p110_sip_pairs(self.env.cfg.selection_dir)
        self.assertEqual(ids[12:], ["trades_%s_%s" % (sym, d) for d, sym in sample])
        self.assertEqual(len(ids), 22)
        by = {i.id: i for i in sp.build_all_items(self.env.cfg)}
        want = [("09:30:00", "10:59:59.999999"), ("11:00:00", "12:29:59.999999"), ("12:30:00", "13:59:59.999999"),
                ("14:00:00", "16:00:59.999999")]
        for k, (a, b) in enumerate(want, 1):
            p = by["trades_SPY_2026-04-14_s%d" % k].params
            self.assertEqual((p["start"], p["end"], p["limit"], p["sort"]),
                             ("2026-04-14T%s-04:00" % a, "2026-04-14T%s-04:00" % b, 10000, "asc"))
        self.assertEqual([(by[i].group, by[i].concurrency) for i in (C_IDS["c1"][0], C_IDS["c2"][0], C_IDS["c4"][0])],
                         [("c1", 1), ("c2", 2), ("c4", 4)])
        for iid in ids[12:]:
            p = by[iid].params
            self.assertTrue(p["start"].endswith("T09:30:00-04:00") or p["start"].endswith("T09:30:00-05:00"))
            self.assertRegex(p["end"], r"T11:30:00-0[45]:00$")
            self.assertEqual(by[iid].group, "")
        for it in by.values():
            if it.id in ids:
                ac.AlpacaClient._prepare_params(it.url, it.params)         # allowlist: trades only, no extra params
                self.assertEqual(it.url, ac.TRADES_URL)
        # the default sample does not contain them
        self.assertEqual(len(sp.select_items(sp.build_all_items(self.env.cfg))), len(sp.build_items(self.env.cfg)))

    def test_plan_with_extension_prints_the_sample_and_builds_no_client(self):
        boom = mock.Mock(side_effect=AssertionError("client constructed"))
        buf = []
        with mock.patch.object(sp, "AlpacaClient", boom):
            self.assertEqual(sp.main(self.env.argv("plan", "--extension", "D-Q35"), out=buf.append), 0)
            self.assertEqual(sp.main(self.env.argv("run", "--extension", "D-Q35", "--dry-run"), out=buf.append), 0)
        boom.assert_not_called()
        text = "\n".join(buf)
        sample, _, _ = sp.p110_sip_pairs(self.env.cfg.selection_dir)
        for k, (d, sym) in enumerate(sample, 1):
            self.assertIn("%2d. %s  %s" % (k, d, sym), text)
        self.assertIn("random.Random(20261024).sample(pairs, 10)", text)
        self.assertIn("pinned list in the code (P110_SIP_PINNED)", text)
        self.assertIn("[config c4, 4 concurrent connection(s)]", text)
        self.assertIn("extension caps 300 requests / 1500 s", text)
        self.assertFalse(self.env.out.exists())

    def test_only_inside_the_extension(self):
        ids = sp.ext_items("D-Q35", self.env.cfg)
        tr, client, state = self.run35(only=[C_IDS["c2"][3], C_IDS["c2"][0], ids[12]])
        self.assertEqual(state["status"], "completed")
        self.assertEqual(sorted(state["items_fetched"]), sorted([C_IDS["c2"][3], C_IDS["c2"][0], ids[12]]))
        self.assertEqual(state["items_fetched"][-1], ids[12])                 # the SiP item after the 2-slice config
        with self.assertRaises(ValueError):
            sp.Runner(self.env.cfg, make_client(FakeAlpaca()), extension="D-Q35", only=["trades_QQQ_2026-04-16"])


class TestP110Run(P110Base):
    def test_full_extension_run_configs_in_order_with_real_overlap(self):
        tr, client, state = self.run35(FakeAlpaca(latency=0.05))
        self.assertEqual((state["status"], state["extension"]), ("completed", "D-Q35"))
        f = state["items_fetched"]
        self.assertEqual(len(f), 22)
        self.assertEqual(set(f[0:4]), set(C_IDS["c1"]))                        # c1, then c2, then c4, then SiP
        self.assertEqual(set(f[4:8]), set(C_IDS["c2"]))
        self.assertEqual(set(f[8:12]), set(C_IDS["c4"]))
        self.assertEqual(f[12:], [i for i in sp.ext_items("D-Q35", self.env.cfg)[12:]])
        self.assertLessEqual(tr.max_inflight, 4)
        self.assertGreater(tr.max_inflight, 1)
        self.assertEqual(state["max_concurrent_attempts"], tr.max_inflight)
        self.assertEqual(state["requests_this_run"], len(tr.calls))
        res = sp.analyze(self.env.cfg)["p1_10"]
        c = res["configs"]
        self.assertEqual([c[k]["concurrency_configured"] for k in ("c1", "c2", "c4")], [1, 2, 4])
        self.assertEqual(c["c1"]["max_concurrent_observed"], 1)
        self.assertEqual(c["c2"]["max_concurrent_observed"], 2)                # exactly the configured overlap
        self.assertTrue(2 <= c["c4"]["max_concurrent_observed"] <= 4)
        for k in ("c1", "c2", "c4"):
            self.assertTrue(c[k]["items_complete"])
            self.assertEqual(c[k]["pages_ok"], c[k]["pages"])
            self.assertEqual(c[k]["errors"], 0)
            self.assertGreater(c[k]["wall_seconds"], 0)
        # more connections finish the same amount of work faster (the fake adds 30 ms per request)
        self.assertGreater(c["c4"]["pages_per_min"], c["c1"]["pages_per_min"])
        # per item: exact per-thread accounting, raw trades kept (D-Q37)
        for m in sp.load_metas(self.env.out).values():
            self.assertEqual(m["requests"], m["pages"])
            self.assertTrue((self.env.out / m["cached_file"]).is_file())
            self.assertTrue(m["cached_file"].endswith(".parquet"))
        total = sum(m["requests"] for m in sp.load_metas(self.env.out).values())
        self.assertEqual(total, len(tr.calls))

    def test_guard_counts_exactly_under_many_threads(self):
        inner = lambda method, url, headers, timeout: (200, {}, b"x" * 10)
        guard = sp.TransportGuard(inner)
        done = []

        def work():
            n = 0
            for _ in range(50):
                guard("GET", "u", {}, 1)
                n += 1
            done.append((n, guard.thread_counts()))
        threads = [threading.Thread(target=work) for _ in range(16)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(guard.attempts, 800)
        self.assertEqual(len(guard.records), 800)
        self.assertEqual(sum(n for n, _ in done), 800)
        self.assertTrue(all(tc == (50, 500) for _, tc in done))
        self.assertEqual(guard.inflight, 0)
        # with a cap: exactly `cap` attempts get through, every other call is refused with the same halt
        guard = sp.TransportGuard(inner)
        guard.max_attempts = 500
        ok, halted = [], []

        def work2():
            for _ in range(50):
                try:
                    guard("GET", "u", {}, 1)
                    ok.append(1)
                except sp.SpikeHalt as e:
                    halted.append(e.kind)
        threads = [threading.Thread(target=work2) for _ in range(16)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual((len(ok), guard.attempts, len(guard.records)), (500, 500, 500))
        self.assertEqual(len(halted), 300)
        self.assertEqual(set(halted), {"budget_requests"})

    def test_a_429_in_one_thread_stops_every_thread(self):
        clean_tr, _, clean = self.run35(only=C_IDS["c4"])
        clean_calls = len(clean_tr.calls)
        env2 = Env()
        self.addCleanup(env2.close)
        self.env = env2
        tr = FakeAlpaca(latency=0.02, fail_nth={("trades", 3): 429})
        tr2, client, state = self.run35(tr, only=C_IDS["c4"])
        self.assertEqual((state["status"], state["stop_kind"]), ("stopped", "unexplained_429"))
        self.assertEqual(state["http_statuses"].get("429"), 1)
        self.assertEqual(client.spike_guard.halt.kind, "unexplained_429")
        self.assertEqual(state["requests_this_run"], len(tr.calls))
        self.assertLess(len(tr.calls), clean_calls)                          # the other threads stopped asking
        self.assertEqual(client.fc.sleeps, [])                               # no retry / back-off wait either
        metas = sp.load_metas(env2.out)
        for iid, m in metas.items():                                         # whatever was saved is complete
            self.assertEqual(m["requests"], m["pages"])
        self.assertLess(len(metas), 4)
        attempted = sum(m["requests"] for m in metas.values()) + sum(a["requests"] for a in state["aborted_items"])
        self.assertEqual(attempted, len(tr.calls))                           # exact accounting across threads

    def test_cap_reached_mid_configuration_stops_cleanly_with_exact_accounting(self):
        spec = dict(sp.EXTENSIONS["D-Q35"], requests=7)
        with mock.patch.dict(sp.EXTENSIONS, {"D-Q35": spec}):
            tr, client, state = self.run35(FakeAlpaca(latency=0.02), only=C_IDS["c4"])
        self.assertEqual((state["status"], state["stop_kind"]), ("stopped", "budget_requests"))
        self.assertEqual(len(tr.calls), 7)                                   # never one over the cap
        self.assertEqual(state["requests_this_run"], 7)
        self.assertEqual(client.spike_guard.attempts, 7)
        metas = sp.load_metas(self.env.out)
        attempted = sum(m["requests"] for m in metas.values()) + sum(a["requests"] for a in state["aborted_items"])
        self.assertEqual(attempted, 7)
        self.assertLess(len(metas), 4)
        for m in metas.values():
            self.assertEqual(m["requests"], m["pages"])                       # saved items are complete
        st = json.loads((self.env.out / "run_state.json").read_text(encoding="utf-8"))
        self.assertEqual(st["cumulative"]["by_extension"]["D-Q35"]["requests"], 7)

    def test_worker_baseexception_stops_the_run_and_the_other_threads(self):
        calls = []

        def hook():
            calls.append(1)
            if len(calls) == 3:
                raise SystemExit
        tr = FakeAlpaca(latency=0.02, hook=hook)
        _, client, state = self.run35(tr, only=C_IDS["c4"])
        self.assertEqual((state["status"], state["stop_kind"]), ("stopped", "interrupted"))
        self.assertEqual(client.spike_guard.halt.kind, "interrupted")
        self.assertEqual(state["requests_this_run"], len(tr.calls))

    def test_config_metrics_on_synthetic_timings(self):
        atts = [{"t0": 0.0, "t1": 2.0, "status": 200, "bytes": 1000}, {"t0": 1.0, "t1": 3.0, "status": 200, "bytes": 3000},
                {"t0": 3.0, "t1": 4.0, "status": 200, "bytes": 2000}, {"t0": 4.0, "t1": 5.0, "status": 500, "bytes": 0}]
        m = sp.config_metrics([{"attempts": atts}])
        self.assertEqual((m["attempts"], m["pages_ok"], m["errors"]), (4, 3, 1))
        self.assertAlmostEqual(m["wall_seconds"], 5.0)
        self.assertAlmostEqual(m["pages_per_min"], 36.0)
        self.assertEqual(m["bytes"], 6000)
        self.assertAlmostEqual(m["mb_per_s"], 6000 / 1e6 / 5.0)
        self.assertEqual(m["page_latency_s"], {"median": 2.0, "p90": 2.0, "max": 2.0})
        self.assertEqual(m["max_concurrent_observed"], 2)
        two = sp.config_metrics([{"attempts": atts}, {"attempts": [{"t0": 0.0, "t1": 1.0, "status": 200, "bytes": 10}]}])
        self.assertAlmostEqual(two["wall_seconds"], 6.0)                      # invocations add up
        self.assertEqual(sp.max_concurrent([{"t0": 0, "t1": 1}, {"t0": 1, "t1": 2}]), 1)    # touching is not overlapping

    def test_sip_items_are_checked_against_the_cached_full1m_bars(self):
        self.run35()
        sample, _, _ = sp.p110_sip_pairs(self.env.cfg.selection_dir)
        d, sym = sample[0]
        day = date.fromisoformat(d)
        trades = gen_trades(sym, sp.et_ns(day, "09:30:00"), sp.et_ns(day, "11:30:00"))
        bars = gen_bars(trades)
        self.env.full1m.mkdir()
        df = pd.DataFrame({"symbol": sym, "t": pd.to_datetime([b["t"] for b in bars], utc=True),
                           "o": 1.0, "h": 1.0, "l": 1.0, "c": 1.0, "v": [float(b["v"]) for b in bars],
                           "n": [float(b["n"]) for b in bars], "vw": 1.0})
        df.to_parquet(self.env.full1m / ("%s.parquet" % d), index=False)
        res = sp.analyze(self.env.cfg)["p1_10"]
        row = [r for r in res["sip_symbol_days"] if (r["date"], r["symbol"]) == (d, sym)][0]
        chk = row["check_vs_full1m"]
        self.assertEqual(chk["ii_faq_volume_rule"]["volume_ratio_vs_bars"], 1.0)           # bars follow the FAQ rule
        self.assertEqual(chk["ii_faq_volume_rule"]["count_ratio_vs_bars"], 1.0)
        self.assertLess(chk["iii_faq_volume_rule_without_u"]["volume_ratio_vs_bars"], 1.0)  # minus the `u` trades
        self.assertGreater(chk["i_all_trades"]["volume_ratio_vs_bars"], 1.0)
        self.assertEqual(chk["ii_faq_volume_rule"]["minutes_volume_exact"], chk["ii_faq_volume_rule"]["minutes_compared"])
        others = [r for r in res["sip_symbol_days"] if (r["date"], r["symbol"]) != (d, sym)]
        self.assertTrue(all(isinstance(r["check_vs_full1m"], str) and r["check_vs_full1m"].startswith("NOT COMPUTED")
                            for r in others))

    def test_s1_estimate_math(self):
        run_all(self.env, only=["trades_AAA_2026-04-16", "trades_ZZZ_2026-04-16"])       # the 2 base stock items
        self.run35()
        for mp in self.env.out.glob("*.meta.json"):
            m = json.loads(mp.read_text(encoding="utf-8"))
            if m["kind"] == "trades":
                m["seconds"] = m["pages"] * 2.0
                mp.write_text(json.dumps(m), encoding="utf-8")

        def cfg_file(name, n_ok, wall):
            att = [{"tag": "x", "thread": 1, "t0": wall * i / n_ok, "t1": wall * i / n_ok + 0.1, "status": 200,
                    "bytes": 100} for i in range(n_ok)]
            att[-1]["t1"] = wall
            doc = {"config": name, "concurrency": 1, "items": [], "invocations": [{"invocation": 1, "attempts": att}]}
            (self.env.out / ("p110_cfg_%s.json" % name)).write_text(json.dumps(doc), encoding="utf-8")
        for name, n_ok in (("c1", 10), ("c2", 20), ("c4", 36)):
            cfg_file(name, n_ok, 60.0)
        est = sp.analyze(self.env.cfg)["p1_10"]["s1_download_estimate"]
        m = sp.load_metas(self.env.out)
        pages = [m[i]["pages"] for i in m if m[i]["kind"] == "trades" and (m[i]["role"] == "p110_sip" or
                                                                        m[i]["role"] in ("sip_rank1", "sip_rank20"))]
        self.assertEqual(len(pages), 12)
        self.assertEqual(est["symbol_days_measured"], 12)
        pp = est["pages_per_symbol_day"]
        self.assertAlmostEqual(pp["mean"], np.mean(pages))
        self.assertAlmostEqual(pp["median"], np.median(pages))
        self.assertAlmostEqual(pp["p90"], np.percentile(pages, 90))
        self.assertEqual(est["selection_symbol_days"], 40)
        self.assertAlmostEqual(est["requests_on_mean"], 40 * np.mean(pages))
        self.assertAlmostEqual(est["sequential_seconds_per_page"], 2.0)
        self.assertAlmostEqual(est["hours_sequential_on_mean"], 40 * np.mean(pages) * 2.0 / 3600)
        self.assertAlmostEqual(est["best_parallel_pages_per_min"], 36.0, places=3)     # best of c1/c2/c4 = 36 ok/60 s
        self.assertAlmostEqual(est["parallel_seconds_per_page"], 60.0 / 36.0, places=3)
        self.assertAlmostEqual(est["hours_parallel_on_mean"], 40 * np.mean(pages) * (60.0 / 36.0) / 3600, places=3)
        self.assertAlmostEqual(est["hours_floor_180_per_min_on_mean"], 40 * np.mean(pages) / 180 / 60)
        # a parallel rate above the 180/min limit is capped at the floor
        cfg_file("c4", 600, 60.0)
        est = sp.analyze(self.env.cfg)["p1_10"]["s1_download_estimate"]
        self.assertAlmostEqual(est["parallel_seconds_per_page"], 60.0 / 180)
        self.assertIn("formulas", est)

    def test_existing_blocks_are_unchanged_by_the_p110_items_and_absent_without_them(self):
        run_all(self.env)
        before = sp.analyze(self.env.cfg)
        self.assertNotIn("p1_10", before)
        self.assertNotIn("D-Q35", before["run"]["extensions"])
        self.run35()
        after = sp.analyze(self.env.cfg)
        self.assertIn("p1_10", after)
        for k in ("q4", "q5", "q6", "q7", "q8", "q9", "q10", "conditions", "trade_composition", "not_fetched",
                  "assumptions"):
            self.assertEqual(json.dumps(before[k], sort_keys=True), json.dumps(after[k], sort_keys=True), k)
        self.assertIn("D-Q35", after["run"]["extensions"])
        self.assertGreater(len(after["sample_items"]), len(before["sample_items"]))


# ------------------------------------------------------------------------------ analysis end to end
class TestAnalysis(Base):
    def setUp(self):
        super().setUp()
        self.tr, self.state = run_all(self.env)
        self.res = sp.analyze(self.env.cfg)

    def test_analyze_makes_no_client_calls_and_reproduces_results(self):
        before = json.loads((self.env.out / "results.json").read_text(encoding="utf-8"))
        (self.env.out / "results.json").unlink()
        boom = mock.Mock(side_effect=AssertionError("client used"))
        buf = []
        with mock.patch.object(sp, "AlpacaClient", boom), mock.patch.object(ac, "load_keys", boom), \
                mock.patch.object(ac, "_urllib_transport", boom):
            self.assertEqual(sp.main(self.env.argv("analyze"), out=buf.append), 0)
        boom.assert_not_called()
        after = json.loads((self.env.out / "results.json").read_text(encoding="utf-8"))
        self.assertEqual(before, after)
        self.assertEqual(self.tr.calls.__len__(), self.state["requests_this_run"])      # no new transport calls

    def test_q5_matches_independent_sums(self):
        iid = "trades_SPY_2026-04-16"
        d = date(2026, 4, 16)
        trades = gen_trades("SPY", sp.et_ns(d, "09:30:00"), sp.et_ns(d, "16:00:59.999999"))
        vi = sum(t["s"] for t in trades)
        vii = sum(t["s"] for t in trades if "M" not in t["c"])
        viii = sum(t["s"] for t in trades if "M" not in t["c"] and "u" not in t)
        v = self.res["q5"][iid]["variants"]
        self.assertEqual(v["i_all_trades"]["trades_volume"], vi)
        self.assertEqual(v["ii_faq_volume_rule"]["trades_volume"], vii)
        self.assertEqual(v["iii_faq_volume_rule_without_u"]["trades_volume"], viii)
        self.assertEqual(v["ii_faq_volume_rule"]["bars_volume"], vii)
        self.assertEqual(v["ii_faq_volume_rule"]["volume_ratio_vs_bars"], 1.0)
        self.assertEqual(v["ii_faq_volume_rule"]["count_ratio_vs_bars"], 1.0)
        nmin = v["ii_faq_volume_rule"]["minutes_compared"]
        self.assertEqual(v["ii_faq_volume_rule"]["minutes_volume_and_count_exact"], nmin)
        self.assertLess(v["iii_faq_volume_rule_without_u"]["volume_ratio_vs_bars"], 1.0)
        self.assertGreater(v["i_all_trades"]["volume_ratio_vs_bars"], 1.0)
        self.assertEqual(v["i_all_trades"]["worst_minute"]["diff_shares"], 10)
        n_u = sum(1 for t in trades if "u" in t)
        self.assertEqual(n_u, 4)
        self.assertEqual(self.res["q5"][iid]["u_counts"], {"(missing)": len(trades) - n_u, "canceled": n_u})
        self.assertEqual(self.res["q5"][iid]["condition_code_counts"]["M"], sum(1 for t in trades if "M" in t["c"]))
        self.assertEqual(self.res["q5"][iid]["unknown_codes_not_in_faq_table"], {})
        # the stock window ends at 11:30:00: the cut minute is not compared
        w = self.res["q5"]["trades_AAA_2026-04-16"]["variants"]["ii_faq_volume_rule"]
        self.assertEqual(w["volume_ratio_vs_bars"], 1.0)

    def test_q4_block(self):
        q4 = self.res["q4"]
        m = sp.load_metas(self.env.out)["trades_SPY_2026-04-16"]
        self.assertEqual((q4["rows"], q4["pages"], q4["raw_mb_parquet"]), (m["rows"], m["pages"], m["cached_mb"]))
        ru = pd.read_parquet(self.env.out / q4["rollup_file"])
        self.assertEqual(int(ru["volume"].sum()), q4["rollup_total_volume"])
        self.assertEqual(q4["rollup_total_volume"], q4["rollup_buy_vol"] + q4["rollup_sell_vol"] + q4["rollup_unclassified_vol"])

    def test_q6_zero_minutes_and_extrapolation(self):
        q6 = self.res["q6"]["windows"]["quotes_SPY_2026-04-16"]
        self.assertEqual(q6["status"], "AVAILABLE")
        self.assertEqual(q6["quotes"], 21)                       # one per 30 s for 10 minutes, both ends inclusive
        pm = q6["quotes_per_minute_all_minutes_incl_zero"]
        self.assertEqual((pm["minutes"], pm["quotes_counted"], pm["minutes_with_zero_quotes"]), (10, 20, 0))
        self.assertEqual((pm["mean"], pm["median"], pm["p90"]), (2.0, 2.0, 2.0))
        self.assertEqual(q6["extrapolated_full_session"]["requests_per_symbol_day"], 1)
        self.assertIn("2025-11-03", q6["quote_size_units_note"])
        self.assertIn("2025-11-03", self.res["q7"]["note"])

    def test_q7_both_quote_rule_variants(self):
        w = self.res["q7"]["windows"]["quotes_SPY_2026-04-16"]["a4_population"]
        # 15:26 anchor: eligible 100.00 x100 (inside spread / at midpoint), 100.02 x50 (buy), 99.99 x70 (sell)
        self.assertEqual(w["eligible_volume"], 220)
        self.assertEqual(w["quote_age_ms"]["median"], 5000.0)
        self.assertEqual(w["quote_condition_counts"], {"R": 21})
        self.assertEqual(sorted(w["quote_rule_variants"]), ["lee_ready", "spec"])
        spec, lr = w["quote_rule_variants"]["spec"], w["quote_rule_variants"]["lee_ready"]
        for v in (spec, lr):
            self.assertEqual((v["volume_both_classify"], v["volume_agree"]), (120, 120))
            self.assertEqual(v["agree_share_of_both_classified_volume"], 1.0)
            self.assertAlmostEqual(v["coverage_both_classify_share_of_population_volume"], 120 / 220)
            self.assertAlmostEqual(v["coverage_both_classify_share_of_window_total_volume"], 120 / 265)
            self.assertEqual(v["decided_by_quote_volume"], 120)
            self.assertEqual(v["fallback_to_tick_volume"], 100)
            self.assertAlmostEqual(v["fallback_share_of_population_volume"], 100 / 220)
            self.assertEqual(v["fallback_to_tick_by_reason"]["no_quote_before_trade"]["volume"], 0)
            self.assertEqual(v["fallback_to_tick_by_reason"]["crossed_or_zero_quote"]["volume"], 0)
            self.assertEqual(v["fallback_to_tick_by_reason"]["locked_quote"]["volume"], 0)
            self.assertEqual(v["hybrid_classified_volume"], 220)             # fallback trades get their tick class
        self.assertEqual(spec["fallback_to_tick_by_reason"]["inside_spread"]["volume"], 100)
        self.assertEqual(lr["fallback_to_tick_by_reason"]["at_midpoint"]["volume"], 100)   # 100.00 == mid of 99.99/100.01
        self.assertIn("inside_spread", spec["fallback_to_tick_by_reason"])
        self.assertNotIn("at_midpoint", spec["fallback_to_tick_by_reason"])
        # stock item: first eligible trade (09:30:05) is outside the 09:40-09:50 window
        w2 = self.res["q7"]["windows"]["quotes_AAA_2026-04-16"]["a4_population"]
        self.assertEqual(w2["eligible_volume"], 220)
        self.assertEqual(w2["quote_rule_variants"]["spec"]["volume_agree"], 120)

    def test_trade_composition_in_results_for_every_trades_item(self):
        comp = self.res["trade_composition"]
        self.assertEqual(sorted(comp), sorted(i for i in self.res["sample_items"] if i.startswith("trades_")))
        d = date(2026, 4, 16)
        trades = gen_trades("SPY", sp.et_ns(d, "09:30:00"), sp.et_ns(d, "16:00:59.999999"))
        c = comp["trades_SPY_2026-04-16"]
        tot = sum(t["s"] for t in trades)
        self.assertEqual(c["total_volume"], tot)
        bc = c["by_rule_class"]
        self.assertEqual(bc["u-flagged"]["volume"], sum(t["s"] for t in trades if "u" in t))
        self.assertEqual(bc["no-update"]["volume"], sum(t["s"] for t in trades if "M" in t["c"]))
        self.assertEqual(bc["volume-only"]["volume"], sum(t["s"] for t in trades if t["c"] == ["I"]))
        self.assertEqual(bc["auction"]["volume"], 1000)
        self.assertEqual(sum(v["volume"] for v in bc.values()), tot)
        self.assertAlmostEqual(bc["volume-only"]["volume_share"], bc["volume-only"]["volume"] / tot)
        self.assertEqual(c["by_condition_tuple"]["@,F"]["volume"], sum(t["s"] for t in trades if t["c"] == ["@", "F"]))
        self.assertEqual(c["by_condition_tuple"]["6"]["trades"], 1)

    def test_q7_extended_population_reported_next_to_a4(self):
        win = self.res["q7"]["windows"]["quotes_SPY_2026-04-16"]
        a, e = win["a4_population"], win["extended_population_incl_volume_only"]
        # window 15:25-15:35 holds one anchor (15:26): 100+50+30+70+10+5 = 265 shares in total
        self.assertEqual(a["window_total_volume"], 265)
        self.assertEqual(a["eligible_volume"], 220)
        self.assertAlmostEqual(a["volume_share_of_window_total"], 220 / 265)
        self.assertEqual(e["population"], "ext")
        self.assertEqual(e["eligible_volume"], 250)                                    # + the odd lot (I) of 30
        self.assertEqual(e["eligible_trades"], 4)
        self.assertAlmostEqual(e["volume_share_of_window_total"], 250 / 265)
        for v in e["quote_rule_variants"].values():
            self.assertEqual(v["volume_both_classify"], 150)                           # 100.02 x50, odd lot 100.02 x30, 99.99 x70
            self.assertEqual(v["volume_agree"], 150)
            self.assertEqual(v["fallback_to_tick_volume"], 100)
        self.assertEqual(win["population_volume_shares"], {"a4_price_updating_only": 220 / 265,
                                                            "extended_incl_volume_only": 250 / 265})

    def test_q8_bar_history(self):
        q8 = self.res["q8"]
        self.assertEqual(q8["by_symbol"]["SPY"]["2015-12-31"]["earliest_bar"], "none")
        self.assertEqual(q8["by_symbol"]["QQQ"]["2016-01-04"]["earliest_bar"], "2016-01-04T09:30:00-05:00")
        self.assertTrue(q8["bars_exist_on_2016_01_04"])

    def test_q9_auction_vs_bar_and_daily(self):
        b = self.res["q9"]["SPY_2026-04-16"]
        self.assertEqual(b["official_close_used"], {"price": 100.04, "condition": "6", "exchange": "P"})
        self.assertEqual((b["listing_exchange"], b["listing_exchange_print_missing"], b["primary_is_fallback"]),
                         ("P", False, False))
        self.assertEqual(b["bar_1559_close"], 100.02)
        self.assertAlmostEqual(b["vs_bar_1559_close"]["diff_usd"], 0.02)
        self.assertAlmostEqual(b["vs_bar_1559_close"]["diff_bps"], 0.02 / 100.02 * 1e4)
        self.assertEqual(b["daily_close_file"], 100.0)
        self.assertAlmostEqual(b["vs_daily_close_file"]["diff_usd"], 0.04)
        self.assertEqual(b["trades_with_closing_conditions_after_1559"]["count"], 2)     # the 6 print and an M at 16:00:10
        self.assertEqual([(x["exchange"], x["condition"]) for x in b["closing_items"]], [("P", "6"), ("P", "M")])
        # QQQ: the Nasdaq print is primary on 2026-04-16 (all exchanges are listed with their own diffs) ...
        q = self.res["q9"]["QQQ_2026-04-16"]
        self.assertEqual(q["official_close_used"], {"price": 100.03, "condition": "6", "exchange": "Q"})
        self.assertEqual([x["exchange"] for x in q["closing_items"]], ["P", "P", "Q"])
        self.assertAlmostEqual(q["closing_items"][2]["vs_bar_1559_close"]["diff_usd"], 100.03 - q["bar_1559_close"])
        # ... and missing on 2025-04-07: flagged, the first condition-6 print is shown as a labelled fallback
        m = self.res["q9"]["QQQ_2025-04-07"]
        self.assertTrue(m["listing_exchange_print_missing"])
        self.assertTrue(m["primary_is_fallback"])
        self.assertEqual(m["official_close_used"]["exchange"], "P")
        self.assertIsInstance(m["bar_1559_close"], float)            # the QQQ 2025-04-07 bars item now exists

    def test_q10_estimates(self):
        q10 = self.res["q10"]
        spy = q10["trades_SPY_QQQ_2024-01-02_to_2026-10-12"]["SPY"]
        self.assertEqual(spy["days_in_range"], 5)
        self.assertGreater(spy["requests"], 0)
        self.assertAlmostEqual(spy["hours_at_180_per_min"], spy["requests"] / 180 / 60)
        sip = q10["trades_stocks_in_play_0930_1130"]
        self.assertEqual(sip["symbol_days"], 40)               # two synthetic selection files x 20
        self.assertEqual(sip["requests"]["mid"], 40 * 3)
        self.assertIn("formulas", q10)
        self.assertIn("bars_SPY_QQQ_2016-01-04_to_2026-10-12", q10)

    def test_pointers_for_q1_q3_and_assumptions(self):
        for q in ("q1", "q2", "q3"):
            self.assertIn(q, self.res)
        self.assertEqual(len(self.res["assumptions"]), 20)
        self.assertTrue(self.res["assumptions"][-1].startswith("A20"))
        a6 = [a for a in self.res["assumptions"] if a.startswith("A6 ")][0]
        self.assertIn("locked quote (bid == ask)", a6)
        self.assertIn("fall back to the tick rule", a6)
        self.assertNotIn("price >= ask -> buy", a6)                  # the old, contradicting wording

    def test_conditions_block_end_to_end(self):
        c = self.res["conditions"]
        self.assertEqual(c["trade_map_tapes_cached"], ["A", "B", "C"])
        self.assertEqual(c["trade_codes_seen_in_cached_trades_not_in_faq_table"], {})
        self.assertEqual(list(c["live_trade_map_codes_not_in_faq_table"]), ["ZQ"])
        self.assertEqual(c["live_trade_map_codes_not_in_faq_table"]["ZQ"]["B"], "Zeta Q (fake live-only)")
        self.assertIn("F", c["faq_codes_missing_from_every_cached_live_trade_map"])
        self.assertEqual(c["trade_codes_seen_not_in_any_live_map"], ["6", "F", "M"])    # seen in trades, absent from the fake map
        self.assertIn("R", c["quote_codes_seen_with_live_names"])

    def test_no_secret_in_any_written_file(self):
        for p in self.env.out.iterdir():
            if p.suffix == ".json":
                txt = p.read_text(encoding="utf-8")
                self.assertNotIn(KEYS["ALPACA_API_KEY"], txt)
                self.assertNotIn(KEYS["ALPACA_SECRET_KEY"], txt)


if __name__ == "__main__":
    unittest.main()
