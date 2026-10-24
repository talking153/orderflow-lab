# Alpaca Market Data API: historical stock trades, quotes, bars (reference)

Access date for every source below: **2026-10-19**. Written for the orderflow-lab backtest (download SIP trades/quotes, classify trades as buys/sells).

## Method

- Pages were fetched as **raw text with `curl -sL`** (Bash), no summarising tool. ReadMe serves a markdown version when `.md` is appended to a page URL, and `https://docs.alpaca.markets/llms.txt` is the site index (HTTP 200, 152,675 bytes). Every fact below was read in the saved raw files; quotes are copied verbatim from them.
- The un-prefixed paths `https://docs.alpaca.markets/reference/stocktrades.md` and `.../stockquotes.md` returned **404 "Page not found"** (saved as `reference_stocktrades.md`, `reference_stockquotes.md`, stubs only). The working paths are the `/us/` ones listed in `llms.txt` (e.g. `/us/reference/stocktrades-1.md`). `reference_stockbars.md` (un-prefixed) returned 200 and is the same size as `us_reference_stockbars.md`.
- **No Alpaca API host was called** (no data.alpaca.markets, no paper-api). Therefore the live condition-code mappings (`/v2/stocks/meta/conditions/{trade|quote}`) and the exchange-code mapping were NOT fetched; they are dynamic endpoints, see sections 4 and 5.
- Reference pages (trades/quotes/bars) are OpenAPI JSON embedded in markdown. Facts come from their `parameters` / `schemas` blocks and page text.
- Wording rule: lines starting `NOT IN DOCS` = searched and not found. `ASSUMPTION (not from Alpaca docs)` = general knowledge or inference, not verified.

### Raw files saved
Folder: `C:\path\to\AppData\Local\Temp\claude\C--Users-user-Projects-orb-sip\80376cd8-62f2-4ddb-a8ee-d2fb5bfda505\scratchpad\p14_docs\`
(Copied byte-identical into the repo on 2026-10-24: `docs\reference\raw\p14_alpaca_docs\` — same file names. The scratchpad folder is temporary; use the repo copy.)

| Tag | File | Source URL (all accessed 2026-10-19) |
|---|---|---|
| R-TR | `us_reference_stocktrades-1.md` | https://docs.alpaca.markets/us/reference/stocktrades-1.md (page `updatedAt: 2026-05-27`) |
| R-TR1 | `us_reference_stocktradesingle-1.md` | https://docs.alpaca.markets/us/reference/stocktradesingle-1.md |
| R-Q | `us_reference_stockquotes-1.md` | https://docs.alpaca.markets/us/reference/stockquotes-1.md |
| R-Q1 | `us_reference_stockquotesingle-1.md` | https://docs.alpaca.markets/us/reference/stockquotesingle-1.md |
| R-B | `us_reference_stockbars.md` (also `reference_stockbars.md`) | https://docs.alpaca.markets/us/reference/stockbars.md |
| R-B1 | `us_reference_stockbarsingle-1.md` | https://docs.alpaca.markets/us/reference/stockbarsingle-1.md |
| R-COND | `us_reference_stockmetaconditions-1.md` | https://docs.alpaca.markets/us/reference/stockmetaconditions-1.md |
| R-EXCH | `us_reference_stockmetaexchanges-1.md` | https://docs.alpaca.markets/us/reference/stockmetaexchanges-1.md |
| R-AUC | `us_reference_stockauctions-1.md` | https://docs.alpaca.markets/us/reference/stockauctions-1.md |
| R-LT | `us_reference_stocklatesttrades-1.md` | https://docs.alpaca.markets/us/reference/stocklatesttrades-1.md |
| R-HSD | `us_docs_historical-stock-data-1.md` | https://docs.alpaca.markets/us/docs/historical-stock-data-1.md (`updatedAt: 2026-02-11`) |
| R-FAQ | `us_docs_market-data-faq.md` | https://docs.alpaca.markets/us/docs/market-data-faq.md (`updatedAt: 2026-09-21`) |
| R-ABOUT | `us_docs_about-market-data-api.md` | https://docs.alpaca.markets/us/docs/about-market-data-api.md (`updatedAt: 2026-10-06`) |
| R-HAPI | `us_docs_historical-api.md` | https://docs.alpaca.markets/us/docs/historical-api.md |
| R-STREAM | `us_docs_real-time-stock-pricing-data.md`, `us_docs_streaming-market-data.md` | https://docs.alpaca.markets/us/docs/real-time-stock-pricing-data.md , .../streaming-market-data.md |
| R-LEARN | `learn_stock-minute-bars.html` (+ my text extraction `learn_stock-minute-bars.txt`) | https://alpaca.markets/learn/stock-minute-bars/ (Alpaca blog, **not** docs.alpaca.markets; dated "Jul 19, 2022"; linked from R-STREAM) |
| R-IDX | `llms.txt` | https://docs.alpaca.markets/llms.txt |
| (unused) | `us_docs_getting-started-with-alpaca-market-data.md` | https://docs.alpaca.markets/us/docs/getting-started-with-alpaca-market-data.md (crypto examples only; nothing used) |
| (404 stubs) | `reference_stocktrades.md`, `reference_stockquotes.md` | un-prefixed URLs, 404 |
| (derived) | `cond_table.txt` | my reformat of R-FAQ lines 280-317 (colour emoji replaced by G/R/Y) |

Injection check: none of the fetched pages contained text addressed to an AI agent or asking for any action. (The `agentTools` front-matter in every `.md` and the 404 stub's line "Use the agentTools in the front matter above to search the docs or browse the index" are generic site boilerplate; ignored.)

---

## 1. Historical trades

Source: R-TR (multi) and R-TR1 (single), accessed 2026-10-19. Servers listed there: `https://data.alpaca.markets` (Production), `https://data.sandbox.alpaca.markets` (Sandbox). Base URL also in R-HAPI: `https://data.alpaca.markets/{version}`.

