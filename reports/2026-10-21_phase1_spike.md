# Phase 1 data spike: report

Project: orderflow-lab. Card P1.8. Written for the owner. This report is about DATA FEASIBILITY ONLY. No strategy (S1 or S2) was
run, no signal was computed, and nothing here says anything about profitability.

Source key used for citations (all paths relative to `C:\path\to\Projects\orderflow-lab`):

- `R` = `data\spike\results.json`; a citation like `R q4.seconds` is a JSON key path.
- `RS` = `data\spike\run_state.json`.
- `M:<name>` = `data\spike\<name>.meta.json`.
- `L#n` = row n of the internal work log (not published).
- `PLAN` = `docs\phase1_plan.md`; `DEC` = `docs\decisions.md`; `INV` = `docs\data_inventory.md`;
  `API` = `docs\reference\alpaca_api.md`; `CAL16` = `docs\reference\sources_calendar_fees_2016.md`.
- "Arithmetic:" marks a number I computed from cited numbers with a simple operation, shown in the line.
- "ASSUMPTION:" marks something not measured or not in a file.
- Units: MB = 10^6 bytes (`R units`). Times are America/New_York (ET) unless marked UTC.

## 1. Summary

1. Asked: 10 questions (PLAN): does the code work, is the copied data intact, what do the docs say, what does one SPY day of trades cost, do trades reproduce Alpaca's bars, are quotes available, how often do the tick and quote rules agree, do bars exist from 2016, where does the closing auction print sit, and what do the Phase 3 and 4 downloads cost.
2. Measured: 198 HTTP requests in two invocations, all HTTP 200, 183.9 MB received (Section 2). The heavy SPY day (2025-04-07) was NOT fetched (D-Q34).
3. Finding 1 (time): a trades page takes 5.06 s on average, about 12 pages per minute, not 180 per minute (`R q10.measured_seconds_per_page_by_endpoint.trades`). SPY + QQQ trades 2024-01-02 to 2026-10-12 = 86,859 requests = 122.1 h sequential (5.1 days), against 8.04 h at the 180/min floor and about 7.3 h in the pre-spike inventory (`R q10.trades_SPY_QQQ_total`, `INV`).
4. Finding 2 (disk): raw trades take 14.96 bytes per row in parquet (all 9 columns), not about 100; SPY + QQQ 2024 to 2026 is about 12.6 GB raw or 25 MB rolled up to 1-minute bars (`R q10`). The pre-spike "about 40 GB" for SPY is contradicted.
5. Finding 3 (quotes): historical SIP quotes ARE available on the Basic plan and were cheap: 26,854 SPY quotes in 10 minutes took 3 pages and 6.9 s; the SPY quote count was 2.4 times the trade count in the same window, and NEXA quotes were 0.69 times its trades (`R q6`, `R q7`). "Quotes are many times more numerous than trades" is contradicted.
6. Finding 4 (D-Q32 and D-Q33): volume-only trades (odd lots and similar) are 19.7 % of SPY volume and 23.3 % of QQQ volume (`R trade_composition`). The two quote-rule readings give different coverage and agreement (Section 3, Q7). Both decisions are still OPEN.
7. Finding 5 (history): 1-minute SIP bars exist from 2016-01-04 09:30 and none exist on 2015-12-31, so S2's first day (2016-01-04) has no previous close from Alpaca bars (`R q8`).
8. Finding 6 (trade filter): the FAQ volume rule minus rows flagged `u` reproduces Alpaca's 1-minute bar volume to a ratio of 0.99998 over 1,022 minutes (1,021 minutes exact) (`R q5._overall`).
9. Not done: heavy day, parallel connections, any tick data before 2026, more than 1 or 2 days per item. The Phase 1 verdict (Section 8): 8 of 10 questions ANSWERED, 2 PARTIAL, 0 NOT ANSWERED.

## 2. Run log

### 2.1 Invocations (`R run.per_invocation`, `RS history`)

| | Invocation 1 (base budget) | Invocation 2 (extension D-Q34) |
|---|---|---|
| Start to end (UTC) | 2026-10-20 18:48:10 to 19:03:11 | 2026-10-21 07:45:29 to 07:45:37 |
| Command | `run` | `run --only quotes_NEXA_2026-04-16 quotes_SPY_2026-04-16 --extension D-Q34` (`L#65`) |
| Status | stopped, `stop_kind` = `budget_time`: "wall-time cap reached: 901 s in total (cap 900 s ...)" | completed |
| HTTP requests (attempts) | 194, all HTTP 200 (`http_statuses`) | 4, all HTTP 200 |
| Seconds | 901.391 (cap 900, over by 1.391) | 8.343 |
| Bytes received | 180,645,738 | 3,247,771 |
| Items saved | 20 | 2 |
| Caps | 800 requests / 900 s | 300 requests / 1,200 s |

- Cumulative (`R run.cumulative_over_all_invocations`): 198 requests, 909.734 s, 2 invocations. Arithmetic: 194 + 4 = 198; 901.391 + 8.343 = 909.734; bytes 180,645,738 + 3,247,771 = 183,893,509 (183.9 MB).
- No HTTP 429, 401 or 403 occurred (only status 200 in both histories). The STOP rules of PLAN that concern 401, 403 and 429 were never triggered. The 800-request cap was not reached; the 900 s wall-time cap was. The plan had budgeted "about 3 minutes" for about 460 requests (PLAN, budget section), because it assumed 180 requests per minute.
- Time-of-day note: invocation 1 ran 14:48 to 15:03 ET on 2026-10-20 (US market hours, derived from the UTC times); invocation 2 ran at 03:45 ET on 2026-10-21 (arithmetic from UTC minus 4 h; ASSUMPTION: US daylight time was in force on both dates).

### 2.2 Items

Planned: 23 items (20 saved in invocation 1, 2 quote items in invocation 2, 1 heavy-day trades item).

Fetched and saved (20 in invocation 1; requests and seconds from `R sample_items.*`):

| Group | Items | Requests | Seconds |
|---|---|---|---|
| Condition maps (D-Q29) | `conditions_trade_A/B/C`, `conditions_quote_A/B/C` | 6 | 0.422 to 1.156 each |
| Bar history | `barhist_2015-12-31`, `barhist_2016-01-04` | 2 | 0.531, 0.593 |
| Auctions (D-Q29) | `auctions_2025-04-07`, `auctions_2026-04-16` | 2 | 0.453, 0.469 |
| 1-min bars | SPY and QQQ on 2025-04-07 and 2026-04-16; NEXA, ORCU on 2026-04-16 | 6 | 0.657 to 3.703 each |
| Trades | `trades_SPY_2026-04-16` (60), `trades_QQQ_2026-04-16` (68), `trades_NEXA_2026-04-16` (2), `trades_ORCU_2026-04-16` (2) | 132 | 295.015 / 356.234 / 5.828 / 11.157 |
| Total of the 20 | | 148 | 682.986 (arithmetic: sum of `R sample_items.*.seconds`) |

Quote items (invocation 2): `quotes_SPY_2026-04-16` 3 requests, 6.922 s, 26,854 rows; `quotes_NEXA_2026-04-16` 1 request, 1.297 s, 1,079 rows (`R sample_items`).

Aborted, not saved: `trades_SPY_2025-04-07` was in progress when the time cap hit: 46 requests (`RS history[0].aborted_item`). Arithmetic: 194 - 148 = 46 requests; 901.391 - 682.986 = 218.405 s; 218.405 / 46 = 4.75 s per page. The 46 pages are not in any cached file.

NOT fetched: `trades_SPY_2025-04-07`, "not fetched - skipped by D-Q34" (`R not_fetched`). The heavy-day cost was extrapolated, not measured (Q10).

Bytes received by the saved items of invocation 1: 131,715,791 (arithmetic: sum of `R sample_items.*.bytes_received` for the 20 items); the other 48,929,947 bytes of the 180,645,738 belong to the 46 aborted pages and are not on disk (arithmetic: 180,645,738 - 131,715,791).

## 3. Answers to questions 1 to 10

### Q1. Does the copied client work here, with the quotes endpoint added?

