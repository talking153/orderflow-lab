"""Offline tests for tools/download_s2_bars.py (ticket P3.1). No network, no keys, no real data directory: the Alpaca
client is always built with a fake transport and fake keys, and everything is written to a temporary directory."""
import contextlib
import importlib.util
import io
import json
import random
import sys
import tempfile
import unittest
import urllib.parse
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

import pandas as pd

from ofl import alpaca_client as ac
from ofl.calendar_nyse import EARLY, load_calendar
from ofl.config import ET

_SPEC = importlib.util.spec_from_file_location(
    "download_s2_bars", Path(__file__).resolve().parents[1] / "tools" / "download_s2_bars.py")
dl = importlib.util.module_from_spec(_SPEC)
sys.modules["download_s2_bars"] = dl                    # dataclasses looks the module up by name
_SPEC.loader.exec_module(dl)

KEYS = {"ALPACA_API_KEY": "PKTESTFAKEKEY0003", "ALPACA_SECRET_KEY": "SECRETFAKE0000000004"}
CAL = load_calendar()
TODAY = date(2016, 3, 2)                      # END = 2016-03-01 -> months 2016-01 .. 2016-03, 3 items per adjustment
WALL = datetime(2016, 3, 2, 15, 0, tzinfo=timezone.utc)


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def et_ns(d, minute_of_day):
    h, m = divmod(minute_of_day, 60)
    return int(datetime(d.year, d.month, d.day, h, m, tzinfo=ET).timestamp()) * 10 ** 9


def iso_z(ns):
    return datetime.fromtimestamp(ns // 10 ** 9, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeBars:
    """Fake transport for the bars endpoint: 4 bars per weekday and symbol (09:30, 15:29, 15:30, 15:59), `page_size`
    rows per page (shorter than the 10,000 limit, as the API may do), adjustment-dependent prices. `script` maps a
    1-based call number to a raw (status, headers, body) tuple or an exception to raise. `clock`/`step` advance a
    FakeClock by `step` seconds per call."""
    MINUTES = (570, 929, 930, 959)

    def __init__(self, page_size=100, script=None, clock=None, step=0.0):
        self.page_size, self.script, self.clock, self.step = page_size, script or {}, clock, step
        self.calls = []

    def queries(self):
        return [{k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(c).query).items()}
                for c in self.calls]

    def __call__(self, method, url, headers, timeout):
        assert method == "GET"
        self.calls.append(url)
        n = len(self.calls)
        if self.clock is not None:
            self.clock.t += self.step
        if n in self.script:
            act = self.script[n]
            if isinstance(act, BaseException):
                raise act
            return act
        q = self.queries()[-1]
        syms = q["symbols"].split(",")
        start, end = datetime.fromisoformat(q["start"]), datetime.fromisoformat(q["end"])
        factor = 1.0 if q["adjustment"] == "raw" else 0.99
        rows = []
        for s in syms:
            d = start.date()
            while d <= end.date():
                if d.weekday() < 5:
                    for mm in self.MINUTES:
                        ns = et_ns(d, mm)
                        if start.timestamp() <= ns / 1e9 <= end.timestamp():
                            px = round((100 + d.toordinal() % 50 + (100 if s == "QQQ" else 0)) * factor, 4)
                            rows.append((s, {"t": iso_z(ns), "o": px, "h": px, "l": px, "c": px, "v": 100, "n": 5,
                                             "vw": px}))
                d = date.fromordinal(d.toordinal() + 1)
        off = int(q.get("page_token", 0))
        chunk = rows[off:off + self.page_size]
        bars = {}
        for s, b in chunk:
            bars.setdefault(s, []).append(b)
        nxt = str(off + self.page_size) if off + self.page_size < len(rows) else None
        body = json.dumps({"bars": bars, "next_page_token": nxt, "currency": "USD"}).encode()
        return 200, {}, body


def resp(status, msg="x"):
    return status, {}, json.dumps({"message": msg}).encode()


class Env:
    """A temp data dir + helpers to run the tool against a FakeBars transport."""

    def __init__(self, test):
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "s2"
        self.clock = FakeClock()
        self.lines = []

    def go(self, transport, **kw):
        kw.setdefault("today", TODAY)
        kw.setdefault("wallclock", lambda: WALL)
        client_kw = dict(keys=KEYS, clock=self.clock.now, sleep=self.clock.sleep, rng=random.Random(1),
                         wallclock=lambda: 1.7e9)
        return dl.run_download(self.dir, transport=transport, client_kw=client_kw, clock=self.clock.now,
                               out=self.lines.append, **kw)

    def state(self):
        return json.loads((self.dir / "run_state.json").read_text(encoding="utf-8"))

    def files(self):
        return sorted(p.relative_to(self.dir).as_posix() for p in self.dir.rglob("*") if p.is_file())


# ============================================================================================== END rule
class TestEndRule(unittest.TestCase):
    def test_weekend_goes_back_to_friday(self):
        self.assertEqual(dl.compute_end(date(2026, 10, 24), CAL), date(2026, 10, 23))   # Saturday
        self.assertEqual(dl.compute_end(date(2026, 10, 25), CAL), date(2026, 10, 23))   # Sunday
        self.assertEqual(dl.compute_end(date(2026, 10, 26), CAL), date(2026, 10, 23))   # Monday

    def test_today_a_trading_day_gives_the_previous_trading_day_not_today(self):
        self.assertEqual(dl.compute_end(date(2026, 10, 27), CAL), date(2026, 10, 26))   # Tuesday
        self.assertEqual(dl.compute_end(date(2026, 11, 25), CAL), date(2026, 11, 24))   # Wednesday

    def test_holidays_are_skipped(self):
        # Labor Day Monday 2026-09-07
        self.assertEqual(dl.compute_end(date(2026, 9, 8), CAL), date(2026, 9, 4))
        self.assertEqual(dl.compute_end(date(2026, 9, 7), CAL), date(2026, 9, 4))       # today itself a holiday
        # Thanksgiving Thursday 2026-11-26: the Friday after is an early close but a trading day
        self.assertEqual(dl.compute_end(date(2026, 11, 27), CAL), date(2026, 11, 25))
        self.assertEqual(dl.compute_end(date(2026, 11, 30), CAL), date(2026, 11, 27))

    def test_today_et_uses_new_york_date_not_utc(self):
        late = datetime(2026, 10, 28, 2, 0, tzinfo=timezone.utc)     # 22:00 on 2026-10-27 in New York
        self.assertEqual(dl.today_et(late), date(2026, 10, 27))
        self.assertEqual(dl.compute_end(dl.today_et(late), CAL), date(2026, 10, 26))


