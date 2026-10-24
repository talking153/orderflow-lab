# Copied from orb-sip orb/metrics.py (working tree, 2026-10-19), sha256 ca9b60bbb5e9
"""Performance metrics and the PASS/FAIL verdict (docs/phase3_design.md section 5, docs/expectations.md).

Inputs are the engine's `daily` frame (date, E_open, day_pnl, E_close) and `trades` frame (date, side,
net_pnl). The metrics are pure functions; nothing here changes a rule or a parameter.

  Sharpe        mean / std (ddof = 1) of daily returns (day_pnl / E_open) over ALL selection days, zero-trade
                days included, times sqrt(252); risk-free rate 0.
  Max drawdown  on the daily E_close series including the starting equity.
  Profit factor sum of positive net trade P&L / |sum of negative net trade P&L|.
  CAGR          calendar time from the first selection day's open to the last day's close.
                ASSUMPTION: years = ((last_day - first_day).days + 1) / 365.25.
"""
import math
from datetime import date

import numpy as np
import pandas as pd

TRADING_DAYS = 252
YEAR_DAYS = 365.25
CRITERIA = {"sharpe_min": 1.0, "profit_factor_min": 1.2, "max_drawdown_max": 0.20, "min_trades": 200}


def sharpe(daily_returns):
    r = np.asarray(list(daily_returns), dtype=float)
    if len(r) < 2:
        return math.nan
    sd = r.std(ddof=1)
    if not sd > 0:
        return math.nan
    return float(r.mean() / sd * math.sqrt(TRADING_DAYS))


def max_drawdown(equity):
    """Largest peak-to-trough fall as a fraction of the peak. `equity` includes the starting value."""
    e = np.asarray(list(equity), dtype=float)
    if len(e) == 0:
        return math.nan
    peak = np.maximum.accumulate(e)
    return float(((peak - e) / peak).max())


def profit_factor(pnls):
    p = np.asarray(list(pnls), dtype=float)
    if len(p) == 0:
        return math.nan
    gain = p[p > 0].sum()
    loss = -p[p < 0].sum()
    if loss == 0:
        return math.inf if gain > 0 else math.nan
    return float(gain / loss)


def win_rate(pnls):
    p = np.asarray(list(pnls), dtype=float)
    return float((p > 0).mean()) if len(p) else math.nan


def avg_win(pnls):
    p = np.asarray(list(pnls), dtype=float)
    w = p[p > 0]
    return float(w.mean()) if len(w) else math.nan


def avg_loss(pnls):
    p = np.asarray(list(pnls), dtype=float)
    lo = p[p < 0]
    return float(lo.mean()) if len(lo) else math.nan


def total_return(start_equity, end_equity):
    return float(end_equity / start_equity - 1.0)


def cagr(start_equity, end_equity, first_day, last_day):
    days = (pd.Timestamp(last_day) - pd.Timestamp(first_day)).days + 1
    years = days / YEAR_DAYS
    return float((end_equity / start_equity) ** (1.0 / years) - 1.0)


def _daily_returns(daily):
    return daily["day_pnl"].astype(float) / daily["E_open"].astype(float)


def _year_of(series):
    return pd.to_datetime(series).dt.year


def _side_block(t):
    p = t["net_pnl"]
    return {"trades": int(len(t)), "net_pnl": float(p.sum()), "profit_factor": profit_factor(p),
            "win_rate": win_rate(p)}


