# orderflow-lab

A Python research lab that tests two published-style intraday trading ideas on
US equities with tick-level order flow, realistic costs and a strict
in-sample / out-of-sample protocol. Both ideas fail out-of-sample, and the
project documents exactly why.

> **Research only.** There is no order-placement code. The Alpaca client is
> read-only market data: it issues GET requests only, to an exact URL
> allowlist, and refuses any other URL before touching the network. Nothing
> here is investment advice.

## What it does

The lab answers one question per strategy: **does it make money
out-of-sample, after realistic costs?** It is a validation project, not a
"make it profitable" project. A clean FAIL counts as a successful outcome.

| Strategy | Idea | Verdict (out-of-sample, net of costs) |
|---|---|---|
| **S1: order-flow failed breakout** | Fade 15-minute opening-range breakouts in the day's top-20 "Stocks in Play" when the breakout bar shows absorption or a CVD divergence and closes back inside the range; target the VWAP | **FAIL** |
| **S2: last-30-minutes momentum** | On SPY and QQQ, trade the last 30 minutes in the direction of the move from the previous close to 15:30 (Baltussen, Da, Lammers & Martens, 2021, *Journal of Financial Economics* 142) | **FAIL** (both pre-registered variants) |

The pipeline:

- downloads historical trades, quotes and 1-minute bars from Alpaca (SIP feed)
- classifies every trade as a buy or a sell
- builds order-flow bars (delta, CVD, VWAP bands, an absorption ratio)
- runs each strategy exactly once on data it was not designed on

## Method

### Pre-registration before any data

Every rule was written down and approved before the first backtest:

- success criteria, periods, costs and sizing
- every strategy threshold
- the trade-classification method
- how missing data and edge cases are handled

[docs/decisions.md](docs/decisions.md) holds 70 numbered decisions, each
with a date, a reason and its approval. Where the source paper or the
strategy description is silent, the gap is logged as an open question instead
of being filled silently. No backtest runs while a rule it uses is still open.

### One shot at the out-of-sample period

- **Success criteria, the same for both strategies, out-of-sample and net of
  costs:** Sharpe ≥ 1.0, profit factor ≥ 1.2, max drawdown ≤ 20%, at least
  200 trades, and a positive return in every calendar year.
- **No in-sample optimisation:** every parameter is fixed in advance, with no
  grid. The in-sample run is a check only.
- **The out-of-sample run happens once,** even if the in-sample check fails,
  and nothing is changed after seeing it.
- **The runners enforce this in code:**
  - they refuse to run on a dirty git tree;
  - they record the commit and the sha256 of the strategy code, the runner and
    the run config;
  - `oos` refuses unless the in-sample summary records the same commit and
    hashes;
  - a period's results directory can never be overwritten.

### Realistic costs and fills

- **Commission:** max($0.35, $0.0035 × shares) per order.
- **Regulatory fees:** SEC Section 31 and FINRA TAF on the sell leg, at the
  rate in force on each trade date. The fee table back to 2016 was built from
  the regulators' own notices.
- **Slippage:** 1 tick per side, with a 2-tick stress run.
- **Stops** fill at the worse of the stop and the bar's open. When one bar
  hits both stop and target, the stop counts first.
- **Calendar:** an NYSE calendar with early closes. Days with a missing bar
  are skipped and counted.

### Order flow from ticks

Trades are classified with the tick rule. A Lee-Ready (quote rule) check on a
fixed random sample of 50 symbol-days tests whether the classification choice
drives the result. The engine applies Alpaca's trade condition codes (odd
lots, corrections, auctions, volume-only prints) according to documented
rules. The tests were written first, from the specification only, by a
different author than the engine.

## Results

All numbers below were reproduced from the frozen code and the cached data.
A fresh run matched the original runs' summaries in every metric field.

### S2: last-30-minutes momentum (SPY + QQQ, $25,000, 1 tick)

Out-of-sample 2020-06-01 → 2026-10-26:

| | Trades | Total return | CAGR | Sharpe | Profit factor | Max DD | Positive years |
|---|---:|---:|---:|---:|---:|---:|---:|
| S2-base (sign of the move, every day) | 3,171 | −17.4% | −2.95% | −0.71 | 0.890 | 23.8% | 1 of 7 |
| S2-ATR (only moves ≥ 0.5 × ATR14%) | 1,450 | −14.8% | −2.46% | −0.88 | 0.802 | 15.3% | 2 of 7 |
| Always Long, last 30 min (benchmark) | 3,172 | −25.2% | | −1.03 | | 26.7% | |
| Buy-and-hold SPY (benchmark) | | +173.8% | | 1.03 | | 24.5% | |

**The failure is not just costs.** Out-of-sample gross P&L before costs is
already negative: −$1,600 for base and −$2,440 for ATR. In-sample
(2016-01-05 → 2020-05-29), base made a small gross profit (+$1,152) that
costs more than erased (−3.6% net). ATR returned +4.8%, short of every
threshold.

### S1: order-flow failed breakout (top-20 Stocks in Play, $25,000, 1% risk per trade, 1 tick)

| | Period | Symbol-days | Trades | Total return | Sharpe | Profit factor | Max DD |
|---|---|---:|---:|---:|---:|---:|---:|
| In-sample check | 2024-01-02 → 2025-03-31 | 6,240 | 1,139 | −80.7% | −3.59 | 0.784 | 83.4% |
| **Out-of-sample** | 2025-04-01 → 2026-10-12 | 7,700 | 1,466 | **−95.4%** | −5.06 | 0.668 | 95.4% |
| Out-of-sample, 2-tick stress | | | 1,474 | −99.1% | −8.07 | 0.556 | 99.1% |
| Buy-and-hold SPY, out-of-sample | | | | +41.0% | 1.45 | | 12.0% |

