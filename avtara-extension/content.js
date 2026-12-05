(() => {
  if (window.__AVTARA_CONTENT_V2__) return;
  window.__AVTARA_CONTENT_V2__ = true;

  // Floating AV launcher button
  const fab = document.createElement("button");
  fab.id = "avtara-fab";
  fab.type = "button";
  fab.title = "Open AVTARA Live Copilot Side Panel";
  fab.textContent = "AV";
  document.documentElement.appendChild(fab);

  // Remote-control indicator pill
  const banner = document.createElement("div");
  banner.id = "avtara-remote-banner";
  banner.innerHTML = `<span class="dot"></span><span>Alex Cursor Active — press <b>ESC</b> anytime to pause mouse</span>`;
  document.documentElement.appendChild(banner);

  // AnyDesk-style Alex Virtual Cursor
  const cursor = document.createElement("div");
  cursor.id = "avtara-anydesk-cursor";
  cursor.innerHTML = `
    <svg width="26" height="26" viewBox="0 0 24 24" fill="none">
      <path d="M4 2L20 10.5L12.5 13L9.5 20.5L4 2Z" fill="#4F46E5" stroke="#FFFFFF" stroke-width="2" stroke-linejoin="round"/>
    </svg>
    <div class="avtara-cursor-tag">Alex</div>
  `;
  document.documentElement.appendChild(cursor);

  let highlightedEl = null;

  fab.addEventListener("click", () => {
    try {
      chrome.runtime.sendMessage({ type: "AVTARA_OPEN_SIDEPANEL" });
    } catch (_) {}
  });

  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && cursor.classList.contains("visible")) {
      cursor.classList.remove("visible");
      banner.classList.remove("visible");
      clearHighlight();
      try {
        chrome.runtime.sendMessage({ type: "AVTARA_ESC_STOP" });
      } catch (_) {}
    }
  });

  function clearHighlight() {
    if (highlightedEl) {
      highlightedEl.classList.remove("avtara-highlight-ring");
      highlightedEl = null;
    }
  }

  function spawnRipple(x, y) {
    const r = document.createElement("div");
    r.className = "avtara-click-ripple";
    r.style.left = `${x}px`;
    r.style.top = `${y}px`;
    document.documentElement.appendChild(r);
    setTimeout(() => r.remove(), 600);
  }

  async function glideCursorTo(x, y) {
    cursor.classList.add("visible");
    banner.classList.add("visible");
    const clampedX = Math.max(8, Math.min(window.innerWidth - 24, Math.round(x)));
    const clampedY = Math.max(8, Math.min(window.innerHeight - 24, Math.round(y)));
    cursor.style.transform = `translate(${clampedX}px, ${clampedY}px)`;
    await new Promise((r) => setTimeout(r, 600));
    spawnRipple(clampedX, clampedY);
  }

  // Deep Shadow DOM walker for Salesforce Lightning Web Components (skips hidden background views!)
  function isSubtreeHidden(el) {
    if (!el || el.nodeType !== 1) return false;
    if (el.hidden) return true;
    if (el.getAttribute("aria-hidden") === "true") return true;
    const cls = el.className;
    if (typeof cls === "string" && (cls.includes("slds-hide") || cls.includes("windowViewMode-hidden"))) {
      return true;
    }
    const cs = window.getComputedStyle(el);
    if (cs.display === "none") return true;
    return false;
  }

  function isElementVisible(el) {
    const rect = el.getBoundingClientRect();
    if (rect.width < 6 || rect.height < 6) return false;
    if (rect.bottom <= 0 || rect.top >= window.innerHeight) return false;
    if (rect.right <= 0 || rect.left >= window.innerWidth) return false;
    const cs = window.getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden" || parseFloat(cs.opacity) === 0) return false;
    return true;
  }

  function collectDeepInteractive(node, out) {
    if (!node || out.length >= 1500) return;
    const selector =
      'button, a, input, textarea, select, [role="button"], [role="link"], [role="menuitem"], [role="tab"], [role="option"], .slds-path__link, .slds-tabs_default__link, .slds-tabs_scoped__link, lightning-button, lightning-input';

    const children = node.children || node.childNodes || [];
    for (const child of children) {
      if (!child || child.nodeType !== 1) continue;
      if (child === fab || child === cursor || child === banner) continue;
      if (isSubtreeHidden(child)) continue;

      if (child.matches && child.matches(selector)) {
        out.push(child);
        if (out.length >= 1500) return;
      }
      if (child.shadowRoot) {
        collectDeepInteractive(child.shadowRoot, out);
        if (out.length >= 1500) return;
      }
      collectDeepInteractive(child, out);
      if (out.length >= 1500) return;
    }
  }

  function getElementLabel(el) {
    const raw =
      el.getAttribute("data-label") ||
      el.getAttribute("title") ||
      el.getAttribute("aria-label") ||
      el.innerText ||
      el.getAttribute("placeholder") ||
      el.textContent ||
      el.getAttribute("name") ||
      "";
    return raw.replace(/\s+/g, " ").trim();
  }

  function normTokens(s) {
    return (s || "")
      .toLowerCase()
      .replace(/\b(tab|button|stage|link|field|option)\b/g, " ")
      .replace(/[^a-z0-9]+/g, " ")
      .trim()
      .split(/\s+/)
      .filter(Boolean)
      .map((w) => (w.length > 4 && w.endsWith("s") ? w.slice(0, -1) : w));
  }

  function scoreMatch(labelRaw, needleRaw) {
    const lbl = (labelRaw || "").toLowerCase().trim();
    const ndl = (needleRaw || "")
      .toLowerCase()
      .replace(/\b(tab|button|stage|link)\b$/g, "")
      .trim();
    if (!lbl || !ndl) return 0;
    if (lbl === ndl) return 120;
    if (lbl === needleRaw.toLowerCase().trim()) return 120;

    const lToks = normTokens(lbl);
    const nToks = normTokens(ndl);
    if (lToks.length && nToks.length && lToks.join(" ") === nToks.join(" ")) {
      return 112; // e.g. "need analysis" == "needs analysis"!
    }
    if (lbl.startsWith(ndl)) return 90;
    if (lbl.includes(ndl)) return 78;

    if (nToks.length > 0) {
      let hits = 0;
      for (const nt of nToks) {
        if (lToks.some((lt) => lt === nt || lt.startsWith(nt) || nt.startsWith(lt))) hits++;
      }
      const ratio = hits / nToks.length;
      if (ratio >= 1 && lToks.length <= nToks.length + 2) return 95;
      if (ratio >= 0.75) return 68;
    }
    return 0;
  }

  function listVisibleControlLabels(limit = 40) {
    const nodes = [];
    collectDeepInteractive(document.body || document.documentElement, nodes);
    const seen = new Set();
    const out = [];
    for (const el of nodes) {
      if (!isElementVisible(el)) continue;
      const lbl = getElementLabel(el).slice(0, 50);
      if (!lbl || seen.has(lbl)) continue;
      seen.add(lbl);
      out.push(lbl);
      if (out.length >= limit) break;
    }
    return out;
  }

  function findBestElement(avtaraId, targetLabel, wantInput = false) {
    const nodes = [];
    collectDeepInteractive(document.body || document.documentElement, nodes);
    let best = null;
    let bestScore = -1;
    let bestArea = Infinity;

    let idx = 0;
    for (const el of nodes) {
      if (!isElementVisible(el)) continue;
      const aid = `av-${idx++}`;
      const tag = el.tagName.toLowerCase();
      const isInput = tag === "input" || tag === "textarea" || tag === "lightning-input" || tag === "select";
      if (wantInput && !isInput) continue;

      if (avtaraId && aid === avtaraId) {
        return el;
      }

      const lbl = getElementLabel(el);
      if (!lbl && !isInput) continue;

      let score = scoreMatch(lbl, targetLabel);
      if (score <= 0) continue;

      // Boost real interactive tabs, path stages, and buttons over generic wrappers
      const role = (el.getAttribute("role") || "").toLowerCase();
      if (role === "tab" || role === "option" || el.classList?.contains("slds-path__link")) score += 8;
      if (tag === "a" || tag === "button") score += 4;

      const rect = el.getBoundingClientRect();
      const area = rect.width * rect.height;
      if (score > bestScore || (score === bestScore && area < bestArea)) {
        bestScore = score;
        bestArea = area;
        best = el;
      }
    }
    return bestScore >= 60 ? best : null;
  }

  function deepElementFromPoint(x, y) {
    let el = document.elementFromPoint(x, y);
    let guard = 0;
    while (el && el.shadowRoot && typeof el.shadowRoot.elementFromPoint === "function" && guard++ < 15) {
      const inner = el.shadowRoot.elementFromPoint(x, y);
      if (!inner || inner === el) break;
      el = inner;
    }
    return el;
  }

  function dispatchRealisticClick(el) {
    const rect = el.getBoundingClientRect();
    const cx = Math.round(rect.left + rect.width / 2);
    const cy = Math.round(rect.top + rect.height / 2);
    const hit = deepElementFromPoint(cx, cy) || el;
    const opts = {
      bubbles: true,
      cancelable: true,
      composed: true,
      clientX: cx,
      clientY: cy,
      screenX: cx,
      screenY: cy,
      button: 0,
      buttons: 1,
      view: window,
    };

    for (const target of hit !== el ? [hit, el] : [el]) {
      try {
        target.dispatchEvent(new PointerEvent("pointerover", opts));
        target.dispatchEvent(new MouseEvent("mouseover", opts));
        target.dispatchEvent(new PointerEvent("pointerdown", opts));
        target.dispatchEvent(new MouseEvent("mousedown", opts));
        if (typeof target.focus === "function") target.focus({ preventScroll: true });
        target.dispatchEvent(new PointerEvent("pointerup", opts));
        target.dispatchEvent(new MouseEvent("mouseup", opts));
        target.dispatchEvent(new MouseEvent("click", opts));
      } catch (_) {}
    }
    if (typeof el.click === "function") {
      try {
        el.click();
      } catch (_) {}
    }
  }

  function resolveSalesforceRoute(rawTarget) {
    const t = (rawTarget || "").trim().toLowerCase().replace(/\s+/g, "");
    const map = {
      opportunity: "/lightning/o/Opportunity/list?filterName=Recent",
      opportunities: "/lightning/o/Opportunity/list?filterName=Recent",
      account: "/lightning/o/Account/list?filterName=Recent",
      accounts: "/lightning/o/Account/list?filterName=Recent",
      contact: "/lightning/o/Contact/list?filterName=Recent",
      contacts: "/lightning/o/Contact/list?filterName=Recent",
      lead: "/lightning/o/Lead/list?filterName=Recent",
      leads: "/lightning/o/Lead/list?filterName=Recent",
      case: "/lightning/o/Case/list?filterName=Recent",
      cases: "/lightning/o/Case/list?filterName=Recent",
      task: "/lightning/o/Task/home",
      tasks: "/lightning/o/Task/home",
      report: "/lightning/o/Report/home",
      reports: "/lightning/o/Report/home",
      dashboard: "/lightning/o/Dashboard/home",
      dashboards: "/lightning/o/Dashboard/home",
      flow: "/lightning/setup/Flows/home",
      flows: "/lightning/setup/Flows/home",
      objectmanager: "/lightning/setup/ObjectManager/home",
      setup: "/lightning/setup/SetupOneHome/home",
      home: "/lightning/page/home",
    };
    const path = map[t] || `/lightning/o/${(rawTarget || "Opportunity").trim()}/home`;

    // Convert *.develop.my.salesforce-setup.com -> *.develop.lightning.force.com for CRM object tabs!
    let origin = window.location.origin;
    if (!path.startsWith("/lightning/setup/")) {
      if (origin.includes(".my.salesforce-setup.com")) {
        origin = origin.replace(".my.salesforce-setup.com", ".lightning.force.com");
      } else if (origin.includes(".my.salesforce.com")) {
        origin = origin.replace(".my.salesforce.com", ".lightning.force.com");
      }
    }
    return `${origin}${path}`;
  }

  async function execAction(tool, args) {
    if (tool === "copilot_open_salesforce_page") {
      // Visually glide Alex cursor to the top-left App Launcher area first (AnyDesk feel!)
      const launcher = findBestElement("", "App Launcher", false);
      if (launcher) {
        const rect = launcher.getBoundingClientRect();
        await glideCursorTo(rect.left + rect.width / 2, rect.top + rect.height / 2);
      } else {
        await glideCursorTo(36, 68);
      }
      const dest = resolveSalesforceRoute(args.target);
      window.location.assign(dest);
      return { ok: true, navigated_to: dest };
    }

    if (tool === "copilot_scroll_page") {
      const down = String(args.direction || "down").toLowerCase() !== "up";
      await glideCursorTo(window.innerWidth * 0.55, window.innerHeight * 0.5);
      window.scrollBy({ top: down ? 460 : -460, behavior: "smooth" });
      return { ok: true, scrolled: down ? "down" : "up" };
    }

    if (tool === "copilot_click_element") {
      const el = findBestElement(args.avtara_id, args.label, false);
      if (!el) {
        return {
          ok: false,
          error: `Could not find visible button/tab matching '${args.label || args.avtara_id}'.`,
          available_controls: listVisibleControlLabels(40),
        };
      }
      el.scrollIntoView({ behavior: "smooth", block: "center" });
      await new Promise((r) => setTimeout(r, 240));
      const rect = el.getBoundingClientRect();
      clearHighlight();
      highlightedEl = el;
      el.classList.add("avtara-highlight-ring");
      await glideCursorTo(rect.left + rect.width / 2, rect.top + rect.height / 2);
      dispatchRealisticClick(el);
      await new Promise((r) => setTimeout(r, 380));
      return {
        ok: true,
        clicked: getElementLabel(el) || args.label,
        available_controls: listVisibleControlLabels(35),
      };
    }

    if (tool === "copilot_type_text") {
      let el = findBestElement(args.avtara_id, args.label, true);
      if (el && el.tagName.toLowerCase() === "lightning-input" && el.shadowRoot) {
        el = el.shadowRoot.querySelector("input, textarea") || el;
      }
      if (!el) {
        return { ok: false, error: `Could not find input field matching '${args.label || args.avtara_id}'.` };
      }
      el.scrollIntoView({ behavior: "smooth", block: "center" });
      await new Promise((r) => setTimeout(r, 220));
      const rect = el.getBoundingClientRect();
      clearHighlight();
      highlightedEl = el;
      el.classList.add("avtara-highlight-ring");
      await glideCursorTo(rect.left + rect.width / 2, rect.top + rect.height / 2);
      dispatchRealisticClick(el);
      el.focus();

      const val = String(args.text || "");
      const proto = Object.getPrototypeOf(el);
      const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
      if (setter) setter.call(el, val);
      else el.value = val;

      el.dispatchEvent(new InputEvent("input", { bubbles: true, composed: true, data: val }));
      el.dispatchEvent(new Event("change", { bubbles: true, composed: true }));
      el.dispatchEvent(new KeyboardEvent("keyup", { key: val.slice(-1) || "a", bubbles: true, composed: true }));

      if (args.press_enter) {
        const kOpts = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, composed: true };
        el.dispatchEvent(new KeyboardEvent("keydown", kOpts));
        el.dispatchEvent(new KeyboardEvent("keypress", kOpts));
        el.dispatchEvent(new KeyboardEvent("keyup", kOpts));
      }
      return { ok: true, typed: val, into: args.label };
    }

    return { ok: false, error: `Unknown tool: ${tool}` };
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg?.type === "AVTARA_PING") {
      sendResponse({ ok: true });
      return false;
    }
    if (msg?.type === "AVTARA_SET_CURSOR_VISIBLE") {
      if (msg.visible) {
        cursor.classList.add("visible");
        banner.classList.add("visible");
      } else {
        cursor.classList.remove("visible");
        banner.classList.remove("visible");
        clearHighlight();
      }
      sendResponse({ ok: true });
      return false;
    }
    if (msg?.type === "AVTARA_EXEC_ACTION") {
      execAction(msg.tool, msg.args || {})
        .then((res) => sendResponse(res))
        .catch((err) => sendResponse({ ok: false, error: String(err?.message || err) }));
      return true;
    }
  });
})();
