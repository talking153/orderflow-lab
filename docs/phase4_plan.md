# Phase 4 plan — S1 backtest: order-flow failed breakouts (APPROVED by the owner 2026-10-30, incl. D-Q62–D-Q69)

Written by the Foreman, 2026-10-30. Nothing here runs until the owner approves Phase 4 and the open rows D-Q62–D-Q69.

## Goal

Answer, with a pre-registered test, whether S1 makes money **out-of-sample, net of realistic costs**. S1 fades failed
breakouts of the 15-minute opening range, back toward VWAP, on the Stocks in Play, when the breakout bar shows
absorption or a CVD divergence and closes back inside the range. One hypothesis, one PASS/FAIL verdict on D-Q1. A
clean FAIL is a valid result. No parameter changes after any result.

**Out of scope:** S2 (done, FAIL), S2-CVD (dropped, D-Q61), any order or paper-trading code (D-Q23).

## Binding rules already approved (decisions.md has the exact wording)

| Rule | Row |
|---|---|
| Success on OOS, net: Sharpe ≥ 1.0, PF ≥ 1.2, max DD ≤ 20 %, ≥ 200 trades, positive every calendar year | D-Q1 |
| IS 2024-01-02 → 2025-03-31 (a check only); OOS 2025-04-01 → END, run once; no grid | D-Q2, D-Q28 |
| Universe: orb-sip's cached daily top-20 Stocks in Play (selected at 09:35, before the opening range ends) | D-Q7 |
| Ticks 09:30–11:30; signals only on 5-min bars 09:45 … 11:25; no entries after 11:30; exits on the cached 1-min bars to the close | D-Q8 |
| Opening range = high/low of the 1-min bars 09:30 … 09:44; breakout bar = the first 5-min bar from 09:45 whose wick breaks the range; one evaluation per side; a bar breaking both sides → skip the day | D-Q9 |
| Failure signal: close back inside the range AND (absorption: delta in the breakout direction and AR ≥ 2.0, OR divergence: delta ≤ 0 on an upside / ≥ 0 on a downside breakout) | D-Q10, D-Q6, D-Q42, D-Q47 |
| Entry: the fade, at the open of the first 1-min bar after the signal bar ± 1 tick; skip if already beyond the stop or at/past the VWAP target | D-Q11 |
| Stop: the sweep extreme ± 1 tick; fill at the worse of the stop and the bar open ± 1 tick; stop first if a bar hits both | D-Q12 |
| Target: live VWAP (through the previous bar), trade-through by 1 tick, filled at VWAP ± 1 tick; else exit at the last regular bar's close | D-Q13, D-Q41, D-Q49 |
| One trade per symbol-day, no re-entry | D-Q14 |
| $25,000; risk 1 % of start-of-day equity per trade; position and total gross notional ≤ 4 × equity; simultaneous signals in time order, then by higher RVOL rank | D-Q15 |
| Costs: max($0.35, $0.0035 × shares) per order + SEC + TAF on the sell leg; 1 tick slippage per side; 2× stress run | D-Q21, D-Q30 |
| Order flow: the Phase 2 engine as approved (tick rule primary, D-Q3/D-Q33/D-Q39–D-Q51); trade-derived columns masked outside the tick window | D-Q3, D-Q33, D-Q39–D-Q51 |
| Shorts: borrow and SSR ignored in the main run; an SSR-excluded diagnostic run | D-Q22 |
| Lee-Ready robustness on 50 symbol-days (seed 20261025), drawn before any S1 backtest, reported, not judged | D-Q38, D-Q32 |
| Benchmark: buy-and-hold SPY | D-Q27 |

## Decisions for this phase (approved 2026-10-30 as written; binding text in decisions.md)

