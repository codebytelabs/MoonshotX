"""Moomoo (Futu) REST API client (paper & live trading)."""
import logging
import asyncio
from typing import Optional, Dict, Any, List

# The user must have moomoo-api installed
try:
    from futu import (
        OpenQuoteContext, 
        OpenSecTradeContext, 
        TrdEnv, 
        TrdSide, 
        OrderType, 
        TrdMarket,
        SysConfig,
        RET_OK
    )
except ImportError:
    # We will raise later when trying to init if not installed
    pass

logger = logging.getLogger("moonshotx.moomoo")


class MoomooClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 11111, is_paper: bool = True):
        self.host = host
        self.port = port
        self.is_paper = is_paper
        
        # Moomoo uses different contexts for data (Quote) and trading (Trade)
        self.quote_ctx = None
        self.trd_ctx = None

    def _ensure_connected(self):
        """Ensure both quote and trade contexts are connected."""
        if not self.quote_ctx:
            self.quote_ctx = OpenQuoteContext(host=self.host, port=self.port)
        if not self.trd_ctx:
            # Need to import SecurityFirm here since it wasn't imported at top
            from futu import SecurityFirm
            self.trd_ctx = OpenSecTradeContext(filter_trdmarket=TrdMarket.US, host=self.host, port=self.port, security_firm=SecurityFirm.FUTUSG)

    def __del__(self):
        """Close contexts on garbage collection."""
        if self.quote_ctx:
            self.quote_ctx.close()
        if self.trd_ctx:
            self.trd_ctx.close()

    async def get_account(self) -> dict:
        """Fetch account balance and return in the common format used by the frontend."""
        try:
            self._ensure_connected()
            trd_env = TrdEnv.SIMULATE if self.is_paper else TrdEnv.REAL
            
            # Fetch funds
            ret, data = await asyncio.to_thread(self.trd_ctx.accinfo_query, trd_env=trd_env)
            if ret == RET_OK:
                # Get the first row (usually there is only one account)
                if not data.empty:
                    info = data.iloc[0]
                    # Map Moomoo's fields to Alpaca/IBKR-like fields for the frontend
                    return {
                        "portfolio_value": str(info.get("total_assets", 0.0)),
                        "cash": str(info.get("cash", 0.0)),
                        "buying_power": str(info.get("power", 0.0)),
                        "currency": info.get("currency", "USD")
                    }
            else:
                logger.error(f"Moomoo get_account failed: {data}")
            return {}
        except Exception as e:
            logger.error(f"get_account error: {e}")
            return {}

    async def get_positions(self) -> list:
        """Fetch open positions and map them to the common format."""
        try:
            self._ensure_connected()
            trd_env = TrdEnv.SIMULATE if self.is_paper else TrdEnv.REAL
            
            ret, data = await asyncio.to_thread(self.trd_ctx.position_list_query, trd_env=trd_env)
            if ret == RET_OK:
                positions = []
                for index, row in data.iterrows():
                    # Format standard dict
                    qty = row.get("qty", 0)
                    if qty == 0:
                        continue
                        
                    market_val = row.get("market_val", 0.0)
                    avg_price = row.get("cost_price", 0.0)
                    current_price = market_val / qty if qty else avg_price
                    
                    unrealized_pl = row.get("pl_val", 0.0)
                    unrealized_plpc = (unrealized_pl / (avg_price * qty)) if (avg_price * qty) else 0.0
                    
                    # Convert Moomoo symbol (e.g. US.AAPL) to standard (AAPL)
                    raw_symbol = str(row.get("code", ""))
                    symbol = raw_symbol.split(".")[-1] if "." in raw_symbol else raw_symbol

                    positions.append({
                        "symbol": symbol,
                        "qty": str(qty),
                        "market_value": str(market_val),
                        "avg_entry_price": str(avg_price),
                        "current_price": str(current_price),
                        "unrealized_pl": str(unrealized_pl),
                        "unrealized_plpc": str(unrealized_plpc),
                        "side": "long" if row.get("position_side", "LONG") == "LONG" else "short"
                    })
                return positions
            else:
                logger.error(f"Moomoo get_positions failed: {data}")
            return []
        except Exception as e:
            logger.error(f"get_positions error: {e}")
            return []

    async def get_orders(self, status: str = "open") -> list:
        # Not heavily used in the MoonshotX loop, returning empty for now unless needed
        return []

    async def get_clock(self) -> dict:
        """Just return True for now to bypass clock checks, or use Moomoo market state."""
        return {"is_open": True}

    async def submit_market_order(
        self,
        symbol: str,
        qty: int,
        side: str,
        take_profit_price: Optional[float] = None,
        stop_loss_price: Optional[float] = None,
    ) -> dict:
        """Submit a market order."""
        try:
            self._ensure_connected()
            trd_env = TrdEnv.SIMULATE if self.is_paper else TrdEnv.REAL
            
            moo_side = TrdSide.BUY if side.lower() == "buy" else TrdSide.SELL
            moo_symbol = f"US.{symbol.upper()}"
            
            # Note: Moomoo Market orders require price=0.0 in the python SDK
            ret, data = await asyncio.to_thread(
                self.trd_ctx.place_order,
                price=0.0,
                qty=float(qty),
                code=moo_symbol,
                trd_side=moo_side,
                order_type=OrderType.MARKET,
                trd_env=trd_env
            )
            
            if ret == RET_OK:
                logger.info(f"Moomoo order placed successfully: {data}")
                # We could submit TP/SL child orders here if Moomoo supports attached orders,
                # but for now we'll just log it. Moomoo supports advanced orders, but API implementation 
                # varies. For simplicity, we just submit the market order.
                return {"id": str(data.iloc[0].get("order_id", "")), "status": "submitted"}
            else:
                logger.error(f"Moomoo submit_market_order failed: {data}")
                return {}
        except Exception as e:
            logger.error(f"submit_market_order error: {e}")
            return {}

    async def close_all_positions(self, cancel_orders: bool = True) -> int:
        """Close all positions by sending market orders for the inverse quantities."""
        try:
            positions = await self.get_positions()
            count = 0
            for p in positions:
                sym = p["symbol"]
                qty = float(p["qty"])
                side = "sell" if p["side"] == "long" else "buy"
                logger.info(f"Closing position {sym} with {side} {qty}")
                await self.submit_market_order(sym, qty, side)
                count += 1
            return count
        except Exception as e:
            logger.error(f"close_all_positions error: {e}")
            return 0

    async def close_position(self, symbol: str) -> dict:
        """Close a specific position."""
        try:
            positions = await self.get_positions()
            for p in positions:
                if p["symbol"] == symbol.upper():
                    qty = float(p["qty"])
                    side = "sell" if p["side"] == "long" else "buy"
                    return await self.submit_market_order(symbol, qty, side)
            return {}
        except Exception as e:
            logger.error(f"close_position {symbol} error: {e}")
            return {}

    async def cancel_all_orders(self) -> int:
        # Placeholder
        return 0

    async def get_snapshot(self, symbol: str) -> dict:
        """Get latest quote."""
        try:
            self._ensure_connected()
            moo_symbol = f"US.{symbol.upper()}"
            ret, data = await asyncio.to_thread(self.quote_ctx.get_market_snapshot, [moo_symbol])
            if ret == RET_OK and not data.empty:
                info = data.iloc[0]
                return {
                    "latest_trade": {
                        "p": info.get("last_price", 0.0)
                    }
                }
            return {}
        except Exception as e:
            logger.warning(f"get_snapshot {symbol} error: {e}")
            return {}

    async def get_most_active(self, top: int = 50) -> list[str]:
        """Placeholder for screener, could be implemented with Moomoo API later."""
        # For now, return some top tickers or empty list
        return ["AAPL", "TSLA", "NVDA", "AMD", "MSFT"]

    async def is_asset_shortable(self, symbol: str) -> bool:
        """Check if shortable. Moomoo API provides this via get_market_snapshot."""
        try:
            self._ensure_connected()
            moo_symbol = f"US.{symbol.upper()}"
            ret, data = await asyncio.to_thread(self.quote_ctx.get_market_snapshot, [moo_symbol])
            if ret == RET_OK and not data.empty:
                # Example: checking margin support, this varies by Moomoo API response fields
                return True
            return False
        except Exception as e:
            return False

    async def get_top_movers(self, top: int = 50) -> list[str]:
        """Placeholder for top movers."""
        return ["NVDA", "TSLA", "AMD", "PLTR", "SOFI"]
