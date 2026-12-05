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
    await new Promise((r) => setTimeout(r, 520));
    spawnRipple(clampedX, clampedY);
  }

  // ── Deep Shadow DOM Utilities (Salesforce Lightning LWC Native & Synthetic) ──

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

  // NOTE: Intentionally does NOT reject elements off-screen (rect.top > innerHeight)
  // so Alex can find ANY field/button on a long Salesforce Details form and scrollIntoView!
  function isElementRendered(el) {
    if (!el || el.nodeType !== 1) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width < 4 || rect.height < 4) return false;
    const cs = window.getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden" || parseFloat(cs.opacity) === 0) return false;
    return true;
  }

  function walkDeepNodes(node, predicate, out, maxCount = 2000) {
    if (!node || out.length >= maxCount) return;
    const children = node.children || node.childNodes || [];
    for (const child of children) {
      if (!child || child.nodeType !== 1) continue;
      if (child === fab || child === cursor || child === banner) continue;
      if (isSubtreeHidden(child)) continue;

      if (predicate(child)) {
        out.push(child);
        if (out.length >= maxCount) return;
      }
      if (child.shadowRoot) {
        walkDeepNodes(child.shadowRoot, predicate, out, maxCount);
        if (out.length >= maxCount) return;
      }
      walkDeepNodes(child, predicate, out, maxCount);
      if (out.length >= maxCount) return;
    }
  }

  const INTERACTIVE_SEL =
    'button, a, input, textarea, select, [role="button"], [role="link"], [role="menuitem"], [role="tab"], [role="option"], [role="combobox"], .slds-path__link, .slds-tabs_default__link, .slds-tabs_scoped__link, lightning-button, lightning-input, lightning-textarea, lightning-combobox';

  function collectDeepInteractive(rootNode, out) {
    walkDeepNodes(rootNode, (el) => el.matches && el.matches(INTERACTIVE_SEL), out, 1800);
  }

  function humanizeApiName(apiName) {
    return (apiName || "")
      .replace(/__c$/i, "")
      .replace(/([a-z])([A-Z])/g, "$1 $2")
      .replace(/_/g, " ")
      .trim();
  }

  function getAssociatedLabelText(el) {
    try {
      const rootNode = el.getRootNode && el.getRootNode();
      if (el.id && rootNode && rootNode.querySelector) {
        const lbl = rootNode.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lbl && lbl.textContent) return lbl.textContent.replace(/^\*|\*$/g, "").replace(/\s+/g, " ").trim();
      }
      // Walk up inside ShadowRoot / LWC host for .slds-form-element__label or field-label
      let cur = el;
      for (let i = 0; i < 6 && cur; i++) {
        if (cur.getAttribute) {
          const fl = cur.getAttribute("field-label") || cur.getAttribute("label") || cur.getAttribute("data-label");
          if (fl) return fl.trim();
        }
        if (cur.querySelector) {
          const sl = cur.querySelector(".slds-form-element__label, label");
          if (sl && sl.textContent) return sl.textContent.replace(/^\*|\*$/g, "").replace(/\s+/g, " ").trim();
        }
        cur = cur.parentElement || (cur.getRootNode && cur.getRootNode().host) || null;
      }
    } catch (_) {}
    return "";
  }

  function getElementLabel(el) {
    const tag = el.tagName.toLowerCase();
    const isField = tag === "input" || tag === "textarea" || tag === "select" || el.getAttribute("role") === "combobox";
    if (isField) {
      const assoc = getAssociatedLabelText(el);
      if (assoc) return assoc;
    }
    const raw =
      el.getAttribute("field-label") ||
      el.getAttribute("data-label") ||
      el.getAttribute("title") ||
      el.getAttribute("aria-label") ||
      el.innerText ||
      el.getAttribute("placeholder") ||
      el.textContent ||
      humanizeApiName(el.getAttribute("name") || "") ||
      "";
    return raw.replace(/\s+/g, " ").trim();
  }

  function normTokens(s) {
    return (s || "")
      .toLowerCase()
      .replace(/__c\b/g, " ")
      .replace(/([a-z])([A-Z])/g, "$1 $2")
      .replace(/\b(tab|button|stage|link|field|option|record)\b/g, " ")
      .replace(/[^a-z0-9]+/g, " ")
      .trim()
      .split(/\s+/)
      .filter(Boolean)
      .map((w) => (w.length > 4 && w.endsWith("s") ? w.slice(0, -1) : w));
  }

  function scoreMatch(labelRaw, needleRaw) {
    const lbl = (labelRaw || "").replace(/^\*|\*$/g, "").toLowerCase().trim();
    const ndl = (needleRaw || "")
      .toLowerCase()
      .replace(/\b(tab|button|stage|link|field)\b$/g, "")
      .trim();
    if (!lbl || !ndl) return 0;
    if (lbl === ndl) return 130;
    if (lbl === needleRaw.toLowerCase().trim()) return 130;

    const lToks = normTokens(lbl);
    const nToks = normTokens(ndl);
    if (lToks.length && nToks.length && lToks.join(" ") === nToks.join(" ")) {
      return 120;
    }
    if (lbl.startsWith(ndl)) return 92;
    if (lbl.includes(ndl)) return 80;

    if (nToks.length > 0) {
      let hits = 0;
      for (const nt of nToks) {
        if (lToks.some((lt) => lt === nt || lt.startsWith(nt) || nt.startsWith(lt))) hits++;
      }
      const ratio = hits / nToks.length;
      if (ratio >= 1 && lToks.length <= nToks.length + 2) return 96;
      if (ratio >= 0.75) return 70;
    }
    return 0;
  }

  function listVisibleControlLabels(limit = 40) {
    const nodes = [];
    collectDeepInteractive(document.body || document.documentElement, nodes);
    const seen = new Set();
    const out = [];
    for (const el of nodes) {
      if (!isElementRendered(el)) continue;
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
      if (!isElementRendered(el)) continue;
      const aid = `av-${idx++}`;
      const tag = el.tagName.toLowerCase();
      const role = (el.getAttribute("role") || "").toLowerCase();
      const isInput =
        tag === "input" ||
        tag === "textarea" ||
        tag === "select" ||
        tag === "lightning-input" ||
        tag === "lightning-textarea" ||
        tag === "lightning-combobox" ||
        role === "combobox";
      if (wantInput && !isInput) continue;

      if (avtaraId && aid === avtaraId) return el;

      const lbl = getElementLabel(el);
      if (!lbl) continue;

      let score = scoreMatch(lbl, targetLabel);
      if (score <= 0) continue;

      if (role === "tab" || role === "option" || el.classList?.contains("slds-path__link")) score += 8;
      if (tag === "button" || tag === "a") score += 4;
      // Slightly prefer elements already in viewport when two labels are identical (e.g. sticky Save button)
      const rect = el.getBoundingClientRect();
      if (rect.top >= 0 && rect.bottom <= window.innerHeight) score += 3;

      const area = rect.width * rect.height;
      if (score > bestScore || (score === bestScore && area < bestArea)) {
        bestScore = score;
        bestArea = area;
        best = el;
      }
    }
    return bestScore >= 65 ? best : null;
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

  async function centerAndClick(el) {
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    await new Promise((r) => setTimeout(r, 260));
    const rect = el.getBoundingClientRect();
    clearHighlight();
    highlightedEl = el;
    el.classList.add("avtara-highlight-ring");
    await glideCursorTo(rect.left + rect.width / 2, rect.top + rect.height / 2);
    dispatchRealisticClick(el);
  }

  // ── Smart Salesforce & Web Scroll (handles .oneWorkspace / modals / inner containers!) ──

  function findBestScrollContainer() {
    // 1) Walk ancestors from center-screen element (handles open modals & split views!)
    let cur = deepElementFromPoint(Math.round(window.innerWidth * 0.5), Math.round(window.innerHeight * 0.55));
    while (cur && cur !== document.body && cur !== document.documentElement) {
      if (cur.scrollHeight > cur.clientHeight + 25) {
        const cs = window.getComputedStyle(cur);
        if (cs.overflowY === "auto" || cs.overflowY === "scroll" || cs.overflowY === "overlay") {
          return cur;
        }
      }
      cur = cur.parentElement || (cur.getRootNode && cur.getRootNode().host) || null;
    }

    // 2) Check known Salesforce Lightning scroll containers
    const sfSelectors = [
      ".slds-modal__content",
      ".oneWorkspace.active .scrollable",
      ".oneWorkspace.active",
      ".workspaceManager .scrollable",
      ".slds-template__container",
      ".uiScroller",
    ];
    for (const sel of sfSelectors) {
      const candidates = document.querySelectorAll(sel);
      for (const c of candidates) {
        if (isElementRendered(c) && c.scrollHeight > c.clientHeight + 25) {
          const cs = window.getComputedStyle(c);
          if (cs.overflowY === "auto" || cs.overflowY === "scroll" || cs.overflowY === "overlay") {
            return c;
          }
        }
      }
    }

    return document.scrollingElement || document.documentElement;
  }

  async function smartScroll(direction) {
    const down = String(direction || "down").toLowerCase() !== "up";
    const delta = down ? 520 : -520;
    await glideCursorTo(window.innerWidth * 0.52, window.innerHeight * 0.52);

    const scroller = findBestScrollContainer();
    const beforeWin = window.scrollY;
    const beforeEl = scroller ? scroller.scrollTop : 0;

    if (scroller && scroller !== document.documentElement && scroller !== document.body) {
      scroller.scrollBy({ top: delta, behavior: "smooth" });
    } else {
      window.scrollBy({ top: delta, behavior: "smooth" });
    }
    await new Promise((r) => setTimeout(r, 420));

    const moved = Math.round((scroller ? scroller.scrollTop - beforeEl : 0) || (window.scrollY - beforeWin));
    // Fallback if smooth scroll didn't move window/element
    if (moved === 0 && window.scrollY === beforeWin) {
      window.scrollBy(0, delta);
    }
    const finalTop = scroller ? scroller.scrollTop : window.scrollY;
    const maxTop = scroller ? Math.max(0, scroller.scrollHeight - scroller.clientHeight) : 0;
    return {
      ok: true,
      direction: down ? "down" : "up",
      moved_px: moved,
      at_top: finalTop <= 4,
      at_bottom: maxTop > 0 && finalTop >= maxTop - 8,
    };
  }

  // ── Salesforce Architect Navigation Router (CRM + New + Setup + Object Manager) ──

  function normalizeObjectApiName(raw) {
    const clean = (raw || "").trim();
    if (!clean) return "Opportunity";
    if (clean.endsWith("__c")) return clean;
    const map = {
      opportunities: "Opportunity",
      opportunity: "Opportunity",
      accounts: "Account",
      account: "Account",
      contacts: "Contact",
      contact: "Contact",
      leads: "Lead",
      lead: "Lead",
      cases: "Case",
      case: "Case",
      tasks: "Task",
      task: "Task",
      events: "Event",
      event: "Event",
      campaigns: "Campaign",
      campaign: "Campaign",
      contracts: "Contract",
      contract: "Contract",
      orders: "Order",
      order: "Order",
      quotes: "Quote",
      quote: "Quote",
      products: "Product2",
      product: "Product2",
      product2: "Product2",
      pricebooks: "Pricebook2",
      assets: "Asset",
      asset: "Asset",
    };
    const low = clean.toLowerCase().replace(/\s+/g, "");
    return map[low] || clean.charAt(0).toUpperCase() + clean.slice(1);
  }

  function resolveSalesforceRoute(args) {
    const rawTarget = (args.target || "").trim();
    const low = rawTarget.toLowerCase().replace(/[\s_-]+/g, "");
    const objName = args.object_name ? normalizeObjectApiName(args.object_name) : "";
    const section = (args.section || "Details").trim();

    let path = "";

    // 1) "New <Object>" shortcut, e.g. "New Opportunity", "New Lead"
    if (/^new\s+/i.test(rawTarget)) {
      const obj = normalizeObjectApiName(rawTarget.replace(/^new\s+/i, ""));
      path = `/lightning/o/${obj}/new`;
    }
    // 2) Object Manager deep links
    else if (low === "objectmanager" || objName) {
      if (objName) {
        const secMap = {
          details: "Details/view",
          fields: "FieldsAndRelationships/view",
          fieldsandrelationships: "FieldsAndRelationships/view",
          pagelayouts: "PageLayouts/view",
          lightningpages: "LightningPages/view",
          validationrules: "ValidationRules/view",
          apextriggers: "ApexTriggers/view",
          triggers: "ApexTriggers/view",
        };
        const sub = secMap[section.toLowerCase().replace(/\s+/g, "")] || "Details/view";
        path = `/lightning/setup/ObjectManager/${objName}/${sub}`;
      } else {
        path = "/lightning/setup/ObjectManager/home";
      }
    }
    // 3) Salesforce Setup & Admin / Developer pages
    else {
      const routes = {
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
        campaign: "/lightning/o/Campaign/list?filterName=Recent",
        campaigns: "/lightning/o/Campaign/list?filterName=Recent",
        order: "/lightning/o/Order/list?filterName=Recent",
        orders: "/lightning/o/Order/list?filterName=Recent",
        contract: "/lightning/o/Contract/list?filterName=Recent",
        contracts: "/lightning/o/Contract/list?filterName=Recent",
        product: "/lightning/o/Product2/list?filterName=Recent",
        products: "/lightning/o/Product2/list?filterName=Recent",
        product2: "/lightning/o/Product2/list?filterName=Recent",
        task: "/lightning/o/Task/home",
        tasks: "/lightning/o/Task/home",
        report: "/lightning/o/Report/home",
        reports: "/lightning/o/Report/home",
        dashboard: "/lightning/o/Dashboard/home",
        dashboards: "/lightning/o/Dashboard/home",
        chatter: "/lightning/page/chatter",
        home: "/lightning/page/home",
        setup: "/lightning/setup/SetupOneHome/home",
        flow: "/lightning/setup/Flows/home",
        flows: "/lightning/setup/Flows/home",
        processbuilder: "/lightning/setup/ProcessAutomation/home",
        approvalprocesses: "/lightning/setup/ApprovalProcesses/home",
        apex: "/lightning/setup/ApexClasses/home",
        apexclasses: "/lightning/setup/ApexClasses/home",
        apextriggers: "/lightning/setup/ApexTriggers/home",
        lwc: "/lightning/setup/LightningComponentBundles/home",
        lightningcomponents: "/lightning/setup/LightningComponentBundles/home",
        users: "/lightning/setup/ManageUsers/home",
        user: "/lightning/setup/ManageUsers/home",
        profiles: "/lightning/setup/EnhancedProfiles/home",
        profile: "/lightning/setup/EnhancedProfiles/home",
        permissionsets: "/lightning/setup/PermSets/home",
        permissionset: "/lightning/setup/PermSets/home",
        roles: "/lightning/setup/Roles/home",
        sharingsettings: "/lightning/setup/SecuritySharing/home",
        companyinformation: "/lightning/setup/CompanyProfileInfo/home",
        custommetadata: "/lightning/setup/CustomMetadata/home",
        customsettings: "/lightning/setup/CustomSettings/home",
        installedpackages: "/lightning/setup/ImportedPackage/home",
        deploymentstatus: "/lightning/setup/DeployStatus/home",
        debuglogs: "/lightning/setup/ApexDebugLogs/home",
        schemabuilder: "/lightning/setup/SchemaBuilder/home",
      };
      path = routes[low] || `/lightning/o/${normalizeObjectApiName(rawTarget)}/list?filterName=Recent`;
    }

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

  // ── Salesforce LWC Record Field Setter (Inline Edit + Input/Combobox + Verify + Save) ──

  function writeLwcInputValue(inputEl, textVal) {
    inputEl.focus();
    try {
      if (typeof inputEl.select === "function") inputEl.select();
      if (typeof inputEl.setSelectionRange === "function") {
        inputEl.setSelectionRange(0, (inputEl.value || "").length);
      }
    } catch (_) {}

    // 1) Native Chromium editing pipeline (triggers LWC synthetic/native @track reactivity!)
    let inserted = false;
    try {
      inserted = document.execCommand("insertText", false, textVal);
    } catch (_) {
      inserted = false;
    }

    // 2) Fallback / enforce exact value via native prototype setter
    if (!inserted || inputEl.value !== textVal) {
      const proto =
        inputEl.tagName.toLowerCase() === "textarea"
          ? window.HTMLTextAreaElement.prototype
          : window.HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
      if (setter) setter.call(inputEl, textVal);
      else inputEl.value = textVal;
    }

    // 3) Dispatch full LWC commit sequence (input -> change -> blur -> focusout)
    inputEl.dispatchEvent(
      new InputEvent("input", { bubbles: true, cancelable: true, composed: true, inputType: "insertText", data: textVal })
    );
    inputEl.dispatchEvent(new Event("change", { bubbles: true, cancelable: true, composed: true }));
    inputEl.dispatchEvent(new FocusEvent("blur", { bubbles: true, composed: true }));
    inputEl.dispatchEvent(new FocusEvent("focusout", { bubbles: true, composed: true }));
  }

  function unwrapInnerFieldControl(candidate) {
    if (!candidate) return null;
    const tag = candidate.tagName.toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select" || candidate.getAttribute("role") === "combobox") {
      return candidate;
    }
    if (candidate.shadowRoot) {
      const inner = candidate.shadowRoot.querySelector('input, textarea, select, button[role="combobox"], [role="combobox"]');
      if (inner) return inner;
    }
    const lightInner = candidate.querySelector?.('input, textarea, select, button[role="combobox"], [role="combobox"]');
    return lightInner || candidate;
  }

  async function setSalesforceField(fieldLabel, rawValue, shouldSave) {
    const val = String(rawValue ?? "");

    // Step 1: Check if an editable input/combobox for this field is ALREADY mounted
    let fieldCtrl = unwrapInnerFieldControl(findBestElement("", fieldLabel, true));

    // Step 2: If not in edit mode yet, click "Edit <fieldLabel>" inline pencil (or top "Edit" button)!
    if (!fieldCtrl) {
      let editBtn = findBestElement("", `Edit ${fieldLabel}`, false);
      if (!editBtn) {
        // Also search layout items matching field-label and grab their inline-edit button
        const layoutItems = [];
        walkDeepNodes(
          document.body || document.documentElement,
          (el) => {
            const fl = el.getAttribute && (el.getAttribute("field-label") || "");
            return fl && scoreMatch(fl, fieldLabel) >= 80;
          },
          layoutItems,
          50
        );
        for (const item of layoutItems) {
          const btns = [];
          collectDeepInteractive(item.shadowRoot || item, btns);
          editBtn = btns.find((b) => /edit/i.test(getElementLabel(b)));
          if (editBtn) break;
        }
      }
      if (!editBtn) {
        editBtn = findBestElement("", "Edit", false);
      }
      if (!editBtn) {
        return {
          ok: false,
          error: `Could not find field '${fieldLabel}' or an Edit button on this page. Make sure the Details tab is open.`,
          available_controls: listVisibleControlLabels(35),
        };
      }

      await centerAndClick(editBtn);
      // Wait for Salesforce Lightning Record Edit Form to render the <lightning-input>
      for (let attempt = 0; attempt < 8; attempt++) {
        await new Promise((r) => setTimeout(r, 250));
        fieldCtrl = unwrapInnerFieldControl(findBestElement("", fieldLabel, true));
        if (fieldCtrl) break;
      }
    }

    if (!fieldCtrl) {
      return {
        ok: false,
        error: `Opened edit mode, but could not find an input matching '${fieldLabel}'.`,
        available_controls: listVisibleControlLabels(40),
      };
    }

    // Step 3: Fill Picklist (combobox), Checkbox, or Text/Number/Date Input!
    await centerAndClick(fieldCtrl);
    const role = (fieldCtrl.getAttribute("role") || "").toLowerCase();
    const inputType = (fieldCtrl.getAttribute("type") || "").toLowerCase();

    let verifiedValue = "";

    if (role === "combobox" || fieldCtrl.tagName.toLowerCase() === "select") {
      await new Promise((r) => setTimeout(r, 380));
      const options = [];
      walkDeepNodes(
        document.body || document.documentElement,
        (el) =>
          el.matches &&
          el.matches('lightning-base-combobox-item, [role="option"]') &&
          isElementRendered(el),
        options,
        200
      );
      let bestOpt = null;
      let bestScore = -1;
      for (const opt of options) {
        const sc = scoreMatch(getElementLabel(opt) || opt.getAttribute("data-value") || "", val);
        if (sc > bestScore) {
          bestScore = sc;
          bestOpt = opt;
        }
      }
      if (!bestOpt || bestScore < 65) {
        return {
          ok: false,
          error: `Opened '${fieldLabel}' picklist, but option '${val}' was not found.`,
          available_options: options.slice(0, 20).map((o) => getElementLabel(o)),
        };
      }
      await centerAndClick(bestOpt);
      await new Promise((r) => setTimeout(r, 250));
      verifiedValue = getElementLabel(bestOpt) || val;
    } else if (inputType === "checkbox") {
      const wantChecked = /^(true|yes|1|checked|on)$/i.test(val.trim());
      if (Boolean(fieldCtrl.checked) !== wantChecked) {
        dispatchRealisticClick(fieldCtrl);
      }
      verifiedValue = String(Boolean(fieldCtrl.checked));
    } else {
      writeLwcInputValue(fieldCtrl, val);
      await new Promise((r) => setTimeout(r, 200));
      verifiedValue = String(fieldCtrl.value ?? "");
      if (verifiedValue !== val) {
        return {
          ok: false,
          error: `Tried typing '${val}' into '${fieldLabel}', but field value read back as '${verifiedValue}'.`,
        };
      }
    }

    // Step 4: Click Save if requested!
    let saved = false;
    if (shouldSave) {
      await new Promise((r) => setTimeout(r, 250));
      // Prefer Salesforce's dedicated SaveEdit button in <records-form-footer>
      const saveCandidates = [];
      walkDeepNodes(
        document.body || document.documentElement,
        (el) =>
          el.matches &&
          el.matches('button[name="SaveEdit"], lightning-button[data-target-selection-name*="SaveEdit"], button') &&
          isElementRendered(el),
        saveCandidates,
        400
      );
      let saveBtn =
        saveCandidates.find((b) => b.getAttribute("name") === "SaveEdit") ||
        saveCandidates.find((b) => getElementLabel(b).toLowerCase() === "save") ||
        findBestElement("", "Save", false);

      if (!saveBtn) {
        return {
          ok: false,
          field_set: true,
          actual_value: verifiedValue,
          error: `Set '${fieldLabel}' to '${verifiedValue}', but could not find the Save button.`,
        };
      }
      await centerAndClick(saveBtn);
      await new Promise((r) => setTimeout(r, 1100));
      saved = true;
    }

    return {
      ok: true,
      field: fieldLabel,
      actual_value: verifiedValue,
      saved,
    };
  }

  // ── Action Dispatcher ──

  async function execAction(tool, args) {
    if (tool === "copilot_open_salesforce_page") {
      const launcher = findBestElement("", "App Launcher", false);
      if (launcher) {
        const rect = launcher.getBoundingClientRect();
        await glideCursorTo(rect.left + rect.width / 2, rect.top + rect.height / 2);
      } else {
        await glideCursorTo(36, 68);
      }
      const dest = resolveSalesforceRoute(args || {});
      window.location.assign(dest);
      return { ok: true, navigated_to: dest };
    }

    if (tool === "copilot_set_salesforce_field") {
      return await setSalesforceField(args.field_label, args.value, Boolean(args.save));
    }

    if (tool === "copilot_scroll_page") {
      return await smartScroll(args.direction);
    }

    if (tool === "copilot_click_element") {
      const el = findBestElement(args.avtara_id, args.label, false);
      if (!el) {
        return {
          ok: false,
          error: `Could not find button/tab '${args.label || args.avtara_id}'.`,
          available_controls: listVisibleControlLabels(40),
        };
      }
      await centerAndClick(el);
      await new Promise((r) => setTimeout(r, 380));
      return {
        ok: true,
        clicked: getElementLabel(el) || args.label,
        available_controls: listVisibleControlLabels(35),
      };
    }

    if (tool === "copilot_type_text") {
      const el = unwrapInnerFieldControl(findBestElement(args.avtara_id, args.label, true));
      if (!el) {
        return { ok: false, error: `Could not find input '${args.label || args.avtara_id}'.` };
      }
      await centerAndClick(el);
      const val = String(args.text || "");
      writeLwcInputValue(el, val);
      if (args.press_enter) {
        const kOpts = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, composed: true };
        el.dispatchEvent(new KeyboardEvent("keydown", kOpts));
        el.dispatchEvent(new KeyboardEvent("keypress", kOpts));
        el.dispatchEvent(new KeyboardEvent("keyup", kOpts));
      }
      return { ok: true, typed: val, actual_value: el.value, into: args.label };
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
