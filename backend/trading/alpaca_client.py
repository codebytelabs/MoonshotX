"""Alpaca Markets REST API client (paper trading)."""
import asyncio
import logging
import os
import requests
from typing import Optional, Dict, Any

logger = logging.getLogger("moonshotx.alpaca")


class AlpacaClient:
    def __init__(self, api_key: str, secret_key: str, base_url: str = "https://paper-api.alpaca.markets", data_feed: Optional[str] = None):
        self.base_url = base_url.rstrip("/")
        self.data_feed = (data_feed or os.environ.get("ALPACA_DATA_FEED", "iex")).strip().lower() or "iex"
        self.session = requests.Session()
        self.session.headers.update({
            "APCA-API-KEY-ID": api_key,
            "APCA-API-SECRET-KEY": secret_key,
            "Content-Type": "application/json",
        })

    def _get(self, path: str) -> Any:
        r = self.session.get(f"{self.base_url}{path}", timeout=15)
        r.raise_for_status()
        return r.json()

    def _post(self, path: str, data: dict) -> Any:
        r = self.session.post(f"{self.base_url}{path}", json=data, timeout=15)
        if not r.ok:
            body = (r.text or "")[:300]
            raise requests.HTTPError(
                f"{r.status_code} Client Error for url: {r.url} — {body}",
                response=r,
            )
        return r.json()

    def _delete(self, path: str) -> int:
        r = self.session.delete(f"{self.base_url}{path}")
        return r.status_code

    async def get_account(self) -> dict:
        try:
            return await asyncio.to_thread(self._get, "/v2/account")
        except Exception as e:
            logger.error(f"get_account error: {e}")
            return {}

    async def get_positions(self) -> list:
        try:
            return await asyncio.to_thread(self._get, "/v2/positions")
        except Exception as e:
            logger.error(f"get_positions error: {e}")
            return []

    async def get_orders(self, status: str = "open") -> list:
        try:
            return await asyncio.to_thread(self._get, f"/v2/orders?status={status}")
        except Exception as e:
            logger.error(f"get_orders error: {e}")
            return []

    async def get_clock(self) -> dict:
        try:
            return await asyncio.to_thread(self._get, "/v2/clock")
        except Exception as e:
            logger.error(f"get_clock error: {e}")
            return {"is_open": False}

    async def submit_market_order(
        self,
        symbol: str,
        qty: Optional[int] = None,
        side: str = "buy",
        take_profit_price: Optional[float] = None,
        stop_loss_price: Optional[float] = None,
        notional: Optional[float] = None,
    ) -> dict:
        data: Dict[str, Any] = {
            "symbol": symbol,
            "side": side,
            "type": "market",
            "time_in_force": "day",
        }
        if notional is not None:
            data["notional"] = f"{float(notional):.9f}".rstrip("0").rstrip(".")
        elif qty is not None:
            data["qty"] = str(qty)
        else:
            logger.error("submit_market_order requires qty or notional")
            return {}
        if notional is None and take_profit_price and stop_loss_price:
            data["order_class"] = "bracket"
            data["take_profit"] = {"limit_price": str(round(take_profit_price, 2))}
            data["stop_loss"] = {"stop_price": str(round(stop_loss_price, 2))}
        try:
            return await asyncio.to_thread(self._post, "/v2/orders", data)
        except Exception as e:
            logger.error(f"submit_order error: {e}")
            return {}

    async def is_fractionable(self, symbol: str) -> bool:
        """Return True if Alpaca reports the asset as fractionable."""
        try:
            asset = await asyncio.to_thread(self._get, f"/v2/assets/{symbol}")
            return bool(asset.get("fractionable", False))
        except Exception as e:
            logger.warning(f"is_fractionable {symbol} error: {e}")
            return False

    async def submit_limit_order(
        self,
        symbol: str,
        qty: int,
        side: str,
        limit_price: float,
        take_profit_price: Optional[float] = None,
        stop_loss_price: Optional[float] = None,
    ) -> dict:
        data: Dict[str, Any] = {
            "symbol": symbol,
            "qty": str(qty),
            "side": side,
            "type": "limit",
            "limit_price": str(round(limit_price, 2)),
            "time_in_force": "day",
        }
        if take_profit_price and stop_loss_price:
            data["order_class"] = "bracket"
            data["take_profit"] = {"limit_price": str(round(take_profit_price, 2))}
            data["stop_loss"] = {"stop_price": str(round(stop_loss_price, 2))}
        try:
            return await asyncio.to_thread(self._post, "/v2/orders", data)
        except Exception as e:
            logger.error(f"submit_limit_order error: {e}")
            return {}

    async def cancel_all_orders(self) -> int:
        try:
            return await asyncio.to_thread(self._delete, "/v2/orders")
        except Exception as e:
            logger.error(f"cancel_all_orders error: {e}")
            return 0

    async def close_all_positions(self, cancel_orders: bool = True) -> int:
        try:
            url = "/v2/positions?cancel_orders=true" if cancel_orders else "/v2/positions"
            return await asyncio.to_thread(self._delete, url)
        except Exception as e:
            logger.error(f"close_all_positions error: {e}")
            return 0

    async def close_position(self, symbol: str) -> dict:
        try:
            return await asyncio.to_thread(self._delete, f"/v2/positions/{symbol}")
        except Exception as e:
            logger.error(f"close_position {symbol} error: {e}")
            return {}

    async def cancel_order(self, order_id: str) -> bool:
        try:
            status = await asyncio.to_thread(self._delete, f"/v2/orders/{order_id}")
            return status in (200, 204)
        except Exception as e:
            logger.warning(f"cancel_order {order_id} error: {e}")
            return False

    async def get_orders_for_symbol(self, symbol: str, status: str = "open") -> list:
        try:
            orders = await asyncio.to_thread(self._get, f"/v2/orders?status={status}&symbols={symbol}")
            return orders if isinstance(orders, list) else []
        except Exception as e:
            logger.warning(f"get_orders_for_symbol {symbol} error: {e}")
            return []

    async def submit_stop_order(self, symbol: str, qty: int, stop_price: float, side: str = "sell") -> dict:
        data = {
            "symbol": symbol,
            "qty": str(qty),
            "side": side,
            "type": "stop",
            "stop_price": str(round(stop_price, 2)),
            "time_in_force": "gtc",
        }
        try:
            return await asyncio.to_thread(self._post, "/v2/orders", data)
        except Exception as e:
            logger.error(f"submit_stop_order {symbol} error: {e}")
            return {}

    async def partial_close(self, symbol: str, qty: int, side: str = "sell") -> dict:
        """Partially close a position. Use side='buy' for short positions (buy-to-cover)."""
        data = {
            "symbol": symbol,
            "qty": str(qty),
            "side": side,
            "type": "market",
            "time_in_force": "day",
        }
        try:
            return await asyncio.to_thread(self._post, "/v2/orders", data)
        except Exception as e:
            logger.error(f"partial_close {symbol} x{qty} side={side} error: {e}")
            return {}

    async def is_asset_shortable(self, symbol: str) -> bool:
        """Return True if Alpaca reports the stock as shortable AND easy_to_borrow."""
        try:
            asset = await asyncio.to_thread(self._get, f"/v2/assets/{symbol}")
            return bool(asset.get("shortable", False) and asset.get("easy_to_borrow", False))
        except Exception as e:
            logger.warning(f"is_asset_shortable {symbol} error: {e}")
            return False

    # ── Data API screener (data.alpaca.markets) ──────────────────────────

    def _data_get(self, path: str) -> Any:
        r = self.session.get(f"https://data.alpaca.markets{path}", timeout=15)
        r.raise_for_status()
        return r.json()

    async def get_most_active(self, top: int = 50) -> list[str]:
        """Top stocks by trading volume via Alpaca screener."""
        try:
            data = await asyncio.to_thread(self._data_get, f"/v1beta1/screener/stocks/most-actives?by=volume&top={top}")
            return [item["symbol"] for item in data.get("most_actives", []) if item.get("symbol")]
        except Exception as e:
            logger.warning(f"get_most_active error: {e}")
            return []

    async def get_portfolio_history(self, period: str = "1M", timeframe: str = "1D", extended_hours: bool = True, start_date: str = "") -> dict:
        """Fetch portfolio value history from Alpaca.
        period: 1D, 1W, 1M, 3M, 6M, 1A
        timeframe: 1Min, 5Min, 15Min, 1H, 1D
        start_date: optional ISO date string (YYYY-MM-DD) to cap history start
        Returns list of {ts, value} dicts.
        """
        try:
            params = f"?period={period}&timeframe={timeframe}&extended_hours={str(extended_hours).lower()}"
            if start_date:
                params += f"&start={start_date[:10]}"
            raw = await asyncio.to_thread(self._get, f"/v2/account/portfolio/history{params}")
            timestamps = raw.get("timestamp", [])
            equity = raw.get("equity", [])
            result = []
            for ts, val in zip(timestamps, equity):
                if val is not None and val > 0:
                    from datetime import datetime, timezone
                    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
                    result.append({"ts": dt.isoformat(), "value": round(val, 2)})
            return result
        except Exception as e:
            logger.warning(f"get_portfolio_history error: {e}")
            return []

    async def get_top_movers(self, top: int = 50, market_type: str = "stocks") -> list[str]:
        """Top gainers via Alpaca screener."""
        try:
            data = await asyncio.to_thread(self._data_get, f"/v1beta1/screener/{market_type}/movers?top={top}")
            gainers = [item["symbol"] for item in data.get("gainers", []) if item.get("symbol")]
            return gainers
        except Exception as e:
            logger.warning(f"get_top_movers error: {e}")
            return []

    async def get_snapshot(self, symbol: str) -> dict:
        """Get real-time snapshot: latest trade, quote, minute bar, daily bar."""
        try:
            return await asyncio.to_thread(self._data_get, f"/v2/stocks/{symbol}/snapshot?feed={self.data_feed}")
        except Exception as e:
            logger.warning(f"get_snapshot {symbol} error: {e}")
            return {}

    async def get_bars(self, symbol: str, timeframe: str = "5Min", limit: int = 6) -> list[dict]:
        """Get recent intraday bars (default: last 6 x 5-min = 30 min)."""
        try:
            data = await asyncio.to_thread(
                self._data_get,
                f"/v2/stocks/{symbol}/bars?timeframe={timeframe}&limit={limit}&feed={self.data_feed}",
            )
            return data.get("bars", [])
        except Exception as e:
            logger.warning(f"get_bars {symbol} error: {e}")
            return []

    async def get_market_bars_range(self, symbols: list[str], timeframe: str, start: str, end: str) -> dict:
        """Get historical bars for multiple symbols in a specific time range (paginated)."""
        if not symbols:
            return {}
        try:
            merged: dict[str, list[dict]] = {}
            syms = ",".join(symbols)
            page_token: Optional[str] = None
            for _ in range(10):
                url = (
                    f"/v2/stocks/bars?symbols={syms}&timeframe={timeframe}"
                    f"&start={start}&end={end}&limit=10000&feed={self.data_feed}"
                )
                if page_token:
                    url += f"&page_token={page_token}"
                data = await asyncio.to_thread(self._data_get, url)
                bars = data.get("bars") or {}
                if isinstance(bars, dict):
                    for sym, sym_bars in bars.items():
                        if sym_bars:
                            merged.setdefault(sym, []).extend(sym_bars)
                page_token = data.get("next_page_token")
                if not page_token:
                    break
            return merged
        except Exception as e:
            logger.warning(f"get_market_bars_range {','.join(symbols)} error: {e}")
            return {}
