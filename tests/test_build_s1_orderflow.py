"""Offline tests for tools/build_s1_orderflow.py and ofl/orderflow_io.py (ticket P4.4).

Everything runs on small synthetic days in temporary directories: no real data, no network, no keys.
"""
import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))                      # also inherited by spawned pool workers
import build_s1_orderflow as tool                   # noqa: E402

from ofl import orderflow_io as oio                 # noqa: E402
from ofl.config import ET                           # noqa: E402

DAY = "2024-01-02"          # Tuesday, EST
DAY2 = "2024-01-03"
DAY3 = "2024-01-04"
EARLY = "2024-07-03"        # early close 13:00
SAT = "2024-01-06"          # not a trading day
ENGINE_SHA = "e" * 64


def et_ns(day, h, m, s=0, ns=0):
    d = datetime.fromisoformat(day)
    return int(datetime(d.year, d.month, d.day, h, m, s, tzinfo=ET).timestamp()) * 10 ** 9 + ns


def trade(sym, day, h, m, s, p, size, i, c=" ", z="A", u="", ns=0):
    return {"symbol": sym, "t_ns": et_ns(day, h, m, s, ns), "p": p, "s": size, "x": "D", "i": i, "c": c, "z": z, "u": u}


def bar(sym, day, h, m, price, v):
    ts = pd.Timestamp(datetime.fromisoformat(day).replace(hour=h, minute=m, tzinfo=ET)).tz_convert("UTC")
    return {"symbol": sym, "t": ts, "o": price, "h": price, "l": price, "c": price, "v": float(v), "n": 1.0,
            "vw": price}


def ticks_frame(rows):
    cols = ["symbol", "t_ns", "p", "s", "x", "i", "c", "z", "u"]
    df = pd.DataFrame(rows, columns=cols)
    return df.astype({"t_ns": "int64", "p": "float64", "s": "int64", "i": "int64"})


def bars_frame(rows):
    cols = ["symbol", "t", "o", "h", "l", "c", "v", "n", "vw"]
    df = pd.DataFrame(rows, columns=cols)
    if not len(df):
        df["t"] = pd.to_datetime(df["t"], utc=True)
    return df


def px(m):
    return round(10.0 + 0.01 * m, 2)


def sym_aaa(day):
    """The reference symbol-day. Minute 0: 100@10.00 (first, side 0), 200@10.01 buy, 300@10.00 sell. Minute 1: a
    corrected 50@10.01 (counts in volume, delta 0), a canceled and an incorrect row (dropped). Minute 2 also has a
    no-update (M) print (dropped). Minutes 2..14: one 100-share trade at an ever higher price (a buy). Minute 119
    (11:29:30): 100@10.02 (a sell). 11:30:00: 500@10.03 (outside the window). All bars match the engine volume
    except the bars of 11:30 (v=500, matches but outside) and 15:59 (v=1000, no ticks)."""
    t, b = [], []
    t += [trade("AAA", day, 9, 30, 1, 10.00, 100, 1), trade("AAA", day, 9, 30, 10, 10.01, 200, 2),
          trade("AAA", day, 9, 30, 20, 10.00, 300, 3)]
    b.append(bar("AAA", day, 9, 30, 10.0, 600))
    t += [trade("AAA", day, 9, 31, 5, 10.01, 50, 4, u="corrected"),
          trade("AAA", day, 9, 31, 6, 9.00, 999, 5, u="canceled"),
          trade("AAA", day, 9, 31, 7, 11.00, 777, 6, u="incorrect")]
    b.append(bar("AAA", day, 9, 31, 10.01, 50))
    t.append(trade("AAA", day, 9, 32, 30, 10.00, 40, 7, c="M"))
    for m in range(2, 15):
        t.append(trade("AAA", day, 9, 30 + m, 15, px(m), 100, 100 + m))
        b.append(bar("AAA", day, 9, 30 + m, px(m), 100))
    t.append(trade("AAA", day, 11, 29, 30, 10.02, 100, 300))
    b.append(bar("AAA", day, 11, 29, 10.02, 100))
    t.append(trade("AAA", day, 11, 30, 0, 10.03, 500, 301))
    b.append(bar("AAA", day, 11, 30, 10.03, 500))
    b.append(bar("AAA", day, 15, 59, 10.05, 1000))
    return t, b


def sym_bbb(day):
    """Bars missing at 09:35 (a trade there -> trades_no_bar) and a bar volume that differs at 09:39."""
    t, b = [], []
    for m in range(15):
        t.append(trade("BBB", day, 9, 30 + m, 10, px(m), 100, 1000 + m))
        if m != 5:
            b.append(bar("BBB", day, 9, 30 + m, px(m), 150 if m == 9 else 100))
    return t, b