### 1.1 Endpoints
- Multi-symbol: `GET /v2/stocks/trades` (R-TR). Single-symbol: `GET /v2/stocks/{symbol}/trades` (R-TR1).
- Auth (R-TR `securitySchemes`): headers `APCA-API-KEY-ID` and `APCA-API-SECRET-KEY`, or HTTP Basic.
- Sorting/paging (R-TR page text): "The returned results are sorted by symbol first then by trade timestamp. This means that you are likely to see only one symbol in your first response if there are enough trades for that symbol to hit the limit you requested." and "In these situations, if you keep requesting again with the `next_page_token` from the previous response, you will eventually reach the other symbols if any trades were found for them."
- Error codes (R-TR): 400 invalid parameter, 401 auth missing/invalid, 403 forbidden, 429 "Too many requests. You hit the rate limit.", 500 internal. Rate-limit response headers: `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset` ("Request limit per minute.", "Request limit per minute remaining.", "The UNIX epoch when the remaining quota changes.").

### 1.2 Query parameters (identical for both endpoints except `symbols` vs path `{symbol}`; R-TR1 vs R-TR diff checked)
| Param | Facts (verbatim where quoted) | Source |
|---|---|---|
| `symbols` (multi, required) | "A comma-separated list of stock symbols." example `AAPL,TSLA`. Max number of symbols per request: **NOT IN DOCS** (searched trades/quotes/bars/FAQ/about pages) | R-TR |
| `{symbol}` (single, path, required) | "The symbol to query." | R-TR1 |
| `start` | "The inclusive start of the interval. Format: RFC-3339 or YYYY-MM-DD. Default: the beginning of the current day, but at least 15 minutes ago if the user doesn't have real-time access for the feed." Examples include nanosecond RFC-3339 and `2024-01-03T09:30:00-04:00` | R-TR |
| `end` | "The inclusive end of the interval. Format: RFC-3339 or YYYY-MM-DD. Default: the current time if the user has a real-time access for the feed, otherwise 15 minutes before the current time." | R-TR |
| `limit` | "The maximum number of data points to return in the response page. The API may return less, even if there are more available data points in the requested interval. Always check the `next_page_token` for more pages. The limit applies to the total number of data points, not per symbol!" Schema: integer, default 1000, minimum 1, **maximum 10000**. | R-TR |
| `page_token` | "The pagination token from which to continue. The value to pass here is returned in specific requests when more data is available, usually because of a response result limit." | R-TR |
| `sort` | "Sort data in ascending or descending order."; enum `asc`, `desc`; default `asc` | R-TR |
| `feed` | "The source feed of the data. - `sip`: all US exchanges - `iex`: Investors EXchange - `boats`: Blue Ocean ATS, overnight US trading data - `otc`: over-the-counter exchanges". Enum `iex, otc, sip, boats`; schema `default: "sip"`. (R-FAQ says something different about the default, see section 6.) | R-TR |
| `asof` | "The as-of date of the queried stock symbol(s). Format: YYYY-MM-DD. Default: current day." Used to follow ticker renames; "The special value of "-" means symbol mapping is skipped." | R-TR |
| `currency` | "The currency of all prices in ISO 4217 format. Default: USD." | R-TR |

No other query parameters are defined on the trades endpoints (the OpenAPI `parameters` list is exactly: symbols, start, end, limit, asof, feed, currency, page_token, sort). There is no parameter to filter by condition code, exchange or time of day: NOT IN DOCS (searched the parameter list).

### 1.3 Paging: is `limit` total or per symbol?
- Total. Verbatim (R-TR `limit`): "The limit applies to the total number of data points, not per symbol!"
- Because results are ordered symbol-first, a page may contain a single symbol only (quote in 1.1); follow `next_page_token` until it is `null` (schema: `next_page_token` is `string` or `null`, R-TR `schemas.next_page_token`).
- A page can be shorter than `limit` even if more data exists (verbatim in the `limit` row).

### 1.4 Response
- Multi: `{"trades": {"AAPL": [ ... ]}, "next_page_token": ..., "currency": ...}` (R-TR `stock_trades_resp`; `trades` and `next_page_token` required).
- Single: `{"symbol": "AAPL", "trades": [ ... ], "next_page_token": ...}` (R-TR1 `stock_trades_resp_single`; `symbol` also required).
- Trade object (R-TR `stock_trade`; required: t, i, x, p, s, c, z). Example from the page: `{"c":["@","T"],"i":1,"p":178.26,"s":246,"t":"2022-01-03T09:00:00.086175744Z","x":"P","z":"C"}`.

