# Copied from orb-sip orb/alpaca_client.py (working tree, 2026-10-19), sha256 97d19239bc97
"""Read-only, thread-safe Alpaca HTTP client for the Phase 2 data download.

Safety design (decisions 2026-10-13):
  * Exact URL allowlist: the multi-symbol bars, trades, quotes and auctions endpoints, the two
    meta/conditions endpoints (trade, quote) and the paper-host asset list. Anything else
    raises UrlNotAllowed BEFORE any network activity. Only GET is ever issued (the transport is
    called with a hard-coded method and this class exposes no other verb).
  * API keys come from .env, live only in an instance attribute and in the two auth headers, and
    every string that can reach a log, an exception or a file goes through scrub().
  * One global rolling-window rate limiter (<= 180 requests in any 60 s) shared by all threads.
  * Every bars call forces feed=sip and asof=-; `adjustment` must be stated explicitly.
  * Every trades call forces feed=sip and asof=- too; it takes no `adjustment` (not required, not sent).
  * Quotes and auctions (orderflow-lab Phase 1, D-Q29) are treated exactly like trades: caller params
    limited to symbols/start/end/limit/page_token/sort, feed=sip and asof=- forced, no `adjustment`.
    (The auctions endpoint only supports feed=sip.)
  * The two meta/conditions endpoints (trade, quote; code -> name maps) accept exactly one parameter,
    `tape`, required, one of "A", "B", "C"; feed/asof/adjustment are never sent. They return a flat JSON
    object and are called with get(), not paginate().

The single network call of the whole project (phase 2) is `_urllib_transport` below.
"""
import json
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, deque
from pathlib import Path

from .config import PROJECT_ROOT, RATE_PER_MIN

BARS_URL = "https://data.alpaca.markets/v2/stocks/bars"
TRADES_URL = "https://data.alpaca.markets/v2/stocks/trades"
QUOTES_URL = "https://data.alpaca.markets/v2/stocks/quotes"
CONDITIONS_TRADE_URL = "https://data.alpaca.markets/v2/stocks/meta/conditions/trade"
CONDITIONS_QUOTE_URL = "https://data.alpaca.markets/v2/stocks/meta/conditions/quote"
AUCTIONS_URL = "https://data.alpaca.markets/v2/stocks/auctions"
ASSETS_URL = "https://paper-api.alpaca.markets/v2/assets"
ALLOWED_URLS = frozenset({BARS_URL, TRADES_URL, QUOTES_URL, CONDITIONS_TRADE_URL, CONDITIONS_QUOTE_URL,
                          AUCTIONS_URL, ASSETS_URL})

KEY_NAMES = ("ALPACA_API_KEY", "ALPACA_SECRET_KEY")
DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"

TIMEOUT_S = 120
MAX_TRIES = 6            # 5xx / network errors / unreadable bodies: at most 6 attempts in total
MAX_RATE_LIMIT_WAITS = 12
ASSET_PARAMS = frozenset({"status", "asset_class", "exchange", "attributes"})
ADJUSTMENTS = frozenset({"raw", "split", "all"})
FORCED_BAR_PARAMS = {"feed": "sip", "asof": "-"}
# Multi-symbol trades endpoint (px Step 2 tick check): feed/asof forced exactly as for bars; no
# `adjustment` parameter exists on this endpoint, so it is neither required nor accepted.
TRADES_PARAMS = frozenset({"symbols", "start", "end", "limit", "page_token", "sort"})
# Quotes and auctions (D-Q29) share the trades rules exactly.
TICK_URLS = frozenset({TRADES_URL, QUOTES_URL, AUCTIONS_URL})
CONDITIONS_URLS = frozenset({CONDITIONS_TRADE_URL, CONDITIONS_QUOTE_URL})
CONDITIONS_TAPES = frozenset({"A", "B", "C"})

# ------------------------------------------------------------------------------------ scrubbing
_SECRETS = set()
_SECRETS_LOCK = threading.Lock()


def register_secret(value):
    if value:
        with _SECRETS_LOCK:
            _SECRETS.add(str(value))
            _SECRETS.add(urllib.parse.quote(str(value), safe=""))


def scrub(text):
    """str(text) with every registered secret value replaced by ***."""
    s = str(text)
    with _SECRETS_LOCK:
        secrets = sorted(_SECRETS, key=len, reverse=True)
    for v in secrets:
        if v:
            s = s.replace(v, "***")
    return s


# --------------------------------------------------------------------------------------- errors
class UrlNotAllowed(ValueError):
    pass


class MissingKeys(RuntimeError):
    pass


class ApiError(Exception):
    """HTTP-level failure. The message is scrubbed and truncated at construction."""

    def __init__(self, status, message):
        self.status = status
        self.message = scrub(message)[:300]
        super().__init__("HTTP %s: %s" % (status, self.message))


class AuthError(ApiError):
    """401 / 403: fatal, never retried."""


class RetriesExhausted(ApiError):
    pass