- Answer: yes, per the test record. Verifier P1.7 reproduced 173 tests OK (`L#68`); the P1.2 suite (82 tests incl. 18 new allowlist tests, `L#26`) grew to 173 with P1.9, P1.5 and P1.6b (`L#64`). `R q1` points to the command: `.venv\Scripts\python.exe -B -m unittest discover -s tests -v`.
- I did not re-run the tests in this card (no run needed, not allowed to risk writes). The figure 173 is the ledger's and the verifier's, not mine.
- Meaning: the same client code that made the 198 real requests is the tested code; every real request was GET-only and HTTP 200.

### Q2. Is the copied orb-sip data byte-identical to the source?

- Answer: yes for the 1,395 byte-copied files. `data\orbsip\MANIFEST.json`: `byte_copied_files` = 1,395, `count_mismatch` = false, `totals.byte_copied_bytes` = 188,526,247; arithmetic over the manifest: 1,395 of 1,395 entries have `sha256_source` equal to `sha256_dest`. The two filtered files (SPY/QQQ rows of the daily files) hold 1,434 rows each (717 per symbol, 2023-12-01 to 2026-10-12) (`L#17`).
- Limit: the hashes compared are the ones the copy script recorded at copy time. I did not re-hash the files now. Re-hashing samples was done by the Foreman (6 files, `L#18`) and the verifier (30-file sample plus the filtered files, `L#68`).
- Meaning: Phase 2 and later can rely on `data\orbsip\` as an exact copy of the orb-sip cache as of 2026-10-19.

### Q3. What do the Alpaca docs say?

- Answer: `API` (raw pages, accessed 2026-10-19). Key facts: `limit` max 10,000 and counts total rows, not per symbol; results sorted symbol first, then time; `feed` default `sip`; `u` field (canceled / incorrect / corrected); a 38-row condition table for the bar-update rules; quote sizes in round lots before 2025-11-03, shares after; Basic plan: "Historical data timeframe: Since 2016", 200 historical API calls per minute (`API` section 6.1); the `end` must be at least 15 minutes old for SIP without a subscription.
- NOT IN DOCS per `API` (and what the spike then showed): (a) whether historical trades include `u` rows: they do (Q5); (b) whether historical quotes are included in Basic: they are (Q6); (c) whether tick data go back to 2016: still NOT TESTED (Section 5); (d) whether REST quotes are the consolidated NBBO or every exchange's top of book (`API` line 121): still NOT IN DOCS and not resolved by the spike; (e) timestamp source (participant or SIP) for trades and quotes: still NOT IN DOCS.
- Meaning: the docs leave quote semantics and tick-history depth open; those are the facts the D-Q3 calibration work will rest on.

### Q4. One full SPY day of trades (2026-04-16)

Source: `R q4`, `M:trades_SPY_2026-04-16`.

| Measure | Value |
|---|---|
| Window | 09:30:00 to 16:00:59.999999 ET (`M` params; assumption A1) |
| Requests = pages | 60 (the plan estimated 63) |
| Seconds | 295.015 (arithmetic: 295.015 / 60 = 4.92 s per page) |
| Rows | 597,175 (arithmetic: 597,175 / 60 = 9,953 rows per page) |
| JSON payload received | 62.853 MB (arithmetic: 62,853,259 / 597,175 = 105 bytes per row) |
| Raw MB on disk (parquet, snappy, 9 columns symbol, t_ns, p, s, x, i, c, z, u) | 8.93179 MB (arithmetic: 8,931,790 / 597,175 = 14.96 bytes per row) |
| Rolled-up 1-minute order-flow bars | 391 rows, 0.018149 MB, 0.20 % of raw (`R q4.rollup_over_raw` = 0.00203) |
| Throughput | arithmetic: 62.853 MB / 295.015 s = 0.213 MB/s |

- QQQ on the same day: 68 pages, 356.234 s (5.24 s per page), 679,938 rows, 9.73 MB raw (`R sample_items.trades_QQQ_2026-04-16`).
- Rows fetched / daily-bar trade count for SPY: 0.9628 (`R q10.trades_SPY_QQQ_2024-01-02_to_2026-10-12.SPY.r_rows_per_daily_n`), i.e. 597,175 rows against the plan's 620,248 daily trades (`PLAN`); the daily count includes extended hours.
- Roll-up columns: `minute, volume, trades, buy_vol, sell_vol, unclassified_vol`. Under the spike's tick-rule population (A4) the roll-up has buy 17,914,165, sell 16,230,992, unclassified 10,278,250 shares out of 44,423,407 (`R q4`); arithmetic: unclassified = 23.1 % of roll-up volume, buy 40.3 %, sell 36.5 %.
- Meaning: one normal SPY day costs about 5 minutes and 63 MB of transfer; the stored form is small (9 MB raw, 18 KB rolled up). The cost is time, not disk.

### Q5. Do the trades reproduce Alpaca's own 1-minute bars?

Source: `R q5`. Windows: SPY and QQQ 09:30 to 16:00:59 (391 minutes compared), NEXA and ORCU 09:30 to 11:30 (120 minutes). Three variants of the trade filter:

- (i) all trades; (ii) the FAQ volume rule (drop codes M, Q, 9, which do not update minute-bar volume; `API` 4.3); (iii) the FAQ volume rule and also drop rows with a `u` field.

| Symbol-day | Variant | Trade volume | Bar volume | Ratio | Exact minutes |
|---|---|---|---|---|---|
| SPY 2026-04-16 | i | 45,691,117 | 44,423,407 | 1.0285 | 388 / 391 |
| | ii | 44,423,409 | 44,423,407 | 1.00000005 | 390 / 391 |
| | iii | 44,423,407 | 44,423,407 | 1.0 | 391 / 391 (counts 597,169 = 597,169) |
| QQQ 2026-04-16 | i | 40,157,207 | 38,879,277 | 1.0329 | 383 / 391 |
| | ii | 39,424,387 | 38,879,277 | 1.0140 | 385 / 391 |
| | iii | 38,877,677 | 38,879,277 | 0.99996 | 390 / 391 |
| NEXA 2026-04-16 | i / ii / iii | 2,267,953 / 2,108,708 / 2,108,708 | 2,108,708 | 1.0755 / 1.0 / 1.0 | 119 / 120, 120 / 120, 120 / 120 |
| ORCU 2026-04-16 | i / ii / iii | 2,121,459 / 2,107,594 / 2,107,594 | 2,107,594 | 1.0066 / 1.0 / 1.0 | 119 / 120, 120 / 120, 120 / 120 |
| All four | iii | 87,517,386 | 87,518,986 | 0.999982 | 1,021 / 1,022 (arithmetic: 120+120+390+391 of 120+120+391+391) |

- The only inexact minute under variant (iii) is QQQ 10:04: trades 102,396 vs bars 103,996 shares (difference -1,600 shares) and trade count 2,972 vs 2,973 (`R q5.trades_QQQ_2026-04-16.variants.iii_faq_volume_rule_without_u.worst_minute`). The cause was not checked. For information only: `R trade_composition.trades_QQQ_2026-04-16.by_condition_tuple` contains exactly one trade of 1,600 shares with the code tuple `7,@,V,Z`; the equal size and count is consistent with that trade, but I did not verify that it sits in the 10:04 minute.
- `u` counts (`R q5.*.u_counts`): SPY 2 canceled (2 shares); QQQ 6 canceled, 1 corrected, 1 incorrect (8 rows, 546,710 shares, `R trade_composition.trades_QQQ_2026-04-16.by_rule_class.u-flagged`); NEXA 0; ORCU 0. Historical trades therefore DO include `u` rows. Variant (iii) drops all of them, including the single `corrected` row; with one such row in the sample the data cannot say whether keeping `corrected` rows (as the `API` section "Open points for the project" proposes) would also match.
- Codes not in the FAQ table: none seen in any cached trades (`R conditions.trade_codes_seen_in_cached_trades_not_in_faq_table` is empty). The live condition maps contain 3 codes the FAQ table lacks (1, 8, S), none seen in the sample (`R conditions.live_trade_map_codes_not_in_faq_table`).
- Meaning: the D-Q3 condition filter plus dropping `u` rows recovers Alpaca's own minute volume and trade count on all four symbol-days; dropping `u` is not optional (QQQ variant ii is 1.4 % too high).

### Q6. Can the Basic plan read historical SIP quotes? How many?

Source: `R q6`. Status AVAILABLE (HTTP 200 with feed=sip, dates 2026-04-16).

| Window | Quotes | Pages / s | Per-minute quotes (10 whole minutes, zero minutes included) | Full-session extrapolation (`extrapolated_full_session`) |
|---|---|---|---|---|
| SPY 15:25 to 15:35 | 26,854 | 3 / 6.922 | mean 2,685.4; median 2,650.5; p90 3,599.9; max 3,644; zero minutes 0 | 1,047,306 quotes; 105 requests per symbol-day |
| NEXA (rank 1) 09:40 to 09:50 | 1,079 | 1 / 1.297 | mean 107.9; median 99.5; p90 166.8; max 174; zero minutes 0 | 42,081 quotes; 5 requests per symbol-day |

- Seconds per quotes page, measured over 4 pages in 2 items: 2.05475 (`R q10.measured_seconds_per_page_by_endpoint.quotes`). The SPY item alone: 6.922 / 3 = 2.31 s per page.
- Quote condition: only `R` in all 27,933 quotes (`R conditions.quote_codes_seen_with_live_names`); the live map names it "Regular Market Maker Open" (tapes A, B) and "Regular Two Sided Open" (tape C).
- Raw size: SPY 278,716 bytes for 26,854 rows (arithmetic: 10.4 bytes per row); extrapolated full SPY day: arithmetic 1,047,306 x 10.38 = 10.87 MB.
- Quotes vs trades (arithmetic, same windows, trades = the "extended" population incl. volume-only, `R q7`): SPY 26,854 / 11,224 = 2.39 quotes per trade; NEXA 1,079 / 1,572 = 0.69 quotes per trade. Full SPY day, extrapolated quotes vs actual trades: 1,047,306 / 597,175 = 1.75.
- Caveats: the extrapolation is 10 minutes times 39 and the caveat in the file says "quote rates are not stationary over the session". It is one day, one window per stock, and the SPY window is the close-approach period. Quote sizes in the windows are in shares because they are after 2025-11-03 (`R q6...quote_size_units_note`); quotes before that date are in round lots and were not sampled. Whether these quotes are the consolidated NBBO is NOT IN DOCS (Q3).
- Meaning: quotes are available at the plan we have, and per page they are cheaper than trades; the rate limit does not forbid a quote-based classification of the research sample. Nothing here shows the quotes are complete NBBO updates.

### Q7. Tick rule vs quote rule: agreement

Source: `R q7`. Windows: SPY 2026-04-16 15:25 to 15:35; NEXA 2026-04-16 09:40 to 09:50. Quote used = the latest quote strictly before the trade (A6). Two readings of the quote rule (A13, the two texts behind D-Q32): "spec" (price >= ask buy, <= bid sell, strictly inside the spread falls back to the tick rule) and "lee_ready" (price > midpoint buy, < midpoint sell, equal to midpoint falls back to the tick rule). Locked, crossed or zero quotes and "no earlier quote" fall back to the tick rule in both. Two populations (A4): "A4" = price-updating trades only (no `u`, no auction prints, strictest rule); "incl. volume-only" = also the volume-only trades (own tick-rule run).

"Agreement" = volume where the quote decided AND its class equals the tick-rule class, divided by the volume where the quote decided. "Coverage" = volume the quote decided, divided by the population's volume. Agreement is relative to the tick rule, not relative to the truth: nobody here knows the true aggressor.

| Symbol | Population | Population volume / window volume | Quote reading | Agreement | Coverage of population volume | Falls back to tick, main reason |
|---|---|---|---|---|---|---|
| SPY | A4 | 584,972 / 776,061 (75.4 %), 5,854 trades | spec | 0.8857 | 0.6737 | inside spread 31.3 % of population volume |
| SPY | A4 | same | lee_ready | 0.8506 | 0.7723 | at midpoint 21.4 % |
| SPY | incl. volume-only | 776,061 / 776,061 (100 %), 11,224 trades | spec | 0.9109 | 0.7313 | inside spread 25.8 % |
| SPY | incl. volume-only | same | lee_ready | 0.8784 | 0.8114 | at midpoint 17.8 % |
| NEXA | A4 | 301,023 / 322,131 (93.4 %), 801 trades | spec | 0.7459 | 0.2973 | inside spread 70.2 % |
| NEXA | A4 | same | lee_ready | 0.7755 | 0.7872 | at midpoint 21.3 % |
| NEXA | incl. volume-only | 322,131 / 322,131 (100 %), 1,572 trades | spec | 0.7985 | 0.2958 | inside spread 70.4 % |
| NEXA | incl. volume-only | same | lee_ready | 0.8008 | 0.7861 | at midpoint 21.4 % |

- Locked quotes (bid = ask) carry 100 NEXA shares and 7,788 (A4) or 7,981 (incl. volume-only) SPY shares; crossed or zero quotes carry 0 shares in all four runs.
- Quote age at the trade (`quote_age_ms`, A4 population): SPY median 0.16 ms, p90 94.9 ms, p99 517.8 ms, max 1,599 ms; NEXA median 29.1 ms, p90 4,523 ms, p99 10,612 ms, max 16,943 ms. NEXA quotes before a trade can be 17 s old.
- Both windows are 10 minutes of one day; the percentages carry sampling error that was not estimated. The NEXA A4 population has 801 trades.
- Meaning: the reading chosen for D-Q32 changes how much volume a quote decides (SPY 67 % vs 77 %; NEXA 30 % vs 79 % in A4) and the measured agreement by 0.2 to 3.5 points, in different directions for SPY (spec higher) and NEXA A4 (lee_ready higher; about equal incl. volume-only). Adding volume-only trades raised agreement in all four pairs by 2.5 to 5.3 points (SPY spec +2.5, SPY lee_ready +2.8, NEXA spec +5.3, NEXA lee_ready +2.5; arithmetic from the table). D-Q32 and D-Q33 are OPEN.

### Q8. Do SPY and QQQ 1-minute SIP bars exist from 2016-01-04?

Source: `R q8`, `M:barhist_2015-12-31`, `M:barhist_2016-01-04`. Request: SPY,QQQ, 1Min, adjustment raw, 09:30 to 09:40 ET.

| Date | Earliest bar SPY and QQQ | Bars found per symbol | Rows in file |
|---|---|---|---|
| 2015-12-31 | none | 0 | 0 (response 34 bytes) |
| 2016-01-04 | 2016-01-04T09:30:00-05:00 | 11 | 22 |

- Answer: yes, bars exist from 2016-01-04 09:30 for both. None exist on 2015-12-31 in the probed window (09:30 to 09:40 only; the 15:59 bar of 2015-12-31 was NOT probed).
- S2 consequence (`L#40`, D-Q16, D-Q18): D-Q18 defines the previous close as the close of day t-1's 15:59 bar. For S2's first in-sample day 2016-01-04 that is the 2015-12-31 bar, which Alpaca 1-minute bars do not provide (probe returned nothing at 09:30 to 09:40; ASSUMPTION: the 15:59 bar is absent too, since "Since 2016" is the only documented depth in `API` and the day's morning bars are absent). The NYSE calendar also does not cover 2015-12-31: `ofl/calendar_nyse.py` raises outside 2016-01-01 to 2026-12-31 (`CAL16` section 4, `L#40` probe "2015-12-31 raises"). The orb-sip daily cache starts 2023-12-01 (`L#17`), so it does not help either. Whether 2015-12-31 was a normal full session is not in any project file (general knowledge says it was; ASSUMPTION).
- Tick data (trades, quotes) before 2026 were NOT probed, so "history from 2016" is confirmed only for 1-minute bars (Section 5).
- Meaning: for S2 the first usable day is 2016-01-05 unless an outside source supplies the 2015-12-31 close (open question (b), Section 7).

