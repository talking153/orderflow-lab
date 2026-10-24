"""Offline tests for the orderflow-lab Phase 1 allowlist extension (D-Q29): quotes, auctions and the two
meta/conditions endpoints. The network layer is always the fake transport from test_alpaca_client."""
import unittest

from ofl import alpaca_client as ac
from test_alpaca_client import make, ok

TICK_P = {"symbols": "AAA,BBB", "start": "2026-01-05T14:30:00Z", "end": "2026-01-05T14:31:00Z",
          "limit": 10000, "sort": "asc"}
TICK_URLS = {"quotes": ac.QUOTES_URL, "auctions": ac.AUCTIONS_URL}
COND_URLS = {"trade": ac.CONDITIONS_TRADE_URL, "quote": ac.CONDITIONS_QUOTE_URL}


class TestConstants(unittest.TestCase):
    def test_exact_urls_and_allowlist(self):
        self.assertEqual(ac.QUOTES_URL, "https://data.alpaca.markets/v2/stocks/quotes")
        self.assertEqual(ac.CONDITIONS_TRADE_URL, "https://data.alpaca.markets/v2/stocks/meta/conditions/trade")
        self.assertEqual(ac.CONDITIONS_QUOTE_URL, "https://data.alpaca.markets/v2/stocks/meta/conditions/quote")
        self.assertEqual(ac.AUCTIONS_URL, "https://data.alpaca.markets/v2/stocks/auctions")
        for u in (ac.QUOTES_URL, ac.CONDITIONS_TRADE_URL, ac.CONDITIONS_QUOTE_URL, ac.AUCTIONS_URL):
            self.assertIn(u, ac.ALLOWED_URLS)
        self.assertEqual(len(ac.ALLOWED_URLS), 7)


class TestNotAllowed(unittest.TestCase):
    BAD = [
        "https://data.alpaca.markets/v2/stocks/quotes/",
        "https://data.alpaca.markets/v2/stocks/quotes/latest",
        "https://data.alpaca.markets/v2/stocks/AAPL/quotes",
        "https://data.alpaca.markets/v2/stocks/quotes?symbols=AAPL",
        "http://data.alpaca.markets/v2/stocks/quotes",
        "https://data.alpaca.markets/v2/stocks/auctions/",
        "https://data.alpaca.markets/v2/stocks/auctions/latest",
        "https://data.alpaca.markets/v2/stocks/AAPL/auctions",
        "https://data.alpaca.markets/v2/stocks/meta/conditions/option",
        "https://data.alpaca.markets/v2/stocks/meta/conditions/trade/",
        "https://data.alpaca.markets/v2/stocks/meta/conditions/quote/",
        "https://data.alpaca.markets/v2/stocks/meta/conditions/trade?tape=A",
        "https://data.alpaca.markets/v2/stocks/meta/conditions",
        "https://data.alpaca.markets/v2/stocks/meta/exchanges",
        "https://data.alpaca.markets/v2/stocks/meta/conditions/Trade",
    ]

    def test_near_miss_urls_raise_before_any_network_call(self):
        client, tr, _ = make([])
        for url in self.BAD:
            with self.subTest(url=url):
                with self.assertRaises(ac.UrlNotAllowed):
                    client.get(url, {"tape": "A"})
                with self.assertRaises(ac.UrlNotAllowed):
                    list(client.paginate(url, dict(TICK_P)))
        self.assertEqual(tr.calls, [])
        self.assertEqual(client.stats()["requests"], 0)

    def test_new_urls_use_get_only(self):
        client, tr, _ = make([ok({"quotes": {}}), ok({"auctions": {}}), ok({"A": "x"}), ok({"A": "y"})])
        client.get(ac.QUOTES_URL, dict(TICK_P))
        client.get(ac.AUCTIONS_URL, dict(TICK_P))
        client.get(ac.CONDITIONS_TRADE_URL, {"tape": "A"})
        client.get(ac.CONDITIONS_QUOTE_URL, {"tape": "B"})
        self.assertEqual([c["method"] for c in tr.calls], ["GET"] * 4)
        self.assertTrue(tr.calls[0]["url"].startswith("https://data.alpaca.markets/v2/stocks/quotes?"))
        self.assertTrue(tr.calls[1]["url"].startswith("https://data.alpaca.markets/v2/stocks/auctions?"))
        self.assertTrue(tr.calls[2]["url"].startswith("https://data.alpaca.markets/v2/stocks/meta/conditions/trade?"))
        self.assertTrue(tr.calls[3]["url"].startswith("https://data.alpaca.markets/v2/stocks/meta/conditions/quote?"))


