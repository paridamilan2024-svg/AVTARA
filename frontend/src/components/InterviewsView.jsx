import React, { useEffect, useState } from 'react';
import { apiFetch, getApiBase, getOrgId, getToken } from '../api';

export default function InterviewsView({ userEmail = '' }) {
  const [interviews, setInterviews] = useState([]);
  const [selected, setSelected] = useState(null);
  const [showForm, setShowForm] = useState(false);
  const [busy, setBusy] = useState('');
  const [notice, setNotice] = useState('');
  const [resumeFileName, setResumeFileName] = useState('');
  const [resumeError, setResumeError] = useState('');
  const [form, setForm] = useState({
    candidate_name: '',
    candidate_email: '',
    role_title: '',
    interviewer_name: 'Kriti',
    meet_url: '',
    scheduled_at: '',
    manager_email: userEmail || '',
    job_description: '',
    resume_text: '',
  });

  const load = async () => {
    try {
      const res = await apiFetch('/api/org/interviews');
      const list = res.interviews || [];
      setInterviews(list);
      if (selected) {
        const refreshed = list.find((x) => x.id === selected.id);
        if (refreshed) setSelected(refreshed);
      } else if (list.length) {
        setSelected(list[0]);
      }
    } catch (err) {
      setNotice(`Could not load interviews: ${err.message}`);
    }
  };

  useEffect(() => {
    load();
  }, []);

  const handleResumeUpload = async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setBusy('resume');
    setNotice('');
    setResumeError('');
    try {
      const fd = new FormData();
      fd.append('file', file);
      const headers = { 'X-Org-Id': getOrgId() };
      const tok = getToken();
      if (tok) headers.Authorization = `Bearer ${tok}`;
      const res = await fetch(`${getApiBase()}/api/org/interviews/parse-resume`, {
        method: 'POST',
        headers,
        body: fd,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `Upload failed (${res.status})`);
      const txt = (data.resume_text || '').trim();
      setResumeFileName(`${data.filename || file.name} (${txt.length} chars)`);
      setForm((prev) => ({
        ...prev,
        resume_text: txt || prev.resume_text,
        candidate_email: prev.candidate_email || data.detected_email || '',
        candidate_name: prev.candidate_name || data.detected_name || '',
      }));
      setNotice(`Loaded resume from ${data.filename || file.name}.`);
    } catch (err) {
      setResumeError(err.message || 'Could not extract resume text.');
      setNotice(`Resume upload failed: ${err.message}`);
    } finally {
      setBusy('');
      e.target.value = '';
    }
  };

  const createInterview = async (e) => {
    e.preventDefault();
    setBusy('create');
    setNotice('');
    try {
      const res = await apiFetch('/api/org/interviews', {
        method: 'POST',
        body: JSON.stringify(form),
      });
      setNotice(`Interview scheduled for ${res.interview?.candidate_name} with ${res.interview?.interviewer_name || 'Kriti'}.`);
      setShowForm(false);
      setForm({
        candidate_name: '',
        candidate_email: '',
        role_title: '',
        interviewer_name: 'Kriti',
        meet_url: '',
        scheduled_at: '',
        manager_email: userEmail || '',
        job_description: '',
        resume_text: '',
      });
      await load();
      if (res.interview) setSelected(res.interview);
    } catch (err) {
      setNotice(`Could not create interview: ${err.message}`);
    } finally {
      setBusy('');
    }
  };

  const joinAsKriti = async (iv) => {
    setBusy(`join-${iv.id}`);
    setNotice('');
    try {
      await apiFetch(`/api/org/interviews/${iv.id}/join`, { method: 'POST' });
      setNotice(`${iv.interviewer_name || 'Kriti'} is joining ${iv.meet_url} now with live screen & webcam proctoring.`);
      await load();
    } catch (err) {
      setNotice(`Could not dispatch ${iv.interviewer_name || 'Kriti'}: ${err.message}`);
    } finally {
      setBusy('');
    }
  };

  const scoreInterview = async (iv) => {
    setBusy(`score-${iv.id}`);
    setNotice('');
    try {
      const res = await apiFetch(`/api/org/interviews/${iv.id}/score`, { method: 'POST' });
      setNotice(
        `Scorecard ready for ${iv.candidate_name}: ${res.interview?.overall_score ?? '—'}/10 (${res.interview?.recommendation || 'Evaluated'}).` +
          (res.email_sent ? ' Private report emailed to Hiring Manager.' : '')
      );
      await load();
      if (res.interview) setSelected(res.interview);
    } catch (err) {
      setNotice(`Scoring failed: ${err.message}`);
    } finally {
      setBusy('');
    }
  };

  const cancelInterview = async (iv) => {
    setBusy(`cancel-${iv.id}`);
    setNotice('');
    try {
      const res = await apiFetch(`/api/org/interviews/${iv.id}/cancel`, { method: 'POST' });
      setNotice(`Interview for ${iv.candidate_name} ended & cancelled.`);
      await load();
      if (res.interview) setSelected(res.interview);
    } catch (err) {
      setNotice(`Cancel failed: ${err.message}`);
    } finally {
      setBusy('');
    }
  };

  const sc = selected?.scorecard || {};
  const skills = Array.isArray(sc.skills) ? sc.skills : [];
  const integrityEvents = Array.isArray(selected?.integrity_events) ? selected.integrity_events : [];
  const transcript = Array.isArray(selected?.transcript) ? selected.transcript : [];

  return (
    <div className="page-scroll">
      <div className="page-inner">
        <div className="page-head">
          <div>
            <h1 className="page-title">Interviews &amp; Scorecards</h1>
            <p className="page-sub">
              Schedule interviews conducted by Kriti with live screen &amp; webcam proctoring and evidence-backed hiring scorecards.
            </p>
          </div>
          <div className="page-actions">
            <button type="button" className="btn-secondary" onClick={load}>
              Refresh
            </button>
            <button type="button" className="btn-primary" onClick={() => setShowForm((v) => !v)}>
              {showForm ? 'Close' : '+ New Interview'}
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

        {showForm && (
          <form onSubmit={createInterview} className="settings-card" style={{ marginBottom: 18 }}>
            <h2 className="section-label">Schedule Candidate Interview</h2>
            <div className="meet-form-grid">
              <label className="field">
                <span>Candidate Name</span>
                <input
                  type="text"
                  required
                  placeholder="e.g. Rahul Sharma"
                  value={form.candidate_name}
                  onChange={(e) => setForm({ ...form, candidate_name: e.target.value })}
                />
              </label>
              <label className="field">
                <span>Candidate Email</span>
                <input
                  type="email"
                  required
                  placeholder="candidate@example.com"
                  value={form.candidate_email}
                  onChange={(e) => setForm({ ...form, candidate_email: e.target.value })}
                />
              </label>
              <label className="field">
                <span>Role Title</span>
                <input
                  type="text"
                  required
                  placeholder="e.g. Senior Salesforce Developer"
                  value={form.role_title}
                  onChange={(e) => setForm({ ...form, role_title: e.target.value })}
                />
              </label>
              <label className="field">
                <span>Interviewer Name</span>
                <input
                  type="text"
                  value={form.interviewer_name}
                  onChange={(e) => setForm({ ...form, interviewer_name: e.target.value })}
                />
              </label>
              <label className="field">
                <span>Date &amp; Time</span>
                <input
                  type="datetime-local"
                  value={form.scheduled_at}
                  onChange={(e) => setForm({ ...form, scheduled_at: e.target.value })}
                />
              </label>
              <label className="field">
                <span>Meeting URL (optional — auto-created if blank)</span>
                <input
                  type="url"
                  placeholder="https://meet.google.com/xxx-xxxx-xxx"
                  value={form.meet_url}
                  onChange={(e) => setForm({ ...form, meet_url: e.target.value })}
                />
              </label>
            </div>
            <label className="field">
              <span>Hiring Manager Email (receives private scorecard)</span>
              <input
                type="email"
                placeholder="manager@company.com"
                value={form.manager_email}
                onChange={(e) => setForm({ ...form, manager_email: e.target.value })}
              />
            </label>
            <label className="field">
              <span>Job Description</span>
              <textarea
                rows={3}
                placeholder="Paste role responsibilities and required skills..."
                value={form.job_description}
                onChange={(e) => setForm({ ...form, job_description: e.target.value })}
              />
            </label>
            <div className="field">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, marginBottom: 4 }}>
                <span>Candidate Resume / Notes</span>
                <label
                  className="btn-secondary-sm"
                  style={{ cursor: 'pointer', display: 'inline-flex', alignItems: 'center', gap: 6 }}
                >
                  {busy === 'resume' ? 'Extracting...' : 'Upload Resume (PDF, DOCX, Image, Any File)'}
                  <input
                    type="file"
                    accept="*/*"
                    disabled={busy === 'resume'}
                    onChange={handleResumeUpload}
                    style={{ display: 'none' }}
                  />
                </label>
              </div>
              {resumeFileName && (
                <div style={{ fontSize: 12, color: '#059669', marginBottom: 4 }}>
                  Loaded: {resumeFileName}
                </div>
              )}
              {resumeError && (
                <div style={{ fontSize: 12, color: '#dc2626', marginBottom: 4 }}>
                  Upload error: {resumeError}
                </div>
              )}
              <textarea
                rows={4}
                placeholder="Upload any resume file above or paste candidate resume text here..."
                value={form.resume_text}
                onChange={(e) => setForm({ ...form, resume_text: e.target.value })}
              />
            </div>
            <div className="modal-foot">
              <button type="button" className="btn-ghost" onClick={() => setShowForm(false)}>
                Cancel
              </button>
              <button type="submit" className="btn-primary" disabled={busy === 'create'}>
                {busy === 'create' ? 'Creating...' : 'Create Interview'}
              </button>
            </div>
          </form>
        )}

        <div style={{ display: 'grid', gridTemplateColumns: 'minmax(260px, 340px) 1fr', gap: 16 }}>
          <div className="settings-card">
            <h2 className="section-label">Candidates ({interviews.length})</h2>
            {interviews.length === 0 ? (
              <p className="skill-desc">No interviews yet. Click <strong>+ New Interview</strong> to schedule one with Kriti.</p>
            ) : (
              <div style={{ display: 'grid', gap: 8 }}>
                {interviews.map((iv) => {
                  const active = selected?.id === iv.id;
                  return (
                    <button
                      key={iv.id}
                      type="button"
                      onClick={() => setSelected(iv)}
                      style={{
                        textAlign: 'left',
                        padding: 12,
                        borderRadius: 10,
                        border: active ? '1.5px solid #4f46e5' : '1px solid var(--border, #e2e8f0)',
                        background: active ? 'rgba(79,70,229,0.06)' : 'transparent',
                        cursor: 'pointer',
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                        <strong>{iv.candidate_name}</strong>
                        <span style={{ fontSize: 12, fontWeight: 700, color: '#4f46e5' }}>
                          {iv.overall_score != null ? `${Number(iv.overall_score).toFixed(1)}/10` : iv.status}
                        </span>
                      </div>
                      <div style={{ fontSize: 12, color: 'var(--text-muted, #64748b)', marginTop: 2 }}>
                        {iv.role_title} · {iv.interviewer_name || 'Kriti'}
                      </div>
                      {iv.recommendation && (
                        <div style={{ fontSize: 11, fontWeight: 600, marginTop: 4, color: '#059669' }}>
                          {iv.recommendation} · Integrity: {iv.integrity_score != null ? `${Number(iv.integrity_score).toFixed(1)}/10` : '—'}
                        </div>
                      )}
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          <div className="settings-card">
            {!selected ? (
              <p className="skill-desc">Select a candidate to inspect their scorecard, proctoring observations, and transcript.</p>
            ) : (
              <div style={{ display: 'grid', gap: 14 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 12, flexWrap: 'wrap' }}>
                  <div>
                    <h2 style={{ margin: 0 }}>{selected.candidate_name}</h2>
                    <div className="skill-desc">
                      {selected.role_title} · {selected.candidate_email} · Interviewer: <strong>{selected.interviewer_name || 'Kriti'}</strong>
                    </div>
                    {selected.meet_url && (
                      <div style={{ fontSize: 12, marginTop: 4 }}>
                        Meet:{' '}
                        <a href={selected.meet_url} target="_blank" rel="noreferrer">
                          {selected.meet_url}
                        </a>
                      </div>
                    )}
                  </div>
                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                    {selected.meet_url && selected.status !== 'cancelled' && (
                      <button
                        type="button"
                        className="btn-primary"
                        disabled={busy === `join-${selected.id}`}
                        onClick={() => joinAsKriti(selected)}
                      >
                        {busy === `join-${selected.id}` ? 'Joining...' : `Join as ${selected.interviewer_name || 'Kriti'}`}
                      </button>
                    )}
                    {selected.status !== 'cancelled' && (
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={busy === `cancel-${selected.id}`}
                        onClick={() => cancelInterview(selected)}
                      >
                        {busy === `cancel-${selected.id}` ? 'Ending...' : 'End / Cancel Meeting'}
                      </button>
                    )}
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={busy === `score-${selected.id}`}
                      onClick={() => scoreInterview(selected)}
                    >
                      {busy === `score-${selected.id}` ? 'Scoring...' : 'Generate Scorecard'}
                    </button>
                  </div>
                </div>

                <div className="kpi-grid">
                  <div className="kpi-card">
                    <div className="kpi-label">Overall Score</div>
                    <div className="kpi-value">
                      {selected.overall_score != null ? `${Number(selected.overall_score).toFixed(1)} / 10` : 'Pending'}
                    </div>
                  </div>
                  <div className="kpi-card">
                    <div className="kpi-label">Integrity &amp; Proctoring</div>
                    <div className="kpi-value">
                      {selected.integrity_score != null ? `${Number(selected.integrity_score).toFixed(1)} / 10` : 'Pending'}
                    </div>
                    <div className="kpi-sub">{integrityEvents.length} observation(s)</div>
                  </div>
                  <div className="kpi-card">
                    <div className="kpi-label">Recommendation</div>
                    <div className="kpi-value" style={{ fontSize: 18 }}>
                      {selected.recommendation || selected.status}
                    </div>
                  </div>
                </div>

                {sc.why_this_score && (
                  <div className="skill-item">
                    <div className="skill-name">Why This Score</div>
                    <p className="skill-desc" style={{ marginTop: 4 }}>{sc.why_this_score}</p>
                  </div>
                )}

                {skills.length > 0 && (
                  <div className="skill-item">
                    <div className="skill-name">Skill Breakdown</div>
                    <div style={{ display: 'grid', gap: 8, marginTop: 6 }}>
                      {skills.map((sk, idx) => (
                        <div key={idx} style={{ borderBottom: '1px solid var(--border, #e2e8f0)', paddingBottom: 6 }}>
                          <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                            <strong>{sk.name}</strong>
                            <strong>{sk.score} / 10</strong>
                          </div>
                          <div className="skill-desc">{sk.why}</div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                <div className="skill-item">
                  <div className="skill-name">Webcam &amp; Screen Proctoring Notes ({integrityEvents.length})</div>
                  {integrityEvents.length === 0 ? (
                    <p className="skill-desc" style={{ marginTop: 4 }}>No screen-switching or webcam integrity flags observed.</p>
                  ) : (
                    <ul style={{ margin: '6px 0 0 18px', fontSize: 13 }}>
                      {integrityEvents.map((ev, i) => (
                        <li key={i}>
                          <strong>[{ev.source} · {ev.severity}]</strong> {ev.type}: {ev.detail}{' '}
                          <span style={{ color: '#64748b', fontSize: 11 }}>({ev.ts})</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>

                {transcript.length > 0 && (
                  <div className="skill-item">
                    <div className="skill-name">Interview Transcript ({transcript.length} turns)</div>
                    <div style={{ maxHeight: 240, overflowY: 'auto', marginTop: 6, display: 'grid', gap: 6, fontSize: 12 }}>
                      {transcript.map((t, i) => (
                        <div key={i}>
                          <strong>{t.speaker}:</strong> {t.text}
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
