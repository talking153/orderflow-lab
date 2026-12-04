# Phase 2: order-flow engine — report

Project: orderflow-lab. Card P2.5. Written by the Foreman, 2026-10-27, from the worker and verifier reports in
the internal work log (rows 92–118, not published) and `data/derived/validation_phase2.json` (`V`).
**No strategy was tested.** Phase 2 computed engine metrics only: no breakout, failure signal, entry, exit or return.

## 1. Summary

1. `ofl/orderflow_engine.py` (536 lines, sha256 063a54ce…) turns cached Alpaca trades, quotes and 1-minute bars into
   1-min and 5-min order-flow bars: buy / sell / unclassified volume, Bar_Delta, CVD, VWAP with ±1σ/±2σ bands,
   Absorption_Ratio, and Lee-Ready sides for the robustness check (D-Q38). Pure functions, no I/O, no network.
2. Tests were written **first**, from the spec only, by a worker who never saw the engine; a different worker then
   wrote the engine to pass them without editing them. 119 engine tests; full suite 306 OK.
3. Validation on all cached real data (17 symbol-days): engine volume equals Alpaca's bar volume on **every minute that
   has a bar, on all 14 symbol-days with bars** (exit criterion met); the class bridge to the Phase 1 spike is exact
   (zero unexplained residual); Lee-Ready equals an independent implementation with 0 differences.
4. Speed: a full SPY day (≈ 600,000 trades) runs through the whole engine in ≈ 0.4–0.5 s.
5. Blind verification: PASS_WITH_NOTES, no engine defect. Its test-coverage notes were fixed (tests + a fail-loud
   guard). Two points need the owner's decision before Phase 3/4 (Section 6).

## 2. What was built

| Function | Does | Decisions |
|---|---|---|
| `condition_class` | One class per trade by the strictest rule over all its codes; Alpaca FAQ table transcribed (32 entries, checked entry by entry against the raw page by the verifier) | D-Q39, D-Q33, D-Q45, D-Q46 |
| `tick_rule_sides` | Tick rule; zero tick carries the last side; first trade 0 | D-Q3 |
| `prepare_trades` | Keeps `u` = "corrected", drops "canceled"/"incorrect" (any other `u` raises); drops no-update codes; session [09:30, close); sorts; classifies; only classified rows (incl. odd lots) set the tick reference price; raises for non-trading days | D-Q3, D-Q33, D-Q40, D-Q48 |
| `lee_ready_sides` | Latest quote strictly before; midpoint rule in integer micro-dollars; tick fallback at the midpoint and for locked/crossed/zero/missing quotes | D-Q32, D-Q43 |
| `orderflow_1min` | 390 rows (210 on early-close days); volumes by class, buy/sell/unclassified, Bar_Delta, CVD; OHLC, VWAP and bands from Alpaca 1-min bars for the whole day; values as of the end of the minute | D-Q4, D-Q5, D-Q40, D-Q41, D-Q44, D-Q49 |
| `rollup_5min` | 78 buckets (`bucket` column) | D-Q41, D-Q44 |
| `add_absorption_ratio` | Option A with same-day earlier-bucket medians; NaN edges; OHLC-less earlier buckets excluded | D-Q6, D-Q42, D-Q47 |

Other files: `tests/test_orderflow_engine.py` (1,517 lines, 119 tests), `tools/validate_engine.py` (offline validator),
`data/derived/orderflow/{1min,5min}/<date>/<symbol>.parquet` (34 files, gitignored) and `V`.

Decisions taken during Phase 2 (all approved by the owner): D-Q39–D-Q44 (plan), D-Q45–D-Q47 (from the tests-first
ambiguities), D-Q48 (keep corrected trades) and D-Q49 (keep the bar VWAP, document its bias). Foreman interface
rulings (not strategy rules): 5-min column `bucket`; `n_trades` counts all prepared rows; `bar_volume` NaN where no bar;
any tape string accepted; an unexpected `u` value raises (over all input rows); a non-trading `session_date` raises.

## 3. How it was built (tests first)

| Step | Who | Result |
|---|---|---|
| P2.1 | Test author (never saw the engine or the spike code) | 103 tests; 6 ambiguous cases skipped and sent back → D-Q45–D-Q47 |
| P2.1b | Same | 107 tests, 0 skipped |
| P2.2 | Engine author (different worker) | 107/107 on the first run, test file unchanged |
| P2.3 | Validator (third worker) | One minute not exact (QQQ 10:04) → D-Q48 |
| P2.1c / P2.2b | Test author, then engine author | 113 tests; corrected rows kept |
| P2.3b | Validator | Every minute with a bar exact |
| P2.4 | Blind verifier | PASS_WITH_NOTES; 90 own probes, 440 causality comparisons, 55 mutants (45 caught, 4 equivalent, 6 survived → test gaps) |
| P2.1d / P2.2c | Test author, then engine author | 119 tests close the gaps; non-trading days raise |
| Final re-run | Foreman | All validation values unchanged; only timings and file hashes (which embed the engine hash) changed |

