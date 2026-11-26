"""Korean-market DataClient for ai-hedge-fund, built on Naver Finance.

Implements the DataClient protocol (hedge_fund/data/protocol.py) for KRX
tickers (6-digit codes) plus the KOSDAQ / KOSPI indices as benchmarks.

Sources (all public, no key):
  prices      api.finance.naver.com/siseJson.naver   (adjusted daily OHLCV)
  financials  m.stock.naver.com/api/stock/<code>/finance/{annual,quarter}
  market cap  m.stock.naver.com/api/stocks/marketValue/<market>

Point-in-time rules (approximations, stated so nobody mistakes them for
exchange filing timestamps):
  * annual report for fiscal year Y      -> public (Y+1)-03-31
  * quarterly report for quarter ending Q -> public Q + 45 days
  * trailing-twelve-month rows are the four-quarter sum where Naver has all
    four quarters, otherwise the annual figure at fiscal year end.
  * historical market cap = adjusted close x today's share count.
Consensus (estimate) columns are always dropped.

Not provided (return empty / None): news, insider trades, earnings
surprises (no historical consensus), screener.
"""

from __future__ import annotations

import ast
import time
from datetime import date, timedelta

import requests

from hedge_fund.data.models import (
    CompanyFacts,
    Earnings,
    EarningsRecord,
    FinancialMetrics,
    Price,
    PriceSnapshot,
)

INDICES = {"KOSDAQ", "KOSPI"}
_UA = {"User-Agent": "Mozilla/5.0"}


