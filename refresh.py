#!/usr/bin/env python3
"""Refresh the public data snapshot inside allocation-model.html.

Standard library only. No API keys, no accounts, no installs.
Run from the folder that holds allocation-model.html:

    python3 refresh.py                  # full refresh
    python3 refresh.py --retry-missing  # fetch only the series that failed last time, or that this version adds
    python3 refresh.py --max-minutes 20 # stop starting new requests after 20 minutes
    python3 refresh.py --diagnose       # one timed test request per source and method; saves nothing
    python3 refresh.py --reuse          # put an existing snapshot.json into this page; fetches nothing
    python3 refresh.py --keep-old       # full refresh that keeps the previous data for any series that fails

With a free FRED API key in the FRED_API_KEY environment variable, FRED series come from FRED's API,
with the public download as backup. The key is never printed or saved.
    python3 refresh.py --allow-python   # also try Python's own HTTPS client after curl

If multpl.com cannot be reached, the S&P 500 price, CAPE, dividend yield and earnings come from
Robert Shiller's monthly data as published by datahub.io (GitHub datasets/s-and-p-500); the page
names that source. Sales per share has no key-free alternative and stays missing.

Requests go one at a time with short pauses. With curl present: curl over HTTP/1.1 with curl's
own User-Agent, then with this script's name, then curl's default protocol. Python's client is
used only without curl or with --allow-python. Certificate verification stays on throughout.
Timeouts: 8 s to connect, 20 s per transfer, 60 s per series across retries. Ctrl-C stops the
run and still saves what was fetched, with the rest marked missing.

Sources (all public, key-free):
  FRED, Federal Reserve Bank of St. Louis   fred.stlouisfed.org/graph/fredgraph.csv
  multpl.com (S&P 500 price, Shiller CAPE, dividend yield, earnings, sales tables)
  Yahoo Finance chart endpoint (weekly adjusted closes of exchange-traded and mutual funds)

Every series records its source, URL, first and last observation and status, so the
page can flag anything stale or missing. A source that fails is recorded as missing;
nothing is filled in or estimated in its place.
"""
import datetime as dt
import html as htmlmod
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = os.path.join(HERE, 'allocation-model.html')
# An honest client name. v1 to v3 sent a desktop-browser string; sites with bot screening can
# stall such requests when the rest of the request does not look like a browser.
UA = 'generic-allocation-model-refresh/9 (read-only; public data)'

# ---------------------------------------------------------------- series lists
FRED_MONTHLY = {
    'GS1': '1-year Treasury constant maturity, monthly',
    'GS2': '2-year Treasury constant maturity, monthly',
    'GS3': '3-year Treasury constant maturity, monthly',
    'GS5': '5-year Treasury constant maturity, monthly',
    'GS7': '7-year Treasury constant maturity, monthly',
    'GS10': '10-year Treasury constant maturity, monthly',
    'GS20': '20-year Treasury constant maturity, monthly',
    'GS30': '30-year Treasury constant maturity, monthly',
    'TB3MS': '3-month Treasury bill, secondary market, monthly',
    'EXPINF5YR': 'Cleveland Fed 5-year expected inflation, monthly',
    'CPIAUCSL': 'CPI, all urban consumers, monthly',
    'BAA10YM': "Moody's Baa yield less 10-year Treasury, monthly",
    'T5YIEM': '5-year breakeven inflation, monthly',
}
FRED_DAILY = {
    'DGS1': '1-year Treasury, daily', 'DGS2': '2-year Treasury, daily', 'DGS3': '3-year Treasury, daily',
    'DGS5': '5-year Treasury, daily', 'DGS7': '7-year Treasury, daily', 'DGS10': '10-year Treasury, daily',
    'DGS20': '20-year Treasury, daily', 'DGS30': '30-year Treasury, daily',
    'DTB3': '3-month Treasury bill, daily', 'T5YIE': '5-year breakeven inflation, daily',
    'BAA10Y': "Moody's Baa less 10-year Treasury, daily",
}
MULTPL = {
    'spx': ('s-p-500-historical-prices/table/by-month', 'S&P 500 price, monthly average of daily closes'),
    'cape': ('shiller-pe/table/by-month', 'Shiller CAPE, monthly'),
    'dy': ('s-p-500-dividend-yield/table/by-month', 'S&P 500 dividend yield, monthly'),
    'eps': ('s-p-500-earnings/table/by-month', 'S&P 500 trailing 12-month earnings per share, monthly'),
}
# S&P 500 sales per share: DQYDJ's monthly series from 1946 first (long enough for normalized P/E),
# multpl's quarterly table (from about 2001) if DQYDJ cannot be read.
SPS_NAME = 'S&P 500 trailing 12-month sales per share, monthly'
DQYDJ_URL = 'https://dqydj.com/sp-500-ps-ratio/'
DQYDJ_SRC = ('DQYDJ, S&P 500 price-to-sales ratio (S&P Dow Jones Indices quarterly sales from 2000; '
             'DQYDJ estimates before 2000 and for the latest quarters)')
