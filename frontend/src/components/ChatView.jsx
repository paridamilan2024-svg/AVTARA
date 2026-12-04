import React, { useEffect, useRef, useState } from 'react';
import { apiFetch } from '../api';
import { BrandLogo, IconSend } from './Logos';
import { ChartRenderer } from './DashboardsView';

const QUICK_PROMPTS = [
  {
    title: 'Check order & invoice',
    prompt: 'What is the status of order 123 across Uniware, SAP, and Salesforce?',
  },
  {
    title: 'Salesforce pipeline',
    prompt: 'Show my open Salesforce opportunities grouped by stage.',
  },
  {
    title: 'Schedule a meeting',
    prompt: 'Schedule a team sync meeting for today at 6:00 PM.',
  },
  {
    title: 'Explore connected skills',
    prompt: 'Which company connectors and skills are currently active?',
  },
];

function renderInlineMarkdown(text) {
  const nodes = [];
  const pattern = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*\n]+\*|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\))/g;
  let lastIndex = 0;
  let match;
  let key = 0;

  while ((match = pattern.exec(text)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(text.slice(lastIndex, match.index));
    }
    const token = match[0];
    if (token.startsWith('**') && token.endsWith('**')) {
      nodes.push(<strong key={key++}>{token.slice(2, -2)}</strong>);
    } else if (token.startsWith('`') && token.endsWith('`')) {
      nodes.push(<code key={key++} className="msg-inline-code">{token.slice(1, -1)}</code>);
    } else if (token.startsWith('*') && token.endsWith('*')) {
      nodes.push(<em key={key++}>{token.slice(1, -1)}</em>);
    } else if (match[2] && match[3]) {
      nodes.push(
        <a key={key++} href={match[3]} target="_blank" rel="noreferrer" className="msg-link">
          {match[2]}
        </a>
      );
    } else {
      nodes.push(token);
    }
    lastIndex = pattern.lastIndex;
  }

  if (lastIndex < text.length) {
    nodes.push(text.slice(lastIndex));
  }
  return nodes;
}

