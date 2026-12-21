# MJJ KISS (Keep It Simple Stupid): Generic Allocation Model

A self-contained page that sets a target allocation across equities, bonds, cash and hedges with the MACRO / MICRO / Model 3 framework, on public data only.

## Updating from an earlier run
Keep the earlier folder as it is. Unzip this version and copy the earlier folder's `snapshot.json` into it. Then, in this folder:
- `python3 refresh.py --retry-missing` fetches only the series still missing, plus any this version adds, and merges them in (version 7 added nine bond funds; version 8 reads sales per share from DQYDJ; version 9 adds no series), or
- `python3 refresh.py --reuse` puts that snapshot into this page and fetches nothing. The new funds then show as missing: muni fund yields stay at their SEC-yield date, and Model 3 uses the older iShares funds for those lines.
Open this folder's `allocation-model.html`. Settings saved in the browser by earlier versions start fresh once, because the muni settings changed.

## Bonds and munis
Four maturity buckets, each with a Treasury fund (VGSH, VGIT, IEF, VGLT) and a national muni fund (VWSUX, VMLUX, VWIUX, VWLUX). Each fund is scored on yield after tax plus roll-down after tax.
- Treasury yields: the FRED curve at the fund's reference maturity, less expenses.
- Muni yields: each fund's 30-day SEC yield (Vanguard fund pages, 1 Dec 2026 by default), moved by the fund's price change since that date divided by its duration. Free of federal tax, taxed by the state.
- Muni roll-down: from the AAA muni curve, entered as a percent of the Treasury yield at 2, 5, 10 and 30 years. The defaults are the Bloomberg BVAL AAA curve of 13 Nov 2026 over Treasuries that day, as published by New York Life Investments (58.8 / 60.8 / 66.3 / 89.7%). The five-year ratio also sets the muni yield in MACRO. The page flags the reading once it is over 45 days old.
- Muni discount: each muni fund's yield as a percent of the Treasury yield at the same duration. Munis take a bucket when it is at least the muni discount required, set per bucket in Settings (default 65%, just above the after-tax breakeven of about 64% at the default tax rates). Scores (yield after tax plus roll-down after tax) and the muni advantage are shown for reference and set the bucket weights. Treasuries, TIPS included, hold at least the Treasury floor, taken from the buckets where munis clear the required discount by least.
- TIPS open only when the five-year breakeven sits below expected inflation by at least a margin (default 25 bps, set in Settings). The margin allows for tax: in a taxable account the inflation adjustment is taxed each year as ordinary income, so TIPS hedge only part of an inflation surprise after tax.
- TIPS, when open, replace a share of the short buckets with short TIPS (VTIP) and of the longer buckets with broad TIPS (TIP). Bucket limits are 10% to 40%, widened to 5% to 55% when the duration target needs it.
There is no key-free feed for muni SEC yields or the AAA curve: both are dated readings built into the page, and the bond table shows each fund's yield as a percent of Treasuries. Munis are considered in taxable accounts only; "Use munis" turns them off.

## Defaults
Bands: equities 30–70%, bonds 20–70%, cash 2–15%, hedges and other 0–10%. Taxes: federal 37%, qualified dividends 20%, net investment income tax 3.8%, state 7%. Fixed income: duration 1 to 15 years, Treasury floor 30%, TIPS 50% of Treasuries when the breakeven sits at least 25 bps below expected inflation, credit sleeve up to 10% when the Baa spread ranks above the 80th percentile, muni discount required 65% in every bucket. Equities: international 15% of core equity, dislocation sleeve up to 5% in 2.5% positions. Reset all settings returns to these.

## Valuation
The equity yield averages the CAPE earnings yield and the normalized earnings yield (sales per share at the 10-year average margin). Sales per share comes from DQYDJ's monthly series from 1946: S&P Dow Jones Indices' quarterly sales from 2000, DQYDJ's own estimates before 2000 and for the latest quarters. If DQYDJ cannot be read, multpl's quarterly table is used; it starts around 2001, too short for the 30-year ranking, so the equity yield then uses CAPE alone and the page says so.

## Use
1. Unzip; keep `allocation-model.html` and `refresh.py` in the same folder. In Terminal, `cd` into it.
2. Optional, 1 to 2 minutes: `python3 refresh.py --diagnose` sends one timed request per source and method and prints HTTP status, size and time. It saves nothing.
3. `python3 refresh.py`. Usually 2 to 5 minutes; each line shows progress, and any failed attempt is printed as it happens. It never starts new requests after 30 minutes (`--max-minutes N`).
4. If anything is reported missing: `python3 refresh.py --retry-missing` re-fetches only those and merges them in.
5. Open `allocation-model.html`. Missing or stale series are flagged on the page, and anything that needs them is shown as unavailable.

Ctrl-C stops a run and still saves what was fetched; the rest is marked missing.

## Network behavior
One request at a time, with short pauses (0.5 s FRED and Yahoo, 1 s multpl). With curl present, each request tries: curl over HTTP/1.1 with curl's own User-Agent (the same request as a plain `curl URL`), then curl over HTTP/1.1 with this script's name, then curl's default protocol. Python's own HTTPS client is used only when curl is absent, or with `--allow-python`. A method that fails three times in a row is set aside for the rest of the run. Timeouts: 8 s to connect, 20 s per transfer, 60 s per series across all retries. Certificate verification stays on throughout (no `-k`). Public, read-only sources; the script identifies itself honestly and does not pose as a browser.

## Sources
FRED (Treasury yields, bills, Cleveland Fed expected inflation, CPI, Baa spread, breakevens); multpl.com (S&P 500 price, CAPE, dividend yield, earnings), with Robert Shiller's monthly data via datahub.io (GitHub datasets/s-and-p-500, ODC-PDDL) in their place when multpl cannot be reached; DQYDJ (sales per share; no license is stated on its page), with multpl as its fallback; Yahoo Finance chart endpoint (weekly adjusted closes of public funds used as asset-class proxies, hedge candidates and the dislocation universe); built-in dated readings for muni fund SEC yields (Vanguard) and the AAA muni curve (Bloomberg BVAL via New York Life Investments).

## dev/
Source (`src/`), tests (`tests/`) and `preview-synthetic-data.html`, a layout preview filled with random test data (marked as such on the page; not market data). `python3 dev/src/build.py out.html` rebuilds the page from source (paths inside the scripts point at the original build folder; adjust before reuse).

## The website
A scheduled job runs `python3 refresh.py --keep-old` every morning, saves the new snapshot here and publishes the page. A series that fails on a given day keeps its earlier data, and the page marks it stale from its last date. FRED series come from FRED's API using a free key stored as the repository secret FRED_API_KEY (Settings, Secrets and variables, Actions); without it, or if the API fails, the job falls back to FRED's public download. To refresh by hand, open the Actions tab, choose "Refresh data and publish" and press "Run workflow".
