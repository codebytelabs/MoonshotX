"""Self-Improvement Agent — automated performance review and mistake classification.

Runs after EOD close (or on-demand) to:
1. Analyze trade-level P&L attribution by strategy, regime, sector, time-of-day
2. Classify mistakes: signal error, execution error, regime misread, whipsaw
3. Detect strategy decay via rolling metrics
4. Propose parameter adjustments with data-driven reasoning
5. Persist reviews to MongoDB for long-term trend analysis
"""
import logging
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from typing import Optional

from motor.motor_asyncio import AsyncIOMotorDatabase

logger = logging.getLogger("moonshotx.self_improver")

# ── Mistake classification thresholds ────────────────────────────────────────
QUICK_LOSS_THRESHOLD_PCT = -1.5    # lost >1.5% within 30 min = bad entry signal
WHIPSAW_WINDOW_HOURS = 4           # re-entered same ticker within 4 hours
HIGH_DRAWDOWN_PCT = 10.0           # period drawdown > 10% = elevated concern
STRATEGY_DECAY_SHARPE = 0.3        # rolling Sharpe below 0.3 = possible decay


class SelfImproverAgent:
    """Analyzes past trades and proposes improvements."""

    def __init__(self, db: AsyncIOMotorDatabase):
        self.db = db

    async def run_daily_review(self) -> dict:
        """Quick end-of-day review. Called automatically after EOD close."""
        today = datetime.now(timezone.utc).date()
        start = datetime.combine(today, datetime.min.time()).replace(tzinfo=timezone.utc)

        trades = await self._get_trades(since=start)
        if not trades:
            return {"status": "no_trades", "date": str(today)}

        review = self._analyze_trades(trades, period_label=f"Daily ({today})")
        review["review_type"] = "daily"
        review["date"] = str(today)

        await self.db.self_improvement_reviews.insert_one({
            **review,
            "created_at": datetime.now(timezone.utc).isoformat(),
        })

        logger.info(
            f"[SELF-IMPROVE] Daily review: {review['total_trades']} trades, "
            f"P&L: ${review['total_pnl']:+,.2f}, "
            f"Win rate: {review['win_rate']:.0%}, "
            f"Issues: {len(review['issues'])}"
        )
        return review

    async def run_weekly_review(self, days: int = 7) -> dict:
        """Comprehensive weekly review with deeper analysis."""
        since = datetime.now(timezone.utc) - timedelta(days=days)
        trades = await self._get_trades(since=since)

        if not trades:
            return {"status": "no_trades", "period_days": days}

        review = self._analyze_trades(trades, period_label=f"Weekly ({days}d)")
        review["review_type"] = "weekly"
        review["period_days"] = days

        # Add rolling metrics from daily comparisons
        daily_comparisons = []
        cursor = self.db.daily_comparisons.find(
            {"date": {"$gte": since.isoformat()}}
        ).sort("date", 1)
        async for doc in cursor:
            daily_comparisons.append(doc)

        if daily_comparisons:
            returns = [d.get("portfolio_return_pct", 0) for d in daily_comparisons]
            review["daily_returns"] = returns
            review["best_day"] = max(returns)
            review["worst_day"] = min(returns)
            review["positive_days"] = sum(1 for r in returns if r > 0)
            review["negative_days"] = sum(1 for r in returns if r < 0)

            # Rolling Sharpe approximation (annualized)
            if len(returns) >= 3:
                import numpy as np
                mean_r = np.mean(returns)
                std_r = np.std(returns) if np.std(returns) > 0 else 1
                review["rolling_sharpe"] = round(float(mean_r / std_r * (252 ** 0.5)), 2)

                if review["rolling_sharpe"] < STRATEGY_DECAY_SHARPE:
                    review["issues"].append({
                        "type": "strategy_decay",
                        "severity": "WARNING",
                        "detail": f"Rolling Sharpe {review['rolling_sharpe']:.2f} below threshold ({STRATEGY_DECAY_SHARPE})",
                    })
                    review["proposals"].append(
                        "Review strategy parameters — rolling Sharpe indicates possible edge decay"
                    )

        await self.db.self_improvement_reviews.insert_one({
            **review,
            "created_at": datetime.now(timezone.utc).isoformat(),
        })

        logger.info(
            f"[SELF-IMPROVE] Weekly review: {review['total_trades']} trades over {days}d, "
            f"P&L: ${review['total_pnl']:+,.2f}, Issues: {len(review['issues'])}"
        )
        return review

    def _analyze_trades(self, trades: list, period_label: str = "") -> dict:
        """Core analysis logic shared by daily and weekly reviews."""
        total_pnl = 0.0
        winners = 0
        losers = 0
        by_regime = defaultdict(lambda: {"count": 0, "pnl": 0.0, "winners": 0})
        by_sector = defaultdict(lambda: {"count": 0, "pnl": 0.0})
        by_hour = defaultdict(lambda: {"count": 0, "pnl": 0.0})
        by_close_reason = defaultdict(int)
        issues = []
        proposals = []

        for t in trades:
            pnl = float(t.get("realized_pnl", t.get("pnl", 0)))
            total_pnl += pnl
            if pnl > 0:
                winners += 1
            elif pnl < 0:
                losers += 1

            regime = t.get("entry_regime", t.get("regime", "unknown"))
            by_regime[regime]["count"] += 1
            by_regime[regime]["pnl"] += pnl
            if pnl > 0:
                by_regime[regime]["winners"] += 1

            sector = t.get("sector", "unknown")
            by_sector[sector]["count"] += 1
            by_sector[sector]["pnl"] += pnl

            # Entry hour analysis
            entry_time = t.get("entry_time", t.get("opened_at", ""))
            if entry_time:
                try:
                    dt = datetime.fromisoformat(entry_time.replace("Z", "+00:00"))
                    hour = dt.hour
                    by_hour[hour]["count"] += 1
                    by_hour[hour]["pnl"] += pnl
                except (ValueError, AttributeError):
                    pass

            # Close reason tracking
            close_reason = t.get("close_reason", "unknown")
            by_close_reason[close_reason] += 1

        # ── Issue detection ──────────────────────────────────────────────
        total = len(trades)
        win_rate = winners / total if total > 0 else 0

        # High loss rate
        if total >= 5 and win_rate < 0.35:
            issues.append({
                "type": "low_win_rate",
                "severity": "WARNING",
                "detail": f"Win rate {win_rate:.0%} ({winners}W/{losers}L) is below 35%",
            })
            proposals.append(
                "Tighten entry criteria — consider raising LLM conviction threshold by 0.05"
            )

        # Excessive quick reversals (bad entry signals)
        quick_reversals = by_close_reason.get("quick_reversal", 0)
        if quick_reversals >= 3:
            issues.append({
                "type": "excessive_quick_reversals",
                "severity": "WARNING",
                "detail": f"{quick_reversals} quick reversal exits — entries are getting immediately rejected by the market",
            })
            proposals.append(
                "Strengthen intraday momentum gate — require more up-bars before entry, "
                "or increase the momentum confirmation window"
            )

        # Regime-specific poor performance
        for regime, stats in by_regime.items():
            if stats["count"] >= 3 and stats["pnl"] < 0:
                regime_wr = stats["winners"] / stats["count"] if stats["count"] > 0 else 0
                if regime_wr < 0.30:
                    issues.append({
                        "type": "regime_underperformance",
                        "severity": "ALERT",
                        "detail": f"Regime '{regime}': {stats['count']} trades, "
                                  f"P&L: ${stats['pnl']:+,.2f}, WR: {regime_wr:.0%}",
                    })
                    proposals.append(
                        f"Consider reducing position count or tightening stops in '{regime}' regime"
                    )

        # Worst hour detection
        worst_hour = None
        worst_hour_pnl = 0
        for hour, stats in by_hour.items():
            if stats["pnl"] < worst_hour_pnl and stats["count"] >= 2:
                worst_hour = hour
                worst_hour_pnl = stats["pnl"]
        if worst_hour is not None and worst_hour_pnl < -50:
            issues.append({
                "type": "bad_entry_timing",
                "severity": "INFO",
                "detail": f"Hour {worst_hour}:00 UTC has worst P&L: ${worst_hour_pnl:+,.2f}",
            })
            proposals.append(
                f"Consider blocking or reducing entries around {worst_hour}:00 UTC"
            )

        # Max loss trades
        max_loss_exits = by_close_reason.get("max_loss", 0)
        if max_loss_exits >= 3:
            issues.append({
                "type": "frequent_stop_outs",
                "severity": "WARNING",
                "detail": f"{max_loss_exits} max-loss stop-outs — stops may be too tight or entries too late",
            })
            proposals.append(
                "Review ATR-based stop distance — may need wider stops in current volatility"
            )

        return {
            "period": period_label,
            "total_trades": total,
            "winners": winners,
            "losers": losers,
            "win_rate": round(win_rate, 3),
            "total_pnl": round(total_pnl, 2),
            "avg_pnl": round(total_pnl / total, 2) if total > 0 else 0,
            "by_regime": {k: dict(v) for k, v in by_regime.items()},
            "by_sector": {k: dict(v) for k, v in by_sector.items()},
            "by_hour": {str(k): dict(v) for k, v in sorted(by_hour.items())},
            "by_close_reason": dict(by_close_reason),
            "issues": issues,
            "proposals": proposals,
        }

    async def _get_trades(self, since: datetime) -> list:
        """Fetch closed trades from MongoDB since a given datetime."""
        trades = []
        cursor = self.db.positions.find({
            "status": "closed",
            "closed_at": {"$gte": since.isoformat()},
        }).sort("closed_at", -1)
        async for doc in cursor:
            doc.pop("_id", None)
            trades.append(doc)
        return trades

    async def get_review_summary_text(self, days: int = 7) -> str:
        """Human-readable review summary for Claude Code / API."""
        review = await self.run_weekly_review(days)

        if review.get("status") == "no_trades":
            return f"## Self-Improvement Review\n\nNo trades in the last {days} days."

        lines = [
            f"## Self-Improvement Review — Last {review.get('period_days', days)} Days",
            "",
            f"**Trades:** {review['total_trades']} ({review['winners']}W / {review['losers']}L)",
            f"**Win Rate:** {review['win_rate']:.0%}",
            f"**Total P&L:** ${review['total_pnl']:+,.2f} (avg ${review['avg_pnl']:+,.2f}/trade)",
        ]

        if review.get("rolling_sharpe") is not None:
            lines.append(f"**Rolling Sharpe:** {review['rolling_sharpe']:.2f}")
        if review.get("best_day") is not None:
            lines.append(f"**Best Day:** {review['best_day']:+.2f}% | **Worst Day:** {review['worst_day']:+.2f}%")
            lines.append(f"**Days:** {review.get('positive_days', 0)} green / {review.get('negative_days', 0)} red")

        if review["by_regime"]:
            lines.extend(["", "### By Regime"])
            for regime, stats in review["by_regime"].items():
                wr = stats["winners"] / stats["count"] * 100 if stats["count"] > 0 else 0
                lines.append(f"- **{regime}:** {stats['count']} trades, ${stats['pnl']:+,.2f}, {wr:.0f}% WR")

        if review["by_close_reason"]:
            lines.extend(["", "### Exit Reasons"])
            for reason, count in sorted(review["by_close_reason"].items(), key=lambda x: -x[1]):
                lines.append(f"- **{reason}:** {count}")

        if review["issues"]:
            lines.extend(["", "### Issues Detected"])
            for issue in review["issues"]:
                lines.append(f"- **[{issue['severity']}] {issue['type']}:** {issue['detail']}")

        if review["proposals"]:
            lines.extend(["", "### Improvement Proposals"])
            for i, prop in enumerate(review["proposals"], 1):
                lines.append(f"{i}. {prop}")

        return "\n".join(lines)