The test file's hash was frozen before every engine change and checked after it.

## 4. Validation on real data (`V`)

### (a) Engine volume vs Alpaca bar volume, per minute

| Symbol-days | Minutes with a bar | Exact |
|---|---|---|
| SPY, QQQ 2026-04-16 | 390 each | 390 each |
| NEXA, ORCU 2026-04-16 + BOX, NEOG, SPRY, SMTC, RXO, EWBC, STNE | 120 each | 120 each |
| TMDX 2025-01-02 / ZWS 2025-09-19 / CORO 2026-07-08 | 119 / 73 / 91 | all |

- Trade counts also equal the bars' `n` on every one of those minutes.
- 70 minutes have trades but no bar (TMDX 1, ZWS 46, CORO 23). Every one of them contains only trades that do not update
  price, which confirms Phase 1's finding that Alpaca builds a bar only when a price-updating trade occurs.
- SPY 2026-04-13/14/15 (the parallel-test days) have no cached bars: only trade-side columns exist for them.

### (b) Trade classes

| Symbol-day | Classified | Auction | Other volume-only (delta 0) |
|---|---|---|---|
| SPY 2026-04-16 | 85.8 % | 0.35 % | 13.9 % |
| QQQ 2026-04-16 | 84.0 % | 0.51 % | 15.5 % |
| Stocks (12 days) | 89–99 % (ZWS 35.6 %) | 0.7–7.6 % (ZWS 63.1 %) | 0.02–8.9 % |

- Odd lots now count in the delta (D-Q33). For SPY that moves 2.66 M shares (29.5 % of the old "volume-only" share)
  into the classified population.
- The bridge to the Phase 1 spike's numbers is exact on all 4 overlapping items (no unexplained residual), using the
  named rules: odd lots (D-Q33), the session window and 16:00 auction (D-Q40), no-update codes (D-Q39) and `u` rows
  (D-Q48). No unknown condition code and no unresolved mixed-code trade occurred.
- ZWS is a thin stock whose opening auction alone is 63 % of the 09:30–11:30 volume.

### (c) Lee-Ready vs tick rule (D-Q38 robustness, 10-minute windows)

| | SPY 15:25–15:35 | NEXA 09:40–09:50 |
|---|---|---|
| Share of classified volume decided by the quote | 77.1 % | 78.6 % |
| Agreement with the tick rule on that volume | 86.9 % | 80.1 % |
| Fallback: at the midpoint / locked quote | 21.7 % / 1.3 % | 21.4 % / 0.03 % |

The engine's `lee_ready_sides` equals an independent implementation on every row (0 differences).

### (d) VWAP (D-Q49)

Alpaca's per-minute `vw` equals the VWAP of the price-updating trades only (difference ≤ $0.000003). The engine's
bar-based VWAP (Σ vw·v / Σ v) therefore differs from the true all-trades VWAP by a **median of 0.1–1.6 bps and at most
0.8–7.8 bps** over the 14 symbol-days (max: BOX 7.8 bps). Kept as approved (D-Q49): it is available for the whole day
without ticks and has no break at 11:30.

### (e) CVD and Absorption_Ratio (counts only)

- 5-min buckets with AR ≥ 2.0 per day: SPY 12, QQQ 22, stocks 2–13 (09:30–11:25 only).
- The first 3 buckets of every day are NaN by design (D-Q42); ZWS has 4 (one bucket without any bar, D-Q47).
- Unclassified volume (tick rule with no prior direction) is ≤ 0.05 % of classified volume everywhere.

These are frequencies of an engine metric, not signals; nothing was computed about what happens after them.

## 5. Blind verification (P2.4)

PASS_WITH_NOTES. No engine defect.
- The FAQ table was checked entry by entry against the raw Alpaca page.
- 90 adversarial probes were computed by hand, and all match.
- The causality check (5 random days, 9 cut times, every public function) found 0 differences.
- The validation numbers were recomputed without importing the engine and are identical.
- The scope check found no signal logic and no network.

The 6 surviving mutants showed 4 test gaps. All are closed:
- an unexpected `u` value outside the session window;
- bars and rows outside the session;
- unsorted quotes;
- a weekend date, which is now rejected.

## 6. Open questions for the owner (before Phase 3/4; not answered here)