### Q9. The 16:00 closing print vs the 15:59 bar close (information only; D-Q18 is unchanged)

Source: `R q9`. Official close = the closing-auction print (condition `6`) from the listing exchange (A10: SPY on NYSE Arca `P`, QQQ on Nasdaq `Q`); all four are the primary prints, none is a fallback (`primary_is_fallback` false). `daily close` = `daily_close_file` (the orb-sip daily bar close).

| Day / symbol | 15:59 bar close | Official close (print) | Official minus 15:59 bar close | Daily close | 16:00 bar: close, volume, trades |
|---|---|---|---|---|---|
| 2025-04-07 SPY | 504.55 | 504.38 (`P`, size 2,261,568) | -0.17 USD = -3.37 bps | 504.38 | 505.10, 2,908,235, 1,925 |
| 2025-04-07 QQQ | 423.95 | 423.69 (`Q`, size 835,531) | -0.26 USD = -6.13 bps | 423.69 | 424.54, 1,099,407, 915 |
| 2026-04-16 SPY | 701.55 | 701.66 (`P`, size 1,115,847) | +0.11 USD = +1.57 bps | 701.66 | 701.59, 1,691,899, 847 |
| 2026-04-16 QQQ | 640.41 | 640.47 (`Q`, size 538,993) | +0.06 USD = +0.94 bps | 640.47 | 640.03, 1,096,066, 782 |