def sym_ccc(day):
    """No ticks at all, but 15 bars."""
    return [], [bar("CCC", day, 9, 30 + m, 10.0, 100) for m in range(15)]


def sym_ddd(day):
    """Ticks but no bars at all."""
    return [trade("DDD", day, 9, 30, 5, 20.0, 10, 1)], []


class Env:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.ticks, self.full1m, self.sel = (self.root / n for n in ("ticks", "full1m", "sel"))
        for d in (self.ticks, self.full1m, self.sel):
            d.mkdir(parents=True, exist_ok=True)

    def paths(self, name="out", **kw):
        return tool.make_paths(out=self.root / name, ticks_dir=self.ticks, full1m_dir=self.full1m,
                               selection_dir=self.sel, **kw)

    def add_day(self, day, makers=(sym_aaa, sym_bbb, sym_ccc, sym_ddd), top=None, with_bars_file=True):
        t, b = [], []
        for mk in makers:
            tt, bb = mk(day)
            t += tt
            b += bb
        ticks_frame(t).to_parquet(self.ticks / f"{day}.parquet", index=False)
        if with_bars_file:
            bars_frame(b).to_parquet(self.full1m / f"{day}.parquet", index=False)
        syms = top or [("AAA", 5.0), ("BBB", 4.0), ("CCC", 3.0), ("DDD", 2.0)][:len(makers)]
        sel = pd.DataFrame({"date": pd.Timestamp(day), "rank": range(1, len(syms) + 1),
                            "symbol": [s for s, _ in syms], "rvol": [r for _, r in syms]})
        sel.to_parquet(self.sel / f"top20_{day}.parquet", index=False)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def tree_hashes(root: Path):
    return {str(p.relative_to(root)): sha(p) for p in sorted(root.rglob("*.parquet"))}


def silent(*a, **k):
    pass


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.env = Env(Path(self._tmp.name))

    def build(self, paths, days, **kw):
        return tool.run_build(paths, days, kw.pop("engine_sha", ENGINE_SHA), kw.pop("workers", 1),
                              kw.pop("force", False), log=silent)

    def flow(self, paths, level, day, sym):
        return pd.read_parquet(tool.flow_path(paths, level, day, sym))

    def manifest(self, paths):
        return pd.read_parquet(paths.manifest_path).set_index("symbol")


