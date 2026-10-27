# S2 — End-of-day market intraday momentum (last 30 minutes)

## The owner's spec (verbatim, 2026-10-19)

> אסטרטגיה 2 — מומנטום סוף יום מוסדי (Baltussen et al., 2021 - Last 30 Minutes):
> על נכסי המדד הנזילים ביותר (SPY, QQQ):
>
> * חשב את התשואה מסגירת יום המסחר הקודם (או מפתיחת היום) ועד השעה 15:30 שעון ניו יורק.
> * בדוק האם בימים שבהם התנועה עד 15:30 חזקה (למשל מעל סף של ATR או באישור CVD תואם), כניסה ב-15:30 בכיוון המגמה עד סגירת המסחר ב-16:00 מייצרת תוחלת חיובית מובהקת אחרי עלויות.

## What the paper says (checked against the PDF text, 2026-10-19)

Source: Baltussen, G., Da, Z., Lammers, S., Martens, M. (2021), "Hedging demand and market intraday momentum",
Journal of Financial Economics 142, 377–403. PDF read from the author's page (academicweb.nd.edu/~zda/intramom.pdf),
text extracted with pdftotext. Facts below come from that text; page numbers are the journal's.

- Sample: more than 60 futures (equity, bond, commodity, currency), December 1974 to May 2020 (abstract, p. 378).
  The results are for **futures**, not for SPY/QQQ ETFs.
- Equity index futures are used only during the cash market's hours, e.g. the S&P E-Mini 09:30–16:00 (p. 381).
- Predictor, Eq. (2): r_ROD,t = P(c−30, t) / P(c, t−1) − 1, i.e. **from the previous day's close** to 30 minutes
  before today's close (p. 381).
- Target: r_LH = return over the last 30 minutes before the close.
- Timing strategy, Eq. (12): if r_ROD > 0, earn r_LH, otherwise earn −r_LH (p. 385). **Sign only, no threshold,
  every day.**
- Benchmarks: "Always Long" in the last half hour, and buy-and-hold over the sample (p. 385).
- Costs: "we do not consider transaction costs"; they add that S&P 500 futures give a positive net Sharpe with a
  cost of one tick (p. 386). No full cost study.
- Subsamples 1974–1999 and 2000–2020 both show the effect (p. 385, Table 5).

Differences between the owner's spec and the paper (each one is a decision, not a silent choice):
- The owner allows "previous close **or** today's open" as the start point; the paper uses the previous close. → D-Q16
- The owner adds a strength filter (ATR threshold or CVD confirmation); the paper trades every day on the sign. → D-Q17
- The owner names SPY and QQQ (ETFs); the paper used futures. ETF closing prices come from the closing auction. → D-Q18

## Structured rules (all approved 2026-10-19; decisions.md holds the exact rule text)

| # | Rule | Status |
|---|---|---|
| 1 | Instruments: SPY, QQQ, traded separately (each its own result) or as one portfolio | APPROVED D-Q20 (rule text in decisions.md) |
| 2 | Start price: previous close (paper) or today's open; which print (16:00 auction close vs last 1-min bar close) | APPROVED D-Q16, D-Q18 (rule text in decisions.md) |
| 3 | Signal price at 15:30: close of the 15:29 1-min bar (last trade before 15:30) | APPROVED D-Q18 (rule text in decisions.md) |
| 4 | Signal: sign of r_ROD (paper base) and/or the strength filters (k × ATR, CVD agreement), with k fixed in advance | APPROVED D-Q17 (rule text in decisions.md); the CVD diagnostic is POSTPONED by D-Q37 (2026-10-24); S2 in-sample starts 2016-01-05 (D-Q36) |
| 5 | Entry: 15:30 — open of the 15:30 bar + slippage | APPROVED D-Q18 (rule text in decisions.md) |
| 6 | Exit: 16:00 closing auction (MOC) or close of the 15:59 bar | APPROVED D-Q18 (rule text in decisions.md) |
| 7 | Early-close days (13:00): last 30 = 12:30–13:00? | APPROVED D-Q19 (rule text in decisions.md) |
| 8 | Position size, capital, leverage | APPROVED D-Q20 (rule text in decisions.md) |
| 9 | Costs and slippage | APPROVED D-Q21 |
