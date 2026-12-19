import React, { useEffect, useState } from 'react';
import axios from 'axios';
import { X, Sunrise, AlertTriangle, TrendingUp, TrendingDown, Target, Zap, Activity } from 'lucide-react';
import { formatLocalDateTime } from '../utils/time';

const API = (process.env.REACT_APP_BACKEND_URL || '') + '/api';

export default function MorningBriefModal({ onClose }) {
  const [brief, setBrief] = useState(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    async function fetchBrief() {
      try {
        const res = await axios.get(`${API}/morning-brief`);
        setBrief(res.data);
      } catch (e) {
        console.error(e);
      } finally {
        setLoading(false);
      }
    }
    fetchBrief();
  }, []);

  return (
    <div style={{
      position: 'fixed', top: 0, left: 0, width: '100vw', height: '100vh',
      background: 'rgba(0,0,0,0.85)', backdropFilter: 'blur(8px)', zIndex: 1000,
      display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24
    }}>
      <div style={{
        background: 'var(--surface)', border: '1px solid var(--border)',
        width: '100%', maxWidth: 800, maxHeight: '90vh', overflowY: 'auto',
        position: 'relative', display: 'flex', flexDirection: 'column'
      }}>
        <button
          onClick={onClose}
          style={{
            position: 'absolute', top: 16, right: 16, background: 'transparent',
            border: 'none', color: 'var(--text-muted)', cursor: 'pointer'
          }}
        >
          <X size={20} />
        </button>

        <div style={{ padding: '24px 32px', borderBottom: '1px solid var(--border)' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 8 }}>
            <Sunrise size={24} color="var(--primary)" />
            <h2 style={{ fontFamily: 'JetBrains Mono', fontSize: 24, fontWeight: 700, margin: 0, letterSpacing: '0.05em' }}>
              MORNING INTELLIGENCE BRIEF
            </h2>
          </div>
          <div style={{ fontSize: 12, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono' }}>
            {loading ? 'Fetching latest analysis...' : (brief?.created_at ? formatLocalDateTime(brief.created_at) : 'No brief available')}
          </div>
        </div>

        <div style={{ padding: '24px 32px', flex: 1 }}>
          {loading ? (
            <div style={{ color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', padding: 40, textAlign: 'center' }}>
              LOADING PRE-MARKET DATA...
            </div>
          ) : !brief?.available ? (
            <div style={{ color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', padding: 40, textAlign: 'center' }}>
              {brief?.message || 'Morning brief is not yet available for today.'}
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 24 }}>
              
              {/* Top Highlights Grid */}
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 16 }}>
                <div style={{ background: 'rgba(0,229,255,0.05)', border: '1px solid var(--border)', padding: 16 }}>
                  <div style={{ fontSize: 10, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', marginBottom: 8, letterSpacing: '0.1em' }}>EXPECTED REGIME</div>
                  <div style={{ fontFamily: 'JetBrains Mono', fontSize: 18, color: 'var(--primary)', fontWeight: 600 }}>{brief.expected_regime?.toUpperCase() || 'UNKNOWN'}</div>
                </div>
                <div style={{ background: 'rgba(0,255,135,0.05)', border: '1px solid var(--border)', padding: 16 }}>
                  <div style={{ fontSize: 10, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', marginBottom: 8, letterSpacing: '0.1em' }}>TRADING STANCE</div>
                  <div style={{ fontFamily: 'JetBrains Mono', fontSize: 18, color: 'var(--success)', fontWeight: 600 }}>
                    {(() => {
                      const raw = brief.trading_stance;
                      const stanceStr = raw && typeof raw === 'object'
                        ? (raw.stance || raw.bias || 'neutral')
                        : String(raw || 'normal');
                      return String(stanceStr).replace(/_/g, ' ').toUpperCase();
                    })()}
                  </div>
                </div>
                <div style={{ background: 'rgba(255,204,0,0.05)', border: '1px solid var(--border)', padding: 16 }}>
                  <div style={{ fontSize: 10, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono', marginBottom: 8, letterSpacing: '0.1em' }}>SESSION SENTIMENT</div>
                  <div style={{ fontFamily: 'JetBrains Mono', fontSize: 18, color: 'var(--warning)', fontWeight: 600 }}>{brief.session_sentiment?.toUpperCase() || 'MIXED'}</div>
                </div>
              </div>

              {/* Summary */}
              <div>
                <h3 style={{ fontSize: 14, fontFamily: 'JetBrains Mono', color: 'var(--text-primary)', marginBottom: 12, borderBottom: '1px solid var(--border)', paddingBottom: 8, display: 'flex', alignItems: 'center', gap: 8 }}>
                  <Activity size={16} /> EXECUTIVE SUMMARY
                </h3>
                <div style={{ fontSize: 13, lineHeight: 1.6, color: 'var(--text-secondary)' }}>
                  {brief.brief_summary}
                </div>
              </div>

              {/* Lists */}
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 24 }}>
                <div>
                  <h3 style={{ fontSize: 14, fontFamily: 'JetBrains Mono', color: 'var(--success)', marginBottom: 12, borderBottom: '1px solid rgba(0,255,135,0.2)', paddingBottom: 8, display: 'flex', alignItems: 'center', gap: 8 }}>
                    <TrendingUp size={16} /> HOT SECTORS
                  </h3>
                  <ul style={{ margin: 0, paddingLeft: 20, color: 'var(--text-secondary)', fontSize: 13, lineHeight: 1.8 }}>
                    {brief.hot_sectors?.map((s, i) => <li key={i}>{s}</li>)}
                  </ul>
                </div>
                <div>
                  <h3 style={{ fontSize: 14, fontFamily: 'JetBrains Mono', color: 'var(--danger)', marginBottom: 12, borderBottom: '1px solid rgba(255,59,48,0.2)', paddingBottom: 8, display: 'flex', alignItems: 'center', gap: 8 }}>
                    <TrendingDown size={16} /> AVOID SECTORS
                  </h3>
                  <ul style={{ margin: 0, paddingLeft: 20, color: 'var(--text-secondary)', fontSize: 13, lineHeight: 1.8 }}>
                    {brief.avoid_sectors?.map((s, i) => <li key={i}>{s}</li>)}
                  </ul>
                </div>
                
                <div>
                  <h3 style={{ fontSize: 14, fontFamily: 'JetBrains Mono', color: 'var(--primary)', marginBottom: 12, borderBottom: '1px solid rgba(0,229,255,0.2)', paddingBottom: 8, display: 'flex', alignItems: 'center', gap: 8 }}>
                    <Target size={16} /> TOP PICKS
                  </h3>
                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                    {brief.top_picks?.map((t, i) => (
                      <span key={i} style={{ background: 'rgba(0,229,255,0.1)', border: '1px solid rgba(0,229,255,0.3)', padding: '2px 8px', fontSize: 12, fontFamily: 'JetBrains Mono', color: 'var(--primary)', borderRadius: 2 }}>
                        {t}
                      </span>
                    ))}
                  </div>
                </div>
                <div>
                  <h3 style={{ fontSize: 14, fontFamily: 'JetBrains Mono', color: 'var(--warning)', marginBottom: 12, borderBottom: '1px solid rgba(255,204,0,0.2)', paddingBottom: 8, display: 'flex', alignItems: 'center', gap: 8 }}>
                    <AlertTriangle size={16} /> MACRO RISKS
                  </h3>
                  <ul style={{ margin: 0, paddingLeft: 20, color: 'var(--text-secondary)', fontSize: 13, lineHeight: 1.8 }}>
                    {brief.macro_risks?.map((s, i) => <li key={i}>{s}</li>)}
                  </ul>
                </div>
              </div>

              {/* Raw Intel Footer */}
              {brief.raw_intel_summary && Object.keys(brief.raw_intel_summary).length > 0 && (
                <div style={{ marginTop: 16, paddingTop: 16, borderTop: '1px solid var(--border)', display: 'flex', gap: 24, fontSize: 11, color: 'var(--text-muted)', fontFamily: 'JetBrains Mono' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}><Zap size={14} /> PROCESSED INTEL</div>
                  <div>Futures Data: {brief.raw_intel_summary.futures_count || 0} items</div>
                  <div>Headlines: {brief.raw_intel_summary.headlines_count || 0} items</div>
                  <div>Movers: {brief.raw_intel_summary.movers_count || 0} items</div>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