class TestMaskingAndSchema(Base):
    def setUp(self):
        super().setUp()
        self.env.add_day(DAY)
        self.p = self.env.paths()
        self.summary = self.build(self.p, [DAY])

    def test_no_errors_and_four_symbols(self):
        self.assertEqual(self.summary["symbol_day_errors"], 0)
        self.assertEqual(self.summary["manifest_rows"], 4)
        for sym in ("AAA", "BBB", "CCC", "DDD"):
            for lv in ("1min", "5min"):
                self.assertTrue(tool.flow_path(self.p, lv, DAY, sym).exists())

    def test_1min_masking_boundaries(self):
        f = self.flow(self.p, "1min", DAY, "AAA")
        self.assertEqual(len(f), 390)
        cols = [c for c in oio.TRADE_INT_COLS if c in f.columns]
        self.assertEqual(set(cols), set(oio.TRADE_INT_COLS))
        inside, outside = f.iloc[:120], f.iloc[120:]
        for c in cols:
            self.assertFalse(inside[c].isna().any(), c)             # 09:30 .. 11:29 present
            self.assertTrue(outside[c].isna().all(), c)             # 11:30 .. 15:59 missing
        self.assertEqual(f["minute"].iloc[119].strftime("%H:%M"), "11:29")
        self.assertEqual(f["minute"].iloc[120].strftime("%H:%M"), "11:30")
        # the 11:30:00 print (500 shares) is in the engine but must not appear in the file
        self.assertTrue(pd.isna(f["vol_classified"].iloc[120]))
        # bar-derived columns stay outside the window
        self.assertEqual(f["bar_volume"].iloc[120], 500.0)
        self.assertEqual(f["bar_volume"].iloc[389], 1000.0)
        self.assertFalse(f["vwap"].iloc[120:].isna().any())

    def test_5min_masking_boundaries(self):
        f = self.flow(self.p, "5min", DAY, "AAA")
        self.assertEqual(len(f), 78)
        self.assertEqual(f["bucket"].iloc[23].strftime("%H:%M"), "11:25")
        self.assertEqual(f["bucket"].iloc[24].strftime("%H:%M"), "11:30")
        for c in [c for c in oio.TRADE_INT_COLS if c in f.columns] + ["absorption"]:
            self.assertFalse(f[c].iloc[:24].isna().any(), c)
            self.assertTrue(f[c].iloc[24:].isna().all(), c)
        self.assertTrue(f["absorption_ratio"].iloc[24:].isna().all())
        self.assertFalse(f["vwap"].iloc[24:].isna().any())          # bar-derived stays
        self.assertEqual(f["c"].iloc[24], 10.03)                    # OHLC from the 11:30 bar
        self.assertEqual(f["c"].iloc[77], 10.05)                    # and from the 15:59 bar

    def test_schema_is_identical_for_every_symbol_day(self):
        ref1 = self.flow(self.p, "1min", DAY, "AAA").dtypes.astype(str).to_dict()
        ref5 = self.flow(self.p, "5min", DAY, "AAA").dtypes.astype(str).to_dict()
        for c in oio.TRADE_INT_COLS:
            self.assertEqual(ref1[c], "Int64")
        self.assertEqual(ref5["absorption"], "boolean")
        self.assertEqual(ref5["absorption_ratio"], "float64")
        for sym in ("BBB", "CCC", "DDD"):
            self.assertEqual(self.flow(self.p, "1min", DAY, sym).dtypes.astype(str).to_dict(), ref1, sym)
            self.assertEqual(self.flow(self.p, "5min", DAY, sym).dtypes.astype(str).to_dict(), ref5, sym)

    def test_metadata(self):
        md = pq.read_schema(tool.flow_path(self.p, "1min", DAY, "AAA")).metadata
        got = {k.decode(): v.decode() for k, v in md.items() if k.startswith(b"ofl.")}
        self.assertEqual(got["ofl.masked_outside_trade_window"], "true")
        self.assertEqual(got["ofl.trade_window"], "09:30-11:29 (ticks stop at 11:30)")
        self.assertEqual(got["ofl.engine_sha256"], ENGINE_SHA)
        self.assertEqual(got["ofl.symbol"], "AAA")
        self.assertEqual(got["ofl.date"], DAY)
        self.assertEqual(got["ofl.ticks_sha256"], sha(self.env.ticks / f"{DAY}.parquet"))
        self.assertEqual(got["ofl.bars_sha256"], sha(self.env.full1m / f"{DAY}.parquet"))
        self.assertEqual(got["ofl.top20_sha256"], sha(self.env.sel / f"top20_{DAY}.parquet"))
        md5 = pq.read_schema(tool.flow_path(self.p, "5min", DAY, "AAA")).metadata
        self.assertEqual(md5[b"ofl.masked_outside_trade_window"], b"true")

    def test_values_follow_the_engine_rules(self):
        f = self.flow(self.p, "1min", DAY, "AAA")
        m0, m1 = f.iloc[0], f.iloc[1]
        self.assertEqual((m0["buy_volume"], m0["sell_volume"], m0["unclassified_volume"]), (200, 300, 100))
        self.assertEqual(m0["bar_delta"], -100)
        self.assertEqual(m0["n_trades"], 3)
        # D-Q48 / D-Q51: corrected kept in volume with delta 0; canceled / incorrect dropped
        self.assertEqual(m1["vol_classified"], 50)
        self.assertEqual(m1["unclassified_volume"], 50)
        self.assertEqual(m1["bar_delta"], 0)
        self.assertEqual(m1["n_trades"], 1)
        # the corrected 10.01 does not move the tick reference: minute 2 (10.02) is a buy against 10.00
        self.assertEqual(f["buy_volume"].iloc[2], 100)
        self.assertEqual(f["n_trades"].iloc[2], 1)                  # the M print is gone
        self.assertEqual(int(f["cvd"].iloc[14]), 1200)
        self.assertEqual(int(f["cvd"].iloc[119]), 1100)             # 100@10.02 after 10.14 is a sell
        self.assertEqual(int(f["cvd"].iloc[118]), 1200)
        # 5-min roll-up: first bucket sums minutes 0..4
        g = self.flow(self.p, "5min", DAY, "AAA")
        self.assertEqual(int(g["bar_delta"].iloc[0]), -100 + 0 + 100 + 100 + 100)
        self.assertEqual(int(g["cvd"].iloc[0]), 200)

    def test_no_strategy_columns(self):
        banned = ("signal", "entry", "stop", "target", "pnl", "breakout", "or_high", "or_low", "range_high")
        for lv in ("1min", "5min"):
            for c in self.flow(self.p, lv, DAY, "AAA").columns:
                self.assertFalse(any(b in c.lower() for b in banned), c)
        for c in self.manifest(self.p).reset_index().columns:
            self.assertFalse(any(b in c.lower() for b in banned), c)

    def test_no_temporary_files_left(self):
        left = [p for p in self.env.root.rglob("*") if ".tmp" in p.name]
        self.assertEqual(left, [])


