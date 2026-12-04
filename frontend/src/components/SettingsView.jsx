import React, { useEffect, useState } from 'react';
import { apiFetch, getApiBase, getOrgId, getToken, setApiBase } from '../api';

export default function SettingsView({ onModelUpdated }) {
  const [provider, setProvider] = useState('gemini');
  const [model, setModel] = useState('gemini-2.5-flash');
  const [apiKey, setApiKey] = useState('');
  const [baseUrl, setBaseUrl] = useState('');
  const [maskedKey, setMaskedKey] = useState('');
  const [backendUrl, setBackendUrl] = useState(getApiBase());
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState('');
  const [policies, setPolicies] = useState([]);
  const [policyTitle, setPolicyTitle] = useState('');
  const [policyTag, setPolicyTag] = useState('HR / SOP');
  const [policyContent, setPolicyContent] = useState('');
  const [savingPolicy, setSavingPolicy] = useState(false);
  const [vocabTerms, setVocabTerms] = useState([]);
  const [vocabInput, setVocabInput] = useState('');
  const [savingVocab, setSavingVocab] = useState(false);

  const loadPolicies = () => {
    apiFetch('/api/org/policies-kb')
      .then((res) => setPolicies(res.documents || []))
      .catch(() => {});
  };

  const loadVocab = () => {
    apiFetch('/api/org/vocabulary')
      .then((res) => setVocabTerms(res.terms || []))
      .catch(() => {});
  };

  useEffect(() => {
    apiFetch('/api/org/ai-config')
      .then((cfg) => {
        if (cfg.provider) setProvider(cfg.provider);
        if (cfg.model) setModel(cfg.model);
        if (cfg.base_url) setBaseUrl(cfg.base_url);
        if (cfg.masked_key) setMaskedKey(cfg.masked_key);
      })
      .catch(() => {});
    loadPolicies();
    loadVocab();
  }, []);

  const saveAiConfig = async (e) => {
    e.preventDefault();
    setSaving(true);
    setNotice('');
    try {
      await apiFetch('/api/org/ai-config', {
        method: 'POST',
        body: JSON.stringify({
          provider,
          model,
          api_key: apiKey,
          base_url: baseUrl,
        }),
      });
      setApiKey('');
      setNotice('AI provider settings saved.');
      if (onModelUpdated) onModelUpdated(model);
    } catch (err) {
      setNotice(`Could not save AI settings: ${err.message}`);
    } finally {
      setSaving(false);
    }
  };

  const saveBackend = (e) => {
    e.preventDefault();
    try {
      setApiBase(backendUrl);
      setNotice('Backend URL updated. Reloading...');
      setTimeout(() => window.location.reload(), 400);
    } catch (err) {
      setNotice(err.message || 'Invalid backend URL.');
    }
  };

  return (
    <div className="page-scroll">
      <div className="page-inner page-inner-narrow">
        <div className="page-head">
          <div>
            <h1 className="page-title">Settings</h1>
            <p className="page-sub">
              Configure your AI model provider (BYOK) and backend connection.
            </p>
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

        <form onSubmit={saveAiConfig} className="settings-card">
          <h2 className="section-label">AI Model (Bring Your Own Key)</h2>
          <label className="field">
            <span>Provider</span>
            <select value={provider} onChange={(e) => setProvider(e.target.value)}>
              <option value="gemini">Google Gemini</option>
              <option value="openai">OpenAI</option>
              <option value="anthropic">Anthropic Claude</option>
              <option value="custom">OpenAI-Compatible Custom</option>
            </select>
          </label>
          <label className="field">
            <span>Model Name</span>
            <input
              type="text"
              value={model}
              onChange={(e) => setModel(e.target.value)}
              placeholder="gemini-2.5-flash"
            />
          </label>
          <label className="field">
            <span>API Key {maskedKey ? `(Current: ${maskedKey})` : ''}</span>
            <input
              type="password"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder="Enter new key to update..."
            />
          </label>
          {provider === 'custom' && (
            <label className="field">
              <span>Custom Base URL</span>
              <input
                type="url"
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
                placeholder="https://..."
              />
            </label>
          )}
          <div className="modal-foot">
            <button type="submit" className="btn-primary" disabled={saving}>
              {saving ? 'Saving...' : 'Save model settings'}
            </button>
          </div>
        </form>

        <form onSubmit={saveBackend} className="settings-card">
          <h2 className="section-label">Backend Server</h2>
          <label className="field">
            <span>API Base URL (leave empty on localhost)</span>
            <input
              type="text"
              value={backendUrl}
              onChange={(e) => setBackendUrl(e.target.value)}
              placeholder="https://...trycloudflare.com"
            />
          </label>
          <div className="modal-foot">
            <button type="submit" className="btn-secondary">
              Update backend URL
            </button>
          </div>
        </form>

        <form
          onSubmit={async (e) => {
            e.preventDefault();
            if (!policyTitle.trim() || !policyContent.trim()) return;
            setSavingPolicy(true);
            setNotice('');
            try {
              await apiFetch('/api/org/policies-kb', {
                method: 'POST',
                body: JSON.stringify({ title: policyTitle, tag: policyTag, content: policyContent }),
              });
              setPolicyTitle('');
              setPolicyContent('');
              setNotice('Company policy saved to Knowledge Base. Alex will cite it automatically.');
              loadPolicies();
            } catch (err) {
              setNotice(`Failed to save policy: ${err.message}`);
            } finally {
              setSavingPolicy(false);
            }
          }}
          className="settings-card"
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
            <h2 className="section-label">Company Knowledge Base &amp; Policies (Cited RAG)</h2>
            <label className="btn-secondary-sm" style={{ cursor: 'pointer' }}>
              Upload Policy File (PDF/DOCX/TXT)
              <input
                type="file"
                accept="*/*"
                style={{ display: 'none' }}
                onChange={async (e) => {
                  const file = e.target.files?.[0];
                  if (!file) return;
                  setSavingPolicy(true);
                  try {
                    const fd = new FormData();
                    fd.append('file', file);
                    const headers = { 'X-Org-Id': getOrgId() };
                    const tok = getToken();
                    if (tok) headers.Authorization = `Bearer ${tok}`;
                    const res = await fetch(`${getApiBase()}/api/org/interviews/parse-resume`, { method: 'POST', headers, body: fd });
                    const data = await res.json().catch(() => ({}));
                    if (!res.ok) throw new Error(data.detail || 'Upload failed');
                    setPolicyTitle((prev) => prev || file.name.replace(/\.[^.]+$/, ''));
                    setPolicyContent(data.resume_text || '');
                    setNotice(`Loaded text from ${file.name}. Click Save Policy to index it.`);
                  } catch (err) {
                    setNotice(`File upload failed: ${err.message}`);
                  } finally {
                    setSavingPolicy(false);
                    e.target.value = '';
                  }
                }}
              />
            </label>
          </div>
          <div className="meet-form-grid">
            <label className="field">
              <span>Policy / SOP Title</span>
              <input
                type="text"
                required
                placeholder="e.g. HR Leave & Remote Work Policy"
                value={policyTitle}
                onChange={(e) => setPolicyTitle(e.target.value)}
              />
            </label>
            <label className="field">
              <span>Category</span>
              <input
                type="text"
                value={policyTag}
                onChange={(e) => setPolicyTag(e.target.value)}
                placeholder="HR / IT Ops / Sales SOP"
              />
            </label>
          </div>
          <label className="field">
            <span>Policy Content</span>
            <textarea
              rows={4}
              required
              placeholder="Paste company SOP, HR rules, IT checklist, or upload a file above..."
              value={policyContent}
              onChange={(e) => setPolicyContent(e.target.value)}
            />
          </label>
          <div className="modal-foot">
            <button type="submit" className="btn-primary" disabled={savingPolicy}>
              {savingPolicy ? 'Saving...' : 'Save Policy to Knowledge Base'}
            </button>
          </div>
          {policies.length > 0 && (
            <div style={{ marginTop: 12, display: 'grid', gap: 6 }}>
              {policies.map((p) => (
                <div key={p.id} className="skill-item">
                  <div className="skill-head">
                    <span className="skill-name">{p.title}</span>
                    <span className="status-pill status-ok">{p.tag}</span>
                  </div>
                  <p className="skill-desc">{p.preview}...</p>
                </div>
              ))}
            </div>
          )}
        </form>

        {/* Company Brand & Domain Vocabulary for Live Meetings */}
        <div className="settings-card" style={{ marginTop: 18 }}>
          <h2 className="section-label">Company Vocabulary &amp; Brand Names (Live Meeting Recognition)</h2>
          <p className="muted" style={{ marginBottom: 10 }}>
            Add customer names, product names, and Salesforce terms (comma-separated) so Alex recognizes them accurately in live calls.
          </p>
          <div style={{ display: 'flex', gap: 8, marginBottom: 10 }}>
            <input
              type="text"
              placeholder="e.g. Brand Name, Product Line, Custom Salesforce Object"
              value={vocabInput}
              onChange={(e) => setVocabInput(e.target.value)}
              style={{ flex: 1 }}
            />
            <button
              type="button"
              className="btn-primary"
              disabled={savingVocab || !vocabInput.trim()}
              onClick={async () => {
                setSavingVocab(true);
                try {
                  await apiFetch('/api/org/vocabulary', {
                    method: 'POST',
                    body: JSON.stringify({ terms: vocabInput }),
                  });
                  setVocabInput('');
                  setNotice('Vocabulary saved. Alex will recognize these names in live calls.');
                  loadVocab();
                } catch (err) {
                  setNotice(`Failed to save vocabulary: ${err.message}`);
                } finally {
                  setSavingVocab(false);
                }
              }}
            >
              {savingVocab ? 'Saving...' : 'Save Terms'}
            </button>
          </div>
          {vocabTerms.length > 0 && (
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
              {vocabTerms.map((t, idx) => (
                <span key={`${t}-${idx}`} className="role-pill">{t}</span>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
