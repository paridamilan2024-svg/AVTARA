import React, { useEffect, useState } from 'react';
import { apiFetch } from '../api';

const SOURCE_FILTERS = [
  { key: 'all', label: 'All' },
  { key: 'meeting', label: 'Meetings' },
  { key: 'email', label: 'Email' },
  { key: 'chat', label: 'Chat' },
  { key: 'salesforce', label: 'Salesforce' },
  { key: 'itsm', label: 'IT Ops' },
  { key: 'stalled', label: 'Stalled' },
];

const SOURCE_LABELS = {
  meeting: { text: 'From Meeting', bg: '#eff6ff', color: '#1d4ed8' },
  email: { text: 'From Email', bg: '#fdf4ff', color: '#a21caf' },
  chat: { text: 'From Chat', bg: '#f0fdf4', color: '#15803d' },
  salesforce: { text: 'From Salesforce', bg: '#ecfeff', color: '#0e7490' },
  itsm: { text: 'From IT Ops', bg: '#fff7ed', color: '#c2410c' },
  manual: { text: 'Manual Task', bg: '#f1f5f9', color: '#334155' },
};

const parseJsonSafe = (raw, fallback) => {
  if (raw && typeof raw === 'object') return raw;
  if (!raw || typeof raw !== 'string') return fallback;
  try {
    return JSON.parse(raw);
  } catch {
    return fallback;
  }
};

const parseJsonList = (raw) => {
  const parsed = parseJsonSafe(raw, []);
  return Array.isArray(parsed) ? parsed : [];
};

const extractTaskStory = (task) => {
  const parsedPlan = parseJsonSafe(task.plan_json, null);
  const parsedResult = parseJsonSafe(task.result, null);
  const timeline = parseJsonList(task.timeline_json);
  const receipts = parseJsonList(task.receipts_json);
  const sfIds = parseJsonList(task.sf_ids_json);

  // 1. Task Received (what came in from email, meeting, or chat)
  const received =
    (task.original_request || '').trim() ||
    (parsedResult && typeof parsedResult === 'object' && parsedResult.understood) ||
    (task.title || '').trim() ||
    'Task received in AVTARA.';

  // 2. Plan (always structured as numbered steps: how Alex plans to do it)
  const planSteps = [];
  if (parsedPlan && typeof parsedPlan === 'object') {
    if (Array.isArray(parsedPlan.steps) && parsedPlan.steps.length > 0) {
      parsedPlan.steps.forEach((s) => {
        const txt = typeof s === 'string' ? s : s.action || s.description || s.tool || JSON.stringify(s);
        if (txt && txt.trim()) planSteps.push(txt.trim());
      });
    } else {
      if (parsedPlan.understood) planSteps.push(`Understand requirement: ${parsedPlan.understood}`);
      if (Array.isArray(parsedPlan.needed) && parsedPlan.needed.length > 0) {
        planSteps.push(`Gather required inputs: ${parsedPlan.needed.join(', ')}`);
      }
      if (parsedPlan.approach) {
        String(parsedPlan.approach)
          .split(/(?:\n+|;\s+|\.\s+(?=[A-Z]))/)
          .map((x) => x.trim().replace(/^\d+[\).\s-]+/, ''))
          .filter(Boolean)
          .forEach((x) => planSteps.push(x));
      }
    }
  }
  if (planSteps.length === 0 && parsedResult && typeof parsedResult === 'object') {
    if (parsedResult.understood) planSteps.push(`Analyze request: ${parsedResult.understood}`);
    if (Array.isArray(parsedResult.needed) && parsedResult.needed.length > 0) {
      planSteps.push(`Check prerequisites: ${parsedResult.needed.join(', ')}`);
    }
    if (parsedResult.approach) {
      String(parsedResult.approach)
        .split(/(?:\n+|;\s+|\.\s+(?=[A-Z]))/)
        .map((x) => x.trim().replace(/^\d+[\).\s-]+/, ''))
        .filter(Boolean)
        .forEach((x) => planSteps.push(x));
    }
  }
  if (planSteps.length === 0) {
    const srcLabel = (task.source || 'chat').toLowerCase();
    planSteps.push(`Capture & validate task from ${srcLabel} source`);
    if ((task.next_step || '').trim()) {
      planSteps.push(task.next_step.trim());
    } else {
      planSteps.push(`Assign to ${task.owner || 'Alex (AI)'} (${task.owner_type || 'agent'}) and execute with policy checks`);
    }
    planSteps.push('Verify outcome and log verifiable receipt in audit trail');
  }
  const planText = planSteps.map((st, idx) => `${idx + 1}. ${st}`).join('\n');

  // 3. How It Did It (after completion)
  const statusLow = (task.status || '').toLowerCase();
  const isDone = statusLow === 'done' || statusLow === 'completed';
  const isCancelled = statusLow === 'cancelled' || statusLow === 'rejected';
  let executionText = '';
  if (isDone) {
    if (parsedResult && typeof parsedResult === 'object') {
      executionText =
        parsedResult.summary ||
        parsedResult.reply ||
        parsedResult.message ||
        parsedResult.execution_summary ||
        (task.execution_status ? `Executed (${task.execution_status}).` : 'Completed and verified.');
    } else if ((task.result || '').trim()) {
      executionText = task.result.trim();
    } else {
      executionText = 'Completed and logged in audit trail.';
    }
    if (task.approved_by) {
      executionText += `\nApproved by: ${task.approved_by}`;
    }
  } else if (isCancelled) {
    executionText = 'Cancelled before execution — no external changes made.';
  } else if (statusLow === 'pending_approval') {
    executionText = 'Awaiting human approval before executing.';
  } else {
    executionText = 'In queue — not completed yet.';
  }

  return { received, planSteps, planText, executionText, isDone, timeline, receipts, sfIds };
};