MULTPL_SPS = 'https://www.multpl.com/s-p-500-sales/table/by-quarter'
# Weekly fund histories. Roles drive the model; names are descriptive only.
TICKERS = {
    # book proxies
    'VTI': 'US total stock market', 'SPY': 'S&P 500', 'VXUS': 'Total international stock',
    'VEU': 'All-world ex-US', 'EFA': 'Developed ex-US', 'SHY': 'Treasury 1-3 year', 'IEI': 'Treasury 3-7 year',
    'IEF': 'Treasury 7-10 year', 'TLH': 'Treasury 10-20 year', 'TLT': 'Treasury 20+ year',
    'SUB': 'Short-term national muni', 'SHM': 'Short-term muni', 'MUB': 'National muni',
    'MLN': 'Long national muni', 'TIP': 'TIPS', 'LQD': 'Investment-grade corporate',
    'BIL': 'Treasury bills 1-3 month', 'SHV': 'Short Treasury',
    # bond funds the fixed income model buys (the iShares funds above stand in for their earlier years)
    'VGSH': 'Vanguard Short-Term Treasury ETF', 'VGIT': 'Vanguard Intermediate-Term Treasury ETF',
    'VGLT': 'Vanguard Long-Term Treasury ETF', 'VWSUX': 'Vanguard Ultra-Short-Term Tax-Exempt Admiral',
    'VMLUX': 'Vanguard Limited-Term Tax-Exempt Admiral', 'VWIUX': 'Vanguard Intermediate-Term Tax-Exempt Admiral',
    'VWLUX': 'Vanguard Long-Term Tax-Exempt Admiral', 'VTIP': 'Vanguard Short-Term Inflation-Protected Securities ETF',
    'STIP': 'iShares 0-5 Year TIPS',
    # hedge candidates
    'GLD': 'Gold', 'DBC': 'Broad commodities', 'XLE': 'Energy sector', 'GDX': 'Gold miners',
    'UUP': 'Long US dollar', 'SH': 'Inverse S&P 500', 'BTAL': 'Anti-beta (long low, short high beta)',
    'AQMIX': 'Managed futures mutual fund', 'DBMF': 'Managed futures ETF', 'KMLM': 'Managed futures ETF (trend)',
    'TAIL': 'Treasuries plus S&P 500 puts', 'PFIX': 'Rate-rise hedge (payer swaptions)',
    # dislocation universe and benchmark
    'ACWI': 'Global equities (benchmark)', 'VT': 'Global equities (benchmark fallback)',
    'XLB': 'Materials', 'XLF': 'Financials', 'XLI': 'Industrials', 'XLK': 'Technology',
    'XLP': 'Consumer staples', 'XLU': 'Utilities', 'XLV': 'Health care', 'XLY': 'Consumer discretionary',
    'XLRE': 'Real estate', 'XLC': 'Communication services', 'SMH': 'Semiconductors', 'IBB': 'Biotechnology',
    'KRE': 'Regional banks', 'ITB': 'Home builders', 'XRT': 'Retail', 'XME': 'Metals and mining',
    'OIH': 'Oil services', 'IGV': 'Software', 'IWM': 'US small caps', 'IWD': 'US large value',
    'IWF': 'US large growth', 'USMV': 'US minimum volatility', 'EWJ': 'Japan', 'EWG': 'Germany',
    'EWU': 'United Kingdom', 'EWC': 'Canada', 'EWA': 'Australia', 'EWZ': 'Brazil', 'EWW': 'Mexico',
    'EWH': 'Hong Kong', 'EWS': 'Singapore', 'EWT': 'Taiwan', 'EWY': 'South Korea', 'EWI': 'Italy',
    'EWP': 'Spain', 'EWQ': 'France', 'EWL': 'Switzerland', 'EWN': 'Netherlands', 'EWD': 'Sweden',
    'INDA': 'India', 'FXI': 'China large caps', 'EZA': 'South Africa', 'EPOL': 'Poland', 'EIDO': 'Indonesia',
    '^GSPC': 'S&P 500 index (latest close)',
}


# ---------------------------------------------------------------- fetching
CURL_CONNECT, CURL_MAX = 8, 20       # seconds: connection, whole transfer (the files are small)
PY_MAX = 20                          # seconds: hard cap on one Python request
SERIES_BUDGET = 60                   # seconds: most one series may spend across all retries
PAUSE = {'fred': 0.5, 'multpl': 1.0, 'yahoo': 0.5}   # polite gaps between requests, one at a time
VERBOSE = {'on': True}


def _curl_cmd(url, http1, ua, timeout=None):
    """curl with normal certificate verification (never -k / --insecure).
    ua=None keeps curl's own User-Agent, the request a plain `curl URL` makes."""
    t = timeout or CURL_MAX
    cmd = ['curl', '-sS', '--fail', '-L', '--connect-timeout', str(min(CURL_CONNECT, t)), '-m', str(t)]
    if http1:
        cmd.append('--http1.1')
    if ua:
        cmd += ['-A', ua]
    return cmd + [url]


