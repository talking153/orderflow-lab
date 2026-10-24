# Phase 1 plan — data spike (APPROVED by the owner 2026-10-19; amended by D-Q29 and D-Q31 the same day)

Written by the Foreman, 2026-10-19. Nothing in this file runs until the owner approves Phase 1.

## Goal

Before any large download, prove with measurements that Alpaca (Basic plan, feed=sip) can deliver what S1 and S2
need, at a known cost in requests, time and disk, and that the reused code works in this project. Phase 1 makes
no strategy calculations and downloads no full datasets.

## Questions Phase 1 must answer (each with a measured number or a documented NOT AVAILABLE)

1. Does the copied client work here (tests pass) with the quotes endpoint added?
2. Is the copied orb-sip data byte-identical to the source?
3. What exactly do the Alpaca docs say about the trades, quotes and bars endpoints (parameters, `limit`, paging,
   `sort`, `feed`, condition codes, cancelled/corrected trades, history start)? Read as raw pages, not as model
   summaries (orb-sip's Phase 1c lesson).
4. One full SPY day of trades: requests, seconds, rows, raw MB, and MB after rolling up to 1-min order-flow bars.
5. Do the trades reproduce Alpaca's own 1-min bars (volume and trade count per minute) after the condition filter?
   This checks the D-Q3 filter.
6. Can the Basic plan read historical SIP quotes at all? If yes: quotes per minute, and so the cost of quotes for
   the D-Q3 calibration sample.
7. Tick rule vs quote rule: share of volume where they agree, on the calibration sample (D-Q3).
8. Do SPY and QQQ 1-min SIP bars exist from 2016-01-04 (D-Q2's S2 in-sample start)?
9. Where does the 16:00 closing-auction print appear (a 16:00 bar? condition code?), and how large is the gap
   between the 15:59 bar close and the auction price? Information only: D-Q18 already fixed the 15:59 close.
10. Revised download estimates for Phase 3 and Phase 4, based on measurements, not on bar `n` counts.

## Fixed spike sample (chosen now, before any fetch)

| Item | Choice | Why |
|---|---|---|
| SPY normal day | 2026-04-16 (620,248 trades per daily bar, the median of 698 days) | Typical cost |
| SPY heavy day | 2025-04-07 (2,517,692 trades, the maximum of 698 days) | Worst case per day |
| QQQ | 2026-04-16 | Second S2 instrument |
| Stocks in Play | ranks 1 and 20 of `selection/top20_2026-04-16`, 09:30–11:30 (D-Q8 window) | The two ends of the S1 universe |
| Quotes (if allowed) | SPY 2026-04-16 15:25–15:35; the rank-1 stock 2026-04-16 09:40–09:50 | Small windows; S2 signal time and S1 breakout time |
| Bar history check | SPY and QQQ 1-min, 2016-01-04 09:30–09:40 and 2015-12-31 | Earliest date |
| Condition maps (D-Q29) | meta/conditions/trade and /quote for tapes A, B, C (6 requests) | Exact code → name map for the D-Q3 filter |
| Auctions (D-Q29) | SPY and QQQ, 2026-04-16 and 2025-04-07 | Answer 9: official close vs 15:59 bar close |

## Task cards (one worker each; Foreman reviews every result; verifier at the end)

| Card | Task | Role | Needs |
|---|---|---|---|
| P1.1 | Environment: `.venv` (Python 3.10, same as orb-sip) with the SAME pinned versions as orb-sip: pandas 2.3.3, pyarrow 25.0.1, matplotlib 3.10.9 (ib_async not needed). `requirements.txt`. No new library | foreman-worker (haiku) | — |
| P1.2 | Copy code (D-Q24) into package `ofl/`: alpaca_client.py, costs.py, calendar_nyse.py, metrics.py and the part of config.py they import (PROJECT_ROOT, RATE_PER_MIN, ET, to_date, atomic writes); the reference CSVs; the matching tests. Then add `QUOTES_URL`, the two meta/conditions URLs and `AUCTIONS_URL` to the allowlist (D-Q29; feed=sip and asof forced where the endpoint has them, unknown parameters rejected, GET only) with new tests. All tests pass. orb-sip read-only | foreman-worker (sonnet) | P1.1 |
| P1.3 | Copy data (D-Q25): raw/full1m, selection/top20_*, raw/run_config.json, SPY/QQQ rows of raw/daily_raw and raw/daily_split into `data/orbsip/`. SHA-256 manifest of each copied file vs its source; row counts for the filtered daily files | foreman-worker (haiku) | — |
| P1.4 | Docs research (no API calls): Alpaca trades / quotes / bars references, trade and quote condition-code tables, FAQ on SIP history and the 15-min rule. Fetch raw pages with curl into the scratchpad and quote them. Output `docs/reference/alpaca_api.md`, every line with URL and access date; anything not found = NOT IN DOCS | foreman-worker (sonnet) | — |
| P1.5 | Spike script `spike/phase1_spike.py` (GET only, the copied client, results cached under `data/spike/`), runs the fixed sample above. Raw ticks of the spike sample are kept (≈ 0.5 GB at most) for unit-test fixtures and the Phase 2 checks | foreman-worker (sonnet) | P1.2, P1.4, the owner's `.env` |
| P1.6 | Run P1.5 | Foreman (launch only) | P1.5 |
| P1.7 | Blind verification: copy manifest, test runs, and recompute 3 spike numbers from the cached raw files (requests per day, minute volume match, rule agreement) | foreman-verifier | P1.6 |
| P1.9 | (D-Q31) Extend docs/reference/nyse_calendar.csv (2016-01-01 → 2026-12-31) and regulatory_fees.csv (from 2016-01-01) from official sources, with a source list; add an out-of-range guard to ofl/calendar_nyse.py + tests. Docs research, no Alpaca calls | foreman-worker (sonnet) + foreman-verifier | P1.2 |
| P1.8 | Report `reports/2026-10-xx_phase1_spike.md`: answers 1–10, revised estimates, open questions for decisions.md | foreman-worker (sonnet) | P1.7 |

P1.1, P1.3 and P1.4 have no dependencies and can run in parallel. Only P1.5 and P1.6 need the `.env`.

## Budget and STOP rules

- API budget for the whole spike: about 460 requests (incl. ≈ 10 for D-Q29) (SPY heavy day ≤ 250 pages, SPY normal ≈ 62, QQQ ≈ 51, the two
  stocks, the quote windows and the bar checks the rest), about 3 minutes at 180 requests/min. SPY/QQQ trades are
  requested for 09:30:00–16:00:59 ET only (the auction print is needed for answer 9). STOP and report if the run goes
  over 800 requests or 15 minutes.
- STOP on any HTTP 401/403 (the plan does not allow the request). Quotes returning 403 is a valid result
  (answer 6 = NOT AVAILABLE), not something to work around.
- STOP on any 429 that the limiter does not explain.
- No other endpoints than the allowlist (bars, trades, quotes, meta/conditions trade+quote, auctions, asset list), no orders, no paper-trading host other than the asset list already in the copied allowlist.

## What the owner needs to do

- Create `C:\path\to\Projects\orderflow-lab\.env` with the two lines `ALPACA_API_KEY=...` and
  `ALPACA_SECRET_KEY=...` (the same names orb-sip's client reads). Needed only before P1.5.

## Out of scope for Phase 1

Building `orderflow_engine.py` (Phase 2); full downloads of SPY/QQQ 1-min bars from 2016 or of any ticks (Phases
3 and 4); any strategy calculation; any change to orb-sip.