class TestQuotesAndAuctions(unittest.TestCase):
    def each(self):
        for name, url in TICK_URLS.items():
            with self.subTest(endpoint=name):
                yield name, url

    def test_feed_and_asof_forced_when_not_supplied(self):
        for name, url in self.each():
            client, tr, _ = make([ok({name: {}})])
            client.get(url, dict(TICK_P))
            q = tr.query(0)
            self.assertEqual(q["feed"], ["sip"])
            self.assertEqual(q["asof"], ["-"])
            self.assertEqual(q["symbols"], ["AAA,BBB"])
            self.assertEqual(q["limit"], ["10000"])
            self.assertEqual(q["sort"], ["asc"])
            self.assertNotIn("adjustment", q)

    def test_feed_and_asof_forced_on_every_page(self):
        for name, url in self.each():
            client, tr, _ = make([ok({name: {}, "next_page_token": "t"}), ok({name: {}, "next_page_token": None})])
            list(client.paginate(url, dict(TICK_P)))
            self.assertEqual(len(tr.calls), 2)
            for i in range(2):
                self.assertEqual(tr.query(i)["feed"], ["sip"])
                self.assertEqual(tr.query(i)["asof"], ["-"])

    def test_explicit_correct_values_are_accepted(self):
        for name, url in self.each():
            client, tr, _ = make([ok({name: {}})])
            client.get(url, dict(TICK_P, feed="sip", asof="-"))
            self.assertEqual(tr.query(0)["feed"], ["sip"])

    def test_conflicting_feed_or_asof_rejected(self):
        for name, url in self.each():
            client, tr, _ = make([])
            for bad in (dict(TICK_P, feed="iex"), dict(TICK_P, feed="otc"), dict(TICK_P, asof="2026-01-05")):
                with self.assertRaises(ValueError):
                    client.get(url, bad)
            self.assertEqual(tr.calls, [])

    def test_adjustment_rejected(self):
        for name, url in self.each():
            client, tr, _ = make([])
            with self.assertRaises(ValueError):
                client.get(url, dict(TICK_P, adjustment="raw"))
            self.assertEqual(tr.calls, [])

    def test_unknown_params_rejected(self):
        for name, url in self.each():
            client, tr, _ = make([])
            for extra in ("timeframe", "currency", "tape", "types", "bogus"):
                with self.assertRaises(ValueError):
                    client.get(url, dict(TICK_P, **{extra: "x"}))
            self.assertEqual(tr.calls, [])

    def test_none_valued_params_are_dropped(self):
        for name, url in self.each():
            client, tr, _ = make([ok({name: {}})])
            client.get(url, dict(TICK_P, page_token=None))
            self.assertNotIn("page_token", tr.query(0))


class TestConditions(unittest.TestCase):
    def each(self):
        for name, url in COND_URLS.items():
            with self.subTest(endpoint=name):
                yield name, url

    def test_tape_a_b_c_accepted_and_only_tape_is_sent(self):
        for name, url in self.each():
            for tape in ("A", "B", "C"):
                client, tr, _ = make([ok({"@": "Regular Sale"})])
                self.assertEqual(client.get(url, {"tape": tape}), {"@": "Regular Sale"})
                self.assertEqual(tr.calls[0]["url"], url + "?tape=" + tape)
                self.assertEqual(tr.query(0), {"tape": [tape]})
                for forbidden in ("feed", "asof", "adjustment"):
                    self.assertNotIn(forbidden, tr.query(0))

    def test_missing_or_bad_tape_rejected(self):
        for name, url in self.each():
            client, tr, _ = make([])
            for params in (None, {}, {"tape": None}, {"tape": ""}, {"tape": "D"}, {"tape": "a"}, {"tape": "AB"},
                           {"tape": " A"}, {"tape": 1}, {"tape": ["A"]}, {"tape": "A,B"}):
                with self.assertRaises(ValueError, msg=repr(params)):
                    client.get(url, params)
            self.assertEqual(tr.calls, [])

    def test_other_params_rejected_even_with_valid_tape(self):
        for name, url in self.each():
            client, tr, _ = make([])
            for extra in ("feed", "asof", "adjustment", "symbols", "limit", "page_token", "start", "bogus"):
                with self.assertRaises(ValueError, msg=extra):
                    client.get(url, {"tape": "A", extra: "sip"})
            self.assertEqual(tr.calls, [])


