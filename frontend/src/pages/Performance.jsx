import React, { useState, useEffect, useCallback } from 'react';
import axios from 'axios';
import {
  AreaChart, Area, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer, ReferenceLine
} from 'recharts';

const API = (process.env.REACT_APP_BACKEND_URL || '') + '/api';

/* ── Mini stat card ─────────────────────────────────────────────── */
function Stat({ label, value, sub, color = 'var(--text-primary)', size = 22, testId }) {
  return (
    <div data-testid={testId} style={{
      background: 'rgba(255,255,255,0.03)',
      border: '1px solid var(--border)',
      padding: '14px 16px',
    }}>
      <div style={{ fontSize: 8, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', letterSpacing: '0.15em', marginBottom: 6 }}>{label}</div>
      <div style={{ fontSize: size, fontFamily: 'JetBrains Mono', fontWeight: 300, color, lineHeight: 1 }}>{value ?? '—'}</div>
      {sub && <div style={{ fontSize: 10, color: 'var(--text-muted)', marginTop: 5 }}>{sub}</div>}
    </div>
  );
}

/* ── Period block: 4 key metrics in a row ───────────────────────── */
function PeriodBlock({ label, data, isMain = false }) {
  if (!data) return null;
  const wr    = data.win_rate ?? 0;
  const dd     = data.max_drawdown;    // may be null if insufficient data
  const sh     = data.sharpe;          // may be null
  const roi    = data.roi ?? 0;
  const trades = data.total_trades ?? 0;
  const pnl    = data.total_pnl ?? 0;

  const roiColor = roi >= 0 ? 'var(--success)' : 'var(--danger)';
  const wrColor  = wr >= 0.5 ? 'var(--success)' : 'var(--danger)';
  const ddColor  = dd == null ? 'var(--text-muted)' : Math.abs(dd) <= 12 ? 'var(--success)' : Math.abs(dd) <= 15 ? '#FFCC00' : 'var(--danger)';
  const shColor  = sh == null ? 'var(--text-muted)' : sh >= 1 ? 'var(--success)' : sh >= 0 ? '#FFCC00' : 'var(--danger)';
  const pnlColor = pnl >= 0 ? 'var(--success)' : 'var(--danger)';

  const cardBg    = isMain ? 'var(--surface)' : 'rgba(255,255,255,0.02)';
  const fontSize  = isMain ? 28 : 18;
  const padding   = isMain ? '20px 24px' : '14px 16px';
  const headSize  = isMain ? 10 : 8;
  const headGap   = isMain ? 12 : 8;

  return (
    <div style={{ background: cardBg, border: '1px solid var(--border)', overflow: 'hidden' }}>
      {/* Header */}
      <div style={{
        padding: isMain ? '12px 24px' : '8px 16px',
        borderBottom: '1px solid var(--border)',
        display: 'flex', alignItems: 'center', justifyContent: 'space-between',
        background: isMain ? 'rgba(0,229,255,0.04)' : 'transparent',
      }}>
        <span style={{
          fontFamily: 'JetBrains Mono', fontSize: isMain ? 11 : 9,
          letterSpacing: '0.15em', color: isMain ? 'var(--primary)' : 'var(--text-muted)',
          fontWeight: isMain ? 600 : 400,
        }}>{label}</span>
        <span style={{ fontFamily: 'JetBrains Mono', fontSize: 9, color: pnlColor }}>
          {pnl >= 0 ? '+' : ''}${pnl.toFixed(2)} · {trades} trade{trades !== 1 ? 's' : ''}
        </span>
      </div>

      {/* 4 metrics */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 0 }}>
        {[
          { label: 'WIN RATE',
            value: trades > 0 ? `${(wr * 100).toFixed(1)}%` : 'N/A',
            color: trades > 0 ? wrColor : 'var(--text-muted)',
            sub:   trades > 0 ? (wr >= 0.5 ? '✓ ok' : '✗ below target') : 'no closed trades' },
          { label: 'MAX DRAWDOWN',
            value: dd != null ? `${Math.abs(dd).toFixed(1)}%` : 'N/A',
            color: ddColor,
            sub:   dd != null ? (Math.abs(dd) <= 12 ? '✓ ok' : '✗ high') : 'need more data' },
          { label: 'SHARPE RATIO',
            value: sh != null ? sh.toFixed(2) : 'N/A',
            color: shColor,
            sub:   sh != null ? (sh >= 1 ? '✓ good' : sh >= 0 ? '~ ok' : '✗ low') : 'need more data' },
          { label: 'ROI',
            value: `${roi >= 0 ? '+' : ''}${roi.toFixed(2)}%`,
            color: roiColor,
            sub:   `${pnl >= 0 ? '+' : ''}$${Math.abs(pnl).toFixed(2)}` },
        ].map(({ label: l, value: v, color: c, sub: s }, idx) => (
          <div key={l} style={{
            padding,
            borderLeft: idx > 0 ? '1px solid var(--border)' : 'none',
          }}>
            <div style={{ fontSize: headSize, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', letterSpacing: '0.12em', marginBottom: headGap }}>{l}</div>
            <div style={{ fontSize, fontFamily: 'JetBrains Mono', fontWeight: 300, color: c, lineHeight: 1 }}>{v}</div>
            <div style={{ fontSize: 9, color: c, opacity: 0.7, marginTop: 5 }}>{s}</div>
          </div>
        ))}
      </div>
    </div>
  );
}

/* ── Chart tooltip ───────────────────────────────────────────────── */
const ChartTip = ({ contentStyle = {}, formatter }) => (
  <Tooltip
    contentStyle={{ background: '#0D0D10', border: '1px solid var(--border)', fontFamily: 'JetBrains Mono', fontSize: 10, ...contentStyle }}
    formatter={formatter}
  />
);

export default function Performance() {
  const [perf, setPerf] = useState(null);
  const [audit, setAudit] = useState(null);
  const [loading, setLoading] = useState(true);

  const fetchPerf = useCallback(async () => {
    setLoading(true);
    try {
      const [perfRes, auditRes] = await Promise.allSettled([
        axios.get(`${API}/performance`),
        axios.get(`${API}/research/audit`),
      ]);
      if (perfRes.status === 'fulfilled') setPerf(perfRes.value.data);
      if (auditRes.status === 'fulfilled' && auditRes.value.data?.available !== false) {
        setAudit(auditRes.value.data);
      }
    } catch (e) {}
    setLoading(false);
  }, []);

  useEffect(() => {
    fetchPerf();
    const interval = setInterval(fetchPerf, 30000);
    return () => clearInterval(interval);
  }, [fetchPerf]);

  const equityCurve = perf?.equity_curve?.map((v, i) => ({ i, value: v })) || [];
  const drawdownCurve = equityCurve.map((pt, i) => {
    const peak = Math.max(...equityCurve.slice(0, i + 1).map(p => p.value));
    const dd = peak > 0 ? ((pt.value - peak) / peak) * 100 : 0;
    return { i: pt.i, drawdown: Math.min(0, dd) };
  });
  const rawPods = perf?.by_strategy_pod;
  const podRows = Array.isArray(rawPods)
    ? rawPods
    : rawPods && typeof rawPods === 'object'
      ? Object.entries(rawPods).map(([pod, stats]) => ({ pod, ...(stats || {}) }))
      : [];

  return (
    <div style={{ padding: 24, maxWidth: 1200 }}>

      {/* Header */}
      <div style={{ display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', marginBottom: 24 }}>
        <div>
          <h1 style={{ fontFamily: 'JetBrains Mono', fontSize: 20, fontWeight: 700, letterSpacing: '0.08em', margin: 0 }}>PERFORMANCE</h1>
          <div style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 4 }}>
            Full bot lifecycle analytics — paper trading account
          </div>
        </div>
        <button onClick={fetchPerf} style={{ background: 'transparent', border: '1px solid var(--border)', color: 'var(--text-muted)', padding: '5px 12px', cursor: 'pointer', fontFamily: 'JetBrains Mono', fontSize: 10 }}>
          REFRESH
        </button>
      </div>

      {loading ? (
        <div style={{ color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', fontSize: 12 }}>LOADING...</div>
      ) : !perf || perf.total_trades === 0 ? (
        <div style={{ textAlign: 'center', padding: 60, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', fontSize: 12 }}>
          NO TRADE HISTORY YET — START TRADING TO SEE PERFORMANCE METRICS
        </div>
      ) : (
        <>
          {/* ── OVERALL (prominent) ─────────────────────────────────────── */}
          <div style={{ marginBottom: 4 }}>
            <div style={{ fontSize: 8, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', letterSpacing: '0.2em', marginBottom: 6 }}>
              FULL BOT LIFETIME PERFORMANCE — CLOSED TRADES ONLY (except where noted)
            </div>
            <PeriodBlock label="OVERALL — Since Bot Inception" data={perf.overall} isMain />
          </div>

          {/* Extra overall stats row */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(6, 1fr)', gap: 10, marginTop: 10, marginBottom: 24 }}>
            <Stat testId="profit-factor-stat" label="PROFIT FACTOR"
              value={perf.profit_factor == null ? '∞' : perf.profit_factor?.toFixed(2)}
              color={perf.profit_factor >= 1.8 ? 'var(--success)' : perf.profit_factor >= 1.2 ? '#FFCC00' : 'var(--danger)'}
              sub="Target ≥1.8"
            />
            <Stat testId="avg-win-stat"   label="AVG WIN"   value={`$${perf.avg_win?.toFixed(2)}`}  color="var(--success)" />
            <Stat testId="avg-loss-stat"  label="AVG LOSS"  value={`$${Math.abs(perf.avg_loss)?.toFixed(2)}`} color="var(--danger)" />
            <Stat testId="total-pnl-stat" label="REALIZED P&L"
              value={`${perf.total_pnl >= 0 ? '+' : ''}$${perf.total_pnl?.toFixed(2)}`}
              color={perf.total_pnl >= 0 ? 'var(--success)' : 'var(--danger)'}
            />
            <Stat testId="unrealized-pnl-stat" label="UNREALIZED P&L"
              value={`${perf.unrealized_pnl >= 0 ? '+' : ''}$${perf.unrealized_pnl?.toFixed(2)}`}
              color={perf.unrealized_pnl >= 0 ? 'var(--success)' : 'var(--danger)'}
              sub="Open positions"
            />
            <Stat testId="total-gain-stat" label="TOTAL GAIN"
              value={`${perf.total_gain >= 0 ? '+' : ''}$${perf.total_gain?.toFixed(2)}`}
              color={perf.total_gain >= 0 ? 'var(--primary)' : 'var(--danger)'}
              sub={`vs $${perf.initial_deposit?.toFixed(0)}`}
            />
          </div>

          {/* ── PERIOD BREAKDOWN ────────────────────────────────────────── */}
          <div style={{ fontSize: 8, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', letterSpacing: '0.2em', marginBottom: 8 }}>
            PERIOD BREAKDOWN — CLOSED TRADES ONLY · unrealized gains on open positions are NOT included
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr', gap: 8, marginBottom: 24 }}>
            <PeriodBlock label="DAILY   (last 24 h)"  data={perf.daily}   />
            <PeriodBlock label="WEEKLY  (last 7 d)"   data={perf.weekly}  />
            <PeriodBlock label="MONTHLY (last 30 d)"  data={perf.monthly} />
          </div>

          {/* ── STRATEGY POD ATTRIBUTION ────────────────────────────────── */}
          <div style={{ fontSize: 8, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', letterSpacing: '0.2em', marginBottom: 8 }}>
            STRATEGY POD ATTRIBUTION
          </div>
          <div data-testid="strategy-pod-attribution" style={{ background: 'var(--surface)', border: '1px solid var(--border)', marginBottom: 24 }}>
            {podRows.length === 0 ? (
              <div style={{ padding: '24px 20px', textAlign: 'center', color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', fontSize: 11 }}>
                No closed pod-attributed trades recorded yet.
              </div>
            ) : (
              <div style={{ overflowX: 'auto' }}>
                <table style={{ width: '100%', borderCollapse: 'collapse' }}>
                  <thead>
                    <tr style={{ borderBottom: '1px solid var(--border)' }}>
                      {['POD', 'TRADES', 'WIN RATE', 'AVG R', 'PROFIT FACTOR', 'TOTAL P&L'].map((h, idx) => (
                        <th key={h} style={{
                          padding: '9px 16px',
                          textAlign: idx === 0 ? 'left' : 'right',
                          fontSize: 9,
                          color: 'var(--text-muted)',
                          fontFamily: 'JetBrains Mono',
                          letterSpacing: '0.12em',
                          fontWeight: 500,
                          whiteSpace: 'nowrap',
                        }}>
                          {h}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {podRows.map((row) => {
                      const podName = String(row.pod || row.setup_type || row.name || '—').toUpperCase();
                      const trades = row.trades ?? row.total_trades ?? 0;
                      const wrRaw = row.win_rate;
                      const wrPct = wrRaw != null ? (Number(wrRaw) <= 1 ? Number(wrRaw) * 100 : Number(wrRaw)) : null;
                      const avgR = row.avg_r != null ? Number(row.avg_r) : null;
                      const pf = row.profit_factor;
                      const pnl = row.total_pnl != null ? Number(row.total_pnl) : null;

                      return (
                        <tr key={podName} style={{ borderBottom: '1px solid rgba(255,255,255,0.04)' }}>
                          <td style={{ padding: '10px 16px', fontFamily: 'JetBrains Mono', fontSize: 11, fontWeight: 700, color: 'var(--primary)', letterSpacing: '0.08em' }}>
                            {podName}
                          </td>
                          <td style={{ padding: '10px 16px', textAlign: 'right', fontFamily: 'JetBrains Mono', fontSize: 12, color: 'var(--text-primary)' }}>
                            {trades}
                          </td>
                          <td style={{ padding: '10px 16px', textAlign: 'right', fontFamily: 'JetBrains Mono', fontSize: 12, color: wrPct == null ? 'var(--text-muted)' : wrPct >= 50 ? 'var(--success)' : 'var(--danger)' }}>
                            {wrPct != null ? `${wrPct.toFixed(1)}%` : '—'}
                          </td>
                          <td style={{ padding: '10px 16px', textAlign: 'right', fontFamily: 'JetBrains Mono', fontSize: 12, color: avgR == null ? 'var(--text-muted)' : avgR >= 0 ? 'var(--success)' : 'var(--danger)' }}>
                            {avgR != null ? `${avgR >= 0 ? '+' : ''}${avgR.toFixed(2)}R` : '—'}
                          </td>
                          <td style={{ padding: '10px 16px', textAlign: 'right', fontFamily: 'JetBrains Mono', fontSize: 12, color: pf == null ? (trades > 0 && (pnl ?? 0) > 0 ? 'var(--success)' : 'var(--text-muted)') : pf >= 1.8 ? 'var(--success)' : pf >= 1.2 ? '#FFCC00' : 'var(--danger)' }}>
                            {pf == null ? (trades > 0 && (pnl ?? 0) > 0 ? '∞' : '—') : Number(pf).toFixed(2)}
                          </td>
                          <td style={{ padding: '10px 16px', textAlign: 'right', fontFamily: 'JetBrains Mono', fontSize: 12, color: pnl == null ? 'var(--text-muted)' : pnl >= 0 ? 'var(--success)' : 'var(--danger)' }}>
                            {pnl != null ? `${pnl >= 0 ? '+' : '-'}$${Math.abs(pnl).toFixed(2)}` : '—'}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {/* ── EQUITY CURVE + DRAWDOWN ─────────────────────────────────── */}
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12, marginBottom: 24 }}>
            <div style={{ background: 'var(--surface)', border: '1px solid var(--border)', padding: '16px 20px 10px' }}>
              <div style={{ fontSize: 9, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', letterSpacing: '0.15em', marginBottom: 12 }}>
                EQUITY CURVE (ALL-TIME)
              </div>
              <ResponsiveContainer width="100%" height={180}>
                <AreaChart data={equityCurve}>
                  <defs>
                    <linearGradient id="eqGrad" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="5%"  stopColor="#00E5FF" stopOpacity={0.2} />
                      <stop offset="95%" stopColor="#00E5FF" stopOpacity={0}   />
                    </linearGradient>
                  </defs>
                  <CartesianGrid strokeDasharray="3 3" stroke="rgba(255,255,255,0.04)" />
                  <XAxis dataKey="i" hide />
                  <YAxis hide domain={['auto', 'auto']} />
                  <ChartTip formatter={(v) => [`$${v?.toLocaleString()}`, 'Portfolio']} />
                  <Area type="monotone" dataKey="value" stroke="#00E5FF" fill="url(#eqGrad)" strokeWidth={1.5} dot={false} />
                </AreaChart>
              </ResponsiveContainer>
            </div>

            <div style={{ background: 'var(--surface)', border: '1px solid var(--border)', padding: '16px 20px 10px' }}>
              <div style={{ fontSize: 9, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', letterSpacing: '0.15em', marginBottom: 12 }}>
                DRAWDOWN (ALL-TIME)
              </div>
              <ResponsiveContainer width="100%" height={180}>
                <AreaChart data={drawdownCurve}>
                  <defs>
                    <linearGradient id="ddGrad" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="5%"  stopColor="#FF3B30" stopOpacity={0.3} />
                      <stop offset="95%" stopColor="#FF3B30" stopOpacity={0}   />
                    </linearGradient>
                  </defs>
                  <CartesianGrid strokeDasharray="3 3" stroke="rgba(255,255,255,0.04)" />
                  <XAxis dataKey="i" hide />
                  <YAxis hide domain={['auto', 0]} />
                  <ReferenceLine y={-12} stroke="rgba(255,204,0,0.35)"  strokeDasharray="4 4" label={{ value: '-12%', fill: '#FFCC00', fontSize: 9, fontFamily: 'JetBrains Mono' }} />
                  <ReferenceLine y={-15} stroke="rgba(255,59,48,0.45)"  strokeDasharray="4 4" label={{ value: '-15%', fill: '#FF3B30', fontSize: 9, fontFamily: 'JetBrains Mono' }} />
                  <ChartTip formatter={(v) => [`${v?.toFixed(2)}%`, 'Drawdown']} />
                  <Area type="monotone" dataKey="drawdown" stroke="#FF3B30" fill="url(#ddGrad)" strokeWidth={1.5} dot={false} />
                </AreaChart>
              </ResponsiveContainer>
            </div>
          </div>

          {/* ── PERFORMANCE TARGETS ──────────────────────────────────────── */}
          <div style={{ background: 'var(--surface)', border: '1px solid var(--border)', padding: 20 }}>
            <div style={{ fontSize: 9, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', letterSpacing: '0.15em', marginBottom: 16 }}>PERFORMANCE TARGETS — OVERALL</div>
            {[
              { label: 'WIN RATE',      current: `${(perf.overall.win_rate * 100).toFixed(1)}%`,              target: '≥50%',  ok: perf.overall.win_rate >= 0.5 },
              { label: 'PROFIT FACTOR', current: perf.profit_factor == null ? '∞' : perf.profit_factor?.toFixed(2), target: '≥1.8',  ok: perf.profit_factor >= 1.8 },
              { label: 'MAX DRAWDOWN',  current: `${Math.abs(perf.overall.max_drawdown).toFixed(1)}%`,        target: '<12%',  ok: Math.abs(perf.overall.max_drawdown) <= 12 },
              { label: 'SHARPE RATIO',  current: perf.overall.sharpe.toFixed(2),                              target: '≥1.0',  ok: perf.overall.sharpe >= 1.0 },
            ].map(({ label: l, current, target, ok }) => (
              <div key={l} style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '9px 0', borderBottom: '1px solid var(--border)' }}>
                <div style={{ fontSize: 11, color: 'var(--text-secondary)', fontFamily: 'JetBrains Mono' }}>{l}</div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                  <span style={{ fontFamily: 'JetBrains Mono', fontSize: 13, color: ok ? 'var(--success)' : 'var(--danger)' }}>{current}</span>
                  <span style={{ fontSize: 10, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono' }}>target {target}</span>
                  <span style={{ fontSize: 11, color: ok ? 'var(--success)' : 'var(--danger)' }}>{ok ? '✓' : '✗'}</span>
                </div>
              </div>
            ))}
          </div>
        </>
      )}

      {/* ── QUANT AUDIT v2.3 — 2Y OOS & 2,000-PATH MC CONE ────────────── */}
      {!loading && audit && Array.isArray(audit.pareto_frontier) && audit.pareto_frontier.length > 0 && (() => {
        const frontier = audit.pareto_frontier;
        const selected = frontier.find(p => p.name === audit.selected_profile || p.selected) || frontier[0];
        const spyOos = audit.benchmarks?.SPY_OOS_2026;
        const qqqOos = audit.benchmarks?.QQQ_OOS_2026;
        const profileNames = {
          P1_Shield_075: 'Capital Shield',
          P2b_Apex_OpenDrive: 'Apex OpenDrive',
          P3_Apex_Growth: 'Apex Growth',
        };
        const paretoRows = frontier.filter(p => profileNames[p.name]);
        const displayRows = paretoRows.length > 0 ? paretoRows : frontier;
        const horizons = selected?.mc?.horizons_2y || {};
        const mcRows = [
          { key: '1M', fallback: selected?.mc_2y?.['1m'] },
          { key: '3M', fallback: selected?.mc_2y?.['3m'] },
          { key: '1Y', fallback: selected?.mc_2y?.['1y'] },
        ].map(({ key, fallback }) => {
          const h = horizons[key];
          const p5 = h?.p5_pct ?? fallback?.[0];
          const p50 = h?.p50_pct ?? fallback?.[1];
          const p95 = h?.p95_pct ?? fallback?.[2];
          return { key, p5, p50, p95 };
        });
        const dd95 = selected?.mc?.dd95_2y_pct ?? selected?.mc_2y?.dd95_1y;
        const psrVal = selected?.psr_2y ?? selected?.psr;
        const dsrVal = selected?.dsr_bldp_2y ?? selected?.dsr_bldp;
        const fmtSigned = (val, suffix = '%') => {
          if (val == null || Number.isNaN(Number(val))) return '—';
          const num = Number(val);
          return `${num >= 0 ? '+' : ''}${num.toFixed(1)}${suffix}`;
        };

        return (
          <div data-testid="quant-audit-v23" style={{ marginTop: 24 }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 8, flexWrap: 'wrap', gap: 8 }}>
              <div style={{ fontSize: 8, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', letterSpacing: '0.2em' }}>
                QUANT AUDIT v2.3 — 2Y OOS &amp; 2,000-PATH MC CONE ({audit.dataset?.total_days || 488}D · {audit.dataset?.oos_days || 242}D OOS)
              </div>
              {spyOos && qqqOos && (
                <div style={{ fontSize: 9, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', fontVariantNumeric: 'tabular-nums' }}>
                  BENCHMARKS OOS · SPY {fmtSigned(spyOos.cagr)} ({spyOos.sharpe >= 0 ? '+' : ''}{Number(spyOos.sharpe).toFixed(2)} SR) · QQQ {fmtSigned(qqqOos.cagr)} ({qqqOos.sharpe >= 0 ? '+' : ''}{Number(qqqOos.sharpe).toFixed(2)} SR)
                </div>
              )}
            </div>

            {/* Selected Profile Headline Strip */}
            <div style={{ background: 'var(--surface)', border: '1px solid var(--border)', marginBottom: 10 }}>
              <div style={{
                padding: '10px 18px',
                borderBottom: '1px solid var(--border)',
                background: 'rgba(0,229,255,0.04)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                flexWrap: 'wrap',
                gap: 8,
              }}>
                <span style={{ fontFamily: 'JetBrains Mono', fontSize: 10, fontWeight: 700, letterSpacing: '0.14em', color: 'var(--primary)' }}>
                  ACTIVE PROFILE · {(profileNames[selected.name] || selected.name).toUpperCase()}
                </span>
                <span style={{ fontFamily: 'JetBrains Mono', fontSize: 9, color: 'var(--text-muted)', fontVariantNumeric: 'tabular-nums' }}>
                  5m Stop-Limit ORB · 09:35–10:00 ET · Fixed 2.0R · 12–16 bps slip
                </span>
              </div>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(6, 1fr)', fontVariantNumeric: 'tabular-nums' }}>
                {[
                  { label: 'OOS CAGR', value: fmtSigned(selected.oos?.cagr), color: 'var(--success)', sub: spyOos ? `vs SPY ${fmtSigned(spyOos.cagr)}` : null },
                  { label: 'OOS SHARPE', value: selected.oos?.sharpe != null ? `${selected.oos.sharpe >= 0 ? '+' : ''}${Number(selected.oos.sharpe).toFixed(2)}` : '—', color: 'var(--success)', sub: qqqOos ? `vs QQQ +${Number(qqqOos.sharpe).toFixed(2)}` : null },
                  { label: 'CALMAR', value: selected.oos?.calmar != null ? `${selected.oos.calmar >= 0 ? '+' : ''}${Number(selected.oos.calmar).toFixed(2)}` : '—', color: 'var(--primary)', sub: 'OOS CAGR / MaxDD' },
                  { label: 'OOS MAXDD', value: selected.oos?.max_dd != null ? `${Number(selected.oos.max_dd).toFixed(2)}%` : '—', color: '#FFCC00', sub: spyOos ? `SPY ${Number(spyOos.max_dd).toFixed(2)}%` : null },
                  { label: 'PSR (2Y)', value: psrVal != null ? Number(psrVal).toFixed(3) : '—', color: 'var(--success)', sub: 'Prob. Sharpe > 0' },
                  { label: `DSR(${audit.dataset?.n_trials_study || 12})`, value: dsrVal != null ? Number(dsrVal).toFixed(3) : '—', color: 'var(--success)', sub: 'BLdP deflated' },
                ].map((m, idx) => (
                  <div key={m.label} style={{ padding: '14px 16px', borderLeft: idx > 0 ? '1px solid var(--border)' : 'none' }}>
                    <div style={{ fontSize: 8, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', letterSpacing: '0.14em', marginBottom: 6 }}>{m.label}</div>
                    <div style={{ fontSize: 20, fontFamily: 'JetBrains Mono', fontWeight: 300, color: m.color, lineHeight: 1 }}>{m.value}</div>
                    {m.sub && <div style={{ fontSize: 9, color: 'var(--text-muted)', marginTop: 5, fontFamily: 'JetBrains Mono' }}>{m.sub}</div>}
                  </div>
                ))}
              </div>
            </div>

            {/* Pareto Frontier Table + 2,000-Path MC Cone Strip */}
            <div style={{ display: 'grid', gridTemplateColumns: '1.35fr 1fr', gap: 10 }}>
              {/* 3-Profile Pareto Frontier */}
              <div style={{ background: 'var(--surface)', border: '1px solid var(--border)', overflowX: 'auto' }}>
                <div style={{ padding: '8px 16px', borderBottom: '1px solid var(--border)', fontSize: 9, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', letterSpacing: '0.14em' }}>
                  PARETO FRONTIER (2Y OOS STUDY)
                </div>
                <table style={{ width: '100%', borderCollapse: 'collapse', fontVariantNumeric: 'tabular-nums' }}>
                  <thead>
                    <tr style={{ borderBottom: '1px solid var(--border)' }}>
                      {['PROFILE', 'OOS CAGR', '2Y SHARPE', 'MAXDD', 'DD95', 'DSR(12)'].map((h, idx) => (
                        <th key={h} style={{
                          padding: '7px 12px',
                          textAlign: idx === 0 ? 'left' : 'right',
                          fontSize: 8,
                          color: 'var(--text-muted)',
                          fontFamily: 'JetBrains Mono',
                          letterSpacing: '0.12em',
                          fontWeight: 500,
                          whiteSpace: 'nowrap',
                        }}>{h}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {displayRows.map((row) => {
                      const isSel = row.name === audit.selected_profile || row.selected;
                      const rowDd95 = row.mc?.dd95_2y_pct ?? row.mc_2y?.dd95_1y;
                      const rowDsr = row.dsr_bldp_2y ?? row.dsr_bldp;
                      return (
                        <tr key={row.name} style={{
                          borderBottom: '1px solid rgba(255,255,255,0.04)',
                          background: isSel ? 'rgba(0,229,255,0.05)' : 'transparent',
                        }}>
                          <td style={{ padding: '9px 12px', fontFamily: 'JetBrains Mono', fontSize: 11, fontWeight: isSel ? 700 : 500, color: isSel ? 'var(--primary)' : 'var(--text-primary)', whiteSpace: 'nowrap' }}>
                            {profileNames[row.name] || row.name}
                            {isSel && <span style={{ marginLeft: 6, fontSize: 8, padding: '1px 4px', border: '1px solid rgba(0,229,255,0.35)', color: 'var(--primary)' }}>ACTIVE</span>}
                          </td>
                          <td style={{ padding: '9px 12px', textAlign: 'right', fontFamily: 'JetBrains Mono', fontSize: 11, color: 'var(--success)' }}>
                            {fmtSigned(row.oos?.cagr)}
                          </td>
                          <td style={{ padding: '9px 12px', textAlign: 'right', fontFamily: 'JetBrains Mono', fontSize: 11, color: 'var(--text-primary)' }}>
                            {row.full?.sharpe != null ? `${row.full.sharpe >= 0 ? '+' : ''}${Number(row.full.sharpe).toFixed(2)}` : '—'}
                          </td>
                          <td style={{ padding: '9px 12px', textAlign: 'right', fontFamily: 'JetBrains Mono', fontSize: 11, color: '#FFCC00' }}>
                            {row.oos?.max_dd != null ? `${Number(row.oos.max_dd).toFixed(2)}%` : '—'}
                          </td>
                          <td style={{ padding: '9px 12px', textAlign: 'right', fontFamily: 'JetBrains Mono', fontSize: 11, color: 'var(--danger)' }}>
                            {rowDd95 != null ? `${Number(rowDd95).toFixed(2)}%` : '—'}
                          </td>
                          <td style={{ padding: '9px 12px', textAlign: 'right', fontFamily: 'JetBrains Mono', fontSize: 11, color: 'var(--success)' }}>
                            {rowDsr != null ? Number(rowDsr).toFixed(3) : '—'}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>

              {/* 2,000-Path 5-Day-Block MC Cone */}
              <div style={{ background: 'var(--surface)', border: '1px solid var(--border)', display: 'flex', flexDirection: 'column', justifyContent: 'space-between' }}>
                <div style={{
                  padding: '8px 16px',
                  borderBottom: '1px solid var(--border)',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  fontSize: 9,
                  color: 'var(--text-muted)',
                  fontFamily: 'JetBrains Mono',
                  letterSpacing: '0.14em',
                }}>
                  <span>MC CONE · {selected?.mc?.n_paths || 2000} PATHS ({selected?.mc?.block_size || 5}D BLOCK)</span>
                  <span style={{ color: 'var(--danger)', fontVariantNumeric: 'tabular-nums' }}>
                    DD95 {dd95 != null ? `${Number(dd95).toFixed(2)}%` : '—'}
                  </span>
                </div>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', flex: 1, fontVariantNumeric: 'tabular-nums' }}>
                  {mcRows.map((h, idx) => (
                    <div key={h.key} style={{ padding: '14px 14px', borderLeft: idx > 0 ? '1px solid var(--border)' : 'none', display: 'flex', flexDirection: 'column', justifyContent: 'space-between' }}>
                      <div style={{ fontSize: 9, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', letterSpacing: '0.12em', marginBottom: 8 }}>
                        {h.key} HORIZON
                      </div>
                      <div style={{ fontSize: 18, fontFamily: 'JetBrains Mono', fontWeight: 400, color: 'var(--success)', marginBottom: 8 }}>
                        {fmtSigned(h.p50)}
                        <span style={{ fontSize: 8, color: 'var(--text-muted)', marginLeft: 4 }}>P50</span>
                      </div>
                      <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 10, fontFamily: 'JetBrains Mono' }}>
                        <span style={{ color: 'var(--danger)' }}>P5 {fmtSigned(h.p5)}</span>
                        <span style={{ color: 'var(--primary)' }}>P95 {fmtSigned(h.p95)}</span>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          </div>
        );
      })()}
    </div>
  );
}
