"""
Tradier market-data client.

Maps Tradier Brokerage market endpoints onto the shapes already used by this
application (Alpaca-style quotes, bars, and clock). Production token
``TRADIER_API_KEY`` talks to https://api.tradier.com/v1/markets/*.
"""

from __future__ import annotations

import asyncio
import os
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

import aiohttp
import pytz

from app.src.common.loguru_logger import logger

TRADIER_BASE_URL = os.getenv("TRADIER_BASE_URL", "https://api.tradier.com/v1").rstrip("/")
EST_TZ = pytz.timezone("America/New_York")

# Liquid US names used to approximate Alpaca most-actives / movers, which
# Tradier does not expose as a dedicated screener endpoint.
DEFAULT_SCREENER_UNIVERSE: Tuple[str, ...] = (
    "SPY", "QQQ", "IWM", "DIA", "TQQQ", "SQQQ", "UVXY", "VXX",
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "GOOG", "META", "TSLA", "AVGO",
    "AMD", "NFLX", "INTC", "MU", "QCOM", "AMAT", "ARM", "SMCI", "PLTR",
    "CRM", "ORCL", "ADBE", "CSCO", "IBM", "TXN", "INTU", "NOW", "SHOP",
    "JPM", "BAC", "WFC", "C", "GS", "MS", "V", "MA", "AXP", "PYPL", "COIN",
    "XOM", "CVX", "OXY", "COP", "SLB", "UNH", "JNJ", "LLY", "PFE", "MRK",
    "ABBV", "TMO", "ABT", "WMT", "COST", "HD", "MCD", "NKE", "SBUX", "TGT",
    "DIS", "CMCSA", "T", "VZ", "BA", "CAT", "GE", "HON", "UPS", "FDX",
    "UBER", "ABNB", "DASH", "RIVN", "LCID", "F", "GM", "NIO", "XPEV",
    "BABA", "PDD", "JD", "BIDU", "SONY", "SNAP", "PINS", "ROKU", "U",
    "MARA", "RIOT", "MSTR", "HOOD", "SOFI", "AFRM", "UPST", "RBLX",
    "DKNG", "PENN", "AMC", "GME", "BB", "NOK", "SNDL", "TLRY",
    "SOXL", "SOXS", "SPXL", "SPXS", "LABU", "ARKK", "XLF", "XLE", "XLK",
    "SMH", "GLD", "SLV", "USO", "TLT", "HYG", "EEM", "FXI",
    "OPEN", "SOUN", "IONQ", "RGTI", "QBTS", "ASTS", "RKLB", "LUNR",
    "AAL", "UAL", "DAL", "CCL", "NCLH", "RCL", "AFRM", "CHWY",
    "CVNA", "W", "PTON", "BYND", "SPCE", "NKLA", "QS", "PLUG",
    "FCEL", "BE", "ENPH", "SEDG", "FSLR", "RUN", "MARA",
)


def to_tradier_symbol(ticker: str) -> str:
    """Tradier uses '/' where other brokers use '.' (BRK.B -> BRK/B)."""
    return (ticker or "").strip().upper().replace(".", "/")


def from_tradier_symbol(symbol: str) -> str:
    return (symbol or "").strip().upper().replace("/", ".")