| Row | Gap | PROPOSED |
|---|---|---|
| D-Q62 | **END for S1.** D-Q2 says OOS "→ latest". The cached universe (orb-sip selection + 1-min bars) ends 2026-10-12; extending it would mean re-running orb-sip's universe and RVOL pipeline on new data | END = **2026-10-12**: OOS 2025-04-01 → 2026-10-12 (≈ 385 trading days) |
| D-Q63 | **Tick download design and budget** (D-Q8 named the window, not the budget) | One multi-symbol trades request per trading day for that day's 20 symbols, 09:30:00–11:30:00 ET (697 items), raw trades kept (D-Q37). Up to 4 parallel connections (P1.10 measured ×2.8). Hard caps 40,000 requests and 30 hours, cumulative; first 429 / any 401/403 → stop; resumable. A 3-day smoke run first; if the extrapolation exceeds the caps → stop and ask **(caps raised by D-Q70 to 65,000 requests / 60 h)** |
| D-Q64 | **Missing data for thin stocks** | A symbol-day is skipped (counted, listed) if it has no trades in the window or if any of the 15 opening-range minutes (09:30–09:44) has no 1-min bar. A 5-min bucket without OHLC cannot be a breakout bar. The entry bar is the first existing 1-min bar after the signal bucket, if it starts within 5 minutes of the bucket's end; otherwise no trade |
| D-Q65 | **When stop and target become active** | The stop is active from the entry bar itself: if the entry bar (entered at its open) then reaches the stop, the trade is stopped in that bar at the stop ± 1 tick (D-Q11 already skips entries whose open is beyond the stop). The target is checked from the bar after entry (D-Q13). If neither fires, exit at the last regular bar's close ∓ 1 tick |
| D-Q66 | **Metric details for S1** | As D-Q56 for S2: IS and OOS separate runs from $25,000; daily returns over every trading day of the period (no-trade days 0), Sharpe × √252, rf 0; one trade = one symbol-day round trip; PF over trade net P&L; max DD on daily closing equity incl. the start; every calendar year with ≥ 1 OOS day (2025 partial, 2026 partial) |
| D-Q67 | **Data for the SSR diagnostic** | Copy orb-sip's universe daily bars (`raw/daily_raw`, ≈ 220 MB) read-only with a SHA-256 manifest, as in D-Q25, to get each symbol's day t−1 low and t−2 / t−1 closes (D-Q22) |
| D-Q68 | **Lee-Ready sample and its quotes** (D-Q38 left the budget open) | Draw the 50 symbol-days NOW: `random.Random(20261025).sample(pairs, 50)` over the sorted (date, symbol) pairs of every top-20 file 2024-01-02 → 2026-10-12; write them to `docs/reference/s1_leeready_sample.csv` and commit before any S1 backtest. Download quotes 09:30–11:30 for those symbol-days (caps 1,000 requests / 60 minutes). Report: on those 50 symbol-days, S1 signals and P&L with Lee-Ready sides vs tick-rule sides, next to the main result |
| D-Q69 | **Benchmark computation for S1** | Buy-and-hold SPY over each S1 period from the adjusted 15:59 closes already in `data/s2` (no costs, 1×), reported, not judged |

## S1 backtester API contract (Foreman, 2026-10-31; technical interface for P4.5–P4.7 — not a strategy rule)

Module `ofl/s1_backtest.py`, pure functions (pandas/numpy; uses `ofl.costs`, `ofl.metrics`, `ofl.calendar_nyse`), no
I/O, no network. Inputs per symbol-day are the derived order-flow frames written by P4.4 (`of1` = 1-min rows 09:30 …
last regular minute; `of5` = 5-min buckets with `absorption_ratio`/`absorption`; trade-derived columns masked after
11:29 / 11:25 by D-Q50), plus `rank` and `rvol` from that day's top-20 file. Prices in dollars; 1 tick = $0.01.