class TestManifest(Base):
    def setUp(self):
        super().setUp()
        self.env.add_day(DAY)
        self.p = self.env.paths()
        self.build(self.p, [DAY])
        self.m = self.manifest(self.p)

    def test_columns_and_dtypes(self):
        raw = pd.read_parquet(self.p.manifest_path)
        self.assertEqual(list(raw.columns), list(tool.MANIFEST_COLUMNS))
        self.assertEqual(str(raw["date"].dtype), "datetime64[ns]")
        self.assertEqual(str(raw["or_complete"].dtype), "boolean")
        self.assertEqual(str(raw["n_trades_prepared"].dtype), "Int64")
        self.assertEqual(list(raw["rank"]), [1, 2, 3, 4])

    def test_reference_symbol(self):
        r = self.m.loc["AAA"]
        self.assertEqual(r["date"], pd.Timestamp(DAY))
        self.assertEqual(r["rank"], 1)
        self.assertEqual(r["rvol"], 5.0)
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["n_trades_prepared"], 19)       # 4 + 13 + 1 + 1; canceled, incorrect, M dropped
        self.assertTrue(bool(r["or_complete"]))
        self.assertEqual(r["bars_present"], 18)
        self.assertEqual(r["bars_in_window"], 16)
        self.assertEqual(r["minutes_trades_no_bar"], 0)
        self.assertEqual(r["volume_exact_minutes"], 16)
        self.assertEqual(r["volume_mismatched_minutes"], 0)
        self.assertEqual(r["trade_window_minutes"], 120)
        self.assertEqual(r["ticks_sha256"], sha(self.env.ticks / f"{DAY}.parquet"))
        self.assertEqual(r["bars_sha256"], sha(self.env.full1m / f"{DAY}.parquet"))
        self.assertEqual(r["top20_sha256"], sha(self.env.sel / f"top20_{DAY}.parquet"))
        self.assertEqual(r["engine_sha256"], ENGINE_SHA)

    def test_or_complete_false_and_minute_counters(self):
        r = self.m.loc["BBB"]
        self.assertFalse(bool(r["or_complete"]))             # no bar at 09:35
        self.assertEqual(r["bars_present"], 14)
        self.assertEqual(r["minutes_trades_no_bar"], 1)      # the 09:35 trade
        self.assertEqual(r["volume_mismatched_minutes"], 1)  # 09:39: bar 150 vs trades 100
        self.assertEqual(r["volume_exact_minutes"], 13)
        self.assertEqual(r["status"], "ok")

    def test_zero_trades_and_no_bars(self):
        c = self.m.loc["CCC"]
        self.assertEqual(c["n_trades_prepared"], 0)          # kept and counted (D-Q64 skip is for the consumer)
        self.assertEqual(c["status"], "ok")
        self.assertTrue(bool(c["or_complete"]))
        self.assertEqual((c["volume_exact_minutes"], c["volume_mismatched_minutes"]), (0, 15))
        d = self.m.loc["DDD"]
        self.assertFalse(bool(d["or_complete"]))
        self.assertEqual((d["bars_present"], d["bars_in_window"]), (0, 0))
        self.assertEqual(d["minutes_trades_no_bar"], 1)
        f = self.flow(self.p, "1min", DAY, "DDD")
        self.assertTrue(f["o"].isna().all())

    def test_manifest_rebuilt_from_shards_for_several_days(self):
        self.env.add_day(DAY2, makers=(sym_aaa,))
        self.build(self.p, [DAY2])
        raw = pd.read_parquet(self.p.manifest_path)
        self.assertEqual(len(raw), 5)
        self.assertEqual(list(raw["date"].dt.strftime("%Y-%m-%d")), [DAY] * 4 + [DAY2])