- Where the print appears: a 16:00 one-minute bar exists with large volume (1.1 to 2.9 million shares). In the cached trades for the two 2026-04-16 days the closing prints are ordinary trade rows time-stamped 16:00:00.07 to 16:00:00.32 ET with codes containing `6` and `M` (`R q9.SPY_2026-04-16.trades_with_closing_conditions_after_1559`: 3 rows; `QQQ_2026-04-16`: 4 rows). The same price also appears as a code-`M` row. The auctions endpoint returns the prints separately (opening prints: 3 or 4 per day; `opening_items_count`).
- On all four days the official close equals the daily-bar close exactly (difference 0.0 in the file). On none of the four does the 16:00 bar close equal the official close (arithmetic: 505.10 - 504.38 = +0.72; 424.54 - 423.69 = +0.85; 701.59 - 701.66 = -0.07; 640.03 - 640.47 = -0.44). I did not check why; the 16:00 bar may hold trades after the auction (NOT IN DOCS, `API` 7.3).
- Sample: 4 symbol-days, one of them (2025-04-07) the maximum-trade-count day of the SPY sample. The absolute gap ranges 0.94 to 6.13 bps with mixed sign. Trades for 2025-04-07 were not fetched, so the trade-row view exists only for 2026-04-16.
- Meaning: information for later; D-Q18 (15:59 bar close on both ends, the official print not used) is unchanged. D-Q18's ASSUMPTION that the 15:59 close is an executable price near the close was NOT tested: executability cannot be seen from prints.

### Q10. Revised download estimates (Phase 3 and 4)

Source: `R q10`. Rate limit 180 requests per minute in the client, 200 per minute documented for Basic (`API` 6.1). Page limit 10,000.

Correct formulas (`R q10.formulas.hours`):

- Hours, sequential at the measured rate = requests x measured seconds per page of that endpoint / 3600, where seconds per page = sum of item seconds / sum of item pages over the cached ok items of that endpoint. Measured: trades 5.0624 s (4 items, 132 pages), bars 1.2871 s (8 items, 8 pages), quotes 2.0548 s (2 items, 4 pages) (`R q10.measured_seconds_per_page_by_endpoint`).
- Hours at the 180/min floor = requests / 180 / 60, which is only the rate-limit lower bound.
- Note: `R q10.formulas.trades_SPY_QQQ` still contains the older text "hours = requests / 180 / 60" (verifier note 2, Section 6). The numbers in `R q10` use the measured seconds per page; the formula text for hours is the one above.
- Raw MB = rows (or symbol-days) x measured parquet bytes; rolled-up MB = days x the measured 1-minute roll-up file size.

Sequential download estimates, ordered as asked:

| Item | Requests | Hours at measured rate | Hours at 180/min floor | Disk, raw MB | Disk, rolled-up MB |
|---|---|---|---|---|---|
| SPY trades, 697 days, 2024-01-02 to 2026-10-12 | 47,030 | 66.13 | 4.35 | 6,980 | 12.65 |
| QQQ trades, same range | 39,829 | 56.01 | 3.69 | 5,651 | 12.70 |
| SPY + QQQ trades total | 86,859 | 122.14 (5.1 days continuous; arithmetic 122.14 / 24) | 8.04 | 12,631 | 25.35 |
| Stocks in Play trades 09:30 to 11:30, 13,940 symbol-days, 2 pages per symbol-day (`R q10.trades_stocks_in_play_0930_1130`) | 27,880 | 39.21 | 2.58 | 3,099 | 113.30 |
| Same, if each symbol-day needed 3 pages (my arithmetic, see below) | 41,820 | 58.81 | 3.87 | n/a | n/a |
| SPY + QQQ 1-min bars 2016-01-04 to 2026-10-12, one request per day, both symbols (A) | 2,709 | 0.97 | 0.25 | 130.5 | the same (bars are already rolled up) |
| Same, one continuous range query (B, lower bound) | 212 | 0.076 | 0.020 | 130.5 | the same |
| SPY full-session quotes, 697 days (my arithmetic, extrapolated from one 10-minute window) | 73,185 | 41.77 | 6.78 | about 7,576 | not defined |

Arithmetic and caveats behind the rows:

