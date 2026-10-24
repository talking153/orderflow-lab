# S1 — Order Flow Failed Breakout (Absorption & Liquidity Sweep)

## The owner's spec (verbatim, 2026-10-19)

> אסטרטגיה 1 — Order Flow Failed Breakout (Absorption & Liquidity Sweep):
> במקום לקנות פריצות של טווח הפתיחה (15 דקות ראשונות) שנכשלות בגלל ציד נזילות:
>
> * זהה מתי המחיר פורץ את ה-High או ה-Low של ה-15 דקות הראשונות.
> * בדוק האם בנקודת הפריצה מתרחשת בלימה (Absorption) או סטייה ב-CVD (המחיר עושה שיא חדש אך ה-Delta חלש/שלילי, והנר נסגר חזרה בתוך טווח הפתיחה).
> * כניסה בכיוון ההפוך (Fade) חזרה לכיוון ה-VWAP היומי, עם סטופ מעבר לשיא/שפל של הסוויפ.

No academic paper backs S1; it is the owner's hypothesis. All rules were approved on 2026-10-19; the exact,
binding wording is in `decisions.md` (D-Q6 … D-Q15, D-Q22).

## Structured rules (all approved 2026-10-19; decisions.md holds the exact rule text)

| # | Rule | Status |
|---|---|---|
| 1 | Universe: which stocks, chosen with data available before the opening range ends (09:45 ET) | APPROVED D-Q7: orb-sip's cached daily top-20 Stocks in Play, selected at 09:35 from the 5-min RVOL, so it is known before 09:45 |
| 2 | Opening range = high and low of 09:30:00–09:44:59 ET (first 15 one-minute bars) | The owner's spec says "first 15 minutes"; exact bar boundaries APPROVED D-Q9 (rule text in decisions.md) |
| 3 | Breakout event: first bar after 09:45 whose high > OR high (upside sweep) or low < OR low (downside sweep). Bar size (1-min or 5-min)? Wick or close beyond the level? | APPROVED D-Q9 (rule text in decisions.md) |
| 4 | Failure signal at the breakout bar: (a) absorption (Absorption_Ratio above a threshold), OR (b) CVD divergence (new high with weak/negative Bar_Delta), AND the bar closes back inside the opening range. Is "and closes back inside" required for (a) too? Thresholds? | APPROVED D-Q10 (rule text in decisions.md) |
| 5 | Entry: opposite direction (fade). Entry time and price (next bar open?) | APPROVED D-Q11 (rule text in decisions.md) |
| 6 | Stop: beyond the sweep's extreme (high of the upside sweep / low of the downside sweep), by how much (1 tick?) | APPROVED D-Q12 (rule text in decisions.md) |
| 7 | Target / exit: daily VWAP (at signal time or live?), time stop, end-of-day exit time | APPROVED D-Q13 (rule text in decisions.md) |
| 8 | Trades per symbol per day, both directions allowed, re-entry after a stop | APPROVED D-Q14 (rule text in decisions.md) |
| 9 | Position sizing, capital, leverage cap, simultaneous trades | APPROVED D-Q15 (rule text in decisions.md) |
| 10 | Short side: borrow availability, SSR (a fade of an upside sweep is a short) | APPROVED D-Q22 (rule text in decisions.md) |
| 11 | Costs and slippage | APPROVED D-Q21 |
| 12 | Tick data window (CVD "from session start" needs trades from 09:30) | APPROVED D-Q8 (rule text in decisions.md) |

## Look-ahead notes

- The universe, opening range, CVD and VWAP at a decision time may use only trades and bars that ended before that
  time.
- A 1-min bar's high, low and close are only known when the bar ends. A signal on bar t can fill no earlier than
  the start of bar t+1 (unless a decision row says otherwise).
