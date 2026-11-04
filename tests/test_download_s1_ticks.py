"""Offline tests for tools/download_s1_ticks.py (ticket P4.1). No network, no keys, no real data directory: the Alpaca
client is always built with a fake transport (with latency) and fake keys, and everything is written to a temporary
directory."""
import contextlib
import importlib.util
import io
import json
import random
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from ofl import alpaca_client as ac
from ofl.calendar_nyse import load_calendar
from ofl.config import ET

_SPEC = importlib.util.spec_from_file_location(
    "download_s1_ticks", Path(__file__).resolve().parents[1] / "tools" / "download_s1_ticks.py")
dl = importlib.util.module_from_spec(_SPEC)
sys.modules["download_s1_ticks"] = dl                   # dataclasses looks the module up by name
_SPEC.loader.exec_module(dl)

KEYS = {"ALPACA_API_KEY": "PKTESTFAKEKEY0005", "ALPACA_SECRET_KEY": "SECRETFAKE0000000006"}
CAL = load_calendar()
WALL = datetime(2026, 10, 30, 12, 0, tzinfo=timezone.utc)
# five trading days: January days are EST (-05:00), the March days are EDT (-04:00, DST began 2024-03-10)
DAYS = [date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4), date(2024, 3, 11), date(2024, 3, 12)]
SYMS = {d: ("AAA", "BBB", "CCC") for d in DAYS}


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t


def et_ns(d, h, m, s=0):
    return int(datetime(d.year, d.month, d.day, h, m, s, tzinfo=ET).timestamp()) * 10 ** 9


def iso_z(ns):
    sec, frac = divmod(int(ns), 10 ** 9)
    return datetime.fromtimestamp(sec, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + ".%09dZ" % frac


def resp(status, msg="x"):
    return status, {}, json.dumps({"message": msg}).encode()


class FakeTicks:
    """Fake transport for the trades endpoint with latency. For each requested symbol (API order: sorted by symbol)
    `counts[day][symbol]` trades (default 25), 10 s apart from 09:30:00 ET, `page_size` rows per page. `script` maps a
    1-based call number to a raw (status, headers, body) tuple or an exception to raise."""

    def __init__(self, counts=None, page_size=40, latency=0.02, script=None, default=25, clock=None, step=0.0):
        self.counts, self.page_size, self.latency = counts or {}, page_size, latency
        self.script, self.default, self.clock, self.step = script or {}, default, clock, step
        self.calls = []
        self._lock = threading.Lock()
        self.inflight = 0
        self.max_inflight = 0

    def queries(self):
        return [{k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(c).query).items()}
                for c in self.calls]

    def trades_of(self, day_iso, sym, n):
        d = date.fromisoformat(day_iso)
        base = et_ns(d, 9, 30)
        idx = ["AAA", "BBB", "CCC", "DDD"].index(sym) if sym in ("AAA", "BBB", "CCC", "DDD") else 9
        return [{"t": iso_z(base + k * 10 * 10 ** 9), "x": "Q", "p": round(10 + 0.01 * (k % 5), 2), "s": 100,
                 "c": [" "], "i": 1000 * (idx + 1) + k, "z": "C"} for k in range(n)]

    def __call__(self, method, url, headers, timeout):
        assert method == "GET"
        with self._lock:
            self.calls.append(url)
            n = len(self.calls)
            self.inflight += 1
            self.max_inflight = max(self.max_inflight, self.inflight)
            if self.clock is not None:
                self.clock.t += self.step
        try:
            if self.latency and n not in self.script:               # scripted answers come back at once
                time.sleep(self.latency)
            if n in self.script:
                act = self.script[n]
                if isinstance(act, BaseException):
                    raise act
                return act
            q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}
            assert q["feed"] == "sip" and q["asof"] == "-"
            day = q["start"][:10]
            rows = []
            for s in sorted(q["symbols"].split(",")):
                cnt = self.counts.get(day, {}).get(s, self.default)
                rows += [(s, tr) for tr in self.trades_of(day, s, cnt)]
            off = int(q.get("page_token", 0))
            chunk = rows[off:off + self.page_size]
            trades = {}
            for s, tr in chunk:
                trades.setdefault(s, []).append(tr)
            nxt = str(off + self.page_size) if off + self.page_size < len(rows) else None
            return 200, {}, json.dumps({"trades": trades, "next_page_token": nxt}).encode()
        finally:
            with self._lock:
                self.inflight -= 1


def write_selection(sel_dir, day, symbols):
    Path(sel_dir).mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"date": [pd.Timestamp(day)] * len(symbols), "rank": list(range(1, len(symbols) + 1)),
                  "symbol": list(symbols)}).to_parquet(Path(sel_dir) / ("top20_%s.parquet" % day.isoformat()))


class Env:
    """Temp dirs (selection, 1-min bars, s1 data) + helpers to run the tool against a FakeTicks transport."""

    def __init__(self, test, days=DAYS):
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.sel, self.f1m, self.dir = root / "selection", root / "full1m", root / "s1"
        for d in days:
            write_selection(self.sel, d, SYMS[d])
        self.sleeps = []
        self.lines = []

    def sleep(self, s):
        self.sleeps.append(s)

    def go(self, transport, **kw):
        client_kw = dict(keys=KEYS, sleep=self.sleep, rng=random.Random(1), rate_per_min=100000,
                         wallclock=lambda: 1.7e9)
        kw.setdefault("wallclock", lambda: WALL)
        if "clock" in kw:
            client_kw["clock"] = kw["clock"]
        return dl.run_download(self.dir, self.sel, transport=transport, client_kw=client_kw, out=self.lines.append,
                               **kw)

    def state(self):
        return json.loads((self.dir / "run_state.json").read_text(encoding="utf-8"))

    def meta(self, day):
        return json.loads((self.dir / "ticks" / ("%s.meta.json" % day)).read_text(encoding="utf-8"))

    def files(self):
        return sorted(p.relative_to(self.dir).as_posix() for p in self.dir.rglob("*") if p.is_file())

    def saved(self):
        return [p for p in self.files() if p.endswith(".parquet") or p.endswith(".meta.json")]

    def items(self):
        return dl.build_items(self.sel, CAL)


# ========================================================================================= items / params
class TestItems(unittest.TestCase):
    def test_one_item_per_selection_day_in_range_with_symbols_from_the_file(self):
        env = Env(self)
        write_selection(env.sel, date(2023, 12, 29), ("OLD",))          # before START: ignored
        write_selection(env.sel, date(2026, 10, 13), ("NEW",))          # after END: ignored
        items = env.items()
        self.assertEqual([i.id for i in items], [d.isoformat() for d in DAYS])
        self.assertEqual(items[0].symbols, ("AAA", "BBB", "CCC"))
        self.assertEqual(items[0].params["symbols"], "AAA,BBB,CCC")

    def test_params_window_and_est_edt_offsets(self):
        items = {i.id: i for i in Env(self).items()}
        self.assertEqual(items["2024-01-02"].params, {
            "symbols": "AAA,BBB,CCC", "start": "2024-01-02T09:30:00-05:00", "end": "2024-01-02T11:30:00-05:00",
            "limit": 10000, "sort": "asc"})
        self.assertEqual(items["2024-03-11"].params["start"], "2024-03-11T09:30:00-04:00")
        self.assertEqual(items["2024-03-11"].params["end"], "2024-03-11T11:30:00-04:00")
        self.assertEqual(items["2024-01-02"].start_ns, int(datetime(2024, 1, 2, 14, 30, tzinfo=timezone.utc).timestamp()) * 10 ** 9)
        self.assertEqual(items["2024-03-11"].end_ns, int(datetime(2024, 3, 11, 15, 30, tzinfo=timezone.utc).timestamp()) * 10 ** 9)

    def test_non_trading_day_duplicate_symbols_and_empty_file_raise(self):
        for d in (date(2024, 1, 13), date(2024, 1, 15)):                # Saturday, MLK holiday
            env = Env(self, days=[])
            write_selection(env.sel, d, ("AAA",))
            with self.assertRaises(ValueError):
                env.items()
        env = Env(self, days=[])
        write_selection(env.sel, DAYS[0], ("AAA", "AAA"))
        with self.assertRaises(ValueError):
            env.items()
        env = Env(self, days=[])
        write_selection(env.sel, DAYS[0], ())
        with self.assertRaises(ValueError):
            env.items()

    def test_requests_use_the_trades_endpoint_through_the_client(self):
        env = Env(self)
        tr = FakeTicks(latency=0)
        env.go(tr, only=["2024-03-11"], connections=1)
        q = tr.queries()
        self.assertEqual(q[0]["symbols"], "AAA,BBB,CCC")
        self.assertEqual((q[0]["limit"], q[0]["sort"], q[0]["feed"], q[0]["asof"]), ("10000", "asc", "sip", "-"))
        self.assertEqual((q[0]["start"], q[0]["end"]), ("2024-03-11T09:30:00-04:00", "2024-03-11T11:30:00-04:00"))
        self.assertNotIn("adjustment", q[0])
        self.assertIn("page_token", q[1])
        for c in tr.calls:
            self.assertTrue(c.startswith(ac.TRADES_URL + "?"))


