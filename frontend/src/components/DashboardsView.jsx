import React, { useEffect, useState } from 'react';
import { apiFetch, getApiBase, getOrgId, getToken } from '../api';

const PALETTE = [
  { main: '#6366f1', light: '#eef2ff', grad: 'linear-gradient(90deg, #6366f1, #818cf8)' },
  { main: '#0ea5e9', light: '#f0f9ff', grad: 'linear-gradient(90deg, #0ea5e9, #38bdf8)' },
  { main: '#10b981', light: '#ecfdf5', grad: 'linear-gradient(90deg, #10b981, #34d399)' },
  { main: '#f59e0b', light: '#fffbeb', grad: 'linear-gradient(90deg, #f59e0b, #fbbf24)' },
  { main: '#f43f5e', light: '#fff1f2', grad: 'linear-gradient(90deg, #f43f5e, #fb7185)' },
  { main: '#8b5cf6', light: '#f5f3ff', grad: 'linear-gradient(90deg, #8b5cf6, #a78bfa)' },
  { main: '#14b8a6', light: '#f0fdfa', grad: 'linear-gradient(90deg, #14b8a6, #2dd4bf)' },
  { main: '#ec4899', light: '#fdf2f8', grad: 'linear-gradient(90deg, #ec4899, #f472b6)' },
];

function formatValue(val, isCurrency) {
  const num = Number(val) || 0;
  if (isCurrency) {
    return `$${num.toLocaleString('en-US', { maximumFractionDigits: 2 })}`;
  }
  return num.toLocaleString('en-US', { maximumFractionDigits: 2 });
}

