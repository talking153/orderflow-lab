# Reference sources: NYSE calendar, SEC Section 31, FINRA TAF

Access date: 2026-10-14. Window: 2023-12-01 to 2026-10-12. Quotes are under 15 words each.
Raw downloads (curl, default user agent) are in the session scratchpad `p3ref\`.

## How each source was obtained (provenance)

- nyse.com page: raw `curl` (HTTP 200). Text read directly.
- nyse.com yearly calendar PDFs (2023-2026): raw `curl` OK, but colour-coded graphics (legend: "Early Market Close at 1pm eastern"). No machine-readable dates. NOT used as evidence.
- ir.theice.com (ICE press releases): `curl` returned a Cloudflare "Just a moment..." bot check. Not bypassed. Content was read through the WebFetch tool, which returns a model summary. Treat these as summary-level, not raw.
- sec.gov: `curl` with the default user agent returns 403 "Request Rate Threshold Exceeded". Not bypassed. The four order PDFs (Release 34-96724, 34-99973, 34-102779, 34-104909) were downloaded as raw bytes by the WebFetch tool and read with `pdftotext`. The ordering sentences below are RAW text. The advisory and press-release pages were summary-only.
- finra.org: raw `curl` OK (HTTP 200) for all FINRA documents.

## 1. NYSE early closes (13:00 ET) and holidays

### Early closes in window (6 total, no others)

| Date | Day | Reason | Source |
|---|---|---|---|
| 2024-07-03 | Wed | day before Independence Day | ICE release 2023-11-10 |
| 2024-11-29 | Fri | day after Thanksgiving | ICE release 2023-11-10 |
| 2024-12-24 | Tue | Christmas Eve | ICE release 2023-11-10 |
| 2025-07-03 | Thu | day before Independence Day | ICE release 2024-11-08 |
| 2025-11-28 | Fri | day after Thanksgiving | ICE release 2024-11-08 |
| 2025-12-24 | Wed | Christmas Eve | ICE release 2024-11-08 |

Next early closes, both AFTER the window end: 2026-11-27 and 2026-12-24. There is no early close from 2026-01-01 to 2026-10-12.

Quotes:
- nyse.com (raw): "Each market will close early at 1:00 p.m. (1:15 p.m. for eligible options)"
  https://www.nyse.com/trade/hours-calendars. This page lists 2026-2028 only. It gives early closes of 2026-11-27 and 2026-12-24, and none earlier in 2026.
- ICE release, summary-level via WebFetch, "Early close on Wed, Jul 3, 2024 and Thu, Jul 3, 2025"
  https://ir.theice.com/press/news-details/2023/NYSE-Group-Announces-2024-2025-and-2026-Holiday-and-Early-Closings-Calendar/default.aspx
  Also lists the day after Thanksgiving (2024-11-29, 2025-11-28, 2026-11-27) and Christmas Eve (2024-12-24, 2025-12-24, 2026-12-24).
- ICE release of 2024-11-08 (2025-2027) repeats the 2025 early closes: 07-03, 11-28, 12-24.
  https://ir.theice.com/press/news-details/2024/NYSE-Group-Announces-2025-2026-and-2027-Holiday-and-Early-Closings-Calendar/default.aspx
- ICE release of 2022-12-21 (2023-2025) is consistent for 2024 and 2025.
  https://ir.theice.com/press/news-details/2022/NYSE-Group-Announces-2023-2024-and-2025-Holiday-and-Early-Closings-Calendar/default.aspx
  Its 2023 early closes (2023-07-03, 2023-11-24) are outside the window. 2023-12-24 was a Sunday and 2023-12-25 a full holiday, so December 2023 has no early close.

### Full-closure holidays in window (36 rows in `nyse_calendar.csv` incl. early closes; 30 holidays)

- 2023: 12-25.
- 2024: 01-01, 01-15, 02-19, 03-29 (Good Friday), 05-27, 06-19, 07-04, 09-02, 11-28, 12-25.
- 2025: 01-01, **01-09 (unscheduled: National Day of Mourning, J. Carter)**, 01-20, 02-17, 04-18, 05-26, 06-19, 07-04, 09-01, 11-27, 12-25.
- 2026: 01-01, 01-19, 02-16, 04-03, 05-25, 06-19, 07-03 (Independence Day observed), 09-07.
- 2026-10-12 (Columbus Day) is not on the NYSE holiday list, so NYSE is open.

2025-01-09 quote (summary-level, ICE release 2024-12-30):
"will close all NYSE Group equity and options markets on Thursday, January 9, 2025"
https://ir.theice.com/press/news-details/2024/The-New-York-Stock-Exchange-Will-Close-Markets-on-January-9-to-Honor-the-Passing-of-Former-President-Jimmy-Carter-on-National-Day-of-Mourning/default.aspx
Raw corroboration: NYSE Regulation memo RM-25-01, "market closure in connection with the National Day of Mourning on January 9, 2025"
https://www.nyse.com/publicdocs/nyse/markets/arca-options/rule-interpretations/2025/National_Day_of_Mourning_20250102.pdf

### Cross-check against bar-count evidence (~210-236 one-minute bars per stock)

All 6 observed short days match the official early-close list exactly: 2024-07-03, 2024-11-29, 2024-12-24, 2025-07-03, 2025-11-28, 2025-12-24. The official list has no extra early-close day inside the window, so none of the six is unexplained and none is missing.
Consistency of the count: 09:30-13:00 is 210 minutes. Counts up to 236 suggest extended-hours or post-close prints on some stocks (ASSUMPTION, not tested here).

### NOT CONFIRMED (calendar)

- Unscheduled closures other than 2025-01-09 (for example weather or system outages) between 2023-12-01 and 2026-10-12: no official source was searched exhaustively. Treat the list as scheduled closures plus the one confirmed ad hoc closure.
- The 2024 and 2025 holiday dates rest on ICE press releases read through WebFetch summaries (curl blocked by Cloudflare). The nyse.com PDF calendars carry the same data but only as colour. The 2026 dates are raw-verified on nyse.com.

## 2. SEC Section 31 fee rate (per $1,000,000 of covered sales)

Raw ordering sentences ("IT IS HEREBY ORDERED that the fee rates applicable under Sections 31(b) and (c)..."):

| Effective from | To | Rate $/1M | Raw quote | Source |
|---|---|---|---|---|
| 2023-02-27 | 2024-05-21 | 8.00 | "shall be $8.00 per $1,000,000 effective on February 27, 2023" | https://www.sec.gov/rules/other/2023/34-96724.pdf (Rel. 34-96724, 2023-01-23) |
| 2024-05-22 | 2025-05-13 | 27.80 | "shall be $27.80 per $1,000,000 effective on May 22, 2024" | https://www.sec.gov/files/rules/other/2024/34-99973.pdf |
| 2025-05-14 | 2026-04-03 | 0.00 | "shall be $0.00 per $1,000,000 effective on May 14, 2025" | https://www.sec.gov/files/rules/other/2025/34-102779.pdf |
| 2026-04-04 | current (open) | 20.60 | "shall be $20.60 per $1,000,000 effective on April 4, 2026" | https://www.sec.gov/files/rules/other/2026/34-104909.pdf |

- The end dates come from the next order's effective date. They are corroborated by the advisories: "$8.00" is the "current fee rate" in the 2024 order's appendix, and 2025's appendix cites "current fee rate of $27.80".
- The 2026 order's appendix says that "current fee rate of $0.00 per million" applied up to 2026-04-03.
- Advisory pages (summary-level via WebFetch): https://www.sec.gov/rules-regulations/fee-rate-advisories/2024-2, /2025-2, /2026-2. The listing page https://www.sec.gov/rules-regulations/fee-rate-advisories showed the FY2026 advisory (2026-02-27) as the latest. No FY2027 advisory was listed on 2026-10-14. That page was read through WebFetch only.
- The $20.60 rate stays "in place until 60 calendar days after" the FY2027 appropriation is enacted (advisory summary). It may change after the access date.
- Rate in force 2023-12-01 to 2024-05-21: $8.00 (no order changed it in between).

### NOT CONFIRMED (SEC)

- The advisories apply rates by "charge date". The definition (trade date vs settlement date) was NOT confirmed from an official text. Release 34-49928 (https://www.sec.gov/rule-release/34-49928) was reachable only as a metadata page. This matters on the boundary days 2024-05-22, 2025-05-14 and 2026-04-04 and for sales within 1-2 business days before them (settlement lag).
- Rounding rules for Section 31 pass-through to customers: not researched. The fee is legally owed by exchanges and FINRA, then passed on by brokers.

## 3. FINRA Trading Activity Fee (covered equity securities)

| Effective from | To | $/share sold | Max per trade | Source |
|---|---|---|---|---|
| 2023-01-01 | 2023-12-31 | 0.000145 | 7.27 | SR-FINRA-2020-032 notice: https://www.finra.org/sites/default/files/2020-10/NOF%20IMM%20EFF%20FINRA-2020-032.pdf |
| 2024-01-01 | 2025-12-31 | 0.000166 | 8.30 | SR-FINRA-2024-019: https://www.finra.org/sites/default/files/2024-11/sr-finra-2024-019.pdf |
| 2026-01-01 | 2026-09-30 | 0.000195 | 9.79 | https://www.finra.org/rules-guidance/rule-filings/sr-finra-2024-019/fee-adjustment-schedule |
| 2026-10-01 | 2026-12-31 | 0.00 (fee holiday) | 0.00 | SR-FINRA-2026-021: https://www.finra.org/sites/default/files/2026-09/SR-FINRA-2026-021.pdf |

Quotes (raw):
- 2023 and 2024 rates, 2020 filing table: "$0.000145 per share (up to $7.27 max per trade)" in the 2023 column, "$0.000166 per share (up to $8.30 max per trade)" in the 2024 column.
- 2024-019 filing: "2024 (current)" and "2025 (no change)" both "$0.000166 per share (up to $8.30 max".
- Fee schedule page: 2026 "$0.000195 per share (up to $9.79 max per trade)".
- 2026-021 filing: "temporarily pause assessment of the Trading Activity Fee" for "October 1, 2026 through December 31, 2026" and "TAF assessment resuming on January 1, 2027". Bracketed current text shows "$[0.000195]0.00 per share" and "$[9.79]0.00 per trade".
- The same filing says it was filed for immediate effectiveness: "The effective date and the implementation date will be the date of filing."
- Schedule rule: the fee goes up "on January 1 of the year stated" (Federal Register notice for SR-FINRA-2024-019, https://www.finra.org/sites/default/files/2024-11/NOF-IMM-EFF-FINRA-2024-019.pdf).
- Low-price exclusion: if the execution price is below the per-share rate, no fee is assessed (Schedule A Section 1 footnote).
- After the holiday, 2027-2028 rates are proposed in the same filing (Exhibit 5B). This is outside the window.

### NOT CONFIRMED (FINRA)

- The 2023 row's January 1 start is an inference from the year-labelled schedule ("changes that would take effect in 2023", 2020 filing). It is not a stated day. The 2023 row is also outside the window, except for 2023-12.
- Whether SR-FINRA-2026-021 is still in force (the SEC can suspend an immediately effective filing within 60 days). The access-date text says only that it is "effective upon filing". The filing date is blank in the PDF I read.
- The FINRA rulebook page at https://www.finra.org/rules-guidance/rulebooks/corporate-organization/section-1-member-regulatory-fees still showed $0.000166 / $8.30 when downloaded on 2026-10-14. That conflicts with the 2026 schedule page (0.000195) and the 2026-021 bracketed text. It looks like a stale rulebook render. Use the schedule and filings, but flag this.
- The meaning of "per trade" for the cap: FINRA FAQ Q200.17 says a member may compute on individual street-side executions or on account-level average-price confirmations, applied consistently. So the cap on the per-order or per-fill basis is firm-specific. Source: https://www.finra.org/rules-guidance/guidance/faqs/trading-activity-fee (raw).

## 4. Which side pays

- SEC Section 31 (raw, 2026 order): "fees based on the aggregate dollar amount of sales of certain securities" ("covered sales"). Purchases are not charged. Legally the payers are exchanges (31(b)) and FINRA for off-exchange (31(c)). Brokers pass the cost to the selling customer. That pass-through itself is NOT CONFIRMED from an official text here.
- FINRA TAF (raw rulebook): "$0.000166 per share for each sale of a covered equity security". The FINRA FAQ Q100.14 (raw): Section 1 "provides that members shall be assessed a TAF for the sale of covered securities".
- Short sales: neither text says "short sale" for equities. A short sale is a sale, so the sell-side wording covers it. This is an inference. NOT CONFIRMED explicitly. The FAQ's only short reference is for security futures round turns and the hedge text.
- Purchases and cover buys (buy-to-cover) incur neither fee. A sell-to-close of a long and an entry short sale both incur it. For the ORB strategy, charge the fee on the sell leg of every round trip, whether long or short.