# ======================================================================================== run_config
class TestRunConfig(unittest.TestCase):
    def test_created_once_reused_and_conflicts_raise(self):
        env = Env(self)
        items = env.items()
        cfg = dl.ensure_run_config(env.dir, items, lambda: WALL)
        self.assertEqual((cfg["start"], cfg["end"], cfg["n_items"]), ("2024-01-02", "2026-10-12", 5))
        self.assertEqual(cfg["url"], ac.TRADES_URL)
        self.assertEqual(len(cfg["items_sha256"]), 64)
        path = env.dir / "run_config.json"
        raw = path.read_bytes()
        later = dl.ensure_run_config(env.dir, items, lambda: datetime(2027, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(later, cfg)
        self.assertEqual(path.read_bytes(), raw)
        # the symbol source changed -> conflict, file untouched
        write_selection(env.sel, DAYS[0], ("AAA", "BBB", "ZZZ"))
        with self.assertRaises(dl.ConfigConflict):
            dl.ensure_run_config(env.dir, env.items(), lambda: WALL)
        self.assertEqual(path.read_bytes(), raw)
        write_selection(env.sel, DAYS[0], ("AAA", "BBB", "CCC"))
        for bad in (dict(cfg, start="2024-01-03"), dict(cfg, end="2026-10-13"), dict(cfg, extra=1),
                    dict(cfg, n_items=6), dict(cfg, window_et="x"),
                    {k: v for k, v in cfg.items() if k != "code_sha256"}):
            path.write_text(json.dumps(bad), encoding="utf-8")
            before = path.read_bytes()
            with self.assertRaises(dl.ConfigConflict, msg=str(bad)):
                dl.ensure_run_config(env.dir, env.items(), lambda: WALL)
            self.assertEqual(path.read_bytes(), before)
        path.write_text("nope", encoding="utf-8")
        with self.assertRaises(dl.ConfigConflict):
            dl.ensure_run_config(env.dir, env.items(), lambda: WALL)

    def test_a_different_code_hash_does_not_refuse_but_a_different_items_hash_does(self):
        env = Env(self)
        env.go(FakeTicks(latency=0), max_items=1, connections=1)
        path = env.dir / "run_config.json"
        cfg = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps(dict(cfg, code_sha256="0" * 64)), encoding="utf-8")       # "old code"
        before = path.read_bytes()
        tr = FakeTicks(latency=0)
        self.assertEqual(env.go(tr, max_items=1, connections=1), 0)                     # proceeds
        self.assertEqual(len(tr.calls), 2)
        self.assertEqual(path.read_bytes(), before)                                      # config never rewritten
        hist = env.state()["history"]
        self.assertEqual(len(hist), 2)
        self.assertEqual([h["code_sha256"] for h in hist], [dl.code_sha256()] * 2)       # code recorded per invocation
        self.assertNotEqual(json.loads(before)["code_sha256"], hist[1]["code_sha256"])
        path.write_text(json.dumps(dict(cfg, items_sha256="f" * 64)), encoding="utf-8")
        tr2 = FakeTicks(latency=0)
        with self.assertRaises(dl.ConfigConflict):
            env.go(tr2)
        self.assertEqual(tr2.calls, [])

    def test_run_refuses_a_conflicting_config_before_any_request(self):
        env = Env(self)
        env.go(FakeTicks(latency=0), max_items=1, connections=1)
        path = env.dir / "run_config.json"
        cfg = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps(dict(cfg, start="2024-01-03")), encoding="utf-8")
        tr = FakeTicks(latency=0)
        with self.assertRaises(dl.ConfigConflict):
            env.go(tr)
        self.assertEqual(tr.calls, [])


