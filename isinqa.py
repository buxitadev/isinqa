"""
isinqa - Fetches and looks up ISIN codes for Qatari stock companies
listed on the Qatar Stock Exchange (QSE / Bourse Doha).

Unlike Turkey (isinturkiye.com.tr), Qatar has no free public API run by its
ISIN-issuing authority: Edaa (Qatar Central Securities Depository) only
publishes a plain company-contact-details PDF, no ISINs. There's also no
Business-Insider-style fuzzy security search that reliably covers Qatari
equities (it collides with similarly-named foreign entities, e.g. it maps
ticker QNBK to Qatar National Bank's *Egyptian* affiliate instead of the
actual Qatari QNBK share - confirmed while building this tool).

So this tool combines two sources instead:

  - Company list (ticker, name):  stockanalysis.com/list/qatar-stock-exchange/
                                   (fetched live - catches new listings)
  - ISIN per ticker:               a curated table below, hand-researched and
                                   individually cross-checked against Yahoo
                                   Finance's public search endpoint (which
                                   accepts an ISIN directly as the query and
                                   returns the matching ticker/name/exchange).
                                   All 55 QSE-listed companies as of 2026-07
                                   are covered and verified this way.

Two modes:

  fetch    Combines the live company list with the curated ISIN table and
           writes the result to a CSV file. Newly-listed companies not yet
           in the curated table are written with status UNRESOLVED - open
           an issue/PR to add their ISIN once you've found and verified it.

  lookup   Targeted single lookup in either direction:
             - Ticker       (e.g. QNBK)         -> name + ISIN
             - Name snippet (e.g. german)       -> matching companies + ISIN
             - ISIN         (e.g. QA0006929895) -> ticker + name
           Checks an existing local CSV first (instant, no network), falls
           back to a live query if needed (Yahoo Finance search for the
           ISIN direction).
"""

from __future__ import annotations

import argparse
import csv
import io
import re
import sys
from pathlib import Path

try:
    # Falls back to the OS certificate store (Windows/macOS/Linux) instead
    # of the bundled certifi CAs. Helps when a corporate firewall or
    # antivirus product intercepts TLS with its own certificate
    # ("CERTIFICATE_VERIFY_FAILED: unable to get local issuer").
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass

import httpx
import pandas as pd

COMPANY_LIST_URL = "https://stockanalysis.com/list/qatar-stock-exchange/"
YAHOO_SEARCH_URL = "https://query1.finance.yahoo.com/v1/finance/search"
YAHOO_SUFFIX = ".QA"     # Yahoo Finance / QSE ticker suffix (exchange "DOH")

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
}

ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")

FIELDNAMES = ["ticker", "name", "isin", "status"]

# Hand-researched, individually verified against Yahoo Finance's search
# endpoint (ISIN -> ticker/name/exchange=DOH must match). Sources: cbonds.com
# stock pages (URL itself encodes the ISIN) and investing.com equity
# profiles. Covers all 55 QSE-listed companies as of 2026-07.
CURATED_ISINS: dict[str, str] = {
    "QNBK": "QA0006929895",
    "IQCD": "QA000A0KD6K3",
    "QIBK": "QA0006929853",
    "ORDS": "QA0007227737",
    "QGTS": "QA000A0KD6L1",
    "ERES": "QA000A0NE8B4",
    "IGRD": "QA0006UVF886",
    "MARK": "QA000A0M8VM3",
    "DUBK": "QA000B982PM1",
    "QIIK": "QA0006929879",
    "CBQK": "QA0007227752",
    "QEWS": "QA0006929812",
    "MPHC": "QA000VSUG130",
    "QFLS": "QA0001200771",
    "QNNS": "QA0007227695",
    "VFQS": "QA000A0Q5NE9",
    "ABQK": "QA0001200748",
    "QAMC": "QA000M2522L9",
    "BRES": "QA000A0KD6J5",
    "DHBK": "QA0006929770",
    "QATI": "QA0006929838",
    "AHCS": "QA000A0NCQB1",
    "GISS": "QA000A0Q6LH4",
    "ZHCD": "QA0006929788",
    "QFBQ": "QA000PLE37B1",
    "UDCD": "QA000A0KD6M9",
    "BLDN": "QA000T98R9J4",
    "MERS": "QA000A0YDSW8",
    "MCCS": "QA000A0NBGK5",
    "MEZA": "QA000PK2KD10",
    "QNCD": "QA0007227687",
    "QIGD": "QA000A0NA0T7",
    "MCGS": "QA0006929754",
    "QGRI": "QA0006929820",
    "DOHI": "QA0007227794",
    "GWCS": "QA000A0KD6H9",
    "QISI": "QA0006929861",
    "QIMD": "QA0006929846",
    "SIIS": "QA0007227745",
    "BEMA": "QA000LB5T4U2",
    "QLMI": "QA000QLM0003",
    "AKHI": "QA0006929762",
    "MFMS": "QA000YI47FK6",
    "MRDS": "QA000A1C6VZ0",
    "MHAR": "QA000IGXGS07",
    "MKDM": "QA000BD0VCK4",
    "NLCS": "QA000A0KD6Q0",
    "WDAM": "QA000A0KD6N7",
    "DBIS": "QA000A0KD6P2",
    "TQES": "QA0004J80UC0",
    "IHGS": "QA000A1C6VS5",
    "QGMD": "QA0001200763",
    "QCFS": "QA0006929796",
    "FALH": "QA0006H60SJ0",
    "QOIS": "QA000A0NCQA3",
}


