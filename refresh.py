"""Build the public dashboard from its checked-in demo and end-of-day feeds."""
import csv
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from html.parser import HTMLParser
import json
import math
import os
from pathlib import Path
import re
import subprocess
from urllib.request import Request, urlopen
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
ARCHIVE = "https://raw.githubusercontent.com/srijankarki07/nepse-data/main/data/"
INDEX = "https://raw.githubusercontent.com/binayabaral/nepal-market-data/main/data/nepse/NEPSE_INDEX.csv"
BOOK_CLOSE = "https://nepseiq.com/book-closure"
ADJUSTED_HISTORY = "https://www.nepsealpha.com/trading/1/history"
BOOK_HEADERS = ["Stock", "Book closes", "For", "Fiscal year", "AGM"]


def fetch(url):
    request = Request(url, headers={"User-Agent": "NEPSE-Portfolio-Pages/1.0"})
    with urlopen(request, timeout=35) as response:
        return response.read(8_000_000).decode("utf-8-sig")


def script_pattern(name):
    return re.compile(r'(<script id="' + re.escape(name) + r'" type="application/json">)([\s\S]*?)(</script>)')


def get_data(page, name):
    return json.loads(script_pattern(name).search(page).group(2))


def set_data(page, name, value):
    safe_json = json.dumps(value, separators=(",", ":"), ensure_ascii=False).replace("<", r"\u003c")
    return script_pattern(name).sub(lambda m: m[1] + safe_json + m[3], page, count=1)


def apply_published_portfolio(page, path):
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(snapshot, dict) or snapshot.get("version") != 1 or "portfolio" not in snapshot:
        raise ValueError("Unsupported portfolio snapshot format")
    portfolio = snapshot["portfolio"]
    if portfolio is None:
        return page
    if not isinstance(portfolio, dict) or not portfolio.get("trades") or not all(
        isinstance(portfolio.get(key), kind)
        for key, kind in (("trades", list), ("cashFlows", list), ("feed", dict),
                          ("manual", dict), ("benchmark", dict))
    ):
        raise ValueError("Invalid portfolio snapshot")
    if not get_data(page, "snapshot-meta"):
        raise ValueError("Refusing to use an editable dashboard template")
    return set_data(page, "journal-data", portfolio)


class TableRows(HTMLParser):
    def __init__(self, markup):
        super().__init__()
        self.rows = []
        self.row = self.cell = None
        self.feed(markup)

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = []
        if tag in ("th", "td") and self.row is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("th", "td") and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        if tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None


def book_rows(markup, today):
    result = set()
    recognized = False
    for row in TableRows(markup).rows:
        if row == BOOK_HEADERS:
            recognized = True
            continue
        if not recognized or len(row) != len(BOOK_HEADERS) or not re.fullmatch(r"[A-Z0-9.\-]{1,24}", row[0]):
            continue
        try:
            closing = datetime.strptime(row[1], "%a %d %b %Y").date()
        except ValueError:
            continue
        if today - timedelta(days=90) <= closing <= today + timedelta(days=365):
            result.add((row[0], closing))
    if not result:
        raise ValueError("no verified Gregorian book-close rows")
    return [[symbol, f"{closing.day} {closing:%b %Y}"] for symbol, closing in sorted(result)]


def closing_prices(raw, today, symbol=None):
    prices = {}
    for row in csv.DictReader(raw.splitlines()):
        if symbol is not None and row.get("symbol") != symbol:
            continue
        try:
            day = date.fromisoformat(row.get("date") or row["published_date"])
            close = float(row.get("unadjusted_close", row.get("close", "")))
        except (KeyError, ValueError):
            continue
        if day <= today and math.isfinite(close) and close > 0:
            prices[day.isoformat()] = close
    return prices


