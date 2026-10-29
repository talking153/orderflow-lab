# Phase 3 plan — S2 backtest (APPROVED by the owner 2026-10-27, incl. D-Q52–D-Q58)

Written by the Foreman, 2026-10-27. Nothing here runs until the owner approves Phase 3 and the open rows D-Q52–D-Q58.

## Goal

Answer, with a pre-registered test, whether the last-30-minutes momentum strategy on SPY and QQQ (Baltussen et al.,
2021) makes money **out-of-sample (2020-06-01 → END), net of realistic costs**. Two hypotheses, each with its own
PASS/FAIL verdict (D-Q17): **S2-base** (the paper's rule: trade the sign of the move every day) and **S2-ATR** (trade
only when the move is ≥ 0.5 × ATR14%). A clean FAIL is a valid result. No parameter changes after seeing any result.

**Out of scope:** S2-CVD (postponed, D-Q37); S1; any tick download; any order or paper-trading code (D-Q23).

## Binding rules already approved (decisions.md has the exact wording)

| Rule | Row |
|---|---|
| Success criteria on OOS, net of costs: Sharpe ≥ 1.0, PF ≥ 1.2, max DD ≤ 20 %, ≥ 200 trades, positive every calendar year | D-Q1 |
| IS 2016-01-05 → 2020-05-29 (a check only); OOS 2020-06-01 → END, run once; no grid | D-Q2, D-Q36, D-Q28 |
| Start price = previous day's close (paper Eq. 2) | D-Q16 |
| S2-base: sign of r_ROD; S2-ATR: \|r_ROD\| ≥ 0.5 × ATR14%, ATR14% = SMA over the previous 14 sessions of (true range ÷ previous close) | D-Q17 |
| Prices: previous close = day t−1's 15:59 bar close; signal = 15:29 bar close; entry = 15:30 bar open ± 1 tick; exit = 15:59 bar close ∓ 1 tick; no closing auction | D-Q18 |
| Skip early-close days and the day after | D-Q19 |
| One SPY+QQQ portfolio, $25,000, 50 % of start-of-day equity per instrument with a signal, whole shares, no leverage; verdict on the portfolio, each instrument also reported | D-Q20 |
| Costs: max($0.35, $0.0035 × shares) per order + SEC Section 31 + FINRA TAF on the sell leg; 1 tick slippage per side; a 2× slippage stress run alongside | D-Q21, D-Q30 |
| Benchmarks: buy-and-hold SPY; the paper's Always Long in the last 30 minutes | D-Q27 |
| Research only, no order code | D-Q23 |

## Decisions for this phase (approved 2026-10-27 as written; binding text in decisions.md)

| Row | Gap | PROPOSED |
|---|---|---|
| D-Q52 | **Dividends in r_ROD.** On an ex-dividend day the raw previous close still includes the dividend, so r_ROD is pushed down by ≈ the dividend (SPY/QQQ pay quarterly, ≈ 0.2–0.5 %), which can flip small positive moves to "short" | Download the bars twice: `adjustment=raw` (fills, sizing, P&L) and `adjustment=all` (r_ROD and ATR only). The ratio between two consecutive days in the adjusted series removes only that day's dividend gap and uses no later information (the dividend is announced before the ex-date). Neither ETF has a split in 2016–2026 (to be confirmed in P3.1) |
| D-Q53 | **ATR source and edges** | Daily OHLC built from the regular-session 1-min bars of the adjusted series (high = max h 09:30–15:59, low = min l, close = 15:59 close; on early-close days up to 12:59); true range = max(H − L, \|H − C₋₁\|, \|L − C₋₁\|); ATR14% uses the 14 sessions before day t, including early-close sessions. S2-ATR trades only from the first day with 14 earlier sessions in the data (≈ 2016-01-25); S2-base from 2016-01-05 |
| D-Q54 | **Missing bars / halts** | If any bar S2 needs is missing for an instrument on a day (day t−1's 15:59, day t's 15:29, 15:30 or 15:59), that instrument does not trade that day (no fill is invented); every such day is counted and listed in the report. A day with a market-wide halt in the last 30 minutes is handled by the same rule |
| D-Q55 | **Sizing price and equity** | shares = floor(0.5 × start-of-day equity ÷ the 15:29 close, the signal price), because the fill price is not known when the order is sized; start-of-day equity = the previous day's closing equity; a fill above the signal price can push the exposure a little over 50 %: allowed and reported (max excess) |
| D-Q56 | **Metric details for S2** | (a) IS and OOS are separate runs, each starting at $25,000 (the OOS verdict does not depend on the IS path). (b) Daily returns over every trading day of the period (no-trade days = 0) → Sharpe × √252, rf = 0 (as `ofl/metrics.py`). (c) One trade = one instrument-day round trip; PF over trade net P&L. (d) Max DD on daily closing equity incl. the start. (e) "Every calendar year" = every calendar year with at least one OOS day, incl. the partial 2020 (Jun–Dec) and partial final year |
| D-Q57 | **Benchmark details** | Buy-and-hold SPY: total return from the `adjustment=all` series, close to close over the same period, no costs, 1×. Always Long: SPY and QQQ 50/50 long every eligible day 15:30 → 15:59 with the SAME fills and cost model as S2. Both reported, neither judged |
| D-Q58 | **Short side and END date** | Shorts in SPY/QQQ: no borrow fee and no short-sale-restriction check in the main run (ASSUMPTION, written in the report); the report counts the short days on which the SSR would have been active (price ≤ 0.9 × previous close before 15:30). END = the last NYSE trading day before the download date, frozen in a run_config file at download time and never changed |

