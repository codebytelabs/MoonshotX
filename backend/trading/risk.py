"""Risk management — portfolio-scaled, regime-adaptive position & trade limits."""
import logging
import math
import os
from datetime import date, datetime, timezone, timedelta
from typing import Optional
from motor.motor_asyncio import AsyncIOMotorDatabase
from trading.reversal import REVERSAL_MAX_POSITIONS

logger = logging.getLogger("moonshotx.risk")

# ── Regime profiles ───────────────────────────────────────────────────────────
# Each regime defines:
#   size_mult        — multiplier on per-trade risk allocation
#   target_pos_pct   — target % of portfolio per single position (for sizing cap)
#   regime_pos_mult  — multiplier on portfolio-scaled base for max positions
#   max_pos_cap      — absolute ceiling regardless of portfolio size
#   min_pos_floor    — minimum positions allowed (if regime trades at all)
#   scan_mult        — how many candidates to scan relative to max positions
#   allow_longs      — whether to open new long positions
#   daily_trade_mult — multiplier on base daily trade limit
REGIME_PROFILES = {
    # allow_shorts / max_short_pos / short_conf / short_size_mult / max_new_shorts_per_loop
    # bull:    NO shorts — squeeze risk, trend works against shorts
    # neutral: selective shorts, 1 position, high conviction
    # fear:    primary short window, 2 positions, standard conviction
    # choppy:  cautious shorts only, 1 position, very high conviction
    # bear:    main shorting regime, up to 4 positions
    # x-fear:  NO shorts — gaps, halts, liquidity collapses
    "bull":         {"size_mult": 1.35, "target_pos_pct": 0.25, "regime_pos_mult": 1.00, "max_pos_cap": 8, "min_pos_floor": 2, "scan_mult": 2.0, "allow_longs": True,  "daily_trade_mult": 1.5, "max_new_per_loop": 3, "allow_shorts": False, "max_short_pos": 0, "short_conf": 1.0,  "short_size_mult": 0.0, "max_new_shorts_per_loop": 0},
    "neutral":      {"size_mult": 1.10, "target_pos_pct": 0.20, "regime_pos_mult": 0.75, "max_pos_cap": 8, "min_pos_floor": 2, "scan_mult": 2.0, "allow_longs": True,  "daily_trade_mult": 1.2, "max_new_per_loop": 2, "allow_shorts": True,  "max_short_pos": 1, "short_conf": 0.80, "short_size_mult": 0.6, "max_new_shorts_per_loop": 1},
    "fear":         {"size_mult": 0.70, "target_pos_pct": 0.15, "regime_pos_mult": 0.50, "max_pos_cap": 10, "min_pos_floor": 2, "scan_mult": 1.5, "allow_longs": True,  "daily_trade_mult": 0.8, "max_new_per_loop": 2, "allow_shorts": True,  "max_short_pos": 2, "short_conf": 0.78, "short_size_mult": 0.8, "max_new_shorts_per_loop": 1},
    "choppy":       {"size_mult": 0.40, "target_pos_pct": 0.15, "regime_pos_mult": 0.40, "max_pos_cap": 8,  "min_pos_floor": 1, "scan_mult": 1.5, "allow_longs": True,  "daily_trade_mult": 0.6, "max_new_per_loop": 2, "allow_shorts": True,  "max_short_pos": 1, "short_conf": 0.85, "short_size_mult": 0.5, "max_new_shorts_per_loop": 1},
    "bear_mode":    {"size_mult": 0.30, "target_pos_pct": 0.20, "regime_pos_mult": 0.25, "max_pos_cap": 4,  "min_pos_floor": 0, "scan_mult": 1.0, "allow_longs": False, "daily_trade_mult": 0.5, "max_new_per_loop": 0, "allow_shorts": True,  "max_short_pos": 4, "short_conf": 0.75, "short_size_mult": 1.0, "max_new_shorts_per_loop": 2},
    "extreme_fear": {"size_mult": 0.00, "target_pos_pct": 1.00, "regime_pos_mult": 0.00, "max_pos_cap": 0,  "min_pos_floor": 0, "scan_mult": 0.0, "allow_longs": False, "daily_trade_mult": 0.0, "max_new_per_loop": 0, "allow_shorts": False, "max_short_pos": 0, "short_conf": 1.0,  "short_size_mult": 0.0, "max_new_shorts_per_loop": 0},
}