| Field | Meaning (verbatim from schema) | Type |
|---|---|---|
| `t` | "Timestamp in RFC-3339 format with nanosecond precision." (nanosecond precision, e.g. `...09:00:00.086175744Z`) | string date-time |
| `p` | "Trade price." | double |
| `s` | "Trade size." (no unit text given) | uint32 |
| `x` | "Exchange code. See `v2/stocks/meta/exchanges` for more details." | string |
| `i` | "Trade ID sent by the exchange." | uint64 |
| `c` | "Condition flags. See `v2/stocks/meta/conditions/trade` for more details." (array of strings) | array |
| `z` | Tape: "A: New York Stock Exchange", "B: NYSE Arca, Bats, IEX and other regional exchanges", "C: NASDAQ", "N: Overnight", "O: OTC" (enum A,B,C,N,O) | string |
| `u` | "Update to the trade. This field is optional, if it's missing, the trade is valid. Otherwise, it can have these values: - canceled: indicates that the trade has been canceled - incorrect: indicates that the trade has been corrected and the given trade is no longer valid - corrected: indicates that this trade is the correction of a previous (incorrect) trade" | string, optional |

- `t` meaning (participant timestamp vs SIP timestamp): **NOT IN DOCS** for the trades endpoint (searched R-TR/R-TR1). Related, conflicting hints for bars: R-FAQ says "The (SIP) timestamp of the trade is truncated to the minute for minute bars", while the 2022 blog R-LEARN says bars use "the trade execution, or 'participant', timestamp".
- Exchange-code mapping (`x`, `bx`, `ax`): endpoint `v2/stocks/meta/exchanges` (R-EXCH, "Returns the mapping between the stock exchange codes and the corresponding exchange names."); the mapping itself is NOT IN DOCS as a static page.
- Ordering of equal timestamps / meaning of trade id across exchanges: NOT IN DOCS. (R-TR1 example shows two trades with the same `t` and consecutive `i`: 73833, 73834.)

---

## 2. Historical quotes

Source: R-Q (multi), R-Q1 (single), accessed 2026-10-19. A diff of R-Q against R-TR showed the same parameter set (symbols, start, end, limit, asof, feed, currency, page_token, sort) with the same defaults/maximum (limit default 1000, max 10000, "total number of data points, not per symbol"), the same feed enum (`iex, otc, sip, boats`, default `sip`) and the same sort enum.

### 2.1 Endpoints
- Multi: `GET /v2/stocks/quotes`. Single: `GET /v2/stocks/{symbol}/quotes`.
- Page text (R-Q): "The returned results are sorted by symbol first, then by the quote timestamp. This means that you are likely to see only one symbol in your first response if there are enough quotes for that symbol to hit the limit you requested."

### 2.2 Response
- Multi: `{"quotes": {"AAPL": [...]}, "next_page_token": ..., "currency": ...}`; single: `{"symbol":..., "quotes":[...], "next_page_token":...}` (R-Q1: `symbol` required).
- Quote object, "The best bid and ask information for a given security." (R-Q `stock_quote`). Required: t, bx, bp, bs, ap, as, ax, c, z. Example from the page: `{"ap":387.7,"as":1,"ax":"C","bp":387.67,"bs":1,"bx":"N","c":["R"],"t":"2021-02-06T13:35:08.946977536Z","z":"C"}`.

| Field | Meaning (verbatim) |
|---|---|
| `t` | "Timestamp in RFC-3339 format with nanosecond precision." |
| `bp` | "Bid price. 0 means the security has no active bid." |
| `bs` | "Bid size in shares (round lots prior to November 3, 2025)." (uint32) |
| `bx` | "Bid exchange. See `v2/stocks/meta/exchanges` for more details." |
| `ap` | "Ask price. 0 means the security has no active ask." |
| `as` | "Ask size in shares (round lots prior to November 3, 2025)." (uint32) |
| `ax` | "Ask exchange. See `v2/stocks/meta/exchanges` for more details." |
| `c` | "Condition flags. See `v2/stocks/meta/conditions/quote` for more details. If the array contains one flag, it applies to both the bid and ask. If the array contains two flags, the first one applies to the bid and the second one to the ask." |
| `z` | Tape, same enum as trades (A, B, C, N, O) |

- Sizes are in **round lots before 2025-11-03** and in shares after (verbatim above). This matters for 2024-2025 quote data. The live-stream doc R-STREAM still says "ask size in round lots" / "bid size in round lots" for `as`/`bs` (inconsistent with the REST wording; the stream is not used by this project).
- Whether the REST quotes are the consolidated NBBO or every exchange's top-of-book quote: NOT IN DOCS (only "The best bid and ask information for a given security."). The R-Q example has `"ax": " "` (blank exchange) with `"ap": 0`, consistent with "0 means the security has no active ask".
- Quote `t` source (participant vs SIP timestamp): NOT IN DOCS.

---

## 3. Historical bars (`/v2/stocks/bars`)