| Function | Contract |
|---|---|
| `opening_range(of1)` | `None` (reason "opening range incomplete") unless all 15 one-minute rows 09:30 … 09:44 have OHLC (D-Q64); else (or_high, or_low) = max `h`, min `l` of those rows (D-Q9) |
| `first_signal(of1, of5, or_high, or_low)` | Scans 5-min buckets 09:45 … 11:25 in time order (D-Q8, D-Q9). A bucket without OHLC cannot break out (D-Q64). The first bucket with `h` > or_high is the upside breakout bucket; the first with `l` < or_low the downside one; each side evaluated once, on its first breakout bucket only. A bucket breaking both levels before any signal → no trade, reason "both sides" (D-Q9, S1-R1). Failure test on the breakout bucket (D-Q10): upside — `c` ≤ or_high AND ((`bar_delta` > 0 AND `absorption_ratio` ≥ 2.0) OR `bar_delta` ≤ 0); downside mirrored. The first breakout bucket in time that passes its failure test is THE signal (D-Q14); returns side ("short" for an upside sweep, "long" for a downside sweep), the bucket, the sweep extreme (bucket `h` / `l`), stop = extreme + 1 tick (short) / − 1 tick (long) (D-Q12). Otherwise `None` with a reason ("no breakout", "breakout without failure") |
| `simulate_trade(of1, signal, slippage_ticks=1)` | Entry bar = the first 1-min row with OHLC whose start is ≥ the signal bucket's end and ≤ end + 5 min and ≤ 11:30 (D-Q64, D-Q8); none → reason "no entry bar". Skip rules (D-Q11, S1-R2): short skip if that bar's `o` ≥ stop, or `o` ≤ VWAP of the previous 1-min row; long mirrored. Entry fill = `o` − ticks × $0.01 (short) / + (long). Exit scan from the entry bar to the last regular minute (D-Q65, D-Q12, D-Q13): stop if `h` ≥ stop (short) — from the entry bar on — filled at max(stop, `o`) + ticks × $0.01; target from the bar after entry if `l` < previous row's `vwap` − $0.01 — filled at that `vwap` + ticks × $0.01; same bar both → stop; rows without OHLC are skipped; otherwise exit at the last regular bar's `c` + ticks × $0.01 (short; long mirrored). Returns entry/exit times and fills, exit reason ("stop", "target", "close"), risk per share = \|entry fill − stop\| |
| `run(symbol_days, start, end, capital=25000.0, slippage_ticks=1, version="b", exclude=None)` | `symbol_days` = iterable of {date, symbol, rank, rvol, of1, of5}. Every NYSE trading day in [start, end] is a row of `daily` (E_open = previous E_close, first = capital; D-Q66). Per day: candidate trades from `opening_range` → `first_signal` → `simulate_trade`, ordered by entry time, ties by `rank` ascending (rank 1 = highest RVOL; D-Q15). Sizing (D-Q15, S1-R3): shares = floor(0.01 × E_open ÷ risk per share), then cut so that shares × entry fill ≤ 4 × E_open and the sum of entry notionals of positions still open at that entry time plus this one ≤ 4 × E_open; < 1 share → skipped "zero shares". Costs = ofl.costs.trade_costs(side, shares, entry, exit, date, version) (D-Q30). `exclude(symbol_day, signal, entry_time)` → True removes that trade (used for the SSR diagnostic). Returns (daily, trades, skipped) with trades columns: date, symbol, rank, side, signal_bucket, entry_time, entry_fill, stop, exit_time, exit_fill, exit_reason, shares, gross_pnl, commission, sec_fee, taf_fee, net_pnl, r_multiple; skipped: date, symbol, reason. Output feeds ofl.metrics unchanged |
| `ssr_active(daily_bars, symbol, date, of1, entry_time)` | D-Q22: True if day t−1 `l` ≤ 0.9 × day t−2 `c`, or any 1-min `l` before the entry time on day t ≤ 0.9 × day t−1 `c` (daily bars from data/orbsip/raw/daily_raw, raw prices) |
| `benchmark_buy_hold_spy(...)` | D-Q69, from data/s2 adjusted 15:59 closes |

Interface rulings (Foreman, technical readings of the approved rows; the owner may object):
- **S1-R1** (D-Q9): a bucket breaking both levels before any signal ends the day without a trade; once a signal exists, later buckets do not matter (D-Q14).
- **S1-R2** (D-Q11): "already beyond the stop / at or past the VWAP target" is tested on the entry bar's raw open (before slippage), against the VWAP of the previous 1-min row.
- **S1-R3** (D-Q15): risk per share uses the entry FILL (after slippage); "open gross notional" = entry notionals of positions entered earlier the same day and not yet exited at this entry time.
- **S1-R4** (D-Q22): the SSR diagnostic removes SHORT trades only (the SSR restricts short sales); longs are unaffected.
- **S1-R5** (D-Q68): the Lee-Ready comparison is reported per sample symbol-day as the signal (side, bucket) and the trade's R multiple under tick-rule vs Lee-Ready sides (order-flow frames rebuilt with `lee_ready_sides`, D-Q51 applying), without portfolio sizing; it does not decide PASS/FAIL.

- **S1-R6** `r_multiple` = signed per-share move before costs ÷ risk per share (reporting only).
- **S1-R7** "no trades in the window" (D-Q64) ⇔ sum of `n_trades` over 09:30–11:29 is 0 or missing → reason "no trades", checked before "opening range incomplete".
- **S1-R8** if the last regular minute has no OHLC, the close exit uses the last earlier row with OHLC (its `c`, its minute).
- **S1-R9** for the total-notional cap a position is open at a candidate's entry if its exit_time ≥ that entry_time (conservative).
- **S1-R10** shapes: `first_signal` → (signal dict {side, bucket, extreme, stop} or None, reason); `simulate_trade` → (trade dict {entry_time, entry_fill, exit_time, exit_fill, exit_reason, risk_per_share} or None, reason); skip reasons: "no trades", "opening range incomplete", "no breakout", "breakout without failure", "both sides", "no entry bar", "entry beyond stop", "entry at or past vwap", "zero shares", "excluded".
- **Output path** (technical): S1 order-flow files are written to `data/derived/s1/orderflow/` (D-Q44 layout) so the Phase 2 files in `data/derived/orderflow/` stay intact.