# ── Base guardrails (scale with portfolio) ────────────────────────────────────
BASE_CONFIG = {
    "max_daily_loss_pct": 0.03,        # 3% daily stop
    "max_drawdown_pct": 0.15,          # 15% total drawdown kill switch
    "base_daily_trades": 25,           # base trades/day (scaled by regime)
    "risk_per_trade_pct": 0.01,        # Phase1 rocket: 1% risk base
    "consecutive_loss_pause": 4,       # pause after N consecutive losses
    "pause_minutes": 20,               # pause duration
    "min_position_value": 100,         # never open a position smaller than this
    "bayesian_threshold": 0.45,
}

MAX_POSITION_PCT_CAP = 0.35  # no single long exceeds 35% of portfolio

# ── Pulse v2.3 ("Apex OpenDrive") Pareto Frontier profiles ────────────────────
PULSE_PROFILES = {
    "apex_opendrive": {
        "name": "apex_opendrive",
        "label": "Apex OpenDrive",
        "risk_pct": 0.010,
        "max_positions": 4,
        "exit_mode": "fixed_2r",
        "orb_bars": 1,
        "open_drive_only": True,
        "rvol_rs_gate": True,
        "dd_caution_pct": -1.25,
        "dd_halt_pct": -2.25,
    },
    "capital_shield": {
        "name": "capital_shield",
        "label": "Capital Shield",
        "risk_pct": 0.0075,
        "max_positions": 3,
        "exit_mode": "fixed_2r",
        "orb_bars": 1,
        "open_drive_only": True,
        "rvol_rs_gate": True,
        "dd_caution_pct": -1.25,
        "dd_halt_pct": -2.25,
    },
    "apex_growth": {
        "name": "apex_growth",
        "label": "Apex Growth",
        "risk_pct": 0.015,
        "max_positions": 5,
        "exit_mode": "fixed_2r",
        "orb_bars": 1,
        "open_drive_only": True,
        "rvol_rs_gate": True,
        "dd_caution_pct": -1.25,
        "dd_halt_pct": -2.25,
    },
}


def get_pulse_profile(name: str | None = None) -> dict:
    """Resolve active Pulse v2.3 profile preset, defaulting to apex_opendrive."""
    key = (name or os.getenv("PULSE_PROFILE", "apex_opendrive") or "apex_opendrive").strip().lower()
    return dict(PULSE_PROFILES.get(key, PULSE_PROFILES["apex_opendrive"]))


def compute_vol_scale(daily_atr_pct: float | None) -> float:
    """Inverse Daily-ATR vol targeting clamped to [0.55, 1.25] around 2.5% ATR."""
    if daily_atr_pct is None:
        return 1.0
    val = float(daily_atr_pct)
    if not math.isfinite(val) or val <= 0:
        return 1.0
    return max(0.55, min(1.25, 0.025 / val))


def compute_vol_regime_mult(
    spy_pk_vol_ratio: float | None,
    threshold: float = 1.30,
    cut_mult: float = 0.60,
) -> float:
    """Return 0.60x throttle when SPY causal Parkinson vol ratio (pk_5d/pk_22d) > 1.30, else 1.0."""
    if spy_pk_vol_ratio is None:
        return 1.0
    try:
        val = float(spy_pk_vol_ratio)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(val) or val <= 0:
        return 1.0
    return float(cut_mult) if val > threshold else 1.0


