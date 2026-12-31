"""Tests for Tradier market-data mapping and provider routing."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest

from app.src.common.market_data_client import (
    MarketDataClient,
    get_market_data_provider,
    use_tradier,
)
from app.src.common.tradier import (
    TradierMarketData,
    bars_payload,
    from_tradier_symbol,
    map_tradier_bar,
    map_tradier_clock,
    map_tradier_quote,
    normalize_quote_list,
    to_tradier_symbol,
)


@pytest.fixture(autouse=True)
def _reset_tradier_state(monkeypatch):
    TradierMarketData.reset_caches()
    TradierMarketData._quote_coalesce_seconds = 0
    monkeypatch.setenv("TRADIER_API_KEY", "test-tradier-token")
    monkeypatch.delenv("MARKET_DATA_PROVIDER", raising=False)
    yield
    TradierMarketData.reset_caches()


def test_provider_defaults_to_tradier(monkeypatch):
    monkeypatch.delenv("MARKET_DATA_PROVIDER", raising=False)
    assert get_market_data_provider() == "tradier"
    assert use_tradier() is True


def test_provider_alpaca_fallback(monkeypatch):
    monkeypatch.setenv("MARKET_DATA_PROVIDER", "alpaca")
    assert get_market_data_provider() == "alpaca"
    assert use_tradier() is False


def test_unknown_provider_defaults_to_tradier(monkeypatch):
    monkeypatch.setenv("MARKET_DATA_PROVIDER", "polygon")
    assert get_market_data_provider() == "tradier"


def test_symbol_conversion():
    assert to_tradier_symbol("brk.b") == "BRK/B"
    assert from_tradier_symbol("BRK/B") == "BRK.B"


def test_map_tradier_quote_to_alpaca_shape():
    mapped = map_tradier_quote(
        {
            "symbol": "AAPL",
            "bid": 150.4,
            "ask": 150.5,
            "bidsize": 2,
            "asksize": 3,
            "last": 150.45,
            "trade_date": 1700000000000,
            "volume": 1000,
        },
        "AAPL",
    )
    assert mapped["bp"] == 150.4
    assert mapped["ap"] == 150.5
    assert mapped["last"] == 150.45
    assert mapped["bs"] == 2
    assert mapped["as"] == 3
    assert mapped["t"].endswith("Z")


def test_map_tradier_quote_falls_back_to_last():
    mapped = map_tradier_quote({"symbol": "AAPL", "bid": 0, "ask": None, "last": 12.3}, "AAPL")
    assert mapped["bp"] == 12.3
    assert mapped["ap"] == 12.3


def test_normalize_quote_list_single_and_multi():
    single = normalize_quote_list({"quotes": {"quote": {"symbol": "AAPL", "bid": 1}}})
    multi = normalize_quote_list(
        {"quotes": {"quote": [{"symbol": "AAPL"}, {"symbol": "MSFT"}]}}
    )
    empty = normalize_quote_list({"quotes": None})
    assert len(single) == 1
    assert len(multi) == 2
    assert empty == []


def test_map_tradier_bar_from_timesales():
    mapped = map_tradier_bar(
        {
            "time": "2025-09-25T09:30:00",
            "timestamp": 1758807000,
            "open": 253.35,
            "high": 254.32,
            "low": 252.50,
            "close": 252.69,
            "volume": 1234413,
            "vwap": 253.42,
        }
    )
    assert mapped["o"] == 253.35
    assert mapped["h"] == 254.32
    assert mapped["l"] == 252.50
    assert mapped["c"] == 252.69
    assert mapped["v"] == 1234413
    assert mapped["vw"] == 253.42
    assert mapped["t"].endswith("Z")


def test_bars_payload_includes_est_copy():
    bars = [
        {
            "o": 1,
            "h": 2,
            "l": 0.5,
            "c": 1.5,
            "v": 10,
            "n": 0,
            "vw": 1.4,
            "t": "2025-09-25T13:30:00Z",
        }
    ]
    payload = bars_payload("AAPL", bars)
    assert payload["bars"]["AAPL"][0]["c"] == 1.5
    assert "T09:30:00" in payload["bars_est"]["AAPL"][0]["t"]


def test_map_tradier_clock_open_session():
    clock = map_tradier_clock(
        {
            "clock": {
                "date": "2026-12-31",
                "description": "Market is open",
                "state": "open",
                "timestamp": 1798727400,
                "next_change": "16:00",
                "next_state": "postmarket",
            }
        },
        [
            {
                "date": "2026-12-31",
                "status": "open",
                "open": {"start": "09:30", "end": "16:00"},
            }
        ],
    )
    assert clock["is_open"] is True
    assert clock["next_close"] is not None
    assert clock["source"] == "tradier"


def test_map_tradier_clock_closed_session():
    clock = map_tradier_clock(
        {
            "clock": {
                "date": "2026-12-31",
                "state": "closed",
                "timestamp": 1798760000,
            }
        },
        [
            {
                "date": "2027-01-02",
                "status": "open",
                "open": {"start": "09:30", "end": "16:00"},
            }
        ],
    )
    assert clock["is_open"] is False


@pytest.mark.asyncio
async def test_quotes_batches_symbols_in_one_request():
    captured = {}

    async def fake_get(path, params=None, retries=3):
        captured["path"] = path
        captured["params"] = params
        return {
            "quotes": {
                "quote": [
                    {"symbol": "AAPL", "bid": 1.0, "ask": 1.1, "last": 1.05},
                    {"symbol": "MSFT", "bid": 2.0, "ask": 2.1, "last": 2.05},
                ]
            }
        }

    with patch.object(TradierMarketData, "_get", side_effect=fake_get):
        result = await TradierMarketData.quotes(["AAPL", "MSFT", "AAPL"])

    assert captured["path"] == "/markets/quotes"
    assert captured["params"]["symbols"] == "AAPL,MSFT"
    assert result["AAPL"]["bp"] == 1.0
    assert result["MSFT"]["ap"] == 2.1


@pytest.mark.asyncio
async def test_quote_response_matches_existing_callers():
    async def fake_get(path, params=None, retries=3):
        return {"quotes": {"quote": {"symbol": "AAPL", "bid": 10, "ask": 10.1, "last": 10.05}}}

    with patch.object(TradierMarketData, "_get", side_effect=fake_get):
        response = await MarketDataClient.quote("AAPL")

    quote = response["quote"]["quotes"]["AAPL"]
    assert quote["bp"] == 10
    assert quote["ap"] == 10.1


@pytest.mark.asyncio
async def test_intraday_bars_map_and_limit():
    async def fake_get(path, params=None, retries=3):
        assert path == "/markets/timesales"
        assert params["interval"] == "1min"
        return {
            "series": {
                "data": [
                    {
                        "time": "2025-09-25T09:30:00",
                        "timestamp": 1758807000,
                        "open": 1,
                        "high": 2,
                        "low": 0.5,
                        "close": 1.5,
                        "volume": 100,
                        "vwap": 1.4,
                    },
                    {
                        "time": "2025-09-25T09:31:00",
                        "timestamp": 1758807060,
                        "open": 1.5,
                        "high": 2.5,
                        "low": 1.4,
                        "close": 2.0,
                        "volume": 200,
                        "vwap": 2.1,
                    },
                ]
            }
        }

    with patch.object(TradierMarketData, "_get", side_effect=fake_get):
        payload = await MarketDataClient.get_market_data("AAPL", limit=1)

    bars = payload["bars"]["AAPL"]
    assert len(bars) == 1
    assert bars[0]["c"] == 2.0
    assert "bars_est" in payload


@pytest.mark.asyncio
async def test_daily_bars_use_history_endpoint():
    async def fake_get(path, params=None, retries=3):
        assert path == "/markets/history"
        assert params["interval"] == "daily"
        return {
            "history": {
                "day": {
                    "date": "2025-09-25",
                    "open": 10,
                    "high": 11,
                    "low": 9,
                    "close": 10.5,
                    "volume": 1000,
                }
            }
        }

    with patch.object(TradierMarketData, "_get", side_effect=fake_get):
        payload = await MarketDataClient.get_daily_bars("AAPL", limit=5)

    assert payload["bars"]["AAPL"][0]["c"] == 10.5


@pytest.mark.asyncio
async def test_clock_sets_is_open_from_tradier_state():
    async def fake_get(path, params=None, retries=3):
        if path == "/markets/clock":
            return {
                "clock": {
                    "state": "open",
                    "timestamp": int(datetime.now(timezone.utc).timestamp()),
                    "next_change": "16:00",
                }
            }
        if path == "/markets/calendar":
            import pytz

            today = datetime.now(pytz.timezone("America/New_York")).date().isoformat()
            return {
                "calendar": {
                    "days": {
                        "day": [
                            {
                                "date": today,
                                "status": "open",
                                "open": {"start": "09:30", "end": "16:00"},
                            }
                        ]
                    }
                }
            }
        return None

    with patch.object(TradierMarketData, "_get", side_effect=fake_get):
        clock = await MarketDataClient.clock()
        is_open = await MarketDataClient.is_market_open()

    assert clock["is_open"] is True
    assert is_open is True


@pytest.mark.asyncio
async def test_screener_ranks_tradier_quotes():
    async def fake_quotes(tickers):
        return {
            "AAA": {"v": 10, "change_percentage": 1.0, "last": 5, "prevclose": 4.9},
            "BBB": {"v": 50, "change_percentage": -2.0, "last": 5, "prevclose": 5.1},
            "CCC": {"v": 30, "change_percentage": 5.0, "last": 5, "prevclose": 4.7},
        }

    with patch.object(TradierMarketData, "quotes", side_effect=fake_quotes):
        most_actives = await MarketDataClient.get_most_actives(top=2)
        movers = await MarketDataClient.get_movers(top=1)

    assert most_actives == ["BBB", "CCC"]
    assert movers["gainers"] == ["CCC"]
    assert movers["losers"] == ["BBB"]


@pytest.mark.asyncio
async def test_shortable_uses_tradier_etb_list():
    async def fake_get(path, params=None, retries=3):
        if path == "/markets/etb":
            return {"securities": {"security": [{"symbol": "AAPL"}, {"symbol": "MSFT"}]}}
        if path == "/markets/quotes":
            return {"quotes": {"quote": {"symbol": "AAPL", "bid": 1, "ask": 1.1, "last": 1}}}
        return None

    with patch.object(TradierMarketData, "_get", side_effect=fake_get):
        assert await MarketDataClient.is_shortable("AAPL") is True
        TradierMarketData._quote_cache.clear()
        assert await MarketDataClient.is_shortable("ZZZZ") is False


@pytest.mark.asyncio
async def test_shortable_fails_open_when_etb_unavailable():
    async def fake_get(path, params=None, retries=3):
        return None

    with patch.object(TradierMarketData, "_get", side_effect=fake_get):
        flags = await MarketDataClient.get_asset_flags("AAPL")

    assert flags["shortable"] is True
    assert flags["source"] == "tradier_fail_open"


@pytest.mark.asyncio
async def test_alpaca_provider_does_not_call_tradier(monkeypatch):
    monkeypatch.setenv("MARKET_DATA_PROVIDER", "alpaca")
    alpaca_quote = AsyncMock(
        return_value={"quote": {"quotes": {"AAPL": {"bp": 1, "ap": 2}}}}
    )
    tradier_quote = AsyncMock()
    with patch(
        "app.src.common.alpaca.AlpacaClient._quote_from_alpaca", alpaca_quote
    ), patch.object(TradierMarketData, "quote_response", tradier_quote):
        result = await MarketDataClient.quote("AAPL")

    alpaca_quote.assert_awaited_once()
    tradier_quote.assert_not_called()
    assert result["quote"]["quotes"]["AAPL"]["bp"] == 1


@pytest.mark.asyncio
async def test_market_data_service_shortability_uses_tradier_etb():
    from app.src.services.market_data.market_data_service import MarketDataService

    MarketDataService._shortability_cache.clear()
    MarketDataService._is_shortable_local_cache.clear()

    async def fake_flags(ticker):
        return {
            "tradable": True,
            "shortable": ticker == "AAPL",
            "easy_to_borrow": ticker == "AAPL",
            "source": "tradier_etb",
        }

    with patch(
        "app.src.common.market_data_client.MarketDataClient.get_asset_flags",
        side_effect=fake_flags,
    ):
        ok, reason = await MarketDataService.check_ticker_shortable("AAPL")
        blocked, blocked_reason = await MarketDataService.check_ticker_shortable("ZZZZ")

    assert ok is True
    assert "tradier_etb" in reason
    assert blocked is False
    assert "not shortable" in blocked_reason


@pytest.mark.asyncio
async def test_alpaca_client_quote_routes_through_facade():
    from app.src.common.alpaca import AlpacaClient

    facade = AsyncMock(
        return_value={"quote": {"quotes": {"AAPL": {"bp": 9, "ap": 10}}}}
    )
    with patch.object(MarketDataClient, "quote", facade):
        result = await AlpacaClient.quote("AAPL")

    facade.assert_awaited_once_with("AAPL")
    assert result["quote"]["quotes"]["AAPL"]["bp"] == 9