# ----------------------------------------------------------------------------------- .env keys
def parse_env(path, wanted=KEY_NAMES):
    """Tiny .env parser: KEY=VALUE, optional 'export ', optional quotes. Keeps only `wanted` names."""
    found = {}
    p = Path(path)
    if not p.is_file():
        return found
    for raw in p.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k not in wanted:
            continue
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        else:
            v = re.split(r"\s+#", v, maxsplit=1)[0].strip()
        found[k] = v
    return found


def load_keys(env_path=None):
    keys = parse_env(env_path if env_path is not None else DEFAULT_ENV_PATH)
    missing = [n for n in KEY_NAMES if not keys.get(n)]
    if missing:
        raise MissingKeys("missing key(s) in .env: " + ", ".join(missing))
    return keys


# ---------------------------------------------------------------------------------- rate limiter
class TokenBucket:
    """Global rate limiter shared by all threads: at most `rate_per_min` grants in any 60 s window.

    A classic refilling bucket would allow a start-up burst of `rate_per_min` plus the refill (up to
    twice the limit inside one rolling minute), so this uses a strict rolling window: a grant is
    allowed only if fewer than `rate_per_min` grants happened in the previous 60 s.
    """

    def __init__(self, rate_per_min=RATE_PER_MIN, clock=time.monotonic, sleep=time.sleep, window_s=60.0):
        if rate_per_min < 1:
            raise ValueError("rate_per_min must be >= 1")
        self._cap = int(rate_per_min)
        self._clock = clock
        self._sleep = sleep
        self._window = float(window_s)
        self._grants = deque()
        self._lock = threading.Lock()

    def acquire(self):
        while True:
            with self._lock:
                now = self._clock()
                while self._grants and self._grants[0] <= now - self._window:
                    self._grants.popleft()
                if len(self._grants) < self._cap:
                    self._grants.append(now)
                    return now
                wait = self._grants[0] + self._window - now
            self._sleep(max(wait, 0.001))


