# Phase 2 plan — order-flow engine (APPROVED by the owner 2026-10-27, incl. D-Q39–D-Q44)

Written by the Foreman, 2026-10-27. Nothing here runs until the owner approves Phase 2 and the open rows D-Q39–D-Q44.

## Goal

Build `ofl/orderflow_engine.py`: pure, causal functions that turn cached trades (and, for the robustness check,
quotes) plus Alpaca 1-minute bars into 1-minute and 5-minute order-flow bars with Buy/Sell/Unclassified volume,
Bar_Delta, CVD, VWAP with ±1σ/±2σ bands, and Absorption_Ratio — exactly as the approved decisions say. Prove it
with unit tests written from the spec, and validate it offline on the real cached spike data.

**Out of scope:** any strategy signal (breakouts, fades, S2 timing), any backtest, any API call, any download.
Phase 2 computes engine metrics only; it does not look at whether a signal would have made money.

## Binding inputs (already approved)

- D-Q3: tick rule primary; zero tick carries the last non-zero direction; first trade unclassified; drop `u` rows;
  auction prints count in volume with delta 0; Alpaca's FAQ condition table decides what updates volume/price.
- D-Q33: odd lots (`I`) are classified and set the tick reference price; other volume-only codes get delta 0 and do
  not move the reference price; no-update codes and `u` rows stay out of volume and delta.
- D-Q32: where a quote rule is used, textbook Lee-Ready (strictly-before quote; > mid buy, < mid sell; = mid,
  locked, crossed, zero or missing quote → tick rule). D-Q38: Lee-Ready only as a robustness add-on.
- D-Q4: CVD regular session only, reset 09:30 ET. D-Q5: VWAP anchored 09:30, σ = volume-weighted std of 1-min `vw`
  around VWAP, bands ±1σ, ±2σ. D-Q6: Absorption_Ratio option A on 5-min bars, same-day prior-bar medians, threshold
  2.0. D-Q30/D-Q21 (costs) are not used in Phase 2.
- Spike facts that shape the design (report 2026-10-21 + addendum): trades reproduce Alpaca bar volume exactly with
  the FAQ rule minus `u`; a minute gets an Alpaca bar only if at least one price-updating trade happened in it; ticks
  for S1 cover only 09:30–11:30, while exits need the whole day.

## Decisions for this phase (approved 2026-10-27 as written; binding text in decisions.md)

| Row | Gap (not specified anywhere) | PROPOSED |
|---|---|---|
| D-Q39 | Condition-code classes, incl. trades with several codes | Each trade gets ONE class by the strictest rule over all its codes (FAQ: "the strictest rule is applied"): `u`-flagged → dropped; any no-update code (e.g. M, Q, 9) → excluded from volume and delta; any auction code (O, 5, 6) → volume, delta 0; any volume-only code other than `I` → volume, delta 0, no reference-price update; otherwise (only price-updating codes and/or `I`) → classified by the tick rule and sets the reference price. A code not in the FAQ table → volume, delta 0, counted in a QA column (conservative; the spike saw none) |
| D-Q40 | Session window and timestamps | Use the SIP timestamp `t` (UTC ns) → America/New_York; minute = floor to the minute. Bars cover 09:30–15:59 (390 one-minute, 78 five-minute bars); on early-close days 09:30–12:59 (ofl.calendar_nyse). Trades at or after the session close (incl. the 16:00 closing auction) are excluded. "First trade of the day" = first classified-class trade at or after 09:30:00 |
| D-Q41 | Which source gives OHLC, VWAP and bands | OHLC and VWAP/bands always from Alpaca 1-min bars (`o h l c v vw`) for the whole day, because ticks for S1 stop at 11:30 and the spike showed bar OHLC equals the trade-derived OHLC in every shared minute. Buy/Sell/Unclassified volume, Bar_Delta, CVD and the delta part of Absorption_Ratio come from ticks. A minute with trades but no Alpaca bar keeps its volumes/delta and has no OHLC; 5-min OHLC is built from the 1-min bars inside the bucket |
| D-Q42 | Absorption_Ratio edge cases | AR is NaN (no absorption possible) when fewer than 3 earlier 5-min bars exist that day, or when the median |Bar_Delta| of the earlier bars is 0, or when the bar has no OHLC. The median range of the earlier bars is floored at $0.01, like the bar's own range (D-Q6) |
| D-Q43 | Lee-Ready quote handling | Use every quote as returned; the latest quote with timestamp strictly before the trade's; quote condition codes ignored (their meaning is NOT IN DOCS); D-Q32's locked/crossed/zero rules handle bad quotes. Quote sizes not used |
| D-Q44 | Output format | One parquet per symbol-day under `data/derived/orderflow/{1min,5min}/<date>/<symbol>.parquet` with: minute/bucket start (ET), o h l c (from bars), bar_volume, vw, trade volumes by class (classified, auction, other_volume_only, unknown_code), buy_volume, sell_volume, unclassified_volume, bar_delta, cvd, vwap, vwap_sd, bands ±1/±2, absorption_ratio (5-min), QA counts. Engine functions themselves do no I/O |

## Engine API contract (Foreman, 2026-10-27; technical interface for P2.1 and P2.2 — not a strategy rule)

Module `ofl/orderflow_engine.py`, pure functions, pandas/numpy only, no I/O, no network. Input schemas are the cached
ones: trades `t_ns` (int64 UTC ns), `p`, `s`, `x`, `i` (trade id, optional), `c` (comma-separated condition codes as
returned, e.g. `" ,I"`; a blank code = regular), `z` (tape A/B/C), `u` (empty string or missing = valid); quotes
`t_ns`, `bid_p`, `ask_p` (other columns ignored); bars either spike format (`t_ns`, `o h l c v n vw`) or orb-sip
`full1m` format (`t` tz-aware UTC timestamp, float `v`).

