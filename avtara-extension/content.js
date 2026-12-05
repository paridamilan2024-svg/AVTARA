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

  // Deep Shadow DOM walker for Salesforce Lightning Web Components
  function collectDeepInteractive(node, out) {
    if (!node || out.length >= 250) return;
    const selector =
      'button, a, input, textarea, select, [role="button"], [role="link"], [role="menuitem"], [role="tab"], [role="option"], lightning-button, lightning-input';
    if (node.querySelectorAll) {
      for (const el of node.querySelectorAll(selector)) {
        if (el === fab || cursor.contains(el) || banner.contains(el)) continue;
        out.push(el);
        if (out.length >= 250) return;
      }
      for (const el of node.querySelectorAll("*")) {
        if (el.shadowRoot) {
          collectDeepInteractive(el.shadowRoot, out);
          if (out.length >= 250) return;
        }
      }
    }
  }

  function getElementLabel(el) {
    return (
      el.innerText ||
      el.getAttribute("aria-label") ||
      el.getAttribute("title") ||
      el.getAttribute("placeholder") ||
      el.getAttribute("data-label") ||
      el.textContent ||
      el.getAttribute("name") ||
      ""
    )
      .replace(/\s+/g, " ")
      .trim();
  }

  function findBestElement(avtaraId, targetLabel, wantInput = false) {
    const nodes = [];
    collectDeepInteractive(document, nodes);
    const needle = (targetLabel || "").trim().toLowerCase();
    let best = null;
    let bestScore = -1;

    let idx = 0;
    for (const el of nodes) {
      const rect = el.getBoundingClientRect();
      if (rect.width < 6 || rect.height < 6) continue;
      if (rect.bottom < 0 || rect.top > window.innerHeight) continue;
      const aid = `av-${idx++}`;
      const tag = el.tagName.toLowerCase();
      const isInput = tag === "input" || tag === "textarea" || tag === "lightning-input";
      if (wantInput && !isInput) continue;

      if (avtaraId && aid === avtaraId) {
        return el;
      }

      if (!needle) continue;
      const lbl = getElementLabel(el).toLowerCase();
      if (!lbl && !isInput) continue;

      let score = 0;
      if (lbl === needle) score = 100;
      else if (lbl.startsWith(needle)) score = 80;
      else if (lbl.includes(needle)) score = 60;
      else if (needle.includes(lbl) && lbl.length >= 3) score = 40;

      if (score > bestScore) {
        bestScore = score;
        best = el;
      }
    }
    return bestScore >= 40 ? best : null;
  }

  function dispatchRealisticClick(el) {
    const rect = el.getBoundingClientRect();
    const cx = rect.left + rect.width / 2;
    const cy = rect.top + rect.height / 2;
    const opts = { bubbles: true, cancelable: true, composed: true, clientX: cx, clientY: cy, view: window };
    el.dispatchEvent(new PointerEvent("pointerdown", opts));
    el.dispatchEvent(new MouseEvent("mousedown", opts));
    el.dispatchEvent(new PointerEvent("pointerup", opts));
    el.dispatchEvent(new MouseEvent("mouseup", opts));
    el.dispatchEvent(new MouseEvent("click", opts));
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
        return { ok: false, error: `Could not find visible button/link matching '${args.label || args.avtara_id}'.` };
      }
      el.scrollIntoView({ behavior: "smooth", block: "center" });
      await new Promise((r) => setTimeout(r, 220));
      const rect = el.getBoundingClientRect();
      clearHighlight();
      highlightedEl = el;
      el.classList.add("avtara-highlight-ring");
      await glideCursorTo(rect.left + rect.width / 2, rect.top + rect.height / 2);
      dispatchRealisticClick(el);
      return { ok: true, clicked: getElementLabel(el) || args.label };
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
