import React, { useEffect, useMemo, useState } from 'react';
import { apiFetch } from '../api';

const STATUS_META = {
  pending_approval: { label: 'Pending Approval', badgeClass: 'wf-badge--amber' },
  approved: { label: 'Approved', badgeClass: 'wf-badge--indigo' },
  queued: { label: 'Queued', badgeClass: 'wf-badge--indigo' },
  in_progress: { label: 'Running', badgeClass: 'wf-badge--blue' },
  paused_on_error: { label: 'Paused on Error', badgeClass: 'wf-badge--red' },
  completed: { label: 'Completed', badgeClass: 'wf-badge--green' },
  cancelled: { label: 'Cancelled', badgeClass: 'wf-badge--gray' },
};

const STEP_BADGE_CLASS = {
  verified: 'wf-badge--green',
  failed: 'wf-badge--red',
  pending: 'wf-badge--amber',
};

export default function WorkflowsView({ userRole = 'member' }) {
  const [plans, setPlans] = useState([]);
  const [tools, setTools] = useState([]);
  const [filter, setFilter] = useState('all');
  const [showTools, setShowTools] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busyPlanId, setBusyPlanId] = useState(null);
  const [notice, setNotice] = useState('');

  const isAdmin = ['owner', 'admin'].includes(String(userRole || '').toLowerCase());

  const load = async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const res = await apiFetch('/api/org/workflows');
      setPlans(res.plans || []);
      setTools(res.tools || []);
    } catch (err) {
      setNotice(`Could not load workflows: ${err.message}`);
    } finally {
      if (!silent) setLoading(false);
    }
  };

  useEffect(() => {
    load();
  }, []);

  const hasActiveRun = useMemo(
    () => plans.some((p) => p.status === 'queued' || p.status === 'in_progress'),
    [plans]
  );

  useEffect(() => {
    if (!hasActiveRun) return undefined;
    const id = setInterval(() => load(true), 3000);
    return () => clearInterval(id);
  }, [hasActiveRun]);

  const counts = useMemo(() => {
    const running = plans.filter((p) => ['queued', 'in_progress'].includes(p.status)).length;
    const attention = plans.filter((p) => ['pending_approval', 'paused_on_error'].includes(p.status)).length;
    const completed = plans.filter((p) => p.status === 'completed').length;
    return { total: plans.length, running, attention, completed };
  }, [plans]);

  const visiblePlans = useMemo(() => {
    if (filter === 'active') {
      return plans.filter((p) =>
        ['pending_approval', 'approved', 'queued', 'in_progress', 'paused_on_error'].includes(p.status)
      );
    }
    if (filter === 'done') {
      return plans.filter((p) => ['completed', 'cancelled'].includes(p.status));
    }
    return plans;
  }, [plans, filter]);

  const runAction = async (planId, action) => {
    setBusyPlanId(planId);
    setNotice('');
    try {
      if (action === 'approve') {
        await apiFetch(`/api/org/workflows/${planId}/approve`, { method: 'POST' });
        setNotice(`Workflow plan #${planId} approved.`);
      } else if (action === 'execute') {
        await apiFetch(`/api/org/workflows/${planId}/execute?background=true`, { method: 'POST' });
        setNotice(`Workflow plan #${planId} queued for background execution.`);
      } else if (action === 'cancel') {
        await apiFetch(`/api/org/workflows/${planId}/cancel`, { method: 'POST' });
        setNotice(`Workflow plan #${planId} cancelled.`);
      }
      await load(true);
    } catch (err) {
      setNotice(`Action failed: ${err.message}`);
    } finally {
      setBusyPlanId(null);
    }
  };

  return (
    <div className="wf-page-scroll">
      <div className="wf-page-inner">
        <div className="wf-header">
          <div>
            <h1 className="wf-title">Workflows</h1>
            <p className="wf-sub">
              Approve, run in the background, resume, or cancel multi-step Salesforce &amp; MCP workflow plans.
            </p>
          </div>
          <button
            type="button"
            className="wf-btn"
            aria-expanded={showTools}
            onClick={() => setShowTools((v) => !v)}
          >
            {showTools ? 'Hide Tool Catalog' : `Tool Catalog (${tools.length})`}
          </button>
        </div>

        <div className="wf-stats-grid" aria-label="Workflow summary metrics">
          <div className="wf-stat-card">
            <span className="wf-stat-label">Total Plans</span>
            <span className="wf-stat-value">{counts.total}</span>
          </div>
          <div className="wf-stat-card">
            <span className="wf-stat-label">Running / Queued</span>
            <span className="wf-stat-value wf-stat-value--blue">{counts.running}</span>
          </div>
          <div className="wf-stat-card">
            <span className="wf-stat-label">Needs Attention</span>
            <span className="wf-stat-value wf-stat-value--amber">{counts.attention}</span>
          </div>
          <div className="wf-stat-card">
            <span className="wf-stat-label">Completed</span>
            <span className="wf-stat-value wf-stat-value--green">{counts.completed}</span>
          </div>
        </div>

        <div className="wf-toolbar">
          <div className="wf-filter-group" role="group" aria-label="Filter workflow plans">
            <button
              type="button"
              className={`wf-btn ${filter === 'all' ? 'wf-btn--primary' : ''}`}
              onClick={() => setFilter('all')}
            >
              All ({plans.length})
            </button>
            <button
              type="button"
              className={`wf-btn ${filter === 'active' ? 'wf-btn--primary' : ''}`}
              onClick={() => setFilter('active')}
            >
              Active
            </button>
            <button
              type="button"
              className={`wf-btn ${filter === 'done' ? 'wf-btn--primary' : ''}`}
              onClick={() => setFilter('done')}
            >
              Completed / Cancelled
            </button>
          </div>
        </div>

        {notice && (
          <div className="wf-notice" role="status">
            {notice}
          </div>
        )}

        {showTools && (
          <section className="wf-surface wf-catalog-card" aria-label="Discoverable Tool Catalog">
            <h2 className="wf-catalog-title">Discoverable Tool Catalog</h2>
            <div className="wf-tool-grid">
              {tools.map((t) => {
                const mut = t.side_effects === 'mutating';
                return (
                  <div key={t.tool_name} className="wf-tool-item">
                    <code className="wf-tool-name">{t.tool_name}</code>
                    <span className={`wf-badge ${mut ? 'wf-badge--amber' : 'wf-badge--green'}`}>
                      {mut ? 'Mutating (Approval)' : 'Read-only'} · {t.verification_method}
                    </span>
                  </div>
                );
              })}
            </div>
          </section>
        )}

        {loading ? (
          <div className="wf-empty" role="status">
            Loading workflow plans…
          </div>
        ) : visiblePlans.length === 0 ? (
          <div className="wf-empty">No workflow plans found for this filter.</div>
        ) : (
          <div className="wf-plan-list">
            {visiblePlans.map((plan) => {
              const steps = plan.steps || [];
              const meta = STATUS_META[plan.status] || {
                label: plan.status,
                badgeClass: 'wf-badge--gray',
              };
              const verifiedCount = steps.filter((s) => s.status === 'verified').length;
              const pct = steps.length ? Math.round((verifiedCount / steps.length) * 100) : 0;
              const hasAmbiguousError = steps.some((s) =>
                String(s.error || '').includes('Ambiguous or interrupted write')
              );
              const canCancel = ['pending_approval', 'approved', 'queued', 'in_progress', 'paused_on_error'].includes(
                plan.status
              );
              const progressClass =
                plan.status === 'completed'
                  ? 'wf-progress-fill--completed'
                  : plan.status === 'paused_on_error'
                    ? 'wf-progress-fill--error'
                    : '';

              return (
                <article key={plan.id} className={`wf-plan-card wf-plan-card--${plan.status}`}>
                  <div className="wf-plan-head">
                    <div>
                      <div className="wf-plan-title-row">
                        <span className="wf-plan-title">
                          #{plan.id} · {plan.goal}
                        </span>
                        <span className={`wf-badge ${meta.badgeClass}`}>{meta.label}</span>
                      </div>
                      <div className="wf-plan-meta">
                        Created by <strong>{plan.created_by || 'user'}</strong>
                        {plan.approved_by ? ` · Approved by ${plan.approved_by}` : ''}
                        {` · ${verifiedCount}/${steps.length} steps verified`}
                      </div>
                    </div>

                    {isAdmin && (
                      <div className="wf-plan-actions">
                        {plan.status === 'pending_approval' && (
                          <button
                            type="button"
                            className="wf-btn wf-btn--primary"
                            disabled={busyPlanId === plan.id}
                            onClick={() => runAction(plan.id, 'approve')}
                          >
                            Approve
                          </button>
                        )}
                        {(plan.status === 'approved' || (plan.status === 'paused_on_error' && !hasAmbiguousError)) && (
                          <button
                            type="button"
                            className="wf-btn wf-btn--primary"
                            disabled={busyPlanId === plan.id}
                            onClick={() => runAction(plan.id, 'execute')}
                          >
                            {plan.status === 'paused_on_error' ? 'Resume' : 'Run in Background'}
                          </button>
                        )}
                        {canCancel && (
                          <button
                            type="button"
                            className="wf-btn wf-btn--danger"
                            disabled={busyPlanId === plan.id}
                            onClick={() => runAction(plan.id, 'cancel')}
                          >
                            Cancel
                          </button>
                        )}
                      </div>
                    )}
                  </div>

                  <div className="wf-progress-wrap" aria-label={`Verification progress ${pct}%`}>
                    <div className={`wf-progress-fill ${progressClass}`} style={{ width: `${pct}%` }} />
                  </div>

                  {hasAmbiguousError && (
                    <div className="wf-alert-danger" role="alert">
                      Manual verification in Salesforce is required before retrying an ambiguous or interrupted write.
                    </div>
                  )}

                  <div className="wf-steps-list">
                    {steps.map((s, idx) => (
                      <div key={s.step_id} className="wf-step-row">
                        <div className="wf-step-main">
                          <div className="wf-step-left">
                            <span className="wf-step-num">{idx + 1}</span>
                            <span className="wf-step-id">{s.step_id}</span>
                            <code className="wf-step-tool">{s.tool_name}</code>
                          </div>
                          <div className="wf-step-right">
                            {s.duration_ms ? <span className="wf-step-duration">{s.duration_ms}ms</span> : null}
                            <span className={`wf-badge ${STEP_BADGE_CLASS[s.status] || 'wf-badge--amber'}`}>
                              {s.status}
                            </span>
                          </div>
                        </div>
                        {s.error && <div className="wf-step-error">{s.error}</div>}
                      </div>
                    ))}
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