def _num(text):
    if text is None:
        return None
    text = str(text).replace(",", "").strip()
    if text in ("", "-", "N/A"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _period_end(key: str) -> str:
    """'202609' -> '2026-09-30'."""
    y, m = int(key[:4]), int(key[4:6])
    nxt = date(y + (m == 12), m % 12 + 1, 1)
    return (nxt - timedelta(days=1)).isoformat()


def _shift_quarter(key: str, back: int) -> str:
    y, m = int(key[:4]), int(key[4:6])
    idx = y * 12 + (m - 1) - 3 * back
    return f"{idx // 12}{idx % 12 + 1:02d}"


class NaverKRClient:
    def __init__(self, timeout: float = 20.0) -> None:
        self._s = requests.Session()
        self._s.headers.update(_UA)
        self._timeout = timeout
        self._price_cache: dict[str, list[Price]] = {}
        self._fin_cache: dict[str, dict] = {}
        self._shares: dict[str, float] = {}
        self._names: dict[str, str] = {}
        self._markets: dict[str, str] = {}

    # context manager parity with FDClient
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._s.close()

    # ------------------------------------------------------------------ http
    def _get(self, url: str, **params):
        last = None
        for attempt in range(4):
            try:
                r = self._s.get(url, params=params, timeout=self._timeout)
                r.raise_for_status()
                return r
            except requests.RequestException as exc:  # fail loud after retries
                last = exc
                time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"Naver request failed: {url} {params}: {last}")

    # ---------------------------------------------------------------- market
    def load_ranking(self, market: str = "KOSDAQ", pages: int = 2) -> list[dict]:
        """Market-cap ranking; also records share counts and names."""
        rows = []
        for page in range(1, pages + 1):
            data = self._get(
                f"https://m.stock.naver.com/api/stocks/marketValue/{market}",
                page=page, pageSize=50,
            ).json()
            for s in data["stocks"]:
                code = s["itemCode"]
                close = _num(s["closePrice"])
                mv = _num(s["marketValue"])  # 억원
                if close and mv:
                    self._shares[code] = mv * 1e8 / close
                self._names[code] = s["stockName"]
                self._markets[code] = market
                rows.append(s)
        return rows

    def name(self, ticker: str) -> str:
        return self._names.get(ticker, ticker)

    # ---------------------------------------------------------------- prices
    def _all_prices(self, ticker: str) -> list[Price]:
        if ticker in self._price_cache:
            return self._price_cache[ticker]
        today = date.today()
        text = self._get(
            "https://api.finance.naver.com/siseJson.naver",
            symbol=ticker, requestType=1, timeframe="day",
            startTime=(today - timedelta(days=365 * 4)).strftime("%Y%m%d"),
            endTime=today.strftime("%Y%m%d"),
        ).text
        rows = ast.literal_eval(text.strip())
        bars = []
        for row in rows[1:]:
            d, o, h, l, c, v = row[:6]
            if not c or c <= 0:
                continue
            o = o or c
            h = h or max(o, c)
            l = l or min(o, c)
            bars.append(Price(
                open=float(o), high=float(h), low=float(l), close=float(c),
                volume=int(v or 0), time=f"{d[:4]}-{d[4:6]}-{d[6:8]}",
            ))
        if not bars:
            raise RuntimeError(f"no price history for {ticker}")
        self._price_cache[ticker] = bars
        return bars

    def get_prices(self, ticker, start_date, end_date, interval="day", interval_multiplier=1, **kwargs):
        if interval != "day":
            raise NotImplementedError("NaverKRClient serves daily bars only")
        return [b for b in self._all_prices(ticker) if start_date <= b.time[:10] <= end_date]

    def _close_on_or_before(self, ticker: str, day: str) -> float | None:
        best = None
        for b in self._all_prices(ticker):
            if b.time[:10] <= day:
                best = b.close
            else:
                break
        return best

    def get_snapshot(self, ticker):
        bars = self._all_prices(ticker)
        last, prev = bars[-1], bars[-2] if len(bars) > 1 else bars[-1]
        return PriceSnapshot(
            ticker=ticker, price=last.close, time=last.time + "T06:30:00Z",
            day_change=last.close - prev.close,
            day_change_percent=(last.close / prev.close - 1) * 100 if prev.close else None,
        )

    def get_market_cap(self, ticker, end_date):
        shares = self._shares.get(ticker)
        close = self._close_on_or_before(ticker, end_date)
        return shares * close if shares and close else None

    # ------------------------------------------------------------ financials
    def _finance(self, ticker: str) -> dict:
        if ticker in self._fin_cache:
            return self._fin_cache[ticker]
        out = {}
        for kind in ("annual", "quarter"):
            info = self._get(f"https://m.stock.naver.com/api/stock/{ticker}/finance/{kind}").json()
            info = info.get("financeInfo") or {}
            actual = [t["key"] for t in info.get("trTitleList", []) if t.get("isConsensus") == "N"]
            table = {}
            for row in info.get("rowList", []):
                table[row["title"]] = {k: _num(v.get("value")) for k, v in row["columns"].items() if k in actual}
            out[kind] = {"keys": sorted(actual), "rows": table}
        self._fin_cache[ticker] = out
        return out

    def _rows(self, ticker: str) -> list[dict]:
        """Every period we can state, as plain dicts (amounts in KRW)."""
        fin = self._finance(ticker)
        periods = []

        def g(kind, title, key):
            return fin[kind]["rows"].get(title, {}).get(key)

        # Annual rows (fiscal year = trailing twelve months at year end)
        akeys = fin["annual"]["keys"]
        for i, k in enumerate(akeys):
            prev = akeys[i - 1] if i > 0 else None
            rev, prev_rev = g("annual", "매출액", k), g("annual", "매출액", prev) if prev else None
            ni_c = g("annual", "지배주주순이익", k) or g("annual", "당기순이익", k)
            prev_ni = (g("annual", "지배주주순이익", prev) or g("annual", "당기순이익", prev)) if prev else None
            periods.append(dict(
                key=k, kind="annual",
                filing_date=f"{int(k[:4]) + 1}-03-31",
                revenue=rev, op=g("annual", "영업이익", k), ni=g("annual", "당기순이익", k), ni_c=ni_c,
                eps=g("annual", "EPS", k), bps=g("annual", "BPS", k),
                roe=g("annual", "ROE", k), de=g("annual", "부채비율", k), quick=g("annual", "당좌비율", k),
                revenue_growth=(rev / prev_rev - 1) if rev and prev_rev and prev_rev > 0 else None,
                earnings_growth=(ni_c / prev_ni - 1) if ni_c is not None and prev_ni and prev_ni > 0 else None,
            ))

        # Quarter-derived TTM rows (only where four actual quarters exist,
        # and not at fiscal year end, where the annual row already stands)
        qkeys = fin["quarter"]["keys"]
        qset = set(qkeys)
        for k in qkeys:
            window = [_shift_quarter(k, b) for b in range(4)]
            if not all(w in qset for w in window) or k in akeys:
                continue

            def ttm(title):
                vals = [g("quarter", title, w) for w in window]
                return None if any(v is None for v in vals) else sum(vals)

            q_end = date.fromisoformat(_period_end(k))
            periods.append(dict(
                key=k, kind="ttm",
                filing_date=(q_end + timedelta(days=45)).isoformat(),
                revenue=ttm("매출액"), op=ttm("영업이익"), ni=ttm("당기순이익"),
                ni_c=ttm("지배주주순이익") if ttm("지배주주순이익") is not None else ttm("당기순이익"),
                eps=ttm("EPS"), bps=g("quarter", "BPS", k),
                roe=g("quarter", "ROE", k), de=g("quarter", "부채비율", k), quick=g("quarter", "당좌비율", k),
                revenue_growth=None, earnings_growth=None,
            ))
        periods.sort(key=lambda p: p["key"], reverse=True)
        return periods

    def get_financial_metrics(self, ticker, end_date, period="ttm", limit=10):
        out = []
        for p in self._rows(ticker):
            if p["filing_date"] > end_date[:10]:
                continue
            price = self._close_on_or_before(ticker, p["filing_date"])
            shares = self._shares.get(ticker)
            mcap = price * shares if price and shares else None
            rev = p["revenue"]
            eps, bps = p["eps"], p["bps"]
            out.append(FinancialMetrics(
                ticker=ticker,
                report_period=_period_end(p["key"]),
                period="ttm" if p["kind"] == "ttm" else "annual",
                currency="KRW",
                filing_date=p["filing_date"],
                market_cap=mcap,
                price_to_earnings_ratio=(price / eps) if price and eps and eps > 0 else None,
                price_to_book_ratio=(price / bps) if price and bps and bps > 0 else None,
                price_to_sales_ratio=(mcap / (rev * 1e8)) if mcap and rev and rev > 0 else None,
                operating_margin=(p["op"] / rev) if p["op"] is not None and rev else None,
                net_margin=(p["ni"] / rev) if p["ni"] is not None and rev else None,
                return_on_equity=p["roe"] / 100 if p["roe"] is not None else None,
                debt_to_equity=p["de"] / 100 if p["de"] is not None else None,
                quick_ratio=p["quick"] / 100 if p["quick"] is not None else None,
                revenue_growth=p["revenue_growth"],
                earnings_growth=p["earnings_growth"],
                earnings_per_share=eps,
                book_value_per_share=bps,
            ))
            if len(out) >= limit:
                break
        return out

    # ------------------------------------------------------------- the rest
    def get_company_facts(self, ticker):
        if ticker in INDICES:
            return CompanyFacts(ticker=ticker, name=ticker, exchange="KRX")
        return CompanyFacts(ticker=ticker, name=self._names.get(ticker),
                            exchange=self._markets.get(ticker, "KRX"), location="KR")

    def get_news(self, ticker, end_date, start_date=None, limit=1000):
        return []

    def get_insider_trades(self, ticker, end_date, start_date=None, limit=1000):
        return []

    def get_earnings(self, ticker) -> Earnings | None:
        return None

    def get_earnings_history(self, ticker, limit=12) -> list[EarningsRecord]:
        return []

    def screen(self, as_of, filters, *, order_by=None, limit=100):
        raise NotImplementedError("no Korean screener; pass an explicit universe")

    def screener_fields(self):
        raise NotImplementedError("no Korean screener")