# ======================================================================================== run_config freeze
class TestRunConfig(unittest.TestCase):
    def setUp(self):
        self.env = Env(self)
        self.wall = datetime(2026, 10, 27, 15, 0, tzinfo=timezone.utc)

    def make(self, **kw):
        return dl.ensure_run_config(self.env.dir, wallclock=lambda: self.wall, **kw)

    def test_created_once_with_the_frozen_design(self):
        cfg = self.make()
        self.assertEqual(cfg["start"], "2016-01-04")
        self.assertEqual(cfg["end"], "2026-10-26")
        self.assertEqual(cfg["symbols"], ["SPY", "QQQ"])
        self.assertEqual(cfg["adjustments"], ["raw", "all"])
        self.assertEqual(cfg["timeframe"], "1Min")
        self.assertEqual(cfg["created_utc"], self.wall.isoformat())
        self.assertEqual(len(cfg["code_sha256"]), 64)
        self.assertEqual(json.loads((self.env.dir / "run_config.json").read_text(encoding="utf-8")), cfg)

    def test_reused_unchanged_on_a_later_date(self):
        cfg = self.make()
        raw = (self.env.dir / "run_config.json").read_bytes()
        later = dl.ensure_run_config(self.env.dir, today=date(2026, 12, 1), wallclock=lambda: datetime(
            2026, 12, 1, 15, 0, tzinfo=timezone.utc))
        self.assertEqual(later, cfg)
        self.assertEqual((self.env.dir / "run_config.json").read_bytes(), raw)

    def test_end_uses_the_new_york_date(self):
        self.wall = datetime(2026, 10, 28, 2, 0, tzinfo=timezone.utc)      # still 2026-10-27 in New York
        self.assertEqual(self.make()["end"], "2026-10-26")

    def test_conflicting_content_raises_and_the_file_is_not_touched(self):
        cfg = self.make()
        path = self.env.dir / "run_config.json"
        bad = [dict(cfg, symbols=["SPY"]), dict(cfg, adjustments=["raw"]), dict(cfg, start="2016-01-05"),
               dict(cfg, timeframe="5Min"), dict(cfg, end="2026-10-23"), dict(cfg, end="2026-10-27"),
               dict(cfg, extra=1), {k: v for k, v in cfg.items() if k != "code_sha256"}]
        for b in bad:
            path.write_text(json.dumps(b), encoding="utf-8")
            before = path.read_bytes()
            with self.assertRaises(dl.ConfigConflict, msg=str(b)):
                self.make()
            self.assertEqual(path.read_bytes(), before)
        path.write_text("not json", encoding="utf-8")
        with self.assertRaises(dl.ConfigConflict):
            self.make()
        self.assertEqual(path.read_text(encoding="utf-8"), "not json")

    def test_a_changed_code_hash_does_not_conflict(self):
        cfg = self.make()
        path = self.env.dir / "run_config.json"
        path.write_text(json.dumps(dict(cfg, code_sha256="0" * 64)), encoding="utf-8")
        self.assertEqual(self.make()["code_sha256"], "0" * 64)

    def test_run_refuses_a_conflicting_config_before_any_request(self):
        self.make()
        path = self.env.dir / "run_config.json"
        cfg = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps(dict(cfg, symbols=["SPY"])), encoding="utf-8")
        tr = FakeBars()
        with self.assertRaises(dl.ConfigConflict):
            self.env.go(tr)
        self.assertEqual(tr.calls, [])


# =========================================================================================== items / params
class TestItems(unittest.TestCase):
    def test_one_item_per_adjustment_and_month_with_clipping(self):
        items = dl.build_items(date(2016, 1, 4), date(2016, 3, 1), cal=CAL)
        self.assertEqual([i.id for i in items], ["raw/2016-01", "raw/2016-02", "raw/2016-03",
                                                 "all/2016-01", "all/2016-02", "all/2016-03"])
        jan, feb, mar = items[0], items[1], items[2]
        self.assertEqual((jan.first_day, jan.last_day), (date(2016, 1, 4), date(2016, 1, 31)))      # START clip
        self.assertEqual((feb.first_day, feb.last_day), (date(2016, 2, 1), date(2016, 2, 29)))      # leap month
        self.assertEqual((mar.first_day, mar.last_day), (date(2016, 3, 1), date(2016, 3, 1)))       # END clip

    def test_params_and_est_edt_offsets(self):
        items = {i.id: i for i in dl.build_items(date(2016, 1, 4), date(2016, 11, 30), cal=CAL)}
        self.assertEqual(items["raw/2016-01"].params, {
            "symbols": "SPY,QQQ", "timeframe": "1Min", "adjustment": "raw",
            "start": "2016-01-04T00:00:00-05:00", "end": "2016-01-31T23:59:59-05:00", "limit": 10000, "sort": "asc"})
        # DST starts 2016-03-13 and ends 2016-11-06: March ends in EDT (-04:00), November ends in EST (-05:00)
        self.assertEqual(items["all/2016-03"].params["start"], "2016-03-01T00:00:00-05:00")
        self.assertEqual(items["all/2016-03"].params["end"], "2016-03-31T23:59:59-04:00")
        self.assertEqual(items["raw/2016-10"].params["end"], "2016-10-31T23:59:59-04:00")
        self.assertEqual(items["raw/2016-11"].params["start"], "2016-11-01T00:00:00-04:00")
        self.assertEqual(items["raw/2016-11"].params["end"], "2016-11-30T23:59:59-05:00")
        # the nanosecond bounds agree with the strings
        self.assertEqual(items["raw/2016-01"].start_ns, int(datetime(2016, 1, 4, 5, 0, tzinfo=timezone.utc).timestamp()) * 10 ** 9)
        self.assertEqual(items["raw/2016-11"].end_ns, int(datetime(2016, 12, 1, 4, 59, 59, tzinfo=timezone.utc).timestamp()) * 10 ** 9)

    def test_end_clips_the_last_month_and_adjustment_is_always_explicit(self):
        items = dl.build_items(date(2016, 1, 4), date(2026, 10, 26), cal=CAL)
        self.assertEqual(len(items), 260)
        self.assertEqual(items[129].id, "raw/2026-10")
        self.assertEqual(items[129].params["end"], "2026-10-26T23:59:59-04:00")
        self.assertEqual(items[0].month, "2016-01")
        for it in items:
            self.assertIn(it.params["adjustment"], ("raw", "all"))
            self.assertEqual(it.params["limit"], 10000)
            self.assertEqual(it.params["sort"], "asc")
            self.assertEqual(it.params["symbols"], "SPY,QQQ")
        self.assertEqual({i.adjustment for i in items[:130]}, {"raw"})
        self.assertEqual({i.adjustment for i in items[130:]}, {"all"})

    def test_requests_go_through_the_client_with_feed_and_adjustment(self):
        env = Env(self)
        tr = FakeBars()
        env.go(tr, max_items=1)
        q = tr.queries()
        self.assertEqual(q[0]["adjustment"], "raw")
        self.assertEqual(q[0]["feed"], "sip")
        self.assertEqual(q[0]["asof"], "-")
        self.assertEqual(q[0]["symbols"], "SPY,QQQ")
        self.assertEqual(q[0]["start"], "2016-01-04T00:00:00-05:00")
        self.assertEqual(q[0]["end"], "2016-01-31T23:59:59-05:00")
        self.assertEqual((q[0]["limit"], q[0]["sort"], q[0]["timeframe"]), ("10000", "asc", "1Min"))
        self.assertNotIn("page_token", q[0])
        self.assertIn("page_token", q[1])
        for c in tr.calls:
            self.assertTrue(c.startswith(ac.BARS_URL + "?"))