Out-of-sample, gross P&L before costs is −$18,944 and costs add $4,902.
Further detail:

- **Risk unit.** R is the planned risk per trade: entry to stop, about 1% of
  equity.
- **Per-trade result.** The mean net result is −0.20 R, against −0.13 R
  in-sample. The win rate is 33%.
- **Why the loss is so large.** The stops are tight, so one tick of slippage
  plus commission costs a meaningful fraction of R. At 1% risk per trade, a
  consistently negative R compounds to a near-total loss over about 1,500
  trades.
- **Every subgroup loses.** Both sides, every RVOL rank bucket and both years
  are negative.
- **The robustness checks change nothing.** Excluding short-sale-restricted
  entries does not change the picture. The Lee-Ready check gives the same
  conclusion as the tick rule.

Full write-ups:
[S2 report](reports/2026-10-29_phase3_s2.md) and
[S1 report](reports/2026-11-11_phase4_s1.md).

## Architecture

```text
Alpaca market data (read-only, allowlisted GET)
  -> tools/download_*.py      budgeted, resumable downloads into data/ (parquet)
  -> ofl/orderflow_engine.py  trade classification, Bar_Delta, CVD, VWAP bands, Absorption_Ratio
  -> tools/build_s1_orderflow.py  per-symbol-day 1-min / 5-min order-flow bars + input manifest
  -> ofl/s1_backtest.py, ofl/s2_backtest.py   pure strategy simulations
  -> tools/run_s1.py, tools/run_s2.py         pre-registration guards, one-shot IS / OOS runs
  -> data/<strategy>/results/<period>/summary.json + CSVs  ->  reports/
```

| Path | Contents |
|---|---|
| `ofl/` | Engine and library code: Alpaca client, NYSE calendar, costs, metrics, order-flow engine, parquet I/O, S1/S2 backtests |
| `tools/` | Download, build, validation and run scripts. Each one is a numbered task card with its own guards. |
| `spike/` | The Phase 1 data spike (endpoint checks, throughput and size measurements) |
| `tests/` | 873 `unittest` tests |
| `docs/` | Pre-registration: expectations, strategy specs, engine spec, phase plans, decisions log, data inventory |
| `docs/reference/` | NYSE calendar and fee tables with sources, the Lee-Ready sample, and the title and URL of every API doc and regulatory notice they were checked against (`sources.md`) |
| `reports/` | One report per phase, including both verdicts |

## How to run

Requires Python 3.10+ (developed on 3.10.11, Windows).

```powershell
git clone https://github.com/talking153/orderflow-lab.git
cd orderflow-lab
py -3.10 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m unittest discover -s tests
```

The test suite needs no data and no API keys. Without the cached data, one
test, which compares a pinned sample against the real universe files, is
skipped.

Market data is not in the repository. To rebuild S2 from scratch you need
your own Alpaca account; the free Basic plan with SIP history is enough. Put
the keys in a `.env` file in the project root:

```text
ALPACA_API_KEY=...
ALPACA_SECRET_KEY=...
```

```powershell
.venv\Scripts\python.exe -B tools\download_s2_bars.py plan --brief   # offline: request list and estimate, writes nothing
.venv\Scripts\python.exe -B tools\download_s2_bars.py run            # the only network step (capped requests and time)
.venv\Scripts\python.exe -B tools\download_s2_bars.py qa
.venv\Scripts\python.exe -B tools\run_s2.py is
.venv\Scripts\python.exe -B tools\run_s2.py oos
```

A new download freezes a later end date, so its out-of-sample period, and
therefore its numbers, will extend past the ones above.

S1 also needs a daily "Stocks in Play" universe file that came from a separate
earlier project and is not part of this repository (see
[docs/data_inventory.md](docs/data_inventory.md)). The S1 tools are included
for review, but the S1 run cannot be reproduced from this repository alone.

## Engineering decisions

- **Decide first, look later.** Every threshold, period and edge case is
  written down and approved before the data that would test it is touched.
- **Guards in code, not in good intentions.** The runners check the git state
  and file hashes, refuse a second out-of-sample run, and write results
  atomically: a failed run leaves neither a partial period nor an empty
  directory.
- **Tests before the engine.** The order-flow tests were written from the
  specification by one author, and the engine was then written by another to
  pass them unchanged.
- **Independent verification.** Each phase ends with a blind check by a
  reviewer who sees only the task and the result, never the author's
  reasoning.
- **Pure functions.** The engine and backtests do no I/O and no network, so
  they are deterministic and easy to test.
- **Hard network limits.** Downloads have cumulative request and time budgets
  that can be lowered but never raised from the command line. They stop on the
  first rate-limit response, and the API keys are scrubbed from every log and
  exception.
- **Honest limits.** Survivorship bias in the S1 universe, the bar-VWAP
  approximation and short-borrow assumptions are stated in the reports rather
  than hidden.
- **LF line endings on every OS.** The runners pin sha256 hashes of source
  files, so `.gitattributes` forces LF checkouts.

## License

Released under the [MIT License](LICENSE). Copyright (c) 2026 Tal Hasdai.