Source: R-B and R-B1 (single: `GET /v2/stocks/{symbol}/bars`; diff vs multi = only `symbols` query vs `symbol` path param), accessed 2026-10-19.

| Param | Facts (verbatim where quoted) |
|---|---|
| `symbols` | required, comma-separated (as trades) |
| `timeframe` (required) | "The timeframe represented by each bar in aggregation. You can use any of the following values: - `[1-59]Min` or `[1-59]T`, e.g. `5Min` or `5T` creates 5-minute aggregations - `[1-23]Hour` or `[1-23]H`, e.g. `12Hour` or `12H` creates 12-hour aggregations - `1Day` or `1D` creates 1-day aggregations - `1Week` or `1W` creates 1-week aggregations - `[1,2,3,4,6,12]Month` or `[1,2,3,4,6,12]M` ...". Example value on the page: `1Min`. |
| `start`, `end` | Same text as trades (inclusive; RFC-3339 or YYYY-MM-DD; same 15-minute default rule). |
| `limit` | Same as trades: default 1000, min 1, max 10000, "total number of data points, not per symbol". |
| `adjustment` | "Specifies the adjustments for the bars. - `raw`: no adjustments - `split`: adjust price and volume for forward and reverse stock splits - `dividend`: adjust price for cash dividends - `spin-off`: adjust price for spin-offs - `all`: apply all above adjustments". Combine with commas, e.g. `split,spin-off`. Default `raw`. |
| `feed` | Same enum/default as trades (`sip` default in schema; `iex`, `otc`, `boats`). |
| `asof`, `currency`, `page_token`, `sort` | Same as trades (sort default `asc`). |

- Response bar (R-B `stock_bar`, "OHLC aggregate of all the trades in a given interval."): `t` (timestamp), `o`, `h`, `l`, `c`, `v` ("Bar volume.", int64), `n` ("Trade count in the bar."), `vw` ("Volume weighted average price."). All required. Multi response: `{"bars": {SYM: [...]}, "next_page_token", "currency"}`. Page text: "The returned results are sorted by symbol first, then by bar timestamp."
- How a minute bar is built (R-FAQ "How are bars aggregated?"): "Minute and daily bars are aggregated from trades. The (SIP) timestamp of the trade is truncated to the minute for minute bars and to the day (in New York) for daily bars. For example, a trade at 14:52:28 belongs to the 14:52:00 minute bar, which contains all the trades between 14:52:00 (inclusive) and 14:53:00 (exclusive). The timestamp of the bar is the left side of the interval (14:52:00 in this example)."
- Emission rule (R-FAQ): "Finally, the bar is only emitted if none of its fields (open, high, low, close, volume) are 0. So if there are no trades in the bar's interval, or if there's only a single `I` trade (which only updates the volume, but none of the prices), then no bar is generated."
- **Do bars include pre/post-market prints?**
  - The REST bars reference pages have no session/extended-hours parameter and no sentence on sessions: NOT IN DOCS (searched R-B and R-B1 for "pre-market", "extended", "session", "regular hours").
  - R-FAQ's table has `T` "Extended Hours Trade" updating open/close, high/low and volume of **minute** bars (section 4.2), which implies extended-hours trades are inside minute bars. ASSUMPTION (not from Alpaca docs): this is my inference from the table; no sentence says so for REST.
  - Statement about WebSocket minute bars only (R-STREAM): "Trades from pre-market and aftermarket are also aggregated and sent out on the bars channel."
  - Daily bars: `T` updates only volume (not O/H/L/C) per the table. FAQ daily-bar examples are stamped `04:00:00Z` (New York midnight in EDT).
- **16:00 closing-auction print in bars**: see section 7 (condition `6` updates minute bars; `M` and `9` do not).
- Late trades: R-LEARN (blog, 2022, not docs): "Bars are calculated, and available, 1 second after the close of each minute (eg the 9:31 bar is calculated at 9:32:01). Because trade data can be delivered up to 10 seconds after the actual execution, the bar is then recalculated after 30 seconds (eg the 9:31 bar is re-calculated at 9:32:30) and will include any trades received after the initial calculation." R-STREAM `updatedBars`: "Updated bars are emitted after each half-minute mark if a "late" trade arrived after the previous minute mark." Both describe live bars; behaviour of historical REST bars for very late trades: NOT IN DOCS.
- Higher timeframes (R-FAQ): "All the other non-minute and non-daily bars are aggregated from the minute and daily bars."

---

## 4. Trade condition codes; what bars include/exclude; cancelled/corrected trades

### 4.1 Where the code list lives
- Condition names come from `GET /v2/stocks/meta/conditions/{ticktype}?tape=A|B|C` (R-COND): "Returns the mapping between the condition codes and names." Path `ticktype` enum `trade`, `quote`; query `tape` required, enum `A`, `B`, `C` (tapes `N` and `O` are not accepted there). The page itself holds only the example `{"@": "Regular Sale","A": "Acquisition","B": "Bunched Trade"}`. The full mapping is NOT IN DOCS as a static page (it needs an API call, which this ticket forbids). **Open point: fetch it once with a key and cache it.**
- The only static list of stock trade-condition codes in the docs is the bar-update table in R-FAQ (below): 30 distinct codes plus the blank (space) code, which appears in the table as a space in backticks. Codes that may exist on the tapes but are absent from that table: NOT IN DOCS (the page does not say how an unlisted code is treated).