def _curl_get(url, http1, ua=None):
    out = subprocess.run(_curl_cmd(url, http1, ua), capture_output=True, timeout=CURL_MAX + 10)
    if out.returncode == 0 and out.stdout:
        return out.stdout.decode('utf-8', 'replace')
    msg = out.stderr.decode('utf-8', 'replace').strip().splitlines()
    raise RuntimeError(f'curl exit {out.returncode}' + (f': {msg[-1]}' if msg else ''))


def _urllib_get(url):
    """Python's HTTPS client, run in a thread so a stalled connection cannot hold the run."""
    box = {}

    def work():
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': '*/*'})
            with urllib.request.urlopen(req, timeout=max(5, PY_MAX - 5)) as r:
                box['text'] = r.read().decode('utf-8', 'replace')
        except Exception as e:  # noqa: BLE001
            box['err'] = e
    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(PY_MAX)
    if th.is_alive():
        raise TimeoutError(f'no answer within {PY_MAX}s')
    if 'err' in box:
        raise box['err']
    return box['text']


FRED_KEY = os.environ.get('FRED_API_KEY', '').strip()   # optional; read from the environment, never printed or saved
HOST_FAILS = {}                                          # series in a row that a host refused this run
HOST_LIMIT = 3


def _scrub(text):
    return text.replace(FRED_KEY, '***') if FRED_KEY else text


def fred_api_url(sid, start=None):
    q = dict(series_id=sid, api_key=FRED_KEY, file_type='json')
    if start:
        q['observation_start'] = start
    return 'https://api.stlouisfed.org/fred/series/observations?' + urllib.parse.urlencode(q)


class Transports:
    """With curl present: curl over HTTP/1.1 with curl's own User-Agent (the request that works
    by hand), then the same with this script's name, then curl's default protocol. Python's own
    client is used only when curl is absent, or with --allow-python. A method that fails three
    times in a row is set aside for the rest of the run, unless nothing else is left."""
    GET = {
        'curl http/1.1': lambda u: _curl_get(u, True),
        'curl http/1.1 named': lambda u: _curl_get(u, True, UA),
        'curl': lambda u: _curl_get(u, False),
        'python': _urllib_get,
    }
    allow_python = False

    def __init__(self):
        self.reset()

    def reset(self):
        self.has_curl = shutil.which('curl') is not None
        self.fails = {k: 0 for k in self.GET}
        self.used = {}

    def order(self):
        if self.has_curl:
            names = ['curl http/1.1', 'curl http/1.1 named', 'curl'] + (['python'] if self.allow_python else [])
        else:
            names = ['python']
        healthy = [n for n in names if self.fails[n] < 3]
        return healthy or names


T = Transports()
LAST = {'via': None}


def _short(e):
    t = str(e).strip().splitlines()
    return (t[-1] if t else type(e).__name__)[:160]


def _note(msg):
    if VERBOSE['on']:
        print(msg, flush=True)


def fetch(url, tries=2, budget=SERIES_BUDGET):
    """GET a URL as text: bounded retries with backoff, certificate checks always on.
    Every failed attempt is printed at once, so a slow source is visible, not silent."""
    errs, t0 = {}, time.monotonic()
    host = urllib.parse.urlparse(url).netloc
    if HOST_FAILS.get(host, 0) >= HOST_LIMIT:
        raise RuntimeError(f'skipped: {host} refused the last {HOST_LIMIT} series this run')
    k = 0
    for k in range(tries):
        for name in T.order():
            left = budget - (time.monotonic() - t0)
            if left <= 0:
                break
            a0 = time.monotonic()
            try:
                text = T.GET[name](url)
                T.fails[name] = 0
                T.used[name] = T.used.get(name, 0) + 1
                LAST['via'] = name
                HOST_FAILS[host] = 0
                return text
            except Exception as e:  # noqa: BLE001
                T.fails[name] += 1
                errs[name] = _scrub(_short(e))
                _note(f'        {name} failed after {time.monotonic() - a0:.0f}s: {errs[name][:90]}')
        if time.monotonic() - t0 >= budget:
            errs['budget'] = f'gave up after {int(time.monotonic() - t0)}s'
            break
        if k < tries - 1:
            time.sleep(min(2 * 2 ** k, 6))
    HOST_FAILS[host] = HOST_FAILS.get(host, 0) + 1
    raise RuntimeError(f'failed after {k + 1} round(s); ' + '; '.join(f'{n}: {m}' for n, m in errs.items()))


def diagnose():
    """One request per source and method, 15-second cap each, timing and HTTP status printed.
    Nothing is saved."""
    probes = [('FRED', 'https://fred.stlouisfed.org/graph/fredgraph.csv?id=GS1'),
              ('multpl', 'https://www.multpl.com/shiller-pe/table/by-month'),
              ('DQYDJ', DQYDJ_URL),
              ('Yahoo', 'https://query1.finance.yahoo.com/v8/finance/chart/SPY?range=5d&interval=1d')]
    if FRED_KEY:
        probes.insert(1, ('FRED API', fred_api_url('GS1', '2026-01-01')))
    has_curl = shutil.which('curl') is not None
    print(f'curl: {shutil.which("curl") or "not found"}')
    if has_curl:
        v = subprocess.run(['curl', '--version'], capture_output=True).stdout.decode().splitlines()
        print('  ' + (v[0] if v else '?'))
    for label, url in probes:
        print(f'{label}: {_scrub(url)}')
        if has_curl:
            for name, http1, ua in (('curl http/1.1, curl\'s own name', True, None), ('curl http/1.1, script name', True, UA),
                                    ('curl default protocol', False, None)):
                cmd = _curl_cmd(url, http1, ua, timeout=15)
                cmd = cmd[:-1] + ['-o', os.devnull, '-w', '%{http_code} %{http_version} %{size_download}B %{time_total}s'] + cmd[-1:]
                t0 = time.monotonic()
                try:
                    out = subprocess.run(cmd, capture_output=True, timeout=25)
                    res = out.stdout.decode().strip() or '-'
                    err = out.stderr.decode().strip().splitlines()
                    print(f'  {name:32s} exit {out.returncode}  {res}' + (f'  {_scrub(err[-1])[:80]}' if out.returncode and err else ''))
                except subprocess.TimeoutExpired:
                    print(f'  {name:32s} no answer in {time.monotonic() - t0:.0f}s')
        t0 = time.monotonic()
        try:
            global PY_MAX
            keep, PY_MAX = PY_MAX, 15
            txt = _urllib_get(url)
            print(f'  {"python":32s} ok  {len(txt)}B {time.monotonic() - t0:.1f}s')
        except Exception as e:  # noqa: BLE001
            print(f'  {"python":32s} failed after {time.monotonic() - t0:.0f}s: {_scrub(_short(e))[:90]}')
        finally:
            PY_MAX = keep
        time.sleep(1)


# ---------------------------------------------------------------- parsers
def parse_fred_json(text):
    """FRED API series/observations JSON -> list of (YYYY-MM-DD, float). '.' is skipped."""
    data = json.loads(text)
    if 'observations' not in data:
        raise ValueError(_scrub(str(data.get('error_message', 'no observations in the FRED API reply')))[:160])
    out = []
    for o in data['observations']:
        v = str(o.get('value', '')).strip()
        if v in ('', '.'):
            continue
        try:
            out.append((str(o['date'])[:10], float(v)))
        except (ValueError, KeyError):
            continue
    return out


def parse_fred_csv(text):
    """FRED fredgraph.csv -> list of (YYYY-MM-DD, float). '.' and blanks are skipped."""
    lines = [l.strip() for l in text.strip().splitlines() if l.strip()]
    if not lines or ',' not in lines[0]:
        raise ValueError('not a FRED CSV')
    out = []
    for l in lines[1:]:
        d, _, v = l.partition(',')
        v = v.strip()
        if v in ('', '.'):
            continue
        try:
            out.append((d.strip()[:10], float(v)))
        except ValueError:
            continue
    return out


MONTHS = {m: i for i, m in enumerate(['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'], 1)}


def parse_multpl_table(text):
    """multpl.com table page -> list of (YYYY-MM-DD, float), oldest first."""
    m = re.search(r'<table[^>]*id="datatable"[^>]*>(.*?)</table>', text, re.S | re.I)
    body = m.group(1) if m else text
    out = []
    for row in re.findall(r'<tr[^>]*>(.*?)</tr>', body, re.S | re.I):
        cells = re.findall(r'<td[^>]*>(.*?)</td>', row, re.S | re.I)
        if len(cells) < 2:
            continue
        ds = htmlmod.unescape(re.sub(r'<[^>]+>', '', cells[0])).strip()
        vs = htmlmod.unescape(re.sub(r'<[^>]+>', '', cells[1]))
        dm = re.match(r'([A-Z][a-z]{2})\s+(\d{1,2}),\s+(\d{4})', ds)
        vm = re.search(r'-?[\d,]*\.?\d+', vs.replace(' ', ' '))
        if not dm or not vm:
            continue
        try:
            d = dt.date(int(dm.group(3)), MONTHS[dm.group(1)], int(dm.group(2)))
            out.append((d.isoformat(), float(vm.group(0).replace(',', ''))))
        except (KeyError, ValueError):
            continue
    out.sort()
    return out


def parse_dqydj_ps(text):
    """DQYDJ price-to-sales page -> [(YYYY-MM-01, TTM sales per share)], oldest first.
    The sales column is found by its header; months are written MM-YYYY."""
    best = []
    for tbl in re.findall(r'<table[^>]*>(.*?)</table>', text, re.S | re.I):
        heads = [htmlmod.unescape(re.sub(r'<[^>]+>', '', h)).strip().lower() for h in re.findall(r'<th[^>]*>(.*?)</th>', tbl, re.S | re.I)]
        if not heads:   # header written as an ordinary first row
            first = re.search(r'<tr[^>]*>(.*?)</tr>', tbl, re.S | re.I)
            heads = [htmlmod.unescape(re.sub(r'<[^>]+>', '', h)).strip().lower() for h in re.findall(r'<td[^>]*>(.*?)</td>', first.group(1), re.S | re.I)] if first else []
        col = next((i for i, h in enumerate(heads) if 'sales' in h and 'price' not in h), None)
        if col is None:
            continue
        out = []
        for row in re.findall(r'<tr[^>]*>(.*?)</tr>', tbl, re.S | re.I):
            cells = [htmlmod.unescape(re.sub(r'<[^>]+>', '', c)).strip() for c in re.findall(r'<td[^>]*>(.*?)</td>', row, re.S | re.I)]
            if len(cells) <= col:
                continue
            dm = re.match(r'(\d{1,2})[-/](\d{4})$', cells[0])
            vm = re.search(r'-?[\d,]*\.?\d+', cells[col].replace('$', ''))
            if not dm or not vm or not 1 <= int(dm.group(1)) <= 12:
                continue
            v = float(vm.group(0).replace(',', ''))
            if v > 0:
                out.append((f'{dm.group(2)}-{int(dm.group(1)):02d}-01', v))
        if len(out) > len(best):
            best = out
    if len(best) < 120:
        raise ValueError(f'sales table not found ({len(best)} rows)')
    best.sort()
    return best


SHILLER_URL = 'https://raw.githubusercontent.com/datasets/s-and-p-500/main/data/data.csv'
SHILLER_SRC = ('Robert J. Shiller data, via datahub.io core/s-and-p-500 '
               '(GitHub datasets/s-and-p-500, ODC-PDDL)')
SHILLER_FIELDS = {'spx': 'SP500', 'cape': 'PE10', 'eps': 'Earnings'}


def parse_shiller_csv(text):
    """Shiller monthly CSV -> {key: [(YYYY-MM-01, value)]} for spx, cape, eps and dy.
    Blank cells (Shiller's publication lag) are left out, never filled."""
    import csv
    import io
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows or 'SP500' not in rows[0] or 'PE10' not in rows[0]:
        raise ValueError('not the Shiller S&P 500 CSV')
    out = {k: [] for k in ('spx', 'cape', 'eps', 'dy')}
    num = lambda v: float(v) if v not in (None, '') else None  # noqa: E731
    for r in rows:
        d = (r.get('Date') or '')[:10]
        if not re.match(r'\d{4}-\d{2}-\d{2}$', d):
            continue
        for k, col in SHILLER_FIELDS.items():
            v = num(r.get(col))
            if v is not None:
                out[k].append((d, v))
        p, dv = num(r.get('SP500')), num(r.get('Dividend'))
        if p and dv is not None:
            out['dy'].append((d, 100.0 * dv / p))
    return out


SHILLER_CACHE = {}


def shiller_fallback(key):
    """Fetch the Shiller CSV once per run and return (obs, url) for spx, cape, eps or dy."""
    if 'data' not in SHILLER_CACHE:
        try:
            SHILLER_CACHE['data'] = parse_shiller_csv(fetch(SHILLER_URL))
        except Exception as e:  # noqa: BLE001
            SHILLER_CACHE['data'] = e
    d = SHILLER_CACHE['data']
    if isinstance(d, Exception):
        raise d
    return d.get(key, []), SHILLER_URL


def parse_yahoo_chart(text):
    """Yahoo v8 chart JSON -> list of (YYYY-MM-DD, adjusted close)."""
    j = json.loads(text)
    res = (j.get('chart') or {}).get('result')
    if not res:
        err = (j.get('chart') or {}).get('error')
        raise ValueError(f'no result: {err}')
    r = res[0]
    ts = r.get('timestamp') or []
    ind = r.get('indicators') or {}
    adj = (ind.get('adjclose') or [{}])[0].get('adjclose')
    close = (ind.get('quote') or [{}])[0].get('close')
    vals = adj if adj else close
    if not ts or not vals:
        raise ValueError('empty series')
    out = []
    for t, v in zip(ts, vals):
        if v is None:
            continue
        out.append((dt.datetime.utcfromtimestamp(t).date().isoformat(), float(v)))
    return out


# ---------------------------------------------------------------- helpers
def week_key(iso):
    """Friday of the week containing the date."""
    d = dt.date.fromisoformat(iso)
    return (d + dt.timedelta(days=(4 - d.weekday()))).isoformat()


def sig(x, n=6):
    return None if x is None else float(f'{x:.{n}g}')


def months_between(a, b):
    ya, ma = int(a[:4]), int(a[5:7])
    yb, mb = int(b[:4]), int(b[5:7])
    out = []
    while (ya, ma) <= (yb, mb):
        out.append(f'{ya:04d}-{ma:02d}')
        ma += 1
        if ma == 13:
            ya, ma = ya + 1, 1
    return out


def status_entry(sid, name, src, url, obs, err=None):
    if err or not obs:
        return dict(id=sid, name=name, source=src, url=url, status='missing', error=_scrub(str(err or 'no observations')))
    return dict(id=sid, name=name, source=src, url=url, status='ok', first=obs[0][0], last=obs[-1][0], n=len(obs))


# ---------------------------------------------------------------- build
def tasks():
    """Every request the refresh makes, in order."""
    today = dt.date.today()
    start = (today - dt.timedelta(days=75)).isoformat()
    out = []
    for sid, name in FRED_MONTHLY.items():
        out.append(('fred_m', sid, name, f'https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}'))
    for sid, name in FRED_DAILY.items():
        out.append(('fred_d', sid, name, f'https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd={start}'))
    for key, (path, name) in MULTPL.items():
        out.append(('multpl', key, name, f'https://www.multpl.com/{path}'))
    out.append(('dqydj', 'sps', SPS_NAME, DQYDJ_URL))
    for t, name in TICKERS.items():
        q = urllib.parse.quote(t)
        if t == '^GSPC':
            url = f'https://query1.finance.yahoo.com/v8/finance/chart/{q}?range=1mo&interval=1d'
        else:
            url = (f'https://query1.finance.yahoo.com/v8/finance/chart/{q}?period1=725846400'
                   f'&period2={int(time.time())}&interval=1wk&events=div%2Csplit&includeAdjustedClose=true')
        out.append(('yahoo', t, name, url))
    return out


SOURCE = {'fred_m': 'FRED, Federal Reserve Bank of St. Louis', 'fred_d': 'FRED, Federal Reserve Bank of St. Louis',
          'multpl': 'multpl.com', 'yahoo': 'Yahoo Finance', 'dqydj': DQYDJ_SRC}


def build(log=None, only=None, max_minutes=30):
    """Fetch every series (or only the ids in `only`). Stops cleanly on Ctrl-C or when the time
    budget runs out; whatever was not fetched is recorded as missing with the reason."""
    log = log or (lambda m: print(m, flush=True))
    T.reset()
    HOST_FAILS.clear()
    today = dt.date.today()
    status, monthly, latest, weekly, wkeys = [], {}, {}, {}, set()
    todo = [x for x in tasks() if only is None or x[1] in only]
    t_end = time.monotonic() + 60 * max_minutes
    stopped = None
    for n, (kind, sid, name, url) in enumerate(todo, 1):
        if stopped is None and time.monotonic() > t_end:
            stopped = f'not attempted: the {max_minutes}-minute time budget ran out'
        if stopped:
            status.append(dict(id=sid, name=name, source=SOURCE[kind], url=url, status='missing', error=stopped))
            continue
        fb = None
        try:
            LAST['via'] = None
            try:
                if kind == 'yahoo':
                    try:
                        obs = parse_yahoo_chart(fetch(url, tries=2))
                    except Exception:  # noqa: BLE001
                        obs = parse_yahoo_chart(fetch(url.replace('query1', 'query2'), tries=2))
                elif kind == 'dqydj':
                    try:
                        obs = parse_dqydj_ps(fetch(url))
                    except Exception as e1:  # noqa: BLE001
                        log(f'        DQYDJ failed ({_short(e1)[:70]}); trying multpl')
                        try:
                            obs = parse_multpl_table(fetch(MULTPL_SPS))
                            if not obs:
                                raise ValueError('no rows parsed')
                        except Exception as e2:  # noqa: BLE001
                            raise RuntimeError(f'DQYDJ: {_short(e1)}; multpl: {_short(e2)}')
                        fb = dict(source='multpl.com (quarterly, from about 2001)', url=MULTPL_SPS, fallback_for='DQYDJ', primary_error=_short(e1))
                elif kind == 'multpl':
                    try:
                        obs = parse_multpl_table(fetch(url))
                        if not obs:
                            raise ValueError('no rows parsed')
                    except Exception as e1:  # noqa: BLE001
                        if sid not in ('spx', 'cape', 'eps', 'dy'):
                            raise
                        log(f'        multpl failed ({_short(e1)[:70]}); trying the Shiller dataset')
                        try:
                            obs, url2 = shiller_fallback(sid)
                        except Exception as e2:  # noqa: BLE001
                            raise RuntimeError(f'multpl: {_short(e1)}; Shiller dataset: {_short(e2)}')
                        fb = dict(source=SHILLER_SRC, url=url2, fallback_for='multpl.com', primary_error=_short(e1))
                else:
                    obs = None
                    if FRED_KEY:
                        start = urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get('cosd', [None])[0]
                        try:
                            obs = parse_fred_json(fetch(fred_api_url(sid, start), tries=2))
                            LAST['via'] = 'FRED API, ' + (LAST['via'] or '')
                        except Exception as e1:  # noqa: BLE001
                            log(f'        FRED API failed ({_scrub(_short(e1))[:70]}); trying the FRED download')
                            try:
                                obs = parse_fred_csv(fetch(url))
                            except Exception as e2:  # noqa: BLE001
                                raise RuntimeError(_scrub(f'FRED API: {_short(e1)}; FRED download: {_short(e2)}'))
                    if obs is None:
                        obs = parse_fred_csv(fetch(url))
                err = None if obs else 'no rows parsed'
            except KeyboardInterrupt:
                raise
            except Exception as e:  # noqa: BLE001
                obs, err = [], e
        except KeyboardInterrupt:
            stopped = 'not attempted: the run was stopped'
            status.append(dict(id=sid, name=name, source=SOURCE[kind], url=url, status='missing', error='stopped while fetching'))
            log('\n  Stopped. Saving what was fetched; the rest is marked missing.')
            continue
        st = status_entry(sid, name, SOURCE[kind], url, obs, err)
        if fb and st['status'] == 'ok':
            st.update(fb)
        if st['status'] == 'ok' and LAST['via']:
            st['via'] = LAST['via']
        status.append(st)
        if kind == 'fred_m':
            monthly[sid] = {d[:7]: v for d, v in obs}
        elif kind == 'fred_d':
            if obs:
                latest[sid] = dict(date=obs[-1][0], value=obs[-1][1])
        elif kind in ('multpl', 'dqydj'):
            monthly[sid] = {d[:7]: v for d, v in obs}
            if obs:
                latest['multpl_' + sid] = dict(date=obs[-1][0], value=obs[-1][1])
        elif sid == '^GSPC':
            if obs:
                latest['spx'] = dict(date=obs[-1][0], value=obs[-1][1])
        elif obs:
            d = {}
            for day, v in obs:
                d[week_key(day)] = v  # last bar in the week wins
            weekly[sid] = d
            wkeys.update(d.keys())
        detail = st.get('last', '') + (f'  via {st["via"]}' if st.get('via') else '') if st['status'] == 'ok' else st.get('error', '')
        log(f'  [{n:3d}/{len(todo)}] {sid:10s} {st["status"]:8s} {detail}')
        try:
            time.sleep(PAUSE.get('fred' if kind.startswith('fred') else kind, 1.0))
        except KeyboardInterrupt:
            stopped = 'not attempted: the run was stopped'
            log('\n  Stopped. Saving what was fetched; the rest is marked missing.')

    # monthly grid
    grid = months_between('1946-01', today.isoformat()[:7])
    ms = {}
    for k, d in monthly.items():
        col = [d.get(m) for m in grid]
        if k == 'sps':  # carry quarterly sales into the next two months
            last, age = None, 99
            for i, v in enumerate(col):
                if v is not None:
                    last, age = v, 0
                else:
                    age += 1
                    if last is not None and age <= 3:
                        col[i] = last
        ms[k.lower() if k.isupper() else k] = [sig(v) for v in col]
    wgrid = sorted(k for k in wkeys if k >= '1993-01-01')
    wpx = {t: [sig(d.get(k)) for k in wgrid] for t, d in weekly.items()}
    return dict(
        schema=1,
        generated=dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
        monthly=dict(months=grid, series=ms),
        latest=latest,
        weekly=dict(weeks=wgrid, px=wpx),
        names={k: v for k, v in TICKERS.items()},
        status=status,
        transports=dict(T.used),
    )


def write_into_page(snap, page=PAGE):
    with open(page, encoding='utf-8') as f:
        doc = f.read()
    blob = json.dumps(snap, separators=(',', ':'), allow_nan=False).replace('</', '<\\/')
    pat = re.compile(r'(<script id="snapshot" type="application/json">)(.*?)(</script>)', re.S)
    if not pat.search(doc):
        raise SystemExit('Snapshot block not found in allocation-model.html')
    doc = pat.sub(lambda m: m.group(1) + blob + m.group(3), doc, count=1)
    tmp = page + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(doc)
    os.replace(tmp, page)


def merge(old, new, ids):
    """Fold a partial snapshot (the retried ids) into the previous full one."""
    out = json.loads(json.dumps(old))
    # monthly: union of month grids, re-index every series
    om, nm = old['monthly']['months'], new['monthly']['months']
    grid = sorted(set(om) | set(nm))
    def reidx(months, arr):
        d = dict(zip(months, arr))
        return [d.get(m) for m in grid]
    ser = {k: reidx(om, v) for k, v in old['monthly']['series'].items()}
    ok_ids = {s['id'] for s in new['status'] if s['status'] == 'ok'}
    for k, v in new['monthly']['series'].items():
        src = k.upper() if k.upper() in FRED_MONTHLY else k
        if src in ok_ids:
            ser[k] = reidx(nm, v)
    out['monthly'] = dict(months=grid, series=ser)
    # latest readings
    for k, v in new['latest'].items():
        out['latest'][k] = v
    # weekly: union of week grids
    ow, nw = old['weekly']['weeks'], new['weekly']['weeks']
    wgrid = sorted(set(ow) | set(nw))
    def widx(weeks, arr):
        d = dict(zip(weeks, arr))
        return [d.get(w) for w in wgrid]
    px = {t: widx(ow, a) for t, a in old['weekly']['px'].items()}
    for t, a in new['weekly']['px'].items():
        if t in ok_ids or t not in px:      # a failed ticker keeps its earlier prices
            px[t] = widx(nw, a)
    out['weekly'] = dict(weeks=wgrid, px=px)
    # status: replace the retried ids
    newst = {s['id']: s for s in new['status']}
    out['status'] = [newst.get(s['id'], s) if s['id'] in ids else s for s in old['status']]
    seen = {s['id'] for s in out['status']}
    out['status'] += [s for s in new['status'] if s['id'] not in seen]   # series this version adds
    out['names'] = {**old.get('names', {}), **new.get('names', {})}
    out['generated'] = new['generated']
    out['retried'] = dict(at=new['generated'], ids=sorted(ids))
    return out


def main(argv):
    if not os.path.exists(PAGE):
        raise SystemExit(f'Put refresh.py next to allocation-model.html (looked in {HERE}).')
    if '--reuse' in argv:
        with open(os.path.join(HERE, 'snapshot.json'), encoding='utf-8') as f:
            write_into_page(json.load(f))
        print('The existing snapshot.json was written into allocation-model.html; nothing was fetched.'); return
    if '--diagnose' in argv:
        diagnose(); return
    T.allow_python = '--allow-python' in argv
    snapfile = os.path.join(HERE, 'snapshot.json')
    mx = 30
    if '--max-minutes' in argv:
        mx = max(1, int(argv[argv.index('--max-minutes') + 1]))
    if '--retry-missing' in argv:
        if not os.path.exists(snapfile):
            raise SystemExit('No snapshot.json yet: run python3 refresh.py once first.')
        with open(snapfile, encoding='utf-8') as f:
            old = json.load(f)
        have = {s['id'] for s in old['status']}
        ids = {s['id'] for s in old['status'] if s['status'] != 'ok'}
        ids |= {x[1] for x in tasks() if x[1] not in have}     # series this version adds
        if not ids:
            write_into_page(old)
            print('Nothing is missing. The existing snapshot was written into allocation-model.html.'); return
        print(f'Fetching {len(ids)} missing or new series: {", ".join(sorted(ids))}')
        snap = merge(old, build(only=ids, max_minutes=mx), ids)
    elif '--keep-old' in argv and os.path.exists(snapfile):
        # scheduled runs: fetch everything, but keep the previous data for any series that fails this time;
        # the page then flags it as stale from its last date rather than as missing
        with open(snapfile, encoding='utf-8') as f:
            old = json.load(f)
        new = build(max_minutes=mx)
        got = {s['id'] for s in new['status'] if s['status'] == 'ok'}
        kept = sorted(s['id'] for s in old['status'] if s['status'] == 'ok' and s['id'] not in got)
        snap = merge(old, new, got)
        snap['status'] += [s for s in new['status'] if s['id'] not in {x['id'] for x in snap['status']}]
        snap.pop('retried', None)
        snap.pop('kept', None)          # a note from an earlier run does not carry over
        if kept:
            snap['kept'] = dict(at=new['generated'], ids=kept)
            print(f'Kept the earlier data for {len(kept)} series that failed this run: {", ".join(kept)}')
    else:
        print(f'Pulling public data (FRED, multpl, Yahoo Finance), one request at a time. Usually 3 to 6 minutes; stops by {mx} minutes. Ctrl-C saves what is done.')
        snap = build(max_minutes=mx)
    ok = sum(1 for s in snap['status'] if s['status'] == 'ok')
    bad = [s['id'] for s in snap['status'] if s['status'] != 'ok']
    with open(snapfile, 'w', encoding='utf-8') as f:
        json.dump(snap, f, separators=(',', ':'))
    write_into_page(snap)
    if snap.get('transports'):
        print('Fetched via: ' + ', '.join(f'{k} {v}' for k, v in snap['transports'].items()))
    kept = len(snap.get('kept', {}).get('ids', []))
    print(f'Done: {ok - kept} series fetched{f", {kept} kept from the last run" if kept else ""}, {len(bad)} missing{": " + ", ".join(bad) if bad else ""}.')
    if bad:
        print('Missing series are flagged on the page. To retry only those: python3 refresh.py --retry-missing')
    print('Open allocation-model.html in a browser.')


if __name__ == '__main__':
    main(sys.argv[1:])