export default function TasksView() {
  const [tasks, setTasks] = useState([]);
  const [filter, setFilter] = useState('all');
  const [title, setTitle] = useState('');
  const [prompt, setPrompt] = useState('');
  const [source, setSource] = useState('manual');
  const [owner, setOwner] = useState('Alex (AI)');
  const [priority, setPriority] = useState('medium');
  const [dueDate, setDueDate] = useState('');
  const [nextStep, setNextStep] = useState('');
  const [queueOnly, setQueueOnly] = useState(true);
  const [expandedId, setExpandedId] = useState(null);
  const [openBox, setOpenBox] = useState(null);
  const [reassignId, setReassignId] = useState(null);
  const [reassignValue, setReassignValue] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');

  const load = async () => {
    setLoading(true);
    try {
      const res = await apiFetch('/api/tasks');
      setTasks(res.tasks || []);
    } catch (err) {
      setNotice(`Could not load tasks: ${err.message}`);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load();
  }, []);

  const createTask = async (e) => {
    e.preventDefault();
    if (!title.trim()) return;
    setBusy(true);
    setNotice('');
    try {
      const cleanOwner = owner.trim() || 'Alex (AI)';
      const ownerType = cleanOwner.includes('@') ? 'human' : 'agent';
      await apiFetch('/api/tasks/run', {
        method: 'POST',
        body: JSON.stringify({
          title: title.trim(),
          prompt: prompt.trim(),
          source,
          owner: cleanOwner,
          owner_type: ownerType,
          priority,
          due_date: dueDate.trim(),
          next_step: nextStep.trim(),
          queue_only: queueOnly,
        }),
      });
      setTitle('');
      setPrompt('');
      setDueDate('');
      setNextStep('');
      setNotice(queueOnly ? 'Task added to Unified Work Queue.' : 'Task executed and logged.');
      await load();
    } catch (err) {
      setNotice(`Could not create task: ${err.message}`);
    } finally {
      setBusy(false);
    }
  };

  const isSalesforcePlan = (task) => {
    if (!task || task.status !== 'pending_approval') return false;
    if (task.plan_hash) return true;
    try {
      const parsed = JSON.parse(task.result || '{}');
      return Boolean(parsed && typeof parsed === 'object' && ('understood' in parsed || 'approach' in parsed));
    } catch {
      return false;
    }
  };

  const actOnTask = async (task, approved) => {
    try {
      if (isSalesforcePlan(task)) {
        await apiFetch('/api/org/salesforce/task/execute', {
          method: 'POST',
          body: JSON.stringify({
            task_id: task.id,
            approved: Boolean(approved),
            plan_hash: task.plan_hash || '',
          }),
        });
      } else {
        await apiFetch(`/api/tasks/${task.id}/act`, {
          method: 'POST',
          body: JSON.stringify({ approved: Boolean(approved) }),
        });
      }
      await load();
    } catch (err) {
      setNotice(`Action failed: ${err.message}`);
    }
  };

  const saveReassign = async (taskId) => {
    const nextOwner = reassignValue.trim();
    if (!nextOwner) return;
    try {
      await apiFetch(`/api/tasks/${taskId}`, {
        method: 'PATCH',
        body: JSON.stringify({
          owner: nextOwner,
          owner_type: nextOwner.includes('@') ? 'human' : 'agent',
        }),
      });
      setReassignId(null);
      setReassignValue('');
      setNotice(`Task #${taskId} reassigned to ${nextOwner}.`);
      await load();
    } catch (err) {
      setNotice(`Reassign failed: ${err.message}`);
    }
  };

  const filteredTasks = tasks.filter((t) => {
    if (filter === 'all') return true;
    if (filter === 'stalled') return Boolean((t.escalated_at || '').trim());
    return (t.source || 'chat').toLowerCase() === filter;
  });

  return (
    <div className="page-scroll">
      <div className="page-inner">
        <div className="page-head">
          <div>
            <h1 className="page-title">Unified Work Queue</h1>
            <p className="page-sub">
              Every task from meetings, email, chat, and Salesforce — showing what was received, how Alex plans to do it, and how it was completed.
            </p>
          </div>
          <button type="button" className="btn-secondary" onClick={load}>
            Refresh
          </button>
        </div>

        {notice && (
          <div className="notice-banner">
            <span>{notice}</span>
            <button type="button" className="notice-close" onClick={() => setNotice('')}>
              Dismiss
            </button>
          </div>
        )}

        <form onSubmit={createTask} className="settings-card">
          <h2 className="section-label">New Work Item</h2>
          <label className="field">
            <span>Goal / Title</span>
            <input
              type="text"
              required
              placeholder="e.g. Follow up on pending SAP invoices"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            />
          </label>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '10px' }}>
            <label className="field">
              <span>Source</span>
              <select value={source} onChange={(e) => setSource(e.target.value)}>
                <option value="manual">Manual</option>
                <option value="meeting">Meeting</option>
                <option value="email">Email</option>
                <option value="chat">Chat</option>
                <option value="salesforce">Salesforce</option>
              </select>
            </label>
            <label className="field">
              <span>Priority</span>
              <select value={priority} onChange={(e) => setPriority(e.target.value)}>
                <option value="low">Low</option>
                <option value="medium">Medium</option>
                <option value="high">High</option>
                <option value="urgent">Urgent</option>
              </select>
            </label>
            <label className="field">
              <span>Owner (Human email or AI agent)</span>
              <input
                type="text"
                placeholder="Alex (AI) or user@company.com"
                value={owner}
                onChange={(e) => setOwner(e.target.value)}
              />
            </label>
            <label className="field">
              <span>Due Date (optional)</span>
              <input
                type="date"
                value={dueDate}
                onChange={(e) => setDueDate(e.target.value)}
              />
            </label>
          </div>
          <label className="field">
            <span>Instructions / Plan (optional)</span>
            <input
              type="text"
              placeholder="Details or how Alex should execute this..."
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
            />
          </label>
          <div className="modal-foot" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
            <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '13px', cursor: 'pointer' }}>
              <input
                type="checkbox"
                checked={queueOnly}
                onChange={(e) => setQueueOnly(e.target.checked)}
              />
              Queue as open task (uncheck to run immediately with AI)
            </label>
            <button type="submit" className="btn-primary" disabled={busy}>
              {busy ? 'Saving...' : queueOnly ? 'Add to queue' : 'Run task'}
            </button>
          </div>
        </form>

        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px', marginBottom: '12px' }}>
          {SOURCE_FILTERS.map((f) => (
            <button
              key={f.key}
              type="button"
              className={filter === f.key ? 'btn-primary' : 'btn-secondary-sm'}
              onClick={() => setFilter(f.key)}
            >
              {f.label}
            </button>
          ))}
        </div>

        {loading ? (
          <div className="empty-card">Loading tasks...</div>
        ) : filteredTasks.length === 0 ? (
          <div className="empty-card">No tasks found for this filter.</div>
        ) : (
          <div className="registry-list">
            {filteredTasks.map((t) => {
              const srcKey = (t.source || 'chat').toLowerCase();
              const srcMeta = SOURCE_LABELS[srcKey] || { text: `From ${srcKey}`, bg: '#f1f5f9', color: '#334155' };
              const { received, planSteps, planText, executionText, isDone, timeline, receipts, sfIds } = extractTaskStory(t);
              const isOpen = t.status !== 'done' && t.status !== 'completed' && t.status !== 'cancelled';
              const isEscalated = Boolean((t.escalated_at || '').trim());
              const boxKey = (kind) => `${t.id}:${kind}`;
              const isBoxOpen = (kind) => openBox === boxKey(kind);
              const toggleBox = (kind) => setOpenBox((prev) => (prev === boxKey(kind) ? null : boxKey(kind)));

              return (
                <div key={t.id} className="registry-card" style={{ flexDirection: 'column', alignItems: 'stretch', gap: '10px' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '10px', flexWrap: 'wrap' }}>
                    <div className="skill-head" style={{ flexWrap: 'wrap', gap: '6px' }}>
                      <strong className="conn-name">{t.title || `Task #${t.id}`}</strong>
                      <span className="status-pill" style={{ background: srcMeta.bg, color: srcMeta.color, fontWeight: 600 }}>
                        {srcMeta.text}
                      </span>
                      <span className="status-pill status-idle">{(t.priority || 'medium').toUpperCase()}</span>
                      <span className={`status-pill status-${isDone ? 'ok' : 'idle'}`}>
                        {t.status || 'open'}
                      </span>
                      {isEscalated && (
                        <span className="status-pill" style={{ background: '#fee2e2', color: '#991b1b' }}>
                          ESCALATED
                        </span>
                      )}
                    </div>

                    <div className="conn-card-actions" style={{ flexWrap: 'wrap' }}>
                      <button
                        type="button"
                        className="btn-secondary-sm"
                        onClick={() => setExpandedId(expandedId === t.id ? null : t.id)}
                      >
                        {expandedId === t.id ? 'Hide Timeline' : 'Timeline'}
                      </button>
                      {isOpen && (
                        <>
                          <button
                            type="button"
                            className="btn-secondary-sm"
                            onClick={() => {
                              setReassignId(t.id);
                              setReassignValue(t.owner || '');
                            }}
                          >
                            Reassign
                          </button>
                          <button type="button" className="btn-secondary-sm" onClick={() => actOnTask(t, true)}>
                            {isSalesforcePlan(t) ? 'Approve & Execute' : 'Complete'}
                          </button>
                          <button type="button" className="btn-secondary-sm" onClick={() => actOnTask(t, false)}>
                            Cancel
                          </button>
                        </>
                      )}
                    </div>
                  </div>

                  <div style={{ fontSize: '12px', color: '#64748b', display: 'flex', flexWrap: 'wrap', gap: '12px' }}>
                    <span>Owner: <strong>{t.owner || 'Alex (AI)'}</strong> ({t.owner_type || 'agent'})</span>
                    {t.due_date && <span>Due: <strong>{t.due_date}</strong></span>}
                    {t.created_at && <span>Created: {String(t.created_at).slice(0, 16).replace('T', ' ')}</span>}
                  </div>

                  {/* 3-Stage Clickable Task Story: 1) Task Received  2) Plan (Steps)  3) How It Did It */}
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '8px' }}>
                    <div
                      role="button"
                      tabIndex={0}
                      onClick={() => toggleBox('received')}
                      onKeyDown={(e) => e.key === 'Enter' && toggleBox('received')}
                      style={{
                        padding: '10px 12px',
                        background: '#f8fafc',
                        border: `1px solid ${isBoxOpen('received') ? '#3b82f6' : '#e2e8f0'}`,
                        borderRadius: '8px',
                        cursor: 'pointer',
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '4px' }}>
                        <span style={{ fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', color: '#475569' }}>
                          1. Task Received ({srcMeta.text})
                        </span>
                        <span style={{ fontSize: '10px', color: '#64748b' }}>
                          {isBoxOpen('received') ? 'Collapse' : 'Click for full text'}
                        </span>
                      </div>
                      <div style={{ fontSize: '13px', color: '#0f172a', lineHeight: 1.45, whiteSpace: 'pre-wrap' }}>
                        {isBoxOpen('received') || received.length <= 160 ? received : `${received.slice(0, 160)}…`}
                      </div>
                    </div>

                    <div
                      role="button"
                      tabIndex={0}
                      onClick={() => toggleBox('plan')}
                      onKeyDown={(e) => e.key === 'Enter' && toggleBox('plan')}
                      style={{
                        padding: '10px 12px',
                        background: '#f8fafc',
                        border: `1px solid ${isBoxOpen('plan') ? '#2563eb' : '#e2e8f0'}`,
                        borderRadius: '8px',
                        cursor: 'pointer',
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '4px' }}>
                        <span style={{ fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', color: '#1d4ed8' }}>
                          2. Plan (How Alex Will Do It)
                        </span>
                        <span style={{ fontSize: '10px', color: '#64748b' }}>
                          {isBoxOpen('plan') ? 'Collapse' : 'Click for all steps'}
                        </span>
                      </div>
                      <ol style={{ margin: 0, paddingLeft: '18px', fontSize: '13px', color: '#0f172a', lineHeight: 1.45 }}>
                        {(isBoxOpen('plan') ? planSteps : planSteps.slice(0, 3)).map((st, idx) => (
                          <li key={idx} style={{ marginBottom: '2px' }}>
                            {isBoxOpen('plan') || st.length <= 95 ? st : `${st.slice(0, 95)}…`}
                          </li>
                        ))}
                      </ol>
                      {!isBoxOpen('plan') && planSteps.length > 3 && (
                        <div style={{ fontSize: '11px', color: '#2563eb', marginTop: '4px' }}>
                          +{planSteps.length - 3} more steps…
                        </div>
                      )}
                    </div>

                    <div
                      role="button"
                      tabIndex={0}
                      onClick={() => toggleBox('exec')}
                      onKeyDown={(e) => e.key === 'Enter' && toggleBox('exec')}
                      style={{
                        padding: '10px 12px',
                        background: isDone ? '#f0fdf4' : '#f8fafc',
                        border: `1px solid ${isBoxOpen('exec') ? '#16a34a' : isDone ? '#bbf7d0' : '#e2e8f0'}`,
                        borderRadius: '8px',
                        cursor: 'pointer',
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '4px' }}>
                        <span style={{ fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', color: isDone ? '#15803d' : '#64748b' }}>
                          3. {isDone ? 'Completed — How It Did It' : 'Execution Status'}
                        </span>
                        <span style={{ fontSize: '10px', color: '#64748b' }}>
                          {isBoxOpen('exec') ? 'Collapse' : 'Click for full text'}
                        </span>
                      </div>
                      <div style={{ fontSize: '13px', color: '#0f172a', lineHeight: 1.45, whiteSpace: 'pre-wrap' }}>
                        {isBoxOpen('exec') || executionText.length <= 160 ? executionText : `${executionText.slice(0, 160)}…`}
                      </div>
                    </div>
                  </div>

                  {(receipts.length > 0 || sfIds.length > 0) && (
                    <div style={{ fontSize: '12px', display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
                      {receipts.map((r, i) => (
                        <span key={i} className="status-pill status-ok">
                          Receipt: {r.type} #{r.id}
                        </span>
                      ))}
                      {sfIds.map((sid, i) => (
                        <span key={`sf-${i}`} className="status-pill status-ok">
                          SF ID: {sid}
                        </span>
                      ))}
                    </div>
                  )}

                  {reassignId === t.id && (
                    <div style={{ display: 'flex', gap: '6px', alignItems: 'center' }}>
                      <input
                        type="text"
                        placeholder="New owner (email or agent name)"
                        value={reassignValue}
                        onChange={(e) => setReassignValue(e.target.value)}
                        style={{ maxWidth: '260px' }}
                      />
                      <button type="button" className="btn-primary" onClick={() => saveReassign(t.id)}>
                        Save
                      </button>
                      <button type="button" className="btn-secondary-sm" onClick={() => setReassignId(null)}>
                        Cancel
                      </button>
                    </div>
                  )}

                  {expandedId === t.id && (
                    <div style={{ padding: '8px 10px', background: '#f8fafc', borderRadius: '8px', fontSize: '12px' }}>
                      <div style={{ fontWeight: 600, marginBottom: '4px' }}>Full Audit Timeline (Request → Plan → Approval → Action → Result)</div>
                      {timeline.length === 0 ? (
                        <div style={{ color: '#64748b' }}>No timeline entries recorded yet.</div>
                      ) : (
                        timeline.map((ev, idx) => (
                          <div key={idx} style={{ padding: '2px 0' }}>
                            <strong>[{(ev.stage || 'event').toUpperCase()}]</strong> {ev.detail} <span style={{ color: '#94a3b8' }}>({ev.actor} · {ev.at})</span>
                          </div>
                        ))
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
