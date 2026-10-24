# Data inventory (scan of orb-sip, read-only, 2026-10-19)

orb-sip was only read. Numbers below come from parquet metadata and from the trade count `n` in the cached bars.

## Cached in orb-sip/data (Alpaca, feed=sip)

| Path | Contents | Coverage | Use here |
|---|---|---|---|
| raw/full1m/<date>.parquet (174 MB) | 1-min bars symbol, t, o, h, l, c, v, n, vw; 09:30–15:59 ET; raw (not split-adjusted) | 697 days 2024-01-02 → 2026-10-12; only that day's 20 selected Stocks in Play (≈ 14k symbol-days) | S1 prices, VWAP, OR |
| selection/top20_<date>.parquet (8.6 MB) | Daily top-20 by 5-min RVOL: rank, rvol, direction, or_*, atr14, open, avg_vol14 | same days | S1 universe (if D-Q7 approves) |
| raw/daily_raw, raw/daily_split (≈ 220 MB each) | Daily bars, whole universe | 2023-12 → 2026-10; SPY in chunk_050, QQQ in chunk_043 | ATR, previous close |
| raw/spy_total.parquet | SPY daily bars | 698 days to 2026-10-12 | S2 checks |
| raw/or1m (559 MB) | Whole universe, 09:30–09:34 only | 717 days | Little |
| px/min1 (56 MB) | 1-min bars, 15 large caps | 2025-11-03 → 2026-10-13 | Little |
| px/ticks (15 MB) | Raw trades (t, p, s, x, i, c, z, u) for 131 single minutes, 875,487 trades | scattered | Unit-test fixtures only; not usable for CVD |

Reusable code in orb-sip (to be COPIED in Phase 1, never imported): orb/alpaca_client.py (GET-only, URL allowlist,
feed=sip and asof forced, rate limiter, retries, pagination; the trades endpoint is in orb-sip's UNCOMMITTED
working tree), orb/costs.py, orb/calendar_nyse.py, orb/metrics.py, docs/reference/nyse_calendar.csv,
docs/reference/regulatory_fees.csv.

## Not cached anywhere

- Quotes: none. The orb-sip client has no quotes endpoint.
- Trades for full sessions: none.
- 1-min bars for SPY and QQQ: none.

## Download estimates (from `n` in cached bars; limit 10,000 per page; 180 requests/min)

| Item | Measured size | Requests | Time |
|---|---|---|---|
| SPY trades, 2024–2026 | median 620,769 trades/day (p90 1.11M) | ≈ 43k | ≈ 4 h |
| QQQ trades, 2024–2026 | median 510,844 trades/day (p90 1.04M) | ≈ 36k | ≈ 3.3 h |
| Stocks in Play trades, full session | median 50,836 per symbol-day (p90 187,045) | ≈ 131k | ≈ 12 h |
| Stocks in Play trades, 09:30–11:30 | median 20,828 per symbol-day | ≈ 66k | ≈ 6 h |
| SPY + QQQ 1-min bars, 2016 → today | ≈ 390 bars/day | ≈ 250 | minutes |

Notes:
- Daily `n` includes extended hours, so the SPY/QQQ regular-session figures are upper bounds. The Stocks-in-Play
  estimate sampled every 10th day of full1m.
- Raw trades take ≈ 100 bytes each on disk (875k trades = 85 MB in px/ticks), so raw SPY 2024–2026 would be
  ≈ 40 GB. Aggregate to 1-min order-flow bars while downloading.
- ASSUMPTION: quotes are many times more numerous than trades; not measured. Phase 1 measures one sample.
- ASSUMPTION: Alpaca history for SPY/QQQ 1-min goes back to 2016 ("since 2016" was never verified in orb-sip).