- SPY + QQQ trades: the measured speed is 15.2 times slower than the floor (arithmetic: 122.14 / 8.0425). Disk: 6,980 + 5,651 = 12,631 MB; the parquet size is 14.96 bytes per row for SPY and 14.32 for QQQ (`R q10...raw_parquet_bytes_per_row`). Estimated rows 466.7 M (SPY) and 394.7 M (QQQ) come from the daily-bar trade counts times the ratio 0.9628 / 0.9477 measured on ONE day each (2026-04-16).
- Stocks in Play: the 2 pages per symbol-day come from only two stocks (NEXA 13,409 rows and ORCU 12,955 rows, both 2 pages; `R q10...pages_per_symbol_day`), so "low", "mid" and "high" in the file are identical. `INV` gives a median of 20,828 trades per symbol-day for 09:30 to 11:30, which is higher than both sampled stocks; at that median a symbol-day needs 3 pages (arithmetic: 20,828 / 10,000 = 2.08, rounded up to 3), so the 3-page row (13,940 x 3 = 41,820 requests; x 5.0624 s / 3600 = 58.8 h; / 180 / 60 = 3.87 h) is a plausible upper alternative. It is my arithmetic from the inventory median, not a measurement. The per-page time of the two stock items was 2.91 s (NEXA) and 5.58 s (ORCU) (arithmetic from `R sample_items`), so it is not stable either. Full-session Stocks in Play trades were NOT fetched or extrapolated (the spike fetched only 09:30 to 11:30 for stocks).
- Bars: the 1.2871 s per page rests on 8 single pages ranging 0.657 to 3.703 s. Days: 2,709 from the calendar, of which 21 early closes scaled by 210/391 (A9). Bars total 2,110,836; 61.84 bytes per bar. Extended-hours bars are not in B and not measured.
- Full-session quotes: SPY only. 105 requests per day (`R q6...requests_per_symbol_day`) x 697 days = 73,185; x 2.05475 s / 3600 = 41.77 h; / 180 / 60 = 6.78 h; raw 10.87 MB per day x 697 = 7,576 MB. QQQ quotes were not sampled, so no QQQ figure. The 10-minute window is the close approach for SPY and is not representative of the whole session (the file's own caveat); the unit change on 2025-11-03 means pre-November-2025 quote sizes are round lots, which was not sampled. The 2.05 s per quotes page rests on 4 pages, measured at 03:45 ET (Section 2.1), while the trades pages were measured during market hours; the two per-page times are confounded by time of day (NOT TESTED).
- Heavy SPY day 2025-04-07 (skipped): daily n 2,517,692, estimated 243 pages and 1,230 s (20.5 min) at the measured trades rate (`R q10.skipped_heavy_day_trades_SPY_2025-04-07`); 46 pages actually requested took about 218.4 s (4.75 s per page), not saved.
- Combined sequential time for SPY + QQQ trades 2024 to 2026 plus Stocks in Play 09:30 to 11:30 (2-page basis): 122.14 + 39.21 = 161.35 h (arithmetic), about 6.7 days continuous; rate-limit floor 8.04 + 2.58 = 10.62 h.

Contrast with the pre-spike `INV` estimates:

| Item | `INV` (pre-spike) | Spike (sequential, measured) |
|---|---|---|
| SPY trades 2024 to 2026 | about 43k requests, about 4 h | 47,030 requests, 66.1 h |
| QQQ trades | about 36k requests, about 3.3 h | 39,829 requests, 56.0 h |
| Stocks in Play 09:30 to 11:30 | about 66k requests, about 6 h | 27,880 requests (2-page basis), 39.2 h; 41,820 requests, 58.8 h (3-page basis) |
| Stocks in Play full session | about 131k requests, about 12 h | not measured |
| SPY + QQQ 1-min bars 2016 to today | about 250 requests, minutes | 212 to 2,709 requests, 0.08 to 0.97 h |
| Raw SPY 2024 to 2026 on disk | about 40 GB (100 bytes per trade) | about 7.0 GB (14.96 bytes per row) |
| D-Q17 CVD diagnostic (SPY+QQQ full-day ticks) | "about 7.3 h" (`DEC` D-Q17) | 122.1 h (arithmetic: 16.7 times larger) |

- The time gap is not from the request counts (they are within about 10 % for SPY) but from the time per page: `INV` and `PLAN` assumed 180 pages per minute; the measured pace is 11.9 pages per minute (arithmetic: 60 / 5.0624), 12.2 on the SPY day. Request counts for the stocks differ from `INV` for reasons I cannot reproduce: `INV`'s own median (20,828) over 13,940 symbol-days gives at least 13,940 x 20,828 / 10,000 = 29,034 pages (arithmetic), not 66k. `INV` shows no formula for 66k.
- Also from `INV`: D-Q8 quotes "about 6 h" for the 09:30 to 11:30 download and D-Q17 quotes "about 7.3 h" for the CVD diagnostic. Both were approved on those numbers (`DEC`). The measured sequential figures are about 6 to 17 times larger (arithmetic: 39.2 / 6, 58.8 / 6, 122.1 / 7.3) (Section 7, question (a)).
- Meaning: at the pace measured, the tick downloads are multi-day jobs, not hours. Whether the pace is limited by the server, the network or the single connection was NOT tested (Section 6).

## 4. Trade composition (volume shares by rule class)

Source: `R trade_composition.*.by_rule_class` (first match wins in this order: u-flagged, no-update, unknown-code, auction (codes O, 5, 6), volume-only (volume rule green and price rule red in the FAQ table), price+volume). "No-update" = codes that update neither price nor volume of a minute bar (M, Q, 9). Volume = shares.

| Item | Total volume | Total trades | price+volume | volume-only | no-update | auction | u-flagged | unknown code |
|---|---|---|---|---|---|---|---|---|
| SPY 2026-04-16 | 45,691,117 | 597,175 | 74.73 % | 19.72 % | 2.77 % | 2.77 % | 0.0000044 % (2 rows, 2 shares) | 0 |
| QQQ 2026-04-16 | 40,157,207 | 679,938 | 71.69 % | 23.30 % | 1.82 % | 1.82 % | 1.36 % (8 rows, 546,710 shares) | 0 |
| NEXA 2026-04-16 (09:30 to 11:30) | 2,267,953 | 13,409 | 77.31 % | 8.66 % | 7.02 % | 7.02 % | 0 | 0 |
| ORCU 2026-04-16 (09:30 to 11:30) | 2,121,459 | 12,955 | 91.25 % | 7.45 % | 0.65 % | 0.64 % | 0 | 0 |

- Share of TRADE COUNT in the volume-only class: SPY 49.4 %, QQQ 65.1 %, NEXA 54.1 %, ORCU 34.1 % (`R ...trades_share`). In volume terms they are minor, in count terms they are about half of all trades.
- The auction and no-update classes are almost the same size by volume; the auction class is O, 5 or 6 prints, the no-update class holds M or Q rows of the same prints (`R ...by_condition_tuple`, e.g. SPY `" ,6"` 1,115,847 shares and `" ,M"` 1,116,127 shares).
- Largest condition tuples contributing to volume-only (`by_condition_tuple`): SPY `" ,7"` 6.42 %, `" ,7,V"` 5.94 %, `" ,I"` (odd lot) 3.91 %, `" ,F,I"` 1.90 %; QQQ `"7,@"` 8.38 %, `"7,@,V"` 7.02 %, `"@,I"` 5.63 %. The spike did not separately classify "7" (qualified contingent) trades, which are mostly a handful of very large prints (SPY `" ,7"`: 16 trades, 2,934,700 shares).
- What this means for D-Q33: under the spike's choice (A4; volume-only trades get delta 0 and do not move the tick-rule reference price), 19.7 % of SPY and 23.3 % of QQQ volume per day are not signed, and the SPY roll-up had 23.1 % of volume as unclassified (Q4). D-Q3 names only auction prints as delta 0. The alternative (tick-rule them like other trades) has a different population; the spike measured Q7 under both. In count terms the volume-only trades are about half of all rows, in volume terms about a fifth to a quarter for SPY and QQQ and 7 to 9 % for the two stocks. The `7` rows are few but large, and the `I` rows are many but small (SPY `" ,I"`: 218,609 trades, 1,785,203 shares). D-Q33 is OPEN.

## 5. Pre-spike assumptions checked

| # | Assumption (source) | Status | Evidence |
|---|---|---|---|
| 1 | "Quotes are many times more numerous than trades; not measured" (`INV`) | CONTRADICTED | SPY window 26,854 quotes vs 11,224 trades (2.39); NEXA 1,079 vs 1,572 (0.69); `R q6`, `R q7`. Two windows only |
| 2 | "The quote rule over full days is likely too expensive on the Basic plan" (`docs\orderflow_engine_spec.md` line 29) | CONTRADICTED for SPY as extrapolated | About 105 pages and 216 s per SPY day at 2.05 s per page (arithmetic: 105 x 2.05475) vs 60 pages and 295 s for the day's trades (`R q6`, `R q4`). Extrapolated from 10 minutes; not run for a full session |
| 3 | "Alpaca history for SPY/QQQ 1-min goes back to 2016" (`INV`) | CONFIRMED for 1-min bars from 2016-01-04 09:30; NOT TESTED for ticks | `R q8`. No trades or quotes before 2026 were requested |
| 4 | "About 180 requests per minute" (`PLAN`, `INV`; client `RATE_PER_MIN`) | CONTRADICTED as the achievable pace | Trades pages 5.06 s each, 11.9 per minute sequentially (`R q10`); no 429 occurred, so the limit was not the constraint. The documented limit is 200 per minute (`API` 6.1) |
| 5 | "About 100 bytes per trade on disk (875k trades = 85 MB)" (`INV`) | CONTRADICTED | 14.96 bytes per row for SPY, 14.32 for QQQ in snappy parquet with all 9 columns (`R q10`); the JSON payload is 105 bytes per row (`R q4`); `INV`'s figure is 97 bytes (arithmetic: 85 MB / 875,487) |
| 6 | "Daily n includes extended hours, so regular-session figures are upper bounds" (`INV`) | CONFIRMED, one day | Rows in 09:30 to 16:00:59 divided by daily n = 0.9628 (SPY), 0.9477 (QQQ) (`R q10`). Ratio from 2026-04-16 only |
| 7 | "Stocks in Play median 20,828 trades per symbol-day for 09:30 to 11:30" (`INV`) | PARTIAL | The two sampled stocks had 13,409 and 12,955 rows; neither is at the median. Median not re-measured |
| 8 | Basic plan may read SIP trades older than 15 minutes (`API` 6.2) | CONFIRMED | HTTP 200 on every trades request (`RS history`) |
| 9 | Basic plan may read SIP quotes (`API` open point 3: "no page explicitly says ... Basic"; one page conflicts) | CONFIRMED | `R q6` status AVAILABLE, HTTP 200 (`RS history[1]`) |
| 10 | Historical `/trades` returns trades unfiltered (`API` line 215, marked ASSUMPTION) | CONFIRMED on 4 symbol-days | Odd-lot `I` rows are present (e.g. SPY 291,648 rows with code `I`, `R q5.trades_SPY_2026-04-16.condition_code_counts`) |
| 11 | Historical `/trades` may or may not return `u` rows (`API`: NOT IN DOCS) | CONFIRMED (they are returned) | SPY 2, QQQ 8 (`R q5.*.u_counts`) |
| 12 | The D-Q3 condition filter reproduces Alpaca bars (PLAN Q5) | CONFIRMED with `u` rows removed | Q5 table |
| 13 | D-Q18: "15:59 close approximates an executable price near the close" (`DEC` D-Q18, ASSUMPTION) | NOT TESTED | Q9 shows only the gap to the official print (0.9 to 6.1 bps on 4 symbol-days). Executability is not observable from the files |
| 14 | Quotes are the consolidated NBBO (`API` line 121: NOT IN DOCS) | NOT TESTED / unresolved | The spike has exchange fields `bx`/`ax` in the quote file but did not analyse them |
| 15 | Quote sizes were round lots before 2025-11-03, shares after (`API`) | NOT TESTED in data | Both windows are after the date (`R q7.note`) |
| 16 | The SPY heavy day costs about 250 pages (PLAN budget) | NOT TESTED | 46 pages fetched then aborted; 243 estimated (`R q10.skipped_heavy_day...`) |
| 17 | Calendar and fee tables cover 2016 to 2026 (`CAL16`) | NOT TESTED by the spike | Open items in `CAL16` "NOT CONFIRMED": unscheduled closures beyond 2018-12-05 and 2025-01-09; no after-the-fact check of early-close lengths; Juneteenth 2021 inferred; FINRA TAF 2016 to 2019 inferred from 2012 and 2020 notices; SEC charge date (trade vs settlement) unconfirmed. The spike used the calendar only for day counts (A9) |
| 18 | PLAN: raw spike ticks "about 0.5 GB at most" | CONFIRMED (much smaller) | `data\spike\` holds 50 files, 19,693,996 bytes (Appendix) |
| 19 | The spike's own page-count guesses (A7) | CONTRADICTED where they were guesses | Estimated vs actual pages: SPY trades 63 vs 60; QQQ 72 vs 68; NEXA and ORCU trades 5 vs 2; SPY quotes 30 vs 3; NEXA quotes 8 vs 1 (`R sample_items.*.est_pages`) |

## 6. Known limitations

Verifier P1.7 verdict: PASS_WITH_NOTES; its independently recomputed numbers all matched `results.json` exactly (`L#68`). Its four notes:

1. The run summary and log print cumulative totals over all budgets next to the extension caps (for example "198 cumulative (cap 300)"), although only 4 requests and 8.3 s of the D-Q34 budget were spent. `R run.extensions.D-Q34` is correct: spent 4 requests / 8.343 s, remaining 296 / 1,191.657 s.
2. `R q10.formulas.trades_SPY_QQQ` still says "hours = requests / 180 / 60", although the numbers use the measured seconds per page. The right formula is the one in Q10: hours = requests x measured seconds per page of the endpoint / 3600; `R q10.formulas.hours` is right.
3. The budget is tied to the output folder: a fresh `--out-dir`, or a deleted `run_state.json`, starts a new budget. Acceptable for research; stated here because the 800 / 900 s caps are bookkeeping, not an enforced account limit.
4. The measured trades pace of 5.062 s per page excludes the 46 aborted heavy-day pages (about 4.75 s per page, derived from the `R run` accounting in Section 2.2). Including them gives (668.234 + 218.405) / (132 + 46) = 4.98 s per page (arithmetic), about 1.6 % lower, so Q10's 122.1 h would be about 120.2 h (arithmetic: 122.14 x 0.984). The verifier put the effect at about 1.5 %.

Spike assumptions that matter (`R assumptions`, full text there):

- A1: the requested end of full-session windows is 16:00:59.999999, because the API end is inclusive.
- A3: a trade condition not in the FAQ table would be treated as "updates everything" (none occurred).
- A4: the tick-rule population is "strictest rule" (no `u`, every condition updates price AND volume, not an auction print); everything else is unclassified (delta 0) and does not move the reference price. This is beyond D-Q3 (which names only auction prints); the spike measured the alternative (Section 4, Q7).
- A5: roll-up volume = trades that update volume per the FAQ table and carry no `u`.
- A6 and A13: quote = the latest quote strictly before the trade; no search further back; crossed, locked and missing quotes fall back to the tick rule.
- A7: the page-count estimates for stocks and quotes were guesses and were wrong by 2 to 10 times (Section 5, row 19).
- A9: trading days from the project calendar; early-close days count as sessions; bars on early-close days are scaled by 210/391.
- A10: the primary closing print is the one from the listing exchange (SPY on NYSE Arca, QQQ on Nasdaq).
- A11 and A12: caps are hard stops in a transport guard; the first HTTP 429 halts the run; caps are cumulative over invocations; the worst-case overrun of the 15-minute cap was bounded at 120 s (actual overrun 1.391 s).
- A14: per-minute quote counts use whole minutes of the window; a quote exactly at the window end is not counted.
- A15: the D-Q34 extension is valid only for its two quote items.

Sample size and what was not checked:

- Every item is 1 or 2 days: the four trades items and four bars items are all on 2026-04-16 (or 2025-04-07 for bars/auctions); one symbol-day per stock; one 10-minute quote window per symbol. Standard errors were not computed; none of the percentages in Q7 should be read as population values.
- All trade and quote timing was taken from one pass; time-of-day and day-to-day variation of latency is unmeasured (trades measured in US market hours, quotes at 03:45 ET).
- NOT checked: parallel connections (whether several concurrent requests would shorten the 122 h); a real Ctrl-C during a real run (interrupt handling was verified with fake transports only, `L#50`, `L#54`; known small accounting gaps `L#54`, accepted `L#55`); the heavy SPY day beyond 46 aborted pages; any trades or quotes before 2026; QQQ quotes; full-session quotes; stocks beyond the two ranks 1 and 20; whether tick data exist for 2016 to 2023.
- Tick data for 2016 to 2023 are not needed by the approved S2 diagnostic (2024 to 2026 only, D-Q17) but their absence of testing matters if the scope changes.
- I did not re-run the unit tests, nor `analyze`, nor re-hash any data; every figure above is read from files and the verifier's recomputation.
- Doc staleness: `DEC` still states "Status 2026-10-19: no row is OPEN" in its header, while D-Q32 and D-Q33 are marked OPEN in the table. The table rows are what this report follows.

## 7. Open questions for the owner (not answered here; each is OPEN)

### D-Q32 (existing). Quote-rule definition for the engine. OPEN, for the owner.

Question: should the quote rule be the "spec" reading (price >= ask buy, <= bid sell, strictly inside the spread uses the tick rule) or the textbook Lee-Ready reading (above the midpoint buy, below sell, at the midpoint uses the tick rule)?
Facts (Q7, `R q7`; agreement is relative to the tick rule, not to the truth):

- SPY, A4 population: spec decides 67.4 % of volume with agreement 0.886; lee_ready decides 77.2 % with agreement 0.851. Incl. volume-only: spec 73.1 % / 0.911; lee_ready 81.1 % / 0.878.
- NEXA, A4: spec decides 29.7 % with agreement 0.746; lee_ready decides 78.7 % with agreement 0.776. Incl. volume-only: spec 29.6 % / 0.799; lee_ready 78.6 % / 0.801.
- Under "spec", 70 % of NEXA volume lands strictly inside the spread and uses the tick rule anyway, so for that stock "spec" is mostly a tick rule.
- D-Q3 makes the tick rule primary; this decision only affects the calibration sample and any later quote-based work.

### D-Q33 (existing). Volume-only trades in Bar_Delta. OPEN, for the owner.

Question: should volume-only trades (odd lots `I`, `7`, `V`, `4`, `B`, `C`, `H`, `N`, `P`, `R`, `U`, `W`, `Z`; the FAQ codes that update volume but not price) be classified by the tick rule like other trades, or get delta 0 like auction prints?
Facts (Section 4, `R trade_composition`):

- Volume-only share of volume: SPY 19.7 %, QQQ 23.3 %, NEXA 8.7 %, ORCU 7.5 %. Share of trade count: 49.4 %, 65.1 %, 54.1 %, 34.1 %.
- D-Q3 names only auction prints as delta 0. The spike used delta 0 for volume-only trades in its roll-up (A4), giving 23.1 % of SPY roll-up volume unclassified.
- Agreement with the quote rule is higher when volume-only trades are included, 2.5 to 5.3 points (Q7).
- The `7` rows are few and large (SPY `" ,7"`: 16 trades, 2,934,700 shares); the `I` rows are many and small (SPY `" ,I"`: 218,609 trades, 1,785,203 shares).

### (a) NEW. Download time for ticks. OPEN, for the owner.

Question: how should the plan treat a measured 122.1 h sequential download for SPY + QQQ trades 2024-01-02 to 2026-10-12 (plus 39.2 h for Stocks in Play 09:30 to 11:30 on the 2-page basis, 58.8 h on the 3-page basis), against the approved figures of about 7.3 h (D-Q17) and about 6 h (D-Q8)? Options (not ranked):

1. Accept the multi-day downloads (122.1 h is 5.1 days continuous; 161.4 h for both sets, 6.7 days).
2. Reduce scope: fewer days or shorter windows for SPY/QQQ ticks, or drop the CVD-confirmed S2 diagnostic (D-Q17) so SPY/QQQ ticks are not downloaded; S2-base and S2-ATR need only 1-minute bars (0.08 to 0.97 h).
3. Download and keep only the rolled-up 1-minute form (25 MB for SPY + QQQ; 113 MB for Stocks in Play), which does not shorten the download.
4. Test parallel connections first (NOT TESTED; needs a new, small budget decision like D-Q34). The documented limit is 200 calls per minute against the 11.9 per minute measured.
Facts: `R q10`; time per page 5.06 s (trades), 4.75 s on the aborted heavy-day pages, 2.05 s (quotes, off-hours), 1.29 s (bars); the pace was the same order for SPY (4.92 s) and QQQ (5.24 s); rate-limit floor 8.04 h; no HTTP 429 occurred. Time-of-day influence on latency was not tested.

### (b) NEW. S2's first day. OPEN, for the owner.

Question: S2's in-sample start is 2016-01-04 (D-Q2), and its signal needs the previous close, the 15:59 bar of 2015-12-31 (D-Q18). What should happen on 2016-01-04? Options (not ranked): start S2 on 2016-01-05; obtain the 2015-12-31 close from another source (a decision on what source is needed); extend the calendar guard backward to 2015-12-31 and then handle the missing bar.
Facts: Alpaca 1-minute bars: none on 2015-12-31 09:30 to 09:40, 11 per symbol on 2016-01-04 (`R q8`); the 15:59 bar of 2015-12-31 itself was not probed; the project calendar and fee tables start 2016-01-01 and raise before that (`L#40`, `CAL16` section 4); the orb-sip daily cache starts 2023-12-01 (`L#17`). One day out of about 2,709 in the 2016 to 2026 span (`R q10.bars_SPY_QQQ_2016-01-04_to_2026-10-12.trading_days_from_calendar`).

### (c) NEW. Revisit D-Q3's "tick rule primary" choice? OPEN, for the owner.

Question: D-Q3 and the engine spec made the tick rule primary and the quote rule a calibration-only sample, on the stated grounds that quotes over full days looked too expensive (`docs\orderflow_engine_spec.md` line 29, `INV`). Quotes turned out cheap to read. Does that change the choice? Options (not ranked): keep D-Q3 as approved; add a quote-rule classification for part of the sample; use the quote rule as a second classification reported alongside the tick rule.
Facts: SPY quotes 2.05 s per page, about 105 pages (about 216 s) per SPY session as extrapolated from one 10-minute window, against 60 pages (295 s) for the day's trades (Q6, Q4); extrapolated 73,185 requests = 41.8 h for SPY alone over 697 days; NEXA quotes are sparse and stale (median 29 ms, p90 4.5 s, max 16.9 s before trades); quote-rule agreement with the tick rule 0.75 to 0.91 over the quote-decided volume (Q7); whether REST quotes are the consolidated NBBO is NOT IN DOCS; quotes before 2025-11-03 use round lots (not sampled). The agreement numbers say how often the two rules agree, not which is right.

### (d) NEW. Which unmeasured gaps to close before the big downloads. OPEN, for the owner.

Question: before any Phase 3 or 4 tick download, should the spike's unmeasured gaps be closed with a small new budget (a D-Q34-style decision), and which? Options (not ranked): none; parallel connections test; more Stocks in Play symbol-days (the 13,940-symbol-day estimate rests on 2 stocks); heavy-day cost beyond 46 pages; a small tick sample from 2016 to 2023; a QQQ quote window.
Facts: Section 6 list; the budget caps are spent (base 194 / 800 requests and 901.391 / 900 s; D-Q34 4 / 300 and 8.343 / 1,200 s); a new budget needs a decision (`L#60` precedent).

## 8. Phase 1 verdict

Phase 1 was about data feasibility. NO strategy was tested: no signal, trade, return or performance figure was computed, and none is claimed.

| Q | Question | Verdict | Basis and what is missing |
|---|---|---|---|
| 1 | Client works, quotes endpoint added | ANSWERED | 173 tests OK per verifier (`L#68`); not re-run by this card |
| 2 | Copied data byte-identical | ANSWERED | Manifest 1,395 of 1,395 hashes equal; spot re-hash by Foreman and verifier |
| 3 | What the docs say | ANSWERED | `API`; four NOT IN DOCS points stay open (tick history from 2016, NBBO status, timestamp source, quote-size history) |
| 4 | One full SPY day of trades | ANSWERED | Normal day only; heavy day not fetched |
| 5 | Trades vs Alpaca bars | ANSWERED | 4 symbol-days; 1,021 of 1,022 minutes exact with `u` removed; one `corrected` row cannot test the `corrected` handling |
| 6 | Quotes available, per-minute stats, cost | ANSWERED | Two 10-minute windows; full-session cost is an extrapolation |
| 7 | Tick vs quote rule agreement | PARTIAL | Measured for both readings and populations, but two 10-minute windows, one day; no confidence intervals; D-Q32 and D-Q33 OPEN |
| 8 | Bars from 2016-01-04 | ANSWERED | Yes for 1-minute bars; ticks not probed; 2015-12-31 absent (open question (b)) |
| 9 | Closing auction print vs 15:59 bar | ANSWERED | 4 symbol-days; information only; D-Q18 unchanged |
| 10 | Revised download estimates | PARTIAL | Rates are measured, but trades stocks rest on 2 stocks, quotes on one window, heavy day not measured, one single-connection pace, no QQQ quotes, no full-session Stocks in Play |

Count: 8 ANSWERED, 2 PARTIAL, 0 NOT ANSWERED.

## Appendix

### A. Files in `data\spike\` (50 files, 19,693,996 bytes in total; sizes in bytes)

Each `.meta.json` holds the request parameters, page and request counts, seconds, rows, bytes received and the cached file name for its item.

| File | Bytes |
|---|---|
| `auctions_2025-04-07.json` | 1,342 |
| `auctions_2025-04-07.meta.json` | 765 |
| `auctions_2026-04-16.json` | 1,338 |
| `auctions_2026-04-16.meta.json` | 765 |
| `barhist_2015-12-31.meta.json` | 832 |
| `barhist_2015-12-31.parquet` | 3,975 |
| `barhist_2016-01-04.meta.json` | 865 |
| `barhist_2016-01-04.parquet` | 6,465 |
| `bars_NEXA_2026-04-16.meta.json` | 867 |
| `bars_NEXA_2026-04-16.parquet` | 10,841 |
| `bars_ORCU_2026-04-16.meta.json` | 868 |
| `bars_ORCU_2026-04-16.parquet` | 10,736 |
| `bars_QQQ_2025-04-07.meta.json` | 877 |
| `bars_QQQ_2025-04-07.parquet` | 24,776 |
| `bars_QQQ_2026-04-16.meta.json` | 871 |
| `bars_QQQ_2026-04-16.parquet` | 24,203 |
| `bars_SPY_2025-04-07.meta.json` | 876 |
| `bars_SPY_2025-04-07.parquet` | 24,790 |
| `bars_SPY_2026-04-16.meta.json` | 878 |
| `bars_SPY_2026-04-16.parquet` | 22,954 |
| `conditions_quote_A.json` | 417 |
| `conditions_quote_A.meta.json` | 570 |
| `conditions_quote_B.json` | 417 |
| `conditions_quote_B.meta.json` | 570 |
| `conditions_quote_C.json` | 416 |
| `conditions_quote_C.meta.json` | 570 |
| `conditions_trade_A.json` | 873 |
| `conditions_trade_A.meta.json` | 570 |
| `conditions_trade_B.json` | 873 |
| `conditions_trade_B.meta.json` | 570 |
| `conditions_trade_C.json` | 933 |
| `conditions_trade_C.meta.json` | 570 |
| `quotes_NEXA_2026-04-16.meta.json` | 837 |
| `quotes_NEXA_2026-04-16.parquet` | 17,757 |
| `quotes_SPY_2026-04-16.meta.json` | 834 |
| `quotes_SPY_2026-04-16.parquet` | 278,716 |
| `results.json` | 79,163 |
| `rollup_1min_trades_NEXA_2026-04-16.parquet` | 8,168 |
| `rollup_1min_trades_ORCU_2026-04-16.parquet` | 8,087 |
| `rollup_1min_trades_QQQ_2026-04-16.parquet` | 18,226 |
| `rollup_1min_trades_SPY_2026-04-16.parquet` | 18,149 |
| `run_state.json` | 2,414 |
| `trades_NEXA_2026-04-16.meta.json` | 830 |
| `trades_NEXA_2026-04-16.parquet` | 250,090 |
| `trades_ORCU_2026-04-16.meta.json` | 833 |
| `trades_ORCU_2026-04-16.parquet` | 194,499 |
| `trades_QQQ_2026-04-16.meta.json` | 843 |
| `trades_QQQ_2026-04-16.parquet` | 9,734,678 |
| `trades_SPY_2026-04-16.meta.json` | 849 |
| `trades_SPY_2026-04-16.parquet` | 8,931,790 |

No `trades_SPY_2025-04-07` files exist (not fetched). The four trades parquet files add up to 19,111,057 bytes (arithmetic), 97 % of the folder.

### B. How to reproduce

- `results.json` is produced by `analyze` from the cached files in `data\spike\`, with no network access:
  `.venv\Scripts\python.exe -B spike\phase1_spike.py analyze --out-dir <folder>`. The verifier found `analyze` byte-identical to the stored `results.json` (`L#68`). Run it only against a COPY of `data\spike\`, never the real folder, for example `--out-dir C:\path\to\AppData\Local\Temp\claude\C--Users-user-Projects-orb-sip\80376cd8-62f2-4ddb-a8ee-d2fb5bfda505\scratchpad\p18\`. I did not run it in this card.
- `run` (network, needs `.env`) is NOT part of reproducing: the budgets are spent (Section 2.1) and the budget is tied to the output folder (verifier note 3).
- Tests: `.venv\Scripts\python.exe -B -m unittest discover -s tests -v` (173 OK per `L#68`; not re-run here).
- Copy manifest: `data\orbsip\MANIFEST.json` (script `tools\copy_orbsip_data.py`).

---

## Addendum (2026-10-25): card P1.10, gap budget D-Q35

Written by the Foreman from `R p1_10` and the blind verification of the run (`L#88` onward). Data feasibility only;
no strategy was tested.

### Run

- `spike\phase1_spike.py run --extension D-Q35`, 2026-10-25 04:32 ET (Sunday, market closed). 226 requests, 335.8 s,
  all HTTP 200, no 429, completed. D-Q35 caps 300 requests / 1,500 s. Base (194 / 901.4 s) and D-Q34 (4 / 8.3 s)
  budgets unchanged. 22 items, all trades; raw trades kept on disk (D-Q37).
- The run summary line "424 cumulative (cap 300)" mixes all budgets with the D-Q35 cap; the D-Q35 spend is 226
  (display issue only, verifier note).

### Part 1 — parallel connections (SPY trades, 4 time slices per day)

| Config | Day | Pages | Wall s | Pages/min | MB/s | Latency median / p90 / max s | Max in flight |
|---|---|---|---|---|---|---|---|
| c1 | 2026-04-13 | 63 | 138.1 | 27.4 | 0.48 | 1.88 / 2.85 / 3.59 | 1 |
| c2 | 2026-04-14 | 70 | 94.2 | 44.6 | 0.75 | 1.90 / 2.89 / 3.86 | 2 |
| c4 | 2026-04-15 | 70 | 55.1 | 76.2 | 1.30 | 1.99 / 3.01 / 4.36 | 4 |

- Throughput grows almost linearly with connections (c4 = 2.78× c1) while per-page latency barely changes, so the
  bottleneck is per-request latency, not bandwidth or the rate limit.
- c4's wall time equals its longest slice (55.1 s); summed item seconds / wall = 2.98, so 76 pages/min is not the
  rate of 4 fully busy connections. Equal-sized work units would do better (not tested).
- **Confound (not controlled):** this run was on a Sunday before dawn; the base run (2026-10-20 14:48 ET) was during
  market hours. Median SPY page latency was 1.9 s here vs ≈ 4.9 s/page then. A weekday market-hours download may be
  ≈ 2.2× slower than the numbers in this addendum.

### Part 2 — 10 more Stocks-in-Play symbol-days (09:30–11:30)

- Sample `random.Random(20261024)`, recomputed independently by the Foreman and the verifier: BOX 2025-12-03,
  NEOG 2024-07-30, SPRY 2026-05-15, SMTC 2024-03-28, TMDX 2025-01-02, RXO 2026-02-13, EWBC 2024-01-24,
  STNE 2024-08-15, ZWS 2025-09-19, CORO 2026-07-08.
- Pages per symbol-day over all 12 measured (2 base + 10 new): 2, 2, 2, 4, 2, 1, 4, 3, 2, 1, 2, 2 → median 2,
  mean 2.25, p90 3.9.
- Check against the cached orb-sip 1-min bars (FAQ volume rule minus `u`): 8 of 10 days exact on every minute.
  ZWS (73/119 minutes exact) and CORO (91/114), plus 1 TMDX minute: in all 1,162 minutes that both sides have,
  volume, count and OHLC match exactly; the differences are only 70 minutes that have NO bar, and every one of them
  contains only trades that do not update price (`I`, `4,I`, `F,I`, `4,B`, `4,W`). Rule found: a minute gets a bar
  only if at least one trade in it updates price. Whether Alpaca or the orb-sip download leaves those bars out:
  not determined. Consequence for Phase 2: in thin stocks, volume rebuilt from trades is higher than bar volume
  (ZWS: +6,724 shares = 2.1 % of the window). No `u` rows on these 10 days.

### Revised S1 download estimate (13,940 symbol-days, trades 09:30–11:30)

| Basis | Requests | Hours sequential | Hours at c4 |
|---|---|---|---|
| Mean 2.25 pages, this run's rate (2.32 s/page) | 31,365 | 20.2 | 6.9 |
| Mean 2.25 pages, base-run rate (5.06 s/page), c4 speed-up 2.78 | 31,365 | 44.1 | 15.8 |
| p90 3.9 pages, base-run rate | 54,366 | 76.4 | 27.5 |

Formula: hours = requests × seconds per page / 3,600; c4 hours = sequential hours / 2.78. The 2.32 s/page mixes
10 Sunday timings with 2 weekday timings (NEXA, ORCU). Compared with Section 3 (39.2 h sequential on 2 stocks at
the weekday rate), the estimate now rests on 12 stocks; parallel connections cut it by ≈ 2.8×.

### Status

- P1.10 code: blind-verified before the run (`L#85`), PASS_WITH_NOTES. Run: blind-verified (`L#88` onward),
  PASS_WITH_NOTES, every number recomputed independently and matching `R p1_10`.
- Phase 1 questions: Q10 (download estimates) moves from PARTIAL closer to ANSWERED for S1 trades; the weekday /
  time-of-day effect on latency remains NOT TESTED. No new decision is needed to start Phase 2; the download
  schedule (weekday vs weekend, connections) is a Phase 4 planning question.
