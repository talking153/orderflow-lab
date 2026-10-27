# Expectations

## Goal

For each strategy separately (S1, S2): does it make money OUT-OF-SAMPLE, net of realistic costs? This is a
validation project, not a "make it profitable" project. A clean FAIL is a valid outcome.

## In-sample / out-of-sample (APPROVED — decisions.md D-Q2; role of the IS run: D-Q28, APPROVED — IS is a check only, OOS runs once)

- S1: in-sample 2024-01-02 → 2025-03-31, out-of-sample 2025-04-01 → latest available date. (Reason: the cached
  orb-sip Stocks-in-Play selection starts 2024-01-02.)
- S2: in-sample 2016-01-05 → 2020-05-29 (start moved from 2016-01-04 by D-Q36: no previous close available) (inside the Baltussen et al. sample, which ends May 2020), out-of-sample
  2020-06-01 → latest available date (unseen by the paper). ASSUMPTION: Alpaca SIP 1-min bars for SPY/QQQ exist
  from 2016; not verified yet (Phase 1 checks it).
- Only parameters from a grid fixed in decisions.md BEFORE the in-sample run may be chosen in-sample, with a
  selection rule fixed in advance. The out-of-sample period runs exactly once, with frozen parameters.

## Success criteria (APPROVED — decisions.md D-Q1)

Same set for S1 and S2, applied to the out-of-sample period, net of costs:
- Sharpe ratio >= 1.0
- Profit factor >= 1.2
- Max drawdown <= 20%
- At least 200 trades
- Positive result in each calendar year tested

## Kill criteria

FAIL if any approved criterion is missed out-of-sample. No parameter changes after seeing out-of-sample results.

## Benchmarks (APPROVED — decisions.md D-Q27)

Buy-and-hold SPY over the same period (both strategies); for S2 also the paper's "Always Long" benchmark
(long every day during the last 30 minutes).

## Phases (one at a time, each needs the owner's approval to start)

0. Setup + pre-registration: this folder, docs, every definition and threshold written down and approved. No code,
   no data fetching.
1. Data spike: copy reused code and cached data from orb-sip (read-only); measure one day of SPY trades (requests,
   time, MB); check the quotes endpoint on the Basic plan with a small sample; check SPY/QQQ 1-min history back to
   2016; measure tick-rule vs quote-rule agreement on a sample.
2. `orderflow_engine.py` + unit tests: trade classification, Bar_Delta, CVD, VWAP + bands, Absorption_Ratio on
   1-min and 5-min bars.
3. S2 backtest: price-only version on 1-min bars (no ticks needed); CVD-confirmed version only on dates with
   tick data. Costs. Report with PASS/FAIL.
4. S1: tick download for the chosen universe and window, backtest with in-sample / out-of-sample split, costs.
   Report with PASS/FAIL.
5. (Only if a strategy PASSES) Paper-trading plan — separate approval.