## Backtester API contract (Foreman, 2026-10-27; technical interface for P3.2 and P3.3 — not a strategy rule)

Module `ofl/s2_backtest.py`, pure functions (pandas/numpy; uses `ofl.costs`, `ofl.metrics`, `ofl.calendar_nyse`),
no I/O, no network. Inputs are bars in the cached format (`symbol, t_ns, o, h, l, c, v, n, vw`), one frame per
adjustment (`raw`, `all`), any extended-hours bars included.

| Function | Contract |
|---|---|
| `session_table(bars_raw, bars_all, symbol, start, end)` | One row per NYSE trading day in [start, end] (ofl.calendar_nyse) with: `date`, `early_close`, `after_early_close`; raw `c1529`, `o1530`, `c1559` (the D-Q18 prices; on early-close days NaN — not traded, D-Q19); adjusted `prev_close_adj` (day t−1's last regular-session close, D-Q16/D-Q52), `c1529_adj`; adjusted regular-session daily `h_adj`, `l_adj`, `c_adj` (D-Q53, 09:30–15:59 or –12:59); `missing` (list of the D-Q54 bars absent). The first row of the data has no previous close |
| `atr14_pct(table)` | Series aligned to `table`: SMA over the 14 sessions BEFORE each row of TR ÷ previous close, TR = max(H−L, \|H−C₋₁\|, \|L−C₋₁\|) on the adjusted daily OHLC (D-Q53); NaN until 14 earlier sessions with a TR exist |
| `signal(table, hypothesis)` | `hypothesis` ∈ {"base", "atr"}: per row `r_rod` per D-Q60 ERRATUM (adjusted ratio c1529_adj ÷ prev_close_adj − 1 on ex-dividend days, i.e. |f_t ÷ f_t−1 − 1| > 0.0005; raw ratio c1529 ÷ prev_close_raw − 1 on all other days), `ex_dividend` (R11), and `side` ∈ {+1, −1, 0}: 0 on early-close days, days after an early close (D-Q19), days with any D-Q54 bar missing, days without r_rod; "atr": also 0 when \|r_rod\| < 0.5 × atr14_pct or atr14_pct is NaN (D-Q17); plus a `reason` column for every 0. r_rod exactly 0: see D-Q59 |
| `run(tables, hypothesis, start, end, capital=25000.0, slippage_ticks=1, version="b")` | `tables` = {"SPY": table, "QQQ": table}. Every trading day in [start, end] is a row of `daily` (date, E_open, day_pnl, E_close; E_open = previous E_close, first = capital). Per instrument with side ≠ 0: shares = floor(0.5 × E_open ÷ c1529) (D-Q55); entry = o1530 + side × slippage_ticks × $0.01; exit = c1559 − side × slippage_ticks × $0.01; gross = side × shares × (exit − entry); costs = ofl.costs.trade_costs("long"/"short", shares, entry, exit, date, version) (D-Q30); net = gross − sum(costs). `trades` rows: date, symbol, side ("long"/"short"), shares, entry_fill, exit_fill, gross_pnl, commission, sec_fee, taf_fee, net_pnl, exposure (shares × entry ÷ E_open). Returns (daily, trades, skipped) where skipped lists every (date, symbol, reason) with side 0. Output feeds ofl.metrics.compute_metrics / evaluate_criteria unchanged (D-Q56) |
| `benchmarks(tables, start, end, capital=25000.0)` | Buy-and-hold SPY from the adjusted 15:59 closes (D-Q57: first day's c_adj → last day's c_adj, no costs) as a daily equity series; Always Long = `run` with every eligible day forced long for both instruments (same fills and costs) |
| `ssr_short_days(tables, trades)` | Count and list the short trades on days when the instrument's raw price was ≤ 0.9 × the previous raw 15:59 close at any regular-session bar before 15:30 (D-Q58, information only) |

Foreman interface rulings from the tests-first round (2026-10-27; technical, not strategy rules):
R1 `tables` may contain sessions before `start`; the first row in [start, end] takes its previous close and ATR history
from them. R2 On an early-close day and the day after one, the D-Q19 reason takes precedence and `missing` is not
evaluated. R3 A D-Q54 bar missing in either series counts as missing (listed once). R4 0 shares → no trade, reason
"zero shares". R5 Always Long uses S2-base's eligibility with the sign forced long. R6 Shapes: `skipped` =
DataFrame(date, symbol, reason); `benchmarks` → {"buy_hold_spy": DataFrame(date, E_close), "always_long": (daily, trades,
skipped)}; `ssr_short_days` → DataFrame(date, symbol, min_price_before_1530, prev_close_raw); `session_table` adds raw
`min_l_before_1530` and `prev_close_raw`. R7 Reason strings: "early close", "after early close", "missing bar",
"no previous close", "below atr threshold", "atr not available", "zero move" (D-Q59), "zero shares"; `missing` entries:
"prev_1559", "t_1529", "t_1530", "t_1559". R8 "no previous close" only when no earlier session exists in the data; an earlier
session whose 15:59 bar is absent in either series gives "missing bar" with "prev_1559".
R9 "zero move" (D-Q59) takes precedence over the ATR reasons ("below atr threshold", "atr not available").
R11 `signal` returns a boolean `ex_dividend` column (D-Q60).
R10 (clarifies R5) Always Long applies only the eligibility rules (D-Q19, D-Q54, zero shares); D-Q59 "zero move" is a
sign rule, so Always Long trades zero-move days.

Causality: nothing after the 15:29 bar of day t (except the 15:30 open and 15:59 close used as fills) may influence
day t's signal or size; ATR uses sessions before t only.

## Task cards

| Card | Task | Role | Write set | Needs |
|---|---|---|---|---|
| P3.1 | Download SPY + QQQ 1-min bars 2016-01-04 → END, `adjustment=raw` and `adjustment=all`, via `ofl/alpaca_client.py` only (bars endpoint, feed=sip forced). Monthly multi-symbol range requests, resumable, atomic, raw responses kept. Freeze END in `data/s2/run_config.json`. Data QA: sessions per year vs the calendar, missing minutes, the bars D-Q54 needs, splits check, and the 2023-12 → END daily closes vs `data/orbsip/daily` | foreman-worker (code) → Foreman (launch) | `tools/download_s2_bars.py`, `data/s2/` | D-Q52, D-Q58 |
| P3.2 | Tests FIRST for the backtester, from the spec only: signal (r_ROD), the ATR rule incl. its first day, skip rules (early close, day after, missing bars), sizing, fills ± 1 tick, costs incl. the $0.35 minimum and SEC/TAF on the sell leg (long and short), equity path, metrics wiring, benchmarks, and causality (no input after 15:29 on day t reaches the signal; ATR uses days before t only) | foreman-worker (sonnet, new instance) | `tests/test_s2_backtest.py` | D-Q52–D-Q58 |
| P3.3 | Backtester `ofl/s2_backtest.py` (pure; uses `ofl/costs.py`, `ofl/metrics.py`, `ofl/calendar_nyse.py`) until P3.2 passes unchanged | foreman-worker (sonnet, a different instance) | `ofl/s2_backtest.py` | P3.2 |
| P3.4 | Blind verification of P3.1–P3.3 BEFORE any result is computed | foreman-verifier | — | P3.3 |
| P3.5 | Freeze: commit the code; record the commit hash. IS run (check only) for S2-base and S2-ATR | Foreman (launch only) | `data/s2/results/` | P3.4 |
| P3.6 | OOS run ONCE with the same commit: both hypotheses, 1× and 2× slippage, benchmarks, per-instrument and per-year breakdowns | Foreman (launch only) | `data/s2/results/` | P3.5 |
| P3.7 | Blind verification of the runs: independent recomputation of a random sample of days (seed fixed in the card) and of every metric | foreman-verifier | — | P3.6 |
| P3.8 | Report `reports/YYYY-MM-DD_phase3_s2.md`: PASS/FAIL per hypothesis on D-Q1, the multiple-testing caveat (two hypotheses), IS vs OOS, costs share, the 2× stress, benchmarks, skipped days, SSR count, limitations | foreman-worker (sonnet) | `reports/` | P3.7 |

## API budget and STOP rules (P3.1 only — the only network step)

- Estimate: bars come back with extended hours (about 04:00–20:00), so ≈ 800 bars per symbol-day × 2 symbols ×
  ≈ 2,709 days ≈ 4.3 M bars per adjustment ≈ 435 pages × 2 adjustments ≈ 870 requests; at the measured 1.29 s per
  bars page ≈ 19 minutes sequential.
- Hard caps in the tool: 1,200 requests and 45 minutes; STOP on any 401/403, on any 429, and on repeated 5xx; resumable
  without re-fetching finished months. Bars endpoint only.

## Exit criteria

P3.2 tests pass unchanged; full suite green; P3.4 and P3.7 blind verifications PASS (or notes resolved/accepted by
The owner); IS and OOS runs from one frozen commit; report with a PASS/FAIL verdict per hypothesis. Phase 4 (S1) needs a
separate approval.