# =================================================================================== paging and storage
class TestPagingAndSave(unittest.TestCase):
    def test_paging_across_symbols_columns_dtypes_and_meta(self):
        env = Env(self)
        tr = FakeTicks(latency=0, page_size=40)                  # 75 rows: page 1 = AAA 25 + BBB 15, page 2 = BBB 10 + CCC 25
        self.assertEqual(env.go(tr, only=["2024-01-02"], connections=1), 0)
        self.assertEqual(len(tr.calls), 2)
        df = pd.read_parquet(env.dir / "ticks" / "2024-01-02.parquet")
        self.assertEqual(list(df.columns), ["symbol", "t_ns", "p", "s", "x", "i", "c", "z", "u"])
        self.assertEqual({c: str(df[c].dtype) for c in ("t_ns", "p", "s", "i")},
                         {"t_ns": "int64", "p": "float64", "s": "int64", "i": "int64"})
        self.assertEqual(len(df), 75)
        self.assertEqual(df["symbol"].value_counts().to_dict(), {"AAA": 25, "BBB": 25, "CCC": 25})
        self.assertEqual(int(df["t_ns"].iloc[0]), et_ns(date(2024, 1, 2), 9, 30))
        self.assertTrue((df["c"] == " ").all() and (df["u"] == "").all())
        m = env.meta("2024-01-02")
        self.assertEqual((m["status"], m["pages"], m["requests"], m["rows"]), ("ok", 2, 2, 75))
        self.assertEqual(m["requests_incl_aborted_earlier"], 2)
        self.assertEqual(m["rows_per_symbol"], {"AAA": 25, "BBB": 25, "CCC": 25})
        self.assertEqual(m["symbols_with_zero_trades"], [])
        self.assertEqual(m["params"], env.items()[0].params)
        self.assertIn("seconds", m)

    def test_zero_trade_symbol_is_allowed_and_recorded(self):
        env = Env(self)
        tr = FakeTicks(latency=0, counts={"2024-01-02": {"BBB": 0}})
        self.assertEqual(env.go(tr, only=["2024-01-02"], connections=1), 0)
        m = env.meta("2024-01-02")
        self.assertEqual(m["rows_per_symbol"], {"AAA": 25, "BBB": 0, "CCC": 25})
        self.assertEqual(m["symbols_with_zero_trades"], ["BBB"])
        self.assertIn("zero_trade_symbols=['BBB']", "\n".join(env.lines))

    def test_a_day_with_no_trades_at_all_stops_and_is_not_saved(self):
        env = Env(self)
        tr = FakeTicks(latency=0, counts={"2024-01-02": {"AAA": 0, "BBB": 0, "CCC": 0}})
        self.assertEqual(env.go(tr, only=["2024-01-02"], connections=1), 1)
        h = env.state()["history"][0]
        self.assertEqual((h["status"], h["stop_kind"]), ("stopped", "empty_response"))
        self.assertEqual(env.saved(), [])

    def test_all_rows_incl_u_rows_are_kept_and_the_window_end_is_inclusive(self):
        env = Env(self)
        inner = FakeTicks(latency=0, page_size=1000, default=4)

        def tr(method, url, headers, timeout):
            status, h, body = inner(method, url, headers, timeout)
            b = json.loads(body)
            a = b["trades"]["AAA"]
            a[1]["u"] = "canceled"
            a[2]["u"] = "incorrect"
            a[3]["u"] = "corrected"
            a[0]["t"] = "2024-01-02T16:30:00.000000000Z"                  # exactly 11:30:00 ET: inclusive
            a.sort(key=lambda r: r["t"])
            return status, h, json.dumps(b).encode()

        self.assertEqual(env.go(tr, only=["2024-01-02"], connections=1), 0)
        df = pd.read_parquet(env.dir / "ticks" / "2024-01-02.parquet")
        self.assertEqual(sorted(df.loc[df.symbol == "AAA", "u"].tolist()), ["", "canceled", "corrected", "incorrect"])
        self.assertEqual(env.meta("2024-01-02")["u_counts"], {"canceled": 1, "corrected": 1, "incorrect": 1})

    def test_partial_item_is_never_marked_done(self):
        env = Env(self)
        tr = FakeTicks(latency=0, script={2: resp(401, "forbidden")})
        self.assertEqual(env.go(tr, only=["2024-01-02"], connections=1), 1)
        self.assertEqual(env.saved(), [])
        h = env.state()["history"][-1]
        self.assertEqual(h["aborted_items"], [{"id": "2024-01-02", "requests": 2}])
        self.assertEqual(h["items_fetched"], [])

    def test_parquet_without_meta_is_not_done_and_is_refetched(self):
        env = Env(self)
        real = dl.atomic_write_text

        def fail_meta(path, text):
            if str(path).endswith(".meta.json"):
                raise OSError("disk full")
            return real(path, text)

        with mock.patch.object(dl, "atomic_write_text", fail_meta):
            self.assertEqual(env.go(FakeTicks(latency=0), only=["2024-01-02"], connections=1), 1)
        self.assertEqual(env.state()["history"][-1]["stop_kind"], "error")
        item = env.items()[0]
        self.assertTrue((env.dir / "ticks" / "2024-01-02.parquet").is_file())
        self.assertFalse(dl.is_done(env.dir, item))
        tr = FakeTicks(latency=0)
        self.assertEqual(env.go(tr, only=["2024-01-02"], connections=1), 0)
        self.assertEqual(len(tr.calls), 2)
        self.assertTrue(dl.is_done(env.dir, item))

    def test_meta_with_a_different_parquet_is_not_done(self):
        env = Env(self)
        env.go(FakeTicks(latency=0), only=["2024-01-02"], connections=1)
        item = env.items()[0]
        self.assertTrue(dl.is_done(env.dir, item))
        pqf = env.dir / "ticks" / "2024-01-02.parquet"
        pd.read_parquet(pqf).iloc[:10].to_parquet(pqf, index=False)
        self.assertFalse(dl.is_done(env.dir, item))
        pqf.unlink()
        self.assertFalse(dl.is_done(env.dir, item))