class TestPaginateShapes(unittest.TestCase):
    """paginate() is generic: it only reads the top-level next_page_token, whatever the payload key is."""

    def test_two_page_quotes(self):
        q1 = {"ap": 10.01, "as": 1, "ax": "V", "bp": 10.0, "bs": 2, "bx": "V", "c": ["R"],
              "t": "2026-01-05T14:30:00.1Z", "z": "A"}
        q2 = dict(q1, t="2026-01-05T14:30:00.2Z")
        client, tr, _ = make([
            ok({"quotes": {"AAA": [q1]}, "next_page_token": "QUFB|1"}),
            ok({"quotes": {"AAA": [q2], "BBB": [q1]}, "next_page_token": None}),
        ])
        pages = list(client.paginate(ac.QUOTES_URL, dict(TICK_P)))
        self.assertEqual(len(pages), 2)
        self.assertEqual(pages[0]["quotes"]["AAA"], [q1])
        self.assertEqual(sorted(pages[1]["quotes"]), ["AAA", "BBB"])
        self.assertNotIn("page_token", tr.query(0))
        self.assertEqual(tr.query(1)["page_token"], ["QUFB|1"])
        for i in range(2):
            self.assertEqual(tr.query(i)["feed"], ["sip"])
            self.assertEqual(tr.query(i)["asof"], ["-"])

    def test_two_page_auctions(self):
        a1 = {"d": "2026-01-05",
              "o": [{"t": "2026-01-05T14:30:00.5Z", "x": "Q", "p": 10.0, "s": 100, "c": "Q", "z": "A"}], "c": []}
        a2 = {"d": "2026-01-06", "o": [],
              "c": [{"t": "2026-01-06T21:00:00.5Z", "x": "Q", "p": 10.5, "s": 200, "c": "M", "z": "A"}]}
        client, tr, _ = make([
            ok({"auctions": {"AAA": [a1]}, "next_page_token": "tokA=="}),
            ok({"auctions": {"AAA": [a2], "BBB": [a1]}, "next_page_token": None}),
        ])
        pages = list(client.paginate(ac.AUCTIONS_URL, dict(TICK_P)))
        self.assertEqual(len(pages), 2)
        self.assertEqual(pages[0]["auctions"]["AAA"], [a1])
        self.assertEqual(pages[1]["auctions"]["AAA"], [a2])
        self.assertNotIn("page_token", tr.query(0))
        self.assertEqual(tr.query(1)["page_token"], ["tokA=="])
        self.assertEqual([c["method"] for c in tr.calls], ["GET", "GET"])
        for i in range(2):
            self.assertEqual(tr.query(i)["feed"], ["sip"])
            self.assertEqual(tr.query(i)["asof"], ["-"])

    def test_repeating_token_still_aborts_on_new_endpoints(self):
        for url in (ac.QUOTES_URL, ac.AUCTIONS_URL):
            client, _, _ = make([ok({"quotes": {}, "next_page_token": "same"})] * 3)
            with self.assertRaises(ac.ApiError):
                list(client.paginate(url, dict(TICK_P)))

    def test_conditions_flat_object_via_get(self):
        client, tr, _ = make([ok({"4": "Odd Lot Trade", "@": "Regular Sale"})])
        self.assertEqual(client.get(ac.CONDITIONS_TRADE_URL, {"tape": "C"})["@"], "Regular Sale")
        self.assertEqual(len(tr.calls), 1)


class TestUserAgent(unittest.TestCase):
    def test_user_agent_is_orderflow_lab(self):
        client, tr, _ = make([ok({})])
        client.get(ac.AUCTIONS_URL, dict(TICK_P))
        self.assertEqual(tr.calls[0]["headers"]["User-Agent"], "orderflow-lab-phase1/1.0")


if __name__ == "__main__":
    unittest.main()
