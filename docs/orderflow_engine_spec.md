# orderflow_engine — definitions (Phase 2 target)

## The owner's spec (verbatim, 2026-10-19)

> שלב 1: בניית מחשבון Order Flow (`orderflow_engine.py`)
> מתוך נתוני ה-Trades וה-Quotes (או נרות דקה + טיקים של Alpaca):
>
> 1. סיווג עסקאות (Tick Rule / Quote Rule):
>    * עסקה שבוצעה ב-Ask ומעלה (או בטיק עולה אם אין Quote) = Buy Volume (+Delta).
>    * עסקה שבוצעה ב-Bid ומטה (או בטיק יורד) = Sell Volume (-Delta).
> 2. אגרגציה לנרות של דקה ו-5 דקות עם המדדים הבאים:
>    * `Bar_Delta` (Buy Volume פחות Sell Volume).
>    * `CVD` (Cumulative Volume Delta מתחילת יום המסחר).
>    * `VWAP` תוך-יומי ורצועות סטיית תקן שלו.
>    * יחס בלימה (`Absorption_Ratio`): נפח דלתא חריג ביחס לטווח תנועת המחיר של הנר (נפח אגרסיבי גבוה מאוד אך גוף נר קטן / פתיל דחייה ארוך).

All items below were approved on 2026-10-19 (D-Q3 … D-Q6); decisions.md holds the binding wording.

## 1. Trade classification (APPROVED D-Q3 — the PROPOSED items below were accepted)

- Quote rule (when a quote is available): price >= ask → buy; price <= bid → sell. The owner's spec does not say what
  happens to a trade strictly between bid and ask. PROPOSED: fall back to the tick rule (Lee-Ready style).
- Tick rule (no quote): price > previous trade price → buy; price < previous → sell. The owner's spec does not say what
  happens on an unchanged price (zero tick). PROPOSED: carry the last non-zero direction forward ("zero-uptick" /
  "zero-downtick"); the first trade of the day with no prior direction is unclassified (delta 0).
- Trades to include (APPROVED D-Q3): cancelled/corrected trades (Alpaca `u` field), opening/closing auction prints,
  odd lots, out-of-sequence and other condition codes. PROPOSED: drop cancelled/corrected; count auction prints
  in volume but give them delta 0; follow Alpaca's documented condition table for which prints update the bars.
- Feasibility: the quote rule over full days is likely too expensive on the Basic plan (see data_inventory.md).
  PROPOSED: tick rule for all research; quote rule only on a calibration sample, to report the share of trades
  where the two rules agree.

**Superseding decisions (2026-10-24, after the Phase 1 spike; binding wording in decisions.md):**
- D-Q32: where a quote rule is used, it is textbook Lee-Ready (midpoint comparison; at the midpoint, locked,
  crossed, zero or missing quote → tick rule). This replaces the "price >= ask / <= bid, inside → tick" reading above.
- D-Q33: odd lots (`I`) are classified and count in Bar_Delta; all other volume-only codes get delta 0 and do not
  move the tick reference price; no-update codes and `u` rows are excluded.
- D-Q38: the tick rule stays primary; Lee-Ready only as a robustness check on a fixed 50-symbol-day S1 sample.
- The feasibility remark above is outdated: the spike found quotes cheap per page (report 2026-10-21, Q6).

## 2. Bars (1-min and 5-min, regular session 09:30–16:00 ET)

- Buy_Volume, Sell_Volume, Unclassified_Volume, Bar_Delta = Buy_Volume − Sell_Volume.
- CVD = running sum of Bar_Delta from the first regular-session trade at 09:30 ET; reset every day. Pre-market
  excluded (APPROVED D-Q4).
- 5-min bars are built from 1-min bars (sums of volumes and deltas), bucket boundaries 09:30, 09:35, ….

## 3. VWAP and bands (APPROVED D-Q5 — the PROPOSED items below were accepted)

- VWAP anchored at 09:30 ET: Σ(price × size) / Σ size over all included trades. From 1-min bars only:
  Σ(vw × v) / Σ v, which equals the trade-level VWAP of the trades Alpaca included in the bars.
- Bands: PROPOSED volume-weighted standard deviation of price around VWAP, σ = sqrt(Σ v·(vw − VWAP)² / Σ v)
  using 1-min `vw` (an approximation of the trade-level σ), bands at VWAP ± 1σ and ± 2σ (approved).

## 4. Absorption_Ratio (APPROVED D-Q6: option A on 5-min bars, same-day prior-bar medians, threshold 2.0 — binding text in decisions.md)

The owner's intent: very high aggressive volume but a small candle body / a long rejection wick. No formula given.
PROPOSED options (one must be chosen and frozen):
- A: AR = (|Bar_Delta| / median |Bar_Delta| of the previous N bars) ÷ ((high − low) / median (high − low) of the
  previous N bars). High AR = much delta, little movement.
- B: AR = |Bar_Delta| / Bar_Volume (aggression share) combined with body/range ≤ X and wick/range ≥ Y.
Option A was chosen (D-Q6); option B is not used. Previous bars only (no look-ahead).

## 5. Unit tests (Phase 2)

Hand-made trade sequences with known answers for: each classification branch (at ask, at bid, inside spread,
up tick, down tick, zero tick, first trade), CVD reset at day boundary, VWAP vs a hand calculation, 1-min → 5-min
roll-up, Absorption_Ratio on a constructed absorption bar, and no use of future trades.
