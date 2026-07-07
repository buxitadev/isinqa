# isinqa

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/buxita)

This project is built in my spare time and is continuously maintained and
extended. If it's useful to you, I'd be thrilled about a small donation!
https://ko-fi.com/buxita

Fetch and look up ISIN codes for Qatari stock companies listed on the Qatar
Stock Exchange (QSE / Bourse Doha).

## Data sources

Qatar has no free public API run by its own ISIN-issuing authority - unlike
Turkey's isinturkiye.com.tr, Edaa (Qatar Central Securities Depository) only
publishes a plain company-contact-details PDF with no ISINs in it. There's
also no reliable fuzzy security-search API for Qatari equities: the obvious
candidate (Business Insider's search, used internally by `yfinance`'s
`Ticker.isin`) collides with similarly-named foreign entities - it maps
ticker `QNBK` to Qatar National Bank's *Egyptian* affiliate instead of the
actual Qatari share, which would silently poison the dataset.

So this tool combines two sources instead:

- **Company list** (ticker, name) via [stockanalysis.com](https://stockanalysis.com/list/qatar-stock-exchange/) - a server-rendered table of all ~55 QSE-listed companies, fetched live.
- **ISIN codes** via a curated table baked into `isinqa.py` (`CURATED_ISINS`) - hand-researched from cbonds.com and investing.com, with every single entry individually cross-checked against Yahoo Finance's public search endpoint (which accepts an ISIN directly as the query and returns the matching ticker/name/exchange). All 55 companies listed as of 2026-07 are covered and verified this way.

New listings won't be in `CURATED_ISINS` yet - `fetch` marks them
`UNRESOLVED` so you know to look them up and add them (see the comment in
the source).

## Install

```bash
pip install -r requirements.txt
```

Requires Python 3.10+.

## Usage

```bash
# Build the full CSV from the live company list + curated ISINs
python isinqa.py fetch

# Look up a single company by ticker, name fragment, or ISIN (in either direction)
python isinqa.py lookup QNBK
python isinqa.py lookup "german"
python isinqa.py lookup QA0006929895
```

`lookup` reads from a local `isin_liste.csv` if present (instant, no
network) and falls back to a live query otherwise - ISIN-to-company via
Yahoo Finance's public search endpoint.

## Notes

- Uses `truststore` to fall back to the OS certificate store if the bundled
  `certifi` CAs fail to verify (common behind corporate proxies/antivirus
  TLS inspection).
- If stockanalysis.com changes its page structure, `fetch` will fail to find
  the companies table - open the page in a browser to check what changed.
- To add a newly-listed company: find its ISIN (cbonds.com/stocks/ pages
  encode it directly in the URL; investing.com equity profiles show it under
  "ISIN:"), verify it with `python isinqa.py lookup <ISIN>` (it should
  resolve back to the right ticker via Yahoo), then add it to
  `CURATED_ISINS` in `isinqa.py`.
