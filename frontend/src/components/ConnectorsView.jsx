import React, { useEffect, useMemo, useState } from 'react';
import { apiFetch } from '../api';
import { ConnectorLogo, IconPlus } from './Logos';

const BUILTIN_CONNECTOR_META = [
  {
    key: 'salesforce',
    name: 'Salesforce',
    category: 'CRM & Pipeline',
    summary: 'Read customer accounts, opportunities, and leads, or propose CRM updates with approval.',
    skills: [
      {
        name: 'find_customer',
        mode: 'read',
        description: 'Search accounts, contacts, and open opportunities by customer name or email.',
      },
      {
        name: 'pipeline_summary',
        mode: 'read',
        description: 'Aggregate deals by stage, owner, or industry for instant reporting.',
      },
      {
        name: 'propose_crm_update',
        mode: 'write',
        description: 'Prepare a task or record change for admin approval before writing to Salesforce.',
      },
    ],
  },
  {
    key: 'uniware',
    name: 'Uniware',
    category: 'Warehouse & Fulfillment',
    summary: 'Track warehouse order processing, dispatch status, shipping labels, and inventory counts.',
    skills: [
      {
        name: 'get_order_status',
        mode: 'read',
        description: 'Look up live warehouse fulfillment, packing, and dispatch status for an order ID.',
      },
      {
        name: 'propose_order_update',
        mode: 'write',
        description: 'Queue an order hold, cancellation, or warehouse note pending admin approval.',
      },
    ],
  },
  {
    key: 'sap',
    name: 'SAP',
    category: 'ERP & Finance',
    summary: 'Verify delivery documents, invoice numbers, payment status, and financial postings.',
    skills: [
      {
        name: 'get_invoice_status',
        mode: 'read',
        description: 'Check whether an order has been billed, invoice total, and payment reconciliation status.',
      },
      {
        name: 'propose_erp_write',
        mode: 'write',
        description: 'Draft an ERP financial or delivery update gated by human approval.',
      },
    ],
  },
  {
    key: 'website',
    name: 'Company API',
    category: 'Custom REST / OpenAPI',
    summary: 'Connect your internal website, support desk, or custom REST API for live lookups.',
    skills: [
      {
        name: 'get_support_case',
        mode: 'read',
        description: 'Retrieve customer support tickets, order notes, or portal status from your API.',
      },
      {
        name: 'custom_rest_action',
        mode: 'write',
        description: 'Execute allow-listed endpoints imported from your company OpenAPI specification.',
      },
    ],
  },
  {
    key: 'calendar',
    name: 'Google Calendar',
    category: 'Scheduling & Meetings',
    summary: 'Schedule meetings, check availability, and send calendar invitations automatically.',
    skills: [
      {
        name: 'schedule_meeting',
        mode: 'write',
        description: 'Create calendar events with title, time, and attendees on your connected calendar.',
      },
      {
        name: 'sync_calendar',
        mode: 'read',
        description: 'Read upcoming meetings so Alex can prepare briefs and join calls on time.',
      },
    ],
  },
  {
    key: 'hubspot',
    name: 'HubSpot CRM',
    category: 'CRM & Pipeline',
    summary: 'Read and update HubSpot contacts, deals, companies, and tickets with approval-gated live writes.',
    skills: [
      {
        name: 'search_objects',
        mode: 'read',
        description: 'Search HubSpot deals, contacts, companies, and tickets via CRM v3 API.',
      },
      {
        name: 'create_or_update_object',
        mode: 'write',
        description: 'Create or update HubSpot CRM records after manager approval.',
      },
    ],
  },
  {
    key: 'zoho',
    name: 'Zoho CRM',
    category: 'CRM & Pipeline',
    summary: 'Connect Zoho CRM v6 API to query and update Leads, Deals, Contacts, and Accounts.',
    skills: [
      {
        name: 'search_records',
        mode: 'read',
        description: 'Query Zoho CRM modules and deal pipelines.',
      },
      {
        name: 'create_or_update_record',
        mode: 'write',
        description: 'Create or update Zoho CRM records with approval guardrails.',
      },
    ],
  },
  {
    key: 'google_workspace',
    name: 'Google Workspace (Gmail, Docs, Sheets, Drive)',
    category: 'Email & Productivity',
    summary: '1-click OAuth for Gmail (no App Passwords), Google Docs, Google Sheets, and Google Drive.',
    skills: [
      {
        name: 'gmail_oauth_send',
        mode: 'write',
        description: 'Send and reply to emails via Gmail OAuth API without App Passwords.',
      },
      {
        name: 'create_doc_or_sheet',
        mode: 'write',
        description: 'Create and update Google Docs, Sheets, and Drive files.',
      },
    ],
  },
];