def adjusted_prices(symbol, cutoff):
    def epoch(day):
        return int(datetime.combine(day, time.min, tzinfo=timezone.utc).timestamp())

    query = urlencode({"symbol": symbol, "resolution": "1D", "currencyCode": "NRS",
                       "from": epoch(cutoff - timedelta(days=550)),
                       "to": epoch(cutoff + timedelta(days=1))})
    data = json.loads(fetch(f"{ADJUSTED_HISTORY}?{query}"))
    if not isinstance(data, dict) or data.get("s") != "ok":
        raise ValueError("Adjusted chart returned no data")
    timestamps, closes = data.get("t"), data.get("c")
    if not isinstance(timestamps, list) or not isinstance(closes, list) or len(timestamps) != len(closes):
        raise ValueError("Unexpected adjusted chart columns")
    prices = {}
    for stamp, close in zip(timestamps, closes):
        try:
            day = datetime.fromtimestamp(stamp, timezone.utc).date()
            price = float(close)
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        if cutoff - timedelta(days=550) <= day <= cutoff and math.isfinite(price) and price > 0:
            prices[day.isoformat()] = price
    return prices


def safe_fetch(label, operation):
    try:
        value = operation()
        if not value:
            raise ValueError("empty data")
        return value
    except (OSError, ValueError) as error:
        print(f"::warning::{label} refresh failed: {error}")
        return None


def market_snapshot(page, previous, cutoff, today):
    if not script_pattern("market-pulse-data").search(page):
        return page

    def snapshot(html):
        if not html or not script_pattern("market-pulse-data").search(html):
            return None
        data = get_data(html, "market-pulse-data")
        if data and data.get("version") == 3 and date.fromisoformat(data["date"]) <= today:
            return data
        return None

    def fetch_market():
        result = subprocess.run(
            ["node", str(ROOT / "fetch-market.cjs"), cutoff.isoformat()],
            capture_output=True, text=True, encoding="utf-8", timeout=120,
        )
        if result.returncode:
            raise ValueError(result.stderr.strip())
        return json.loads(result.stdout)

    try:
        fresh = fetch_market()
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"::warning::Market overview refresh failed: {error}")
        fresh = None
    candidates = []
    for html in (page, previous):
        try:
            candidates.append(snapshot(html))
        except (AttributeError, KeyError, TypeError, ValueError):
            print("::warning::Previous market snapshot was invalid.")
    if fresh:
        candidates.append(fresh)

    def quality(data):
        sector_coverage = sum(row.get("change") is not None for row in data["sectors"])
        return data["date"], sector_coverage

    latest = max(filter(None, reversed(candidates)), key=quality, default=None)
    print("Market overview session:", latest["date"] if latest else "unavailable")
    return set_data(page, "market-pulse-data", latest)


