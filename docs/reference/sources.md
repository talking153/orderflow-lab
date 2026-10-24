# Sources

| Source | Used for | How it was read | Verified |
|---|---|---|---|
| Baltussen, Da, Lammers, Martens (2021), "Hedging demand and market intraday momentum", JFE 142, 377–403, DOI 10.1016/j.jfineco.2021.04.029. PDF: https://academicweb.nd.edu/~zda/intramom.pdf | S2 definitions (r_ROD Eq. 2, timing rule Eq. 12, sample period, costs remark) | PDF downloaded 2026-10-19, text extracted with pdftotext -layout, read by the Foreman | Definitions of r_ROD, the timing rule, the sample period and the cost remark checked against the text. Table 6 numbers NOT extracted |
| orb-sip reports/2026-10-13_phase1c_alpaca.md | Alpaca Basic plan: 200 req/min, 15-min SIP rule, feed=sip works on free keys | Read from orb-sip (read-only) | As documented there; to be re-checked against Alpaca docs in Phase 1 |
| Alpaca Market Data docs (trades, quotes, bars, meta/conditions, auctions; condition codes) | Phase 1 | Raw .md pages via curl, 2026-10-19 (P1.4) | See docs/reference/alpaca_api.md (quotes spot-checked by the Foreman) |
| nyse_calendar.csv and regulatory_fees.csv (copied byte-identical from orb-sip, P1.2) | ofl/calendar_nyse.py, ofl/costs.py | Their source list is docs/reference/sources_calendar_fees.md (byte copy of orb-sip docs/reference/sources.md, 2026-10-19). Note: ofl/calendar_nyse.py line 2 says "docs/reference/sources.md" — in this project that pointer resolves via this row | As documented in orb-sip. COVERAGE: calendar 2023-12-25 → 2026-09-07 only; fees from 2023 only — NOT enough for S2 (2016 →) |