class TestResumeAndDeterminism(Base):
    def setUp(self):
        super().setUp()
        self.env.add_day(DAY)
        self.p = self.env.paths()

    def mtimes(self):
        return {p: p.stat().st_mtime_ns for p in self.p.orderflow_dir.rglob("*.parquet")}

    def test_second_run_skips_everything(self):
        self.build(self.p, [DAY])
        before, mt = tree_hashes(self.p.out_dir), self.mtimes()
        s = self.build(self.p, [DAY])
        self.assertEqual((s["symbol_days_built"], s["symbol_days_skipped"]), (0, 4))
        self.assertEqual(self.mtimes(), mt)
        self.assertEqual(tree_hashes(self.p.out_dir), before)

    def test_changed_source_rebuilds(self):
        self.build(self.p, [DAY])
        t = pd.read_parquet(self.env.ticks / f"{DAY}.parquet")
        extra = ticks_frame([trade("AAA", DAY, 9, 40, 30, 10.5, 70, 9999)])
        pd.concat([t, extra], ignore_index=True).to_parquet(self.env.ticks / f"{DAY}.parquet", index=False)
        s = self.build(self.p, [DAY])
        self.assertEqual((s["symbol_days_built"], s["symbol_days_skipped"]), (4, 0))
        self.assertEqual(self.manifest(self.p).loc["AAA", "n_trades_prepared"], 20)

    def test_changed_engine_hash_rebuilds(self):
        self.build(self.p, [DAY])
        s = self.build(self.p, [DAY], engine_sha="f" * 64)
        self.assertEqual(s["symbol_days_built"], 4)
        self.assertEqual(self.manifest(self.p).loc["AAA", "engine_sha256"], "f" * 64)

    def test_missing_output_file_rebuilds_only_that_symbol(self):
        self.build(self.p, [DAY])
        tool.flow_path(self.p, "5min", DAY, "BBB").unlink()
        s = self.build(self.p, [DAY])
        self.assertEqual((s["symbol_days_built"], s["symbol_days_skipped"]), (1, 3))
        self.assertTrue(tool.flow_path(self.p, "5min", DAY, "BBB").exists())

    def test_force_rebuilds(self):
        self.build(self.p, [DAY])
        s = self.build(self.p, [DAY], force=True)
        self.assertEqual((s["symbol_days_built"], s["symbol_days_skipped"]), (4, 0))

    def test_error_rows_are_retried(self):
        self.env.add_day(SAT, makers=(sym_aaa,))
        s1 = self.build(self.p, [SAT])
        self.assertEqual(s1["symbol_day_errors"], 1)
        s2 = self.build(self.p, [SAT])
        self.assertEqual((s2["symbol_days_built"], s2["symbol_days_skipped"]), (1, 0))

    def test_deterministic_bytes_across_runs_and_dirs(self):
        self.env.add_day(DAY2, makers=(sym_aaa, sym_bbb))
        p2 = self.env.paths("out2")
        self.build(self.p, [DAY, DAY2])
        self.build(p2, [DAY2, DAY])
        a, b = tree_hashes(self.p.out_dir), tree_hashes(p2.out_dir)
        self.assertEqual(a, b)
        self.assertIn("manifest.parquet", a)
        self.assertEqual(len(a), 2 * 6 + 2 + 1)          # 6 symbol-days x 2 levels + 2 shards + manifest

    def test_pool_equals_inline(self):
        self.env.add_day(DAY2, makers=(sym_aaa, sym_bbb))
        self.env.add_day(DAY3, makers=(sym_bbb, sym_ddd))
        p2 = self.env.paths("out_pool")
        self.build(self.p, [DAY, DAY2, DAY3], workers=1)
        self.build(p2, [DAY, DAY2, DAY3], workers=2)
        self.assertEqual(tree_hashes(self.p.out_dir), tree_hashes(p2.out_dir))

    def test_workers_limit(self):
        with self.assertRaises(ValueError):
            self.build(self.p, [DAY], workers=5)
        with self.assertRaises(ValueError):
            self.build(self.p, [DAY], workers=0)