def refresh(page, previous, today, after_close):
    portfolio = get_data(page, "journal-data")
    portfolio.setdefault("benchmarkFeed", {})
    market = get_data(page, "market-calendar-data")
    metadata = get_data(page, "snapshot-meta")
    cutoff = today if after_close else today - timedelta(days=1)
    tickers = sorted({trade["symbol"] for trade in portfolio["trades"]})
    open_tickers = sorted({trade["symbol"] for trade in portfolio["trades"] if not trade["sold"]})
    adjusted = {symbol: prices for symbol, prices in portfolio.get("adjustedFeed", {}).items()
                if symbol in open_tickers and prices}
    if previous:
        try:
            prior = get_data(previous, "journal-data")
            if get_data(previous, "snapshot-meta").get("name") == metadata["name"]:
                for symbol in tickers:
                    portfolio["feed"].setdefault(symbol, {}).update(prior.get("feed", {}).get(symbol, {}))
                portfolio["benchmarkFeed"].update(prior.get("benchmarkFeed", {}))
                for symbol, prices in prior.get("adjustedFeed", {}).items():
                    if symbol in open_tickers and prices and max(prices) >= max(adjusted.get(symbol, {}), default=""):
                        adjusted[symbol] = prices
                previous_market = get_data(previous, "market-calendar-data")
                if previous_market.get("refreshed", {}).get("nepseiq"):
                    market["sources"]["nepseiq"] = previous_market["sources"]["nepseiq"]
                    market.setdefault("refreshed", {})["nepseiq"] = previous_market["refreshed"]["nepseiq"]
        except (AttributeError, KeyError, TypeError, ValueError):
            print("::warning::Previous deployment did not contain the current dashboard format.")

    def stock(symbol):
        return safe_fetch(symbol, lambda: closing_prices(fetch(ARCHIVE + "series/" + symbol + ".csv"), cutoff, symbol))

    index = safe_fetch("NEPSE index", lambda: closing_prices(fetch(INDEX), cutoff)) or {}
    fresh_index = safe_fetch("NEPSE latest index", lambda: closing_prices(fetch(ARCHIVE + "indices/nepse.csv"), cutoff)) or {}
    portfolio["benchmarkFeed"].update(index | fresh_index)
    with ThreadPoolExecutor(max_workers=4) as workers:
        for symbol, prices in zip(tickers, workers.map(stock, tickers)):
            if prices:
                portfolio["feed"].setdefault(symbol, {}).update(prices)
    if after_close:
        raw = safe_fetch("Today's stock session", lambda: fetch(ARCHIVE + f"daily/{today.year}/{today}.csv"))
        if raw:
            for symbol in tickers:
                close = closing_prices(raw, today, symbol).get(today.isoformat())
                if close is not None:
                    portfolio["feed"].setdefault(symbol, {})[today.isoformat()] = close
    days = [day for symbol in tickers for day in portfolio["feed"].get(symbol, {})]
    if days:
        portfolio["priceSession"] = max(days)
    with ThreadPoolExecutor(max_workers=4) as workers:
        def adjusted_stock(symbol):
            return safe_fetch(f"{symbol} adjusted closes", lambda: adjusted_prices(symbol, cutoff))

        for symbol, prices in zip(open_tickers, workers.map(adjusted_stock, open_tickers)):
            if prices and max(prices) >= max(adjusted.get(symbol, {}), default=""):
                # A new corporate action can revise older bars. Replace the entire series.
                adjusted[symbol] = prices
    portfolio["adjustedFeed"] = adjusted
    print("Adjusted price coverage:", len(adjusted), "of", len(open_tickers), "open symbols")

    books = safe_fetch("NepseIQ book-close calendar", lambda: book_rows(fetch(BOOK_CLOSE), today))
    if books:
        market["sources"]["nepseiq"] = books
        market.setdefault("refreshed", {})["nepseiq"] = today.isoformat()
    if market["sources"].get("nepseiq"):
        # Keep IPOs and meetings from the seed, with a single book-close feed.
        market["sources"]["agm"] = [row[:3] + ["-"] for row in market["sources"]["agm"]]
        market["sources"]["dividends"] = []
        market["sources"]["rights"] = []
    metadata["date"] = today.isoformat()
    for name, value in (("journal-data", portfolio), ("market-calendar-data", market), ("snapshot-meta", metadata)):
        page = set_data(page, name, value)
    page = market_snapshot(page, previous, cutoff, today)
    print("Latest stock close:", portfolio.get("priceSession"), "| Book closes checked:", market.get("refreshed", {}).get("nepseiq"))
    return page


if __name__ == "__main__":
    now = datetime.now(ZoneInfo("Asia/Kathmandu"))
    template = apply_published_portfolio(
        (ROOT / "index.html").read_text(encoding="utf-8"), ROOT / "portfolio.json"
    )
    live_url = os.environ.get("PUBLISHED_PAGE")
    previous = safe_fetch("Existing deployment", lambda: fetch(live_url)) if live_url else None
    output = ROOT / "public"
    output.mkdir(exist_ok=True)
    page = refresh(template, previous, now.date(), now.hour >= 15)
    (output / "index.html").write_text(page, encoding="utf-8")
    adjusted = get_data(page, "journal-data")["adjustedFeed"]
    (output / "adjusted-prices.json").write_text(
        json.dumps({"version": 1, "series": adjusted}, separators=(",", ":")), encoding="utf-8"
    )