export default function ConnectorsView() {
  const [search, setSearch] = useState('');
  const [enterpriseStatus, setEnterpriseStatus] = useState({});
  const [sfStatus, setSfStatus] = useState(null);
  const [calStatus, setCalStatus] = useState(null);
  const [registry, setRegistry] = useState({ sources: [], tools: [] });
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState('');

  // Modals
  const [configTarget, setConfigTarget] = useState(null);
  const [configForm, setConfigForm] = useState({
    base_url: '',
    auth_type: 'bearer',
    product_variant: '',
    secret_value: '',
    sandbox_mode: true,
    sf_client_id: '',
    sf_client_secret: '',
    sf_login_url: 'https://login.salesforce.com',
  });
  const [mcpModalOpen, setMcpModalOpen] = useState(false);
  const [mcpForm, setMcpForm] = useState({
    name: '',
    mcp_url: '',
    auth_type: 'none',
    secret_value: '',
  });
  const [openapiModalOpen, setOpenapiModalOpen] = useState(false);
  const [openapiForm, setOpenapiForm] = useState({
    name: '',
    spec_url: '',
    base_url_override: '',
    auth_type: 'none',
    secret_value: '',
  });
  const [busyKey, setBusyKey] = useState('');

  const loadAll = async () => {
    setLoading(true);
    try {
      const [entRes, sfRes, calRes, regRes] = await Promise.allSettled([
        apiFetch('/api/org/enterprise/connectors'),
        apiFetch('/api/org/salesforce'),
        apiFetch('/api/org/calendar'),
        apiFetch('/api/org/registry/tools'),
      ]);

      if (entRes.status === 'fulfilled') {
        const systems = entRes.value?.systems || {};
        setEnterpriseStatus(typeof systems === 'object' ? systems : {});
      }
      if (sfRes.status === 'fulfilled') setSfStatus(sfRes.value);
      if (calRes.status === 'fulfilled') setCalStatus(calRes.value);
      if (regRes.status === 'fulfilled') {
        setRegistry({
          sources: regRes.value?.sources || [],
          tools: regRes.value?.tools || [],
        });
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadAll();
  }, []);

  const getStatusFor = (key) => {
    if (key === 'salesforce') {
      if (sfStatus?.connected) return { label: 'Connected', state: 'ok', detail: sfStatus.instance_url || '' };
      return { label: 'Not connected', state: 'idle', detail: '' };
    }
    if (key === 'calendar') {
      if (calStatus?.gcal_connected) {
        return { label: 'Connected', state: 'ok', detail: 'Google Calendar OAuth' };
      }
      if (calStatus?.config?.ical_url) {
        return { label: 'Connected (iCal)', state: 'ok', detail: calStatus.config.ical_url };
      }
      return { label: 'Not connected', state: 'idle', detail: '' };
    }
    const ent = enterpriseStatus[key];
    if (ent && ent.connected) {
      return {
        label: ent.sandbox ? 'Sandbox' : 'Connected',
        state: 'ok',
        detail: ent.base_url || '',
      };
    }
    if (ent && ent.status === 'error') {
      return { label: 'Error', state: 'idle', detail: ent.last_error || '' };
    }
    return { label: 'Not connected', state: 'idle', detail: '' };
  };

  const filteredBuiltins = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return BUILTIN_CONNECTOR_META;
    return BUILTIN_CONNECTOR_META.filter(
      (c) =>
        c.name.toLowerCase().includes(q) ||
        c.category.toLowerCase().includes(q) ||
        c.summary.toLowerCase().includes(q) ||
        c.skills.some(
          (s) => s.name.toLowerCase().includes(q) || s.description.toLowerCase().includes(q)
        )
    );
  }, [search]);

  const filteredRegistryTools = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return registry.tools;
    return registry.tools.filter(
      (t) =>
        (t.tool_name || '').toLowerCase().includes(q) ||
        (t.source_name || '').toLowerCase().includes(q) ||
        (t.description || '').toLowerCase().includes(q)
    );
  }, [search, registry.tools]);

  const openConfigure = (conn) => {
    const ent = enterpriseStatus[conn.key] || {};
    const isSandbox = Boolean(ent.sandbox);
    setConfigForm({
      base_url:
        conn.key === 'calendar'
          ? calStatus?.config?.ical_url || ''
          : isSandbox
          ? ''
          : ent.base_url || (conn.key === 'salesforce' ? sfStatus?.instance_url || '' : ''),
      auth_type: ent.auth_type || 'bearer',
      product_variant: ent.product_variant || '',
      secret_value: '',
      sandbox_mode: isSandbox,
      sf_client_id: sfStatus?.client_id || '',
      sf_client_secret: '',
      sf_login_url: sfStatus?.login_url || 'https://login.salesforce.com',
    });
    setConfigTarget(conn);
  };

  const startGoogleCalendarOAuth = async () => {
    setBusyKey('gcal-oauth');
    setNotice('');
    try {
      const res = await apiFetch('/api/org/calendar/oauth/url', { method: 'POST' });
      if (res.url) {
        window.location.href = res.url;
      } else {
        setNotice('Could not generate Google Calendar OAuth URL.');
      }
    } catch (err) {
      setNotice(`Google Calendar OAuth unavailable: ${err.message}`);
    } finally {
      setBusyKey('');
    }
  };

  const startSalesforceOAuth = async () => {
    setBusyKey('sf-oauth');
    setNotice('');
    try {
      const res = await apiFetch('/api/org/salesforce/oauth/url', { method: 'POST' });
      if (res.url) {
        window.location.href = res.url;
      } else {
        setNotice('Could not generate Salesforce OAuth URL.');
      }
    } catch (err) {
      setNotice(`Salesforce OAuth unavailable: ${err.message}`);
    } finally {
      setBusyKey('');
    }
  };

  const saveSfOAuthApp = async () => {
    setBusyKey('sf-oauth-save');
    setNotice('');
    try {
      await apiFetch('/api/org/salesforce/oauth/config', {
        method: 'POST',
        body: JSON.stringify({
          client_id: configForm.sf_client_id,
          client_secret: configForm.sf_client_secret,
          login_url: configForm.sf_login_url || 'https://login.salesforce.com',
        }),
      });
      setNotice('Salesforce OAuth App credentials saved for this organization. You can now click Reconnect Salesforce.');
      await loadAll();
    } catch (err) {
      setNotice(`Error saving Salesforce OAuth App: ${err.message}`);
    } finally {
      setBusyKey('');
    }
  };

  const saveConfig = async (e) => {
    e.preventDefault();
    if (!configTarget) return;
    setBusyKey(configTarget.key);
    setNotice('');
    try {
      if (configTarget.key === 'salesforce') {
        if (configForm.sf_client_id.trim() && configForm.sf_client_secret.trim()) {
          await apiFetch('/api/org/salesforce/oauth/config', {
            method: 'POST',
            body: JSON.stringify({
              client_id: configForm.sf_client_id,
              client_secret: configForm.sf_client_secret,
              login_url: configForm.sf_login_url || 'https://login.salesforce.com',
            }),
          });
        }
        if (configForm.base_url.trim() && configForm.secret_value.trim()) {
          await apiFetch('/api/org/salesforce', {
            method: 'POST',
            body: JSON.stringify({
              instance_url: configForm.base_url,
              access_token: configForm.secret_value,
            }),
          });
        }
      } else if (configTarget.key === 'calendar') {
        await apiFetch('/api/org/calendar', {
          method: 'POST',
          body: JSON.stringify({
            ical_url: configForm.base_url,
            auto_join: true,
            lead_minutes: 2,
          }),
        });
      } else {
        await apiFetch(`/api/org/enterprise/connectors/${configTarget.key}`, {
          method: 'POST',
          body: JSON.stringify(configForm),
        });
      }
      setNotice(`${configTarget.name} configuration saved.`);
      setConfigTarget(null);
      await loadAll();
    } catch (err) {
      setNotice(`Error saving ${configTarget.name}: ${err.message}`);
    } finally {
      setBusyKey('');
    }
  };

  const testConnector = async (conn) => {
    setBusyKey(`test-${conn.key}`);
    setNotice('');
    try {
      if (conn.key === 'salesforce') {
        const res = await apiFetch('/api/org/salesforce');
        setNotice(res.connected ? `Salesforce connected (${res.instance_url || 'active'}).` : 'Salesforce is not connected yet.');
      } else if (conn.key === 'calendar') {
        const res = await apiFetch('/api/org/calendar');
        if (res.gcal_connected) {
          setNotice('Google Calendar is connected via OAuth.');
        } else if (res.config?.ical_url) {
          setNotice('Google Calendar iCal feed is connected.');
        } else {
          setNotice('Google Calendar is not connected yet. Click Configure to connect via OAuth or iCal URL.');
        }
      } else {
        const res = await apiFetch(`/api/org/enterprise/connectors/${conn.key}/test`, { method: 'POST' });
        setNotice(res.ok ? `${conn.name}: ${res.detail || res.message || 'Connection verified.'}` : `${conn.name}: ${res.detail || res.error || 'Test failed.'}`);
      }
    } catch (err) {
      setNotice(`${conn.name} test failed: ${err.message}`);
    } finally {
      setBusyKey('');
    }
  };

  const discoverMcp = async (e) => {
    e.preventDefault();
    setBusyKey('mcp');
    setNotice('');
    try {
      const res = await apiFetch('/api/org/mcp/discover', {
        method: 'POST',
        body: JSON.stringify(mcpForm),
      });
      setNotice(`MCP server connected: ${res.tools_discovered ?? res.tools?.length ?? 0} skills discovered.`);
      setMcpModalOpen(false);
      setMcpForm({ name: '', mcp_url: '', auth_type: 'none', secret_value: '' });
      await loadAll();
    } catch (err) {
      setNotice(`MCP discovery failed: ${err.message}`);
    } finally {
      setBusyKey('');
    }
  };

  const importOpenApi = async (e) => {
    e.preventDefault();
    setBusyKey('openapi');
    setNotice('');
    try {
      const res = await apiFetch('/api/org/openapi/import', {
        method: 'POST',
        body: JSON.stringify(openapiForm),
      });
      setNotice(`OpenAPI imported: ${res.tools_imported ?? 0} skills registered.`);
      setOpenapiModalOpen(false);
      setOpenapiForm({ name: '', spec_url: '', base_url_override: '', auth_type: 'none', secret_value: '' });
      await loadAll();
    } catch (err) {
      setNotice(`OpenAPI import failed: ${err.message}`);
    } finally {
      setBusyKey('');
    }
  };

  const toggleRegistryTool = async (tool, field) => {
    try {
      await apiFetch(`/api/org/registry/tools/${tool.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ [field]: !tool[field] }),
      });
      await loadAll();
    } catch (err) {
      setNotice(`Could not update skill: ${err.message}`);
    }
  };

  return (
    <div className="page-scroll">
      <div className="page-inner">
        <div className="page-head">
          <div>
            <h1 className="page-title">Connectors</h1>
            <p className="page-sub">
              Connect your business tools and inspect every skill AVTARA can use on your behalf.
            </p>
          </div>
          <div className="page-actions">
            <button type="button" className="btn-secondary" onClick={() => setMcpModalOpen(true)}>
              <IconPlus size={14} />
              <span>Add MCP Server</span>
            </button>
            <button type="button" className="btn-primary" onClick={() => setOpenapiModalOpen(true)}>
              <IconPlus size={14} />
              <span>Import OpenAPI</span>
            </button>
          </div>
        </div>

        <div className="search-row">
          <input
            type="text"
            className="search-input"
            placeholder="Search connectors or skills (e.g. Salesforce, order status, invoice, MCP)..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>

        {notice && (
          <div className="notice-banner" role="status">
            <span>{notice}</span>
            <button type="button" className="notice-close" onClick={() => setNotice('')}>
              Dismiss
            </button>
          </div>
        )}

        <section className="conn-section">
          <h2 className="section-label">Enterprise Connectors &amp; Skills</h2>
          {loading ? (
            <div className="empty-card">Loading connectors...</div>
          ) : (
            <div className="conn-grid">
              {filteredBuiltins.map((conn) => {
                const st = getStatusFor(conn.key);
                return (
                  <div key={conn.key} className="conn-card">
                    <div className="conn-card-top">
                      <div className="conn-id">
                        <ConnectorLogo kind={conn.key} size={40} />
                        <div>
                          <div className="conn-name-row">
                            <h3 className="conn-name">{conn.name}</h3>
                            <span className={`status-pill status-${st.state}`}>{st.label}</span>
                          </div>
                          <div className="conn-cat">{conn.category}</div>
                        </div>
                      </div>
                      <div className="conn-card-actions">
                        <button
                          type="button"
                          className="btn-ghost"
                          disabled={busyKey === `test-${conn.key}`}
                          onClick={() => testConnector(conn)}
                        >
                          {busyKey === `test-${conn.key}` ? 'Testing...' : 'Test'}
                        </button>
                        <button
                          type="button"
                          className="btn-secondary-sm"
                          onClick={() => openConfigure(conn)}
                        >
                          Configure
                        </button>
                      </div>
                    </div>

                    <p className="conn-summary">{conn.summary}</p>

                    <div className="skills-block">
                      <div className="skills-heading">Skills</div>
                      <ul className="skills-list">
                        {conn.skills.map((sk) => (
                          <li key={sk.name} className="skill-item">
                            <div className="skill-head">
                              <code className="skill-name">{sk.name}</code>
                              <span className={`mode-badge mode-${sk.mode}`}>
                                {sk.mode === 'read' ? 'Read' : 'Approval required'}
                              </span>
                            </div>
                            <p className="skill-desc">{sk.description}</p>
                          </li>
                        ))}
                      </ul>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </section>

        <section className="conn-section">
          <div className="section-head-row">
            <h2 className="section-label">
              Plugin Skills Registry ({filteredRegistryTools.length})
            </h2>
            <span className="section-hint">
              Dynamically discovered from MCP servers &amp; OpenAPI specs
            </span>
          </div>

          {filteredRegistryTools.length === 0 ? (
            <div className="empty-card">
              No custom MCP or OpenAPI skills imported yet. Click <strong>Add MCP Server</strong> or{' '}
              <strong>Import OpenAPI</strong> to plug in any company tool.
            </div>
          ) : (
            <div className="registry-list">
              {filteredRegistryTools.map((tool) => (
                <div key={tool.id} className="registry-card">
                  <div className="registry-left">
                    <ConnectorLogo kind={tool.source_type} size={36} />
                    <div className="registry-body">
                      <div className="skill-head">
                        <code className="skill-name">{tool.tool_name}</code>
                        <span className="source-tag">
                          {tool.source_name} · {(tool.source_type || 'plugin').toUpperCase()}
                        </span>
                        <span className={`mode-badge mode-${tool.approval_required ? 'write' : 'read'}`}>
                          {tool.approval_required ? 'Approval required' : 'Read'}
                        </span>
                      </div>
                      <p className="skill-desc">
                        {tool.description || `${tool.http_method || 'CALL'} ${tool.http_path || ''}`}
                      </p>
                    </div>
                  </div>
                  <div className="registry-controls">
                    <label className="switch-label">
                      <input
                        type="checkbox"
                        checked={Boolean(tool.enabled)}
                        onChange={() => toggleRegistryTool(tool, 'enabled')}
                      />
                      <span>{tool.enabled ? 'Enabled' : 'Disabled'}</span>
                    </label>
                    <label className="switch-label">
                      <input
                        type="checkbox"
                        checked={Boolean(tool.approval_required)}
                        onChange={() => toggleRegistryTool(tool, 'approval_required')}
                      />
                      <span>Require approval</span>
                    </label>
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>

      {/* Configure Built-in Connector Modal */}
      {configTarget && (
        <div className="modal-backdrop" onClick={() => setConfigTarget(null)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <div className="modal-head">
              <div className="conn-id">
                <ConnectorLogo kind={configTarget.key} size={32} />
                <h3>Configure {configTarget.name}</h3>
              </div>
              <button type="button" className="btn-ghost" onClick={() => setConfigTarget(null)}>
                Close
              </button>
            </div>
            <form onSubmit={saveConfig} className="modal-form">
              {configTarget.key === 'salesforce' && (
                <div className="skill-item" style={{ marginBottom: 4 }}>
                  <div className="skill-head" style={{ justifyContent: 'space-between' }}>
                    <span className="skill-name">Salesforce OAuth (Recommended)</span>
                    <button
                      type="button"
                      className="btn-primary"
                      disabled={busyKey === 'sf-oauth'}
                      onClick={startSalesforceOAuth}
                    >
                      {busyKey === 'sf-oauth' ? 'Redirecting...' : 'Reconnect Salesforce'}
                    </button>
                  </div>
                  <p className="skill-desc">
                    Enter your Connected App credentials below and click <strong>Save OAuth App</strong>, then click{' '}
                    <strong>Reconnect Salesforce</strong> (or paste an Instance URL + Access Token below).
                  </p>
                  <p className="skill-desc" style={{ fontSize: 12, marginTop: 4 }}>
                    Callback URL:{' '}
                    <code>{`${window.location.origin}/api/org/salesforce/oauth/callback`}</code>
                  </p>
                  <div style={{ display: 'grid', gap: 8, marginTop: 8 }}>
                    <input
                      type="text"
                      placeholder="Connected App Consumer Key (Client ID)"
                      value={configForm.sf_client_id || ''}
                      onChange={(e) => setConfigForm({ ...configForm, sf_client_id: e.target.value })}
                    />
                    <input
                      type="password"
                      placeholder="Connected App Consumer Secret (Client Secret)"
                      value={configForm.sf_client_secret || ''}
                      onChange={(e) => setConfigForm({ ...configForm, sf_client_secret: e.target.value })}
                    />
                    <div style={{ display: 'flex', gap: 8 }}>
                      <select
                        value={configForm.sf_login_url || 'https://login.salesforce.com'}
                        onChange={(e) => setConfigForm({ ...configForm, sf_login_url: e.target.value })}
                        style={{ flex: 1 }}
                      >
                        <option value="https://login.salesforce.com">Production / Developer (login.salesforce.com)</option>
                        <option value="https://test.salesforce.com">Sandbox (test.salesforce.com)</option>
                      </select>
                      <button
                        type="button"
                        className="btn-secondary-sm"
                        disabled={busyKey === 'sf-oauth-save' || !(configForm.sf_client_id || '').trim() || !(configForm.sf_client_secret || '').trim()}
                        onClick={saveSfOAuthApp}
                      >
                        {busyKey === 'sf-oauth-save' ? 'Saving...' : 'Save OAuth App'}
                      </button>
                    </div>
                  </div>
                </div>
              )}

              {(configTarget.key === 'calendar' || configTarget.key === 'google_workspace') && (
                <div className="skill-item" style={{ marginBottom: 4 }}>
                  <div className="skill-head" style={{ justifyContent: 'space-between' }}>
                    <span className="skill-name">
                      {configTarget.key === 'google_workspace'
                        ? 'Google Workspace & Gmail OAuth (1-Click)'
                        : 'Google Calendar & Workspace OAuth'}
                    </span>
                    <button
                      type="button"
                      className="btn-primary"
                      disabled={busyKey === 'gcal-oauth'}
                      onClick={startGoogleCalendarOAuth}
                    >
                      {busyKey === 'gcal-oauth' ? 'Redirecting...' : 'Connect with Google'}
                    </button>
                  </div>
                  <p className="skill-desc">
                    {calStatus?.gcal_oauth_ready
                      ? '1-click OAuth connects Google Calendar, Gmail (no App Passwords), Docs, Sheets, and Drive.'
                      : 'Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET on the backend to enable 1-click Google OAuth.'}
                  </p>
                </div>
              )}

              <label className="field">
                <span>
                  {configTarget.key === 'salesforce'
                    ? 'Instance URL'
                    : configTarget.key === 'calendar'
                    ? 'Google Calendar Secret iCal (.ics) URL'
                    : 'Base API URL'}
                </span>
                <input
                  type="text"
                  required={configTarget.key !== 'calendar' && configTarget.key !== 'salesforce' && !configForm.sandbox_mode}
                  placeholder={
                    configTarget.key === 'calendar'
                      ? 'https://calendar.google.com/calendar/ical/.../basic.ics'
                      : 'https://api.example.com'
                  }
                  value={configForm.base_url}
                  onChange={(e) => setConfigForm({ ...configForm, base_url: e.target.value })}
                />
              </label>

              {configTarget.key !== 'salesforce' && configTarget.key !== 'calendar' && (
                <label className="field">
                  <span>Authentication</span>
                  <select
                    value={configForm.auth_type}
                    onChange={(e) => setConfigForm({ ...configForm, auth_type: e.target.value })}
                  >
                    <option value="bearer">Bearer Token</option>
                    <option value="api_key">API Key (X-API-Key)</option>
                    <option value="basic">Basic Auth (user:pass)</option>
                    <option value="none">None</option>
                  </select>
                </label>
              )}

              {configTarget.key !== 'calendar' && (
                <label className="field">
                  <span>Access Token / Secret (never shown again after saving)</span>
                  <input
                    type="password"
                    placeholder="Paste credential..."
                    value={configForm.secret_value}
                    onChange={(e) => setConfigForm({ ...configForm, secret_value: e.target.value })}
                  />
                </label>
              )}

              {configTarget.key !== 'salesforce' && configTarget.key !== 'calendar' && (
                <label className="check-field">
                  <input
                    type="checkbox"
                    checked={configForm.sandbox_mode}
                    onChange={(e) => setConfigForm({ ...configForm, sandbox_mode: e.target.checked })}
                  />
                  <span>Sandbox mode (safe testing)</span>
                </label>
              )}

              <div className="modal-foot">
                <button type="button" className="btn-ghost" onClick={() => setConfigTarget(null)}>
                  Cancel
                </button>
                <button type="submit" className="btn-primary" disabled={busyKey === configTarget.key}>
                  {busyKey === configTarget.key ? 'Saving...' : 'Save connector'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* MCP Server Modal */}
      {mcpModalOpen && (
        <div className="modal-backdrop" onClick={() => setMcpModalOpen(false)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <div className="modal-head">
              <div className="conn-id">
                <ConnectorLogo kind="mcp" size={32} />
                <h3>Add MCP Server</h3>
              </div>
              <button type="button" className="btn-ghost" onClick={() => setMcpModalOpen(false)}>
                Close
              </button>
            </div>
            <form onSubmit={discoverMcp} className="modal-form">
              <label className="field">
                <span>Connector Name</span>
                <input
                  type="text"
                  required
                  placeholder="e.g. Warehouse MCP"
                  value={mcpForm.name}
                  onChange={(e) => setMcpForm({ ...mcpForm, name: e.target.value })}
                />
              </label>
              <label className="field">
                <span>MCP Server URL</span>
                <input
                  type="url"
                  required
                  placeholder="https://mcp.company.com/mcp"
                  value={mcpForm.mcp_url}
                  onChange={(e) => setMcpForm({ ...mcpForm, mcp_url: e.target.value })}
                />
              </label>
              <label className="field">
                <span>Auth Type</span>
                <select
                  value={mcpForm.auth_type}
                  onChange={(e) => setMcpForm({ ...mcpForm, auth_type: e.target.value })}
                >
                  <option value="none">None</option>
                  <option value="bearer">Bearer Token</option>
                  <option value="api_key">API Key</option>
                </select>
              </label>
              {mcpForm.auth_type !== 'none' && (
                <label className="field">
                  <span>Secret</span>
                  <input
                    type="password"
                    value={mcpForm.secret_value}
                    onChange={(e) => setMcpForm({ ...mcpForm, secret_value: e.target.value })}
                  />
                </label>
              )}
              <div className="modal-foot">
                <button type="button" className="btn-ghost" onClick={() => setMcpModalOpen(false)}>
                  Cancel
                </button>
                <button type="submit" className="btn-primary" disabled={busyKey === 'mcp'}>
                  {busyKey === 'mcp' ? 'Discovering...' : 'Discover skills'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* OpenAPI Modal */}
      {openapiModalOpen && (
        <div className="modal-backdrop" onClick={() => setOpenapiModalOpen(false)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <div className="modal-head">
              <div className="conn-id">
                <ConnectorLogo kind="openapi" size={32} />
                <h3>Import OpenAPI Spec</h3>
              </div>
              <button type="button" className="btn-ghost" onClick={() => setOpenapiModalOpen(false)}>
                Close
              </button>
            </div>
            <form onSubmit={importOpenApi} className="modal-form">
              <label className="field">
                <span>Plugin Name</span>
                <input
                  type="text"
                  required
                  placeholder="e.g. Company Orders API"
                  value={openapiForm.name}
                  onChange={(e) => setOpenapiForm({ ...openapiForm, name: e.target.value })}
                />
              </label>
              <label className="field">
                <span>OpenAPI JSON URL</span>
                <input
                  type="url"
                  required
                  placeholder="https://api.company.com/openapi.json"
                  value={openapiForm.spec_url}
                  onChange={(e) => setOpenapiForm({ ...openapiForm, spec_url: e.target.value })}
                />
              </label>
              <label className="field">
                <span>Base URL Override (optional)</span>
                <input
                  type="url"
                  placeholder="https://api.company.com"
                  value={openapiForm.base_url_override}
                  onChange={(e) => setOpenapiForm({ ...openapiForm, base_url_override: e.target.value })}
                />
              </label>
              <label className="field">
                <span>Auth Type</span>
                <select
                  value={openapiForm.auth_type}
                  onChange={(e) => setOpenapiForm({ ...openapiForm, auth_type: e.target.value })}
                >
                  <option value="none">None</option>
                  <option value="bearer">Bearer Token</option>
                  <option value="api_key">API Key</option>
                </select>
              </label>
              {openapiForm.auth_type !== 'none' && (
                <label className="field">
                  <span>Secret</span>
                  <input
                    type="password"
                    value={openapiForm.secret_value}
                    onChange={(e) => setOpenapiForm({ ...openapiForm, secret_value: e.target.value })}
                  />
                </label>
              )}
              <div className="modal-foot">
                <button type="button" className="btn-ghost" onClick={() => setOpenapiModalOpen(false)}>
                  Cancel
                </button>
                <button type="submit" className="btn-primary" disabled={busyKey === 'openapi'}>
                  {busyKey === 'openapi' ? 'Importing...' : 'Import skills'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
