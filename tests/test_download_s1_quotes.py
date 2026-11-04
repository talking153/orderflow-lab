"""Offline tests for tools/download_s1_quotes.py (ticket P4.2). No network, no keys, no real data directory: the Alpaca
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
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from ofl import alpaca_client as ac
from ofl.calendar_nyse import load_calendar
from ofl.config import ET

_SPEC = importlib.util.spec_from_file_location(
    "download_s1_quotes", Path(__file__).resolve().parents[1] / "tools" / "download_s1_quotes.py")
dl = importlib.util.module_from_spec(_SPEC)
sys.modules["download_s1_quotes"] = dl                  # dataclasses looks the module up by name
_SPEC.loader.exec_module(dl)

KEYS = {"ALPACA_API_KEY": "PKTESTFAKEKEY0007", "ALPACA_SECRET_KEY": "SECRETFAKE0000000008"}
CAL = load_calendar()
WALL = datetime(2026, 10, 31, 12, 0, tzinfo=timezone.utc)
SYMS = ("AAA", "BBB", "CCC")


def sample_days(n=50):
    out, d = [], date(2024, 1, 2)
    while len(out) < n:
        if d.weekday() < 5 and d not in CAL:
            out.append(d)
        d += timedelta(days=1)
    return out


DAYS = sample_days()
PAIRS = [(d, SYMS[k % 3]) for k, d in enumerate(DAYS)]            # 50 unique pairs; 2024-03-11 (EDT) is among them


def item_id(k):
    return "%s_%s" % PAIRS[k]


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


def write_sample(path, pairs=PAIRS, comment=True, header="order,date,symbol", mutate=None):
    lines = ["# D-Q68 sample (test)"] if comment else []
    lines.append(header)
    rows = ["%d,%s,%s" % (k, d.isoformat(), s) for k, (d, s) in enumerate(pairs, 1)]
    if mutate:
        rows = mutate(rows)
    Path(path).write_text("\n".join(lines + rows) + "\n", encoding="utf-8")


class FakeQuotes:
    """Fake transport for the quotes endpoint: single symbol, `counts[item id]` quotes (default 60) 1 s apart from
    09:30:00 ET, `page_size` rows per page. `script` maps a 1-based call number to a raw (status, headers, body)
    tuple or an exception to raise."""

    def __init__(self, counts=None, page_size=40, script=None, default=60, clock=None, step=0.0):
        self.counts, self.page_size, self.script, self.default = counts or {}, page_size, script or {}, default
        self.clock, self.step = clock, step
        self.calls = []

    def queries(self):
        return [{k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(c).query).items()}
                for c in self.calls]

    def quotes_of(self, day_iso, n):
        base = et_ns(date.fromisoformat(day_iso), 9, 30)
        return [{"t": iso_z(base + k * 10 ** 9), "bp": 10.0 + 0.01 * (k % 3), "bs": 1 + k, "ap": 10.05, "as": 2,
                 "bx": "N", "ax": "Q", "c": ["R"], "z": "C"} for k in range(n)]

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
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}
        assert q["feed"] == "sip" and q["asof"] == "-" and "," not in q["symbols"]
        day, sym = q["start"][:10], q["symbols"]
        rows = self.quotes_of(day, self.counts.get("%s_%s" % (day, sym), self.default))
        off = int(q.get("page_token", 0))
        chunk = rows[off:off + self.page_size]
        nxt = str(off + self.page_size) if off + self.page_size < len(rows) else None
        body = {"quotes": {sym: chunk} if chunk else {}, "next_page_token": nxt}
        return 200, {}, json.dumps(body).encode()


class Env:
    def __init__(self, test, pairs=PAIRS):
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.sample, self.dir = root / "sample.csv", root / "s1"
        write_sample(self.sample, pairs)
        self.sleeps, self.lines = [], []

    def sleep(self, s):
        self.sleeps.append(s)

    def go(self, transport, **kw):
        client_kw = dict(keys=KEYS, sleep=self.sleep, rng=random.Random(1), rate_per_min=100000,
                         wallclock=lambda: 1.7e9)
        kw.setdefault("wallclock", lambda: WALL)
        if "clock" in kw:
            client_kw["clock"] = kw["clock"]
        return dl.run_download(self.dir, self.sample, transport=transport, client_kw=client_kw,
                               out=self.lines.append, **kw)

    def state(self):
        return json.loads((self.dir / "quotes_run_state.json").read_text(encoding="utf-8"))

    def meta(self, iid):
        return json.loads((self.dir / "quotes" / ("%s.meta.json" % iid)).read_text(encoding="utf-8"))

    def files(self):
        return sorted(p.relative_to(self.dir).as_posix() for p in self.dir.rglob("*") if p.is_file())

    def saved(self):
        return [p for p in self.files() if p.endswith(".parquet") or p.endswith(".meta.json")]

    def items(self):
        return dl.build_items(self.sample, CAL)


# =============================================================================================== sample / items
class TestSampleAndItems(unittest.TestCase):
    def test_comment_line_skipped_and_50_items_in_file_order(self):
        env = Env(self)
        items = env.items()
        self.assertEqual(len(items), 50)
        self.assertEqual([i.id for i in items], [item_id(k) for k in range(50)])
        self.assertEqual(items[0].symbol, "AAA")
        self.assertEqual(items[1].symbol, "BBB")

    def test_sample_without_a_comment_line_also_loads(self):
        env = Env(self)
        write_sample(env.sample, comment=False)
        self.assertEqual(len(env.items()), 50)

    def test_params_window_and_est_edt_offsets(self):
        env = Env(self)
        items = {i.day.isoformat(): i for i in env.items()}
        a = items["2024-01-02"]
        self.assertEqual(a.params, {"symbols": "AAA", "start": "2024-01-02T09:30:00-05:00",
                                    "end": "2024-01-02T11:30:00-05:00", "limit": 10000, "sort": "asc"})
        b = items["2024-03-11"]
        self.assertEqual((b.params["start"], b.params["end"]), ("2024-03-11T09:30:00-04:00", "2024-03-11T11:30:00-04:00"))
        self.assertEqual(a.start_ns, int(datetime(2024, 1, 2, 14, 30, tzinfo=timezone.utc).timestamp()) * 10 ** 9)
        self.assertEqual(b.end_ns, int(datetime(2024, 3, 11, 15, 30, tzinfo=timezone.utc).timestamp()) * 10 ** 9)

    def test_the_sample_must_be_exactly_50_unique_valid_pairs(self):
        env = Env(self)
        bad = {
            "49 rows": lambda r: r[:-1],
            "51 rows": lambda r: r + ["51,2024-03-14,AAA"],
            "duplicate pair": lambda r: r[:-1] + [r[0].replace("1,", "50,", 1)],
            "weekend": lambda r: r[:-1] + ["50,2024-03-16,AAA"],
            "holiday": lambda r: r[:-1] + ["50,2024-01-15,AAA"],
            "before range": lambda r: r[:-1] + ["50,2023-12-29,AAA"],
            "after range": lambda r: r[:-1] + ["50,2026-10-13,AAA"],
            "bad date": lambda r: r[:-1] + ["50,not-a-date,AAA"],
            "empty symbol": lambda r: r[:-1] + ["50,2024-03-14,"],
            "order gap": lambda r: r[:-1] + ["51,2024-03-14,AAA"],
        }
        for name, mut in bad.items():
            with self.subTest(name):
                write_sample(env.sample, mutate=mut)
                with self.assertRaises(dl.SampleError):
                    env.items()
        write_sample(env.sample, header="date,symbol,order")
        with self.assertRaises(dl.SampleError):
            env.items()
        env.sample.unlink()
        with self.assertRaises(dl.SampleError):
            env.items()

    def test_the_real_sample_file_is_50_unique_pairs(self):
        items = dl.build_items(dl.SAMPLE_CSV, CAL)
        self.assertEqual(len(items), 50)
        self.assertEqual(len({(i.day, i.symbol) for i in items}), 50)

    def test_requests_use_the_quotes_endpoint_through_the_client(self):
        env = Env(self)
        tr = FakeQuotes()
        env.go(tr, only=[item_id(0)])
        q = tr.queries()
        self.assertEqual((q[0]["symbols"], q[0]["limit"], q[0]["sort"], q[0]["feed"], q[0]["asof"]),
                         ("AAA", "10000", "asc", "sip", "-"))
        self.assertEqual((q[0]["start"], q[0]["end"]), ("2024-01-02T09:30:00-05:00", "2024-01-02T11:30:00-05:00"))
        self.assertIn("page_token", q[1])
        self.assertNotIn("adjustment", q[0])
        for c in tr.calls:
            self.assertTrue(c.startswith(ac.QUOTES_URL + "?"))


# ================================================================================================ config
class TestRunConfig(unittest.TestCase):
    def test_created_once_reused_and_conflicts_raise(self):
        env = Env(self)
        items = env.items()
        cfg = dl.ensure_run_config(env.dir, items, lambda: WALL)
        self.assertEqual((cfg["n_items"], cfg["url"], cfg["sample_source"]), (50, ac.QUOTES_URL, dl.SAMPLE_SOURCE))
        path = env.dir / "quotes_run_config.json"
        raw = path.read_bytes()
        self.assertEqual(dl.ensure_run_config(env.dir, items, lambda: datetime(2027, 1, 1, tzinfo=timezone.utc)), cfg)
        self.assertEqual(path.read_bytes(), raw)
        for bad in (dict(cfg, window_et="x"), dict(cfg, n_items=49), dict(cfg, url="u"), dict(cfg, extra=1),
                    {k: v for k, v in cfg.items() if k != "code_sha256"}):
            path.write_text(json.dumps(bad), encoding="utf-8")
            before = path.read_bytes()
            with self.assertRaises(dl.ConfigConflict, msg=str(bad)):
                dl.ensure_run_config(env.dir, items, lambda: WALL)
            self.assertEqual(path.read_bytes(), before)
        path.write_text("nope", encoding="utf-8")
        with self.assertRaises(dl.ConfigConflict):
            dl.ensure_run_config(env.dir, items, lambda: WALL)

    def test_a_different_code_hash_does_not_refuse_but_a_different_items_hash_does(self):
        env = Env(self)
        env.go(FakeQuotes(), max_items=1)
        path = env.dir / "quotes_run_config.json"
        cfg = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps(dict(cfg, code_sha256="0" * 64)), encoding="utf-8")
        before = path.read_bytes()
        tr = FakeQuotes()
        self.assertEqual(env.go(tr, max_items=1), 0)
        self.assertEqual(len(tr.calls), 2)
        self.assertEqual(path.read_bytes(), before)
        hist = env.state()["history"]
        self.assertEqual([h["code_sha256"] for h in hist], [dl.code_sha256()] * 2)
        path.write_text(json.dumps(dict(cfg, items_sha256="f" * 64)), encoding="utf-8")
        tr2 = FakeQuotes()
        with self.assertRaises(dl.ConfigConflict):
            env.go(tr2)
        self.assertEqual(tr2.calls, [])


# ====================================================================================== paging and storage
class TestPagingAndSave(unittest.TestCase):
    def test_paging_columns_dtypes_order_and_meta(self):
        env = Env(self)
        tr = FakeQuotes(page_size=40)                             # 60 quotes -> 2 pages
        self.assertEqual(env.go(tr, only=[item_id(0)]), 0)
        self.assertEqual(len(tr.calls), 2)
        df = pd.read_parquet(env.dir / "quotes" / ("%s.parquet" % item_id(0)))
        self.assertEqual(list(df.columns), ["t_ns", "bid_p", "bid_s", "ask_p", "ask_s", "bx", "ax", "c", "z"])
        self.assertEqual({c: str(df[c].dtype) for c in ("t_ns", "bid_p", "bid_s", "ask_p", "ask_s")},
                         {"t_ns": "int64", "bid_p": "float64", "bid_s": "int64", "ask_p": "float64", "ask_s": "int64"})
        self.assertEqual(len(df), 60)
        self.assertEqual(int(df["t_ns"].iloc[0]), et_ns(DAYS[0], 9, 30))
        self.assertEqual(df["bid_s"].tolist(), list(range(1, 61)))             # order as returned
        self.assertTrue((df["c"] == "R").all() and (df["bx"] == "N").all() and (df["z"] == "C").all())
        m = env.meta(item_id(0))
        self.assertEqual((m["status"], m["pages"], m["rows_per_page"], m["requests"], m["rows"]),
                         ("ok", 2, [40, 20], 2, 60))
        self.assertEqual((m["zero_quotes"], m["requests_incl_aborted_earlier"], m["params"]),
                         (False, 2, env.items()[0].params))

    def test_quotes_are_kept_as_returned_no_dedup_no_resort_two_flags_zero_prices(self):
        env = Env(self)
        inner = FakeQuotes(page_size=1000, default=4)

        def tr(method, url, headers, timeout):
            status, h, body = inner(method, url, headers, timeout)
            b = json.loads(body)
            a = b["quotes"]["AAA"]
            a[1] = dict(a[0])                                    # identical consecutive quote: kept
            a[2]["t"] = a[1]["t"]                                # equal timestamps: kept, order as returned
            a[2]["bs"] = 99
            a[3]["bp"], a[3]["bx"], a[3]["c"] = 0, " ", ["R", "Y"]          # no active bid; blank exchange; two flags
            return status, h, json.dumps(b).encode()

        self.assertEqual(env.go(tr, only=[item_id(0)]), 0)
        df = pd.read_parquet(env.dir / "quotes" / ("%s.parquet" % item_id(0)))
        self.assertEqual(len(df), 4)
        self.assertEqual(df["bid_s"].tolist(), [1, 1, 99, 4])
        self.assertEqual((df["bid_p"].iloc[3], df["bx"].iloc[3], df["c"].iloc[3]), (0.0, " ", "R,Y"))

    def test_zero_quotes_allowed_recorded_and_resumable(self):
        env = Env(self)
        tr = FakeQuotes(counts={item_id(0): 0})
        self.assertEqual(env.go(tr, only=[item_id(0)]), 0)
        m = env.meta(item_id(0))
        self.assertEqual((m["rows"], m["zero_quotes"], m["first_t_ns"], m["pages"]), (0, True, None, 1))
        df = pd.read_parquet(env.dir / "quotes" / ("%s.parquet" % item_id(0)))
        self.assertEqual((len(df), list(df.columns)), (0, list(dl.QUOTE_DTYPES)))
        self.assertIn("ZERO QUOTES", "\n".join(env.lines))
        self.assertTrue(dl.is_done(env.dir, env.items()[0]))
        tr2 = FakeQuotes()
        self.assertEqual(env.go(tr2, only=[item_id(0)]), 0)
        self.assertEqual(tr2.calls, [])

    def test_window_end_is_inclusive(self):
        env = Env(self)
        inner = FakeQuotes(page_size=1000, default=3)

        def tr(method, url, headers, timeout):
            status, h, body = inner(method, url, headers, timeout)
            b = json.loads(body)
            b["quotes"]["AAA"][2]["t"] = "2024-01-02T16:30:00.000000000Z"          # exactly 11:30:00 ET
            return status, h, json.dumps(b).encode()

        self.assertEqual(env.go(tr, only=[item_id(0)]), 0)

    def test_partial_item_is_never_marked_done(self):
        env = Env(self)
        tr = FakeQuotes(script={2: resp(401, "forbidden")})
        self.assertEqual(env.go(tr, only=[item_id(0)]), 1)
        self.assertEqual(env.saved(), [])
        h = env.state()["history"][-1]
        self.assertEqual(h["aborted_items"], [{"id": item_id(0), "requests": 2}])

    def test_parquet_without_meta_is_not_done_and_is_refetched(self):
        env = Env(self)
        real = dl.atomic_write_text

        def fail_meta(path, text):
            if str(path).endswith(".meta.json"):
                raise OSError("disk full")
            return real(path, text)

        with mock.patch.object(dl, "atomic_write_text", fail_meta):
            self.assertEqual(env.go(FakeQuotes(), only=[item_id(0)]), 1)
        self.assertEqual(env.state()["history"][-1]["stop_kind"], "error")
        self.assertTrue((env.dir / "quotes" / ("%s.parquet" % item_id(0))).is_file())
        self.assertFalse(dl.is_done(env.dir, env.items()[0]))
        tr = FakeQuotes()
        self.assertEqual(env.go(tr, only=[item_id(0)]), 0)
        self.assertEqual(len(tr.calls), 2)

    def test_meta_with_a_different_parquet_is_not_done(self):
        env = Env(self)
        env.go(FakeQuotes(), only=[item_id(0)])
        item = env.items()[0]
        pqf = env.dir / "quotes" / ("%s.parquet" % item_id(0))
        pd.read_parquet(pqf).iloc[:10].to_parquet(pqf, index=False)
        self.assertFalse(dl.is_done(env.dir, item))
        pqf.unlink()
        self.assertFalse(dl.is_done(env.dir, item))


# =============================================================================================== validation
class TestValidation(unittest.TestCase):
    def run_mutated(self, mut, page_size=1000, default=6):
        env = Env(self)
        inner = FakeQuotes(page_size=page_size, default=default)

        def tr(method, url, headers, timeout):
            status, h, body = inner(method, url, headers, timeout)
            b = json.loads(body)
            mut(b)
            return status, h, json.dumps(b).encode()

        return env, env.go(tr, only=[item_id(0)])

    def assertStopsUnsaved(self, mut, **kw):
        env, rc = self.run_mutated(mut, **kw)
        self.assertEqual(rc, 1)
        self.assertEqual(env.state()["history"][-1]["stop_kind"], "error")
        self.assertEqual(env.saved(), [])
        return env

    def test_quote_outside_the_window(self):
        # the mutated quote stays first / last so only the window check can catch it
        for pos, t in ((0, "2024-01-02T14:29:59.999999999Z"), (-1, "2024-01-02T16:30:00.000000001Z"),
                       (-1, "2024-01-03T15:00:00Z")):
            with self.subTest(t=t):
                env = self.assertStopsUnsaved(lambda b, pos=pos, t=t: b["quotes"]["AAA"][pos].__setitem__("t", t))
                self.assertIn("outside 09:30:00-11:30:00", env.state()["history"][-1]["stop_reason"])

    def test_unsorted_time(self):
        def mut(b):
            a = b["quotes"]["AAA"]
            a[2]["t"], a[3]["t"] = a[3]["t"], a[2]["t"]
        env = self.assertStopsUnsaved(mut)
        self.assertIn("go back in time", env.state()["history"][-1]["stop_reason"])

    def test_unsorted_across_pages(self):
        env = Env(self)
        inner = FakeQuotes(page_size=4, default=8)

        def tr(method, url, headers, timeout):
            status, h, body = inner(method, url, headers, timeout)
            b = json.loads(body)
            if "page_token" in urllib.parse.parse_qs(urllib.parse.urlparse(url).query):
                for k, q in enumerate(b["quotes"]["AAA"]):
                    q["t"] = iso_z(et_ns(DAYS[0], 9, 30) + k * 10 ** 9)                  # earlier than page 1's last
            return status, h, json.dumps(b).encode()

        self.assertEqual(env.go(tr, only=[item_id(0)]), 1)
        self.assertIn("go back in time", env.state()["history"][-1]["stop_reason"])
        self.assertEqual(env.saved(), [])

    def test_equal_timestamps_are_fine(self):
        env, rc = self.run_mutated(lambda b: b["quotes"]["AAA"][3].__setitem__("t", b["quotes"]["AAA"][2]["t"]))
        self.assertEqual(rc, 0)

    def test_unexpected_symbol(self):
        env = self.assertStopsUnsaved(lambda b: b["quotes"].update(BBB=b["quotes"]["AAA"][:1]))
        self.assertIn("not requested", env.state()["history"][-1]["stop_reason"])

    def test_missing_or_null_fields(self):
        for field in ("t", "bp", "bs", "ap", "as", "bx", "ax", "c", "z"):
            with self.subTest(field=field, how="missing"):
                self.assertStopsUnsaved(lambda b, f=field: b["quotes"]["AAA"][2].pop(f))
            with self.subTest(field=field, how="null"):
                self.assertStopsUnsaved(lambda b, f=field: b["quotes"]["AAA"][2].__setitem__(f, None))

    def test_wrong_types_and_bad_values(self):
        cases = [("bp", "10"), ("ap", -1.0), ("bp", -0.01), ("bs", 1.5), ("as", -3), ("bs", True), ("c", "R"),
                 ("c", [1]), ("bx", 5), ("z", 3), ("t", 12345), ("t", "not a time")]
        for f, v in cases:
            with self.subTest(f=f, v=v):
                self.assertStopsUnsaved(lambda b, f=f, v=v: b["quotes"]["AAA"][1].__setitem__(f, v))

    def test_normalize_page_direct(self):
        good = {"t": "2024-01-02T14:30:00.123456789Z", "bp": 1.0, "bs": 1, "ap": 1.1, "as": 2, "bx": "N", "ax": " ",
                "c": [], "z": "C"}
        df = dl.normalize_page({"quotes": {"AAA": [good]}}, "AAA")
        self.assertEqual((df["c"].tolist(), int(df["t_ns"].iloc[0])), ([""], et_ns(DAYS[0], 9, 30) + 123456789))
        self.assertEqual(len(dl.normalize_page({"quotes": {"AAA": None}}, "AAA")), 0)
        self.assertEqual(len(dl.normalize_page({"quotes": {}}, "AAA")), 0)
        for bad in ({"quotes": []}, {"nope": 1}, {"quotes": {"AAA": "x"}}, {"quotes": {"ZZZ": [good]}}):
            with self.assertRaises(ValueError):
                dl.normalize_page(bad, "AAA")


# ================================================================================================= refusals
class TestRefusalsAndOnly(unittest.TestCase):
    def test_bad_only_is_refused_before_a_client_or_config(self):
        for only in ([item_id(0), item_id(0)], ["2024-01-02_ZZZ"], ["nonsense"], ["2024-01-02"], [item_id(0), "x"]):
            with self.subTest(only=only):
                env = Env(self)
                tr = FakeQuotes()
                with mock.patch.object(dl, "AlpacaClient", side_effect=AssertionError("no client")), \
                        self.assertRaises(dl.SelectionError):
                    env.go(tr, only=only)
                self.assertEqual(tr.calls, [])
                self.assertFalse(env.dir.exists())

    def test_a_bad_sample_file_is_refused_before_anything_is_created(self):
        env = Env(self)
        write_sample(env.sample, mutate=lambda r: r[:-1])
        tr = FakeQuotes()
        with self.assertRaises(dl.SampleError):
            env.go(tr)
        self.assertEqual(tr.calls, [])
        self.assertFalse(env.dir.exists())

    def test_corrupt_state_is_refused_before_the_config(self):
        env = Env(self)
        env.dir.mkdir(parents=True)
        (env.dir / "quotes_run_state.json").write_text("{broken", encoding="utf-8")
        tr = FakeQuotes()
        with self.assertRaises(dl.StateError):
            env.go(tr)
        self.assertEqual((tr.calls, env.files()), ([], ["quotes_run_state.json"]))
        (env.dir / "quotes_run_state.json").write_text(json.dumps({"history": [{"requests": "x"}]}), encoding="utf-8")
        with self.assertRaises(dl.StateError):
            env.go(tr)

    def test_deleted_state_cannot_reset_the_budget(self):
        env = Env(self)
        env.go(FakeQuotes(), max_items=1)
        (env.dir / "quotes_run_state.json").unlink()
        before = {p: (env.dir / p).read_bytes() for p in env.files()}
        tr = FakeQuotes()
        with mock.patch.object(dl, "AlpacaClient", side_effect=AssertionError("no client")), \
                self.assertRaises(dl.StateError):
            env.go(tr)
        self.assertEqual(tr.calls, [])
        self.assertEqual({p: (env.dir / p).read_bytes() for p in env.files()}, before)
        (env.dir / "quotes_run_config.json").unlink()                       # only the cached item left
        with self.assertRaises(dl.StateError):
            env.go(tr)
        for p in list((env.dir / "quotes").iterdir()):
            p.unlink()
        env2 = Env(self)
        env2.dir.mkdir(parents=True)
        dl.ensure_run_config(env2.dir, env2.items(), lambda: WALL)          # only the config
        with self.assertRaises(dl.StateError):
            env2.go(tr)
        self.assertEqual(tr.calls, [])
        buf = io.StringIO()
        with mock.patch.object(dl, "DATA_DIR", env2.dir), mock.patch.object(dl, "SAMPLE_CSV", env2.sample), \
                mock.patch.object(ac, "_urllib_transport", side_effect=AssertionError("no network")), \
                contextlib.redirect_stdout(buf):
            self.assertEqual(dl.main(["run"]), 2)
        self.assertIn("REFUSED", buf.getvalue())

    def test_a_fresh_directory_runs_and_the_state_is_written_with_the_config(self):
        env = Env(self)
        self.assertEqual(env.go(FakeQuotes(), only=[item_id(0)]), 0)
        self.assertTrue((env.dir / "quotes_run_state.json").is_file() and (env.dir / "quotes_run_config.json").is_file())
        env2 = Env(self)
        with mock.patch.object(dl.Runner, "run", side_effect=RuntimeError("crash")), self.assertRaises(RuntimeError):
            env2.go(FakeQuotes())
        self.assertEqual(env2.state()["history"], [])
        self.assertEqual(env2.go(FakeQuotes(), only=[item_id(0)]), 0)          # not locked out

    def test_only_order_max_items_and_resume(self):
        env = Env(self)
        tr = FakeQuotes()
        self.assertEqual(env.go(tr, only=[item_id(2), item_id(0)]), 0)
        starts = [q["start"][:10] for q in tr.queries() if "page_token" not in q]
        self.assertEqual(starts, [PAIRS[2][0].isoformat(), PAIRS[0][0].isoformat()])
        self.assertEqual(env.state()["history"][0]["items_fetched"], [item_id(2), item_id(0)])
        tr2 = FakeQuotes()
        self.assertEqual(env.go(tr2, max_items=2), 0)
        h = env.state()["history"][1]
        self.assertEqual((h["status"], h["items_fetched"], h["items_skipped_cached"]),
                         ("limited", [item_id(1), item_id(3)], 2))
        self.assertEqual(len(tr2.calls), 4)
        with mock.patch.object(dl, "AlpacaClient", side_effect=AssertionError("no client")):
            self.assertEqual(env.go(FakeQuotes(), only=[item_id(0), item_id(1)]), 0)   # all cached: no client built

    def test_cli_parser_and_exit_code_2(self):
        p = dl.build_parser()
        d = p.parse_args(["run"])
        self.assertEqual((d.max_requests, d.max_seconds, d.only, d.max_items), (1000, 3600, None, None))
        self.assertEqual(p.parse_args(["run", "--max-requests", "5", "--only", "a", "b"]).only, ["a", "b"])
        for bad in (["run", "--max-requests", "1001"], ["run", "--max-seconds", "3601"],
                    ["run", "--max-requests", "0"], ["run", "--connections", "2"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                p.parse_args(bad)
        env = Env(self)
        buf = io.StringIO()
        with mock.patch.object(dl, "DATA_DIR", env.dir), mock.patch.object(dl, "SAMPLE_CSV", env.sample), \
                mock.patch.object(ac, "_urllib_transport", side_effect=AssertionError("no network")), \
                contextlib.redirect_stdout(buf):
            self.assertEqual(dl.main(["run", "--only", item_id(0), item_id(0)]), 2)
        self.assertIn("REFUSED", buf.getvalue())
        self.assertFalse(env.dir.exists())


# ===================================================================================================== budget
class TestBudget(unittest.TestCase):
    def test_caps_are_the_decided_ones_and_cannot_be_raised(self):
        env = Env(self)
        env.go(FakeQuotes(), max_requests=10 ** 9, max_seconds=10 ** 9, max_items=1)
        self.assertEqual(env.state()["history"][0]["caps"], {"max_requests": 1000, "max_seconds": 3600})
        self.assertEqual((dl.MAX_REQUESTS, dl.MAX_SECONDS, dl.N_ITEMS), (1000, 3600, 50))

    def test_request_cap_is_cumulative_across_invocations(self):
        env = Env(self)
        tr = FakeQuotes()                                         # every item = 2 pages
        self.assertEqual(env.go(tr, max_requests=3), 1)           # item 0 (2) + item 1 page 1
        h = env.state()["history"]
        self.assertEqual((h[0]["requests"], h[0]["stop_kind"], h[0]["items_fetched"]), (3, "budget_requests", [item_id(0)]))
        self.assertEqual(h[0]["aborted_items"], [{"id": item_id(1), "requests": 1}])
        self.assertEqual(env.go(tr, max_requests=6), 1)           # 3 left: item 1 again (2) + item 2 page 1
        m = env.meta(item_id(1))
        self.assertEqual((m["requests"], m["requests_aborted_earlier"], m["requests_incl_aborted_earlier"]), (2, 1, 3))
        self.assertEqual(env.go(tr, max_requests=6), 1)           # nothing left
        self.assertEqual(len(tr.calls), 6)
        self.assertEqual(env.state()["history"][2]["requests"], 0)
        self.assertEqual(env.go(tr, max_items=1), 0)
        self.assertEqual(env.state()["cumulative"]["requests"], 8)

    def test_time_cap_is_cumulative_across_invocations(self):
        env = Env(self)
        fc = FakeClock()
        tr = FakeQuotes(clock=fc, step=10.0)
        self.assertEqual(env.go(tr, max_seconds=25, clock=fc.now), 1)          # calls at t=0, 10, 20; the 4th at 30
        self.assertEqual(len(tr.calls), 3)
        h = env.state()["history"][0]
        self.assertEqual((h["stop_kind"], h["seconds"]), ("budget_time", 30.0))
        self.assertEqual(env.go(tr, max_seconds=35, clock=fc.now), 1)
        self.assertEqual(len(tr.calls), 4)
        self.assertEqual(env.go(tr, max_seconds=40, clock=fc.now), 1)
        self.assertEqual(len(tr.calls), 4)


class TestStops(unittest.TestCase):
    def test_first_429_stops_without_any_sleep(self):
        env = Env(self)
        tr = FakeQuotes(script={n: resp(429, "too many") for n in range(1, 20)})
        self.assertEqual(env.go(tr), 1)
        self.assertEqual((len(tr.calls), env.sleeps), (1, []))
        h = env.state()["history"][0]
        self.assertEqual((h["stop_kind"], h["n429"], h["http_statuses"]), ("rate_limited", 1, {"429": 1}))

    def test_429_after_a_success_discards_the_partial_item(self):
        env = Env(self)
        tr = FakeQuotes(script={2: resp(429)})
        self.assertEqual(env.go(tr), 1)
        self.assertEqual((len(tr.calls), env.sleeps, env.saved()), (2, [], []))
        self.assertEqual(env.state()["history"][0]["aborted_items"], [{"id": item_id(0), "requests": 2}])

    def test_401_and_403_stop_at_once(self):
        for status in (401, 403):
            with self.subTest(status):
                env = Env(self)
                tr = FakeQuotes(script={1: resp(status, "forbidden")})
                self.assertEqual(env.go(tr), 1)
                self.assertEqual((len(tr.calls), env.sleeps), (1, []))
                self.assertEqual(env.state()["history"][0]["stop_kind"], "auth")

    def test_retries_exhausted_and_other_errors_stop(self):
        env = Env(self)
        tr = FakeQuotes(script={n: resp(500, "boom") for n in range(1, 30)})
        self.assertEqual(env.go(tr), 1)
        h = env.state()["history"][0]
        self.assertEqual((h["stop_kind"], h["requests"], len(tr.calls)), ("retries_exhausted", ac.MAX_TRIES, ac.MAX_TRIES))
        env = Env(self)
        self.assertEqual(env.go(FakeQuotes(script={1: resp(400, "bad")})), 1)
        self.assertEqual(env.state()["history"][0]["stop_kind"], "api_error")
        env = Env(self)
        self.assertEqual(env.go(FakeQuotes(script={1: (200, {}, b'{"nope": 1}')})), 1)
        self.assertEqual(env.state()["history"][0]["stop_kind"], "error")

    def test_interrupt_is_accounted_and_reraised(self):
        env = Env(self)
        tr = FakeQuotes(script={2: KeyboardInterrupt()})
        with self.assertRaises(KeyboardInterrupt):
            env.go(tr)
        h = env.state()["history"][0]
        self.assertEqual((h["status"], h["stop_kind"], h["requests"]), ("interrupted", "interrupted", 2))
        self.assertEqual((h["aborted_items"], env.saved()), ([{"id": item_id(0), "requests": 2}], []))
        tr2 = FakeQuotes()
        self.assertEqual(env.go(tr2, max_requests=2), 1)                       # the 2 attempts count
        self.assertEqual(tr2.calls, [])
        with self.assertRaises(SystemExit):
            Env(self).go(FakeQuotes(script={1: SystemExit(3)}))

    def test_secrets_never_reach_state_or_output(self):
        env = Env(self)
        env.go(FakeQuotes(script={1: resp(401, "bad key " + KEYS["ALPACA_API_KEY"])}))
        blob = json.dumps(env.state()) + "\n".join(env.lines)
        self.assertNotIn(KEYS["ALPACA_API_KEY"], blob)
        self.assertNotIn(KEYS["ALPACA_SECRET_KEY"], blob)

    def test_sequential_single_connection(self):
        env = Env(self)
        active, peak = [], [0]
        inner = FakeQuotes()

        def tr(method, url, headers, timeout):
            active.append(1)
            peak[0] = max(peak[0], len(active))
            try:
                return inner(method, url, headers, timeout)
            finally:
                active.pop()

        env.go(tr, max_items=3)
        self.assertEqual(peak[0], 1)


# ==================================================================================================== plan
def write_ticks(data_dir, day, counts):
    d = Path(data_dir) / "ticks"
    d.mkdir(parents=True, exist_ok=True)
    syms = [s for s, n in counts.items() for _ in range(n)]
    pd.DataFrame({"symbol": syms, "t_ns": np.arange(len(syms), dtype="int64")}).to_parquet(d / ("%s.parquet" % day))


class TestPlan(unittest.TestCase):
    def test_estimate_math_no_client_and_nothing_written(self):
        env = Env(self)
        # item 0 = 2024-01-02 AAA, item 1 = 2024-01-03 BBB, item 2 = 2024-01-04 CCC, item 3 = 2024-01-05 AAA
        write_ticks(env.dir, DAYS[0], {"AAA": 5000, "BBB": 7000})          # 2*5000/10000 = 1 page
        write_ticks(env.dir, DAYS[1], {"BBB": 5001, "AAA": 1})             # 2*5001/10000 = 1.0002 -> 2
        write_ticks(env.dir, DAYS[2], {"CCC": 20000})                      # 4
        write_ticks(env.dir, DAYS[3], {"AAA": 3})                          # tiny -> min 1
        for k in range(4, 50):
            write_ticks(env.dir, DAYS[k], {PAIRS[k][1]: 5000})             # 1 each
        out = []
        before = sorted(p.name for p in env.dir.rglob("*"))
        with mock.patch.object(dl, "AlpacaClient", side_effect=AssertionError("no client in plan")), \
                mock.patch.object(dl, "TransportGuard", side_effect=AssertionError("no guard in plan")), \
                mock.patch.object(ac, "_urllib_transport", side_effect=AssertionError("no network in plan")):
            info = dl.run_plan(env.dir, env.sample, out=out.append)
        self.assertEqual(sorted(p.name for p in env.dir.rglob("*")), before)    # nothing written
        self.assertEqual(info["pages"], 1 + 2 + 4 + 1 + 46)
        self.assertEqual(info["pages_conservative"], info["pages"] + 50)
        self.assertAlmostEqual(info["minutes"], info["pages"] * 5.06 / 60.0, places=9)
        text = "\n".join(out)
        self.assertIn("items (sample rows of docs/reference/s1_leeready_sample.csv): 50", text)
        self.assertIn("request estimate = sum over items of ceil(2 x trades / 10000)", text)
        self.assertIn("hard cap 1000", text)
        self.assertNotIn("WARNING", text)

    def test_missing_ticks_use_the_mean_and_a_warning(self):
        env = Env(self)
        for k in range(48):
            write_ticks(env.dir, DAYS[k], {PAIRS[k][1]: 15000})            # 3 pages each
        out = []
        info = dl.run_plan(env.dir, env.sample, out=out.append)
        self.assertEqual(info["missing"], [item_id(48), item_id(49)])
        self.assertEqual(info["pages"], 48 * 3 + 2 * 3)
        self.assertIn("WARNING: no cached ticks for 2 item(s)", "\n".join(out))

    def test_over_the_cap_warns(self):
        env = Env(self)
        for k in range(50):
            write_ticks(env.dir, DAYS[k], {PAIRS[k][1]: 60000})            # 12 pages each = 600; conservative 650
        out = []
        dl.run_plan(env.dir, env.sample, out=out.append)
        self.assertNotIn("exceeds the request cap", "\n".join(out))
        for k in range(50):
            write_ticks(env.dir, DAYS[k], {PAIRS[k][1]: 110000})           # 22 pages each = 1100
        out = []
        dl.run_plan(env.dir, env.sample, out=out.append)
        self.assertIn("WARNING: the estimate exceeds the request cap of 1000", "\n".join(out))

    def test_cli_plan_brief_creates_nothing(self):
        env = Env(self)
        for k in range(50):
            write_ticks(env.dir, DAYS[k], {PAIRS[k][1]: 5000})
        before = sorted(p.name for p in env.dir.rglob("*"))
        buf = io.StringIO()
        with mock.patch.object(dl, "DATA_DIR", env.dir), mock.patch.object(dl, "SAMPLE_CSV", env.sample), \
                contextlib.redirect_stdout(buf):
            self.assertEqual(dl.main(["plan", "--brief"]), 0)
        self.assertIn("  ...", buf.getvalue())
        self.assertEqual(sorted(p.name for p in env.dir.rglob("*")), before)


if __name__ == "__main__":
    unittest.main()
