# Copied from orb-sip tests/test_alpaca_client.py (working tree, 2026-10-19), sha256 b7b7c3fd4403
"""Offline tests for ofl.alpaca_client. The network layer is always a mock transport."""
import json
import random
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from ofl import alpaca_client as ac

KEY = "PKTESTFAKEKEY0001"
SECRET = "SECRETFAKE0000000002"
KEYS = {"ALPACA_API_KEY": KEY, "ALPACA_SECRET_KEY": SECRET}
WALL = 1_700_000_000.0


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


class Transport:
    """Returns queued responses in order; an Exception instance in the queue is raised."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, headers, timeout):
        self.calls.append({"method": method, "url": url, "headers": headers})
        r = self.responses.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r

    def query(self, i):
        return urllib.parse.parse_qs(urllib.parse.urlsplit(self.calls[i]["url"]).query)


def ok(obj, headers=None):
    return 200, headers or {}, json.dumps(obj).encode()


def resp(status, obj=None, headers=None):
    return status, headers or {}, json.dumps(obj if obj is not None else {"message": "x"}).encode()


def make(responses, **kw):
    clock = FakeClock()
    tr = Transport(responses)
    client = ac.AlpacaClient(keys=KEYS, transport=tr, clock=clock.now, sleep=clock.sleep,
                             wallclock=lambda: WALL, rng=random.Random(1), **kw)
    return client, tr, clock


BARS_P = {"symbols": "AAA", "timeframe": "1Day", "adjustment": "raw"}


class TestAllowlist(unittest.TestCase):
    BAD_URLS = [
        "https://paper-api.alpaca.markets/v2/orders",
        "https://api.alpaca.markets/v2/orders",
        "https://api.alpaca.markets/v2/assets",              # the LIVE host
        "https://paper-api.alpaca.markets/v2/positions",
        "https://paper-api.alpaca.markets/v2/account",
        "https://paper-api.alpaca.markets/v2/watchlists",
        "https://paper-api.alpaca.markets/v2/assets/AAPL",
        "https://paper-api.alpaca.markets/v2/assets?status=active",
        "https://data.alpaca.markets/v2/stocks/AAPL/bars",
        "https://data.alpaca.markets/v2/stocks/bars/latest",
        "https://data.alpaca.markets/v2/stocks/AAPL/trades",
        "https://data.alpaca.markets/v2/stocks/trades/latest",
        "https://data.alpaca.markets/v2/stocks/trades/",
        "https://data.alpaca.markets/v2/stocks/trades?symbols=AAPL",
        "http://data.alpaca.markets/v2/stocks/trades",
        "https://data.alpaca.markets/v2/stocks/bars?symbols=AAPL",
        "https://data.alpaca.markets/v1/corporate-actions",
        "http://data.alpaca.markets/v2/stocks/bars",
        "https://data.alpaca.markets/v2/stocks/bars/",
        "https://data.alpaca.markets/V2/stocks/bars",
        "https://evil.example.com/v2/stocks/bars",
        "https://data.alpaca.markets.evil.example.com/v2/stocks/bars",
        "",
    ]

    def test_other_urls_raise_before_any_network_call(self):
        client, tr, _ = make([])
        for url in self.BAD_URLS:
            with self.subTest(url=url):
                with self.assertRaises(ac.UrlNotAllowed):
                    client.get(url, dict(BARS_P))
                with self.assertRaises(ac.UrlNotAllowed):
                    list(client.paginate(url, dict(BARS_P)))
        self.assertEqual(tr.calls, [])
        self.assertEqual(client.stats()["requests"], 0)

    def test_the_two_allowed_urls_work_and_use_get_only(self):
        client, tr, _ = make([ok({"bars": {}, "next_page_token": None}), ok([])])
        client.get(ac.BARS_URL, dict(BARS_P))
        client.get(ac.ASSETS_URL, {"asset_class": "us_equity"})
        self.assertEqual([c["method"] for c in tr.calls], ["GET", "GET"])
        self.assertTrue(tr.calls[0]["url"].startswith("https://data.alpaca.markets/v2/stocks/bars?"))
        self.assertTrue(tr.calls[1]["url"].startswith("https://paper-api.alpaca.markets/v2/assets?"))

    def test_client_exposes_no_write_verbs(self):
        client, _, _ = make([])
        for name in ("post", "put", "delete", "patch", "request", "send"):
            self.assertFalse(hasattr(client, name), name)

    def test_asset_list_rejects_unknown_params(self):
        client, tr, _ = make([])
        with self.assertRaises(ValueError):
            client.get(ac.ASSETS_URL, {"symbols": "AAPL"})
        self.assertEqual(tr.calls, [])


class TestRetries(unittest.TestCase):
    def test_429_then_success_waits_for_the_reset_header(self):
        client, tr, clock = make([resp(429, headers={"X-RateLimit-Reset": str(int(WALL) + 7)}),
                                  ok({"bars": {}, "next_page_token": None})])
        self.assertEqual(client.get(ac.BARS_URL, dict(BARS_P))["bars"], {})
        self.assertEqual(len(tr.calls), 2)
        self.assertEqual(len(clock.sleeps), 1)
        self.assertTrue(7.0 <= clock.sleeps[0] <= 7.5 + 1e-9, clock.sleeps)

    def test_429_without_header_uses_exponential_backoff(self):
        client, tr, clock = make([resp(429), resp(429), ok({"bars": {}})])
        client.get(ac.BARS_URL, dict(BARS_P))
        self.assertEqual(len(tr.calls), 3)
        self.assertTrue(1.0 <= clock.sleeps[0] <= 1.25 + 1e-9)
        self.assertTrue(2.0 <= clock.sleeps[1] <= 2.5 + 1e-9)

    def test_5xx_backs_off_then_gives_up_after_6_tries(self):
        client, tr, clock = make([resp(503)] * 6)
        with self.assertRaises(ac.RetriesExhausted) as cm:
            client.get(ac.BARS_URL, dict(BARS_P))
        self.assertEqual(len(tr.calls), 6)
        self.assertEqual(len(clock.sleeps), 5)
        for i, s in enumerate(clock.sleeps):
            base = 2.0 ** i
            self.assertTrue(base <= s <= base * 1.25 + 1e-9, (i, s))
        self.assertEqual(cm.exception.status, 503)

    def test_5xx_then_success(self):
        client, tr, clock = make([resp(500), resp(502), ok({"bars": {"A": []}})])
        self.assertIn("A", client.get(ac.BARS_URL, dict(BARS_P))["bars"])
        self.assertEqual(len(tr.calls), 3)
        self.assertEqual(len(clock.sleeps), 2)

    def test_network_errors_are_retried_and_the_message_is_scrubbed(self):
        boom = OSError("connection reset while sending " + KEY)
        client, tr, _ = make([boom, ok({"bars": {}})])
        client.get(ac.BARS_URL, dict(BARS_P))
        self.assertEqual(len(tr.calls), 2)
        client, tr, _ = make([OSError("reset " + KEY + " " + SECRET)] * 6)
        with self.assertRaises(ac.RetriesExhausted) as cm:
            client.get(ac.BARS_URL, dict(BARS_P))
        self.assertEqual(len(tr.calls), 6)
        self.assertNotIn(KEY, str(cm.exception))
        self.assertNotIn(SECRET, str(cm.exception))

    def test_unreadable_200_body_is_retried(self):
        client, tr, _ = make([(200, {}, b"<html>oops</html>"), ok({"bars": {}})])
        client.get(ac.BARS_URL, dict(BARS_P))
        self.assertEqual(len(tr.calls), 2)

    def test_401_and_403_are_fatal_and_not_retried(self):
        for status in (401, 403):
            client, tr, clock = make([resp(status, {"message": "forbidden"}), ok({})])
            with self.assertRaises(ac.AuthError):
                client.get(ac.BARS_URL, dict(BARS_P))
            self.assertEqual(len(tr.calls), 1)
            self.assertEqual(clock.sleeps, [])

    def test_400_is_not_retried(self):
        client, tr, clock = make([resp(400, {"message": "invalid symbol: ZZZ"}), ok({})])
        with self.assertRaises(ac.ApiError) as cm:
            client.get(ac.BARS_URL, dict(BARS_P))
        self.assertNotIsInstance(cm.exception, ac.AuthError)
        self.assertEqual(cm.exception.status, 400)
        self.assertIn("invalid symbol: ZZZ", cm.exception.message)
        self.assertEqual(len(tr.calls), 1)
        self.assertEqual(clock.sleeps, [])


class TestScrub(unittest.TestCase):
    def test_scrub_removes_key_values(self):
        make([])      # registers the fake keys
        s = ac.scrub("a %s b %s c %s" % (KEY, SECRET, urllib.parse.quote(KEY)))
        self.assertNotIn(KEY, s)
        self.assertNotIn(SECRET, s)
        self.assertEqual(s, "a *** b *** c ***")

    def test_server_echoing_the_key_never_reaches_the_exception(self):
        client, tr, _ = make([resp(400, {"message": "bad credentials %s / %s" % (KEY, SECRET)})])
        with self.assertRaises(ac.ApiError) as cm:
            client.get(ac.BARS_URL, dict(BARS_P))
        for text in (str(cm.exception), cm.exception.message, repr(cm.exception)):
            self.assertNotIn(KEY, text)
            self.assertNotIn(SECRET, text)

    def test_keys_travel_only_in_the_headers(self):
        client, tr, _ = make([ok({"bars": {}})])
        client.get(ac.BARS_URL, dict(BARS_P))
        call = tr.calls[0]
        self.assertEqual(call["headers"]["APCA-API-KEY-ID"], KEY)
        self.assertEqual(call["headers"]["APCA-API-SECRET-KEY"], SECRET)
        self.assertNotIn(KEY, call["url"])
        self.assertNotIn(SECRET, call["url"])

    def test_env_parsing_and_missing_keys(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            p = Path(d) / ".env"
            p.write_text('# c\nOTHER=1\nexport ALPACA_API_KEY="abc123456"\nALPACA_SECRET_KEY=xyz987654 # note\n',
                         encoding="utf-8")
            keys = ac.load_keys(p)
            self.assertEqual(keys, {"ALPACA_API_KEY": "abc123456", "ALPACA_SECRET_KEY": "xyz987654"})
            p.write_text("ALPACA_API_KEY=onlyone12345\n", encoding="utf-8")
            with self.assertRaises(ac.MissingKeys) as cm:
                ac.load_keys(p)
            self.assertIn("ALPACA_SECRET_KEY", str(cm.exception))
            self.assertNotIn("onlyone12345", str(cm.exception))
            with self.assertRaises(ac.MissingKeys):
                ac.load_keys(Path(d) / "does-not-exist.env")


class TestPaginationAndParams(unittest.TestCase):
    def test_follows_tokens_until_null_even_when_pages_are_short(self):
        b = {"t": "2024-01-02T05:00:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1, "n": 1, "vw": 1}
        client, tr, _ = make([
            ok({"bars": {"A": [b]}, "next_page_token": "tok1"}),
            ok({"bars": {}, "next_page_token": "tok2"}),              # empty page, still not the end
            ok({"bars": {"B": [b]}, "next_page_token": None}),
        ])
        pages = list(client.paginate(ac.BARS_URL, dict(BARS_P, limit=10000)))
        self.assertEqual(len(pages), 3)
        self.assertEqual(len(tr.calls), 3)
        self.assertNotIn("page_token", tr.query(0))
        self.assertEqual(tr.query(1)["page_token"], ["tok1"])
        self.assertEqual(tr.query(2)["page_token"], ["tok2"])

    def test_page_token_with_base64_chars_round_trips(self):
        client, tr, _ = make([ok({"bars": {}, "next_page_token": "QUFQTHxNfDIwMjQ=="}),
                              ok({"bars": {}, "next_page_token": None})])
        list(client.paginate(ac.BARS_URL, dict(BARS_P)))
        self.assertEqual(tr.query(1)["page_token"], ["QUFQTHxNfDIwMjQ=="])

    def test_repeating_token_aborts(self):
        client, _, _ = make([ok({"bars": {}, "next_page_token": "same"})] * 3)
        with self.assertRaises(ac.ApiError):
            list(client.paginate(ac.BARS_URL, dict(BARS_P)))

    def test_asset_list_as_plain_json_array_is_one_page(self):
        client, tr, _ = make([ok([{"symbol": "AAA"}])])
        pages = list(client.paginate(ac.ASSETS_URL, {"asset_class": "us_equity"}))
        self.assertEqual(pages, [[{"symbol": "AAA"}]])
        self.assertEqual(len(tr.calls), 1)

    def test_feed_sip_and_asof_dash_are_on_every_bars_call(self):
        client, tr, _ = make([ok({"bars": {}, "next_page_token": "t"}), ok({"bars": {}, "next_page_token": None})])
        list(client.paginate(ac.BARS_URL, dict(BARS_P)))
        for i in range(2):
            q = tr.query(i)
            self.assertEqual(q["feed"], ["sip"])
            self.assertEqual(q["asof"], ["-"])
            self.assertEqual(q["adjustment"], ["raw"])

    def test_conflicting_feed_or_asof_and_unstated_adjustment_are_rejected(self):
        client, tr, _ = make([])
        for bad in (dict(BARS_P, feed="iex"), dict(BARS_P, asof="2024-01-02")):
            with self.assertRaises(ValueError):
                client.get(ac.BARS_URL, bad)
        for adj in (None, "foo", "dividend", ""):
            p = dict(BARS_P)
            p.pop("adjustment")
            if adj is not None:
                p["adjustment"] = adj
            with self.assertRaises(ValueError):
                client.get(ac.BARS_URL, p)
        self.assertEqual(tr.calls, [])

    def test_split_adjustment_is_allowed(self):
        client, tr, _ = make([ok({"bars": {}})])
        client.get(ac.BARS_URL, dict(BARS_P, adjustment="split"))
        self.assertEqual(tr.query(0)["adjustment"], ["split"])

    def test_all_adjustment_is_allowed_and_unknown_value_still_raises(self):
        client, tr, _ = make([ok({"bars": {}})])
        client.get(ac.BARS_URL, dict(BARS_P, adjustment="all"))
        self.assertEqual(tr.query(0)["adjustment"], ["all"])
        self.assertEqual(tr.query(0)["feed"], ["sip"])
        self.assertEqual(tr.query(0)["asof"], ["-"])
        with self.assertRaises(ValueError):
            client.get(ac.BARS_URL, dict(BARS_P, adjustment="foo"))
        self.assertEqual(len(tr.calls), 1)


TRADES_P = {"symbols": "AAA", "start": "2026-01-05T14:46:00Z", "end": "2026-01-05T14:46:59.999999Z", "limit": 10000}


class TestTradesEndpoint(unittest.TestCase):
    def test_trades_url_is_allowed_via_get(self):
        self.assertIn(ac.TRADES_URL, ac.ALLOWED_URLS)
        client, tr, _ = make([ok({"trades": {"AAA": []}, "next_page_token": None})])
        client.get(ac.TRADES_URL, dict(TRADES_P))
        self.assertEqual([c["method"] for c in tr.calls], ["GET"])
        self.assertTrue(tr.calls[0]["url"].startswith("https://data.alpaca.markets/v2/stocks/trades?"))

    def test_feed_and_asof_are_forced_on_every_trades_page(self):
        client, tr, _ = make([ok({"trades": {}, "next_page_token": "t"}), ok({"trades": {}, "next_page_token": None})])
        list(client.paginate(ac.TRADES_URL, dict(TRADES_P)))
        self.assertEqual(len(tr.calls), 2)
        for i in range(2):
            q = tr.query(i)
            self.assertEqual(q["feed"], ["sip"])
            self.assertEqual(q["asof"], ["-"])
            self.assertEqual(q["limit"], ["10000"])
            self.assertEqual(q["end"], ["2026-01-05T14:46:59.999999Z"])
        self.assertEqual(tr.query(1)["page_token"], ["t"])

    def test_conflicting_feed_or_asof_rejected_on_trades(self):
        client, tr, _ = make([])
        for bad in (dict(TRADES_P, feed="iex"), dict(TRADES_P, asof="2026-01-05")):
            with self.assertRaises(ValueError):
                client.get(ac.TRADES_URL, bad)
        self.assertEqual(tr.calls, [])

    def test_adjustment_not_required_nor_sent_for_trades_but_still_required_for_bars(self):
        client, tr, _ = make([ok({"trades": {}}), ok({"bars": {}})])
        client.get(ac.TRADES_URL, dict(TRADES_P))                    # no adjustment: fine
        self.assertNotIn("adjustment", tr.query(0))
        with self.assertRaises(ValueError):                           # sending one is refused, never forwarded
            client.get(ac.TRADES_URL, dict(TRADES_P, adjustment="raw"))
        bars_no_adj = {k: v for k, v in BARS_P.items() if k != "adjustment"}
        with self.assertRaises(ValueError):                           # bars: unchanged, still required
            client.get(ac.BARS_URL, bars_no_adj)
        client.get(ac.BARS_URL, dict(BARS_P))
        self.assertEqual(tr.query(1)["adjustment"], ["raw"])
        self.assertEqual(len(tr.calls), 2)

    def test_unknown_trades_params_are_rejected(self):
        client, tr, _ = make([])
        with self.assertRaises(ValueError):
            client.get(ac.TRADES_URL, dict(TRADES_P, timeframe="1Min"))
        self.assertEqual(tr.calls, [])

    def test_orders_and_per_symbol_trades_still_rejected(self):
        client, tr, _ = make([])
        for url in ("https://data.alpaca.markets/v2/stocks/AAPL/trades", "https://paper-api.alpaca.markets/v2/orders"):
            with self.assertRaises(ac.UrlNotAllowed):
                client.get(url, dict(TRADES_P))
        self.assertEqual(tr.calls, [])


if __name__ == "__main__":
    unittest.main()