def compute_metrics(daily, trades):
    daily = daily.sort_values("date").reset_index(drop=True)
    start_equity = float(daily["E_open"].iloc[0])
    end_equity = float(daily["E_close"].iloc[-1])
    first_day, last_day = daily["date"].iloc[0], daily["date"].iloc[-1]
    pnl = trades["net_pnl"].astype(float)
    equity = [start_equity] + list(daily["E_close"].astype(float))

    by_year = {}
    years = _year_of(daily["date"])
    tyears = _year_of(trades["date"]) if len(trades) else pd.Series([], dtype=int)
    for y in sorted(years.unique()):
        d = daily[years == y]
        by_year[str(int(y))] = {
            "return": float(d["E_close"].iloc[-1] / d["E_open"].iloc[0] - 1.0),
            "trades": int((tyears == y).sum()),
            "sharpe": sharpe(_daily_returns(d)),
        }
    by_side = {}
    for side in ("long", "short"):
        by_side[side] = _side_block(trades[trades["side"] == side]) if len(trades) else \
            {"trades": 0, "net_pnl": 0.0, "profit_factor": math.nan, "win_rate": math.nan}

    return {
        "start_equity": start_equity,
        "end_equity": end_equity,
        "first_day": str(pd.Timestamp(first_day).date()),
        "last_day": str(pd.Timestamp(last_day).date()),
        "n_days": int(len(daily)),
        "n_trades": int(len(trades)),
        "total_return": total_return(start_equity, end_equity),
        "cagr": cagr(start_equity, end_equity, first_day, last_day),
        "sharpe": sharpe(_daily_returns(daily)),
        "max_drawdown": max_drawdown(equity),
        "profit_factor": profit_factor(pnl),
        "win_rate": win_rate(pnl),
        "avg_win": avg_win(pnl),
        "avg_loss": avg_loss(pnl),
        "by_year": by_year,
        "by_side": by_side,
    }


def monthly_returns(daily):
    """Year x month table of returns: month-end E_close over the previous month-end E_close
    (the starting equity for the first month). NaN where the month has no selection day."""
    d = daily.sort_values("date").reset_index(drop=True).copy()
    ts = pd.to_datetime(d["date"])
    d["y"], d["m"] = ts.dt.year, ts.dt.month
    rows = {}
    prev = float(d["E_open"].iloc[0])
    for (y, m), g in d.groupby(["y", "m"], sort=True):
        end = float(g["E_close"].iloc[-1])
        rows.setdefault(int(y), {})[int(m)] = end / prev - 1.0
        prev = end
    table = pd.DataFrame.from_dict(rows, orient="index").reindex(columns=range(1, 13)).sort_index()
    table.index.name = "year"
    return table


def _check(value, ok):
    return {"value": value, "pass": bool(ok)}


def evaluate_criteria(m):
    """PASS only if every docs/expectations.md criterion is met; any NaN metric counts as a miss."""
    def num(x):
        return x is not None and not (isinstance(x, float) and math.isnan(x))

    sh, pf, dd, n = m["sharpe"], m["profit_factor"], m["max_drawdown"], m["n_trades"]
    year_returns = {y: v["return"] for y, v in m["by_year"].items()}
    out = {
        "sharpe": dict(_check(sh, num(sh) and sh >= CRITERIA["sharpe_min"]), threshold=">= 1.0"),
        "profit_factor": dict(_check(pf, num(pf) and pf >= CRITERIA["profit_factor_min"]), threshold=">= 1.2"),
        "max_drawdown": dict(_check(dd, num(dd) and dd <= CRITERIA["max_drawdown_max"]), threshold="<= 20 %"),
        "n_trades": dict(_check(n, n >= CRITERIA["min_trades"]), threshold=">= 200"),
        "positive_each_year": dict(_check(year_returns, bool(year_returns) and all(
            num(v) and v > 0 for v in year_returns.values())), threshold="> 0 in every calendar year"),
    }
    out["pass"] = all(v["pass"] for v in out.values())
    out["verdict"] = "PASS" if out["pass"] else "FAIL"
    return out


def to_jsonable(x):
    """Recursively make a metrics structure JSON-safe: NaN -> None, +/-inf -> 'inf' / '-inf', numpy -> python."""
    if isinstance(x, dict):
        return {str(k): to_jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [to_jsonable(v) for v in x]
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (np.bool_,)):
        return bool(x)
    if isinstance(x, (float, np.floating)):
        x = float(x)
        if math.isnan(x):
            return None
        if math.isinf(x):
            return "inf" if x > 0 else "-inf"
        return x
    return x