# ========================================================================================== paging / save
class TestPagingAndSave(unittest.TestCase):
    def test_all_pages_saved_together_with_columns_dtypes_and_meta(self):
        env = Env(self)
        tr = FakeBars()
        self.assertEqual(env.go(tr), 0)
        self.assertEqual(len(tr.calls), 10)                       # 2 + 2 + 1 requests per adjustment
        df = pd.read_parquet(env.dir / "bars" / "raw" / "2016-01.parquet")
        self.assertEqual(list(df.columns), ["symbol", "t_ns", "o", "h", "l", "c", "v", "n", "vw"])
        self.assertEqual(str(df["t_ns"].dtype), "int64")
        self.assertEqual(str(df["v"].dtype), "int64")
        self.assertEqual(str(df["n"].dtype), "int64")
        for c in ("o", "h", "l", "c", "vw"):
            self.assertEqual(str(df[c].dtype), "float64")
        self.assertEqual(len(df), 160)                            # 20 weekdays x 4 minutes x 2 symbols, 2 pages
        self.assertEqual(df["symbol"].value_counts().to_dict(), {"SPY": 80, "QQQ": 80})
        self.assertEqual(int(df["t_ns"].iloc[0]), et_ns(date(2016, 1, 4), 570))
        # extended-hours-style minutes are kept: nothing is filtered by the tool
        self.assertEqual(sorted(set(((df["t_ns"] - df["t_ns"].min()) // 1).tolist()))[0], 0)
        meta = json.loads((env.dir / "bars" / "raw" / "2016-01.meta.json").read_text(encoding="utf-8"))
        self.assertEqual((meta["status"], meta["pages"], meta["requests"], meta["rows"]), ("ok", 2, 2, 160))
        self.assertEqual(meta["rows_per_symbol"], {"QQQ": 80, "SPY": 80})
        self.assertEqual(meta["first_t_ns"], int(df["t_ns"].min()))
        self.assertEqual(meta["last_t_ns"], int(df["t_ns"].max()))
        self.assertEqual(meta["params"]["adjustment"], "raw")
        self.assertIn("seconds", meta)
        # the all-adjustment prices differ (fake factor 0.99): the two series are stored separately
        dfa = pd.read_parquet(env.dir / "bars" / "all" / "2016-01.parquet")
        self.assertAlmostEqual(float(dfa["c"].iloc[0]), round(float(df["c"].iloc[0]) * 0.99, 4), places=4)

    def test_partial_item_is_never_marked_done(self):
        env = Env(self)
        tr = FakeBars(script={2: resp(401, "forbidden")})         # page 1 of raw/2016-01 ok, page 2 rejected
        self.assertEqual(env.go(tr), 1)
        self.assertEqual(env.files(), ["run_config.json", "run_state.json"])
        self.assertFalse(any(p.endswith(".parquet") or p.endswith(".meta.json") for p in env.files()))
        st = env.state()["history"][-1]
        self.assertEqual(st["aborted_items"], [{"id": "raw/2016-01", "requests": 2}])
        self.assertEqual(st["items_fetched"], [])

    def test_parquet_without_meta_is_not_done_and_is_refetched(self):
        env = Env(self)
        real = dl.atomic_write_text

        def fail_meta(path, text):
            if str(path).endswith(".meta.json"):
                raise OSError("disk full")
            return real(path, text)

        with mock.patch.object(dl, "atomic_write_text", fail_meta):
            self.assertEqual(env.go(FakeBars()), 1)
        self.assertEqual(env.state()["history"][-1]["stop_kind"], "error")
        self.assertTrue((env.dir / "bars" / "raw" / "2016-01.parquet").is_file())
        self.assertFalse((env.dir / "bars" / "raw" / "2016-01.meta.json").exists())
        item = dl.build_items(date(2016, 1, 4), date(2016, 3, 1), cal=CAL)[0]
        self.assertFalse(dl.is_done(env.dir, item))
        tr = FakeBars()
        self.assertEqual(env.go(tr), 0)
        self.assertEqual(tr.queries()[0]["adjustment"], "raw")     # raw/2016-01 was fetched again
        self.assertTrue(dl.is_done(env.dir, item))

    def test_meta_with_a_missing_or_different_parquet_is_not_done(self):
        env = Env(self)
        env.go(FakeBars(), max_items=1)
        item = dl.build_items(date(2016, 1, 4), date(2016, 3, 1), cal=CAL)[0]
        self.assertTrue(dl.is_done(env.dir, item))
        pq = env.dir / "bars" / "raw" / "2016-01.parquet"
        df = pd.read_parquet(pq)
        df.iloc[:10].to_parquet(pq, index=False)                  # row count no longer matches the meta
        self.assertFalse(dl.is_done(env.dir, item))
        pq.unlink()
        self.assertFalse(dl.is_done(env.dir, item))

    def test_bad_responses_are_not_saved(self):
        for name, mut in (("duplicate", lambda b: b["bars"]["SPY"].append(dict(b["bars"]["SPY"][0]))),
                          ("outside window", lambda b: b["bars"]["SPY"][0].update(t="2015-12-01T15:00:00Z")),
                          ("missing field", lambda b: b["bars"]["SPY"][0].pop("vw")),
                          ("unexpected symbol", lambda b: b["bars"].update(AAPL=[b["bars"]["SPY"][0]]))):
            with self.subTest(name):
                env = Env(self)
                inner = FakeBars(page_size=1000)

                def tr(method, url, headers, timeout, inner=inner, mut=mut):
                    status, h, body = inner(method, url, headers, timeout)
                    b = json.loads(body)
                    mut(b)
                    return status, h, json.dumps(b).encode()

                self.assertEqual(env.go(tr), 1)
                self.assertEqual(env.state()["history"][-1]["stop_kind"], "error")
                self.assertFalse(any(p.endswith(".parquet") for p in env.files()))


# ================================================================================================ resume
class TestResume(unittest.TestCase):
    def test_finished_items_are_skipped_and_no_client_is_built(self):
        env = Env(self)
        first = FakeBars()
        self.assertEqual(env.go(first), 0)
        st1 = env.state()
        self.assertEqual(len(first.calls), 10)
        with mock.patch.object(dl, "AlpacaClient", side_effect=AssertionError("client must not be built")):
            second = FakeBars()
            self.assertEqual(env.go(second), 0)
        self.assertEqual(second.calls, [])
        st2 = env.state()
        self.assertEqual(len(st2["history"]), 2)
        self.assertEqual(st2["history"][0], st1["history"][0])           # earlier entries are never rewritten
        self.assertEqual(st2["history"][1]["requests"], 0)
        self.assertEqual(st2["history"][1]["items_skipped_cached"], 6)
        self.assertEqual(st2["history"][1]["status"], "complete")
        self.assertEqual(st2["cumulative"]["requests"], 10)

    def test_previous_invocation_entries_are_append_only(self):
        env = Env(self)
        env.go(FakeBars(), max_items=1)
        h1 = env.state()["history"][0]
        env.go(FakeBars(), max_items=1)
        hist = env.state()["history"]
        self.assertEqual(len(hist), 2)
        self.assertEqual(hist[0], h1)
        self.assertEqual(hist[0]["status"], "limited")
        self.assertEqual(hist[0]["items_fetched"], ["raw/2016-01"])
        self.assertEqual(hist[1]["items_fetched"], ["raw/2016-02"])

    def test_corrupt_state_refuses_instead_of_resetting_the_budget(self):
        env = Env(self)
        env.go(FakeBars(), max_items=1)
        (env.dir / "run_state.json").write_text("{broken", encoding="utf-8")
        tr = FakeBars()
        with self.assertRaises(dl.StateError):
            env.go(tr)
        self.assertEqual(tr.calls, [])
        (env.dir / "run_state.json").write_text(json.dumps({"history": [{"requests": "x"}]}), encoding="utf-8")
        with self.assertRaises(dl.StateError):
            env.go(tr)
        self.assertEqual(tr.calls, [])


# ================================================================================================= caps
class TestBudget(unittest.TestCase):
    def test_request_cap_is_cumulative_across_invocations(self):
        env = Env(self)
        tr = FakeBars()
        # invocation 1: cap 3 -> raw/2016-01 (2 requests), raw/2016-02 page 1 (3rd), page 2 refused
        self.assertEqual(env.go(tr, max_requests=3), 1)
        self.assertEqual(len(tr.calls), 3)
        h = env.state()["history"]
        self.assertEqual((h[0]["requests"], h[0]["stop_kind"]), (3, "budget_requests"))
        self.assertEqual(h[0]["aborted_items"], [{"id": "raw/2016-02", "requests": 1}])
        self.assertEqual(h[0]["items_fetched"], ["raw/2016-01"])
        # invocation 2: cap 6 in total -> only 3 more attempts: raw/2016-02 again (2) and raw/2016-03 (1)
        self.assertEqual(env.go(tr, max_requests=6), 1)
        self.assertEqual(len(tr.calls), 6)
        h = env.state()["history"]
        self.assertEqual((h[1]["requests"], h[1]["stop_kind"]), (3, "budget_requests"))
        self.assertEqual(h[1]["items_fetched"], ["raw/2016-02", "raw/2016-03"])
        meta = json.loads((env.dir / "bars" / "raw" / "2016-02.meta.json").read_text(encoding="utf-8"))
        self.assertEqual((meta["requests"], meta["requests_aborted_earlier"], meta["requests_incl_aborted_earlier"]),
                         (2, 1, 3))
        # invocation 3: cap 6 again -> already spent: zero requests
        self.assertEqual(env.go(tr, max_requests=6), 1)
        self.assertEqual(len(tr.calls), 6)
        self.assertEqual(env.state()["history"][2]["requests"], 0)
        # invocation 4: the default cap finishes the other 5 requests
        self.assertEqual(env.go(tr), 0)
        self.assertEqual(len(tr.calls), 11)                       # 10 needed + 1 wasted on the aborted item
        st = env.state()
        self.assertEqual(st["cumulative"]["requests"], 11)
        self.assertEqual(st["cumulative"]["invocations"], 4)

    def test_time_cap_is_cumulative_across_invocations(self):
        env = Env(self)
        tr = FakeBars(clock=env.clock, step=10.0)
        self.assertEqual(env.go(tr, max_seconds=25), 1)           # calls at t=0, 10, 20; the 4th at 30 > 25 is refused
        self.assertEqual(len(tr.calls), 3)
        h = env.state()["history"][0]
        self.assertEqual(h["stop_kind"], "budget_time")
        self.assertEqual(h["seconds"], 30.0)
        # 30 s are spent; a cap of 35 leaves 5 s: one call (t=30) is allowed, the next (t=40) is refused
        self.assertEqual(env.go(tr, max_seconds=35), 1)
        self.assertEqual(len(tr.calls), 4)
        self.assertEqual(env.state()["history"][1]["stop_kind"], "budget_time")
        # 40 s spent in total: a cap of 40 means nothing is left
        self.assertEqual(env.go(tr, max_seconds=40), 1)
        self.assertEqual(len(tr.calls), 4)

    def test_caps_cannot_be_raised(self):
        env = Env(self)
        env.go(FakeBars(), max_requests=5000, max_seconds=99999, max_items=1)
        caps = env.state()["history"][0]["caps"]
        self.assertEqual(caps, {"max_requests": 1200, "max_seconds": 2700})
        self.assertEqual((dl.MAX_REQUESTS, dl.MAX_SECONDS), (1200, 2700))
        p = dl.build_parser()
        self.assertEqual(p.parse_args(["run", "--max-requests", "100"]).max_requests, 100)
        self.assertEqual(p.parse_args(["run"]).max_requests, 1200)
        self.assertEqual(p.parse_args(["run"]).max_seconds, 2700)
        for bad in (["run", "--max-requests", "1201"], ["run", "--max-seconds", "2701"],
                    ["run", "--max-requests", "0"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                p.parse_args(bad)


class TestStops(unittest.TestCase):
    def test_first_429_stops_without_any_sleep_or_retry(self):
        env = Env(self)
        tr = FakeBars(script={1: resp(429, "too many")})
        self.assertEqual(env.go(tr), 1)
        self.assertEqual(len(tr.calls), 1)
        self.assertEqual(env.clock.sleeps, [])
        h = env.state()["history"][0]
        self.assertEqual((h["stop_kind"], h["n429"], h["requests"]), ("rate_limited", 1, 1))
        self.assertEqual(h["http_statuses"], {"429": 1})
        self.assertEqual(h["status"], "stopped")

    def test_429_after_successes_discards_the_partial_item_and_stops(self):
        env = Env(self)
        tr = FakeBars(script={2: resp(429)})
        self.assertEqual(env.go(tr), 1)
        self.assertEqual(len(tr.calls), 2)
        self.assertEqual(env.clock.sleeps, [])
        self.assertEqual(env.state()["history"][0]["aborted_items"], [{"id": "raw/2016-01", "requests": 2}])
        self.assertFalse(any(p.endswith(".parquet") for p in env.files()))

    def test_401_and_403_stop_at_once(self):
        for status in (401, 403):
            with self.subTest(status):
                env = Env(self)
                tr = FakeBars(script={1: resp(status, "forbidden")})
                self.assertEqual(env.go(tr), 1)
                self.assertEqual(len(tr.calls), 1)
                self.assertEqual(env.clock.sleeps, [])
                h = env.state()["history"][0]
                self.assertEqual(h["stop_kind"], "auth")
                self.assertIn("HTTP %d" % status, h["stop_reason"])

    def test_retries_exhausted_stops(self):
        env = Env(self)
        tr = FakeBars(script={i: resp(500, "boom") for i in range(1, 20)})
        self.assertEqual(env.go(tr), 1)
        self.assertEqual(len(tr.calls), ac.MAX_TRIES)
        h = env.state()["history"][0]
        self.assertEqual(h["stop_kind"], "retries_exhausted")
        self.assertEqual(h["requests"], ac.MAX_TRIES)             # every retry attempt is counted

    def test_other_http_errors_and_unexpected_errors_stop(self):
        env = Env(self)
        self.assertEqual(env.go(FakeBars(script={1: resp(400, "bad request")})), 1)
        self.assertEqual(env.state()["history"][0]["stop_kind"], "api_error")
        env = Env(self)
        self.assertEqual(env.go(FakeBars(script={1: (200, {}, b'{"nope": 1}')})), 1)
        self.assertEqual(env.state()["history"][0]["stop_kind"], "error")

    def test_secrets_never_reach_state_or_output(self):
        env = Env(self)
        env.go(FakeBars(script={1: resp(401, "bad key " + KEYS["ALPACA_API_KEY"])}))
        blob = json.dumps(env.state()) + "\n".join(env.lines)
        self.assertNotIn(KEYS["ALPACA_API_KEY"], blob)
        self.assertNotIn(KEYS["ALPACA_SECRET_KEY"], blob)

    def test_interrupt_is_accounted_and_reraised(self):
        env = Env(self)
        tr = FakeBars(script={2: KeyboardInterrupt()})
        with self.assertRaises(KeyboardInterrupt):
            env.go(tr)
        self.assertEqual(len(tr.calls), 2)
        h = env.state()["history"][0]
        self.assertEqual((h["status"], h["stop_kind"], h["requests"]), ("interrupted", "interrupted", 2))
        self.assertEqual(h["aborted_items"], [{"id": "raw/2016-01", "requests": 2}])
        self.assertFalse(any(p.endswith(".parquet") for p in env.files()))
        # the two attempts count against the next invocation's cumulative cap
        tr2 = FakeBars()
        self.assertEqual(env.go(tr2, max_requests=2), 1)
        self.assertEqual(tr2.calls, [])
        # ... and a normal resume finishes the work
        self.assertEqual(env.go(tr2), 0)
        self.assertEqual(len(tr2.calls), 10)

    def test_a_base_exception_in_the_transport_is_counted_too(self):
        env = Env(self)
        with self.assertRaises(SystemExit):
            env.go(FakeBars(script={1: SystemExit(3)}))
        h = env.state()["history"][0]
        self.assertEqual((h["status"], h["requests"]), ("interrupted", 1))

    def test_single_connection_sequential(self):
        env = Env(self)
        active = []
        peak = [0]
        inner = FakeBars()

        def tr(method, url, headers, timeout):
            active.append(1)
            peak[0] = max(peak[0], len(active))
            try:
                return inner(method, url, headers, timeout)
            finally:
                active.pop()

        env.go(tr)
        self.assertEqual(peak[0], 1)

    def test_max_items_stops_cleanly(self):
        env = Env(self)
        tr = FakeBars()
        self.assertEqual(env.go(tr, max_items=2), 0)
        h = env.state()["history"][0]
        self.assertEqual((h["status"], h["items_fetched"]), ("limited", ["raw/2016-01", "raw/2016-02"]))
        self.assertEqual(len(tr.calls), 4)


# ================================================================================================== plan
class TestPlan(unittest.TestCase):
    def test_plan_builds_no_client_and_writes_nothing(self):
        env = Env(self)
        out = []
        with mock.patch.object(dl, "AlpacaClient", side_effect=AssertionError("no client in plan")), \
                mock.patch.object(dl, "TransportGuard", side_effect=AssertionError("no guard in plan")), \
                mock.patch.object(ac, "_urllib_transport", side_effect=AssertionError("no network in plan")):
            info = dl.run_plan(env.dir, today=TODAY, out=out.append)
        self.assertFalse(env.dir.exists())
        self.assertFalse(env.dir.parent.joinpath("s2").exists())
        self.assertEqual(info["end"], date(2016, 3, 1))
        text = "\n".join(out)
        self.assertIn("END (computed, NOT frozen): 2016-03-01", text)
        self.assertIn("request items: 6", text)
        self.assertIn("raw/2016-01", text)
        self.assertIn("all/2016-03", text)
        self.assertIn("request estimate", text)
        self.assertEqual(info["estimate_ceil"], sum(i.est_pages for i in info["items"]))

    def test_plan_estimate_for_the_real_window(self):
        out = []
        info = dl.run_plan(Path(tempfile.gettempdir()) / "no_such_s2_dir_for_plan_test", today=date(2026, 10, 27),
                           brief=True, out=out.append)
        self.assertEqual(info["end"], date(2026, 10, 26))
        self.assertEqual(len(info["items"]), 260)
        self.assertAlmostEqual(info["estimate_formula"], 870.0, delta=1.0)     # the plan's ~870
        self.assertLessEqual(info["estimate_ceil"], dl.MAX_REQUESTS)
        self.assertGreaterEqual(info["estimate_ceil"], info["estimate_formula"])

    def test_plan_reports_the_frozen_end_when_a_config_exists(self):
        env = Env(self)
        dl.ensure_run_config(env.dir, today=TODAY, wallclock=lambda: WALL)
        out = []
        info = dl.run_plan(env.dir, today=date(2026, 10, 27), out=out.append)
        text = "\n".join(out)
        self.assertIn("END (computed, NOT frozen): 2026-10-26", text)
        self.assertIn("frozen END = 2016-03-01", text)
        self.assertEqual(info["items"][-1].last_day, date(2016, 3, 1))
        self.assertEqual(sorted(p.name for p in env.dir.iterdir()), ["run_config.json"])

    def test_cli_plan_runs_and_does_not_create_the_data_dir(self):
        env = Env(self)
        buf = io.StringIO()
        with mock.patch.object(dl, "DATA_DIR", env.dir), contextlib.redirect_stdout(buf):
            self.assertEqual(dl.main(["plan", "--today", "2016-03-02", "--brief"]), 0)
        self.assertIn("2016-03-01", buf.getvalue())
        self.assertFalse(env.dir.exists())


# =================================================================================================== qa
def bars_frame(rows):
    """rows: iterable of (symbol, date, minute_of_day, close)."""
    recs = [(s, et_ns(d, m), c, c, c, c, 100, 1, c) for s, d, m, c in rows]
    return pd.DataFrame(recs, columns=list(dl.BAR_DTYPES)).astype(dl.BAR_DTYPES)


class TestQa(unittest.TestCase):
    D = [date(2016, 1, 4), date(2016, 1, 5), date(2016, 1, 6), date(2016, 1, 7), date(2016, 1, 8), date(2016, 1, 11)]

    def build_cache(self, env):
        """END = 2016-01-11 (6 trading days). Planted defects (all in comments below)."""
        cfg = dl.ensure_run_config(env.dir, today=date(2016, 1, 12), wallclock=lambda: datetime(
            2016, 1, 12, 15, 0, tzinfo=timezone.utc))
        self.assertEqual(cfg["end"], "2016-01-11")
        items = {i.id: i for i in dl.build_items(date(2016, 1, 4), date(2016, 1, 11), cal=CAL)}
        self.assertEqual(sorted(items), ["all/2016-01", "raw/2016-01"])
        ratio = {"SPY": {date(2016, 1, 4): .995, date(2016, 1, 5): .995, date(2016, 1, 6): .995,
                         date(2016, 1, 7): .998, date(2016, 1, 8): .998, date(2016, 1, 11): .998 * 1.0001},
                 "QQQ": {d: (1.0 if d == date(2016, 1, 11) else 0.5) for d in self.D}}
        base = {"SPY": 100.0, "QQQ": 200.0}
        for adj in ("raw", "all"):
            rows = []
            for sym in ("SPY", "QQQ"):
                for i, d in enumerate(self.D):
                    if adj == "raw" and sym == "QQQ" and d == date(2016, 1, 6):
                        continue                                            # QQQ raw: whole session missing
                    px = base[sym] + i
                    px = px if adj == "raw" else px * ratio[sym][d]
                    for m in range(570, 960):
                        if adj == "raw" and sym == "SPY" and d == date(2016, 1, 6) and m == 600:
                            continue                                        # SPY raw: 10:00 missing on 01-06
                        if adj == "raw" and sym == "SPY" and d == date(2016, 1, 7) and m == 930:
                            continue                                        # SPY raw: 15:30 missing on 01-07 (D-Q54)
                        if adj == "all" and sym == "SPY" and d == date(2016, 1, 8) and m == 959:
                            continue                                        # SPY all: 15:59 missing on 01-08 (D-Q54)
                        rows.append((sym, d, m, px))
                if adj == "raw" and sym == "SPY":
                    rows.append((sym, date(2016, 1, 9), 600, 99.0))         # a bar on a Saturday: extra day
                    rows.append((sym, date(2016, 1, 5), 4 * 60, 98.0))      # extended-hours bar: kept, not counted
            df = bars_frame(rows)
            it = items["%s/2016-01" % adj]
            dl.store_item(env.dir, it, df, 1, 1, 0, 0.1, 0)
        return cfg

    def test_qa_on_a_synthetic_cache(self):
        env = Env(self)
        self.build_cache(env)
        daily = Path(env.tmp.name) / "daily.parquet"
        pd.DataFrame({"symbol": ["SPY", "SPY", "SPY", "QQQ"], "date": ["2016-01-04", "2016-01-05", "2016-02-01", "2016-01-04"],
                      "c": [100.01, 101.0, 5.0, 200.0]}).to_parquet(daily)
        res = dl.run_qa(env.dir, daily, out=lambda s: None)
        on_disk = json.loads((env.dir / "qa.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["config"]["end"], "2016-01-11")
        self.assertEqual(on_disk["calendar"]["trading_days"], 6)
        self.assertTrue(on_disk["cache"]["raw"]["complete"])

        spy = on_disk["by_adjustment"]["raw"]["SPY"]
        self.assertEqual(spy["sessions"]["calendar_trading_days"], 6)
        self.assertEqual(spy["sessions"]["present"], 6)
        self.assertEqual(spy["sessions"]["missing_days"], [])
        self.assertEqual(spy["sessions"]["extra_days"], {"2016-01-09": {"bars": 1, "regular_session_bars": 1}})
        # per-session regular-hours counts and missing minutes
        det = spy["regular_session"]["days"]
        self.assertEqual(sorted(det), ["2016-01-06", "2016-01-07"])
        self.assertEqual(det["2016-01-06"]["regular_bars"], 389)
        self.assertEqual(det["2016-01-06"]["expected"], 390)
        self.assertEqual(det["2016-01-06"]["missing_minutes"], ["10:00"])
        self.assertEqual(det["2016-01-07"]["missing_minutes"], ["15:30"])
        self.assertEqual(spy["regular_session"]["days_complete"], 4)         # the 04:00 bar on 01-05 does not count
        self.assertEqual(spy["regular_session"]["total_missing_minutes"], 2)
        # D-Q54 list for SPY raw: only 01-07 (t_1530)
        self.assertEqual(spy["d_q54"]["list"], [{"date": "2016-01-07", "prev_date": "2016-01-06", "missing": ["t_1530"]}])
        self.assertEqual(spy["d_q54"]["days_evaluated"], 5)
        # QQQ raw: session 01-06 missing -> missing day; D-Q54: 01-06 (all t bars) and 01-07 (prev 15:59)
        qraw = on_disk["by_adjustment"]["raw"]["QQQ"]
        self.assertEqual(qraw["sessions"]["missing_days"], ["2016-01-06"])
        self.assertEqual(qraw["sessions"]["per_year"]["2016"], {"calendar_days": 6, "present": 5, "missing": 1, "extra": 0})
        self.assertEqual(qraw["d_q54"]["list"], [
            {"date": "2016-01-06", "prev_date": "2016-01-05", "missing": ["t_1529", "t_1530", "t_1559"]},
            {"date": "2016-01-07", "prev_date": "2016-01-06", "missing": ["prev_1559"]}])
        # SPY all: 15:59 missing on 01-08 -> 01-08 (t_1559) and 01-11 (prev_1559)
        self.assertEqual(on_disk["by_adjustment"]["all"]["SPY"]["d_q54"]["list"], [
            {"date": "2016-01-08", "prev_date": "2016-01-07", "missing": ["t_1559"]},
            {"date": "2016-01-11", "prev_date": "2016-01-08", "missing": ["prev_1559"]}])
        union = {e["date"]: e["missing"] for e in on_disk["d_q54_union"]["SPY"]["list"]}
        self.assertEqual(union, {"2016-01-07": ["raw:t_1530"], "2016-01-08": ["all:t_1559"],
                                 "2016-01-11": ["all:prev_1559"]})

        # dividend-like step: SPY ratio .995 -> .998 on 2016-01-07 (+0.3015 %); the .01 % step on 01-11 is below 0.05 %
        r = on_disk["ratio_raw_vs_all"]["SPY"]
        self.assertEqual([c["date"] for c in r["candidate_ex_dividend_days"]], ["2016-01-07"])
        self.assertAlmostEqual(r["candidate_ex_dividend_days"][0]["step_pct"], (.998 / .995 - 1) * 100, places=6)
        self.assertFalse(r["candidate_ex_dividend_days"][0]["possible_split"])
        self.assertEqual(r["possible_split_days"], [])
        # split-like step: QQQ ratio .5 -> 1.0 (+100 %) on 2016-01-11, flagged; the raw 01-06 session is missing so the
        # previous available ratio day for 01-07 is 01-05 (no step there)
        q = on_disk["ratio_raw_vs_all"]["QQQ"]
        self.assertEqual([c["date"] for c in q["candidate_ex_dividend_days"]], ["2016-01-11"])
        self.assertTrue(q["candidate_ex_dividend_days"][0]["possible_split"])
        self.assertEqual([c["date"] for c in q["possible_split_days"]], ["2016-01-11"])
        self.assertAlmostEqual(q["possible_split_days"][0]["step_pct"], 100.0, places=6)

        # daily close check (information only): SPY raw 15:59 close 100 on 01-04 vs 100.01, 101 on 01-05 vs 101.0;
        # the 2016-02-01 row is after END and ignored
        d = on_disk["daily_close_check"]["SPY"]
        want = abs((100.0 - 100.01) / 100.01 * 1e4)
        self.assertEqual(d["n_days"], 2)
        self.assertAlmostEqual(d["abs_bps_max"], want, places=6)
        self.assertAlmostEqual(d["abs_bps_median"], want / 2, places=6)
        self.assertAlmostEqual(d["abs_bps_p90"], want * 0.9, places=6)
        self.assertEqual(d["worst_date"], "2016-01-04")
        self.assertEqual(on_disk["daily_close_check"]["QQQ"]["n_days"], 1)
        self.assertEqual(res["config"], on_disk["config"])

    def test_qa_marks_an_incomplete_cache_and_a_missing_daily_file(self):
        env = Env(self)
        self.build_cache(env)
        (env.dir / "bars" / "all" / "2016-01.meta.json").unlink()          # the 'all' month is no longer done
        res = dl.run_qa(env.dir, Path(env.tmp.name) / "nope.parquet", out=lambda s: None)
        self.assertEqual(res["cache"]["all"], {"months_done": 0, "months_expected": 1, "months_missing": ["2016-01"],
                                               "complete": False})
        self.assertEqual(res["cache"]["raw"]["complete"], True)
        self.assertFalse(res["daily_close_check"]["SPY"]["available"])
        self.assertEqual(res["by_adjustment"]["all"]["SPY"]["sessions"]["present"], 0)

    def test_early_close_session_and_d_q19_exemption(self):
        cal = {date(2016, 1, 6): EARLY}
        tdays = [date(2016, 1, 4), date(2016, 1, 5), date(2016, 1, 6), date(2016, 1, 7), date(2016, 1, 8)]
        rows = []
        for d in tdays:
            last = 779 if d == date(2016, 1, 6) else 959
            for m in range(570, last + 1):
                if d == date(2016, 1, 6) and m == 779:
                    continue                                                # early close: 12:59 bar missing
                rows.append(("SPY", d, m, 50.0))
        rows.append(("SPY", date(2016, 1, 6), 13 * 60 + 30, 50.0))          # post-close print: not a regular bar
        res, close_last, labels = dl.analyse_symbol(bars_frame(rows), tdays, cal)
        det = res["regular_session"]["days"]
        self.assertEqual(list(det), ["2016-01-06"])
        self.assertEqual((det["2016-01-06"]["expected"], det["2016-01-06"]["regular_bars"]), (210, 209))
        self.assertEqual(det["2016-01-06"]["missing_minutes"], ["12:59"])
        self.assertTrue(det["2016-01-06"]["early_close"])
        self.assertNotIn(date(2016, 1, 6), close_last)                      # no 12:59 bar -> no close for that day
        # t = 01-06 (early close) and t = 01-07 (day after) are exempt (D-Q19); only 01-05 and 01-08 are evaluated
        chk = dl.d_q54_check(tdays, cal, labels)
        self.assertEqual((chk["days_evaluated"], chk["days_skipped_d_q19_early_close_or_day_after"]), (2, 2))
        self.assertEqual(chk["days_missing_any"], 0)


# ================================================================================ fix batch (verifier notes 1-5)
class TestNullValues(unittest.TestCase):
    def mutated(self, field, value):
        env = Env(self)
        inner = FakeBars(page_size=1000)

        def tr(method, url, headers, timeout):
            status, h, body = inner(method, url, headers, timeout)
            b = json.loads(body)
            old = json.dumps(b["bars"]["SPY"][0][field])
            text = body.decode().replace('"%s": %s' % (field, old), '"%s": %s' % (field, value), 1)
            return status, h, text.encode()

        return env, env.go(tr)

    def test_null_or_nan_in_any_field_stops_and_nothing_is_saved(self):
        for field in ("o", "h", "l", "c", "vw", "v", "n", "t"):
            for value in ("null", "NaN"):
                with self.subTest(field=field, value=value):
                    env, rc = self.mutated(field, value)
                    self.assertEqual(rc, 1)
                    h = env.state()["history"][-1]
                    self.assertEqual(h["stop_kind"], "error")
                    self.assertFalse(any(p.endswith(".parquet") or p.endswith(".meta.json") for p in env.files()))

    def test_normalize_page_rejects_null_nan_and_inf(self):
        good = {"t": "2016-01-04T14:30:00Z", "o": 1.0, "h": 1.0, "l": 1.0, "c": 1.0, "v": 5, "n": 1, "vw": 1.0}
        self.assertEqual(len(dl.normalize_page({"bars": {"SPY": [good]}})), 1)
        for f, v in (("c", None), ("c", float("nan")), ("vw", None), ("v", None), ("n", None), ("o", float("inf")),
                     ("h", None), ("l", float("nan"))):
            with self.subTest(f=f, v=v), self.assertRaises(ValueError):
                dl.normalize_page({"bars": {"SPY": [dict(good, **{f: v})]}})


class TestEmptyResponse(unittest.TestCase):
    def test_zero_bars_for_a_month_with_trading_days_stops_and_is_not_done(self):
        env = Env(self)
        tr = FakeBars(script={1: (200, {}, json.dumps({"bars": {}, "next_page_token": None}).encode())})
        self.assertEqual(env.go(tr), 1)
        h = env.state()["history"][0]
        self.assertEqual((h["status"], h["stop_kind"]), ("stopped", "empty_response"))
        self.assertIn("raw/2016-01", h["stop_reason"])
        self.assertEqual(h["aborted_items"], [{"id": "raw/2016-01", "requests": 1}])
        self.assertEqual(len(tr.calls), 1)
        self.assertFalse(any(p.endswith(".parquet") or p.endswith(".meta.json") for p in env.files()))

    def test_a_month_without_trading_days_cannot_be_built(self):
        with self.assertRaises(ValueError):
            dl.build_items(date(2016, 1, 9), date(2016, 1, 10), cal=CAL)       # Saturday..Sunday


class TestRefusalsBeforeFreezingEnd(unittest.TestCase):
    def test_corrupt_run_state_does_not_create_run_config(self):
        env = Env(self)
        env.dir.mkdir(parents=True)
        (env.dir / "run_state.json").write_text("{broken", encoding="utf-8")
        tr = FakeBars()
        with self.assertRaises(dl.StateError):
            env.go(tr)
        self.assertEqual(tr.calls, [])
        self.assertFalse((env.dir / "run_config.json").exists())
        self.assertEqual(env.files(), ["run_state.json"])

    def test_bad_only_does_not_create_run_config_or_build_a_client(self):
        for only in (["raw/2016-04"], ["raw/2015-12"], ["split/2016-01"], ["raw/2016-1"], ["nonsense"],
                     ["raw/2016-01", "raw/2016-01"], ["raw/2016-01", "all/2016-13"]):
            with self.subTest(only=only):
                env = Env(self)
                tr = FakeBars()
                with mock.patch.object(dl, "AlpacaClient", side_effect=AssertionError("no client")), \
                        self.assertRaises(dl.SelectionError):
                    env.go(tr, only=only)
                self.assertEqual(tr.calls, [])
                self.assertFalse(env.dir.exists() and (env.dir / "run_config.json").exists())

    def test_cli_exit_code_2_for_bad_only_and_corrupt_state(self):
        env = Env(self)
        buf = io.StringIO()
        with mock.patch.object(dl, "DATA_DIR", env.dir), \
                mock.patch.object(ac, "_urllib_transport", side_effect=AssertionError("no network")), \
                contextlib.redirect_stdout(buf):
            self.assertEqual(dl.main(["run", "--only", "raw/2016-01", "raw/2016-01"]), 2)
            self.assertFalse(env.dir.exists())
            env.dir.mkdir(parents=True, exist_ok=True)
            (env.dir / "run_state.json").write_text("nope", encoding="utf-8")
            self.assertEqual(dl.main(["run"]), 2)
        self.assertIn("REFUSED", buf.getvalue())
        self.assertFalse((env.dir / "run_config.json").exists())


class TestOnly(unittest.TestCase):
    def test_only_fetches_exactly_those_items_in_the_given_order(self):
        env = Env(self)
        tr = FakeBars()
        self.assertEqual(env.go(tr, only=["raw/2016-02", "all/2016-01"]), 0)
        q = tr.queries()
        self.assertEqual([(x["adjustment"], x["start"][:7]) for x in q if "page_token" not in x],
                         [("raw", "2016-02"), ("all", "2016-01")])
        self.assertEqual(len(tr.calls), 4)
        self.assertEqual(env.state()["history"][0]["items_fetched"], ["raw/2016-02", "all/2016-01"])
        self.assertEqual([p for p in env.files() if p.endswith(".parquet")],
                         ["bars/all/2016-01.parquet", "bars/raw/2016-02.parquet"])

    def test_only_uses_the_same_caps_and_accounting(self):
        env = Env(self)
        tr = FakeBars()
        self.assertEqual(env.go(tr, only=["raw/2016-01", "raw/2016-02"], max_requests=3), 1)
        self.assertEqual(len(tr.calls), 3)
        h = env.state()["history"][0]
        self.assertEqual((h["stop_kind"], h["requests"], h["caps"]["max_requests"]), ("budget_requests", 3, 3))
        self.assertEqual(env.state()["cumulative"]["requests"], 3)

    def test_only_skips_an_already_finished_item(self):
        env = Env(self)
        env.go(FakeBars(), only=["raw/2016-01"])
        tr = FakeBars()
        self.assertEqual(env.go(tr, only=["raw/2016-01", "raw/2016-03"]), 0)
        self.assertEqual(len(tr.calls), 1)                    # only raw/2016-03 (1 day, 1 page)
        self.assertEqual(env.state()["history"][1]["items_fetched"], ["raw/2016-03"])
        self.assertEqual(env.state()["history"][1]["items_skipped_cached"], 1)

    def test_summary_prints_rows_per_symbol_per_symbol_day_and_pages(self):
        env = Env(self)
        env.go(FakeBars(), only=["raw/2016-02"])               # 21 weekdays x 4 bars x 2 symbols = 168 rows, 2 pages
        text = "\n".join(env.lines)
        self.assertIn("pages=2", text)
        self.assertIn("SPY rows=84 days=21 rows/day mean=4.0 min=4 max=4", text)
        self.assertIn("QQQ rows=84 days=21 rows/day mean=4.0 min=4 max=4", text)
        self.assertIn("fetched this run", text)
        self.assertIn("raw/2016-02  pages=2  QQQ rows=84 mean/day=4.0 [4..4]; SPY rows=84 mean/day=4.0 [4..4]", text)
        meta = json.loads((env.dir / "bars" / "raw" / "2016-02.meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["rows_per_symbol_day"]["SPY"], {"rows": 84, "days": 21, "mean": 4.0, "min": 4, "max": 4})

    def test_cli_parses_only_as_a_list(self):
        a = dl.build_parser().parse_args(["run", "--only", "raw/2026-09", "all/2026-09", "--max-items", "1"])
        self.assertEqual(a.only, ["raw/2026-09", "all/2026-09"])
        self.assertIsNone(dl.build_parser().parse_args(["run"]).only)


class TestBarsPerDay(unittest.TestCase):
    NODIR = Path(tempfile.gettempdir()) / "no_such_s2_dir_for_plan_test"

    def test_bars_per_day_recomputes_the_per_month_estimate(self):
        base = dl.run_plan(self.NODIR, today=date(2026, 10, 27), brief=True, out=lambda s: None)
        out = []
        big = dl.run_plan(self.NODIR, today=date(2026, 10, 27), brief=True, out=out.append, bars_per_day=960)
        want = sum(max(1, -(-(i.trading_days * 2 * 960) // 10000))
                   for i in dl.build_items(date(2016, 1, 4), date(2026, 10, 26), cal=CAL))
        self.assertEqual(big["estimate_ceil"], want)
        self.assertGreater(big["estimate_ceil"], base["estimate_ceil"])
        self.assertEqual(base["estimate_ceil"], 1038)
        text = "\n".join(out)
        self.assertIn("overridden with --bars-per-day 960", text)
        self.assertIn("(2 symbols x 960 bars/day)", text)
        self.assertEqual("WARNING: the estimate exceeds the request cap" in text, want > 1200)

    def test_default_is_800_and_cli_option_is_parsed(self):
        self.assertEqual(dl.build_parser().parse_args(["plan"]).bars_per_day, 800)
        self.assertEqual(dl.build_parser().parse_args(["plan", "--bars-per-day", "960"]).bars_per_day, 960)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            dl.build_parser().parse_args(["plan", "--bars-per-day", "0"])

    def test_cli_plan_passes_bars_per_day(self):
        env = Env(self)
        buf = io.StringIO()
        with mock.patch.object(dl, "DATA_DIR", env.dir), contextlib.redirect_stdout(buf):
            self.assertEqual(dl.main(["plan", "--today", "2016-03-02", "--brief", "--bars-per-day", "5000"]), 0)
        self.assertIn("2 symbols x 5000 bars/day", buf.getvalue())
        self.assertFalse(env.dir.exists())


if __name__ == "__main__":
    unittest.main()
