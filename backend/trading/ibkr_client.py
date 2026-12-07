"""IBKR API client (paper trading via ib_insync)."""
import asyncio
import logging
from typing import Optional, Dict, Any

from ib_insync import IB, Stock, MarketOrder, LimitOrder, StopOrder, util, Contract

logger = logging.getLogger("moonshotx.ibkr")

class IBKRClient:
    """
    IBKR Execution Client via ib_insync.
    Provides an interface compatible with AlpacaClient for execution and portfolio queries.
    In Hybrid mode, MoonshotX uses this for execution and AlpacaClient for data.
    """
    def __init__(self, host: str = "127.0.0.1", port: int = 4002, client_id: int = 1):
        self.host = host
        self.port = port
        self.client_id = client_id
        self.ib = IB()
        self._connected = False

    async def _ensure_connected(self):
        if not self.ib.isConnected():
            try:
                # Use ib_insync's async connect mechanism
                await self.ib.connectAsync(self.host, self.port, clientId=self.client_id)
                self._connected = True
                logger.info(f"Connected to IBKR at {self.host}:{self.port}")
            except Exception as e:
                logger.error(f"Failed to connect to IBKR: {e}")
                self._connected = False

    async def get_account(self) -> dict:
        await self._ensure_connected()
        try:
            account_summary = self.ib.accountSummary()
            if not account_summary:
                return {}
                
            # Convert IBKR account summary to a dictionary
            acc_dict = {item.tag: item.value for item in account_summary}
            
            equity = float(acc_dict.get("NetLiquidation", 0))
            cash = float(acc_dict.get("TotalCashValue", 0))
            buying_power = float(acc_dict.get("BuyingPower", 0))
            last_equity = equity # We'd need historical equity to compute last_equity precisely
            
            return {
                "portfolio_value": equity,
                "equity": equity,
                "cash": cash,
                "buying_power": buying_power,
                "last_equity": last_equity,
                "status": "ACTIVE"
            }
        except Exception as e:
            logger.error(f"get_account error: {e}")
            return {}

    async def get_positions(self) -> list:
        await self._ensure_connected()
        try:
            # portfolio() gives positions WITH market prices and PNL
            portfolio_items = self.ib.portfolio()
            result = []
            
            for item in portfolio_items:
                if item.position == 0:
                    continue
                    
                entry_price = float(item.averageCost)
                market_price = float(item.marketPrice)
                qty = float(item.position)
                unrealized_pl = float(item.unrealizedPNL)
                
                # Alpaca represents short quantities as negative strings sometimes, but qty as float is standard
                # We return strings to match Alpaca's REST payload exactly
                unrealized_plpc = (unrealized_pl / (entry_price * abs(qty))) if entry_price > 0 else 0
                
                result.append({
                    "symbol": item.contract.symbol,
                    "qty": str(abs(qty)), # Absolute qty
                    "side": "long" if qty > 0 else "short",
                    "avg_entry_price": str(entry_price),
                    "current_price": str(market_price),
                    "market_value": str(item.marketValue),
                    "cost_basis": str(entry_price * abs(qty)),
                    "unrealized_pl": str(unrealized_pl),
                    "unrealized_plpc": str(unrealized_plpc),
                })
            return result
        except Exception as e:
            logger.error(f"get_positions error: {e}")
            return []

    async def get_orders(self, status: str = "open") -> list:
        await self._ensure_connected()
        try:
            if status == "open":
                open_trades = self.ib.openTrades()
            else:
                open_trades = self.ib.trades() # All trades for session
                
            result = []
            for trade in open_trades:
                result.append({
                    "id": str(trade.order.orderId), # IBKR uses numerical orderId
                    "client_order_id": trade.order.orderRef,
                    "symbol": trade.contract.symbol,
                    "qty": str(trade.order.totalQuantity),
                    "side": trade.order.action.lower(),
                    "type": trade.order.orderType.lower(),
                    "status": trade.orderStatus.status.lower()
                })
            return result
        except Exception as e:
            logger.error(f"get_orders error: {e}")
            return []

    async def get_clock(self) -> dict:
        # IBKR doesn't have a simple endpoint for this that maps directly.
        # Generally we should use the AlpacaClient for clock syncing.
        # Returning true allows the loop to run.
        return {"is_open": True}

    def _create_contract(self, symbol: str) -> Contract:
        contract = Stock(symbol, 'SMART', 'USD')
        self.ib.qualifyContracts(contract)
        return contract

    async def submit_market_order(
        self,
        symbol: str,
        qty: int,
        side: str,
        take_profit_price: Optional[float] = None,
        stop_loss_price: Optional[float] = None,
    ) -> dict:
        await self._ensure_connected()
        try:
            contract = self._create_contract(symbol)
            action = "BUY" if side.lower() == "buy" else "SELL"
            
            if take_profit_price and stop_loss_price:
                # Bracket order
                bracket = self.ib.bracketOrder(
                    action,
                    qty,
                    limitPrice=0, # Not used for market bracket entry usually, but ib_insync requires a price for the main limit order?
                    # Wait, bracketOrder in ib_insync requires a limit order for the parent.
                    # We can construct them manually for a market entry.
                    takeProfitPrice=take_profit_price,
                    stopLossPrice=stop_loss_price
                )
                # Change parent to Market
                bracket.parent.orderType = "MKT"
                bracket.parent.lmtPrice = 0
                
                for o in bracket:
                    self.ib.placeOrder(contract, o)
                return {"id": str(bracket.parent.orderId), "symbol": symbol, "status": "submitted"}
            else:
                order = MarketOrder(action, qty)
                trade = self.ib.placeOrder(contract, order)
                return {"id": str(trade.order.orderId), "symbol": symbol, "status": "submitted"}
        except Exception as e:
            logger.error(f"submit_market_order error: {e}")
            return {}

    async def submit_limit_order(
        self,
        symbol: str,
        qty: int,
        side: str,
        limit_price: float,
        take_profit_price: Optional[float] = None,
        stop_loss_price: Optional[float] = None,
    ) -> dict:
        await self._ensure_connected()
        try:
            contract = self._create_contract(symbol)
            action = "BUY" if side.lower() == "buy" else "SELL"
            
            if take_profit_price and stop_loss_price:
                bracket = self.ib.bracketOrder(
                    action,
                    qty,
                    limitPrice=limit_price,
                    takeProfitPrice=take_profit_price,
                    stopLossPrice=stop_loss_price
                )
                for o in bracket:
                    self.ib.placeOrder(contract, o)
                return {"id": str(bracket.parent.orderId), "symbol": symbol, "status": "submitted"}
            else:
                order = LimitOrder(action, qty, limit_price)
                trade = self.ib.placeOrder(contract, order)
                return {"id": str(trade.order.orderId), "symbol": symbol, "status": "submitted"}
        except Exception as e:
            logger.error(f"submit_limit_order error: {e}")
            return {}

    async def cancel_all_orders(self) -> int:
        await self._ensure_connected()
        try:
            open_trades = self.ib.openTrades()
            count = 0
            for trade in open_trades:
                self.ib.cancelOrder(trade.order)
                count += 1
            return 200 if count > 0 else 204
        except Exception as e:
            logger.error(f"cancel_all_orders error: {e}")
            return 0

    async def close_all_positions(self, cancel_orders: bool = True) -> int:
        await self._ensure_connected()
        try:
            if cancel_orders:
                await self.cancel_all_orders()
                
            positions = self.ib.positions()
            for pos in positions:
                if pos.position == 0:
                    continue
                action = "SELL" if pos.position > 0 else "BUY"
                contract = pos.contract
                order = MarketOrder(action, abs(pos.position))
                self.ib.placeOrder(contract, order)
            return 200
        except Exception as e:
            logger.error(f"close_all_positions error: {e}")
            return 0

    async def close_position(self, symbol: str) -> dict:
        await self._ensure_connected()
        try:
            positions = self.ib.positions()
            for pos in positions:
                if pos.contract.symbol == symbol and pos.position != 0:
                    action = "SELL" if pos.position > 0 else "BUY"
                    order = MarketOrder(action, abs(pos.position))
                    trade = self.ib.placeOrder(pos.contract, order)
                    return {"id": str(trade.order.orderId), "symbol": symbol}
            return {}
        except Exception as e:
            logger.error(f"close_position {symbol} error: {e}")
            return {}

    async def cancel_order(self, order_id: str) -> bool:
        await self._ensure_connected()
        try:
            # We need to find the order by ID
            for trade in self.ib.openTrades():
                if str(trade.order.orderId) == order_id:
                    self.ib.cancelOrder(trade.order)
                    return True
            return False
        except Exception as e:
            logger.warning(f"cancel_order {order_id} error: {e}")
            return False

    async def get_orders_for_symbol(self, symbol: str, status: str = "open") -> list:
        await self._ensure_connected()
        try:
            trades = self.ib.openTrades() if status == "open" else self.ib.trades()
            result = []
            for trade in trades:
                if trade.contract.symbol == symbol:
                    result.append({
                        "id": str(trade.order.orderId),
                        "client_order_id": trade.order.orderRef,
                        "symbol": trade.contract.symbol,
                        "qty": str(trade.order.totalQuantity),
                        "side": trade.order.action.lower(),
                        "type": trade.order.orderType.lower(),
                        "status": trade.orderStatus.status.lower()
                    })
            return result
        except Exception as e:
            logger.warning(f"get_orders_for_symbol {symbol} error: {e}")
            return []

    async def submit_stop_order(self, symbol: str, qty: int, stop_price: float, side: str = "sell") -> dict:
        await self._ensure_connected()
        try:
            contract = self._create_contract(symbol)
            action = "BUY" if side.lower() == "buy" else "SELL"
            order = StopOrder(action, qty, stop_price)
            # time_in_force "gtc" mapped by default if needed, ib_insync defaults to "DAY", so let's set it
            order.tif = "GTC"
            trade = self.ib.placeOrder(contract, order)
            return {"id": str(trade.order.orderId), "symbol": symbol, "status": "submitted"}
        except Exception as e:
            logger.error(f"submit_stop_order {symbol} error: {e}")
            return {}

    async def partial_close(self, symbol: str, qty: int, side: str = "sell") -> dict:
        await self._ensure_connected()
        try:
            contract = self._create_contract(symbol)
            action = "BUY" if side.lower() == "buy" else "SELL"
            order = MarketOrder(action, qty)
            trade = self.ib.placeOrder(contract, order)
            return {"id": str(trade.order.orderId), "symbol": symbol, "status": "submitted"}
        except Exception as e:
            logger.error(f"partial_close {symbol} error: {e}")
            return {}

    async def is_asset_shortable(self, symbol: str) -> bool:
        # In hybrid mode, this will be handled by Alpaca for data accuracy.
        # But if called on IBKR, we can default to assuming major stocks are shortable.
        return True