| Function | Contract |
|---|---|
| `condition_class(c, tape)` | One of `"classified"`, `"auction"`, `"other_volume_only"`, `"no_update"`, `"unknown_code"` for a trade's code string, by D-Q39 (strictest rule over all codes, Alpaca FAQ table per tape as transcribed in `docs/reference/alpaca_api.md` §4). `u` is NOT part of this function |
| `tick_rule_sides(prices)` | int8 array: first element 0; +1 if price > previous, −1 if <, zero tick repeats the last non-zero side (0 until one exists) — D-Q3 |
| `prepare_trades(trades, session_date)` | Drops rows with non-empty `u`; drops `no_update`; keeps only `t` in [09:30:00, session close) ET (close 16:00, or 13:00 on early-close days via `ofl.calendar_nyse`) — D-Q40; stable sort by (`t_ns`, `i` if present); adds `cls`, `minute` (tz-aware America/New_York, floored), `side` (int8): tick rule over the `classified` rows only, in order; every other row side 0 and does not move the reference price — D-Q33/D-Q39 |
| `lee_ready_sides(prepared, quotes)` | int8 array aligned to `prepared`: for `classified` rows, D-Q32 with D-Q43 (latest quote strictly before; midpoint rule; = mid, locked, crossed, zero or no quote → that row's tick side); other rows 0 |
| `normalize_bars(bars)` | Either bar format → `t_ns`, `o h l c`, `v` (int), `vw`, sorted |
| `orderflow_1min(prepared, bars, session_date, side_col="side")` | One row per minute 09:30 … last minute (D-Q40), even empty ones. Columns per D-Q44: `minute`, `o h l c bar_volume vw` (from bars, NaN where no bar — D-Q41), `vol_classified vol_auction vol_other_volume_only vol_unknown_code`, `buy_volume sell_volume unclassified_volume` (classified rows by side; side 0 → unclassified), `bar_delta` (= buy − sell), `cvd` (cumulative from 09:30 — D-Q4), `vwap` (Σ vw·v / Σ v over bars up to and incl. this minute), `vwap_sd` (sqrt(Σ v·(vw − vwap)² / Σ v) over the same bars, with this row's `vwap`), `band_up1 band_dn1 band_up2 band_dn2` (vwap ± 1σ, ± 2σ — D-Q5), QA counts (`n_trades`, `n_unknown_code`). Values in a row are as of the END of that minute |
| `rollup_5min(of1)` | Buckets 09:30, 09:35, …: `o` first non-NaN, `h` max, `l` min, `c` last non-NaN of the 1-min bars (NaN if none), sums of volumes and deltas, `cvd` = last 1-min cvd, `vwap`/`vwap_sd`/bands = those of the bucket's last minute |
| `add_absorption_ratio(of5)` | Adds `absorption_ratio` per D-Q6 with D-Q42 (medians over the same day's earlier 5-min bars only; range floored at $0.01 for the bar and the median; NaN cases per D-Q42) and `absorption` (= AR ≥ 2.0, False when NaN) |

Causality requirement: for any time T, every output row for a minute/bucket ending at or before T must be identical
whether or not trades/bars after T are included in the inputs.

## Task cards

| Card | Task | Role | Write set | Needs |
|---|---|---|---|---|
| P2.1 | Tests FIRST, from the spec and decisions only (not from any implementation): hand-made trade/quote/bar sequences with known answers for every classification branch (each condition class incl. multi-code, zero tick, first trade, `u`), Lee-Ready branches, CVD reset, 1→5-min roll-up, VWAP and bands vs hand calculation, Absorption_Ratio on a constructed absorption bar and every D-Q42 edge, early-close day, missing-bar minute, and a causality test (bars before T identical when later trades are appended) | foreman-worker (sonnet) | `tests/test_orderflow_engine.py` | D-Q39–D-Q44 approved |
| P2.2 | Engine implementation (pure pandas/numpy; no I/O; no network) until P2.1's tests pass without editing them; any test it believes wrong → NEEDS_CONTEXT, not an edit | foreman-worker (sonnet) | `ofl/orderflow_engine.py` | P2.1 |
| P2.3 | Offline validation script on real cached data (`data/spike`, `data/orbsip`): (a) engine total volume per minute = Alpaca bar volume wherever a bar exists; (b) class shares vs the spike's trade_composition (explain any difference by D-Q33/D-Q39); (c) Lee-Ready agreement on the two quote windows under D-Q33's population; (d) trade-level VWAP vs bar VWAP; (e) CVD and AR distributions per symbol-day (counts of AR ≥ 2.0 per day, no signal logic); output `data/derived/` files + a results JSON | foreman-worker (sonnet) | `tools/validate_engine.py`, `data/derived/` | P2.2 |
| P2.4 | Blind verification of P2.1–P2.3 against this plan and the decisions; independent recomputation of a sample | foreman-verifier | — | P2.3 |
| P2.5 | Phase 2 report `reports/YYYY-MM-DD_phase2_engine.md` | foreman-worker (sonnet) | `reports/` | P2.4 |

P2.1 and P2.2 run one after the other (tests first, so the tests are not shaped by the code). No new library.
The full test suite must stay green throughout.

## Exit criteria

All P2.1 tests pass unchanged; full suite green; P2.3 (a) exact on every minute with a bar; blind verifier PASS
(or PASS_WITH_NOTES with every note resolved or accepted by the owner); report written. Phase 3 (S2 backtest) needs a
separate approval.
