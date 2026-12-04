import React, { useEffect, useMemo, useState } from 'react';
import { apiFetch } from '../api';

export default function MeetingsView() {
  const [botStatus, setBotStatus] = useState({ status: 'idle' });
  const [activeBots, setActiveBots] = useState([]);
  const [scheduled, setScheduled] = useState([]);
  const [selectedMeeting, setSelectedMeeting] = useState(null);
  const [tasks, setTasks] = useState([]);
  const [meetingBrief, setMeetingBrief] = useState(null);
  const [briefLoading, setBriefLoading] = useState(false);
  const [listFilter, setListFilter] = useState('all'); // 'all' | 'recent' | 'upcoming'

  // Forms
  const [meetingUrl, setMeetingUrl] = useState('');
  const [followTitle, setFollowTitle] = useState('');
  const [followUrl, setFollowUrl] = useState('');
  const [followTime, setFollowTime] = useState('');
  const [showFollowForm, setShowFollowForm] = useState(false);

  const [busy, setBusy] = useState('');
  const [notice, setNotice] = useState('');

  const isUpcoming = (m) => {
    if (!m?.start_at) return false;
    const t = new Date(m.start_at).getTime();
    return Number.isFinite(t) && t > Date.now();
  };

  const loadMeetingBrief = async (meeting, refresh = false) => {
    if (!meeting?.id) {
      setMeetingBrief(null);
      return;
    }
    setBriefLoading(true);
    try {
      const qs = refresh ? '?refresh=true' : '';
      const res = await apiFetch(`/api/meetings/${meeting.id}/summary${qs}`);
      setMeetingBrief(res);
    } catch (err) {
      setMeetingBrief(null);
      setNotice(`Could not load meeting brief: ${err.message}`);
    } finally {
      setBriefLoading(false);
    }
  };

  const load = async () => {
    const [stRes, calRes, taskRes] = await Promise.allSettled([
      apiFetch('/api/meetings/status'),
      apiFetch('/api/org/calendar'),
      apiFetch('/api/tasks'),
    ]);

    if (stRes.status === 'fulfilled') {
      setBotStatus(stRes.value?.bot || { status: 'idle' });
      setActiveBots(Array.isArray(stRes.value?.bots) ? stRes.value.bots : []);
    }
    if (calRes.status === 'fulfilled') {
      const list = calRes.value?.meetings || [];
      setScheduled(list);
      if (list.length && !selectedMeeting) {
        // Prefer the most recent completed/joined meeting so the user sees a real brief immediately
        const preferred = list.find((m) => m.joined || !isUpcoming(m)) || list[0];
        setSelectedMeeting(preferred);
      }
    }
    if (taskRes.status === 'fulfilled') {
      setTasks(taskRes.value?.tasks || []);
    }
  };

  useEffect(() => {
    load();
  }, []);

  useEffect(() => {
    if (selectedMeeting?.id) {
      loadMeetingBrief(selectedMeeting, false);
    }
  }, [selectedMeeting?.id]);

  const syncCalendarNow = async () => {
    setBusy('sync');
    setNotice('');
    try {
      const res = await apiFetch('/api/org/calendar/sync', { method: 'POST' });
      await load();
      setNotice(
        res?.ok
          ? `Calendar synced (${res.synced ?? 0} event(s) checked).`
          : res?.error || 'Calendar sync complete.'
      );
    } catch (err) {
      setNotice(`Calendar sync failed: ${err.message}`);
    } finally {
      setBusy('');
    }
  };

  const joinMeeting = async (e) => {
    e.preventDefault();
    if (!meetingUrl.trim()) return;
    setBusy('join');
    setNotice('');
    try {
      await apiFetch('/api/meetings/join', {
        method: 'POST',
        body: JSON.stringify({ meet_url: meetingUrl.trim() }),
      });
      setNotice('Alex is joining the meeting.');
      setMeetingUrl('');
      await load();
    } catch (err) {
      setNotice(`Join failed: ${err.message}`);
    } finally {
      setBusy('');
    }
  };

  const leaveMeeting = async (botId = '') => {
    setBusy('leave');
    setNotice('');
    try {
      const qs = botId ? `?bot_id=${encodeURIComponent(botId)}` : '';
      await apiFetch(`/api/meetings/leave${qs}`, { method: 'POST' });
      setNotice('Alex left the meeting.');
      await load();
    } catch (err) {
      setNotice(`Leave failed: ${err.message}`);
    } finally {
      setBusy('');
    }
  };

  const generateSummaryAndActions = async () => {
    setBusy('extract');
    setNotice('');
    try {
      await apiFetch('/api/meetings/extract-tasks', { method: 'POST' });
      if (selectedMeeting?.id) {
        await loadMeetingBrief(selectedMeeting, true);
      }
      setNotice('Meeting brief and action items refreshed.');
      await load();
    } catch (err) {
      setNotice(`Could not generate summary: ${err.message}`);
    } finally {
      setBusy('');
    }
  };

  const completeTask = async (task) => {
    if (!task || task.status === 'pending_approval') {
      setNotice('Pending Salesforce plans must be approved in Tasks.');
      return;
    }
    try {
      await apiFetch(`/api/tasks/${task.id}/act`, {
        method: 'POST',
        body: JSON.stringify({ approved: true }),
      });
      await load();
    } catch (err) {
      setNotice(`Could not update action item: ${err.message}`);
    }
  };

  const scheduleFollowUp = async (e) => {
    e.preventDefault();
    if (!followTitle.trim() || !followUrl.trim() || !followTime.trim()) return;
    setBusy('followup');
    setNotice('');
    try {
      await apiFetch('/api/org/calendar/schedule', {
        method: 'POST',
        body: JSON.stringify({
          title: followTitle.trim(),
          meet_url: followUrl.trim(),
          start_at: new Date(followTime).toISOString(),
        }),
      });
      setFollowTitle('');
      setFollowUrl('');
      setFollowTime('');
      setShowFollowForm(false);
      setNotice('Follow-up meeting scheduled.');
      await load();
    } catch (err) {
      setNotice(`Schedule failed: ${err.message}`);
    } finally {
      setBusy('');
    }
  };

  const visibleMeetings = useMemo(() => {
    if (listFilter === 'recent') return scheduled.filter((m) => m.joined || !isUpcoming(m));
    if (listFilter === 'upcoming') return scheduled.filter((m) => isUpcoming(m));
    return scheduled;
  }, [scheduled, listFilter]);

  const openTasks = useMemo(
    () => tasks.filter((t) => t.status !== 'done' && t.status !== 'completed' && t.status !== 'cancelled').slice(0, 6),
    [tasks]
  );

  return (
    <div className="page-scroll">
      <div className="page-inner">
        <div className="page-head">
          <div>
            <h1 className="page-title">Meetings</h1>
            <p className="page-sub">
              Click any meeting to view its Agenda, Summary, Discussion (who said what), and Conclusion.
            </p>
          </div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <button type="button" className="btn-secondary" disabled={busy === 'sync'} onClick={syncCalendarNow}>
              {busy === 'sync' ? 'Syncing...' : 'Sync Calendar'}
            </button>
            <button type="button" className="btn-secondary" disabled={busy === 'extract'} onClick={generateSummaryAndActions}>
              {busy === 'extract' ? 'Generating...' : 'Extract Tasks'}
            </button>
            <button type="button" className="btn-primary" onClick={() => setShowFollowForm((v) => !v)}>
              {showFollowForm ? 'Close' : '+ Schedule'}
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

        {/* Quick Join Bar */}
        <form onSubmit={joinMeeting} className="meet-join-bar">
          <input
            type="url"
            required
            className="search-input"
            placeholder="Paste Google Meet, Zoom, or Teams link for Alex to join..."
            value={meetingUrl}
            onChange={(e) => setMeetingUrl(e.target.value)}
          />
          <button type="submit" className="btn-primary" disabled={busy === 'join'}>
            {busy === 'join' ? 'Joining...' : 'Join Meeting'}
          </button>
          {botStatus.status && botStatus.status !== 'idle' && (
            <button type="button" className="btn-secondary" disabled={busy === 'leave'} onClick={() => leaveMeeting('')}>
              Leave
            </button>
          )}
        </form>

        {activeBots.length > 1 && (
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 12 }}>
            {activeBots.map((b) => (
              <div
                key={b.bot_id || b.meet_url}
                style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '6px 10px', borderRadius: 8, border: '1px solid #cbd5e1', fontSize: 12 }}
              >
                <span>Live: {b.meet_url}</span>
                <button type="button" className="btn-secondary-sm" disabled={busy === 'leave'} onClick={() => leaveMeeting(b.bot_id || '')}>
                  Leave
                </button>
              </div>
            ))}
          </div>
        )}

        {showFollowForm && (
          <form onSubmit={scheduleFollowUp} className="settings-card">
            <h2 className="section-label">Schedule Meeting</h2>
            <div className="meet-form-grid">
              <label className="field">
                <span>Meeting Title</span>
                <input
                  type="text"
                  required
                  placeholder="e.g. Salesforce Integration Review"
                  value={followTitle}
                  onChange={(e) => setFollowTitle(e.target.value)}
                />
              </label>
              <label className="field">
                <span>Date &amp; Time</span>
                <input
                  type="datetime-local"
                  required
                  value={followTime}
                  onChange={(e) => setFollowTime(e.target.value)}
                />
              </label>
            </div>
            <label className="field">
              <span>Meeting Link</span>
              <input
                type="url"
                required
                placeholder="https://meet.google.com/xxx-xxxx-xxx"
                value={followUrl}
                onChange={(e) => setFollowUrl(e.target.value)}
              />
            </label>
            <div className="modal-foot">
              <button type="button" className="btn-ghost" onClick={() => setShowFollowForm(false)}>
                Cancel
              </button>
              <button type="submit" className="btn-primary" disabled={busy === 'followup'}>
                {busy === 'followup' ? 'Scheduling...' : 'Save Meeting'}
              </button>
            </div>
          </form>
        )}

        {/* Clean 2-Column Layout: Left = Clickable Meetings List, Right = Agenda / Summary / Discussion / Conclusion */}
        <div style={{ display: 'grid', gridTemplateColumns: 'minmax(240px, 300px) 1fr', gap: '16px', alignItems: 'start' }}>
          {/* Left Column: Meetings List */}
          <div className="settings-card" style={{ padding: '12px', margin: 0 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '10px' }}>
              <strong style={{ fontSize: '13px', color: '#0f172a' }}>Meetings ({visibleMeetings.length})</strong>
              <div style={{ display: 'flex', gap: '4px' }}>
                {['all', 'recent', 'upcoming'].map((k) => (
                  <button
                    key={k}
                    type="button"
                    onClick={() => setListFilter(k)}
                    style={{
                      fontSize: '11px',
                      padding: '2px 7px',
                      borderRadius: '6px',
                      border: '1px solid #cbd5e1',
                      background: listFilter === k ? '#2563eb' : '#ffffff',
                      color: listFilter === k ? '#ffffff' : '#334155',
                      cursor: 'pointer',
                    }}
                  >
                    {k === 'all' ? 'All' : k === 'recent' ? 'Recent' : 'Upcoming'}
                  </button>
                ))}
              </div>
            </div>

            {visibleMeetings.length === 0 ? (
              <p className="skill-desc" style={{ margin: 0 }}>No meetings found.</p>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', maxHeight: '560px', overflowY: 'auto' }}>
                {visibleMeetings.map((m) => {
                  const active = selectedMeeting?.id === m.id;
                  const future = isUpcoming(m);
                  return (
                    <button
                      key={m.id || m.uid}
                      type="button"
                      onClick={() => setSelectedMeeting(m)}
                      style={{
                        textAlign: 'left',
                        padding: '10px 12px',
                        borderRadius: '8px',
                        border: `1px solid ${active ? '#2563eb' : '#e2e8f0'}`,
                        background: active ? '#eff6ff' : '#ffffff',
                        cursor: 'pointer',
                      }}
                    >
                      <div style={{ fontSize: '13px', fontWeight: 600, color: '#0f172a', marginBottom: '3px' }}>
                        {m.title || 'Scheduled Meeting'}
                      </div>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '11px', color: '#64748b' }}>
                        <span>{m.start_at ? new Date(m.start_at).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : ''}</span>
                        <span style={{ color: future ? '#2563eb' : '#15803d', fontWeight: 600 }}>
                          {m.joined ? 'Captured' : future ? 'Upcoming' : 'Past'}
                        </span>
                      </div>
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          {/* Right Column: Selected Meeting Brief (Agenda, Summary, Discussion, Conclusion, Action Items) */}
          <div className="meet-brief-card" style={{ margin: 0 }}>
            <div className="meet-brief-head">
              <div>
                <h2 className="meet-title" style={{ marginBottom: 4 }}>
                  {selectedMeeting?.title || 'Select a Meeting'}
                </h2>
                <div className="meet-meta-row">
                  {selectedMeeting?.start_at && <span>{new Date(selectedMeeting.start_at).toLocaleString()}</span>}
                  {selectedMeeting?.meet_url && (
                    <a href={selectedMeeting.meet_url} target="_blank" rel="noreferrer" className="msg-link">
                      Open meeting link
                    </a>
                  )}
                </div>
              </div>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                <span className={`status-pill status-${botStatus.status && botStatus.status !== 'idle' ? 'ok' : 'idle'}`}>
                  Bot: {botStatus.status || 'Standby'}
                </span>
                {selectedMeeting?.id && (
                  <button
                    type="button"
                    className="btn-secondary-sm"
                    disabled={briefLoading}
                    onClick={() => loadMeetingBrief(selectedMeeting, true)}
                  >
                    {briefLoading ? 'Analyzing...' : 'Refresh Brief'}
                  </button>
                )}
              </div>
            </div>

            {briefLoading ? (
              <div style={{ padding: '20px 0', color: '#64748b', fontSize: '13px' }}>
                Loading Agenda, Summary, Discussion, and Conclusion...
              </div>
            ) : meetingBrief ? (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '12px', marginTop: '12px' }}>
                {/* 1. Summary */}
                <div style={{ padding: '12px 14px', background: '#f8fafc', border: '1px solid #e2e8f0', borderRadius: '8px' }}>
                  <div style={{ fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', color: '#475569', marginBottom: '5px' }}>
                    Summary
                  </div>
                  <p style={{ margin: 0, fontSize: '13.5px', color: '#0f172a', lineHeight: 1.55 }}>
                    {meetingBrief.summary}
                  </p>
                </div>

                {/* 2. Agenda */}
                {Array.isArray(meetingBrief.agenda) && meetingBrief.agenda.length > 0 && (
                  <div style={{ padding: '12px 14px', background: '#f8fafc', border: '1px solid #e2e8f0', borderRadius: '8px' }}>
                    <div style={{ fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', color: '#1d4ed8', marginBottom: '5px' }}>
                      Agenda
                    </div>
                    <ol style={{ margin: 0, paddingLeft: '18px', fontSize: '13px', color: '#0f172a', lineHeight: 1.55 }}>
                      {meetingBrief.agenda.map((item, idx) => (
                        <li key={idx}>{item}</li>
                      ))}
                    </ol>
                  </div>
                )}

                {/* 3. Discussion (Participants — What Each Said) */}
                <div style={{ padding: '12px 14px', background: '#f8fafc', border: '1px solid #e2e8f0', borderRadius: '8px' }}>
                  <div style={{ fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', color: '#7c3aed', marginBottom: '6px' }}>
                    Discussion — What Participants Said {meetingBrief.message_count ? `(${meetingBrief.message_count} turns)` : ''}
                  </div>
                  {Array.isArray(meetingBrief.participants) && meetingBrief.participants.length > 0 ? (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                      {meetingBrief.participants.map((p, idx) => (
                        <div key={idx} style={{ padding: '9px 11px', background: '#ffffff', border: '1px solid #e2e8f0', borderRadius: '6px', fontSize: '13px', lineHeight: 1.5 }}>
                          <strong style={{ color: '#0f172a' }}>{p.name}:</strong>{' '}
                          <span style={{ color: '#334155' }}>{p.said}</span>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <p className="skill-desc" style={{ margin: 0 }}>
                      No participant speech recorded for this meeting yet.
                    </p>
                  )}
                </div>

                {/* 4. Conclusion */}
                <div style={{ padding: '12px 14px', background: '#f0fdf4', border: '1px solid #bbf7d0', borderRadius: '8px' }}>
                  <div style={{ fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', color: '#15803d', marginBottom: '5px' }}>
                    Conclusion &amp; Decisions
                  </div>
                  <p style={{ margin: 0, fontSize: '13.5px', color: '#0f172a', lineHeight: 1.55 }}>
                    {meetingBrief.conclusion || 'No conclusion recorded yet.'}
                  </p>
                </div>

                {/* 5. Compact Action Items */}
                {openTasks.length > 0 && (
                  <div style={{ padding: '12px 14px', background: '#ffffff', border: '1px solid #e2e8f0', borderRadius: '8px' }}>
                    <div style={{ fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', color: '#475569', marginBottom: '8px' }}>
                      Action Items ({openTasks.length})
                    </div>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
                      {openTasks.map((t) => (
                        <div key={t.id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px', fontSize: '13px' }}>
                          <span style={{ color: '#0f172a' }}>{t.title}</span>
                          {t.status === 'pending_approval' ? (
                            <span className="status-pill status-idle">Approve in Tasks</span>
                          ) : (
                            <button type="button" className="btn-secondary-sm" onClick={() => completeTask(t)}>
                              Mark done
                            </button>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            ) : (
              <p className="skill-desc" style={{ marginTop: 12 }}>
                Select a meeting on the left to view its Summary, Agenda, Discussion, and Conclusion.
              </p>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