### 4.2 Alpaca's bar update table (copy of R-FAQ, 38 rows)
Source: https://docs.alpaca.markets/us/docs/market-data-faq.md , section "How are bars aggregated?" (page `updatedAt: 2026-09-21`), accessed 2026-10-19. Reformatted from raw lines 280-317 (`cond_table.txt`). Legend, verbatim from the page: ":green_circle: means that the given condition updates the value", ":yellow_circle: means that the given condition updates the open / close price only if the trade is the first trade of the bar", ":red_circle: means that the given condition does not update the value". Here **G = updates, Y = updates open/close only if first trade of the bar, R = does not update**. Bar type: M = minute, D = daily (MD = both). Tape per R-FAQ: "`A`, `B`: NYSE, `C`: Nasdaq, `O`: OTC". Alpaca's descriptions are copied as written (note: the page labels `B` "Average Price Trade" on tapes A/B but "Bunched Trade" on tape C).

| Cond | Description (Alpaca) | Tape | Bar type | Upd open/close | Upd high/low | Upd volume |
|---|---|---|---|---|---|---|
| ` ` | Regular Sale | AB | MD | G | G | G |
| `@` | Regular Sale | CO | MD | G | G | G |
| `A` | Acquisition | C | MD | G | G | G |
| `B` | Average Price Trade | AB | MD | R | R | G |
| `B` | Bunched Trade | C | MD | G | G | G |
| `C` | Cash Sale | ABCO | MD | R | R | G |
| `D` | Distribution | C | MD | G | G | G |
| `E` | Automatic Execution | AB | MD | G | G | G |
| `F` | Intermarket Sweep | ABC | MD | G | G | G |
| `G` | Bunched Sold Trade | C | M | R | R | G |
| `G` | Bunched Sold Trade | C | D | Y | G | G |
| `H` | Price Variation Trade | ABC | MD | R | R | G |
| `I` | Odd Lot Trade | ABCO | MD | R | R | G |
| `K` | Rule 127 or Rule 155 | ABC | MD | G | G | G |
| `L` | Sold Last | ABC | MD | G | G | G |
| `M` | Market Center Official Close | ABC | MD | R | R | R |
| `N` | Next Day | ABCO | MD | R | R | G |
| `O` | Market Center Opening Trade | ABC | MD | G | G | G |
| `P` | Prior Reference Price | ABCO | M | R | R | G |
| `P` | Prior Reference Price | ABCO | D | Y | G | G |
| `Q` | Market Center Official Open | ABC | MD | R | R | R |
| `R` | Seller | ABCO | MD | R | R | G |
| `T` | Extended Hours Trade | ABCO | M | G | G | G |
| `T` | Extended Hours Trade | ABCO | D | R | R | G |
| `U` | Extended Trading Hours | ABCO | MD | R | R | G |
| `V` | Contingent Trade | ABC | MD | R | R | G |
| `W` | Average Price Trade | CO | MD | R | R | G |
| `X` | Cross Trade | ABC | MD | G | G | G |
| `Y` | Yellow Flag Regular Trade | C | MD | G | G | G |
| `Z` | Sold Out Of Sequence | ABC | M | R | R | G |
| `Z` | Sold Out Of Sequence | ABC | D | Y | G | G |
| `4` | Derivatively Priced | ABC | M | R | R | G |
| `4` | Derivatively Priced | ABC | D | Y | G | G |
| `5` | Market Center Reopening Trade | ABC | MD | G | G | G |
| `6` | Market Center Closing Trade | ABC | MD | G | G | G |
| `7` | Qualified Contingent Trade | ABC | MD | R | R | G |
| `9` | Corrected Consolidated Close | ABC | M | R | R | R |
| `9` | Corrected Consolidated Close | ABC | D | G | G | R |

Rules stated on the same page (R-FAQ, verbatim):
- "A trade can have more than one condition. In this case the strictest rule is applied."
- "In the original CTS / UTP specifications, there are some more complicated update rules (see the footnotes in the linked specifications), but we don't use any of these. In most of the cases, we simply use :yellow_circle: (or :green_circle:) instead."
- Minute-vs-daily example from the page: "`P` (Prior Reference Price) relates to an obligation to trade at an earlier point in the trading day. This will update the high / low price of a daily bar but will not update the high / low price of a minute bar, because that price possibly happened in another minute."
- VWAP note: "The total volume is increased by the size of the trade if both the update high / low rule and the update volume rule is :green_circle:. This means that this volume can be different from the "normal" volume field of the bar if there are trades in the bar that update the volume but not the high / low price (for example condition `R`)".