class TestFailurePaths(Base):
    def setUp(self):
        super().setUp()
        self.env.add_day(DAY)
        self.p = self.env.paths()

    def test_selfcheck_failure_becomes_status_and_leaves_no_files(self):
        real = oio.mask_outside_trade_window

        def no_masking(df, level, K, masked):               # a broken writer: forgets D-Q50
            return real(df, level, K, False)

        with mock.patch.object(oio, "mask_outside_trade_window", no_masking):
            s = self.build(self.p, [DAY])
        self.assertEqual(s["symbol_day_errors"], 4)
        m = self.manifest(self.p)
        for sym in m.index:
            self.assertTrue(m.loc[sym, "status"].startswith("AssertionError"), m.loc[sym, "status"])
            self.assertIn("outside the trade window", m.loc[sym, "status"])
            self.assertFalse(tool.flow_path(self.p, "1min", DAY, sym).exists())
            self.assertFalse(tool.flow_path(self.p, "5min", DAY, sym).exists())
        self.assertEqual([p for p in self.env.root.rglob("*") if ".tmp" in p.name], [])
        # the next, healthy run repairs everything
        s2 = self.build(self.p, [DAY])
        self.assertEqual((s2["symbol_day_errors"], s2["symbol_days_built"]), (0, 4))

    def test_write_checked_read_back_failure_keeps_old_file(self):
        of1 = pd.DataFrame({"minute": pd.date_range("2024-01-02 09:30", periods=3, freq="min", tz=ET),
                            "bar_volume": [1.0, 2.0, 3.0], "cvd": [1, 2, 3], "bar_delta": [1, 1, 1]})
        path = self.env.root / "x" / "f.parquet"
        oio.write_checked(of1, "1min", 2, True, path, {"ofl.k": "v"})
        good = path.read_bytes()
        back = pd.read_parquet(path)
        back["cvd"] = back["cvd"].astype("Int64") + 1          # a corrupted read-back
        with mock.patch.object(oio.pd, "read_parquet", return_value=back):
            with self.assertRaises(AssertionError):
                oio.write_checked(of1.assign(cvd=[9, 9, 9]), "1min", 2, True, path, {})
        self.assertEqual(path.read_bytes(), good)
        self.assertEqual([p.name for p in path.parent.iterdir()], ["f.parquet"])

    def test_selfcheck_catches_each_violation(self):
        of1 = pd.DataFrame({"minute": pd.date_range("2024-01-02 09:30", periods=4, freq="min", tz=ET),
                            "o": [1.0, 1.0, 1.0, 1.0], "cvd": [1, 2, 3, 4], "bar_delta": [1, 1, 1, 1]})
        w = oio.mask_outside_trade_window(of1, "1min", 2, True)
        oio.selfcheck_masked(w, of1, "1min", 2, True)
        bad = w.copy()
        bad.loc[3, "cvd"] = 4                                    # value outside the window
        with self.assertRaises(AssertionError):
            oio.selfcheck_masked(bad, of1, "1min", 2, True)
        bad = w.copy()
        bad.loc[0, "cvd"] = 99                                   # in-window value changed
        with self.assertRaises(AssertionError):
            oio.selfcheck_masked(bad, of1, "1min", 2, True)
        bad = w.copy()
        bad.loc[1, "o"] = 2.0                                    # bar-derived column changed
        with self.assertRaises(AssertionError):
            oio.selfcheck_masked(bad, of1, "1min", 2, True)
        with self.assertRaises(AssertionError):                  # wrong dtype
            oio.selfcheck_masked(w.assign(cvd=w["cvd"].astype("float64")), of1, "1min", 2, True)
        with self.assertRaises(AssertionError):                  # in-window value missing
            oio.selfcheck_masked(w.assign(bar_delta=pd.array([pd.NA, 1, pd.NA, pd.NA], dtype="Int64")), of1,
                                 "1min", 2, True)

    def test_non_trading_day_is_an_error_row(self):
        self.env.add_day(SAT, makers=(sym_aaa,))
        s = self.build(self.p, [SAT])
        self.assertEqual(s["symbol_day_errors"], 1)
        r = self.manifest(self.p)
        row = r[r["date"] == pd.Timestamp(SAT)].loc["AAA"]
        self.assertIn("not an NYSE trading day", row["status"])
        self.assertTrue(pd.isna(row["n_trades_prepared"]))
        self.assertFalse(tool.flow_path(self.p, "1min", SAT, "AAA").exists())

    def test_missing_input_file_is_a_day_error_without_rows(self):
        self.env.add_day(DAY2, makers=(sym_aaa,))
        (self.env.full1m / f"{DAY2}.parquet").unlink()
        s = self.build(self.p, [DAY, DAY2])
        self.assertIn(DAY2, s["day_errors"])
        self.assertIn("missing input file", s["day_errors"][DAY2])
        self.assertEqual(s["manifest_rows"], 4)                  # DAY is intact
        self.assertFalse((self.p.parts_dir / f"{DAY2}.parquet").exists())

    def test_unexpected_u_value_is_recorded_not_raised(self):
        t = pd.read_parquet(self.env.ticks / f"{DAY}.parquet")
        t.loc[t["symbol"] == "BBB", "u"] = "weird"
        t.to_parquet(self.env.ticks / f"{DAY}.parquet", index=False)
        s = self.build(self.p, [DAY])
        m = self.manifest(self.p)
        self.assertEqual(s["symbol_day_errors"], 1)
        self.assertIn("unexpected `u`", m.loc["BBB", "status"])
        self.assertEqual(m.loc["AAA", "status"], "ok")


