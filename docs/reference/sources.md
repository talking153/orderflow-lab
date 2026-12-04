# Sources

| Source | Used for | How it was read | Verified |
|---|---|---|---|
| Baltussen, Da, Lammers, Martens (2021), "Hedging demand and market intraday momentum", JFE 142, 377–403, DOI 10.1016/j.jfineco.2021.04.029. PDF: https://academicweb.nd.edu/~zda/intramom.pdf | S2 definitions (r_ROD Eq. 2, timing rule Eq. 12, sample period, costs remark) | PDF downloaded 2026-10-19, text extracted with pdftotext -layout, read by the Foreman | Definitions of r_ROD, the timing rule, the sample period and the cost remark checked against the text. Table 6 numbers NOT extracted |
| orb-sip reports/2026-10-13_phase1c_alpaca.md | Alpaca Basic plan: 200 req/min, 15-min SIP rule, feed=sip works on free keys | Read from orb-sip (read-only) | As documented there; to be re-checked against Alpaca docs in Phase 1 |
| Alpaca Market Data docs (trades, quotes, bars, meta/conditions, auctions; condition codes) | Phase 1 | Raw .md pages via curl, 2026-10-19 (P1.4) | See docs/reference/alpaca_api.md (quotes spot-checked by the Foreman) |
| nyse_calendar.csv and regulatory_fees.csv (copied byte-identical from orb-sip, P1.2) | ofl/calendar_nyse.py, ofl/costs.py | Their source list is docs/reference/sources_calendar_fees.md (byte copy of orb-sip docs/reference/sources.md, 2026-10-19). Note: ofl/calendar_nyse.py line 2 says "docs/reference/sources.md" — in this project that pointer resolves via this row | As documented in orb-sip. COVERAGE: calendar 2023-12-25 → 2026-09-07 only; fees from 2023 only — NOT enough for S2 (2016 →) |

## Reference documents (title and URL)

Every external document the reference tables in this folder were checked against. The repository does not ship copies of these documents; each one is listed with its title and the URL it was fetched from. How each was obtained and what was read from it is described in [alpaca_api.md](alpaca_api.md), [sources_calendar_fees.md](sources_calendar_fees.md) and [sources_calendar_fees_2016.md](sources_calendar_fees_2016.md).

### Alpaca Market Data API (accessed 2026-10-19)

Used by [alpaca_api.md](alpaca_api.md). Pages were fetched as markdown by
appending `.md` to the page URL.

| Tag | Title | URL |
|---|---|---|
| R-TR | Historical trades (multi-symbol) | https://docs.alpaca.markets/us/reference/stocktrades-1.md |
| R-TR1 | Historical trades (single symbol) | https://docs.alpaca.markets/us/reference/stocktradesingle-1.md |
| R-Q | Historical quotes (multi-symbol) | https://docs.alpaca.markets/us/reference/stockquotes-1.md |
| R-Q1 | Historical quotes (single symbol) | https://docs.alpaca.markets/us/reference/stockquotesingle-1.md |
| R-B | Historical bars (multi-symbol) | https://docs.alpaca.markets/us/reference/stockbars.md |
| R-B1 | Historical bars (single symbol) | https://docs.alpaca.markets/us/reference/stockbarsingle-1.md |
| R-COND | Condition codes | https://docs.alpaca.markets/us/reference/stockmetaconditions-1.md |
| R-EXCH | Exchange codes | https://docs.alpaca.markets/us/reference/stockmetaexchanges-1.md |
| R-AUC | Historical auctions | https://docs.alpaca.markets/us/reference/stockauctions-1.md |
| R-LT | Latest trades | https://docs.alpaca.markets/us/reference/stocklatesttrades-1.md |
| R-HSD | Historical Stock Data | https://docs.alpaca.markets/us/docs/historical-stock-data-1.md |
| R-FAQ | Market Data FAQ | https://docs.alpaca.markets/us/docs/market-data-faq.md |
| R-ABOUT | About Market Data API | https://docs.alpaca.markets/us/docs/about-market-data-api.md |
| R-HAPI | Historical API | https://docs.alpaca.markets/us/docs/historical-api.md |
| R-STREAM | Real-time Stock Pricing Data | https://docs.alpaca.markets/us/docs/real-time-stock-pricing-data.md |
| R-STREAM | Streaming Market Data | https://docs.alpaca.markets/us/docs/streaming-market-data.md |
| R-LEARN | Stock minute bars (Alpaca Learn article, 2022-07-19) | https://alpaca.markets/learn/stock-minute-bars/ |
| R-IDX | Documentation index (llms.txt) | https://docs.alpaca.markets/llms.txt |
| (unused) | Getting Started with Alpaca Market Data | https://docs.alpaca.markets/us/docs/getting-started-with-alpaca-market-data.md |

### NYSE holiday and early-close calendar