### 4.3 What this means for minute bars (read directly from the table, rows with bar type M or MD)
- Do NOT update open/close **and** high/low (price-excluded, but still counted in volume unless noted): `B` (tapes A/B), `C`, `G`, `H`, `I`, `N`, `P`, `R`, `U`, `V`, `W`, `Z`, `4`, `7`.
- Do not update price **or volume** at all (excluded from minute bars entirely): `M` (Market Center Official Close), `Q` (Market Center Official Open), `9` (Corrected Consolidated Close).
- Everything else listed updates all three: blank/`@` (regular sale), `A`, `B` (tape C), `D`, `E`, `F` (Intermarket Sweep), `K`, `L`, `O`, `T` (extended hours), `X`, `Y`, `5`, `6`.
- Bar volume therefore **includes** odd lots (`I`) and many other conditions; it excludes only `M`, `Q`, `9` (minute) per the table. The trade count `n` follows the volume rule ("The trade count is increased by one if the update volume rule is :green_circle:").
- Latest-trades endpoint only (R-LT): "Trades with any conditions that causes them to not update the bar price are excluded. For example a trade with condition `I` (odd lot) will never appear on this endpoint." The **historical** trades pages (R-TR/R-TR1) contain no such exclusion statement, and the R-TR example response includes a trade with `"c":["@","F","T","I"]` (an odd-lot-flagged trade), so historical trades are returned unfiltered. ASSUMPTION (not from Alpaca docs): historical `/trades` returns all conditions; the docs show one unfiltered example but do not state it.

### 4.4 Older, conflicting list (secondary source, Alpaca blog R-LEARN, "Jul 19, 2022")
The blog lists "trade conditions which exclude a trade from a close price": `B` (CTS, tapes AB, "Average Price Trade"), `W` (UTDF, tape C, "Average Price Trade"), `4`, `7`, `9`, `C`, `G`, `H`, `I`, `M`, `N`, `P`, `Q`, `R`, `T` ("Form T"), `U` ("Extended Trading Hours (Sold Out of Sequence)"), `V`, `Z`. Difference vs the 2026 FAQ table: the blog excludes `T` from the close price (calling it "Form T"); the FAQ table has `T` "Extended Hours Trade" **updating** minute open/close. The FAQ is newer (`updatedAt: 2026-09-21`) and is a docs.alpaca.markets page, so it is the primary source here; the discrepancy is flagged in Open points.

### 4.5 Cancelled / corrected / erroneous trades
- Historical trades have the optional `u` field (verbatim in section 1.4): missing = "the trade is valid"; otherwise `canceled`, `incorrect` ("the given trade is no longer valid") or `corrected` ("this trade is the correction of a previous (incorrect) trade").
- NOT IN DOCS: whether the historical `/trades` endpoint returns trades carrying `u` at all, or drops cancelled/incorrect trades before serving; the schema allows the field and nothing says it is filtered. NOT IN DOCS: whether bars exclude trades later cancelled/corrected (searched R-FAQ bars section, R-B, R-LEARN: no mention). NOT IN DOCS: how a `corrected` trade links to the `incorrect` one in the historical response (no field like original id is in the historical schema; only the live stream has original/corrected fields).
- The FAQ's stock condition table contains **no** "Canceled"-type code for stocks (the separate options table does: e.g. `A` "Canceled", `C` "Last and Canceled"). So cancellations for stocks are carried by `u` (REST) and by stream messages, not by condition codes in this table.
- Live stream (R-STREAM, for context; not the REST data): "Trade Corrections: These messages indicate that a previously sent trade was incorrect and they contain the corrected trade." with fields `oi`, `op`, `os`, `oc` (original id/price/size/conditions) and `ci`, `cp`, `cs`, `cc` (corrected). "Trade Cancels/Errors: These messages indicate that a previously sent trade was canceled." with field `a` described as `action (“C” for cancel, “E” for error)`. "Subscription to trade corrections and cancel/errors is automatic when you subscribe to the trade channel."

---

## 5. Quote condition codes

- Endpoint exists: `GET /v2/stocks/meta/conditions/quote?tape=A|B|C` (R-COND; `ticktype` enum includes `quote`). The mapping itself is NOT IN DOCS as a static page; searched R-COND, R-Q, R-Q1, R-FAQ, R-STREAM, R-HSD, `llms.txt` (condition grep). Fetching it needs an API call (forbidden in this ticket).
- What the docs do say about how to read the field (R-Q `c`, verbatim): "If the array contains one flag, it applies to both the bid and ask. If the array contains two flags, the first one applies to the bid and the second one to the ask."
- Codes that appear in doc examples without definition: `R` (R-Q example, R-STREAM example), `Y` (R-Q multi example). Their meaning is NOT IN DOCS on those pages; do not rely on them.
- Whether any quote conditions mean "closed / non-firm / crossed / locked" quotes and how to filter them for a Lee-Ready-style quote test: NOT IN DOCS.

---

## 6. Plan / subscription limits

### 6.1 Plan table (verbatim rows from R-ABOUT "Equities", Trading API)
Source: https://docs.alpaca.markets/us/docs/about-market-data-api.md (`updatedAt: 2026-10-06`), accessed 2026-10-19.

| | Basic | Algo Trader Plus |
|---|---|---|
| Pricing | Free | $99 / month |
| Real-time market coverage | IEX | All US Stock Exchanges |
| Websocket subscriptions | 30 symbols | Unlimited |
| Historical data timeframe | Since 2016 | Since 2016 |
| Historical data limitation\* | latest 15 minutes | no restriction |
| Historical API calls | 200 / min | 10,000 / min |