# ===================================================================================== strict validation
class TestValidation(unittest.TestCase):
    def run_mutated(self, mut, page_size=1000, default=6):
        env = Env(self)
        inner = FakeTicks(latency=0, page_size=page_size, default=default)

        def tr(method, url, headers, timeout):
            status, h, body = inner(method, url, headers, timeout)
            b = json.loads(body)
            mut(b)
            return status, h, json.dumps(b).encode()

        rc = env.go(tr, only=["2024-01-02"], connections=1)
        return env, rc

    def assertStopsUnsaved(self, mut, **kw):
        env, rc = self.run_mutated(mut, **kw)
        self.assertEqual(rc, 1)
        self.assertEqual(env.state()["history"][-1]["stop_kind"], "error")
        self.assertEqual(env.saved(), [])
        return env

    def test_symbol_not_requested(self):
        env = self.assertStopsUnsaved(lambda b: b["trades"].update(DDD=b["trades"]["AAA"][:1]))
        self.assertIn("not requested", env.state()["history"][-1]["stop_reason"])

    def test_trade_outside_the_window(self):
        # the mutated trade stays first (before) / last (after) of its symbol so only the window check can catch it
        for sym, pos, t in (("AAA", 0, "2024-01-02T14:29:59.999999999Z"), ("CCC", -1, "2024-01-02T16:30:00.000000001Z"),
                            ("CCC", -1, "2024-01-03T15:00:00Z")):
            with self.subTest(t=t):
                def mut(b, sym=sym, pos=pos, t=t):
                    b["trades"][sym][pos]["t"] = t
                env = self.assertStopsUnsaved(mut)
                self.assertIn("outside 09:30:00-11:30:00", env.state()["history"][-1]["stop_reason"])

    def test_unsorted_time_within_a_symbol(self):
        def mut(b):
            a = b["trades"]["AAA"]
            a[2]["t"], a[3]["t"] = a[3]["t"], a[2]["t"]
        env = self.assertStopsUnsaved(mut)
        self.assertIn("go back in time", env.state()["history"][-1]["stop_reason"])

    def test_equal_timestamps_are_fine(self):
        def mut(b):
            a = b["trades"]["AAA"]
            a[3]["t"] = a[2]["t"]
        env, rc = self.run_mutated(mut)
        self.assertEqual(rc, 0)

    def test_duplicate_symbol_exchange_id_time(self):
        def mut(b):
            a = b["trades"]["AAA"]
            a[4] = dict(a[3])
        env = self.assertStopsUnsaved(mut)
        self.assertIn("duplicate", env.state()["history"][-1]["stop_reason"])

    def test_same_id_at_another_time_or_exchange_is_not_a_duplicate(self):
        def mut(b):
            a = b["trades"]["AAA"]
            a[4]["i"] = a[3]["i"]                       # same id, different t_ns
            a[5]["i"], a[5]["x"] = a[3]["i"], "K"
        env, rc = self.run_mutated(mut)
        self.assertEqual(rc, 0)

    def test_missing_or_null_fields(self):
        for field in ("t", "p", "s", "x", "i", "c", "z"):
            with self.subTest(field=field, how="missing"):
                self.assertStopsUnsaved(lambda b, f=field: b["trades"]["BBB"][2].pop(f))
            with self.subTest(field=field, how="null"):
                self.assertStopsUnsaved(lambda b, f=field: b["trades"]["BBB"][2].__setitem__(f, None))

    def test_wrong_types_and_bad_values(self):
        cases = [("p", "10.5"), ("p", 0), ("p", -1.0), ("s", 1.5), ("s", -3), ("s", True), ("i", "7"), ("i", -1),
                 ("c", "A"), ("c", [1]), ("x", 5), ("z", 3), ("t", 12345)]
        for f, v in cases:
            with self.subTest(f=f, v=v):
                self.assertStopsUnsaved(lambda b, f=f, v=v: b["trades"]["CCC"][1].__setitem__(f, v))

    def test_nan_price_is_rejected(self):
        env = Env(self)
        inner = FakeTicks(latency=0, page_size=1000, default=3)

        def tr(method, url, headers, timeout):
            status, h, body = inner(method, url, headers, timeout)
            return status, h, body.decode().replace('"p": 10.0,', '"p": NaN,', 1).encode()

        self.assertEqual(env.go(tr, only=["2024-01-02"], connections=1), 1)
        self.assertEqual(env.saved(), [])

    def test_unexpected_u_values(self):
        for v in ("cancelled", "Corrected", None, 3, ["canceled"]):
            with self.subTest(v=v):
                env = self.assertStopsUnsaved(lambda b, v=v: b["trades"]["AAA"][1].__setitem__("u", v))
                self.assertIn("`u`", env.state()["history"][-1]["stop_reason"])
        for v in ("", "corrected", "canceled", "incorrect"):
            with self.subTest(ok=v):
                env, rc = self.run_mutated(lambda b, v=v: b["trades"]["AAA"][1].__setitem__("u", v))
                self.assertEqual(rc, 0)

    def reordering_transport(self, inner, reorder):
        def tr(method, url, headers, timeout):
            status, h, body = inner(method, url, headers, timeout)
            b = json.loads(body)
            b["trades"] = reorder(b["trades"], urllib.parse.parse_qs(urllib.parse.urlparse(url).query))
            return status, h, json.dumps(b).encode()
        return tr

    def test_keys_out_of_alphabetical_order_within_a_page_are_accepted(self):
        env = Env(self)
        inner = FakeTicks(latency=0, page_size=40)                # page 1: AAA 25 + BBB 15, page 2: BBB 10 + CCC 25
        tr = self.reordering_transport(inner, lambda t, q: dict(reversed(list(t.items()))))
        self.assertEqual(env.go(tr, only=["2024-01-02"], connections=1), 0)
        df = pd.read_parquet(env.dir / "ticks" / "2024-01-02.parquet")
        self.assertEqual(df["symbol"].value_counts().to_dict(), {"AAA": 25, "BBB": 25, "CCC": 25})
        for sym in ("AAA", "BBB", "CCC"):                         # per-symbol time order holds
            self.assertTrue(df.loc[df.symbol == sym, "t_ns"].is_monotonic_increasing)
        # the real key order of every page is recorded in the meta
        self.assertEqual(env.meta("2024-01-02")["pages_layout"], [[["BBB", 15], ["AAA", 25]], [["CCC", 25], ["BBB", 10]]])
        self.assertFalse((env.dir / "diag").exists())             # no diagnostics for a successful item

    def test_a_symbol_spread_over_non_adjacent_pages_is_fine_while_time_moves_forward(self):
        env = Env(self)
        inner = FakeTicks(latency=0, page_size=6, default=6)      # pages: AAA, BBB, CCC (6 rows each)

        def reorder(t, q):
            if q.get("page_token") == ["12"]:                     # third page: CCC's rows relabelled AAA, 1000 s later
                return {"AAA": [dict(r, i=r["i"] + 500, t=iso_z(et_ns(date(2024, 1, 2), 9, 30) + 1000 * 10 ** 9
                                                             + k * 10 ** 9)) for k, r in enumerate(t["CCC"])]}
            return t

        tr = self.reordering_transport(inner, reorder)
        self.assertEqual(env.go(tr, only=["2024-01-02"], connections=1), 0)
        self.assertEqual(env.meta("2024-01-02")["pages_layout"], [[["AAA", 6]], [["BBB", 6]], [["AAA", 6]]])
        self.assertEqual(env.meta("2024-01-02")["symbols_with_zero_trades"], ["CCC"])

    def test_per_symbol_time_going_backwards_across_pages_stops(self):
        env = Env(self)
        inner = FakeTicks(latency=0, page_size=4, default=6)      # page 1: AAA 0-3; page 2: AAA 4,5 + BBB 0,1; ...

        def reorder(t, q):
            if q.get("page_token") == ["4"]:                      # AAA's rows 4,5 stamped BEFORE its row 3 on page 1
                t["AAA"] = [dict(r, t=iso_z(et_ns(date(2024, 1, 2), 9, 30) + k * 10 ** 9)) for k, r in enumerate(t["AAA"])]
            return t

        tr = self.reordering_transport(inner, reorder)
        self.assertEqual(env.go(tr, only=["2024-01-02"], connections=1), 1)
        h = env.state()["history"][-1]
        self.assertEqual(h["stop_kind"], "error")
        self.assertIn("trades of AAA go back in time in page order", h["stop_reason"])
        self.assertEqual(env.saved(), [])
        diag = json.loads((env.dir / "diag" / "2024-01-02.json").read_text(encoding="utf-8"))
        self.assertEqual(diag["stop_kind"], "error")
        self.assertEqual(diag["pages_layout"][:2], [[["AAA", 4]], [["AAA", 2], ["BBB", 2]]])
        self.assertEqual(diag["pages_received"], len(diag["pages_layout"]))

    def test_a_repeated_page_stops_as_duplicates(self):
        env = Env(self)
        inner = FakeTicks(latency=0, page_size=4, default=6)
        saved = {}

        def reorder(t, q):
            if not q.get("page_token"):
                saved["p1"] = t
            if q.get("page_token") == ["4"]:
                return saved["p1"]                                # the first page again
            return t

        tr = self.reordering_transport(inner, reorder)
        self.assertEqual(env.go(tr, only=["2024-01-02"], connections=1), 1)
        h = env.state()["history"][-1]
        self.assertEqual(h["stop_kind"], "error")
        self.assertIn("duplicate", h["stop_reason"])
        self.assertEqual(env.saved(), [])
        self.assertTrue((env.dir / "diag" / "2024-01-02.json").is_file())

    def test_diag_has_the_page_sequence_and_no_trade_data(self):
        env = Env(self)
        inner = FakeTicks(latency=0, page_size=40)
        rev = self.reordering_transport(inner, lambda t, q: dict(reversed(list(t.items()))))

        def bad(method, url, headers, timeout):                   # a trade outside the window on the second page
            status, h, body = rev(method, url, headers, timeout)
            b = json.loads(body)
            if "page_token" in urllib.parse.parse_qs(urllib.parse.urlparse(url).query):
                b["trades"]["CCC"][-1]["t"] = "2024-01-02T20:00:00Z"
            return status, h, json.dumps(b).encode()

        self.assertEqual(env.go(bad, only=["2024-01-02"], connections=1), 1)
        diag = json.loads((env.dir / "diag" / "2024-01-02.json").read_text(encoding="utf-8"))
        self.assertEqual(diag["pages_layout"], [[["BBB", 15], ["AAA", 25]], [["CCC", 25], ["BBB", 10]]])
        self.assertEqual((diag["item"], diag["pages_received"], diag["requests_this_item"]), ("2024-01-02", 2, 2))
        self.assertIn("outside 09:30:00-11:30:00", diag["stop_reason"])
        text = json.dumps(diag)
        for forbidden in ('"p"', '"t_ns"', '"x"', '"i"', '"z"'):
            self.assertNotIn(forbidden, text)

    def test_no_diag_when_no_page_arrived_and_diag_for_a_later_page_stop(self):
        env = Env(self)
        self.assertEqual(env.go(FakeTicks(latency=0, script={1: resp(401, "forbidden")}), only=["2024-01-02"],
                                connections=1), 1)
        self.assertFalse((env.dir / "diag").exists())
        env = Env(self)
        self.assertEqual(env.go(FakeTicks(latency=0, script={2: resp(401, "forbidden")}), only=["2024-01-02"],
                                connections=1), 1)
        diag = json.loads((env.dir / "diag" / "2024-01-02.json").read_text(encoding="utf-8"))
        self.assertEqual((diag["stop_kind"], diag["pages_received"]), ("auth", 1))
        self.assertEqual(diag["pages_layout"], [[["AAA", 25], ["BBB", 15]]])

    def test_normalize_page_direct(self):
        good = {"t": "2024-01-02T14:30:00.123456789Z", "p": 10.0, "s": 100, "x": "Q", "i": 5, "c": [" ", "I"], "z": "C"}
        df = dl.normalize_page({"trades": {"AAA": [good]}}, ("AAA",))
        self.assertEqual(df["c"].tolist(), [" ,I"])
        self.assertEqual(df["u"].tolist(), [""])
        self.assertEqual(int(df["t_ns"].iloc[0]), et_ns(date(2024, 1, 2), 9, 30) + 123456789)
        self.assertEqual(len(dl.normalize_page({"trades": {"AAA": None}}, ("AAA",))), 0)
        for bad in ({"trades": []}, {"nope": 1}, {"trades": {"AAA": "x"}}, {"trades": {"ZZZ": [good]}}):
            with self.assertRaises(ValueError):
                dl.normalize_page(bad, ("AAA",))