| Title | URL |
|---|---|
| NYSE Group 2016 Holiday Calendar and Early Closings (ICE release, 2014-12-08) | https://s2.q4cdn.com/154085107/files/doc_news/archive/442a7c75-b606-4b5d-9853-2efa7d6634c3.pdf |
| NYSE Group 2017 Holiday Calendar and Early Closings (ICE release, 2016-02-02) | https://s2.q4cdn.com/154085107/files/doc_news/archive/b273f2b1-f4f0-46ae-b6ec-a64e35cd6b7e.pdf |
| NYSE Group 2018 and 2019 Holiday and Early Closings Calendar (ICE release, 2016-12-12) | https://s2.q4cdn.com/154085107/files/doc_news/archive/313c9417-c6e3-46d3-b820-dbc7d9961ebd.pdf |
| NYSE Group 2019, 2020 and 2021 Holiday and Early Closings Calendar (ICE release, 2018-12-04) | https://s2.q4cdn.com/154085107/files/doc_news/archive/15638cee-2935-4422-bcb4-a3733587eb8b.pdf |
| NYSE Group 2020, 2021 and 2022 Holiday and Early Closings Calendar (ICE release, 2019-12-09) | https://s2.q4cdn.com/154085107/files/doc_news/archive/91a5230f-7233-4a93-b30a-79c9411ebdbe.pdf |
| NYSE Group Announces 2022, 2023 and 2024 Holiday and Early Closings Calendar (ICE release, 2021) | https://s2.q4cdn.com/154085107/files/doc_news/NYSE-Group-Announces-2022-2023-and-2024-Holiday-and-Early-Closings-Calendar-2021.pdf |
| NYSE Group Announces 2023, 2024 and 2025 Holiday and Early Closings Calendar (ICE release, 2022) | https://s2.q4cdn.com/154085107/files/doc_news/NYSE-Group-Announces-2023-2024-and-2025-Holiday-and-Early-Closings-Calendar-2022.pdf |
| New York Stock Exchange to Honor President George H. W. Bush (ICE release, 2018; read from a web.archive.org copy) | https://ir.theice.com/press/news-details/2018/New-York-Stock-Exchange-to-Honor-President-George-H-W-Bush/default.aspx |
| National Day of Mourning, 2025-01-02 notice (NYSE Arca Options) | https://www.nyse.com/publicdocs/nyse/markets/arca-options/rule-interpretations/2025/National_Day_of_Mourning_20250102.pdf |
| Holidays & Trading Hours (nyse.com) | https://www.nyse.com/trade/hours-calendars |

The ICE press releases for 2024-2026 that `sources_calendar_fees.md` cites
were read through a summarising web tool (ir.theice.com blocks plain HTTP
clients); see that file for details.

### SEC Section 31 fee rate orders

| Title | URL |
|---|---|
| Order Making Fiscal Year 2015 Annual Adjustments to Transaction Fee Rates, Release 34-74057 (2015-01-15) | https://www.sec.gov/rules/other/2015/34-74057.pdf |
| Release 34-76848 (2016-01-07), Section 31 fee rate | https://www.sec.gov/rules/other/2016/34-76848.pdf |
| Release 34-80816 (2017-05-31), Section 31 fee rate | https://www.sec.gov/rules/other/2017/34-80816.pdf |
| Release 34-83057 (2018-04-17), Section 31 fee rate | https://www.sec.gov/rules/other/2018/34-83057.pdf |
| Release 34-85287 (2019-03-11), Section 31 fee rate | https://www.sec.gov/files/rules/other/2019/34-85287.pdf |
| Release 34-87918 (2020-01-09), Section 31 fee rate | https://www.sec.gov/rules/other/2020/34-87918.pdf |
| Release 34-90932 (2021-01-15), Section 31 fee rate | https://www.sec.gov/rules/other/2021/34-90932.pdf |
| Release 34-94644 (2022-04-08), Section 31 fee rate | https://www.sec.gov/rules/other/2022/34-94644.pdf |
| Release 34-96724 (2023), Section 31 fee rate | https://www.sec.gov/rules/other/2023/34-96724.pdf |
| Release 34-99973 (2024), Section 31 fee rate | https://www.sec.gov/files/rules/other/2024/34-99973.pdf |
| Release 34-102779 (2025), Section 31 fee rate | https://www.sec.gov/files/rules/other/2025/34-102779.pdf |
| Release 34-104909 (2026), Section 31 fee rate | https://www.sec.gov/files/rules/other/2026/34-104909.pdf |

### FINRA Trading Activity Fee

| Title | URL |
|---|---|
| Regulatory Notice 12-31 (TAF rate from 2012-07-01) | https://www.finra.org/rules-guidance/notices/12-31 |
| SR-FINRA-2020-032, notice of filing and immediate effectiveness (Federal Register, 2020-10-20) | https://www.finra.org/sites/default/files/2020-10/NOF%20IMM%20EFF%20FINRA-2020-032.pdf |
| SR-FINRA-2024-019 | https://www.finra.org/sites/default/files/2024-11/sr-finra-2024-019.pdf |
| FINRA Fee Adjustment Schedule (SR-FINRA-2024-019) | https://www.finra.org/rules-guidance/rule-filings/sr-finra-2024-019/fee-adjustment-schedule |
| SR-FINRA-2026-021 (TAF fee holiday from 2026-10-01) | https://www.finra.org/sites/default/files/2026-09/SR-FINRA-2026-021.pdf |
| Section 1 - Member Regulatory Fees (FINRA rulebook; web.archive.org snapshot of 2020-08-04) | https://web.archive.org/web/20200804223028/https://www.finra.org/rules-guidance/rulebooks/corporate-organization/section-1-member-regulatory-fees |

### Strategy paper

| Title | URL |
|---|---|
| Baltussen, Da, Lammers & Martens (2021), "Hedging demand and market intraday momentum", Journal of Financial Economics 142, 377-403, DOI 10.1016/j.jfineco.2021.04.029 | https://academicweb.nd.edu/~zda/intramom.pdf |