def _as_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value: Any, default: int = 0) -> int:
    if value is None or value == "":
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _unix_to_iso(value: Any) -> Optional[str]:
    """Tradier quote dates are often unix milliseconds."""
    if value is None or value == "":
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        text = str(value)
        return text if text else None
    if numeric > 1e12:
        numeric /= 1000.0
    try:
        return datetime.fromtimestamp(numeric, tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    except (OverflowError, OSError, ValueError):
        return None


def map_tradier_quote(raw: Dict[str, Any], requested_ticker: str) -> Dict[str, Any]:
    """Map a Tradier quote object onto Alpaca latest-quote fields."""
    bid = _as_float(raw.get("bid"))
    ask = _as_float(raw.get("ask"))
    last = _as_float(raw.get("last"))
    if bid <= 0 and last > 0:
        bid = last
    if ask <= 0 and last > 0:
        ask = last
    timestamp = (
        _unix_to_iso(raw.get("trade_date"))
        or _unix_to_iso(raw.get("bid_date"))
        or _unix_to_iso(raw.get("ask_date"))
    )
    return {
        "bp": bid,
        "ap": ask,
        "bs": _as_int(raw.get("bidsize")),
        "as": _as_int(raw.get("asksize")),
        "bx": raw.get("bidexch") or "",
        "ax": raw.get("askexch") or "",
        "t": timestamp,
        "last": last,
        "c": last,
        "o": _as_float(raw.get("open")),
        "h": _as_float(raw.get("high")),
        "l": _as_float(raw.get("low")),
        "v": _as_int(raw.get("volume")),
        "vw": last,
        "symbol": requested_ticker,
        "change_percentage": _as_float(raw.get("change_percentage")),
        "prevclose": _as_float(raw.get("prevclose")),
    }


def _parse_tradier_bar_time(bar: Dict[str, Any]) -> Optional[datetime]:
    timestamp = bar.get("timestamp")
    if timestamp not in (None, ""):
        try:
            return datetime.fromtimestamp(float(timestamp), tz=timezone.utc)
        except (TypeError, ValueError, OverflowError, OSError):
            pass
    time_str = bar.get("time") or bar.get("date")
    if not time_str:
        return None
    text = str(time_str)
    try:
        if "T" in text:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        elif " " in text:
            dt = datetime.strptime(text[:16], "%Y-%m-%d %H:%M")
        else:
            dt = datetime.strptime(text[:10], "%Y-%m-%d")
        if dt.tzinfo is None:
            # Timesales clock times are US/Eastern.
            dt = EST_TZ.localize(dt)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def map_tradier_bar(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Map a Tradier timesales/history row onto Alpaca bar fields."""
    dt_utc = _parse_tradier_bar_time(raw)
    close = raw.get("close", raw.get("price"))
    open_px = raw.get("open", close)
    high = raw.get("high", close)
    low = raw.get("low", close)
    if close is None and open_px is None:
        return None
    ts = (
        dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        if dt_utc
        else (raw.get("time") or raw.get("date") or "")
    )
    return {
        "o": _as_float(open_px),
        "h": _as_float(high),
        "l": _as_float(low),
        "c": _as_float(close),
        "v": _as_int(raw.get("volume")),
        "n": 0,
        "vw": _as_float(raw.get("vwap"), _as_float(close)),
        "t": ts,
    }


def normalize_quote_list(payload: Any) -> List[Dict[str, Any]]:
    """Tradier returns a dict for one symbol and a list for many."""
    if not payload:
        return []
    quotes = payload.get("quotes") if isinstance(payload, dict) else None
    if not quotes:
        return []
    quote = quotes.get("quote") if isinstance(quotes, dict) else None
    if quote is None:
        return []
    if isinstance(quote, list):
        return [q for q in quote if isinstance(q, dict)]
    if isinstance(quote, dict):
        return [quote]
    return []


def normalize_series(payload: Any) -> List[Dict[str, Any]]:
    if not payload or not isinstance(payload, dict):
        return []
    series = payload.get("series")
    if not series:
        return []
    data = series.get("data") if isinstance(series, dict) else None
    if data is None:
        return []
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if isinstance(data, dict):
        return [data]
    return []


def normalize_history(payload: Any) -> List[Dict[str, Any]]:
    if not payload or not isinstance(payload, dict):
        return []
    history = payload.get("history")
    if not history:
        return []
    day = history.get("day") if isinstance(history, dict) else None
    if day is None:
        return []
    if isinstance(day, list):
        return [row for row in day if isinstance(row, dict)]
    if isinstance(day, dict):
        return [day]
    return []


def normalize_calendar_days(payload: Any) -> List[Dict[str, Any]]:
    if not payload or not isinstance(payload, dict):
        return []
    calendar = payload.get("calendar") or {}
    days = calendar.get("days") if isinstance(calendar, dict) else None
    if not days:
        return []
    day = days.get("day") if isinstance(days, dict) else days
    if isinstance(day, list):
        return [row for row in day if isinstance(row, dict)]
    if isinstance(day, dict):
        return [day]
    return []


def normalize_etb_symbols(payload: Any) -> List[str]:
    if not payload or not isinstance(payload, dict):
        return []
    securities = payload.get("securities") or {}
    security = securities.get("security") if isinstance(securities, dict) else None
    if security is None:
        return []
    rows = security if isinstance(security, list) else [security]
    symbols = []
    for row in rows:
        if isinstance(row, dict) and row.get("symbol"):
            symbols.append(from_tradier_symbol(str(row["symbol"])))
        elif isinstance(row, str):
            symbols.append(from_tradier_symbol(row))
    return symbols


def _session_datetime(day: date, hhmm: str) -> datetime:
    hour, minute = 9, 30
    try:
        parts = str(hhmm).split(":")
        hour = int(parts[0])
        minute = int(parts[1]) if len(parts) > 1 else 0
    except (TypeError, ValueError, IndexError):
        pass
    naive = datetime(day.year, day.month, day.day, hour, minute)
    return EST_TZ.localize(naive)


def map_tradier_clock(
    clock_payload: Dict[str, Any],
    calendar_days: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Map Tradier clock onto Alpaca clock fields (is_open, next_open, next_close)."""
    clock = clock_payload.get("clock") if isinstance(clock_payload, dict) else None
    if not isinstance(clock, dict):
        clock = clock_payload if isinstance(clock_payload, dict) else {}

    state = str(clock.get("state") or "").lower()
    is_open = state == "open"

    ts_raw = clock.get("timestamp")
    try:
        now_utc = datetime.fromtimestamp(float(ts_raw), tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        now_utc = datetime.now(timezone.utc)
    now_est = now_utc.astimezone(EST_TZ)
    today = now_est.date()

    next_open = None
    next_close = None

    days_by_date: Dict[str, Dict[str, Any]] = {}
    for day in calendar_days or []:
        if day.get("date"):
            days_by_date[str(day["date"])] = day

    def day_open_close(day_info: Dict[str, Any], day_date: date) -> Tuple[datetime, datetime]:
        open_info = day_info.get("open") or {}
        start = open_info.get("start") or "09:30"
        end = open_info.get("end") or "16:00"
        return _session_datetime(day_date, start), _session_datetime(day_date, end)

    today_info = days_by_date.get(today.isoformat())
    if today_info and str(today_info.get("status", "")).lower() == "open":
        open_dt, close_dt = day_open_close(today_info, today)
        if is_open:
            next_close = close_dt
            # next open is the following session
        elif now_est < open_dt:
            next_open = open_dt
            next_close = close_dt
        else:
            next_close = close_dt

    if next_open is None:
        cursor = today if (today_info and now_est.hour < 9) else today + timedelta(days=1)
        if is_open:
            cursor = today + timedelta(days=1)
        for _ in range(14):
            info = days_by_date.get(cursor.isoformat())
            weekday_open = cursor.weekday() < 5
            status_open = (
                str(info.get("status", "")).lower() == "open" if info else weekday_open
            )
            if status_open:
                if info:
                    next_open, session_close = day_open_close(info, cursor)
                    if next_close is None and not is_open:
                        next_close = session_close
                else:
                    next_open = _session_datetime(cursor, "09:30")
                    if next_close is None and not is_open:
                        next_close = _session_datetime(cursor, "16:00")
                break
            cursor += timedelta(days=1)

    if is_open and next_close is None:
        next_change = str(clock.get("next_change") or "16:00")
        next_close = _session_datetime(today, next_change)

    def _fmt(dt: Optional[datetime]) -> Optional[str]:
        if dt is None:
            return None
        return dt.isoformat()

    return {
        "timestamp": now_est.isoformat(),
        "is_open": is_open,
        "next_open": _fmt(next_open),
        "next_close": _fmt(next_close),
        "state": state,
        "description": clock.get("description"),
        "source": "tradier",
    }


def bars_payload(ticker: str, bars: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Build the {bars, bars_est} structure expected by callers."""
    bars_est = []
    for bar in bars:
        bar_est = bar.copy()
        timestamp_str = bar.get("t", "")
        try:
            if timestamp_str.endswith("Z"):
                dt_utc = datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
            else:
                dt_utc = datetime.fromisoformat(timestamp_str)
                if dt_utc.tzinfo is None:
                    dt_utc = dt_utc.replace(tzinfo=timezone.utc)
            bar_est["t"] = dt_utc.astimezone(EST_TZ).isoformat()
        except Exception:
            pass
        bars_est.append(bar_est)
    return {"bars": {ticker: bars}, "bars_est": {ticker: bars_est}}


class TradierMarketData:
    """HTTP helper for Tradier market-data endpoints."""

    _session: Optional[aiohttp.ClientSession] = None
    _session_lock: asyncio.Lock = asyncio.Lock()
    _request_lock: asyncio.Lock = asyncio.Lock()
    _last_request_monotonic: float = 0.0
    # Stay comfortably under Tradier's ~120 market-data requests/minute.
    _min_request_interval: float = 0.12

    _quote_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
    _quote_cache_ttl: float = 1.0
    _pending_quotes: Dict[str, List[asyncio.Future]] = {}
    _quote_flush_task: Optional[asyncio.Task] = None
    _quote_coalesce_seconds: float = 0.03

    _bars_cache: Dict[Tuple[str, int], Tuple[float, Dict[str, Any]]] = {}
    _bars_cache_ttl: float = 20.0

    _clock_cache: Optional[Dict[str, Any]] = None
    _clock_cache_timestamp: Optional[datetime] = None
    _clock_cache_ttl_seconds: int = 60

    _calendar_cache: Dict[Tuple[int, int], Tuple[float, List[Dict[str, Any]]]] = {}
    _calendar_cache_ttl: float = 3600.0

    _etb_cache: Optional[set] = None
    _etb_cache_timestamp: Optional[datetime] = None
    _etb_cache_ttl_seconds: int = 3600

    @classmethod
    def api_key(cls) -> str:
        return os.getenv("TRADIER_API_KEY", "").strip()

    @classmethod
    def _headers(cls) -> Dict[str, str]:
        return {
            "Accept": "application/json",
            "Authorization": f"Bearer {cls.api_key()}",
        }

    @classmethod
    async def cleanup_session(cls) -> None:
        async with cls._session_lock:
            if cls._session and not cls._session.closed:
                await cls._session.close()
                cls._session = None

    @classmethod
    async def _get_session(cls) -> aiohttp.ClientSession:
        async with cls._session_lock:
            if cls._session is None or cls._session.closed:
                timeout = aiohttp.ClientTimeout(total=10, connect=3, sock_read=8)
                connector = aiohttp.TCPConnector(
                    limit=10,
                    limit_per_host=6,
                    ttl_dns_cache=300,
                    use_dns_cache=True,
                    keepalive_timeout=30,
                    enable_cleanup_closed=True,
                    ssl=True,
                )
                cls._session = aiohttp.ClientSession(
                    connector=connector, timeout=timeout
                )
            return cls._session

    @classmethod
    async def _throttle(cls) -> None:
        async with cls._request_lock:
            loop = asyncio.get_running_loop()
            now = loop.time()
            wait = cls._min_request_interval - (now - cls._last_request_monotonic)
            if wait > 0:
                await asyncio.sleep(wait)
            cls._last_request_monotonic = asyncio.get_running_loop().time()

    @classmethod
    async def _get(
        cls,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        retries: int = 3,
    ) -> Optional[Dict[str, Any]]:
        if not cls.api_key():
            logger.error("TRADIER_API_KEY is not configured")
            return None

        url = f"{TRADIER_BASE_URL}{path}"
        delay = 1.0
        for attempt in range(retries):
            await cls._throttle()
            try:
                session = await cls._get_session()
                async with session.get(
                    url, headers=cls._headers(), params=params
                ) as response:
                    if response.status == 200:
                        try:
                            return await response.json(content_type=None)
                        except Exception as json_error:
                            text = await response.text()
                            logger.warning(
                                f"Tradier JSON parse error for {path}: {json_error}; "
                                f"body={text[:200]}"
                            )
                            return None
                    error_text = await response.text()
                    if response.status == 429 and attempt < retries - 1:
                        logger.warning(
                            f"Tradier rate limited on {path}; retrying in {delay:.1f}s"
                        )
                        await asyncio.sleep(delay)
                        delay *= 2
                        continue
                    if response.status >= 500 and attempt < retries - 1:
                        logger.warning(
                            f"Tradier {path} HTTP {response.status}; retrying"
                        )
                        await asyncio.sleep(delay)
                        delay *= 2
                        continue
                    logger.warning(
                        f"Tradier {path} HTTP {response.status}: {error_text[:200]}"
                    )
                    return None
            except (asyncio.TimeoutError, aiohttp.ClientError) as exc:
                if attempt < retries - 1:
                    logger.warning(
                        f"Tradier {path} network error ({exc}); retrying"
                    )
                    await asyncio.sleep(delay)
                    delay *= 2
                    continue
                logger.exception(f"Tradier {path} failed after {retries} attempts")
                return None
        return None

    @classmethod
    def _cached_quote(cls, ticker: str) -> Optional[Dict[str, Any]]:
        cached = cls._quote_cache.get(ticker)
        if not cached:
            return None
        ts, quote = cached
        if asyncio.get_running_loop().time() - ts <= cls._quote_cache_ttl:
            return quote
        return None

    @classmethod
    async def quotes(cls, tickers: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        """Fetch quotes for many symbols in as few HTTP calls as possible."""
        unique: List[str] = []
        seen = set()
        for ticker in tickers:
            key = (ticker or "").strip().upper()
            if key and key not in seen:
                seen.add(key)
                unique.append(key)
        if not unique:
            return {}

        results: Dict[str, Dict[str, Any]] = {}
        missing: List[str] = []
        for ticker in unique:
            cached = cls._cached_quote(ticker)
            if cached is not None:
                results[ticker] = cached
            else:
                missing.append(ticker)

        # Tradier accepts a comma-separated list; chunk to keep URLs reasonable.
        chunk_size = 80
        loop = asyncio.get_running_loop()
        now = loop.time()
        for i in range(0, len(missing), chunk_size):
            chunk = missing[i : i + chunk_size]
            tradier_symbols = ",".join(to_tradier_symbol(t) for t in chunk)
            payload = await cls._get(
                "/markets/quotes", params={"symbols": tradier_symbols, "greeks": "false"}
            )
            raw_quotes = normalize_quote_list(payload or {})
            by_symbol = {}
            for raw in raw_quotes:
                symbol = from_tradier_symbol(str(raw.get("symbol") or ""))
                by_symbol[symbol] = raw
                # Also index the Tradier slash form.
                by_symbol[str(raw.get("symbol") or "").upper()] = raw
            for ticker in chunk:
                raw = by_symbol.get(ticker) or by_symbol.get(to_tradier_symbol(ticker))
                if not raw:
                    continue
                mapped = map_tradier_quote(raw, ticker)
                cls._quote_cache[ticker] = (now, mapped)
                results[ticker] = mapped
        return results

    @classmethod
    async def quote(cls, ticker: str) -> Optional[Dict[str, Any]]:
        """Return one quote, coalescing concurrent callers into a batch request."""
        key = (ticker or "").strip().upper()
        if not key:
            return None
        cached = cls._cached_quote(key)
        if cached is not None:
            return cached

        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        cls._pending_quotes.setdefault(key, []).append(future)
        if cls._quote_flush_task is None or cls._quote_flush_task.done():
            cls._quote_flush_task = asyncio.create_task(cls._flush_pending_quotes())
        try:
            return await future
        except Exception:
            return None

    @classmethod
    async def _flush_pending_quotes(cls) -> None:
        await asyncio.sleep(cls._quote_coalesce_seconds)
        pending = cls._pending_quotes
        cls._pending_quotes = {}
        if not pending:
            return
        try:
            mapped = await cls.quotes(list(pending.keys()))
        except Exception as exc:
            logger.exception(f"Tradier batch quote flush failed: {exc}")
            mapped = {}
        for ticker, futures in pending.items():
            value = mapped.get(ticker)
            for fut in futures:
                if not fut.done():
                    fut.set_result(value)

    @classmethod
    async def quote_response(cls, ticker: str) -> Optional[Dict[str, Any]]:
        mapped = await cls.quote(ticker)
        if not mapped:
            return None
        return {"quote": {"quotes": {ticker: mapped}}}

    @classmethod
    async def get_intraday_bars(
        cls, ticker: str, limit: int = 50
    ) -> Optional[Dict[str, Any]]:
        key = (ticker.upper(), int(limit))
        loop = asyncio.get_running_loop()
        cached = cls._bars_cache.get(key)
        if cached and loop.time() - cached[0] <= cls._bars_cache_ttl:
            return cached[1]

        now_est = datetime.now(EST_TZ)
        # 1min "all" session history is available for ~10 days.
        start_est = (now_est - timedelta(days=7)).replace(
            hour=4, minute=0, second=0, microsecond=0
        )
        params = {
            "symbol": to_tradier_symbol(ticker),
            "interval": "1min",
            "start": start_est.strftime("%Y-%m-%d %H:%M"),
            "end": now_est.strftime("%Y-%m-%d %H:%M"),
            "session_filter": "all",
        }
        payload = await cls._get("/markets/timesales", params=params)
        rows = normalize_series(payload or {})
        bars: List[Dict[str, Any]] = []
        for row in rows:
            mapped = map_tradier_bar(row)
            if mapped:
                bars.append(mapped)
        if not bars:
            # Fall back to regular-session 1min bars (longer Tradier retention).
            params["session_filter"] = "open"
            params["start"] = (now_est - timedelta(days=15)).strftime("%Y-%m-%d 09:30")
            payload = await cls._get("/markets/timesales", params=params)
            rows = normalize_series(payload or {})
            for row in rows:
                mapped = map_tradier_bar(row)
                if mapped:
                    bars.append(mapped)
        if not bars:
            return None
        bars.sort(key=lambda bar: bar.get("t") or "")
        if limit and len(bars) > limit:
            bars = bars[-limit:]
        result = bars_payload(ticker.upper(), bars)
        cls._bars_cache[key] = (loop.time(), result)
        return result

    @classmethod
    async def get_daily_bars(
        cls, ticker: str, limit: int = 50
    ) -> Optional[Dict[str, Any]]:
        end = date.today()
        start = end - timedelta(days=max(limit * 2, 30) + 10)
        payload = await cls._get(
            "/markets/history",
            params={
                "symbol": to_tradier_symbol(ticker),
                "interval": "daily",
                "start": start.isoformat(),
                "end": end.isoformat(),
            },
        )
        rows = normalize_history(payload or {})
        bars: List[Dict[str, Any]] = []
        for row in rows:
            mapped = map_tradier_bar(row)
            if mapped:
                bars.append(mapped)
        if not bars:
            return None
        bars.sort(key=lambda bar: bar.get("t") or "")
        if limit and len(bars) > limit:
            bars = bars[-limit:]
        return bars_payload(ticker.upper(), bars)

    @classmethod
    async def get_calendar(
        cls, month: Optional[int] = None, year: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        now = datetime.now(EST_TZ)
        month = month or now.month
        year = year or now.year
        cache_key = (year, month)
        loop = asyncio.get_running_loop()
        cached = cls._calendar_cache.get(cache_key)
        if cached and loop.time() - cached[0] <= cls._calendar_cache_ttl:
            return cached[1]
        payload = await cls._get(
            "/markets/calendar", params={"month": month, "year": year}
        )
        days = normalize_calendar_days(payload or {})
        cls._calendar_cache[cache_key] = (loop.time(), days)
        return days

    @classmethod
    async def clock(cls) -> Dict[str, Any]:
        now = datetime.now(timezone.utc)
        if (
            cls._clock_cache is not None
            and cls._clock_cache_timestamp is not None
            and (now - cls._clock_cache_timestamp).total_seconds()
            < cls._clock_cache_ttl_seconds
        ):
            return cls._clock_cache

        payload = await cls._get("/markets/clock")
        if not payload:
            raise ValueError("Failed to fetch Tradier market clock")

        now_est = datetime.now(EST_TZ)
        days = await cls.get_calendar(now_est.month, now_est.year)
        # Include next month so next_open can cross month boundaries.
        next_month = now_est.month + 1
        next_year = now_est.year
        if next_month == 13:
            next_month = 1
            next_year += 1
        days = list(days) + await cls.get_calendar(next_month, next_year)
        mapped = map_tradier_clock(payload, days)
        cls._clock_cache = mapped
        cls._clock_cache_timestamp = now
        return mapped

    @classmethod
    async def is_market_open(cls) -> bool:
        clock = await cls.clock()
        return bool(clock.get("is_open", False))

    @classmethod
    async def _etb_symbols(cls) -> Optional[set]:
        now = datetime.now(timezone.utc)
        if (
            cls._etb_cache is not None
            and cls._etb_cache_timestamp is not None
            and (now - cls._etb_cache_timestamp).total_seconds()
            < cls._etb_cache_ttl_seconds
        ):
            return cls._etb_cache
        payload = await cls._get("/markets/etb")
        if payload is None:
            return None
        symbols = set(normalize_etb_symbols(payload))
        cls._etb_cache = symbols
        cls._etb_cache_timestamp = now
        return symbols

    @classmethod
    async def get_asset_flags(cls, ticker: str) -> Dict[str, Any]:
        """
        Tradier equivalent of Alpaca /v2/assets shortability.

        Uses GET /markets/etb. If the ETB list cannot be fetched, fail open
        (assume tradable and shortable) so missing Alpaca live keys do not
        block short entries.
        """
        symbol = ticker.upper()
        etb = await cls._etb_symbols()
        if etb is None:
            logger.warning(
                f"Tradier ETB list unavailable; assuming {symbol} is shortable (fail open)"
            )
            return {
                "tradable": True,
                "shortable": True,
                "easy_to_borrow": True,
                "source": "tradier_fail_open",
            }
        shortable = symbol in etb or to_tradier_symbol(symbol) in etb
        # Tradier has no /assets tradable flag; quote outages must not fail closed.
        return {
            "tradable": True,
            "shortable": shortable,
            "easy_to_borrow": shortable,
            "source": "tradier_etb",
        }

    @classmethod
    async def is_shortable(cls, ticker: str) -> bool:
        flags = await cls.get_asset_flags(ticker)
        return bool(flags.get("shortable"))

    @classmethod
    def screener_universe(cls) -> List[str]:
        raw = os.getenv("SCREENER_UNIVERSE", "").strip()
        if raw:
            return [part.strip().upper() for part in raw.split(",") if part.strip()]
        # Preserve order while dropping accidental duplicates.
        seen = set()
        universe = []
        for symbol in DEFAULT_SCREENER_UNIVERSE:
            if symbol not in seen:
                seen.add(symbol)
                universe.append(symbol)
        return universe

    @classmethod
    async def screen_quotes(cls) -> Dict[str, Dict[str, Any]]:
        return await cls.quotes(cls.screener_universe())

    @classmethod
    async def get_most_actives(cls, top: int = 10, by: str = "volume") -> List[str]:
        quotes = await cls.screen_quotes()
        key = "v" if by != "trade_count" else "v"
        ranked = sorted(
            quotes.items(),
            key=lambda item: _as_float(item[1].get(key)),
            reverse=True,
        )
        return [ticker for ticker, _ in ranked[: max(top, 0)]]

    @classmethod
    async def get_movers(cls, top: int = 10) -> Dict[str, List[str]]:
        quotes = await cls.screen_quotes()
        scored = []
        for ticker, quote in quotes.items():
            pct = quote.get("change_percentage")
            if pct is None:
                last = _as_float(quote.get("last"))
                prev = _as_float(quote.get("prevclose"))
                pct = ((last - prev) / prev * 100.0) if prev else 0.0
            scored.append((ticker, float(pct)))
        gainers = [
            ticker
            for ticker, pct in sorted(scored, key=lambda item: item[1], reverse=True)
            if pct > 0
        ][: max(top, 0)]
        losers = [
            ticker
            for ticker, pct in sorted(scored, key=lambda item: item[1])
            if pct < 0
        ][: max(top, 0)]
        return {"gainers": gainers, "losers": losers}

    @classmethod
    async def get_option_chain(
        cls, underlying: str, expiration: str, greeks: bool = False
    ) -> Optional[Dict[str, Any]]:
        """Option chains are unused by current equity indicators; exposed for completeness."""
        return await cls._get(
            "/markets/options/chains",
            params={
                "symbol": to_tradier_symbol(underlying),
                "expiration": expiration,
                "greeks": "true" if greeks else "false",
            },
        )

    @classmethod
    def reset_caches(cls) -> None:
        """Test helper."""
        cls._quote_cache.clear()
        cls._bars_cache.clear()
        cls._clock_cache = None
        cls._clock_cache_timestamp = None
        cls._calendar_cache.clear()
        cls._etb_cache = None
        cls._etb_cache_timestamp = None
        cls._pending_quotes = {}