## Task cards

| Card | Task | Role | Needs |
|---|---|---|---|
| P4.1 | Tick download tool (code + offline tests, same safeguards as P3.1: budget guard, first-429 halt, resumable atomic cache, `--only`, threaded days) → blind verify → 3-day smoke run → full download (Foreman launch, in resumable chunks) → QA: every symbol-day's per-minute trade volume vs the cached 1-min bars (D-Q48 rule), coverage, missing days | worker → verifier → Foreman | D-Q62, D-Q63 |
| P4.2 | Lee-Ready sample file + quotes download for the 50 symbol-days (same tool, quotes mode) | worker → Foreman | D-Q68 |
| P4.3 | Copy the universe daily bars from orb-sip (read-only, manifest) | worker | D-Q67 |
| P4.4 | Order-flow build: run the Phase 2 engine over all ≈ 13,940 symbol-days → `data/derived/orderflow/` (D-Q44, D-Q50 masking) + QA (volume vs bars exact, counts of skipped symbol-days) | worker → Foreman | P4.1 |
| P4.5 | Tests FIRST for `ofl/s1_backtest.py`, from the spec only (opening range, breakout, failure signal, entry/skip rules, stop/target/EOD fills, one trade per day, sizing and the 4× caps, simultaneous signals, costs, equity, SSR diagnostic, Lee-Ready variant, causality) | test author (new or Phase 3 instance) | D-Q62–D-Q69 |
| P4.6 | `ofl/s1_backtest.py` until P4.5 passes unchanged | engine author (different instance) | P4.5 |
| P4.7 | Runner `tools/run_s1.py is|oos` with the Phase 3 freeze guards (clean tree incl. untracked code, HEAD + code hashes, OOS only after IS, never overwrite) | engine author | P4.6 |
| P4.8 | Blind verification of P4.1–P4.7 BEFORE any S1 P&L exists (no P&L on real data allowed) | verifier | P4.7 |
| P4.9 | Freeze commit; IS run (check only) | Foreman | P4.8 |
| P4.10 | OOS run ONCE from the same commit: main run, 2× stress, SSR-excluded diagnostic, Lee-Ready sample comparison, benchmark | Foreman | P4.9 |
| P4.11 | Blind verification of the runs (independent recomputation) | verifier | P4.10 |
| P4.12 | Report with the PASS/FAIL verdict | Foreman or worker | P4.11 |

## API budget and STOP rules (network steps only: P4.1 and P4.2)

- Trades (P4.1): measured 2.25 pages per symbol-day on 12 symbol-days → ≈ 28,000–31,000 requests. At 4 connections
  that is ≈ 7 h (Sunday rate) to ≈ 16 h (weekday rate). Hard caps 40,000 requests / 30 h cumulative (D-Q63), RAISED by D-Q70 to 65,000 requests / 60 h after the estimate from the cached bars came to ≈ 60,100. Actual: 60,273 requests, 8.8 h (6 invocations). Disk ≈ 3–4 GB raw
  (≈ 15 bytes per trade).
- Quotes (P4.2): ≈ 50 symbol-days × ≤ 10 pages → ≤ 500 requests; caps 1,000 / 60 min.
- STOP on any 401/403, the first 429, repeated 5xx; trades/quotes endpoints only; resumable; nothing else.

## Known limitations carried over (to be stated in the report)

- Universe from orb-sip (top-20 by 5-minute RVOL at 09:35), including its survivorship notes (D-Q7).
- Fills on 1-min bars: a stop and a target inside one bar → stop first (conservative, D-Q12). A stop-and-reverse
  inside a minute cannot be seen.
- Bar-based VWAP bias (D-Q49), small and documented in Phase 2.

## Exit criteria

P4.5 tests pass unchanged; full suite green; P4.8 and P4.11 blind verifications PASS (or notes resolved/accepted by
The owner); IS and OOS from one frozen commit; report with a PASS/FAIL verdict. A paper-trading plan (old Phase 5 idea) is
only possible after a PASS and needs a separate approval.
