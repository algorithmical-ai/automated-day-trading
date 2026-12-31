"""
Shared market-data facade.

``MARKET_DATA_PROVIDER=tradier|alpaca`` (default ``tradier``) selects the backend.
Call sites keep using Alpaca-shaped responses; this module routes quotes, bars,
clock/calendar, screener, and shortability checks.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Sequence

from app.src.common.loguru_logger import logger
from app.src.common.tradier import TradierMarketData


def get_market_data_provider() -> str:
    raw = os.getenv("MARKET_DATA_PROVIDER", "tradier").strip().lower()
    if raw in ("tradier", "alpaca"):
        return raw
    logger.warning(
        f"Unknown MARKET_DATA_PROVIDER={raw!r}; defaulting to tradier"
    )
    return "tradier"


def use_tradier() -> bool:
    return get_market_data_provider() == "tradier"


class MarketDataClient:
    """Provider-agnostic market data access."""

    @classmethod
    def provider(cls) -> str:
        return get_market_data_provider()

    @classmethod
    async def quote(cls, ticker: str) -> Optional[Dict[str, Any]]:
        if use_tradier():
            return await TradierMarketData.quote_response(ticker)
        from app.src.common.alpaca import AlpacaClient

        return await AlpacaClient._quote_from_alpaca(ticker)

    @classmethod
    async def quotes(cls, tickers: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        if use_tradier():
            return await TradierMarketData.quotes(tickers)
        results: Dict[str, Dict[str, Any]] = {}
        from app.src.common.alpaca import AlpacaClient

        for ticker in tickers:
            response = await AlpacaClient._quote_from_alpaca(ticker)
            if not response:
                continue
            mapped = (
                response.get("quote", {}).get("quotes", {}).get(ticker, {})
            )
            if mapped:
                results[ticker] = mapped
        return results

    @classmethod
    async def get_market_data(
        cls, ticker: str, limit: int = 50
    ) -> Optional[Dict[str, Any]]:
        if use_tradier():
            return await TradierMarketData.get_intraday_bars(ticker, limit=limit)
        from app.src.common.alpaca import AlpacaClient

        return await AlpacaClient._get_market_data_from_alpaca(ticker, limit=limit)

    @classmethod
    async def get_daily_bars(
        cls, ticker: str, limit: int = 50
    ) -> Optional[Dict[str, Any]]:
        if use_tradier():
            return await TradierMarketData.get_daily_bars(ticker, limit=limit)
        # Alpaca daily bars are not used by the live app today; reuse intraday
        # fetch only as a last resort when the explicit fallback is selected.
        from app.src.common.alpaca import AlpacaClient

        return await AlpacaClient._get_market_data_from_alpaca(ticker, limit=limit)

    @classmethod
    async def clock(cls) -> Dict[str, Any]:
        if use_tradier():
            return await TradierMarketData.clock()
        from app.src.common.alpaca import AlpacaClient

        return await AlpacaClient._clock_from_alpaca()

    @classmethod
    async def is_market_open(cls) -> bool:
        from app.src.config.constants import DEBUG_DAY_TRADING

        if DEBUG_DAY_TRADING:
            return True
        if use_tradier():
            return await TradierMarketData.is_market_open()
        from app.src.common.alpaca import AlpacaClient

        clock = await AlpacaClient._clock_from_alpaca()
        if not clock:
            return False
        return bool(clock.get("is_open", False))

    @classmethod
    async def is_shortable(cls, ticker: str) -> bool:
        if use_tradier():
            return await TradierMarketData.is_shortable(ticker)
        from app.src.common.alpaca import AlpacaClient

        return await AlpacaClient._is_shortable_from_alpaca(ticker)

    @classmethod
    async def get_asset_flags(cls, ticker: str) -> Dict[str, Any]:
        if use_tradier():
            return await TradierMarketData.get_asset_flags(ticker)
        from app.src.common.alpaca import AlpacaClient

        shortable = await AlpacaClient._is_shortable_from_alpaca(ticker)
        return {
            "tradable": True,
            "shortable": shortable,
            "easy_to_borrow": shortable,
            "source": "alpaca_assets",
        }

    @classmethod
    async def get_most_actives(cls, top: int = 10, by: str = "volume") -> List[str]:
        if use_tradier():
            return await TradierMarketData.get_most_actives(top=top, by=by)
        from app.src.services.candidate_generator.alpaca_screener import (
            AlpacaScreenerService,
        )

        return await AlpacaScreenerService()._get_most_actives_from_alpaca(
            top=top, by=by
        )

    @classmethod
    async def get_movers(cls, top: int = 10) -> Dict[str, List[str]]:
        if use_tradier():
            return await TradierMarketData.get_movers(top=top)
        from app.src.services.candidate_generator.alpaca_screener import (
            AlpacaScreenerService,
        )

        return await AlpacaScreenerService()._get_movers_from_alpaca(top=top)

    @classmethod
    async def get_calendar(
        cls, month: Optional[int] = None, year: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        if use_tradier():
            return await TradierMarketData.get_calendar(month=month, year=year)
        return []

    @classmethod
    async def cleanup_session(cls) -> None:
        await TradierMarketData.cleanup_session()
        from app.src.common.alpaca import AlpacaClient

        await AlpacaClient.cleanup_session()