def evaluate_intraday_dd_governor(
    equity: float,
    sod_equity: float,
    caution_pct: float = -1.25,
    halt_pct: float = -2.25,
) -> dict:
    """Evaluate 2-step intraday drawdown governor against start-of-day equity."""
    if sod_equity <= 0:
        return {"state": "NORMAL", "size_mult": 1.0, "intraday_dd_pct": 0.0}
    dd_pct = ((equity - sod_equity) / sod_equity) * 100.0
    rounded_dd = round(dd_pct, 4)
    if dd_pct <= halt_pct:
        return {"state": "HALT_ENTRIES", "size_mult": 0.0, "intraday_dd_pct": rounded_dd}
    if dd_pct <= caution_pct:
        return {"state": "CAUTION", "size_mult": 0.5, "intraday_dd_pct": rounded_dd}
    return {"state": "NORMAL", "size_mult": 1.0, "intraday_dd_pct": rounded_dd}

# FINRA Reg Notice 26-10 default-off; configurable for legacy brokers
PDT_GUARD = os.environ.get("PDT_GUARD", "false").lower() == "true"


def marketable_limit_price(side: str, ref_price: float, collar_bps: int = 15) -> float:
    """Return a marketable limit price with a bps collar around ref_price."""
    if ref_price <= 0:
        return 0.0
    collar = collar_bps / 10_000.0
    if side.lower() in ("buy", "long"):
        return round(ref_price * (1.0 + collar), 2)
    return round(ref_price * (1.0 - collar), 2)


def _get_profile(regime: str) -> dict:
    return REGIME_PROFILES.get(regime, REGIME_PROFILES["neutral"])


