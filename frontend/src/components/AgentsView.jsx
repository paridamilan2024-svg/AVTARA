import React, { useEffect, useState } from 'react';
import { apiFetch } from '../api';

const SAMPLE_DIRECT_EMAIL = {
  to_email: 'alex.developer@avtara.ai',
  cc_emails: '',
  subject: 'Build a customer complaint dashboard',
  body: `Hi Alex,

Build a customer complaint dashboard for our internal operations team.

I need a dashboard showing open complaints, resolved complaints, complaint categories, average resolution time and complaints pending more than 7 days.

Connect it to Salesforce Case data. Create the dashboard in our existing internal web application.

Test it and prepare it for deployment, but don't deploy to production without my approval.`,
};

const AGENT_COLORS = ['#6366f1', '#0ea5e9', '#10b981', '#f59e0b', '#ec4899'];

export default function AgentsView({ userEmail, onOpenDashboards }) {
  const [agents, setAgents] = useState([]);
  const [jobs, setJobs] = useState([]);
  const [selectedJob, setSelectedJob] = useState(null);
  const [jobFilter, setJobFilter] = useState('all');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState('');
  const [notice, setNotice] = useState('');

  // Send Email / Simulate CC Modal
  const [emailModalOpen, setEmailModalOpen] = useState(false);
  const [emailMode, setEmailMode] = useState('cc');
  const [emailForm, setEmailForm] = useState({
    to_email: userEmail || 'milan@company.com',
    cc_emails: 'alex.developer@avtara.ai',
    sender_name: 'Client Ops',
    sender_email: 'client@enterprise.com',
    subject: 'Urgent: Q4 Order #8841 delivery & dashboard update',
    body: `Hi Milan,\n\nSharing the latest details for Q4 Order #8841:\n- Client: Global Manufacturing Ltd\n- Contract Value: $148,000\n- Delivery deadline: Friday 5:00 PM\n- Requirement: Track SLA breaches over 7 days in Salesforce.\n\n(Keeping your AI agent in CC so it knows all project details.)`,
  });

  // Set Extra Email + Optional IMAP Sync Modal
  const [extraModalAgent, setExtraModalAgent] = useState(null);
  const [extraForm, setExtraForm] = useState({
    extra_email: '',
    imap_host: '',
    imap_password: '',
    require_deploy_approval: true,
  });

  // Hire New AI Employee Modal
  const [hireModalOpen, setHireModalOpen] = useState(false);
  const [hireForm, setHireForm] = useState({
    name: '',
    role_title: '',
    email_address: '',
    extra_email: '',
    department: 'Engineering',
    skills_csv: 'Salesforce API, React UI, CC Context Memory',
    require_deploy_approval: true,
  });

  const [replyText, setReplyText] = useState('');

  const loadAll = async (selectJobId = null) => {
    setLoading(true);
    try {
      const res = await apiFetch('/api/org/agents');
      const agList = res.agents || [];
      const jbList = res.jobs || [];
      setAgents(agList);
      setJobs(jbList);
      if (selectJobId) {
        const found = jbList.find((j) => j.id === selectJobId);
        if (found) setSelectedJob(found);
      } else if (jbList.length && !selectedJob) {
        setSelectedJob(jbList[0]);
      } else if (selectedJob) {
        const refreshed = jbList.find((j) => j.id === selectedJob.id);
        if (refreshed) setSelectedJob(refreshed);
      }
    } catch (err) {
      setNotice(`Could not load AI Employees: ${err.message}`);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadAll();
  }, []);

  const agentPreferredEmail = (ag) => ag?.extra_email || ag?.email_address || 'alex.developer@avtara.ai';

  const openEmailComposer = (agent, mode = 'cc') => {
    const addr = agentPreferredEmail(agent);
    setEmailMode(mode);
    if (mode === 'cc') {
      setEmailForm({
        to_email: userEmail || 'paridamilan2024@gmail.com',
        cc_emails: addr,
        sender_name: 'Rahul (Client)',
        sender_email: 'rahul@clientcorp.com',
        subject: 'Project Phoenix – Q4 Delivery & SLA Details',
        body: `Hi ${(userEmail || 'Milan').split('@')[0]},\n\nHere are the confirmed details for Project Phoenix:\n- Order ID: ORD-9921 ($85,000)\n- Go-live Date: December 12\n- Priority Contact: Priya Sharma (VP Operations)\n\n@${agent?.name || 'Alex'} can you confirm the SLA tracking plan and reply on this thread?`,
      });
    } else {
      setEmailForm({
        to_email: addr,
        cc_emails: '',
        sender_name: (userEmail || 'Milan').split('@')[0],
        sender_email: userEmail || 'milan@company.com',
        subject: SAMPLE_DIRECT_EMAIL.subject,
        body: SAMPLE_DIRECT_EMAIL.body,
      });
    }
    setEmailModalOpen(true);
  };

  const openExtraEmailModal = (ag) => {
    setExtraModalAgent(ag);
    setExtraForm({
      extra_email: ag.extra_email || '',
      imap_host: ag.imap_host || '',
      imap_password: '',
      require_deploy_approval: Boolean(ag.require_deploy_approval),
    });
  };

  const saveExtraEmail = async (e) => {
    e.preventDefault();
    if (!extraModalAgent) return;
    setBusy('save-extra');
    setNotice('');
    try {
      const res = await apiFetch(`/api/org/agents/${extraModalAgent.id}`, {
        method: 'PATCH',
        body: JSON.stringify(extraForm),
      });
      setExtraModalAgent(null);
      setNotice(
        `Saved extra email ${res.agent?.extra_email || '(cleared)'} for ${res.agent?.name}. Anytime this address is in CC, ${res.agent?.name} will learn the email details!`
      );
      await loadAll();
    } catch (err) {
      setNotice(`Could not save extra email: ${err.message}`);
    } finally {
      setBusy('');
    }
  };

  const syncRealInbox = async (ag) => {
    setBusy(`sync-${ag.id}`);
    setNotice('');
    try {
      const res = await apiFetch(`/api/org/agents/${ag.id}/sync-inbox`, { method: 'POST' });
      setNotice(
        `Synced ${res.synced_emails} unread email(s) from ${res.extra_email} for ${ag.name}.`
      );
      await loadAll();
    } catch (err) {
      setNotice(`IMAP sync failed: ${err.message}`);
    } finally {
      setBusy('');
    }
  };

  const sendTaskEmail = async (e) => {
    e.preventDefault();
    setBusy('send-email');
    setNotice('');
    try {
      const res = await apiFetch('/api/org/agents/inbound-email', {
        method: 'POST',
        body: JSON.stringify(emailForm),
      });
      setEmailModalOpen(false);
      if (res.mode === 'cc_thread_replied') {
        setNotice(
          `${res.job?.agent_name} was tagged in CC (${res.job?.agent_email}), saved the thread context, and replied on the mail chain (${res.job?.task_code})!`
        );
      } else if (res.mode === 'cc_context_learned') {
        setNotice(
          `${res.job?.agent_name} was in CC (${res.job?.agent_email}) and saved all details to Chat Memory (${res.job?.task_code})! Ask about it in Chat anytime.`
        );
      } else if (res.mode === 'email_approval_command') {
        setNotice(`Processed email reply command: ${res.command}`);
      } else {
        setNotice(
          `${res.job?.agent_name || 'Agent'} completed 6-stage execution and sent completion report (${res.job?.task_code}).`
        );
      }
      await loadAll(res.job?.id);
    } catch (err) {
      setNotice(`Email processing failed: ${err.message}`);
    } finally {
      setBusy('');
    }
  };

  const hireAgent = async (e) => {
    e.preventDefault();
    setBusy('hire');
    setNotice('');
    try {
      const skills = hireForm.skills_csv
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean);
      const res = await apiFetch('/api/org/agents', {
        method: 'POST',
        body: JSON.stringify({
          name: hireForm.name,
          role_title: hireForm.role_title,
          email_address: hireForm.email_address,
          extra_email: hireForm.extra_email,
          department: hireForm.department,
          skills,
          require_deploy_approval: hireForm.require_deploy_approval,
        }),
      });
      setHireModalOpen(false);
      setHireForm({
        name: '',
        role_title: '',
        email_address: '',
        extra_email: '',
        department: 'Engineering',
        skills_csv: 'Salesforce API, React UI, CC Context Memory',
        require_deploy_approval: true,
      });
      setNotice(`Hired AI Employee ${res.agent?.name} (${res.agent?.extra_email || res.agent?.email_address}).`);
      await loadAll();
    } catch (err) {
      setNotice(`Could not create AI Employee: ${err.message}`);
    } finally {
      setBusy('');
    }
  };

  const decideDeploy = async (job, approved) => {
    setBusy(`decide-${job.id}`);
    setNotice('');
    try {
      const res = await apiFetch(`/api/org/agents/jobs/${job.task_code}/decide`, {
        method: 'POST',
        body: JSON.stringify({ approved }),
      });
      setNotice(
        approved
          ? `${job.task_code} approved and deployed to Production.`
          : `${job.task_code} deployment rejected.`
      );
      await loadAll(res.job?.id || job.id);
    } catch (err) {
      setNotice(`Approval action failed: ${err.message}`);
    } finally {
      setBusy('');
    }
  };

  const sendEmailReplyCommand = async (e) => {
    e.preventDefault();
    if (!replyText.trim() || !selectedJob) return;
    setBusy('reply-cmd');
    setNotice('');
    try {
      const res = await apiFetch('/api/org/agents/inbound-email', {
        method: 'POST',
        body: JSON.stringify({
          to_email: selectedJob.agent_email,
          cc_emails: '',
          sender_name: (userEmail || 'Milan').split('@')[0],
          sender_email: userEmail || 'milan@company.com',
          subject: `Re: ${selectedJob.completion_email_subject}`,
          body: replyText.trim(),
        }),
      });
      setReplyText('');
      setNotice(
        res.command
          ? `Email command executed: ${res.command}`
          : 'Follow-up email processed by AI Employee.'
      );
      await loadAll(res.job?.id || selectedJob.id);
    } catch (err) {
      setNotice(`Reply failed: ${err.message}`);
    } finally {
      setBusy('');
    }
  };

  const statusBadge = (st) => {
    if (st === 'cc_replied') return { label: 'Replied on Chain', cls: 'ok' };
    if (st === 'cc_learned') return { label: 'CC Context Saved', cls: 'ok' };
    if (st === 'deployed' || st === 'completed') {
      return { label: st === 'deployed' ? 'Deployed' : 'Completed', cls: 'ok' };
    }
    if (st === 'rejected') return { label: 'Rejected', cls: 'err' };
    return { label: 'Deployment Pending', cls: 'idle' };
  };

  const visibleJobs = jobs.filter((j) => {
    if (jobFilter === 'cc') return j.delivery_role === 'cc';
    if (jobFilter === 'to') return j.delivery_role !== 'cc';
    return true;
  });

  return (
    <div className="page-scroll">
      <div className="page-inner">
        <div className="page-head">
          <div>
            <h1 className="page-title">Agents (AI Employees)</h1>
            <p className="page-sub">
              Assign an extra email to each agent: put it in <strong>CC</strong> so the agent learns every email detail for Chat, or in <strong>To</strong> to execute tasks automatically.
            </p>
          </div>
          <div className="page-actions">
            <button type="button" className="btn-secondary" onClick={() => setHireModalOpen(true)}>
              + Hire AI Employee
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => openEmailComposer(agents[0], 'cc')}
            >
              Test CC Email
            </button>
            <button
              type="button"
              className="btn-primary"
              onClick={() => openEmailComposer(agents[0], 'to')}
            >
              Email Task (To:)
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

        {/* AI Employee Roster */}
        <section className="conn-section">
          <h2 className="section-label">AI Employee Directory ({agents.length})</h2>
          {loading ? (
            <div className="empty-card">Loading AI Employees...</div>
          ) : (
            <div className="agent-grid">
              {agents.map((ag, idx) => {
                const color = AGENT_COLORS[idx % AGENT_COLORS.length];
                const agAddrs = [ag.email_address, ag.extra_email].filter(Boolean);
                const ccCount = jobs.filter(
                  (j) => agAddrs.includes(j.agent_email) && j.delivery_role === 'cc'
                ).length;
                const taskCount = jobs.filter(
                  (j) => agAddrs.includes(j.agent_email) && j.delivery_role !== 'cc'
                ).length;

                return (
                  <div key={ag.id} className="conn-card">
                    <div className="conn-card-top">
                      <div className="conn-id">
                        <div className="agent-monogram" style={{ background: color }}>
                          {ag.name[0].toUpperCase()}
                        </div>
                        <div>
                          <div className="conn-name-row">
                            <h3 className="conn-name">{ag.name}</h3>
                            <span className="status-pill status-ok">Online</span>
                          </div>
                          <div className="conn-cat">{ag.role_title}</div>
                        </div>
                      </div>
                      <div className="conn-card-actions">
                        {ag.imap_configured && (
                          <button
                            type="button"
                            className="btn-ghost"
                            disabled={busy === `sync-${ag.id}`}
                            onClick={() => syncRealInbox(ag)}
                          >
                            {busy === `sync-${ag.id}` ? 'Syncing...' : 'Sync Inbox'}
                          </button>
                        )}
                        <button
                          type="button"
                          className="btn-secondary-sm"
                          onClick={() => openExtraEmailModal(ag)}
                        >
                          {ag.extra_email ? 'Edit Email' : 'Set Extra Email'}
                        </button>
                      </div>
                    </div>

                    <div className="agent-email-pill">
                      <span className="agent-email-label">AVTARA ID:</span>
                      <code>{ag.email_address}</code>
                    </div>

                    <div
                      className="agent-email-pill"
                      style={
                        ag.extra_email
                          ? { background: '#eef2ff', borderColor: '#c7d2fe' }
                          : undefined
                      }
                    >
                      <span className="agent-email-label">Extra / CC Mail:</span>
                      {ag.extra_email ? (
                        <code style={{ fontWeight: 600, color: '#4338ca' }}>{ag.extra_email}</code>
                      ) : (
                        <span className="conn-cat">
                          Not set — click <strong>Set Extra Email</strong> to add your CC address
                        </span>
                      )}
                    </div>

                    <div className="agent-skills-wrap">
                      {(ag.skills || []).map((sk) => (
                        <span key={sk} className="agent-skill-chip">
                          {sk}
                        </span>
                      ))}
                    </div>

                    <div className="agent-foot-meta">
                      <span>{ccCount} CC thread{ccCount === 1 ? '' : 's'} learned</span>
                      <div style={{ display: 'flex', gap: 8 }}>
                        <button
                          type="button"
                          className="link-btn"
                          style={{ fontSize: 12 }}
                          onClick={() => openEmailComposer(ag, 'cc')}
                        >
                          CC {ag.name}
                        </button>
                        <span>·</span>
                        <span>{taskCount} task{taskCount === 1 ? '' : 's'}</span>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </section>

        {/* Agent Inbox: CC Context Memory + Direct Tasks */}
        <section className="conn-section">
          <div className="section-head-row" style={{ marginBottom: 12 }}>
            <h2 className="section-label" style={{ margin: 0 }}>
              Agent Inbox &amp; CC Memory ({visibleJobs.length})
            </h2>
            <div className="chart-mode-tabs">
              <button
                type="button"
                className={`chart-tab ${jobFilter === 'all' ? 'chart-tab-active' : ''}`}
                onClick={() => setJobFilter('all')}
              >
                All ({jobs.length})
              </button>
              <button
                type="button"
                className={`chart-tab ${jobFilter === 'cc' ? 'chart-tab-active' : ''}`}
                onClick={() => setJobFilter('cc')}
              >
                CC Context ({jobs.filter((j) => j.delivery_role === 'cc').length})
              </button>
              <button
                type="button"
                className={`chart-tab ${jobFilter === 'to' ? 'chart-tab-active' : ''}`}
                onClick={() => setJobFilter('to')}
              >
                Direct Tasks ({jobs.filter((j) => j.delivery_role !== 'cc').length})
              </button>
            </div>
          </div>

          {visibleJobs.length === 0 ? (
            <div className="empty-card">
              No emails here yet. Set an <strong>Extra Email</strong> on an agent above, or click <strong>Test CC Email</strong> to see how CC&apos;ing an agent automatically teaches it all email details for Chat!
            </div>
          ) : (
            <div className="agent-workspace-split">
              <div className="agent-job-list">
                {visibleJobs.map((j) => {
                  const st = statusBadge(j.status);
                  const isSel = selectedJob?.id === j.id;
                  return (
                    <button
                      key={j.id}
                      type="button"
                      className={`agent-job-item ${isSel ? 'agent-job-item-active' : ''}`}
                      onClick={() => setSelectedJob(j)}
                    >
                      <div className="skill-head" style={{ justifyContent: 'space-between' }}>
                        <code className="skill-name">{j.task_code}</code>
                        <span className={`status-pill status-${st.cls}`}>{st.label}</span>
                      </div>
                      <div className="agent-job-subj">{j.subject}</div>
                      <div className="conn-cat">
                        {j.delivery_role === 'cc' ? 'CC:' : 'To:'} {j.agent_name} ({j.agent_email})
                      </div>
                    </button>
                  );
                })}
              </div>

              {selectedJob && (
                <div className="agent-report-pane">
                  <div className="agent-stages-bar">
                    {(selectedJob.stages || []).map((s) => (
                      <div
                        key={s.step}
                        className={`stage-pill stage-${s.status}`}
                        title={s.detail}
                      >
                        <span className="stage-num">{s.step}</span>
                        <span>{s.name}</span>
                      </div>
                    ))}
                  </div>

                  <div className="email-preview-card">
                    <div className="email-preview-header">
                      <div>
                        <div className="email-from">
                          <strong>
                            {selectedJob.agent_name} – {selectedJob.agent_role}
                          </strong>{' '}
                          <span>&lt;{selectedJob.agent_email}&gt;</span>
                        </div>
                        {selectedJob.cc_emails && (
                          <div className="conn-cat">
                            From: {selectedJob.sender_email || 'sender'} · CC: {selectedJob.cc_emails}
                          </div>
                        )}
                        <div className="email-subj">{selectedJob.completion_email_subject}</div>
                      </div>
                      <span className={`status-pill status-${statusBadge(selectedJob.status).cls}`}>
                        {statusBadge(selectedJob.status).label}
                      </span>
                    </div>

                    <pre className="email-body-pre">{selectedJob.completion_email_body}</pre>

                    {selectedJob.delivery_role !== 'cc' && (
                      <>
                        <div className="email-preview-actions">
                          {selectedJob.linked_dashboard_id && onOpenDashboards && (
                            <button
                              type="button"
                              className="btn-secondary"
                              onClick={onOpenDashboards}
                            >
                              Preview Built Dashboard
                            </button>
                          )}
                          {selectedJob.status === 'awaiting_deploy_approval' && (
                            <>
                              <button
                                type="button"
                                className="btn-ghost"
                                disabled={busy === `decide-${selectedJob.id}`}
                                onClick={() => decideDeploy(selectedJob, false)}
                              >
                                REJECT DEPLOY {selectedJob.task_code}
                              </button>
                              <button
                                type="button"
                                className="btn-excel"
                                disabled={busy === `decide-${selectedJob.id}`}
                                onClick={() => decideDeploy(selectedJob, true)}
                              >
                                APPROVE DEPLOY {selectedJob.task_code}
                              </button>
                            </>
                          )}
                        </div>

                        <form onSubmit={sendEmailReplyCommand} className="email-reply-bar">
                          <input
                            type="text"
                            className="search-input"
                            placeholder={`Reply by email (e.g. APPROVE DEPLOY ${selectedJob.task_code} or REJECT DEPLOY ${selectedJob.task_code})...`}
                            value={replyText}
                            onChange={(e) => setReplyText(e.target.value)}
                          />
                          <button type="submit" className="btn-primary" disabled={busy === 'reply-cmd'}>
                            {busy === 'reply-cmd' ? 'Sending...' : 'Send Reply'}
                          </button>
                        </form>
                      </>
                    )}
                  </div>
                </div>
              )}
            </div>
          )}
        </section>
      </div>

      {/* Set Extra Email + Optional Real IMAP Sync Modal */}
      {extraModalAgent && (
        <div className="modal-backdrop" onClick={() => setExtraModalAgent(null)}>
          <div className="modal-card" style={{ maxWidth: 520 }} onClick={(e) => e.stopPropagation()}>
            <div className="modal-head">
              <h3>Set Extra Email for {extraModalAgent.name}</h3>
              <button type="button" className="btn-ghost" onClick={() => setExtraModalAgent(null)}>
                Close
              </button>
            </div>
            <form onSubmit={saveExtraEmail} className="modal-form">
              <label className="field">
                <span>Extra Email Address (for CC &amp; Direct Tasks)</span>
                <input
                  type="email"
                  required
                  placeholder="e.g. alex.ai@gmail.com or alex@yourcompany.com"
                  value={extraForm.extra_email}
                  onChange={(e) => setExtraForm({ ...extraForm, extra_email: e.target.value })}
                />
              </label>

              <div className="skill-item">
                <div className="skill-name" style={{ marginBottom: 4 }}>
                  Dedicated Agent Mailbox (IMAP + SMTP Auto-Reply)
                </div>
                <p className="skill-desc">
                  Create a separate email ID for <strong>{extraModalAgent.name}</strong> (separate from your personal email like <code>paridamilan2024@gmail.com</code>).
                  AVTARA automatically checks this inbox every 30s and replies directly from <strong>{extraForm.extra_email || 'this address'}</strong> when emailed or tagged in CC.
                </p>
              </div>

              <div className="meet-form-grid">
                <label className="field">
                  <span>IMAP Host (optional)</span>
                  <input
                    type="text"
                    placeholder="imap.gmail.com"
                    value={extraForm.imap_host}
                    onChange={(e) => setExtraForm({ ...extraForm, imap_host: e.target.value })}
                  />
                </label>
                <label className="field">
                  <span>App Password (optional)</span>
                  <input
                    type="password"
                    placeholder="16-char app password..."
                    value={extraForm.imap_password}
                    onChange={(e) => setExtraForm({ ...extraForm, imap_password: e.target.value })}
                  />
                </label>
              </div>

              <label className="check-field">
                <input
                  type="checkbox"
                  checked={extraForm.require_deploy_approval}
                  onChange={(e) =>
                    setExtraForm({ ...extraForm, require_deploy_approval: e.target.checked })
                  }
                />
                <span>Require human approval before production deploy</span>
              </label>

              <div className="modal-foot">
                <button type="button" className="btn-ghost" onClick={() => setExtraModalAgent(null)}>
                  Cancel
                </button>
                <button type="submit" className="btn-primary" disabled={busy === 'save-extra'}>
                  {busy === 'save-extra' ? 'Saving...' : 'Save Extra Email'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Send / Simulate Inbound Email (To: vs CC:) Modal */}
      {emailModalOpen && (
        <div className="modal-backdrop" onClick={() => setEmailModalOpen(false)}>
          <div className="modal-card" style={{ maxWidth: 620 }} onClick={(e) => e.stopPropagation()}>
            <div className="modal-head">
              <h3>
                {emailMode === 'cc'
                  ? 'Email Sent to You with Agent in CC'
                  : 'Direct Task Email to Agent (To:)'}
              </h3>
              <button type="button" className="btn-ghost" onClick={() => setEmailModalOpen(false)}>
                Close
              </button>
            </div>

            <div className="chart-mode-tabs" style={{ marginBottom: 14 }}>
              <button
                type="button"
                className={`chart-tab ${emailMode === 'cc' ? 'chart-tab-active' : ''}`}
                onClick={() => openEmailComposer(agents[0], 'cc')}
              >
                Agent in CC (Learn Details)
              </button>
              <button
                type="button"
                className={`chart-tab ${emailMode === 'to' ? 'chart-tab-active' : ''}`}
                onClick={() => openEmailComposer(agents[0], 'to')}
              >
                Agent in To (Execute Task)
              </button>
            </div>

            <form onSubmit={sendTaskEmail} className="modal-form">
              <div className="meet-form-grid">
                <label className="field">
                  <span>From (Sender Email)</span>
                  <input
                    type="email"
                    required
                    value={emailForm.sender_email}
                    onChange={(e) => setEmailForm({ ...emailForm, sender_email: e.target.value })}
                  />
                </label>
                <label className="field">
                  <span>To (Primary Recipient)</span>
                  <input
                    type="text"
                    required
                    value={emailForm.to_email}
                    onChange={(e) => setEmailForm({ ...emailForm, to_email: e.target.value })}
                  />
                </label>
              </div>

              <label className="field">
                <span>CC (Put Agent&apos;s Extra Email or AVTARA Email here)</span>
                <input
                  type="text"
                  placeholder="e.g. alex.ai@gmail.com, alex.developer@avtara.ai"
                  value={emailForm.cc_emails}
                  onChange={(e) => setEmailForm({ ...emailForm, cc_emails: e.target.value })}
                />
              </label>

              <label className="field">
                <span>Subject</span>
                <input
                  type="text"
                  required
                  value={emailForm.subject}
                  onChange={(e) => setEmailForm({ ...emailForm, subject: e.target.value })}
                />
              </label>

              <label className="field">
                <span>Email Body</span>
                <textarea
                  rows={7}
                  required
                  className="email-textarea"
                  value={emailForm.body}
                  onChange={(e) => setEmailForm({ ...emailForm, body: e.target.value })}
                />
              </label>

              <div className="modal-foot">
                <button type="button" className="btn-ghost" onClick={() => setEmailModalOpen(false)}>
                  Cancel
                </button>
                <button type="submit" className="btn-primary" disabled={busy === 'send-email'}>
                  {busy === 'send-email'
                    ? 'Processing...'
                    : emailMode === 'cc'
                    ? 'Deliver CC Email to Agent Memory'
                    : 'Send Task Email'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Hire New AI Employee Modal */}
      {hireModalOpen && (
        <div className="modal-backdrop" onClick={() => setHireModalOpen(false)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <div className="modal-head">
              <h3>Hire New AI Employee</h3>
              <button type="button" className="btn-ghost" onClick={() => setHireModalOpen(false)}>
                Close
              </button>
            </div>
            <form onSubmit={hireAgent} className="modal-form">
              <div className="meet-form-grid">
                <label className="field">
                  <span>Agent Name</span>
                  <input
                    type="text"
                    required
                    placeholder="e.g. Priya"
                    value={hireForm.name}
                    onChange={(e) => setHireForm({ ...hireForm, name: e.target.value })}
                  />
                </label>
                <label className="field">
                  <span>Role Title</span>
                  <input
                    type="text"
                    required
                    placeholder="e.g. AI Finance Analyst"
                    value={hireForm.role_title}
                    onChange={(e) => setHireForm({ ...hireForm, role_title: e.target.value })}
                  />
                </label>
              </div>
              <label className="field">
                <span>AVTARA Email ID</span>
                <input
                  type="email"
                  required
                  placeholder="priya.finance@avtara.ai"
                  value={hireForm.email_address}
                  onChange={(e) => setHireForm({ ...hireForm, email_address: e.target.value })}
                />
              </label>
              <label className="field">
                <span>Extra Email (for CC monitoring &amp; real inbox)</span>
                <input
                  type="email"
                  placeholder="priya.bot@yourcompany.com"
                  value={hireForm.extra_email}
                  onChange={(e) => setHireForm({ ...hireForm, extra_email: e.target.value })}
                />
              </label>
              <label className="field">
                <span>Skills (comma-separated)</span>
                <input
                  type="text"
                  value={hireForm.skills_csv}
                  onChange={(e) => setHireForm({ ...hireForm, skills_csv: e.target.value })}
                />
              </label>
              <label className="check-field">
                <input
                  type="checkbox"
                  checked={hireForm.require_deploy_approval}
                  onChange={(e) =>
                    setHireForm({ ...hireForm, require_deploy_approval: e.target.checked })
                  }
                />
                <span>Require human approval before production deploy / writes</span>
              </label>
              <div className="modal-foot">
                <button type="button" className="btn-ghost" onClick={() => setHireModalOpen(false)}>
                  Cancel
                </button>
                <button type="submit" className="btn-primary" disabled={busy === 'hire'}>
                  {busy === 'hire' ? 'Creating...' : 'Create AI Employee'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