def is_isin(query: str) -> bool:
    return bool(ISIN_RE.match(query.strip().upper()))


def classify(rows: dict[str, dict]) -> None:
    """Sets/updates the 'status' column for every row (in place).

    STOCK       - ISIN present
    UNRESOLVED  - no ISIN in the curated table yet (likely a new listing)
    """
    for row in rows.values():
        row["status"] = "STOCK" if row.get("isin") else "UNRESOLVED"


# --------------------------------------------------------------------------
# Company list: stockanalysis.com (server-rendered HTML table, no JS needed)
# --------------------------------------------------------------------------

def fetch_company_list() -> list[dict]:
    resp = httpx.get(COMPANY_LIST_URL, headers=HTTP_HEADERS, timeout=30, follow_redirects=True)
    resp.raise_for_status()

    tables = pd.read_html(io.StringIO(resp.text))
    for df in tables:
        cols = [str(c).strip().lower() for c in df.columns]
        if any("symbol" in c for c in cols) and any("company" in c for c in cols):
            symbol_col = next(c for c in df.columns if "symbol" in str(c).lower())
            name_col = next(c for c in df.columns if "company" in str(c).lower())
            companies = []
            for _, row in df.iterrows():
                ticker = str(row[symbol_col]).strip().upper()
                name = str(row[name_col]).strip()
                if ticker and ticker.upper() != "NAN":
                    companies.append({"ticker": ticker, "name": name})
            if companies:
                return companies

    raise RuntimeError(f"Could not find a companies table on {COMPANY_LIST_URL} "
                        "(page structure may have changed)")


# --------------------------------------------------------------------------
# ISIN -> ticker/name: Yahoo Finance's public search endpoint
# --------------------------------------------------------------------------

def lookup_isin_live(isin: str) -> dict | None:
    resp = httpx.get(YAHOO_SEARCH_URL, params={"q": isin}, headers=HTTP_HEADERS, timeout=15)
    resp.raise_for_status()
    for quote in resp.json().get("quotes") or []:
        symbol = quote.get("symbol", "")
        if symbol.upper().endswith(YAHOO_SUFFIX) or quote.get("exchange") == "DOH":
            ticker = symbol.split(".")[0]
            name = quote.get("longname") or quote.get("shortname") or ""
            return {"ticker": ticker, "name": name, "isin": isin}
    return None


def search_ticker_live(query: str) -> list[dict]:
    """Name/ticker -> candidate QSE companies, via Yahoo Finance search."""
    resp = httpx.get(YAHOO_SEARCH_URL, params={"q": query}, headers=HTTP_HEADERS, timeout=15)
    resp.raise_for_status()
    matches = []
    for quote in resp.json().get("quotes") or []:
        symbol = quote.get("symbol", "")
        if symbol.upper().endswith(YAHOO_SUFFIX) or quote.get("exchange") == "DOH":
            matches.append({
                "ticker": symbol.split(".")[0],
                "name": quote.get("longname") or quote.get("shortname") or "",
            })
    return matches


# --------------------------------------------------------------------------
# fetch: complete list
# --------------------------------------------------------------------------

def load_existing(output_path: Path) -> dict[str, dict]:
    if not output_path.exists():
        return {}
    with output_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        return {row["ticker"]: row for row in reader}