def _per_minute(sym, day, minutes, bar_v=None, missing_bar=()):
    t, b = [], []
    for m in minutes:
        t.append(trade(sym, day, 9 + (30 + m) // 60, (30 + m) % 60, 10, px(m), 100, 2000 + m))
        if m not in missing_bar:
            b.append(bar(sym, day, 9 + (30 + m) // 60, (30 + m) % 60, px(m), (bar_v or {}).get(m, 100)))
    return t, b


class TestOrBoundaryAndMismatchDirection(Base):
    def test_or_complete_boundary_and_mismatch_both_directions(self):
        makers = (lambda d: _per_minute("LAST", d, range(20), missing_bar=(14,)),       # 09:44 missing -> False
                  lambda d: _per_minute("NEXT", d, range(20), missing_bar=(15,)),       # 09:45 missing -> True
                  lambda d: _per_minute("LESS", d, range(20), bar_v={3: 80}),           # engine > bar
                  lambda d: _per_minute("MORE", d, range(20), bar_v={3: 130}))          # engine < bar
        self.env.add_day(DAY, makers=makers,
                         top=[("LAST", 4.0), ("NEXT", 3.0), ("LESS", 2.0), ("MORE", 1.5)])
        p = self.env.paths()
        self.build(p, [DAY])
        m = self.manifest(p)
        self.assertFalse(bool(m.loc["LAST", "or_complete"]))
        self.assertTrue(bool(m.loc["NEXT", "or_complete"]))
        self.assertEqual(m.loc["NEXT", "minutes_trades_no_bar"], 1)
        self.assertEqual((m.loc["LESS", "volume_mismatched_minutes"], m.loc["LESS", "volume_exact_minutes"]), (1, 19))
        self.assertEqual((m.loc["MORE", "volume_mismatched_minutes"], m.loc["MORE", "volume_exact_minutes"]), (1, 19))


class TestEarlyCloseAndDays(Base):
    def test_early_close_day_keeps_the_same_window(self):
        self.env.add_day(EARLY, makers=(sym_aaa,))
        p = self.env.paths()
        s = self.build(p, [EARLY])
        self.assertEqual(s["symbol_day_errors"], 0)
        f1, f5 = self.flow(p, "1min", EARLY, "AAA"), self.flow(p, "5min", EARLY, "AAA")
        self.assertEqual((len(f1), len(f5)), (210, 42))          # 09:30 .. 12:59
        self.assertTrue(f1["cvd"].iloc[:120].notna().all())
        self.assertTrue(f1["cvd"].iloc[120:].isna().all())
        self.assertTrue(f5["cvd"].iloc[:24].notna().all())
        self.assertTrue(f5["cvd"].iloc[24:].isna().all())
        self.assertEqual(self.manifest(p).loc["AAA", "trade_window_minutes"], 120)

    def test_day_selection(self):
        for d in (DAY, DAY2, DAY3):
            self.env.add_day(d, makers=(sym_aaa,))
        p = self.env.paths()
        self.assertEqual(tool.list_days(p), [DAY, DAY2, DAY3])
        self.assertEqual(tool.select_days(p, None, DAY2, None), [DAY2, DAY3])
        self.assertEqual(tool.select_days(p, None, None, DAY2), [DAY, DAY2])
        self.assertEqual(tool.select_days(p, [DAY3, DAY], None, None), [DAY, DAY3])
        with self.assertRaises(SystemExit):
            tool.select_days(p, ["2024-02-01"], None, None)


class TestQaAndCli(Base):
    def setUp(self):
        super().setUp()
        self.env.add_day(DAY)
        self.env.add_day(SAT, makers=(sym_aaa,))
        self.p = self.env.paths()
        self.build(self.p, [DAY, SAT])

    def test_qa_summary(self):
        q = tool.run_qa(self.p)
        self.assertTrue((self.p.out_dir / "build_qa.json").exists())
        self.assertEqual(json.loads((self.p.out_dir / "build_qa.json").read_text())["manifest_rows"], 5)
        c = q["counts"]
        self.assertEqual((c["symbol_days"], c["ok"], c["error"]), (5, 4, 1))
        self.assertEqual(c["days_in_manifest"], 2)
        self.assertEqual(c["days_with_tick_file"], 2)
        self.assertEqual(c["zero_trade_symbol_days"], 1)                     # CCC
        self.assertEqual(c["missing_output_files_n"], 0)
        self.assertEqual(c["days_not_20_rows"], {DAY: 4, SAT: 1})
        self.assertEqual(q["or_complete"], {"true": 2, "false": 2})          # AAA, CCC / BBB, DDD
        v = q["volume_vs_bars_minutes_0930_1129"]
        self.assertEqual((v["exact"], v["mismatched"]), (16 + 13, 1 + 15))
        self.assertEqual(v["symbol_days_with_mismatch"], 2)                  # BBB, CCC
        self.assertEqual(v["minutes_trades_no_bar"], 2)                      # BBB, DDD
        self.assertFalse(v["matches_tick_qa_reference"])
        self.assertEqual(q["errors_n"], 1)
        self.assertEqual(q["errors"][0]["symbol"], "AAA")
        self.assertEqual(q["errors"][0]["date"], SAT)

    def test_qa_detects_missing_output_file(self):
        tool.flow_path(self.p, "1min", DAY, "CCC").unlink()
        q = tool.run_qa(self.p)
        self.assertEqual(q["counts"]["missing_output_files_n"], 1)
        self.assertEqual(q["counts"]["missing_output_files_for_ok_rows"], ["1min/%s/CCC" % DAY])

    def test_qa_without_manifest_fails(self):
        with self.assertRaises(SystemExit):
            tool.run_qa(self.env.paths("nothing_here"))

    def test_cli_build_and_qa(self):
        out = self.env.root / "cli_out"
        argv = ["--out", str(out), "--ticks-dir", str(self.env.ticks), "--full1m-dir", str(self.env.full1m),
                "--selection-dir", str(self.env.sel)]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = tool.main(["build", "--days", DAY, "--workers", "1"] + argv)
            rc_qa = tool.main(["qa"] + argv)
        self.assertEqual((rc, rc_qa), (0, 0))
        self.assertTrue((out / "orderflow" / "1min" / DAY / "AAA.parquet").exists())
        self.assertTrue((out / "build_qa.json").exists())
        self.assertTrue((out / "build_timings.json").exists())
        # separate flow directory
        out2, flow2 = self.env.root / "o2", self.env.root / "flowdir"
        with contextlib.redirect_stdout(io.StringIO()):
            tool.main(["build", "--days", DAY, "--workers", "1", "--orderflow-dir", str(flow2),
                       "--out", str(out2), "--ticks-dir", str(self.env.ticks), "--full1m-dir",
                       str(self.env.full1m), "--selection-dir", str(self.env.sel)])
        self.assertTrue((flow2 / "5min" / DAY / "BBB.parquet").exists())
        self.assertFalse((out2 / "orderflow").exists())

    def test_cli_returns_1_on_errors(self):
        argv = ["--out", str(self.env.root / "cli_err"), "--ticks-dir", str(self.env.ticks), "--full1m-dir",
                str(self.env.full1m), "--selection-dir", str(self.env.sel)]
        with contextlib.redirect_stdout(io.StringIO()):
            rc = tool.main(["build", "--days", SAT, "--workers", "1"] + argv)
        self.assertEqual(rc, 1)


class TestIoCopiesMatchOriginals(unittest.TestCase):
    """orderflow_io's D-Q50 helpers are copies of tools/validate_engine.py; same answers on constructed frames."""

    def setUp(self):
        try:
            import validate_engine as ve
        except Exception as e:                                # pragma: no cover
            self.skipTest("tools/validate_engine.py not importable: %r" % (e,))
        self.ve = ve

    def frame(self, n):
        d = {"minute": pd.date_range("2024-01-02 09:30", periods=n, freq="min", tz=ET),
             "o": np.linspace(1, 2, n), "vwap": np.linspace(1, 2, n)}
        for c in oio.TRADE_INT_COLS:
            d[c] = np.arange(n, dtype="int64")
        return pd.DataFrame(d)

    def test_constants_flags_and_masking(self):
        self.assertEqual(oio.TRADE_INT_COLS, self.ve.TRADE_INT_COLS)
        self.assertEqual(oio.TRADE_FLOAT_COLS, self.ve.TRADE_FLOAT_COLS)
        self.assertEqual(oio.TRADE_BOOL_COLS, self.ve.TRADE_BOOL_COLS)
        for level, n in (("1min", 390), ("5min", 78)):
            for k in (120, 210, 7):
                self.assertTrue(np.array_equal(oio.inside_window_flags(n, level, k),
                                               self.ve.inside_window_flags(n, level, k)))
        df = self.frame(390)
        a, b = oio.mask_outside_trade_window(df, "1min", 120, True), self.ve.mask_outside_trade_window(df, "1min", 120, True)
        pd.testing.assert_frame_equal(a, b)
        self.assertEqual(oio.selfcheck_masked(a, df, "1min", 120, True), self.ve.selfcheck_masked(b, df, "1min", 120, True))
        self.assertEqual(oio.sha256_file(Path(__file__)), self.ve.sha256_file(Path(__file__)))

    def test_masking_does_not_modify_input(self):
        df = self.frame(390)
        keep = df.copy()
        oio.mask_outside_trade_window(df, "1min", 120, True)
        pd.testing.assert_frame_equal(df, keep)

    def test_unmasked_mode(self):
        df = self.frame(10)
        w = oio.mask_outside_trade_window(df, "1min", 3, False)
        self.assertFalse(w["cvd"].isna().any())
        oio.selfcheck_masked(w, df, "1min", 3, False)


if __name__ == "__main__":
    unittest.main()
