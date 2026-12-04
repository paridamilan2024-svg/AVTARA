import React, { useEffect, useMemo, useState } from 'react';
import { apiFetch } from '../api';
import { IconChat } from './Logos';

export default function ChatHistoryView({
  threads = [],
  activeThreadId,
  onOpenThread,
  onDeleteThread,
  onClearAll,
  onStartNewChat,
}) {
  const [search, setSearch] = useState('');
  const [serverLogs, setServerLogs] = useState([]);
  const [showServerLogs, setShowServerLogs] = useState(false);

  useEffect(() => {
    apiFetch('/api/meetings/messages')
      .then((res) => {
        const all = res?.messages || [];
        const chats = all.filter((m) => (m.channel || 'chat') === 'chat');
        setServerLogs(chats);
      })
      .catch(() => {});
  }, []);

  const filteredThreads = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return threads;
    return threads.filter(
      (t) =>
        (t.title || '').toLowerCase().includes(q) ||
        (t.messages || []).some((m) => (m.content || '').toLowerCase().includes(q))
    );
  }, [threads, search]);

  return (
    <div className="page-scroll">
      <div className="page-inner">
        <div className="page-head">
          <div>
            <h1 className="page-title">Chat History</h1>
            <p className="page-sub">
              Search, resume, or manage your saved conversations with Alex.
            </p>
          </div>
          <div className="page-actions">
            {threads.length > 0 && (
              <button type="button" className="btn-ghost" onClick={onClearAll}>
                Clear all
              </button>
            )}
            <button type="button" className="btn-primary" onClick={onStartNewChat}>
              + New chat
            </button>
          </div>
        </div>

        <div className="search-row">
          <input
            type="text"
            className="search-input"
            placeholder="Search conversations or messages..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>

        {filteredThreads.length === 0 ? (
          <div className="empty-card">
            {search.trim()
              ? 'No conversations match your search.'
              : 'No saved conversations yet. Start chatting with Alex and your threads will appear here automatically.'}
          </div>
        ) : (
          <div className="registry-list">
            {filteredThreads.map((t) => {
              const msgs = t.messages || [];
              const lastMsg = msgs[msgs.length - 1];
              const preview = (lastMsg?.content || '').replace(/\s+/g, ' ').trim().slice(0, 140);
              const isCurrent = activeThreadId && t.id === activeThreadId;
              const timeStr = t.updatedAt
                ? new Date(t.updatedAt).toLocaleString()
                : '';

              return (
                <div key={t.id} className="registry-card">
                  <div
                    className="registry-left"
                    style={{ cursor: 'pointer' }}
                    onClick={() => onOpenThread(t)}
                  >
                    <div className="conn-logo conn-logo-api" style={{ width: 36, height: 36 }}>
                      <IconChat size={17} />
                    </div>
                    <div className="registry-body">
                      <div className="skill-head">
                        <strong className="conn-name">{t.title || 'Conversation'}</strong>
                        {isCurrent && <span className="status-pill status-ok">Active</span>}
                        <span className="source-tag">
                          {msgs.length} message{msgs.length === 1 ? '' : 's'}
                          {timeStr ? ` · ${timeStr}` : ''}
                        </span>
                      </div>
                      {preview && <p className="skill-desc">{preview}</p>}
                    </div>
                  </div>
                  <div className="conn-card-actions">
                    <button
                      type="button"
                      className="btn-secondary-sm"
                      onClick={() => onOpenThread(t)}
                    >
                      Open
                    </button>
                    <button
                      type="button"
                      className="btn-ghost"
                      onClick={() => onDeleteThread(t.id)}
                    >
                      Delete
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {serverLogs.length > 0 && (
          <div style={{ marginTop: 24 }}>
            <div className="transcript-toggle-wrap" style={{ justifyContent: 'flex-start' }}>
              <button
                type="button"
                className="btn-ghost"
                onClick={() => setShowServerLogs((v) => !v)}
              >
                {showServerLogs
                  ? 'Hide workspace chat log'
                  : `Show workspace server chat log (${serverLogs.length})`}
              </button>
            </div>
            {showServerLogs && (
              <div className="registry-list" style={{ marginTop: 10 }}>
                {serverLogs.slice(0, 40).map((m, idx) => (
                  <div key={m.id || idx} className="registry-card">
                    <div className="registry-body">
                      <div className="skill-head">
                        <code className="skill-name">{m.speaker || m.sender || 'User'}</code>
                        {m.created_at && (
                          <span className="source-tag">
                            {new Date(m.created_at).toLocaleString()}
                          </span>
                        )}
                      </div>
                      <p className="skill-desc">{m.text || m.content || ''}</p>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