function renderMarkdownBlock(block, blockKey) {
  const lines = block.split('\n');
  const elements = [];
  let i = 0;

  while (i < lines.length) {
    const raw = lines[i];
    const trimmed = raw.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    // Markdown table
    if (
      trimmed.startsWith('|') &&
      i + 1 < lines.length &&
      /^\|?[\s:-]+\|[\s|:-]+$/.test(lines[i + 1].trim())
    ) {
      const parseRow = (ln) =>
        ln
          .trim()
          .replace(/^\|/, '')
          .replace(/\|$/, '')
          .split('|')
          .map((c) => c.trim());
      const headers = parseRow(trimmed);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim().startsWith('|')) {
        rows.push(parseRow(lines[i]));
        i += 1;
      }
      elements.push(
        <div key={`${blockKey}-tbl-${i}`} className="msg-table-wrap">
          <table className="msg-table">
            <thead>
              <tr>
                {headers.map((h, hi) => (
                  <th key={hi}>{renderInlineMarkdown(h)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r, ri) => (
                <tr key={ri}>
                  {r.map((cell, ci) => (
                    <td key={ci}>{renderInlineMarkdown(cell)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
      continue;
    }

    // Headings
    const headingMatch = trimmed.match(/^(#{1,4})\s+(.*)$/);
    if (headingMatch) {
      const level = headingMatch[1].length;
      const Tag = level <= 2 ? 'h3' : 'h4';
      elements.push(
        <Tag key={`${blockKey}-h-${i}`} className="msg-heading">
          {renderInlineMarkdown(headingMatch[2])}
        </Tag>
      );
      i += 1;
      continue;
    }

    // Unordered list (* or -)
    if (/^[-*•]\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length) {
        const t = lines[i].trim();
        if (!t) {
          // Allow single blank line between list items
          if (i + 1 < lines.length && /^[-*•]\s+/.test(lines[i + 1].trim())) {
            i += 1;
            continue;
          }
          break;
        }
        if (/^[-*•]\s+/.test(t)) {
          items.push(t.replace(/^[-*•]\s+/, ''));
          i += 1;
        } else {
          break;
        }
      }
      elements.push(
        <ul key={`${blockKey}-ul-${i}`} className="msg-list">
          {items.map((item, idx) => (
            <li key={idx}>{renderInlineMarkdown(item)}</li>
          ))}
        </ul>
      );
      continue;
    }

    // Ordered list (1. 2. ...)
    if (/^\d+\.\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length) {
        const t = lines[i].trim();
        if (!t) {
          if (i + 1 < lines.length && /^\d+\.\s+/.test(lines[i + 1].trim())) {
            i += 1;
            continue;
          }
          break;
        }
        if (/^\d+\.\s+/.test(t)) {
          items.push(t.replace(/^\d+\.\s+/, ''));
          i += 1;
        } else {
          break;
        }
      }
      elements.push(
        <ol key={`${blockKey}-ol-${i}`} className="msg-list msg-list-ordered">
          {items.map((item, idx) => (
            <li key={idx}>{renderInlineMarkdown(item)}</li>
          ))}
        </ol>
      );
      continue;
    }

    // Horizontal rule
    if (/^[-*_]{3,}$/.test(trimmed)) {
      elements.push(<hr key={`${blockKey}-hr-${i}`} className="msg-hr" />);
      i += 1;
      continue;
    }

    // Normal paragraph
    elements.push(
      <p key={`${blockKey}-p-${i}`} className="msg-line">
        {renderInlineMarkdown(raw)}
      </p>
    );
    i += 1;
  }

  return elements;
}

function renderFormattedText(text) {
  if (!text) return null;
  const parts = String(text).split(/(```[\s\S]*?```)/g);
  return parts.map((part, idx) => {
    if (part.startsWith('```') && part.endsWith('```')) {
      const inner = part.slice(3, -3).replace(/^[a-zA-Z0-9_-]+\n/, '');
      return (
        <pre key={idx} className="msg-code">
          <code>{inner}</code>
        </pre>
      );
    }
    return (
      <div key={idx} className="msg-prose">
        {renderMarkdownBlock(part, idx)}
      </div>
    );
  });
}

function extractVizFromMarkdownTable(text) {
  if (!text) return { kpis: [], charts: [] };
  const lines = String(text).split('\n');
  for (let i = 0; i < lines.length - 2; i += 1) {
    const hLine = lines[i].trim();
    const sepLine = lines[i + 1].trim();
    if (!hLine.startsWith('|') || !/^\|?[\s:-]+\|[\s|:-]+$/.test(sepLine)) continue;

    const parseRow = (ln) =>
      ln
        .trim()
        .replace(/^\|/, '')
        .replace(/\|$/, '')
        .split('|')
        .map((c) => c.replace(/\*\*/g, '').trim());

    const headers = parseRow(hLine);
    if (headers.length < 2) continue;

    const rows = [];
    let j = i + 2;
    while (j < lines.length && lines[j].trim().startsWith('|')) {
      rows.push(parseRow(lines[j]));
      j += 1;
    }
    if (rows.length < 2) continue;

    const parseNum = (raw) => {
      const cleaned = String(raw || '').replace(/[$,%\s,]/g, '');
      const n = Number(cleaned);
      return Number.isFinite(n) ? n : null;
    };

    // Find numeric columns (skipping column 0 which is the category label)
    const numericCols = [];
    for (let c = 1; c < headers.length; c += 1) {
      const validCount = rows.filter((r) => parseNum(r[c]) !== null).length;
      if (validCount >= Math.max(2, Math.floor(rows.length * 0.6))) {
        numericCols.push(c);
      }
    }
    if (!numericCols.length) continue;

    // Prefer amount/revenue/value column for primary chart, else last numeric column
    const primaryCol =
      numericCols.find((c) => /amount|revenue|sales|value|total|pipeline/i.test(headers[c])) ??
      numericCols[numericCols.length - 1];

    const dataRows = [];
    const totalRows = [];
    rows.forEach((r) => {
      const lbl = r[0] || '';
      if (/^total\b/i.test(lbl)) totalRows.push(r);
      else dataRows.push(r);
    });

    if (dataRows.length < 2) continue;

    const labels = dataRows.map((r) => r[0] || 'Unknown');
    const values = dataRows.map((r) => parseNum(r[primaryCol]) ?? 0);

    const kpis = [];
    if (totalRows.length > 0) {
      const tr = totalRows[0];
      numericCols.forEach((c) => {
        kpis.push({
          title: headers[c],
          formatted: tr[c],
          value: parseNum(tr[c]) ?? tr[c],
        });
      });
    } else {
      const sum = values.reduce((a, b) => a + b, 0);
      const isCurr = /amount|revenue|sales|value|\$/i.test(headers[primaryCol]) || dataRows.some((r) => String(r[primaryCol]).includes('$'));
      kpis.push({
        title: `Total ${headers[primaryCol]}`,
        formatted: isCurr ? `$${sum.toLocaleString('en-US')}` : sum.toLocaleString('en-US'),
        value: sum,
      });
      kpis.push({
        title: `Categories`,
        formatted: String(labels.length),
        value: labels.length,
      });
    }

    const chartTitle = `${headers[0]} by ${headers[primaryCol]}`;
    return {
      kpis,
      charts: [
        {
          id: 'chat-table-chart',
          title: chartTitle,
          labels,
          values,
        },
      ],
    };
  }
  return { kpis: [], charts: [] };
}

export default function ChatView({ messages, setMessages, onOpenConnectors, onOpenDashboards }) {
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [useAdk, setUseAdk] = useState(true);
  const bottomRef = useRef(null);
  const textareaRef = useRef(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, sending]);

  const resizeTextarea = (el) => {
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
  };

  const sendMessage = async (overrideText) => {
    const text = (overrideText !== undefined ? overrideText : input).trim();
    if (!text || sending) return;

    const userMsg = {
      id: `u-${Date.now()}`,
      role: 'user',
      content: text,
      ts: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, userMsg]);
    if (overrideText === undefined) {
      setInput('');
      if (textareaRef.current) textareaRef.current.style.height = 'auto';
    }
    setSending(true);

    try {
      const res = await apiFetch('/api/chat', {
        method: 'POST',
        body: JSON.stringify({
          message: text,
          use_adk: useAdk,
        }),
      });
      const replyText =
        res.reply ||
        res.message ||
        (res.error ? `Error: ${res.error}` : 'Done.');
      const dashUi = res.dashboard_ui || null;
      let kpis = (res.kpis || res.dashboard?.kpis || res.spec?.kpis || dashUi?.kpis || []).map((k) => ({
        ...k,
        subtitle: k.subtitle || k.sub || '',
      }));
      let charts = res.charts || res.dashboard?.charts || res.spec?.charts || dashUi?.charts || [];
      if (!charts.length) {
        const parsedViz = extractVizFromMarkdownTable(replyText);
        if (parsedViz.charts.length) {
          charts = parsedViz.charts;
          if (!kpis.length) kpis = parsedViz.kpis;
        }
      }
      const assistantMsg = {
        id: `a-${Date.now()}`,
        role: 'assistant',
        content: replyText,
        action: res.action || '',
        agent: res.agent || '',
        kpis,
        charts,
        dashboardUi: dashUi,
        dashboardId: res.dashboard_id || res.dashboard?.id || null,
        ts: new Date().toISOString(),
      };
      setMessages((prev) => [...prev, assistantMsg]);
    } catch (err) {
      setMessages((prev) => [
        ...prev,
        {
          id: `e-${Date.now()}`,
          role: 'assistant',
          content: `Could not reach AVTARA backend: ${err.message}`,
          isError: true,
          ts: new Date().toISOString(),
        },
      ]);
    } finally {
      setSending(false);
    }
  };

  const handleKeyDown = (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  };

  const isEmpty = messages.length === 0;

  return (
    <div className="chat-shell">
      <div className={`chat-scroll ${isEmpty ? 'chat-scroll-empty' : ''}`}>
        {isEmpty ? (
          <div className="welcome-wrap">
            <h1 className="welcome-title">What can I help with?</h1>
            <p className="welcome-sub">
              Ask Alex to check orders, pull Salesforce data, schedule meetings, or run connected company skills.
            </p>
            <div className="prompt-grid">
              {QUICK_PROMPTS.map((item) => (
                <button
                  key={item.title}
                  type="button"
                  className="prompt-chip"
                  onClick={() => sendMessage(item.prompt)}
                >
                  <span className="prompt-chip-title">{item.title}</span>
                  <span className="prompt-chip-sub">{item.prompt}</span>
                </button>
              ))}
            </div>
          </div>
        ) : (
          <div className="messages-col">
            {messages.map((m) => (
              <div
                key={m.id}
                className={`msg-row ${m.role === 'user' ? 'msg-row-user' : 'msg-row-assistant'}`}
              >
                {m.role === 'assistant' && (
                  <div className="msg-mark">
                    <BrandLogo size={24} />
                  </div>
                )}
                <div
                  className={`msg-bubble ${
                    m.role === 'user' ? 'msg-bubble-user' : 'msg-bubble-assistant'
                  } ${m.isError ? 'msg-bubble-error' : ''}`}
                >
                  {m.agent && <div className="msg-meta">{m.agent}</div>}
                  {renderFormattedText(m.content)}
                  {m.dashboardUi?.title && (
                    <div style={{ marginTop: 10, marginBottom: 6 }}>
                      <div style={{ fontWeight: 700, fontSize: 15 }}>{m.dashboardUi.title}</div>
                      {m.dashboardUi.subtitle && (
                        <div style={{ fontSize: 12, color: 'var(--text-muted, #64748b)' }}>{m.dashboardUi.subtitle}</div>
                      )}
                    </div>
                  )}
                  {(m.kpis?.length > 0 || m.charts?.length > 0) && (
                    <ChartRenderer
                      kpis={m.kpis}
                      charts={m.charts}
                      dashboardId={m.dashboardId}
                      onDrilldownPrompt={(prompt) => sendMessage(prompt)}
                    />
                  )}
                  {m.dashboardUi?.table?.rows?.length > 0 && (
                    <div style={{ marginTop: 12, overflowX: 'auto' }}>
                      {m.dashboardUi.table.title && (
                        <div style={{ fontWeight: 600, fontSize: 13, marginBottom: 6 }}>
                          {m.dashboardUi.table.title}
                        </div>
                      )}
                      <table className="records-table" style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
                        <thead>
                          <tr>
                            {(m.dashboardUi.table.columns || []).map((col, ci) => (
                              <th key={ci} style={{ textAlign: 'left', padding: '6px 8px', borderBottom: '1px solid var(--border, #e2e8f0)' }}>
                                {col}
                              </th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {m.dashboardUi.table.rows.map((row, ri) => (
                            <tr key={ri}>
                              {row.map((cell, ci) => (
                                <td key={ci} style={{ padding: '6px 8px', borderBottom: '1px solid var(--border, #f1f5f9)' }}>
                                  {cell}
                                </td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                  {m.dashboardId && onOpenDashboards && (
                    <div style={{ marginTop: 10 }}>
                      <button type="button" className="btn-secondary-sm" onClick={onOpenDashboards}>
                        Open in Dashboards
                      </button>
                    </div>
                  )}
                </div>
              </div>
            ))}
            {sending && (
              <div className="msg-row msg-row-assistant">
                <div className="msg-mark">
                  <BrandLogo size={24} />
                </div>
                <div className="msg-bubble msg-bubble-assistant">
                  <div className="typing-dots" aria-label="Thinking">
                    <span />
                    <span />
                    <span />
                  </div>
                </div>
              </div>
            )}
            <div ref={bottomRef} />
          </div>
        )}
      </div>

      <div className="composer-outer">
        <div className="composer-box">
          <textarea
            ref={textareaRef}
            className="composer-input"
            rows={1}
            placeholder="Message AVTARA..."
            value={input}
            onChange={(e) => {
              setInput(e.target.value);
              resizeTextarea(e.target);
            }}
            onKeyDown={handleKeyDown}
          />
          <div className="composer-bar">
            <div className="composer-left">
              <button
                type="button"
                className={`pill-toggle ${useAdk ? 'pill-toggle-on' : ''}`}
                onClick={() => setUseAdk((v) => !v)}
                title="Enable multi-agent tool calling"
              >
                {useAdk ? 'Multi-Agent Skills: On' : 'Multi-Agent Skills: Off'}
              </button>
              <button
                type="button"
                className="pill-toggle"
                onClick={onOpenConnectors}
              >
                Connectors
              </button>
            </div>
            <button
              type="button"
              className="send-circle"
              disabled={!input.trim() || sending}
              onClick={() => sendMessage()}
              aria-label="Send message"
            >
              <IconSend size={16} />
            </button>
          </div>
        </div>
        <div className="composer-footnote">
          Write actions on connected systems require admin approval before execution.
        </div>
      </div>
    </div>
  );
}
