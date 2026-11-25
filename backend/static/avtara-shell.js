window.AVTARA = {
  orbEnergy: 0.16,
  analyser: null,
  apiBase() {
    try {
      const u = new URL(location.href);
      const q = u.searchParams.get('api');
      if (q !== null) {
        const clean = q.trim().replace(/\/+$/, '');
        if (clean) localStorage.setItem('avtara_api_base', clean);
        else localStorage.removeItem('avtara_api_base');
      }
    } catch {}
    if (location.hostname === 'localhost' || location.hostname === '127.0.0.1') return '';
    return (localStorage.getItem('avtara_api_base') || 'https://beverly-exhaust-tell-collect.trycloudflare.com').replace(/\/+$/, '');
  },
  wsUrl(path) {
    const jwt = localStorage.getItem('avtara_jwt') || '';
    let fullPath = path;
    if (jwt && !fullPath.includes('token=')) {
      fullPath += (fullPath.includes('?') ? '&' : '?') + 'token=' + encodeURIComponent(jwt);
    }
    const base = this.apiBase();
    if (base) {
      const wsBase = base.replace(/^https:\/\//i, 'wss://').replace(/^http:\/\//i, 'ws://');
      return `${wsBase}${fullPath}`;
    }
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    return `${proto}://${location.host}${fullPath}`;
  },
  configureBackend() {
    const cur = this.apiBase();
    const val = prompt('Enter your AVTARA Python Backend URL (e.g. https://...trycloudflare.com):', cur);
    if (val === null) return;
    const clean = val.trim().replace(/\/+$/, '');
    if (clean) localStorage.setItem('avtara_api_base', clean);
    else localStorage.removeItem('avtara_api_base');
    location.reload();
  },
  getOrgId() {
    return localStorage.getItem('avtara_org_id') || '00000000-0000-0000-0000-000000000001';
  },
  setOrgId(id) {
    localStorage.setItem('avtara_org_id', id);
  },
  headers() {
    const h = { 'Content-Type': 'application/json', 'X-Org-Id': this.getOrgId() };
    const jwt = localStorage.getItem('avtara_jwt');
    if (jwt) h['Authorization'] = `Bearer ${jwt}`;
    return h;
  },
  boostOrb(val = 0.9) {
    this.orbEnergy = Math.max(this.orbEnergy, val);
  },
  start3dOrbs() {
    let t = 0;
    const draw = () => {
      t += 0.028;
      let level = this.orbEnergy;
      if (this.analyser) {
        const bins = new Uint8Array(this.analyser.frequencyBinCount);
        this.analyser.getByteFrequencyData(bins);
        let sum = 0;
        for (let i = 0; i < bins.length; i++) sum += bins[i];
        const avg = sum / (bins.length * 255);
        if (avg > 0.015) level = Math.min(1, 0.22 + avg * 2.4);
      }
      this.orbEnergy = Math.max(0.15, this.orbEnergy * 0.94);

      document.querySelectorAll('canvas.avtara-3d-orb').forEach((c) => {
        const ctx = c.getContext('2d');
        const w = c.width, h = c.height;
        const cx = w / 2, cy = h / 2;
        const baseR = Math.min(w, h) * 0.39;
        ctx.clearRect(0, 0, w, h);

        ctx.beginPath();
        const steps = 64;
        for (let i = 0; i <= steps; i++) {
          const a = (i / steps) * Math.PI * 2;
          const wobble =
            Math.sin(a * 3 + t * 1.6) * 0.05 * (1 + level * 1.8) +
            Math.cos(a * 4 - t * 2.0) * 0.038 * (1 + level * 2.0);
          const r = baseR * (1 + wobble);
          const x = cx + Math.cos(a) * r;
          const y = cy + Math.sin(a) * r;
          if (i === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.closePath();

        const lx = cx - baseR * 0.26 + Math.sin(t) * baseR * 0.1;
        const ly = cy - baseR * 0.28 + Math.cos(t) * baseR * 0.1;
        const grad = ctx.createRadialGradient(lx, ly, baseR * 0.08, cx, cy, baseR * 1.1);
        grad.addColorStop(0, '#93c5fd');
        grad.addColorStop(0.5, '#2563eb');
        grad.addColorStop(1, '#1e3a8a');
        ctx.fillStyle = grad;
        ctx.fill();
      });
      requestAnimationFrame(draw);
    };
    requestAnimationFrame(draw);
  },
  async mountShell(activeNav) {
    const nav = [
      { id: 'home', href: '/', icon: '🏠', label: 'Home' },
      { id: 'meetings', href: '/meetings', icon: '🎥', label: 'Meetings' },
      { id: 'agents', href: '/agents', icon: '✨', label: 'Agent Builder' },
      { id: 'tasks', href: '/tasks', icon: '📋', label: 'Tasks' },
      { id: 'connectors', href: '/connectors', icon: '🔌', label: 'Connectors' },
      { id: 'settings', href: '/settings', icon: '⚙️', label: 'Settings' },
    ];

    const sidebar = document.createElement('aside');
    sidebar.className = 'sidebar';
    sidebar.innerHTML = `
      <div class="sb-top">
        <a class="brand" href="/">
          <span class="brand-mark">A</span>
          <span>AVTARA</span>
        </a>
        <span id="topEnvBadge" class="env-badge env-staging">LIVE</span>
      </div>
      <a class="new-chat-btn" href="/meetings"><span>＋</span><span>New Meeting</span></a>
      <nav class="sb-nav">
        ${nav.map(n => `<a href="${n.href}" class="${n.id === activeNav ? 'active' : ''}"><span>${n.icon}</span><span>${n.label}</span></a>`).join('')}
      </nav>
      <div class="sb-bot-box">
        <div style="display:flex;justify-content:space-between;align-items:center">
          <span style="font-weight:600">Voice Quota</span>
          <span class="sub" style="font-size:11.5px" id="sbQuotaText">0 / 300m</span>
        </div>
        <div class="meter-bar"><div class="meter-fill" id="sbQuotaFill"></div></div>
        <div class="sub" style="font-size:11px;margin-top:6px" id="sbBotState">Bot: Standby</div>
      </div>
      <div class="sb-foot">
        <select id="topOrgSelect" class="org-select"></select>
        <div class="sb-profile">
          <span class="sb-avatar">M</span>
          <div style="min-width:0">
            <div style="font-size:12.5px;font-weight:700;line-height:1.2">Milan</div>
            <div class="sub" style="font-size:11px">Pro User</div>
          </div>
        </div>
      </div>
    `;

    const main = document.querySelector('.main');
    document.body.insertBefore(sidebar, main);

    const header = document.createElement('header');
    header.className = 'workspace-header';
    header.innerHTML = `
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
        <select id="hdrOrgSelect" class="org-select" style="width:auto;max-width:160px;padding:5px 10px;font-size:12px" title="Switch Workspace"></select>
        <a class="model-pill" href="/settings">
          <span class="status-dot"></span>
          <span id="topModelLabel">Gemini Connected</span>
        </a>
      </div>
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        ${location.hostname !== 'localhost' && location.hostname !== '127.0.0.1' ? `<button class="btn" onclick="AVTARA.configureBackend()" style="padding:6px 11px;font-size:12px">${AVTARA.apiBase() ? '🟢 Backend' : '🔗 Backend'}</button>` : ''}
        <a class="hdr-icon-btn" href="/tasks" title="Tasks & Alerts">🔔</a>
        <a class="hdr-icon-btn" href="/settings" title="Model & Voice Settings">⚙️</a>
        <a class="hdr-icon-btn" href="/login" title="Account" style="background:linear-gradient(135deg,#2563EB,#4F46E5);color:#fff;border:none;font-weight:700">M</a>
      </div>
    `;
    main.insertBefore(header, main.firstChild);

    this.start3dOrbs();

    const isRemote = location.hostname !== 'localhost' && location.hostname !== '127.0.0.1';
    const safeJson = async (url, fallback, opts = undefined) => {
      if (isRemote && !this.apiBase()) return fallback;
      try {
        const r = await fetch(url, opts);
        if (!r.ok) return fallback;
        return await r.json();
      } catch {
        return fallback;
      }
    };

    const [health, orgsRes, aiCfg, usage, botSt] = await Promise.all([
      safeJson('/health', {}),
      safeJson('/api/orgs', { orgs: [] }),
      safeJson('/api/org/ai-config', { model: 'gemini-3.8-live' }, { headers: this.headers() }),
      safeJson('/api/org/usage', { used_minutes: 0, limit_minutes: 300 }, { headers: this.headers() }),
      safeJson('/api/meetings/status', { bot: { status: 'idle' } }, { headers: this.headers() }),
    ]);

    const envBadge = document.getElementById('topEnvBadge');
    if (health.env === 'prod') {
      envBadge.textContent = 'PROD';
      envBadge.className = 'env-badge env-prod';
    } else if (health.env) {
      envBadge.textContent = health.env.toUpperCase();
    }
    const modelLbl = document.getElementById('topModelLabel');
    if (aiCfg && aiCfg.model) modelLbl.textContent = `Gemini Connected (${aiCfg.model})`;

    const sbText = document.getElementById('sbQuotaText');
    const sbFill = document.getElementById('sbQuotaFill');
    if (usage && sbText && sbFill) {
      sbText.textContent = `${usage.used_minutes || 0} / ${usage.limit_minutes || 300}m`;
      sbFill.style.width = `${Math.min(100, Math.round(((usage.used_minutes || 0) / Math.max(1, usage.limit_minutes || 300)) * 100))}%`;
    }

    const sbBot = document.getElementById('sbBotState');
    if (sbBot && botSt && botSt.bot) {
      sbBot.textContent = `Bot: ${botSt.bot.status === 'idle' ? 'Standby' : botSt.bot.status}`;
    }

    const sel = document.getElementById('topOrgSelect');
    const hdrSel = document.getElementById('hdrOrgSelect');
    const orgs = orgsRes.orgs || [];
    if (orgs.length) {
      const opts = orgs.map(o => `<option value="${o.id}">${o.name}</option>`).join('');
      sel.innerHTML = opts;
      if (hdrSel) hdrSel.innerHTML = opts;
      const savedOrg = localStorage.getItem('avtara_org_id');
      const cur = (savedOrg && orgs.some(o => o.id === savedOrg)) ? savedOrg : orgs[0].id;
      this.setOrgId(cur);
      sel.value = cur;
      if (hdrSel) hdrSel.value = cur;
      const activeOrg = orgs.find(o => o.id === cur);
      const profName = document.querySelector('.sb-profile div > div:first-child');
      const profAv = document.querySelector('.sb-avatar');
      if (activeOrg && profName) profName.textContent = activeOrg.name;
      if (activeOrg && profAv) profAv.textContent = (activeOrg.name || 'M')[0].toUpperCase();
      const onOrgPick = (v) => { this.setOrgId(v); location.reload(); };
      sel.onchange = () => onOrgPick(sel.value);
      if (hdrSel) hdrSel.onchange = () => onOrgPick(hdrSel.value);
    } else {
      const defOpt = '<option value="00000000-0000-0000-0000-000000000001">AVTARA Workspace</option>';
      sel.innerHTML = defOpt;
      if (hdrSel) hdrSel.innerHTML = defOpt;
    }
  }
};

(function () {
  const _origFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    if (typeof input === 'string' && input.startsWith('/')) {
      const base = window.AVTARA && window.AVTARA.apiBase();
      if (base) input = base + input;
    }
    return _origFetch(input, init);
  };
})();