- The `\*` after "limitation" has no footnote text anywhere on the page (grep of raw file: only the two table rows contain it). The meaning of the row comes from R-FAQ (6.2).
- Text above the table: "The **Basic** plan serves as the default option for both Paper and Live trading accounts, ensuring all users can access essential data with zero cost. However, this plan only includes limited real-time data: for equities only the IEX exchange".
- Rate limit: **200 calls/min on Basic** (table). Responses carry `X-RateLimit-Limit/-Remaining/-Reset` headers (section 1.1); 429 on excess. The per-call page size is capped at 10000 data points (`limit` maximum), so an upper bound of 200 x 10,000 = 2,000,000 records/min on Basic is **arithmetic from the two documented numbers** (ASSUMPTION (not from Alpaca docs): that the limit is counted per HTTP call, not per record, and no other throttle exists; the pages do not define "call").

### 6.2 The "15 minutes" rule (SIP without a subscription)
- R-FAQ (verbatim): "For historical queries, the `end` parameter must be at least 15 minutes old to query SIP data without a subscription."
- R-FAQ (verbatim): "if you get a message like `subscription does not permit querying recent SIP data` in the HTTP response body, make sure you have the proper subscription - for example to query any SIP trades or quotes in the last 15 minutes, you need the Algo Trader Plus subscription". (Error body example in R-FAQ for the latest-trade endpoint: `{"code":42210000,"message":"subscription does not permit querying recent SIP data"}`.)
- R-TR `start`/`end` defaults: end defaults to "15 minutes before the current time" without real-time access to the feed.
- Reading: on Basic, SIP historical **trades and quotes** older than 15 minutes are allowed; only the most recent 15 minutes are blocked. This is what the FAQ sentence says for "SIP trades or quotes" together; there is no separate sentence granting/denying quotes on the free plan.
- **Conflicting statement** (R-HSD, verbatim): "**iex** ... ℹ️ This is the only feed that can be used without a subscription." This contradicts the FAQ unless "subscription" there means "real-time". The FAQ is the more specific page; the conflict is recorded in Open points.
- **Default feed conflict**: R-TR/R-Q/R-B schema `stock_historical_feed` has `"default": "sip"`; R-FAQ says "The default value for `feed` is always the "best" available feed based on the user's subscription." and its latest-trade example on a free key defaulted to `iex`. Always pass `feed=sip` explicitly.
- Other feed notes (R-HSD): `iex` "accounts for approximately ~2.5% of the market volume"; `sip` "accounts for 100% of the market volume" and is consolidated by "UTP (Nasdaq) and CTA (NYSE)". R-HSD also lists an `overnight` feed that is not in the OpenAPI `feed` enum of the trades/quotes/bars pages.

### 6.3 Historical depth
- "Historical data timeframe: Since 2016" for both plans (R-ABOUT, verbatim row above).
- NOT IN DOCS: whether tick-level trades and quotes (not only bars) go back to 2016, and whether 2016-01-04 specifically is covered (searched R-ABOUT, R-HSD, R-HAPI, R-FAQ, R-TR, R-Q, R-B for "2016", "since", "history", "earliest"). The only dated depth statement is "Since 2016".
- NOT IN DOCS: any quote- or trade-specific history, size, or call limit different from the table (searched same pages).

---

## 7. Opening / closing auction prints

### 7.1 In trades (condition codes; from the R-FAQ table, Alpaca's own wording)
| Cond | Alpaca description | Effect on minute bar (open/close, high/low, volume) |
|---|---|---|
| `O` | Market Center Opening Trade | G, G, G |
| `Q` | Market Center Official Open | R, R, R (no effect at all) |
| `5` | Market Center Reopening Trade | G, G, G |
| `6` | Market Center Closing Trade | G, G, G |
| `M` | Market Center Official Close | R, R, R (no effect at all) |
| `9` | Corrected Consolidated Close | R, R, R (minute); daily: G, G, R |
| `X` | Cross Trade | G, G, G |

- The docs do not state in words that "`6` is the 16:00 closing-auction print" or that "`O` is the 09:30 opening-auction print"; they give only the description column above. NOT IN DOCS: a sentence mapping codes to "the official closing/opening auction". The mapping below in 7.2 (auctions endpoint) is the nearest documentation.