class RiskManager:
    def __init__(self, db: AsyncIOMotorDatabase):
        self.db = db
        self.daily_trades = 0
        self.daily_pnl = 0.0
        self.initial_capital = 0.0
        self.current_capital = 0.0
        self.consecutive_losses = 0
        self.pause_until: Optional[datetime] = None
        self._date = datetime.now(timezone.utc).date()
        self._recent_day_trade_dates: list[date] = []

    @staticmethod
    def marketable_limit_price(side: str, ref_price: float, collar_bps: int = 15) -> float:
        return marketable_limit_price(side, ref_price, collar_bps)

    def record_day_trade(self, d: date | None = None):
        """Record a day trade date for FINRA PDT tracking."""
        trade_date = d if d is not None else datetime.now(timezone.utc).date()
        self._recent_day_trade_dates.append(trade_date)

    def _reset_daily(self):
        today = datetime.now(timezone.utc).date()
        if today != self._date:
            self.daily_trades = 0
            self.daily_pnl = 0.0
            self.consecutive_losses = 0
            self.pause_until = None
            self._date = today

    # ── Dynamic limits ────────────────────────────────────────────────────

    def max_positions(self, regime: str, portfolio_value: float = 0, reversal_day: bool = False) -> int:
        """Portfolio-scaled max positions: log-scaled base × regime multiplier.

        Larger portfolios get more positions for diversification:
          $25K → base 6, $50K → 8, $100K → 10, $200K → 12, $500K → 16, $1M → 18
        Regime then narrows or widens:
          bull × 1.0, neutral × 0.75, fear × 0.50, choppy × 0.40, bear × 0.25
        """
        pv = portfolio_value or self.current_capital or 50_000
        p = _get_profile(regime)
        regime_mult = p.get("regime_pos_mult", 0.5)
        if regime_mult == 0.0 or p["size_mult"] == 0.0:
            return 0
        base = min(20, int(4 * math.log2(max(pv, 25_000) / 25_000) + 6))
        raw = max(1, int(base * regime_mult))
        cap = max(p["min_pos_floor"], min(raw, p["max_pos_cap"]))
        if reversal_day and regime in ("choppy", "fear", "neutral"):
            cap = min(REVERSAL_MAX_POSITIONS, cap + 1)
        # Phase1 rocket: hard-cap concentration on small accounts
        if pv < 25_000:
            small_cap = {"bull": 3, "neutral": 3, "fear": 2, "choppy": 1}.get(regime)
            if small_cap is not None:
                cap = min(cap, small_cap)
        return max(p["min_pos_floor"], cap)

    def max_daily_trades(self, regime: str) -> int:
        p = _get_profile(regime)
        return max(5, int(BASE_CONFIG["base_daily_trades"] * p["daily_trade_mult"]))

    def candidates_to_scan(self, regime: str, portfolio_value: float = 0, reversal_day: bool = False) -> int:
        """How many candidates the scanner should evaluate per cycle."""
        p = _get_profile(regime)
        max_pos = self.max_positions(regime, portfolio_value, reversal_day=reversal_day)
        if max_pos <= 0:
            return 0
        mult = p["scan_mult"] + (0.5 if reversal_day else 0.0)
        return max(12, int(max_pos * mult))

    def can_add_position(
        self, regime: str, open_count: int, portfolio_value: float = 0, reversal_day: bool = False,
    ) -> bool:
        return open_count < self.max_positions(regime, portfolio_value, reversal_day=reversal_day)

    def max_new_per_loop(self, regime: str, reversal_day: bool = False) -> int:
        """Max new entries allowed per single loop cycle."""
        return _get_profile(regime).get("max_new_per_loop", 2)

    def _effective_daily_pnl(self) -> float:
        """Use worst of realized daily_pnl and live equity delta (unrealized + realized)."""
        if self.current_capital > 0 and self.initial_capital > 0:
            return min(self.daily_pnl, self.current_capital - self.initial_capital)
        return self.daily_pnl

    # ── Trade gates ───────────────────────────────────────────────────────

    def can_trade(self, regime: str) -> tuple[bool, str]:
        self._reset_daily()

        if PDT_GUARD and 0 < self.current_capital < 25_000:
            today = datetime.now(timezone.utc).date()
            cutoff = today - timedelta(days=7)
            self._recent_day_trade_dates = [
                dt for dt in self._recent_day_trade_dates if dt >= cutoff
            ]
            if len(self._recent_day_trade_dates) >= 3:
                return False, "PDT guard: 3 day trades in 5 sessions under $25k"

        if self.pause_until and datetime.now(timezone.utc) < self.pause_until:
            return False, f"Consecutive loss pause until {self.pause_until.strftime('%H:%M')}"

        max_trades = self.max_daily_trades(regime)
        if self.daily_trades >= max_trades:
            return False, f"Max daily trades reached ({max_trades})"

        if self.current_capital > 0 and self.initial_capital > 0:
            daily_loss_pct = self._effective_daily_pnl() / self.initial_capital
            if daily_loss_pct <= -BASE_CONFIG["max_daily_loss_pct"]:
                return False, f"Daily loss limit hit ({daily_loss_pct:.1%})"

            total_drawdown = (self.current_capital - self.initial_capital) / self.initial_capital
            if total_drawdown <= -BASE_CONFIG["max_drawdown_pct"]:
                return False, f"Max drawdown exceeded ({total_drawdown:.1%})"

        p = _get_profile(regime)
        if not p["allow_longs"]:
            return False, f"Longs blocked in {regime} regime"

        return True, "ok"

    def can_short(self, regime: str) -> tuple[bool, str]:
        """Check if short entries are allowed (parallel gate to can_trade for longs)."""
        self._reset_daily()

        if self.pause_until and datetime.now(timezone.utc) < self.pause_until:
            return False, f"Consecutive loss pause until {self.pause_until.strftime('%H:%M')}"

        if self.current_capital > 0 and self.initial_capital > 0:
            daily_loss_pct = self._effective_daily_pnl() / self.initial_capital
            if daily_loss_pct <= -BASE_CONFIG["max_daily_loss_pct"]:
                return False, f"Daily loss limit hit ({daily_loss_pct:.1%})"

            total_drawdown = (self.current_capital - self.initial_capital) / self.initial_capital
            if total_drawdown <= -BASE_CONFIG["max_drawdown_pct"]:
                return False, f"Max drawdown exceeded ({total_drawdown:.1%})"

        p = _get_profile(regime)
        if not p.get("allow_shorts", False):
            return False, f"Shorts not allowed in {regime} regime"

        return True, "ok"

    def max_short_positions(self, regime: str) -> int:
        """Maximum concurrent short positions allowed in this regime."""
        return _get_profile(regime).get("max_short_pos", 0)

    def max_new_shorts_per_loop(self, regime: str) -> int:
        """Max new short entries per single loop cycle."""
        return _get_profile(regime).get("max_new_shorts_per_loop", 0)

    def short_conf_threshold(self, regime: str) -> float:
        """Minimum LLM conviction score for a short to be executed."""
        return _get_profile(regime).get("short_conf", 1.0)

    def evaluate_dd_governor(self, equity: float, sod_equity: float) -> dict:
        """Evaluate intraday drawdown governor using the active Pulse profile thresholds."""
        profile = get_pulse_profile()
        return evaluate_intraday_dd_governor(
            equity=equity,
            sod_equity=sod_equity,
            caution_pct=profile["dd_caution_pct"],
            halt_pct=profile["dd_halt_pct"],
        )

    def calculate_short_size(
        self,
        portfolio_value: float,
        entry_price: float,
        stop_price: float,
        regime: str,
        confidence: float = 0.7,
        daily_atr_pct: float | None = None,
        dd_size_mult: float = 1.0,
        parkinson_vol_pct: float | None = None,
        vol_regime_mult: float = 1.0,
    ) -> int:
        """Position size for a short. Stop is ABOVE entry (stop_price > entry_price)."""
        if dd_size_mult <= 0 or vol_regime_mult <= 0:
            return 0
        p = _get_profile(regime)
        short_mult = p.get("short_size_mult", 0.0)
        if short_mult == 0.0 or entry_price <= 0 or stop_price <= entry_price:
            return 0

        if confidence >= 0.90:
            conf_mult = 1.5
        elif confidence >= 0.80:
            conf_mult = 1.2
        elif confidence >= 0.70:
            conf_mult = 1.0
        else:
            conf_mult = 0.6

        sizing_vol_pct = parkinson_vol_pct if (parkinson_vol_pct is not None and parkinson_vol_pct > 0) else daily_atr_pct
        vol_scale = compute_vol_scale(sizing_vol_pct)
        risk_pct = BASE_CONFIG["risk_per_trade_pct"] * short_mult * conf_mult * vol_scale * dd_size_mult * vol_regime_mult
        dollar_risk = portfolio_value * risk_pct
        stop_distance = abs(stop_price - entry_price) / entry_price
        if stop_distance < 0.005:
            stop_distance = 0.05

        raw_value = dollar_risk / stop_distance
        max_value = portfolio_value * min(p.get("target_pos_pct", 0.10) * 0.8, 0.40)
        position_value = min(raw_value, max_value)
        if position_value < BASE_CONFIG["min_position_value"]:
            return 0
        shares = int(position_value / entry_price)
        logger.info(
            f"Short size: conv={confidence:.2f} short_mult={short_mult}x "
            f"vol={vol_scale:.2f}x dd={dd_size_mult:.2f}x vreg={vol_regime_mult:.2f}x → ${position_value:,.0f} = {shares} shares @ ${entry_price:.2f} (stop=${stop_price:.2f})"
        )
        return max(1, shares)

    # ── Position sizing (portfolio-scaled) ────────────────────────────────

    def calculate_position_size(
        self,
        portfolio_value: float,
        entry_price: float,
        stop_price: float,
        regime: str,
        confidence: float = 0.7,
        daily_atr_pct: float | None = None,
        dd_size_mult: float = 1.0,
        parkinson_vol_pct: float | None = None,
        vol_regime_mult: float = 1.0,
    ) -> int:
        """Confidence-scaled position sizing.
        
        Conviction tiers (the primary sizing driver):
          >= 0.90  →  2.0x  (very high conviction = scale up aggressively)
          >= 0.80  →  1.5x  (high conviction = larger position)
          >= 0.70  →  1.0x  (moderate = standard size)
          >= 0.60  →  0.6x  (low-moderate = reduced)
          <  0.60  →  0.3x  (low conviction = minimal skin)
        """
        if dd_size_mult <= 0 or vol_regime_mult <= 0:
            return 0
        p = _get_profile(regime)
        if p["size_mult"] == 0.0 or entry_price <= 0 or stop_price <= 0:
            return 0

        # Conviction-tiered multiplier (primary sizing driver)
        if confidence >= 0.95:
            conf_mult = 2.2
        elif confidence >= 0.90:
            conf_mult = 1.8
        elif confidence >= 0.80:
            conf_mult = 1.4
        elif confidence >= 0.70:
            conf_mult = 1.0
        elif confidence >= 0.60:
            conf_mult = 0.6
        else:
            conf_mult = 0.3

        # 1% risk base, scaled by inverse Parkinson/Daily-ATR vol, DD governor & SPY vol-expansion throttle
        sizing_vol_pct = parkinson_vol_pct if (parkinson_vol_pct is not None and parkinson_vol_pct > 0) else daily_atr_pct
        vol_scale = compute_vol_scale(sizing_vol_pct)
        risk_pct = BASE_CONFIG["risk_per_trade_pct"] * p["size_mult"] * conf_mult * vol_scale * dd_size_mult * vol_regime_mult
        dollar_risk = portfolio_value * risk_pct
        stop_distance = abs(entry_price - stop_price) / entry_price

        if stop_distance < 0.005:
            stop_distance = 0.05   # floor at 5% if stop is suspiciously tight

        raw_value = dollar_risk / stop_distance
        # Bull: allow full MAX_POSITION_PCT_CAP; others keep confidence-lifted target
        if regime == "bull":
            max_pct = MAX_POSITION_PCT_CAP
        else:
            max_pct = p["target_pos_pct"] * (1.0 + max(0, confidence - 0.7) * 1.5)
        max_value = portfolio_value * min(max_pct, MAX_POSITION_PCT_CAP)
        position_value = min(raw_value, max_value)

        if position_value < BASE_CONFIG["min_position_value"]:
            return 0

        shares = int(position_value / entry_price)
        logger.info(
            f"Size calc: conv={confidence:.2f} conf_mult={conf_mult}x regime_mult={p['size_mult']}x "
            f"vol={vol_scale:.2f}x dd={dd_size_mult:.2f}x vreg={vol_regime_mult:.2f}x → ${position_value:,.0f} = {shares} shares @ ${entry_price:.2f}"
        )
        return max(1, shares)

    # ── Recording ─────────────────────────────────────────────────────────

    def record_trade(self, pnl: float):
        self._reset_daily()
        self.daily_trades += 1
        self.daily_pnl += pnl
        if pnl < 0:
            self.consecutive_losses += 1
            if self.consecutive_losses >= BASE_CONFIG["consecutive_loss_pause"]:
                self.pause_until = datetime.now(timezone.utc) + timedelta(minutes=BASE_CONFIG["pause_minutes"])
                logger.warning(f"{self.consecutive_losses} consecutive losses — pausing for {BASE_CONFIG['pause_minutes']} min")
        else:
            self.consecutive_losses = 0

    def set_capital(self, initial: float, current: float):
        self.initial_capital = initial
        self.current_capital = current

    def get_stats(self) -> dict:
        regime = "neutral"  # default for stats
        return {
            "daily_trades": self.daily_trades,
            "daily_pnl": round(self.daily_pnl, 2),
            "consecutive_losses": self.consecutive_losses,
            "pause_until": self.pause_until.isoformat() if self.pause_until else None,
            "max_daily_trades": self.max_daily_trades(regime),
            "portfolio_value": round(self.current_capital, 2),
        }
