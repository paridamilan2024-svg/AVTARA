import React, { useEffect, useState } from 'react';
import { apiFetch, clearSession, getToken } from './api';
import {
  BrandLogo,
  IconAgents,
  IconChart,
  IconChat,
  IconHistory,
  IconPlug,
  IconPlus,
  IconSettings,
  IconShield,
  IconSidebar,
  IconTask,
  IconVideo,
} from './components/Logos';
import ChatView from './components/ChatView';
import ChatHistoryView from './components/ChatHistoryView';
import AgentsView from './components/AgentsView';
import ConnectorsView from './components/ConnectorsView';
import ApprovalsView from './components/ApprovalsView';
import DashboardsView from './components/DashboardsView';
import MeetingsView from './components/MeetingsView';
import InterviewsView from './components/InterviewsView';
import TasksView from './components/TasksView';
import SettingsView from './components/SettingsView';
import LoginView from './components/LoginView';

function initialTabFromPath() {
  const p = window.location.pathname.toLowerCase();
  if (p.startsWith('/agents')) return 'agents';
  if (p.startsWith('/history')) return 'history';
  if (p.startsWith('/connectors')) return 'connectors';
  if (p.startsWith('/dashboards')) return 'dashboards';
  if (p.startsWith('/meetings')) return 'meetings';
  if (p.startsWith('/interviews')) return 'interviews';
  if (p.startsWith('/tasks')) return 'tasks';
  if (p.startsWith('/settings')) return 'settings';
  if (p.startsWith('/approvals')) return 'approvals';
  return 'chat';
}