1. **Stock-day files after 11:30.** For Stocks in Play, ticks stop at 11:30 but bars run to 15:59. In the derived files,
   the rows after 11:30 therefore show delta 0, a flat CVD and AR 0.0, instead of "no data". The trade window is
   recorded only in the file metadata. S1's signals stop at the 11:25 bucket (D-Q8), so this is safe if every consumer
   cuts there, but it is an easy trap. Options:
   - (a) leave it, and make every consumer cut at the recorded window;
   - (b) write NaN into the trade-derived columns (volumes by class, buy/sell, delta, CVD, AR) outside the trade window,
     a change in the validator/writer only, not in the engine.
   **Recommendation: (b).** It turns a silent trap into an obvious gap.
2. **Timing of corrected trades (D-Q48).** Alpaca stamps a corrected trade at its original time (QQQ: 10:04:36), while
   the correction itself arrived later (the "incorrect" twin is stamped 13:13:18). Using it at 10:04 uses information
   that was not available until 13:13, which is a small look-ahead. The original version (seen live at 10:04) is the one
   marked "incorrect". The observed effect is zero on the delta: both corrected trades in the data are delta-0 types
   (condition 7). It is volume-only, 1,600 and 60,000 shares on two days. Options:
   - (a) keep D-Q48 as it is (bar volume stays exact) and report it as a known limitation;
   - (b) for the delta and CVD only, use the trade as it was first reported, i.e. treat the "incorrect" twin's content
     at the original time. This is complex, because the twin is stamped at the correction time and the original fields
     are not always recoverable.
   - (c) exclude corrected rows from the delta (delta 0) while keeping their volume.
   **Recommendation: (c).** Volume stays exact against the bars, and no corrected information can move the delta or
   CVD before it was known. It is a small rule, needs one test and one line in the engine, and is safe regardless of
   the code mix.

### Resolution (2026-10-27, after the owner's decisions)

The owner approved both recommendations: **D-Q50** (questions 1, option b) and **D-Q51** (question 2, option c).

- D-Q51 is in the engine. A corrected trade keeps its class for the volume columns. If it is a classified trade, it
  gets side 0: it lands in `unclassified_volume`, does not move the tick reference, cannot be the first trade of the day,
  and gets 0 in Lee-Ready too. The test author changed/added 5 tests (121 in total) first; the engine author then
  made them pass with the test file frozen.
- D-Q50 is in the writer (`tools/validate_engine.py`).
  - For the 12 stock days, every trade-derived column is missing from 11:30 onward (1-min rows 09:30–11:29 and 5-min
    buckets 09:30–11:25 kept).
  - The bar columns (OHLC, VWAP, bands) stay complete.
  - One schema across all 34 files (nullable Int64 / boolean).
  - A self-check runs on every file and fails loudly.
- Re-run: every validation metric is identical to the previous run. Only timings, file hashes and sizes, the new
  self-check field and the trade-window text changed. The two corrected trades in the data are condition 7 (delta 0
  anyway), so no number moved.
- Narrow blind verification (P2.4b): PASS_WITH_NOTES. It used its own probes, 4 mutations (each caught by 1–5 tests),
  and a recomputation of all 34 real files against a fresh engine run: 0 values outside the window, all in-window
  values equal. Its two notes are accepted as known limitations:
  1. The validator's independent Lee-Ready reference does not exclude corrected classified rows. It would report a
     false "difference" if such a row ever fell inside a quote window. That is not the case in today's data; to fix if
     the validator is reused.
  2. The engine depends on `docs/reference/nyse_calendar.csv` through `ofl.calendar_nyse`. This is the existing design.

## 7. Exit criteria (docs/phase2_plan.md)

| Criterion | Status |
|---|---|
| All P2.1 tests pass unchanged | Met (121/121; test hash frozen and checked before and after every engine change) |
| Full suite green | Met (308 OK) |
| P2.3 (a) exact on every minute with a bar | Met (14/14 symbol-days) |
| Blind verifier PASS, or PASS_WITH_NOTES with every note resolved or accepted by the owner | Met: P2.4 notes 1–3 and 5 resolved by tests and the weekend guard; note 4 resolved by D-Q50; the corrected-trade timing resolved by D-Q51; the two P2.4b notes are recorded above as known limitations |
| Report written | This file |

**Phase 2 is complete.** Phase 3 (the S2 backtest: SPY/QQQ 1-min bars from 2016, about 1 hour of downloading) needs a
separate approval.

## Appendix: provenance

- Committed after git HEAD f1b36b6 (see `git log`).
- Final hashes: `ofl/orderflow_engine.py` sha256 31bb865a…, 550 lines; `tests/test_orderflow_engine.py` sha256
  ced4ab5e…, 121 tests; `tools/validate_engine.py` sha256 74c72b67…. (Section 1's 536 lines / 063a54ce… was the state
  before D-Q51.)
- Reproduce: `.venv\Scripts\python.exe -B -m unittest discover tests` and
  `.venv\Scripts\python.exe -B tools\validate_engine.py` (offline; writes only under `data\derived\`).
