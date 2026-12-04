# orderflow-lab

## Project

orderflow-lab is a quantitative research lab for intraday order flow and intraday momentum.
It reuses the Alpaca market-data infrastructure built in orb-sip (trades, quotes,
1-min bars), but it is a separate project. The ORB strategy from orb-sip is frozen.

Two research hypotheses, each tested with a clear market mechanism and full, realistic costs:
- **S1 — Order Flow Failed Breakout:** fade 15-min opening-range breakouts that show absorption or CVD divergence,
  back toward the daily VWAP. Spec: `docs/strategy_s1_failed_breakout.md`.
- **S2 — End-of-day market intraday momentum** on SPY and QQQ (Baltussen, Da, Lammers & Martens, 2021, JFE 142,
  377–403: the return from the previous close to 30 minutes before the close predicts the last 30 minutes).
  Spec: `docs/strategy_s2_last30.md`.

## Goal

Answer, with evidence and for each strategy separately: does it make money OUT-OF-SAMPLE, after realistic
costs? This is a validation project, not a "make it profitable" project.

## Mindset

Be skeptical. The job is to find out if it FAILS. A clean FAIL is a successful outcome. Never tune parameters to
rescue a bad result. Anything chosen on in-sample data must use a rule fixed BEFORE the in-sample run; the
out-of-sample period runs once.

## Isolation from orb-sip (approved by the owner, 2026-10-19)

- Never write, edit, delete, move or commit anything under `C:\path\to\Projects\orb-sip` (code, data, docs,
  git). The owner is still using it. It may only be READ, to copy code and cached data into this project.
- Reused code is COPIED into this project, never imported from orb-sip.
- Do not copy orb-sip's `.env`. The owner creates `orderflow-lab/.env` personally.

## Data

Alpaca Market Data, Basic (free) plan, `feed=sip`, historical only (`end` at least 15 minutes old). Verify every
endpoint, parameter and rate limit against the official Alpaca docs before using it. Cache everything locally under
`data/`. Raw trades/quotes are large (≈100 bytes per trade; SPY ≈ 620k trades/day median): aggregate to bars while
downloading and do not keep full raw ticks unless a decision row says so.
Inventory of what orb-sip already has, and request/time estimates: `docs/data_inventory.md`.

## Known risks to watch

Look-ahead bias (only data available at decision time), survivorship bias (document it where the universe cannot
include delisted stocks), unrealistic fills (bar-level ambiguity, stops through gaps, auctions), missing costs,
trade-classification error (tick rule vs quote rule), and in-sample overfitting of thresholds.

## Automation

Research only. No live orders, no paper orders, no order-placement code in this project until the owner explicitly
approves a later phase (decisions.md D-Q23, approved 2026-10-19).

## Expectations

Full text: `docs/expectations.md` (goal, success and kill criteria, phases). Success criteria approved 2026-10-19
(`docs/decisions.md` D-Q1). No backtest runs while any rule it uses is still OPEN.

## Rules

- Never assume. If something is unclear, STOP and ask the owner. Mark any unverified statement as "ASSUMPTION:".
- Phase 0 scope rule: no code and no data fetching in Phase 0.
- Scripts may read the Alpaca keys from `orderflow-lab/.env` in-process; never print, log, copy or commit `.env` or
  its values.
- Never tune parameters to rescue a bad result.
- Anything the paper or the owner's spec does not specify goes to `docs/decisions.md` as an open question — never fill
  gaps silently.
- Each phase needs the owner's approval to start.

## Workflow (fable-foreman)

- Foreman: plan, split into task cards, assign, verify. Does not write code.
- foreman-scout: read-only exploration.
- foreman-worker: executes exactly one task card end to end, reports success/fail/needs-clarification.
- foreman-verifier: gets the original task + result only (not the worker's reasoning), assumes broken until proven
  otherwise.
- Log every task and result in `foreman/ledger.md` (local only, git-ignored), including which role performed each step.

## File map

- `CLAUDE.md` — project context, rules, workflow, file map
- `docs/expectations.md` — goal, success and kill criteria, phases
- `docs/strategy_s1_failed_breakout.md` — S1 spec: the owner's text verbatim + structured rules with OPEN items
- `docs/strategy_s2_last30.md` — S2 spec: the owner's text verbatim + what the paper says (verified) + OPEN items
- `docs/orderflow_engine_spec.md` — definitions for trade classification, Bar_Delta, CVD, VWAP bands, Absorption_Ratio
- `docs/phase1_plan.md` — Phase 1 (data spike) plan, task cards, budget, STOP rules
- `docs/data_inventory.md` — cached orb-sip data, gaps, measured request estimates
- `docs/decisions.md` — format: decision | date | reason | approved by (OPEN until the owner decides)
- `docs/reference/sources.md` — papers and docs, with what was verified and how
- `data/` — cached market data, parquet — gitignored
- `reports/` — reports, YYYY-MM-DD_<name>.md
- `foreman/ledger.md` — local log of every task and result, with roles (git-ignored, not published)
- `.gitignore` — .env, data/, .venv/, foreman/, caches and build output
