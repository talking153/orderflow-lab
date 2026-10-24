# Reference sources: NYSE calendar and regulatory fees, extension to 2016-01-01 (P1.9, D-Q31)

Access date: 2026-10-19. Window covered by the new rows: 2016-01-01 to 2026-12-31 (calendar), 2016-01-01 onward (fees).
Quotes are under 15 words each. This file extends `sources_calendar_fees.md` (which covers 2023-12 to 2026-10 and stays valid).
Raw downloads are in the session scratchpad `p19_sources\` (ICE release PDFs and text, nyse.com page text, SEC order PDFs and text, FINRA notices). Copied byte-identical into the repo on 2026-10-24: `docs\reference\raw\p19_calendar_fees\` (same file names; every `p19_sources\<file>` below = `docs\reference\raw\p19_calendar_fees\<file>`).
No Alpaca host was called. No `.env` was touched. No fetched page contained text addressed to me as an instruction.

## How each source was obtained (provenance)

- ICE press releases, calendar (2016-2023 rows): `ir.theice.com` itself answers `curl` with a Cloudflare 403 "Just a moment..." page (not bypassed). The same releases exist as static PDFs on ICE's investor-site CDN `s2.q4cdn.com` (the URLs found by web search and listed below). These were fetched by raw `curl` (HTTP 200) and read with `pdftotext`. Quotes below are RAW text. The CSV `source_url` of the new rows is that PDF URL.
- Bush closure 2018-12-05: the `ir.theice.com` page is blocked for `curl`. The WebFetch tool returned a summary (not quoted). The raw page text was read from a `web.archive.org` copy of the same ICE page (curl, HTTP 200). That copy is a third-party archive of the official page. The CSV `source_url` is the `ir.theice.com` address.
- nyse.com `hours-calendars` (2026 rows after 2026-09-07): raw `curl` HTTP 200, text read directly. Saved raw text: `p19_sources\t_94df17.txt` (title "Holidays & Trading Hours"). `p19_sources\nyse_hours.txt` is only a 44-byte redirect stub, not the page (corrected by the Foreman after verifier note 2, 2026-10-19).
- sec.gov: `curl` with the default user agent is blocked (not bypassed). The eight order PDFs below were downloaded as raw bytes by the WebFetch tool and read with `pdftotext`. The ordering sentences are RAW. WebFetch summaries of the SEC advisory pages were used only to find the order numbers and effective dates to look for (never quoted).
- finra.org notices and filings: raw `curl` OK (HTTP 200). A `web.archive.org` copy of the FINRA rulebook page was also read raw.

## 1. NYSE calendar 2016-01-01 to 2023-12-24 and 2026 after 09-07

All dates below are in `nyse_calendar.csv`. Each is a weekday. 92 rows were added (existing 36 rows unchanged). Holidays per year in the file: 2016 9, 2017 9, 2018 10 (incl. 12-05), 2019 9, 2020 9, 2021 9, 2022 9, 2023 10, 2024 10, 2025 11 (incl. 01-09), 2026 10. Early closes per year: 2016 1, 2017 2, 2018 3, 2019 3, 2020 2, 2021 1, 2022 1, 2023 2, 2024 3, 2025 3, 2026 2.

### 1.1 2016 (release of 2014-12-08, Dec 2014)
https://s2.q4cdn.com/154085107/files/doc_news/archive/442a7c75-b606-4b5d-9853-2efa7d6634c3.pdf
- Holidays: 01-01, 01-18, 02-15, 03-25 (Good Friday), 05-30, 07-04, 09-05, 11-24, 12-26.
- Early close: 11-25. Quote: "Friday, November 25, 2016 (the day after Thanksgiving)".
- Christmas: "December 25 (Observed December 26)" (Dec 25 was a Sunday).
- Corroboration for 02-15 to 12-26 and the early close: release of 2016-02-02 (section 1.2) lists the same 2016 dates.

### 1.2 2017 (release of 2016-02-02)
https://s2.q4cdn.com/154085107/files/doc_news/archive/b273f2b1-f4f0-46ae-b6ec-a64e35cd6b7e.pdf
- Holidays: 01-02, 01-16, 02-20, 04-14, 05-29, 07-04, 09-04, 11-23, 12-25.
- New Year: "Sunday, January 1 (Observed Monday, January 2)".
- Early closes: 07-03 ("Monday, July 3, 2017.") and 11-24 ("Friday, November 24, 2017 (the day after").
- Corroborated by the 2016-12-12 release (section 1.3).

### 1.3 2018 (release of 2016-12-12)
https://s2.q4cdn.com/154085107/files/doc_news/archive/313c9417-c6e3-46d3-b820-dbc7d9961ebd.pdf
- Holidays: 01-01, 01-15, 02-19, 03-30 (Good Friday), 05-28, 07-04, 09-03, 11-22, 12-25.
- Early closes: 07-03, 11-23, 12-24. Quotes: "Tuesday, July 3, 2018, and Wednesday, July 3, 2019"; "Monday, December 24, 2018 and Tuesday, December 24, 2019".
- The same release gives 2019: 01-01, 01-21, 02-18, 04-19, 05-27, 07-04, 09-02, 11-28, 12-25, early 07-03, 11-29, 12-24.

### 1.4 2018-12-05, National Day of Mourning for President G. H. W. Bush (unscheduled closure)
https://ir.theice.com/press/news-details/2018/New-York-Stock-Exchange-to-Honor-President-George-H-W-Bush/default.aspx (raw text from the web.archive.org copy)
- Quotes: "will be closed on Wednesday," then "December 5, 2018 in observance of the National Day of Mourning for President George H. W. Bush." The release lists the New York Stock Exchange, NYSE American, NYSE National, NYSE Arca and the Chicago Stock Exchange.
- Added as `holiday`. 2018-12-24 (early close, section 1.3) is unaffected.

### 1.5 2019, 2020, 2021 (release of 2018-12-04)
https://s2.q4cdn.com/154085107/files/doc_news/archive/15638cee-2935-4422-bcb4-a3733587eb8b.pdf
- 2019 holidays: as in 1.3. Early closes 07-03, 11-29, 12-24.
- 2020 holidays: 01-01, 01-20, 02-17, 04-10, 05-25, 07-03, 09-07, 11-26, 12-25. Quote for July: "(July 4 holiday observed)" (Friday, July 3). Early closes: 11-27, 12-24 ("Thursday, December 24,").
- 2021 holidays: 01-01, 01-18, 02-15, 04-02, 05-31, 07-05, 09-06, 11-25, 12-24. Quote: "(Christmas holiday observed)" (Friday, December 24). Early close: 11-26 ("Friday, November 26, 2021 (the day after Thanksgiving)").
- Cross-check: release of 2019-12-09 (https://s2.q4cdn.com/154085107/files/doc_news/archive/91a5230f-7233-4a93-b30a-79c9411ebdbe.pdf) lists the same 2020 and 2021 dates and early closes.
- 2020-07-02 and 2021-12-31 are not early closes in any release (no early close is announced for them).

### 1.6 2022 (release of 2021-12-27)
https://s2.q4cdn.com/154085107/files/doc_news/NYSE-Group-Announces-2022-2023-and-2024-Holiday-and-Early-Closings-Calendar-2021.pdf
- Holidays: 01-17, 02-21, 04-15, 05-30, 06-20, 07-04, 09-05, 11-24, 12-26.
- Quotes: "Monday, June 20 (Juneteenth holiday observed)" (first Juneteenth closure); "Monday, December 26 (Christmas holiday observed)".
- New Year's Day 2022: "No holiday observed, pursuant to NYSE Rule 7.2". So 2021-12-31 is a normal session.
- Early close: 11-25. Quote: "Friday, November 25, 2022".

### 1.7 2023 (release of 2022-12-21)
https://s2.q4cdn.com/154085107/files/doc_news/NYSE-Group-Announces-2023-2024-and-2025-Holiday-and-Early-Closings-Calendar-2022.pdf
- Holidays: 01-02, 01-16, 02-20, 04-07, 05-29, 06-19, 07-04, 09-04, 11-23. (12-25 was already in the file.) Quote: "(New Year's Day holiday observed)" for "Monday, January 2".
- Early closes: 07-03 ("Monday, July 3, 2023") and 11-24 ("Friday, November 24, 2023").
- The 2022-12-21 release has no early close on 2023-12-24 (a Sunday), consistent with the earlier file.

### 1.8 2026 after 2026-09-07
https://www.nyse.com/trade/hours-calendars (raw, nyse.com page text)
- Holidays: 2026-11-26 ("Thursday, November 26***") and 2026-12-25 ("Friday, December 25****").
- Early closes: 2026-11-27 ("Friday, November 27, 2026") and 2026-12-24 ("Thursday, December 24, 2026"), both at 1:00 p.m.
- The page lists 2026 to 2028. 2027 and later are outside the covered range and not added.
- 2026 totals in the file: 10 holidays (01-01, 01-19, 02-16, 04-03, 05-25, 06-19, 07-03, 09-07, 11-26, 12-25) and 2 early closes.

### 1.9 Not-usual early-close dates checked (each year)
- Day before Independence Day: early close only when July 4 falls Tue-Fri and July 3 is a trading day. 2017 (Mon 07-03), 2018 (Tue 07-03), 2019 (Wed 07-03), 2023 (Mon 07-03) were listed. 2016 (July 4 Monday), 2020 (July 3 was the observed holiday), 2021 (July 4 Sunday, Monday July 5 holiday), 2022 (July 4 Monday) have none.
- Christmas Eve early close: 2018 (Mon), 2019 (Tue), 2020 (Thu). None in 2016, 2017, 2022, 2023 (weekend), or 2021 (holiday).
- Day after Thanksgiving: every year 2016-2023 and 2026.

### NOT CONFIRMED (calendar)
- Unscheduled closures 2016-2026: only 2018-12-05 and 2025-01-09 were found and added. A search of an official record of every NYSE closure in the window was not possible (a secondary list at tradinghours.com returned HTTP 403). The absence of other ad hoc closures is not confirmed.
- The 2018-12-05 text was read from a web.archive.org copy of the ICE page, not directly from `ir.theice.com` (Cloudflare).
- 2025-01-09 remains summary-level for the ICE page (see `sources_calendar_fees.md`).
- The early-close lists are forward-looking announcements. No after-the-fact check against actual session lengths was done (no market data calls were allowed in this task).
- No official statement was found that NYSE stayed open on Friday 2021-06-18. The file has no Juneteenth closure before 2022 because the 2018 and 2019 releases (which list 2021) have none, and the 2021-12-27 release lists the first Juneteenth closure as 2022-06-20.
- 2016-01-01 and 2016-01-18 come only from the 2014-12-08 release (the 2016-02-02 release starts its 2016 list at 02-15). The 2014 release table has shifted label columns in the PDF text. The dates were read in order, and the 02-15 to 12-26 part matches the 2016-02-02 release.

## 2. SEC Section 31 fee rate, $ per $1,000,000 of covered sales

Ordering sentence in every order (raw): "IT IS HEREBY ORDERED that the fee rates applicable under Sections 31(b) and (c)" ... "of the Exchange Act shall be $X per $1,000,000 effective on DATE".

| Effective from | To | Rate | Raw quote | Order |
|---|---|---|---|---|
| 2015-02-14 | 2016-02-15 | 18.40 | "shall be $18.40 per $1,000,000 effective on February 14, 2015." | Rel. 34-74057, 2015-01-15: https://www.sec.gov/rules/other/2015/34-74057.pdf |
| 2016-02-16 | 2017-07-03 | 21.80 | "shall be $21.80 per $1,000,000 effective on February 16, 2016." | Rel. 34-76848, 2016-01-07: https://www.sec.gov/rules/other/2016/34-76848.pdf |
| 2017-07-04 | 2018-05-21 | 23.10 | "shall be $23.10 per $1,000,000 effective on July 4, 2017." | Rel. 34-80816, 2017-05-31: https://www.sec.gov/rules/other/2017/34-80816.pdf |
| 2018-05-22 | 2019-04-15 | 13.00 | "shall be $13.00 per $1,000,000 effective on May 22, 2018." | Rel. 34-83057, 2018-04-17: https://www.sec.gov/rules/other/2018/34-83057.pdf |
| 2019-04-16 | 2020-02-17 | 20.70 | "shall be $20.70 per $1,000,000 effective on April 16, 2019." | Rel. 34-85287, 2019-03-11: https://www.sec.gov/files/rules/other/2019/34-85287.pdf |
| 2020-02-18 | 2021-02-24 | 22.10 | "shall be $22.10 per $1,000,000 effective on February 18, 2020." | Rel. 34-87918, 2020-01-09: https://www.sec.gov/rules/other/2020/34-87918.pdf |
| 2021-02-25 | 2022-05-13 | 5.10 | "shall be $5.10 per $1,000,000 effective on February 25, 2021." | Rel. 34-90932, 2021-01-15: https://www.sec.gov/rules/other/2021/34-90932.pdf |
| 2022-05-14 | 2023-02-26 | 22.90 | "shall be $22.90 per $1,000,000 effective on May 14, 2022." | Rel. 34-94644, 2022-04-08: https://www.sec.gov/rules/other/2022/34-94644.pdf |

The next row (existing) is 2023-02-27, 8.00, Rel. 34-96724.

Chain check (raw). Each order's appendix gives the "current fee rate" in force before its own change, and it equals the previous order's new rate. A missing intermediate change would break the chain:
- 34-74057: "current fee rate of 0.0000221" (= $22.10) for 2014-10-01 to 2015-02-13.
- 34-76848: "current fee rate of $18.40 per million" (to 2016-02-15). 34-80816: "$21.80" (to 2017-07-03). 34-83057: "$23.10" (to 2018-05-21).
- 34-85287: "$13.00" (to 2019-04-15). 34-87918: "$20.70" (to 2020-02-17). 34-90932: "$22.10" (to 2021-02-24).
- 34-94644: "$5.10" (to 2022-05-13). 34-96724: "$22.90" (to 2023-02-26).
- The advisories dated between orders (for example 2015-09-30, 2016-02-25, 2016-09-30, 2017-09-29, 2020-02-28, 2021-02-26, 2023-03-01) announced no change (WebFetch summaries, not quoted). They are consistent with the chain.

The row starting 2015-02-14 begins before the covered window on purpose: its real effective date is used so no rate row is truncated.

### NOT CONFIRMED (SEC)
- "Charge date" (trade date vs settlement date) is still not confirmed from an official text, as in `sources_calendar_fees.md`. It matters on the boundary days 2016-02-16, 2017-07-04, 2018-05-22, 2019-04-16, 2020-02-18, 2021-02-25, 2022-05-14.
- Rounding of the fee passed on to customers: not researched (unchanged from before).

## 3. FINRA Trading Activity Fee (covered equity securities)

| Effective from | To | $/share sold | Max per trade | Source |
|---|---|---|---|---|
| 2012-07-01 | 2021-12-31 | 0.000119 | 5.95 | Regulatory Notice 12-31: https://www.finra.org/rules-guidance/notices/12-31 |
| 2022-01-01 | 2022-12-31 | 0.000130 | 6.49 | SR-FINRA-2020-032 notice: https://www.finra.org/sites/default/files/2020-10/NOF%20IMM%20EFF%20FINRA-2020-032.pdf |

Quotes (raw):
- Regulatory Notice 12-31: "Effective July 1, 2012, the Trading Activity Fee (TAF) rate" for covered equity securities "will increase from $0.000095 per share ... to $0.000119 per share" with the per-transaction cap going "from $4.75 to $5.95".
- SR-FINRA-2020-032, Federal Register notice of 2020-10-20: current TAF rates "which have not increased since 2012" include "(1) $0.000119 per share for each sale of a covered equity security, with a maximum charge of $5.95 per trade". Its table gives 2020 (current) and 2021 (no change) at $0.000119 and "up to $5.95 max per trade", and 2022 at "$0.000130 per share" with "up to $6.49 max per trade" (2023: $0.000145 / $7.27, already in the file).
- Same notice on timing: "implementation of the proposed rule change will not begin until January 1, 2022".
- FINRA rulebook page, web.archive.org snapshot of 2020-08-04 (raw): "$0.000119 per share for each sale of a covered equity security, with a maximum charge of $5.95 per trade".

The first row starts on its real effective date 2012-07-01 (before the covered window).

### NOT CONFIRMED (FINRA)
- 2016-2019: no FINRA document dated in those years was obtained. The rate is inferred to be unchanged from 2012-07-01 to 2021-12-31 from three raw sources: Notice 12-31 (set in 2012), the Oct 2020 notice ("have not increased since 2012", 2020 and 2021 at $0.000119 / $5.95) and the 2020-08-04 rulebook snapshot. A decrease and later restoration to the same value is excluded only by that wording. The archive.org requests for 2016, 2018 and 2019 all redirected to the same 2020-08-04 snapshot.
- 2022: the 0.000130 / 6.49 values and the 2022-01-01 start come from the filing's proposed schedule for an immediately effective filing. No separate FINRA notice dated 2021 or 2022 that confirms implementation was fetched. (The FINRA page `sr-finra-2020-032/fee-increase-schedule` returned HTTP 200 but its table was not in the raw HTML; a search snippet of it agrees but is not used as evidence.) The existing 2023 row rests on the same filing.
- "Per trade" for the cap (account-level vs fill-level): unchanged from `sources_calendar_fees.md` (FAQ Q200.17).

## 4. Coverage statement

- Calendar: every NYSE holiday and 13:00 early close known from the sources above for 2016-01-01 to 2026-12-31, plus the two one-off closures (2018-12-05, 2025-01-09). `ofl/calendar_nyse.py` raises ValueError outside that range.
- Fees: exactly one `sec31` row and exactly one `finra_taf` row for each day from 2016-01-01 to 2026-12-31 (tested day by day). SEC `sec31` is open-ended from 2026-04-04. `finra_taf` ends 2026-12-31 (SR-FINRA-2026-021 holiday), so costs raise for 2027-01-01 onward until a row is added (the FINRA filing proposes 2027-2028 rates, outside this task).