# ----------------------------------------------------------------------------------- transport
def _urllib_transport(method, url, headers, timeout):
    """The only place in the project that opens a network connection. Returns (status, headers, body)."""
    req = urllib.request.Request(url, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except Exception:
            body = b""
        return e.code, dict(e.headers.items()) if e.headers is not None else {}, body


def _hget(headers, name):
    if not headers:
        return None
    low = name.lower()
    for k, v in headers.items():
        if str(k).lower() == low:
            return v
    return None


# ------------------------------------------------------------------------------------- client
class AlpacaClient:
    def __init__(self, keys=None, env_path=None, rate_per_min=RATE_PER_MIN, clock=time.monotonic,
                 sleep=time.sleep, wallclock=time.time, rng=None, transport=None, timeout=TIMEOUT_S):
        if keys is None:
            keys = load_keys(env_path)
        missing = [n for n in KEY_NAMES if not keys.get(n)]
        if missing:
            raise MissingKeys("missing key(s): " + ", ".join(missing))
        self._keys = {n: keys[n] for n in KEY_NAMES}
        for v in self._keys.values():
            register_secret(v)
        self._sleep = sleep
        self._wallclock = wallclock
        self._rng = rng if rng is not None else random.Random()
        self._transport = transport if transport is not None else _urllib_transport
        self._timeout = timeout
        self.bucket = TokenBucket(rate_per_min, clock, sleep)
        self._stats_lock = threading.Lock()
        self._requests = 0
        self._bytes = 0
        self._statuses = Counter()
        self._tl = threading.local()

    # -- statistics ---------------------------------------------------------------------------
    def stats(self):
        with self._stats_lock:
            return {"requests": self._requests, "bytes_received": self._bytes,
                    "statuses": dict(self._statuses)}

    def thread_requests(self):
        """Requests issued so far by the calling thread (used for per-work-item counts)."""
        return getattr(self._tl, "requests", 0)

    # -- request preparation ------------------------------------------------------------------
    @staticmethod
    def _check_url(url):
        if url not in ALLOWED_URLS:
            raise UrlNotAllowed("URL not allowed by the client allowlist: " + scrub(url)[:200])

    @staticmethod
    def _prepare_params(url, params):
        p = {str(k): v for k, v in (params or {}).items() if v is not None}
        if url == BARS_URL:
            for k, want in FORCED_BAR_PARAMS.items():
                if k in p and str(p[k]) != want:
                    raise ValueError("%s must be %r on every bars call (got %r)" % (k, want, p[k]))
                p[k] = want
            if str(p.get("adjustment")) not in ADJUSTMENTS:
                raise ValueError("adjustment must be stated explicitly as one of %s" % sorted(ADJUSTMENTS))
        elif url in TICK_URLS:
            label = url.rsplit("/", 1)[1]               # "trades" | "quotes" | "auctions"
            for k, want in FORCED_BAR_PARAMS.items():
                if k in p and str(p[k]) != want:
                    raise ValueError("%s must be %r on every %s call (got %r)" % (k, want, label, p[k]))
                p[k] = want
            extra = set(p) - TRADES_PARAMS - set(FORCED_BAR_PARAMS)
            if extra:
                raise ValueError("parameters not allowed on %s: %s" % (label, sorted(extra)))
        elif url in CONDITIONS_URLS:
            extra = set(p) - {"tape"}
            if extra:
                raise ValueError("parameters not allowed on conditions: %s" % sorted(extra))
            if not isinstance(p.get("tape"), str) or p["tape"] not in CONDITIONS_TAPES:
                raise ValueError("tape is required on conditions and must be one of %s (got %r)" % (
                    sorted(CONDITIONS_TAPES), p.get("tape")))
        else:
            extra = set(p) - ASSET_PARAMS - {"page_token"}
            if extra:
                raise ValueError("parameters not allowed on the asset list: %s" % sorted(extra))
        return p

    def _headers(self):
        return {
            "APCA-API-KEY-ID": self._keys["ALPACA_API_KEY"],
            "APCA-API-SECRET-KEY": self._keys["ALPACA_SECRET_KEY"],
            "Accept": "application/json",
            "User-Agent": "orderflow-lab-phase1/1.0",
        }

    def _send(self, full_url):
        """One HTTP attempt: (status, headers, body, network_error_text). Counts the request."""
        self.bucket.acquire()
        self._tl.requests = getattr(self._tl, "requests", 0) + 1
        status, hdrs, body, neterr = None, {}, b"", None
        try:
            status, hdrs, body = self._transport("GET", full_url, self._headers(), self._timeout)
            body = body or b""
        except Exception as e:  # network error, timeout, connection reset
            neterr = type(e).__name__ + ": " + scrub(e)[:200]
        with self._stats_lock:
            self._requests += 1
            self._bytes += len(body)
            self._statuses[str(status) if neterr is None else "network_error"] += 1
        return status, hdrs, body, neterr

    @staticmethod
    def _error_text(body, status):
        text = body.decode("utf-8", "replace") if body else ""
        try:
            data = json.loads(text)
            if isinstance(data, dict) and data.get("message"):
                text = str(data["message"])
        except ValueError:
            pass
        return scrub(text)[:300] or ("HTTP %s" % status)

    def _backoff(self, attempt):
        base = 2.0 ** (attempt - 1)                     # 1, 2, 4, 8, 16, 32
        return min(60.0, base * (1.0 + 0.25 * self._rng.random()))

    def _rate_limit_wait(self, headers, n_waits):
        reset = _hget(headers, "X-RateLimit-Reset")
        try:
            r = float(reset)
            wait = r - self._wallclock() if r > 1e9 else r
            return min(60.0, max(1.0, wait)) + self._rng.random() * 0.5
        except (TypeError, ValueError):
            return min(60.0, 2.0 ** min(n_waits - 1, 5)) * (1.0 + 0.25 * self._rng.random())

    # -- public API ---------------------------------------------------------------------------
    def get(self, url, params=None):
        """GET `url` (must be allowlisted) and return the parsed JSON body."""
        self._check_url(url)
        p = self._prepare_params(url, params)
        query = urllib.parse.urlencode(p, safe=",:", quote_via=urllib.parse.quote)
        full = url + ("?" + query if query else "")
        attempts = 0
        rl_waits = 0
        while True:
            status, hdrs, body, neterr = self._send(full)
            if neterr is None and status is not None and 200 <= status < 300:
                try:
                    return json.loads(body.decode("utf-8"))
                except ValueError:
                    neterr = "unreadable JSON body"
            if neterr is None and status == 429:
                rl_waits += 1
                if rl_waits > MAX_RATE_LIMIT_WAITS:
                    raise ApiError(429, "rate limited %d times in a row" % rl_waits)
                self._sleep(self._rate_limit_wait(hdrs, rl_waits))
                continue
            if neterr is None and status in (401, 403):
                raise AuthError(status, self._error_text(body, status))
            if neterr is not None or (status is not None and status >= 500):
                attempts += 1
                if attempts >= MAX_TRIES:
                    raise RetriesExhausted(status or 0, "gave up after %d tries: %s" % (
                        attempts, neterr or self._error_text(body, status)))
                self._sleep(self._backoff(attempts))
                continue
            raise ApiError(status, self._error_text(body, status))

    def paginate(self, url, params=None, max_pages=1000000):
        """Yield every page of a paged endpoint, following next_page_token until it is null.

        A short page does NOT mean the end (docs); only a null token does.
        """
        base = dict(params or {})
        token = None
        seen = set()
        for _ in range(max_pages):
            p = dict(base)
            if token:
                p["page_token"] = token
            page = self.get(url, p)
            yield page
            token = page.get("next_page_token") if isinstance(page, dict) else None
            if not token:
                return
            if token in seen:
                raise ApiError(0, "repeated page token; aborting pagination")
            seen.add(token)
        raise ApiError(0, "page cap of %d reached" % max_pages)