# ================================================================================================ resume
class TestResumeAndOnly(unittest.TestCase):
    def test_finished_items_are_skipped_and_no_client_is_built(self):
        env = Env(self)
        first = FakeTicks(latency=0)
        self.assertEqual(env.go(first, connections=2), 0)
        self.assertEqual(len(first.calls), 10)                    # 5 days x 2 pages
        st1 = env.state()
        with mock.patch.object(dl, "AlpacaClient", side_effect=AssertionError("client must not be built")):
            second = FakeTicks(latency=0)
            self.assertEqual(env.go(second), 0)
        self.assertEqual(second.calls, [])
        st2 = env.state()
        self.assertEqual(len(st2["history"]), 2)
        self.assertEqual(st2["history"][0], st1["history"][0])               # earlier entries never rewritten
        self.assertEqual((st2["history"][1]["requests"], st2["history"][1]["items_skipped_cached"],
                          st2["history"][1]["status"]), (0, 5, "complete"))
        self.assertEqual(st2["cumulative"]["requests"], 10)

    def test_only_fetches_exactly_those_items_in_the_given_order(self):
        env = Env(self)
        tr = FakeTicks(latency=0)
        self.assertEqual(env.go(tr, only=["2024-03-12", "2024-01-03"], connections=1), 0)
        starts = [q["start"][:10] for q in tr.queries() if "page_token" not in q]
        self.assertEqual(starts, ["2024-03-12", "2024-01-03"])
        self.assertEqual(env.state()["history"][0]["items_fetched"], ["2024-03-12", "2024-01-03"])
        self.assertEqual(sorted(p for p in env.saved() if p.endswith(".parquet")),
                         ["ticks/2024-01-03.parquet", "ticks/2024-03-12.parquet"])

    def test_bad_only_is_refused_before_a_client_or_run_config(self):
        for only in (["2024-01-04", "2024-01-04"], ["2024-01-05"], ["nonsense"], ["2024-1-2"], ["2024-01-02", "x"]):
            with self.subTest(only=only):
                env = Env(self)
                tr = FakeTicks(latency=0)
                with mock.patch.object(dl, "AlpacaClient", side_effect=AssertionError("no client")), \
                        self.assertRaises(dl.SelectionError):
                    env.go(tr, only=only)
                self.assertEqual(tr.calls, [])
                self.assertFalse(env.dir.exists())

    def test_corrupt_state_is_refused_before_run_config(self):
        env = Env(self)
        env.dir.mkdir(parents=True)
        (env.dir / "run_state.json").write_text("{broken", encoding="utf-8")
        tr = FakeTicks(latency=0)
        with self.assertRaises(dl.StateError):
            env.go(tr)
        self.assertEqual(tr.calls, [])
        self.assertEqual(env.files(), ["run_state.json"])
        (env.dir / "run_state.json").write_text(json.dumps({"history": [{"requests": "x"}]}), encoding="utf-8")
        with self.assertRaises(dl.StateError):
            env.go(tr)

    def test_deleted_state_cannot_reset_the_budget(self):
        env = Env(self)
        env.go(FakeTicks(latency=0), max_items=1, connections=1)
        (env.dir / "run_state.json").unlink()
        before = {p: (env.dir / p).read_bytes() for p in env.files()}
        tr = FakeTicks(latency=0)
        with mock.patch.object(dl, "AlpacaClient", side_effect=AssertionError("no client")),                 self.assertRaises(dl.StateError):
            env.go(tr)
        self.assertEqual(tr.calls, [])
        self.assertEqual({p: (env.dir / p).read_bytes() for p in env.files()}, before)     # nothing changed
        # only the cached days left (config removed too): still refused
        (env.dir / "run_config.json").unlink()
        with self.assertRaises(dl.StateError):
            env.go(tr)
        self.assertEqual(tr.calls, [])
        self.assertFalse((env.dir / "run_state.json").exists() or (env.dir / "run_config.json").exists())
        # only run_config left
        for p in list((env.dir / "ticks").iterdir()):
            p.unlink()
        env2 = Env(self)
        env2.dir.mkdir(parents=True)
        dl.ensure_run_config(env2.dir, env2.items(), lambda: WALL)
        with self.assertRaises(dl.StateError):
            env2.go(tr)
        self.assertEqual(tr.calls, [])
        # CLI: exit code 2, REFUSED
        buf = io.StringIO()
        with mock.patch.object(dl, "DATA_DIR", env2.dir), mock.patch.object(dl, "SELECTION_DIR", env2.sel),                 mock.patch.object(ac, "_urllib_transport", side_effect=AssertionError("no network")),                 contextlib.redirect_stdout(buf):
            self.assertEqual(dl.main(["run"]), 2)
        self.assertIn("run_state.json is missing", buf.getvalue())

    def test_a_fresh_directory_still_runs_and_writes_the_state_with_the_config(self):
        env = Env(self)
        self.assertEqual(env.go(FakeTicks(latency=0), only=["2024-01-02"], connections=1), 0)
        self.assertTrue((env.dir / "run_state.json").is_file() and (env.dir / "run_config.json").is_file())
        # a crash right after the config was created leaves the (empty) state behind: the next run is not refused
        env2 = Env(self)
        real = dl.Runner.run

        def boom(self_):
            raise RuntimeError("crash before the first request")

        with mock.patch.object(dl.Runner, "run", boom), self.assertRaises(RuntimeError):
            env2.go(FakeTicks(latency=0))
        self.assertEqual(json.loads((env2.dir / "run_state.json").read_text(encoding="utf-8"))["history"], [])
        self.assertEqual(env2.go(FakeTicks(latency=0), only=["2024-01-02"], connections=1), 0)

    def test_max_items_stops_cleanly(self):
        env = Env(self)
        tr = FakeTicks(latency=0)
        self.assertEqual(env.go(tr, max_items=2, connections=1), 0)
        h = env.state()["history"][0]
        self.assertEqual((h["status"], h["items_fetched"]), ("limited", ["2024-01-02", "2024-01-03"]))
        self.assertEqual(len(tr.calls), 4)
        tr2 = FakeTicks(latency=0)
        self.assertEqual(env.go(tr2, max_items=2, connections=2), 0)
        self.assertEqual(len(tr2.calls), 4)                       # two more days
        self.assertEqual(len(env.state()["history"][1]["items_fetched"]), 2)

    def test_cli_exit_code_2_and_lowered_caps_only(self):
        p = dl.build_parser()
        a = p.parse_args(["run", "--only", "2024-01-02", "2024-01-03", "--connections", "2", "--max-items", "3"])
        self.assertEqual((a.only, a.connections, a.max_items), (["2024-01-02", "2024-01-03"], 2, 3))
        d = p.parse_args(["run"])
        self.assertEqual((d.connections, d.max_requests, d.max_seconds), (4, 65000, 216000))
        self.assertEqual(p.parse_args(["run", "--max-requests", "5"]).max_requests, 5)
        for bad in (["run", "--connections", "5"], ["run", "--connections", "0"], ["run", "--max-requests", "65001"],
                    ["run", "--max-seconds", "216001"], ["run", "--max-requests", "0"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                p.parse_args(bad)
        env = Env(self)
        buf = io.StringIO()
        with mock.patch.object(dl, "DATA_DIR", env.dir), mock.patch.object(dl, "SELECTION_DIR", env.sel), \
                mock.patch.object(ac, "_urllib_transport", side_effect=AssertionError("no network")), \
                contextlib.redirect_stdout(buf):
            self.assertEqual(dl.main(["run", "--only", "2024-01-02", "2024-01-02"]), 2)
        self.assertIn("REFUSED", buf.getvalue())
        self.assertFalse(env.dir.exists())

    def test_runner_clamps_connections_and_caps(self):
        env = Env(self)
        env.go(FakeTicks(latency=0), max_requests=10 ** 9, max_seconds=10 ** 9, connections=99, max_items=1)
        h = env.state()["history"][0]
        self.assertEqual(h["connections"], 4)
        self.assertEqual(h["caps"], {"max_requests": 65000, "max_seconds": 216000})
        self.assertEqual((dl.MAX_REQUESTS, dl.MAX_SECONDS, dl.MAX_CONNECTIONS), (65000, 216000, 4))


# ====================================================================================== parallel / budget
class TestParallelAndBudget(unittest.TestCase):
    def test_parallel_overlap_and_exact_accounting(self):
        env = Env(self)
        tr = FakeTicks(latency=0.05)
        self.assertEqual(env.go(tr, connections=4), 0)
        self.assertGreaterEqual(tr.max_inflight, 2)               # the day-items really overlap
        self.assertLessEqual(tr.max_inflight, 4)
        h = env.state()["history"][0]
        self.assertGreaterEqual(h["max_concurrent_attempts"], 2)
        self.assertEqual(h["connections"], 4)
        total = sum(env.meta(d.isoformat())["requests"] for d in DAYS)
        self.assertEqual((len(tr.calls), h["requests"], total), (10, 10, 10))
        self.assertEqual(sorted(h["items_fetched"]), [d.isoformat() for d in DAYS])
        self.assertEqual(env.state()["cumulative"]["requests"], 10)
        for d in DAYS:                                            # each day-item complete and from one thread's pages
            df = pd.read_parquet(env.dir / "ticks" / ("%s.parquet" % d))
            self.assertEqual(len(df), 75)

    def test_one_connection_is_sequential(self):
        env = Env(self)
        tr = FakeTicks(latency=0.01)
        env.go(tr, connections=1)
        self.assertEqual(tr.max_inflight, 1)

    def test_request_cap_is_cumulative_across_invocations_sequential(self):
        env = Env(self)
        tr = FakeTicks(latency=0)
        self.assertEqual(env.go(tr, max_requests=3, connections=1), 1)         # day1 (2) + day2 page 1
        self.assertEqual(len(tr.calls), 3)
        h = env.state()["history"]
        self.assertEqual((h[0]["requests"], h[0]["stop_kind"]), (3, "budget_requests"))
        self.assertEqual(h[0]["aborted_items"], [{"id": "2024-01-03", "requests": 1}])
        self.assertEqual(h[0]["items_fetched"], ["2024-01-02"])
        self.assertEqual(env.go(tr, max_requests=6, connections=1), 1)         # 3 left: day2 again (2) + day3 page 1
        self.assertEqual(len(tr.calls), 6)
        m = env.meta("2024-01-03")
        self.assertEqual((m["requests"], m["requests_aborted_earlier"], m["requests_incl_aborted_earlier"]), (2, 1, 3))
        self.assertEqual(env.go(tr, max_requests=6, connections=1), 1)         # nothing left
        self.assertEqual(len(tr.calls), 6)
        self.assertEqual(env.state()["history"][2]["requests"], 0)
        self.assertEqual(env.go(tr, connections=1), 0)
        self.assertEqual(len(tr.calls), 6 + 6)                     # days 3 (again), 4, 5: 10 needed + 2 wasted in total
        self.assertEqual(env.state()["cumulative"]["requests"], 12)

    def test_request_cap_is_never_exceeded_with_four_threads(self):
        env = Env(self)
        tr = FakeTicks(latency=0.02)
        self.assertEqual(env.go(tr, max_requests=5, connections=4), 1)
        h = env.state()["history"][0]
        self.assertEqual((len(tr.calls), h["requests"], h["stop_kind"]), (5, 5, "budget_requests"))
        saved_requests = sum(env.meta(i)["requests"] for i in h["items_fetched"])
        aborted = sum(a["requests"] for a in h["aborted_items"])
        self.assertEqual(saved_requests + aborted, 5)              # every attempt belongs to a saved or an aborted item
        self.assertEqual(env.go(tr, max_requests=5, connections=4), 1)
        self.assertEqual(len(tr.calls), 5)

    def test_time_cap_is_cumulative_across_invocations(self):
        env = Env(self)
        fc = FakeClock()
        tr = FakeTicks(latency=0, clock=fc, step=10.0)
        self.assertEqual(env.go(tr, max_seconds=25, connections=1, clock=fc.now), 1)   # calls at t=0, 10, 20; 4th at 30
        self.assertEqual(len(tr.calls), 3)
        h = env.state()["history"][0]
        self.assertEqual((h["stop_kind"], h["seconds"]), ("budget_time", 30.0))
        self.assertEqual(env.go(tr, max_seconds=35, connections=1, clock=fc.now), 1)   # 5 s left: one call
        self.assertEqual(len(tr.calls), 4)
        self.assertEqual(env.go(tr, max_seconds=40, connections=1, clock=fc.now), 1)   # nothing left
        self.assertEqual(len(tr.calls), 4)

    def test_first_429_halts_all_threads_with_no_sleep(self):
        env = Env(self)
        tr = FakeTicks(latency=0.05, script={n: resp(429, "too many") for n in range(3, 50)})
        self.assertEqual(env.go(tr, connections=4), 1)
        self.assertEqual(env.sleeps, [])
        h = env.state()["history"][0]
        self.assertEqual((h["stop_kind"], h["status"]), ("rate_limited", "stopped"))
        self.assertGreaterEqual(h["n429"], 1)
        self.assertLessEqual(len(tr.calls), 3 + 4)                # at most the attempts already in flight
        self.assertEqual(h["requests"], len(tr.calls))
        accounted = sum(env.meta(i)["requests"] for i in h["items_fetched"]) + sum(
            a["requests"] for a in h["aborted_items"])
        self.assertEqual(accounted, len(tr.calls))
        calls_after = len(tr.calls)
        time.sleep(0.15)
        self.assertEqual(len(tr.calls), calls_after)              # no thread keeps going

    def test_first_429_sequential_stops_at_once(self):
        env = Env(self)
        tr = FakeTicks(latency=0, script={1: resp(429)})
        self.assertEqual(env.go(tr, connections=1), 1)
        self.assertEqual((len(tr.calls), env.sleeps), (1, []))
        self.assertEqual(env.state()["history"][0]["http_statuses"], {"429": 1})
        self.assertEqual(env.saved(), [])

    def test_401_and_403_halt_all_threads(self):
        for status in (401, 403):
            with self.subTest(status):
                env = Env(self)
                tr = FakeTicks(latency=0.05, script={n: resp(status, "forbidden") for n in range(2, 50)})
                self.assertEqual(env.go(tr, connections=4), 1)
                h = env.state()["history"][0]
                self.assertEqual(h["stop_kind"], "auth")
                self.assertLessEqual(len(tr.calls), 2 + 4)
                self.assertEqual(env.sleeps, [])
                n = len(tr.calls)
                time.sleep(0.15)
                self.assertEqual(len(tr.calls), n)

    def test_a_single_non_429_failure_halts_the_other_threads_too(self):
        env = Env(self)
        # call 2 answers 401 at once; the other three first pages take 0.1 s, so their second pages must be refused
        tr = FakeTicks(latency=0.1, script={2: resp(401, "forbidden")})
        self.assertEqual(env.go(tr, connections=4), 1)
        h = env.state()["history"][0]
        self.assertEqual(h["stop_kind"], "auth")
        self.assertLessEqual(len(tr.calls), 4)                    # nothing past the attempts that were already out
        self.assertEqual(env.saved(), [])                         # no thread finished a day after the halt
        self.assertEqual(h["requests"], len(tr.calls))
        self.assertEqual(sum(a["requests"] for a in h["aborted_items"]), len(tr.calls))

    def test_retries_exhausted_halts_all_threads(self):
        env = Env(self)
        tr = FakeTicks(latency=0.01, script={n: resp(500, "boom") for n in range(1, 200)})
        self.assertEqual(env.go(tr, connections=2), 1)
        h = env.state()["history"][0]
        self.assertEqual(h["stop_kind"], "retries_exhausted")
        self.assertEqual(h["requests"], len(tr.calls))
        self.assertLessEqual(len(tr.calls), 2 * ac.MAX_TRIES)
        self.assertEqual(env.saved(), [])

    def test_other_http_errors_stop(self):
        env = Env(self)
        self.assertEqual(env.go(FakeTicks(latency=0, script={1: resp(400, "bad")}), connections=1), 1)
        self.assertEqual(env.state()["history"][0]["stop_kind"], "api_error")

    def test_interrupt_in_a_worker_is_accounted_and_reraised(self):
        env = Env(self)
        tr = FakeTicks(latency=0, script={2: KeyboardInterrupt()})
        with self.assertRaises(KeyboardInterrupt):
            env.go(tr, connections=1)
        h = env.state()["history"][0]
        self.assertEqual((h["status"], h["stop_kind"], h["requests"]), ("interrupted", "interrupted", 2))
        self.assertEqual(h["aborted_items"], [{"id": "2024-01-02", "requests": 2}])
        self.assertEqual(env.saved(), [])
        tr2 = FakeTicks(latency=0)
        self.assertEqual(env.go(tr2, max_requests=2, connections=1), 1)          # the 2 attempts count
        self.assertEqual(tr2.calls, [])

    def test_ctrl_c_in_the_main_thread_stops_the_workers_and_accounts(self):
        env = Env(self)
        tr = FakeTicks(latency=0.05)
        real_join = threading.Thread.join
        state = {"n": 0}

        def join(self_, timeout=None):
            state["n"] += 1
            if state["n"] == 3:
                raise KeyboardInterrupt()
            return real_join(self_, timeout)

        with mock.patch.object(threading.Thread, "join", join), self.assertRaises(KeyboardInterrupt):
            env.go(tr, connections=2)
        h = env.state()["history"][0]
        self.assertEqual((h["status"], h["stop_kind"]), ("interrupted", "interrupted"))
        self.assertEqual(h["requests"], len(tr.calls))
        n = len(tr.calls)
        time.sleep(0.2)
        self.assertEqual(len(tr.calls), n)
        accounted = sum(env.meta(i)["requests"] for i in h["items_fetched"]) + sum(a["requests"] for a in h["aborted_items"])
        self.assertEqual(accounted, n)

    def test_secrets_never_reach_state_or_output(self):
        env = Env(self)
        env.go(FakeTicks(latency=0, script={1: resp(401, "bad key " + KEYS["ALPACA_API_KEY"])}), connections=1)
        blob = json.dumps(env.state()) + "\n".join(env.lines)
        self.assertNotIn(KEYS["ALPACA_API_KEY"], blob)
        self.assertNotIn(KEYS["ALPACA_SECRET_KEY"], blob)


# =================================================================================================== plan
def write_full1m(f1m_dir, day, symbols, total_n, extra=True):
    """Bars 09:30-11:29 for each symbol; the whole `total_n` sits on the first symbol's first bar. Bars outside the
    window (09:29, 11:30) and a symbol that is not in the day's list carry huge n and must not count."""
    rows = []
    for si, s in enumerate(symbols):
        for k in range(120):
            n = total_n if (si == 0 and k == 0) else 0
            rows.append((s, pd.Timestamp(et_ns(day, 9, 30) + k * 60 * 10 ** 9, tz="UTC"), 1.0, 1.0, 1.0, 1.0, 10.0,
                         float(n), 1.0))
        if extra:
            for m in ((9, 29), (11, 30), (15, 59)):
                rows.append((s, pd.Timestamp(et_ns(day, *m), tz="UTC"), 1.0, 1.0, 1.0, 1.0, 10.0, 1e6, 1.0))
    if extra:
        rows.append(("ZZZ", pd.Timestamp(et_ns(day, 10, 0), tz="UTC"), 1.0, 1.0, 1.0, 1.0, 10.0, 1e6, 1.0))
    df = pd.DataFrame(rows, columns=["symbol", "t", "o", "h", "l", "c", "v", "n", "vw"])
    Path(f1m_dir).mkdir(parents=True, exist_ok=True)
    df.to_parquet(Path(f1m_dir) / ("%s.parquet" % day.isoformat()))


class TestPlan(unittest.TestCase):
    def test_page_estimate_math_on_a_synthetic_full1m(self):
        env = Env(self)
        totals = {DAYS[0]: 10000, DAYS[1]: 10001, DAYS[2]: 30000, DAYS[3]: 1, DAYS[4]: 25000}
        for d, n in totals.items():
            write_full1m(env.f1m, d, SYMS[d], n)
        out = []
        with mock.patch.object(dl, "AlpacaClient", side_effect=AssertionError("no client in plan")), \
                mock.patch.object(dl, "TransportGuard", side_effect=AssertionError("no guard in plan")), \
                mock.patch.object(ac, "_urllib_transport", side_effect=AssertionError("no network in plan")):
            info = dl.run_plan(env.dir, env.sel, env.f1m, out=out.append)
        self.assertFalse(env.dir.exists())                        # nothing written, not even the directory
        self.assertEqual(info["pages"], 1 + 2 + 3 + 1 + 3)        # ceil(n / 10000), at least 1
        self.assertEqual(info["pages_conservative"], 10 + 5)
        self.assertAlmostEqual(info["hours_sequential"], 10 * 5.06 / 3600, places=9)
        self.assertAlmostEqual(info["hours_4conn"], 10 * 5.06 / 2.8 / 3600, places=9)
        text = "\n".join(out)
        self.assertIn("items (trading days with a selection file", text)
        self.assertIn("WARNING: 5 items, not the 697", text)
        self.assertIn("request estimate = sum over days of ceil", text)
        self.assertIn(": 10   [plan", text)
        self.assertIn("4 connections", text)

    def test_days_first_and_missing_full1m(self):
        env = Env(self)
        for d in DAYS[:3]:
            write_full1m(env.f1m, d, SYMS[d], 20001)               # 3 pages each
        info = dl.run_plan(env.dir, env.sel, env.f1m, days=["2024-01-03", "2024-01-02"], out=lambda s: None)
        self.assertEqual((len(info["selected"]), info["pages"]), (2, 6))
        info = dl.run_plan(env.dir, env.sel, env.f1m, first=1, out=lambda s: None)
        self.assertEqual((len(info["selected"]), info["pages"]), (1, 3))
        info = dl.run_plan(env.dir, env.sel, env.f1m, out=lambda s: None)          # 2 days without a 1-min file
        self.assertEqual(info["missing"], ["2024-03-11", "2024-03-12"])
        self.assertEqual(info["pages"], 9 + 6)                    # mean (3) for each missing day
        with self.assertRaises(dl.SelectionError):
            dl.run_plan(env.dir, env.sel, env.f1m, days=["2030-01-02"], out=lambda s: None)

    def test_cli_plan_runs_and_does_not_create_the_data_dir(self):
        env = Env(self)
        for d in DAYS:
            write_full1m(env.f1m, d, SYMS[d], 5000)
        buf = io.StringIO()
        with mock.patch.object(dl, "DATA_DIR", env.dir), mock.patch.object(dl, "SELECTION_DIR", env.sel), \
                mock.patch.object(dl, "FULL1M_DIR", env.f1m), contextlib.redirect_stdout(buf):
            self.assertEqual(dl.main(["plan", "--brief", "--first", "4"]), 0)
        self.assertIn("pages=1", buf.getvalue())
        self.assertFalse(env.dir.exists())
        self.assertEqual(dl.build_parser().parse_args(["plan", "--days", "2024-01-02", "2024-01-03"]).days,
                         ["2024-01-02", "2024-01-03"])


# ===================================================================================================== qa
class TestQa(unittest.TestCase):
    DAY = date(2024, 1, 2)

    def tick(self, sym, k, sec, i, s=100, u="", c=" ", z="C"):
        return {"symbol": sym, "t_ns": et_ns(self.DAY, 9, 30) + k * 60 * 10 ** 9 + sec * 10 ** 9, "p": 10.0, "s": s,
                "x": "Q", "i": i, "c": c, "z": z, "u": u}

    def build(self, env):
        item = dl.build_items(env.sel, CAL)[0]
        ticks, bars = [], []
        n = 0

        def add(sym, k, **kw):
            nonlocal n
            n += 1
            ticks.append(self.tick(sym, k, 10, n, **kw))

        for k in range(120):
            add("AAA", k)
            if k != 3:
                add("BBB", k)
        add("AAA", 5, s=50, u="corrected")            # D-Q48: kept and counted (bar volume has it)
        add("AAA", 6, s=70, u="canceled")             # D-Q48: dropped (bar volume does not have it)
        add("AAA", 7, s=80, u="incorrect")            # dropped
        add("AAA", 8, s=9, c="M")                     # no-update condition: not in bars, not in engine volume
        for sym in ("AAA", "BBB"):
            for k in range(120):
                if (sym == "AAA" and k == 30) or (sym == "BBB" and k == 3):
                    continue                            # AAA minute 30: trades but no bar; BBB minute 3: neither
                v = 100 + (50 if (sym == "AAA" and k == 5) else 0) + (1 if (sym == "AAA" and k == 20) else 0)
                bars.append((sym, pd.Timestamp(et_ns(self.DAY, 9, 30) + k * 60 * 10 ** 9, tz="UTC"), 10.0, 10.0, 10.0,
                             10.0, float(v), 1.0, 10.0))
        for k in range(15, 120):                        # CCC: zero trades, no bar in the first 15 minutes
            bars.append(("CCC", pd.Timestamp(et_ns(self.DAY, 9, 30) + k * 60 * 10 ** 9, tz="UTC"), 10.0, 10.0, 10.0,
                         10.0, 0.0, 0.0, 10.0))
        df = pd.DataFrame(ticks).astype(dl.TRADE_DTYPES).sort_values(["symbol", "t_ns"], kind="stable")
        Path(env.f1m).mkdir(parents=True, exist_ok=True)
        pd.DataFrame(bars, columns=["symbol", "t", "o", "h", "l", "c", "v", "n", "vw"]).to_parquet(
            Path(env.f1m) / ("%s.parquet" % self.DAY))
        return item, df

    def test_qa_on_a_synthetic_day(self):
        env = Env(self, days=[self.DAY])
        item, df = self.build(env)
        dl.ensure_run_config(env.dir, [item], lambda: WALL)
        dl.store_item(env.dir, item, df, 1, 1, 0, 0.1, 0)
        out = []
        res = dl.run_qa(env.dir, env.sel, env.f1m, out=out.append)
        disk = json.loads((env.dir / "qa.json").read_text(encoding="utf-8"))
        self.assertEqual(disk["totals"], res["totals"])
        t = res["totals"]
        self.assertEqual(t["symbol_days"], 3)
        self.assertEqual(t["bar_minutes_compared"], 119 + 119 + 105)
        self.assertEqual(t["mismatched"], 1)                          # AAA minute 20 (bar 101 vs engine 100)
        self.assertEqual(t["trades_no_bar"], 1)                       # AAA minute 30
        self.assertEqual(t["zero_trade_symbol_days"], 1)
        self.assertEqual(t["or_rule_fail_symbol_days"], 2)            # BBB (09:33 has no bar) and CCC (15 minutes)
        self.assertEqual(t["symbol_days_with_mismatch"], 1)
        # CCC has bars with volume 0 and no trades -> exact; so exact = 118 (AAA) + 119 (BBB) + 105 (CCC)
        self.assertEqual(t["exact"], 118 + 119 + 105)
        self.assertEqual(res["worst_minutes"], [{"day": "2024-01-02", "symbol": "AAA", "minute": "09:50",
                                                 "engine": 100, "bar": 101, "diff": -1}])
        self.assertEqual(res["zero_trade_symbol_days"], [{"day": "2024-01-02", "symbol": "CCC"}])
        self.assertEqual(sorted(x["symbol"] for x in res["or_rule_fail_symbol_days"]), ["BBB", "CCC"])
        self.assertEqual([x["missing_minutes"] for x in sorted(res["or_rule_fail_symbol_days"], key=lambda x: x["symbol"])],
                         [1, 15])
        d = res["by_day"]["2024-01-02"]
        self.assertEqual((d["zero_trade_symbols"], d["or_fail_symbols"]), (["CCC"], ["BBB", "CCC"]))
        self.assertEqual(res["coverage"], {"items_expected": 1, "items_done": 1, "days_missing": [], "days_missing_n": 0})
        self.assertEqual(res["errors"], [])

    def test_the_canceled_row_would_break_the_match_if_it_were_counted(self):
        # guard for the D-Q48 rule inside the QA: flip the canceled row to valid and minute 6 must mismatch
        env = Env(self, days=[self.DAY])
        item, df = self.build(env)
        df.loc[(df["symbol"] == "AAA") & (df["u"] == "canceled"), "u"] = ""
        dl.ensure_run_config(env.dir, [item], lambda: WALL)
        dl.store_item(env.dir, item, df, 1, 1, 0, 0.1, 0)
        res = dl.run_qa(env.dir, env.sel, env.f1m, out=lambda s: None)
        self.assertEqual(res["totals"]["mismatched"], 2)
        self.assertIn("09:36", {w["minute"] for w in res["worst_minutes"]})

    def test_unexpected_u_in_the_cache_is_listed_as_an_error_not_hidden(self):
        env = Env(self, days=[self.DAY])
        item, df = self.build(env)
        df.loc[(df["symbol"] == "BBB").idxmax(), "u"] = "weird"
        dl.ensure_run_config(env.dir, [item], lambda: WALL)
        dl.store_item(env.dir, item, df, 1, 1, 0, 0.1, 0)
        res = dl.run_qa(env.dir, env.sel, env.f1m, out=lambda s: None)
        self.assertEqual(res["errors_n"], 1)
        self.assertEqual((res["errors"][0]["day"], res["errors"][0]["symbol"]), ("2024-01-02", "BBB"))
        self.assertEqual(res["totals"]["symbol_days"], 2)

    def test_qa_reports_days_not_downloaded(self):
        env = Env(self, days=[self.DAY, date(2024, 1, 3)])
        item, df = self.build(env)
        dl.ensure_run_config(env.dir, env.items(), lambda: WALL)
        dl.store_item(env.dir, item, df, 1, 1, 0, 0.1, 0)
        res = dl.run_qa(env.dir, env.sel, env.f1m, out=lambda s: None)
        self.assertEqual(res["coverage"], {"items_expected": 2, "items_done": 1, "days_missing": ["2024-01-03"],
                                           "days_missing_n": 1})


if __name__ == "__main__":
    unittest.main()