### 7.2 Auctions endpoint (explicit opening/closing data)
Source: R-AUC `https://docs.alpaca.markets/us/reference/stockauctions-1.md`, accessed 2026-10-19.
- `GET /v2/stocks/auctions` (multi-symbol); a single-symbol variant `.../stockauctionsingle-1` is listed in `llms.txt` (not fetched). Description (verbatim): "The historical auctions endpoint provides auction prices for a list of stock symbols between the specified dates." Parameters: symbols, start, end, limit (default 1000, max 10000), asof, `feed` ("Only `sip` is valid for auctions."), currency, page_token, sort.
- Response per symbol is a list of days; each day: `d` (date), `o` ("Opening auctions."), `c` ("Closing auctions. Every price / exchange / condition triplet is only shown once, with its earliest timestamp."). Each auction item: `c` ("The condition flag indicating that this is an auction. See `v2/stocks/meta/conditions/trade` for more details."), `p` ("Auction price."), `s` ("Auction trade size."), `t`, `x`.
- The page's example response (AAPL, 2022-10-12) shows closing items with `"c":"6"` and `"c":"M"` at `t = 2022-10-12T20:00:00.12...Z` (20:00 UTC = 16:00 New York in EDT) on exchanges `P` and `Q`, and opening items with `"c":"Q"` and `"c":"O"` at `2022-10-12T13:30:0x...Z` (13:30 UTC = 09:30 New York). So in the example, closing-auction prints carry condition `6` (and `M`) and opening-auction prints carry `O` (and `Q`). (Reading from the example JSON, not from a stated rule.)
- This endpoint is a **separate dataset** from `/trades`; the docs do not say whether the same prints appear as ordinary rows in `/trades` (they should, with the same conditions, but that is NOT IN DOCS).

### 7.3 In bars
- Closing trade `6` updates the minute bar's open/close, high/low and volume (table), so the 16:00 closing-auction print, if time-stamped inside 16:00:00-16:00:59.999, falls into the minute bar labelled 16:00 (derived from "bar contains all the trades between 14:52:00 (inclusive) and 14:53:00 (exclusive)" applied to 16:00). `M` and `9` do not touch minute bars. Whether the 16:00 bar is "regular-hours last bar" or "mixed with after-hours prints": NOT IN DOCS (no session boundary is described; `T` extended-hours trades in the same minute are also included).
- Opening: `O` updates minute bars; `Q` (Official Open) does not.

---

## Open points for the project

1. **Which trades to drop as cancelled/corrected.** Docs give a `u` field (`canceled`, `incorrect`, `corrected`; missing = valid). Plan: drop rows with `u` in {canceled, incorrect}; keep `corrected` rows (they are the replacement). NOT IN DOCS: whether the historical endpoint returns such rows at all, or silently omits cancels. Needs one empirical check (count of `u` values in a day of data), outside this doc-only ticket.
2. **Which condition codes to exclude from delta.** Alpaca documents only how conditions affect **bars** (table in 4.2), not which are suitable for buy/sell classification. For consistency with Alpaca's own bar prices/volume, a defensible exclusion set is the bar-price-excluded codes (`B`(A/B tapes), `C`, `G`, `H`, `I`, `N`, `P`, `R`, `U`, `V`, `W`, `Z`, `4`, `7`) plus `M`, `Q`, `9` (which update nothing in minute bars). Decision belongs to the project; if odd lots (`I`) are kept, remember Alpaca bar volume includes them. The condition names in the table are Alpaca's; the full mapping endpoint `/v2/stocks/meta/conditions/trade` must be fetched once with a key and cached (not done here). Codes not in the table: unknown treatment.
3. **Quotes on the free (Basic) plan.** Docs imply SIP historical quotes older than 15 minutes are available (FAQ: "to query any SIP trades or quotes in the last 15 minutes, you need the Algo Trader Plus subscription"), but no page explicitly says "historical quotes are included in Basic". The R-HSD sentence "the only feed that can be used without a subscription" (iex) conflicts. Needs an empirical test with `feed=sip` on an old date.
4. **Does 1-min SIP history reach 2016-01-04?** Docs only say "Since 2016" (both plans). Exact first date, and whether trade/quote tick history starts then: NOT IN DOCS. Needs an empirical test (earliest available bar/trade).
5. **Is the closing-auction print identifiable?** Partly. In trades, condition `6` ("Market Center Closing Trade") and `M` ("Market Center Official Close") are the closing-cross related codes, and `/v2/stocks/auctions` returns them explicitly (opening `O`/`Q`, closing `6`/`M`). The docs never state the code-to-auction mapping in words, and `M` does not update bars while `6` does. Treat the identification as "documented by example and by description", not by an explicit rule.
6. **Timestamp semantics.** `t` has nanosecond precision, but the docs do not say whether it is the exchange (participant) or SIP timestamp for trades/quotes; for bars R-FAQ says SIP timestamp while the 2022 blog says participant timestamp. Matters for trade/quote alignment in tick-rule/Lee-Ready logic. NOT IN DOCS.
7. **Quote semantics.** NBBO vs per-exchange quotes not stated; quote condition table NOT IN DOCS (needs `/v2/stocks/meta/conditions/quote`); quote sizes are round lots before 2025-11-03 and shares after (unit change inside a 2024-2026 sample).
8. **Rate limit budget.** Basic: 200 calls/min; `limit` max 10000 per page; `limit` is total across symbols, so multi-symbol requests are ordered symbol-first and a page may hold only one symbol.
9. **Always pass `feed=sip` explicitly** (schema default `sip` vs FAQ "best available feed" for default).
10. **Doc discrepancies to remember:** FAQ (2026) vs blog (2022) on condition `T` for the close price; FAQ vs R-HSD on free-plan SIP; REST vs stream on quote size units; `overnight` feed in prose but not in the `feed` enum.
11. **Pre/post-market in REST bars** is inferred (condition `T` rows), not stated for REST; only the WebSocket page states pre/after-market trades are aggregated into minute bars.
