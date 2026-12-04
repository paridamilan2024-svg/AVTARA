import React, { useEffect, useMemo, useState } from 'react';
import { apiFetch, getApiBase, getOrgId, getToken } from '../api';
import { ConnectorLogo } from './Logos';

export default function ApprovalsView({ onCountChange }) {
  const [approvals, setApprovals] = useState([]);
  const [filter, setFilter] = useState('pending');
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState('');

  const load = async () => {
    setLoading(true);
    try {
      const res = await apiFetch('/api/org/enterprise/approvals');
      const list = res.approvals || [];
      setApprovals(list);
      const pending = list.filter((a) => a.status === 'pending').length;
      if (onCountChange) onCountChange(pending);
    } catch (err) {
      setNotice(`Could not load approvals: ${err.message}`);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load();
  }, []);

  const visibleApprovals = useMemo(() => {
    if (filter === 'pending') return approvals.filter((a) => a.status === 'pending');
    return approvals.filter((a) => a.status !== 'pending');
  }, [approvals, filter]);

  const pendingCount = approvals.filter((a) => a.status === 'pending').length;

  const decide = async (id, approved) => {
    try {
      const res = await apiFetch(`/api/org/enterprise/approvals/${id}/decide`, {
        method: 'POST',
        body: JSON.stringify({ approved }),
      });
      const ap = res.approval || {};
      if (!approved) {
        setNotice('Action rejected.');
      } else if (ap.status === 'executed') {
        setNotice('Action approved and executed.');
      } else if (ap.status === 'failed') {
        const errDetail = ap.result?.error || ap.result?.status_code || 'Execution failed';
        setNotice(`Action approved, but execution failed: ${errDetail}`);
      } else {
        setNotice(`Action updated: ${ap.status || 'done'}.`);
      }
      await load();
    } catch (err) {
      setNotice(`Decision failed: ${err.message}`);
    }
  };

  return (
    <div className="page-scroll">
      <div className="page-inner">
        <div className="page-head">
          <div>
            <h1 className="page-title">Approvals</h1>
            <p className="page-sub">
              Sensitive write actions proposed by Alex wait here for human review before running.
            </p>
          </div>
          <div className="page-actions">
            <button
              type="button"
              className={filter === 'pending' ? 'btn-primary' : 'btn-secondary'}
              onClick={() => setFilter('pending')}
            >
              Pending ({pendingCount})
            </button>
            <button
              type="button"
              className={filter === 'history' ? 'btn-primary' : 'btn-secondary'}
              onClick={() => setFilter('history')}
            >
              History ({approvals.length - pendingCount})
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={async () => {
                try {
                  const headers = { 'X-Org-Id': getOrgId() };
                  const tok = getToken();
                  if (tok) headers.Authorization = `Bearer ${tok}`;
                  const res = await fetch(`${getApiBase()}/api/org/audit/export?format=csv`, { headers });
                  if (!res.ok) throw new Error(`Export failed (${res.status})`);
                  const blob = await res.blob();
                  const url = window.URL.createObjectURL(blob);
                  const a = document.createElement('a');
                  a.href = url;
                  a.download = 'avtara_audit_log.csv';
                  document.body.appendChild(a);
                  a.click();
                  a.remove();
                  window.URL.revokeObjectURL(url);
                } catch (err) {
                  setNotice(`Audit export failed: ${err.message}`);
                }
              }}
            >
              Export Audit CSV
            </button>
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
          <div className="empty-card">Loading approvals...</div>
        ) : visibleApprovals.length === 0 ? (
          <div className="empty-card">
            {filter === 'pending'
              ? 'No pending approval requests right now.'
              : 'No past approval decisions recorded yet.'}
          </div>
        ) : (
          <div className="registry-list">
            {visibleApprovals.map((a) => (
              <div key={a.id} className="registry-card">
                <div className="registry-left">
                  <ConnectorLogo kind={a.system_key || 'api'} size={36} />
                  <div className="registry-body">
                    <div className="skill-head">
                      <code className="skill-name">{a.operation || a.action_name || 'write_action'}</code>
                      <span
                        className={`status-pill status-${
                          a.status === 'executed' ? 'ok' : a.status === 'failed' ? 'err' : 'idle'
                        }`}
                      >
                        {a.status}
                      </span>
                    </div>
                    <p className="skill-desc">
                      {a.summary || JSON.stringify(a.payload || {})}
                    </p>
                    {a.status === 'failed' && a.result?.error && (
                      <p className="skill-err">{a.result.error}</p>
                    )}
                  </div>
                </div>
                {a.status === 'pending' && (
                  <div className="conn-card-actions">
                    <button type="button" className="btn-ghost" onClick={() => decide(a.id, false)}>
                      Reject
                    </button>
                    <button type="button" className="btn-primary" onClick={() => decide(a.id, true)}>
                      Approve
                    </button>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