export default function App() {
  const [authed, setAuthed] = useState(Boolean(getToken()));
  const [user, setUser] = useState({
    email: localStorage.getItem('avtara_user_email') || '',
    role: 'member',
  });
  const [tab, setTab] = useState(initialTabFromPath);
  const [sidebarOpen, setSidebarOpen] = useState(window.innerWidth >= 860);
  const [modelName, setModelName] = useState('AVTARA');
  const [pendingApprovals, setPendingApprovals] = useState(0);

  const [activeThreadId, setActiveThreadId] = useState(() => {
    return localStorage.getItem('avtara_active_thread_id') || `t-${Date.now()}`;
  });

  const [messages, setMessages] = useState(() => {
    try {
      return JSON.parse(localStorage.getItem('avtara_active_messages') || '[]');
    } catch {
      return [];
    }
  });

  const [recentThreads, setRecentThreads] = useState(() => {
    try {
      return JSON.parse(localStorage.getItem('avtara_recent_threads') || '[]');
    } catch {
      return [];
    }
  });

  // Auto-persist active thread + sync into Chat History in real time
  useEffect(() => {
    try {
      localStorage.setItem('avtara_active_thread_id', activeThreadId);
      localStorage.setItem('avtara_active_messages', JSON.stringify(messages.slice(-100)));
      if (messages.length > 0) {
        const firstUser = messages.find((m) => m.role === 'user');
        const title = (firstUser?.content || 'Conversation').slice(0, 56);
        setRecentThreads((prev) => {
          const others = prev.filter((t) => t.id !== activeThreadId);
          const next = [
            {
              id: activeThreadId,
              title,
              updatedAt: new Date().toISOString(),
              messages: messages.slice(-100),
            },
            ...others,
          ].slice(0, 30);
          localStorage.setItem('avtara_recent_threads', JSON.stringify(next));
          return next;
        });
      }
    } catch {
      // ignore storage quota errors
    }
  }, [messages, activeThreadId]);

  useEffect(() => {
    const onPop = () => setTab(initialTabFromPath());
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);

  useEffect(() => {
    if (!authed) return;
    apiFetch('/api/auth/me', { headers: { 'X-Org-Id': '' } })
      .then((me) => {
        if (me?.org_id && localStorage.getItem('avtara_org_id') !== me.org_id) {
          localStorage.setItem('avtara_org_id', me.org_id);
        }
        if (me?.email) setUser({ email: me.email, role: me.role || 'member', org_id: me.org_id || '' });
      })
      .catch((err) => {
        if (err.status === 401 || err.status === 403) {
          clearSession();
          setAuthed(false);
        }
      });

    apiFetch('/api/org/ai-config')
      .then((cfg) => {
        if (cfg?.model) setModelName(cfg.model);
      })
      .catch(() => {});

    apiFetch('/api/org/enterprise/approvals')
      .then((res) => {
        const list = res?.approvals || [];
        setPendingApprovals(list.filter((a) => a.status === 'pending').length);
      })
      .catch(() => {});
  }, [authed]);

  const navigate = (nextTab) => {
    setTab(nextTab);
    const pathMap = {
      chat: '/',
      history: '/history',
      agents: '/agents',
      connectors: '/connectors',
      dashboards: '/dashboards',
      meetings: '/meetings',
      tasks: '/tasks',
      approvals: '/approvals',
      settings: '/settings',
    };
    const nextPath = pathMap[nextTab] || '/';
    if (window.location.pathname !== nextPath) {
      window.history.pushState({}, '', nextPath);
    }
    if (window.innerWidth < 860) setSidebarOpen(false);
  };

  const handleNewChat = () => {
    const freshId = `t-${Date.now()}`;
    setActiveThreadId(freshId);
    localStorage.setItem('avtara_active_thread_id', freshId);
    localStorage.removeItem('avtara_active_messages');
    setMessages([]);
    navigate('chat');
  };

  const openThread = (thread) => {
    setActiveThreadId(thread.id);
    setMessages(thread.messages || []);
    navigate('chat');
  };

  const deleteThread = (threadId) => {
    setRecentThreads((prev) => {
      const next = prev.filter((t) => t.id !== threadId);
      localStorage.setItem('avtara_recent_threads', JSON.stringify(next));
      return next;
    });
    if (threadId === activeThreadId) {
      const freshId = `t-${Date.now()}`;
      setActiveThreadId(freshId);
      localStorage.removeItem('avtara_active_messages');
      setMessages([]);
    }
  };

  const clearAllHistory = () => {
    setRecentThreads([]);
    localStorage.removeItem('avtara_recent_threads');
    localStorage.removeItem('avtara_active_messages');
    setActiveThreadId(`t-${Date.now()}`);
    setMessages([]);
  };

  const handleSignOut = () => {
    clearSession();
    localStorage.removeItem('avtara_active_messages');
    setMessages([]);
    setAuthed(false);
  };

  if (!authed) {
    return (
      <LoginView
        onAuthenticated={(u) => {
          setUser(u);
          setAuthed(true);
        }}
      />
    );
  }

  const initial = (user.email || 'A')[0].toUpperCase();

  return (
    <div className="app-shell">
      {sidebarOpen && (
        <div
          className="mobile-backdrop"
          onClick={() => setSidebarOpen(false)}
          aria-hidden="true"
        />
      )}

      <aside className={`sidebar ${sidebarOpen ? 'sidebar-open' : 'sidebar-closed'}`}>
        <div className="sb-header">
          <button type="button" className="brand-btn" onClick={() => navigate('chat')}>
            <BrandLogo size={24} />
            <span className="brand-text">AVTARA</span>
          </button>
          <button
            type="button"
            className="icon-btn"
            onClick={() => setSidebarOpen(false)}
            aria-label="Close sidebar"
          >
            <IconSidebar size={18} />
          </button>
        </div>

        <button type="button" className="new-chat-btn" onClick={handleNewChat}>
          <IconPlus size={16} />
          <span>New chat</span>
        </button>

        <nav className="sb-nav">
          <button
            type="button"
            className={`nav-item ${tab === 'chat' ? 'nav-item-active' : ''}`}
            onClick={() => navigate('chat')}
          >
            <IconChat size={16} />
            <span>Chat</span>
          </button>
          <button
            type="button"
            className={`nav-item ${tab === 'history' ? 'nav-item-active' : ''}`}
            onClick={() => navigate('history')}
          >
            <IconHistory size={16} />
            <span>Chat History</span>
            {recentThreads.length > 0 && (
              <span className="source-tag" style={{ marginLeft: 'auto' }}>
                {recentThreads.length}
              </span>
            )}
          </button>
          <button
            type="button"
            className={`nav-item ${tab === 'agents' ? 'nav-item-active' : ''}`}
            onClick={() => navigate('agents')}
          >
            <IconAgents size={16} />
            <span>Agents</span>
          </button>
          <button
            type="button"
            className={`nav-item ${tab === 'connectors' ? 'nav-item-active' : ''}`}
            onClick={() => navigate('connectors')}
          >
            <IconPlug size={16} />
            <span>Connectors</span>
          </button>
          <button
            type="button"
            className={`nav-item ${tab === 'dashboards' ? 'nav-item-active' : ''}`}
            onClick={() => navigate('dashboards')}
          >
            <IconChart size={16} />
            <span>Dashboards</span>
          </button>
          <button
            type="button"
            className={`nav-item ${tab === 'meetings' ? 'nav-item-active' : ''}`}
            onClick={() => navigate('meetings')}
          >
            <IconVideo size={16} />
            <span>Meetings</span>
          </button>
          <button
            type="button"
            className={`nav-item ${tab === 'interviews' ? 'nav-item-active' : ''}`}
            onClick={() => navigate('interviews')}
          >
            <IconAgents size={16} />
            <span>Interviews</span>
          </button>
          <button
            type="button"
            className={`nav-item ${tab === 'tasks' ? 'nav-item-active' : ''}`}
            onClick={() => navigate('tasks')}
          >
            <IconTask size={16} />
            <span>Tasks</span>
          </button>
          <button
            type="button"
            className={`nav-item ${tab === 'approvals' ? 'nav-item-active' : ''}`}
            onClick={() => navigate('approvals')}
          >
            <IconShield size={16} />
            <span>Approvals</span>
            {pendingApprovals > 0 && <span className="nav-badge">{pendingApprovals}</span>}
          </button>
          <button
            type="button"
            className={`nav-item ${tab === 'settings' ? 'nav-item-active' : ''}`}
            onClick={() => navigate('settings')}
          >
            <IconSettings size={16} />
            <span>Settings</span>
          </button>
        </nav>

        {recentThreads.length > 0 && (
          <div className="sb-history">
            <div className="sb-section-title">Recent</div>
            {recentThreads.slice(0, 8).map((t) => (
              <button
                key={t.id}
                type="button"
                className="history-item"
                onClick={() => openThread(t)}
              >
                {t.title}
              </button>
            ))}
          </div>
        )}

        <div className="sb-footer">
          <div className="profile-row">
            <div className="profile-initial">{initial}</div>
            <div className="profile-info">
              <div className="profile-email">{user.email || 'Workspace User'}</div>
              <div className="profile-role">{user.role}</div>
            </div>
          </div>
          <button type="button" className="signout-btn" onClick={handleSignOut}>
            Sign out
          </button>
        </div>
      </aside>

      <div className="main-col">
        <header className="topbar">
          <div className="topbar-left">
            {!sidebarOpen && (
              <button
                type="button"
                className="icon-btn"
                onClick={() => setSidebarOpen(true)}
                aria-label="Open sidebar"
              >
                <IconSidebar size={18} />
              </button>
            )}
            <button
              type="button"
              className="model-selector"
              onClick={() => navigate('settings')}
              title="Change AI model"
            >
              <span className="model-dot" />
              <span>AVTARA</span>
              <span className="model-sub">{modelName}</span>
            </button>
          </div>
          <div className="topbar-right">
            {tab !== 'connectors' && (
              <button
                type="button"
                className="btn-ghost"
                onClick={() => navigate('connectors')}
              >
                Connectors
              </button>
            )}
          </div>
        </header>

        <main className="main-content">
          {tab === 'chat' && (
            <ChatView
              messages={messages}
              setMessages={setMessages}
              onOpenConnectors={() => navigate('connectors')}
              onOpenDashboards={() => navigate('dashboards')}
            />
          )}
          {tab === 'history' && (
            <ChatHistoryView
              threads={recentThreads}
              activeThreadId={activeThreadId}
              onOpenThread={openThread}
              onDeleteThread={deleteThread}
              onClearAll={clearAllHistory}
              onStartNewChat={handleNewChat}
            />
          )}
          {tab === 'agents' && (
            <AgentsView
              userEmail={user.email}
              onOpenDashboards={() => navigate('dashboards')}
            />
          )}
          {tab === 'connectors' && <ConnectorsView />}
          {tab === 'dashboards' && <DashboardsView />}
          {tab === 'meetings' && <MeetingsView />}
          {tab === 'interviews' && <InterviewsView userEmail={user.email} />}
          {tab === 'tasks' && <TasksView />}
          {tab === 'approvals' && <ApprovalsView onCountChange={setPendingApprovals} />}
          {tab === 'settings' && <SettingsView onModelUpdated={setModelName} />}
        </main>
      </div>
    </div>
  );
}