def write_all(output_path: Path, rows: dict[str, dict]) -> None:
    tmp_path = output_path.with_suffix(".tmp")
    with tmp_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES, extrasaction="ignore")
        writer.writeheader()
        for ticker in sorted(rows):
            row = rows[ticker]
            writer.writerow({name: row.get(name, "") for name in FIELDNAMES})
    tmp_path.replace(output_path)


def cmd_fetch(args: argparse.Namespace) -> int:
    output_path = Path(args.output)

    print(f"Loading company list from {COMPANY_LIST_URL} ...")
    try:
        companies = fetch_company_list()
    except Exception as exc:
        print(f"Could not load company list: {exc}", file=sys.stderr)
        return 1

    if args.limit:
        companies = companies[: args.limit]

    results: dict[str, dict] = {}
    for company in companies:
        ticker = company["ticker"]
        results[ticker] = {
            "ticker": ticker,
            "name": company["name"],
            "isin": CURATED_ISINS.get(ticker, ""),
        }

    classify(results)
    write_all(output_path, results)

    ok = sum(1 for r in results.values() if r["isin"])
    print(f"Done: {ok}/{len(results)} companies with ISIN saved to {output_path}.")
    unresolved = [t for t, r in results.items() if not r["isin"]]
    if unresolved:
        print(f"No ISIN in the curated table for {len(unresolved)} companies "
              f"(likely newly listed): {', '.join(sorted(unresolved))}")
        print("Research their ISIN (e.g. via cbonds.com or investing.com), verify it "
              "with 'lookup <isin>', and add it to CURATED_ISINS in isinqa.py.")

    return 0


# --------------------------------------------------------------------------
# lookup: targeted single lookup in either direction
# --------------------------------------------------------------------------

def cmd_lookup(args: argparse.Namespace) -> int:
    query = args.query.strip()
    csv_path = Path(args.csv)
    rows = list(load_existing(csv_path).values()) if csv_path.exists() else []

    if is_isin(query):
        isin = query.upper()
        for row in rows:
            if row.get("isin", "").upper() == isin:
                print(f"{row['ticker']}\t{row['name']}\t{isin}")
                return 0
        for ticker, candidate_isin in CURATED_ISINS.items():
            if candidate_isin.upper() == isin:
                print(f"{ticker}\t(not in local CSV - run 'fetch' for the full name)\t{isin}")
                return 0
        print(f"'{isin}' not found locally, querying Yahoo Finance live ...")
        try:
            hit = lookup_isin_live(isin)
        except Exception as exc:
            print(f"Live query failed: {exc}", file=sys.stderr)
            return 1
        if hit:
            print(f"{hit['ticker']}\t{hit['name']}\t{hit['isin']}")
            return 0
        print("No company found with this ISIN.")
        return 1

    # Ticker or name search
    query_norm = query.upper()
    matches = [
        row for row in rows
        if query_norm == row["ticker"].upper() or query_norm in row["name"].upper()
    ]
    if not matches and not rows:
        print(f"No local CSV found ({csv_path}), querying live ...")
        try:
            matches = search_ticker_live(query)
        except Exception as exc:
            print(f"Live query failed: {exc}", file=sys.stderr)
            return 1

    if not matches:
        print(f"No company found for '{query}'.")
        return 1

    for row in matches:
        isin = row.get("isin") or CURATED_ISINS.get(row["ticker"].upper(), "")
        print(f"{row['ticker']}\t{row['name']}\t{isin}")

    return 0


# --------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command")

    p_fetch = sub.add_parser("fetch", help="Build the full CSV from the live company list + curated ISINs")
    p_fetch.add_argument("-o", "--output", default="isin_liste.csv",
                          help="Path to the output file (default: isin_liste.csv)")
    p_fetch.add_argument("--limit", type=int, default=None,
                          help="Only process the first N companies (for testing)")
    p_fetch.set_defaults(func=cmd_fetch)

    p_lookup = sub.add_parser("lookup", help="Look up a single company by ticker/name/ISIN")
    p_lookup.add_argument("query", help="Ticker (QNBK), company name/snippet (german), or ISIN (QA0006929895)")
    p_lookup.add_argument("--csv", default="isin_liste.csv",
                           help="Existing CSV from 'fetch' as a fast offline source (default: isin_liste.csv)")
    p_lookup.set_defaults(func=cmd_lookup)

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        return 1

    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