function InteractiveChartCard({ chart, idx, dashboardId, onDrilldownPrompt }) {
  const initMode = ['pie', 'donut', 'doughnut'].includes(
    String(chart.chart_type || chart.type || '').toLowerCase()
  )
    ? 'donut'
    : 'bar';
  const [viewMode, setViewMode] = useState(initMode);
  const [selectedIdx, setSelectedIdx] = useState(null);
  const [recordsState, setRecordsState] = useState({
    loading: false,
    columns: [],
    rows: [],
    source: '',
    error: '',
  });
  const [recordFilter, setRecordFilter] = useState('');
  const [downloading, setDownloading] = useState(false);

  const rawLabels = chart.labels || chart.data?.map((d) => d.label || d.name || d.x) || [];
  const rawValues =
    chart.values ||
    chart.datasets?.[0]?.data ||
    chart.data?.map((d) => Number(d.value ?? d.y ?? 0)) ||
    [];

  const items = rawLabels.slice(0, 12).map((lbl, i) => ({
    index: i,
    label: String(lbl),
    value: Number(rawValues[i] ?? 0),
    color: PALETTE[i % PALETTE.length],
    extra: Array.isArray(chart.data) ? chart.data[i] : null,
  }));

  const title = chart.title || `Chart ${idx + 1}`;
  const isCurrency = /amount|revenue|sales|value|price|budget|cost|arr|mrr|\$/i.test(title);
  const total = items.reduce((acc, it) => acc + it.value, 0);
  const maxVal = Math.max(1, ...items.map((it) => it.value));

  const sortedByVal = [...items].sort((a, b) => b.value - a.value);
  const selected = selectedIdx !== null ? items[selectedIdx] : null;
  const selectedRank = selected
    ? sortedByVal.findIndex((it) => it.index === selected.index) + 1
    : null;
  const selectedShare = selected && total > 0 ? ((selected.value / total) * 100).toFixed(1) : '0.0';

  const openRecordPopup = async (itemIndex) => {
    const it = items[itemIndex];
    if (!it) return;
    setSelectedIdx(itemIndex);
    setRecordFilter('');
    setRecordsState({ loading: true, columns: [], rows: [], source: '', error: '' });
    try {
      const res = await apiFetch('/api/charts/records', {
        method: 'POST',
        body: JSON.stringify({
          title,
          label: it.label,
          dashboard_id: dashboardId || null,
          chart_id: chart.id || null,
        }),
      });
      const rows = Array.isArray(res.rows) && res.rows.length > 0
        ? res.rows
        : [{ Stage: it.label, Value: it.value, 'Share (%)': total > 0 ? Number(((it.value / total) * 100).toFixed(1)) : 0 }];
      const rawCols = Array.isArray(res.columns) && res.columns.length > 0
        ? res.columns
        : Object.keys(rows[0]);
      const columns = rawCols
        .map((c) => (typeof c === 'string' ? c : c?.name || c?.field || c?.key || ''))
        .filter(Boolean);
      setRecordsState({
        loading: false,
        columns,
        rows,
        source: res.source || 'chart',
        error: res.error || '',
      });
    } catch (err) {
      const fallbackRows = [
        { Stage: it.label, Value: it.value, 'Share (%)': total > 0 ? Number(((it.value / total) * 100).toFixed(1)) : 0 },
      ];
      setRecordsState({
        loading: false,
        columns: Object.keys(fallbackRows[0]),
        rows: fallbackRows,
        source: 'chart',
        error: err.message || '',
      });
    }
  };

  const filteredRows = recordsState.rows.filter((r) => {
    const q = recordFilter.trim().toLowerCase();
    if (!q) return true;
    return Object.values(r).some((v) => String(v ?? '').toLowerCase().includes(q));
  });

  const downloadExcel = async () => {
    if (!selected) return;
    setDownloading(true);
    try {
      const base = getApiBase();
      const headers = {
        'Content-Type': 'application/json',
        'X-Org-Id': getOrgId(),
      };
      const tok = getToken();
      if (tok) headers.Authorization = `Bearer ${tok}`;

      const res = await fetch(`${base}/api/charts/export-excel`, {
        method: 'POST',
        headers,
        body: JSON.stringify({
          title,
          label: selected.label,
          columns: recordsState.columns,
          rows: filteredRows,
        }),
      });
      if (!res.ok) throw new Error(`Export failed (${res.status})`);
      const blob = await res.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      const safeFile = `${title}_${selected.label}`.replace(/[^a-zA-Z0-9_-]+/g, '_').slice(0, 60);
      a.download = `${safeFile || 'avtara_records'}.xlsx`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    } catch {
      // Fallback CSV download if backend export is unavailable
      const cols = recordsState.columns;
      const csv = [
        cols.join(','),
        ...filteredRows.map((r) =>
          cols.map((c) => `"${String(r[c] ?? '').replace(/"/g, '""')}"`).join(',')
        ),
      ].join('\n');
      const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${selected.label.replace(/[^a-zA-Z0-9_-]+/g, '_')}.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    } finally {
      setDownloading(false);
    }
  };

  // Donut SVG geometry
  const radius = 56;
  const circumference = 2 * Math.PI * radius;
  let runningOffset = 0;

  return (
    <div className="chart-card chart-card-colorful">
      <div className="chart-card-head">
        <div>
          <div className="chart-title">{title}</div>
          <div className="chart-subtitle">
            Total: <strong>{formatValue(total, isCurrency)}</strong> · Click any item to view records &amp; download Excel
          </div>
        </div>
        <div className="chart-mode-tabs">
          <button
            type="button"
            className={`chart-tab ${viewMode === 'bar' ? 'chart-tab-active' : ''}`}
            onClick={() => setViewMode('bar')}
          >
            Bars
          </button>
          <button
            type="button"
            className={`chart-tab ${viewMode === 'donut' ? 'chart-tab-active' : ''}`}
            onClick={() => setViewMode('donut')}
          >
            Donut
          </button>
        </div>
      </div>

      {items.length === 0 ? (
        <div className="kpi-sub">No data points</div>
      ) : viewMode === 'bar' ? (
        <div className="bar-list">
          {items.map((it) => {
            const pct = Math.max(3, Math.round((it.value / maxVal) * 100));
            const share = total > 0 ? ((it.value / total) * 100).toFixed(1) : '0.0';
            const isSel = selectedIdx === it.index;
            return (
              <button
                key={it.index}
                type="button"
                className={`bar-row-btn ${isSel ? 'bar-row-selected' : ''}`}
                style={isSel ? { background: it.color.light, borderColor: it.color.main } : undefined}
                onClick={() => openRecordPopup(it.index)}
              >
                <div className="bar-meta">
                  <span className="bar-label-wrap">
                    <span className="color-dot" style={{ background: it.color.main }} />
                    <span className="bar-label">{it.label}</span>
                  </span>
                  <span className="bar-val-wrap">
                    <span className="bar-val">{formatValue(it.value, isCurrency)}</span>
                    <span className="bar-pct">{share}%</span>
                  </span>
                </div>
                <div className="bar-track">
                  <div
                    className="bar-fill"
                    style={{ width: `${pct}%`, background: it.color.grad }}
                  />
                </div>
              </button>
            );
          })}
        </div>
      ) : (
        <div className="donut-layout">
          <div className="donut-svg-wrap">
            <svg viewBox="0 0 148 148" className="donut-svg">
              <circle cx="74" cy="74" r={radius} fill="none" stroke="#f3f4f6" strokeWidth="18" />
              {items.map((it) => {
                const frac = total > 0 ? it.value / total : 0;
                const dash = frac * circumference;
                const dashOffset = -runningOffset;
                runningOffset += dash;
                const isSel = selectedIdx === it.index;
                return (
                  <circle
                    key={it.index}
                    cx="74"
                    cy="74"
                    r={radius}
                    fill="none"
                    stroke={it.color.main}
                    strokeWidth={isSel ? '22' : '18'}
                    strokeDasharray={`${dash} ${circumference}`}
                    strokeDashoffset={dashOffset}
                    transform="rotate(-90 74 74)"
                    style={{ cursor: 'pointer', transition: 'stroke-width 0.15s ease' }}
                    onClick={() => openRecordPopup(it.index)}
                  />
                );
              })}
            </svg>
            <div className="donut-center">
              <div className="donut-center-label">{selected ? selected.label : 'Total'}</div>
              <div className="donut-center-val">
                {formatValue(selected ? selected.value : total, isCurrency)}
              </div>
            </div>
          </div>
          <div className="donut-legend">
            {items.map((it) => {
              const isSel = selectedIdx === it.index;
              const share = total > 0 ? ((it.value / total) * 100).toFixed(1) : '0.0';
              return (
                <button
                  key={it.index}
                  type="button"
                  className={`legend-item ${isSel ? 'legend-item-active' : ''}`}
                  style={isSel ? { background: it.color.light, borderColor: it.color.main } : undefined}
                  onClick={() => openRecordPopup(it.index)}
                >
                  <span className="color-dot" style={{ background: it.color.main }} />
                  <span className="legend-label">{it.label}</span>
                  <span className="legend-val">{share}%</span>
                </button>
              );
            })}
          </div>
        </div>
      )}

      {/* Mid-Screen Records Popup Modal with Excel Download */}
      {selected && (
        <div className="modal-backdrop" onClick={() => setSelectedIdx(null)}>
          <div
            className="modal-card records-modal"
            onClick={(e) => e.stopPropagation()}
          >
            <div
              className="records-modal-banner"
              style={{ borderBottom: `2px solid ${selected.color.main}`, background: selected.color.light }}
            >
              <div>
                <div className="bar-label-wrap">
                  <span className="color-dot" style={{ background: selected.color.main }} />
                  <h3 className="records-modal-title">{selected.label}</h3>
                </div>
                <div className="records-modal-sub">
                  {title} · {formatValue(selected.value, isCurrency)} ({selectedShare}% of total · Rank #{selectedRank})
                </div>
              </div>
              <div className="records-modal-head-actions">
                <button
                  type="button"
                  className="btn-excel"
                  disabled={recordsState.loading || downloading}
                  onClick={downloadExcel}
                >
                  {downloading ? 'Exporting...' : 'Download Excel (.xlsx)'}
                </button>
                <button
                  type="button"
                  className="btn-ghost"
                  onClick={() => setSelectedIdx(null)}
                >
                  Close
                </button>
              </div>
            </div>

            <div className="records-modal-body">
              <div className="records-toolbar">
                <input
                  type="text"
                  className="search-input"
                  placeholder="Filter records..."
                  value={recordFilter}
                  onChange={(e) => setRecordFilter(e.target.value)}
                />
                <span className="records-count">
                  {recordsState.loading
                    ? 'Loading...'
                    : `${filteredRows.length} record${filteredRows.length === 1 ? '' : 's'}`}
                </span>
              </div>

              {recordsState.error && (
                <div className="notice-banner" style={{ marginBottom: 10 }}>
                  <span>{recordsState.error}</span>
                </div>
              )}

              {recordsState.loading ? (
                <div className="empty-card">Loading live records for {selected.label}...</div>
              ) : filteredRows.length === 0 ? (
                <div className="empty-card">No matching records found.</div>
              ) : (
                <div className="records-table-scroll">
                  <table className="msg-table records-table">
                    <thead>
                      <tr>
                        {recordsState.columns.map((col) => (
                          <th key={col}>{col}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {filteredRows.map((row, rIdx) => (
                        <tr key={rIdx}>
                          {recordsState.columns.map((col) => {
                            const val = row[col];
                            let formatted = '—';
                            if (val !== null && val !== undefined && String(val).trim() !== '') {
                              formatted =
                                typeof val === 'number' && /amount|revenue|total|value|price/i.test(col)
                                  ? formatValue(val, true)
                                  : String(val).replace(/\s+/g, ' ').trim();
                            }
                            return (
                              <td key={col}>
                                <div className="records-cell" title={formatted !== '—' ? String(val) : undefined}>
                                  {formatted}
                                </div>
                              </td>
                            );
                          })}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>

            <div className="records-modal-foot">
              {onDrilldownPrompt && (
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => {
                    const lbl = selected.label;
                    setSelectedIdx(null);
                    onDrilldownPrompt(`Analyze the "${lbl}" records from "${title}" and suggest next steps.`);
                  }}
                >
                  Ask Alex to analyze
                </button>
              )}
              <button
                type="button"
                className="btn-primary"
                style={{ background: selected.color.main }}
                disabled={recordsState.loading || downloading}
                onClick={downloadExcel}
              >
                {downloading ? 'Downloading...' : 'Download Excel (.xlsx)'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

export function ChartRenderer({ kpis = [], charts = [], dashboardId = null, onDrilldownPrompt }) {
  if (!kpis.length && !charts.length) return null;
  return (
    <div className="viz-wrap">
      {kpis.length > 0 && (
        <div className="kpi-grid">
          {kpis.map((k, idx) => {
            const c = PALETTE[idx % PALETTE.length];
            return (
              <div
                key={idx}
                className="kpi-card kpi-card-colorful"
                style={{ borderTop: `3px solid ${c.main}`, background: c.light }}
              >
                <div className="kpi-label">{k.label || k.title || `KPI ${idx + 1}`}</div>
                <div className="kpi-value" style={{ color: c.main }}>
                  {(k.formatted || k.value) ?? '—'}
                </div>
                {k.subtitle && <div className="kpi-sub">{k.subtitle}</div>}
              </div>
            );
          })}
        </div>
      )}
      {charts.length > 0 && (
        <div className="chart-grid">
          {charts.map((ch, idx) => (
            <InteractiveChartCard
              key={ch.id || idx}
              chart={ch}
              idx={idx}
              dashboardId={dashboardId}
              onDrilldownPrompt={onDrilldownPrompt}
            />
          ))}
        </div>
      )}
    </div>
  );
}

export default function DashboardsView() {
  const [dashboards, setDashboards] = useState([]);
  const [active, setActive] = useState(null);
  const [execData, setExecData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');

  const loadList = async (selectId = null) => {
    setLoading(true);
    setNotice('');
    try {
      const res = await apiFetch('/api/dashboards');
      const list = res.dashboards || [];
      setDashboards(list);
      if (list.length) {
        const target = (selectId && list.find((d) => d.id === selectId)) || list[0];
        openDashboard(target);
      } else {
        setActive(null);
        setExecData(null);
      }
    } catch (err) {
      setNotice(`Could not load dashboards: ${err.message}`);
    } finally {
      setLoading(false);
    }
  };

  const openDashboard = async (dash) => {
    setActive(dash);
    setExecData(null);
    setNotice('');
    try {
      const res = await apiFetch(`/api/dashboards/${dash.id}/execute`);
      setExecData(res);
    } catch (err) {
      setNotice(`Could not load charts for "${dash.name || dash.title}": ${err.message}`);
    }
  };

  const generateSalesforceDashboard = async () => {
    setBusy(true);
    setNotice('');
    try {
      const imp = await apiFetch('/api/datasets/salesforce', {
        method: 'POST',
        body: JSON.stringify({ object_name: 'Opportunity' }),
      });
      const dsId = imp?.dataset?.id;
      if (!dsId) throw new Error('Could not import Salesforce Opportunities dataset.');
      const gen = await apiFetch('/api/dashboards/generate', {
        method: 'POST',
        body: JSON.stringify({
          dataset_id: dsId,
          name: 'Salesforce Opportunities Pipeline',
          prompt: 'Create an executive pipeline dashboard showing open opportunities by stage, amount, and key KPIs.',
        }),
      });
      setNotice('Salesforce Opportunities dashboard created.');
      await loadList(gen?.dashboard?.id || null);
    } catch (err) {
      setNotice(`Could not generate Salesforce dashboard: ${err.message}`);
    } finally {
      setBusy(false);
    }
  };

  const refreshActive = async () => {
    if (!active) return;
    setBusy(true);
    setNotice('');
    try {
      const res = await apiFetch(`/api/dashboards/${active.id}/refresh`, { method: 'POST' });
      setExecData(res);
      setNotice('Dashboard data refreshed.');
    } catch (err) {
      setNotice(`Refresh failed: ${err.message}`);
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    loadList();
  }, []);

  return (
    <div className="page-scroll">
      <div className="page-inner">
        <div className="page-head">
          <div>
            <h1 className="page-title">Dashboards</h1>
            <p className="page-sub">
              Inspect saved KPIs and interactive charts generated from Salesforce and uploaded datasets.
            </p>
          </div>
          <div className="page-actions">
            <button
              type="button"
              className="btn-primary"
              disabled={busy}
              onClick={generateSalesforceDashboard}
            >
              {busy ? 'Generating...' : '+ Salesforce Dashboard'}
            </button>
            {active && (
              <button type="button" className="btn-secondary" disabled={busy} onClick={refreshActive}>
                Refresh Data
              </button>
            )}
          </div>
        </div>

        {notice && (
          <div className="notice-banner">
            <span>{notice}</span>
            <button type="button" className="notice-close" onClick={() => setNotice('')}>
              Dismiss
            </button>
          </div>
        )}

        {loading ? (
          <div className="empty-card">Loading dashboards...</div>
        ) : dashboards.length === 0 ? (
          <div className="empty-card">
            No dashboards yet. Click <strong>+ Salesforce Dashboard</strong> above or ask Alex in Chat to create one.
          </div>
        ) : (
          <>
            <div className="dash-pills">
              {dashboards.map((d) => (
                <button
                  key={d.id}
                  type="button"
                  className={active?.id === d.id ? 'btn-primary' : 'btn-secondary'}
                  onClick={() => openDashboard(d)}
                >
                  {d.name || d.title || `Dashboard`}
                </button>
              ))}
            </div>
            {active && (
              <div className="settings-card">
                <h2 className="section-label">{active.name || active.title}</h2>
                {active.description && <p className="conn-summary">{active.description}</p>}
                {execData ? (
                  <ChartRenderer
                    kpis={execData.kpis || execData.spec?.kpis || []}
                    charts={execData.charts || execData.spec?.charts || []}
                    dashboardId={active.id}
                  />
                ) : (
                  <div className="kpi-sub">Loading charts...</div>
                )}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
