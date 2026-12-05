(() => {
  if (window.__AVTARA_CONTENT_V2__) return;
  window.__AVTARA_CONTENT_V2__ = true;

  const IS_TOP_FRAME = window === window.top;

  let fab = null;
  let banner = null;
  let cursor = null;
  let highlightedEl = null;

  if (IS_TOP_FRAME) {
    fab = document.createElement("button");
    fab.id = "avtara-fab";
    fab.type = "button";
    fab.title = "Open AVTARA Live Copilot Side Panel";
    fab.textContent = "AV";
    document.documentElement.appendChild(fab);

    banner = document.createElement("div");
    banner.id = "avtara-remote-banner";
    banner.innerHTML = `<span class="dot"></span><span>Alex Cursor Active — press <b>ESC</b> anytime to pause mouse</span>`;
    document.documentElement.appendChild(banner);

    cursor = document.createElement("div");
    cursor.id = "avtara-anydesk-cursor";
    cursor.innerHTML = `
      <svg width="26" height="26" viewBox="0 0 24 24" fill="none">
        <path d="M4 2L20 10.5L12.5 13L9.5 20.5L4 2Z" fill="#4F46E5" stroke="#FFFFFF" stroke-width="2" stroke-linejoin="round"/>
      </svg>
      <div class="avtara-cursor-tag">Alex</div>
    `;
    document.documentElement.appendChild(cursor);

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
  }

  function clearHighlight() {
    if (highlightedEl) {
      try {
        highlightedEl.classList.remove("avtara-highlight-ring");
      } catch (_) {}
      highlightedEl = null;
    }
  }

  function spawnRipple(x, y) {
    if (!IS_TOP_FRAME) return;
    const r = document.createElement("div");
    r.className = "avtara-click-ripple";
    r.style.left = `${x}px`;
    r.style.top = `${y}px`;
    document.documentElement.appendChild(r);
    setTimeout(() => r.remove(), 600);
  }

  async function glideCursorTo(x, y) {
    if (!IS_TOP_FRAME || !cursor || !banner) {
      await new Promise((r) => setTimeout(r, 150));
      return;
    }
    cursor.classList.add("visible");
    banner.classList.add("visible");
    const clampedX = Math.max(8, Math.min(window.innerWidth - 24, Math.round(x)));
    const clampedY = Math.max(8, Math.min(window.innerHeight - 24, Math.round(y)));
    cursor.style.transform = `translate(${clampedX}px, ${clampedY}px)`;
    await new Promise((r) => setTimeout(r, 480));
    spawnRipple(clampedX, clampedY);
  }

  // ── Deep Shadow DOM + Same-Origin Setup <iframe> Walker ──

  const BUTTON_INPUT_TYPES = new Set(["button", "submit", "reset", "image"]);

  function isButtonLikeInput(el) {
    return el.tagName?.toLowerCase() === "input" && BUTTON_INPUT_TYPES.has((el.getAttribute("type") || "").toLowerCase());
  }

  function isFieldControl(el) {
    if (!el || !el.tagName) return false;
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute("type") || "").toLowerCase();
    const role = (el.getAttribute("role") || "").toLowerCase();
    if (tag === "input") return !BUTTON_INPUT_TYPES.has(type) && type !== "hidden";
    if (
      tag === "textarea" ||
      tag === "select" ||
      tag === "lightning-input" ||
      tag === "lightning-textarea" ||
      tag === "lightning-combobox" ||
      role === "combobox"
    ) {
      return true;
    }
    return false;
  }

  function isSubtreeHidden(el) {
    if (!el || el.nodeType !== 1) return false;
    if (el.hidden) return true;
    if (el.getAttribute("aria-hidden") === "true") return true;
    const cls = el.className;
    if (typeof cls === "string" && (cls.includes("slds-hide") || cls.includes("windowViewMode-hidden"))) {
      return true;
    }
    const win = el.ownerDocument?.defaultView || window;
    const cs = win.getComputedStyle(el);
    if (cs.display === "none") return true;
    return false;
  }

  function isElementRendered(el) {
    if (!el || el.nodeType !== 1) return false;
    if ((el.getAttribute("type") || "").toLowerCase() === "hidden") return false;
    const rect = el.getBoundingClientRect();
    if (rect.width < 4 || rect.height < 4) return false;
    const win = el.ownerDocument?.defaultView || window;
    const cs = win.getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden" || parseFloat(cs.opacity) === 0) return false;
    return true;
  }

  // Map each discovered element inside a same-origin iframe to its top-window (offsetX, offsetY)
  let elementFrameOffsets = new WeakMap();

  function walkDeepNodes(node, predicate, out, maxCount = 2400, offsetX = 0, offsetY = 0) {
    if (!node || out.length >= maxCount) return;
    const children = node.children || node.childNodes || [];
    for (const child of children) {
      if (!child || child.nodeType !== 1) continue;
      if (child === fab || child === cursor || child === banner) continue;
      if (isSubtreeHidden(child)) continue;

      if (predicate(child)) {
        elementFrameOffsets.set(child, { x: offsetX, y: offsetY });
        out.push(child);
        if (out.length >= maxCount) return;
      }

      // Pierce Salesforce LWC Shadow DOM (<force-aloha-page>, <lightning-input>, <lightning-tab-bar>, etc.)
      if (child.shadowRoot) {
        walkDeepNodes(child.shadowRoot, predicate, out, maxCount, offsetX, offsetY);
        if (out.length >= maxCount) return;
      }

      // Pierce Salesforce Setup / Classic Aloha Same-Origin <iframe>s!
      if (child.tagName === "IFRAME" && isElementRendered(child)) {
        try {
          const idoc = child.contentDocument;
          if (idoc && (idoc.body || idoc.documentElement)) {
            const irect = child.getBoundingClientRect();
            walkDeepNodes(
              idoc.body || idoc.documentElement,
              predicate,
              out,
              maxCount,
              offsetX + irect.left,
              offsetY + irect.top
            );
            if (out.length >= maxCount) return;
          }
        } catch (_) {
          // Cross-origin iframe — handled via all_frames fallback if needed
        }
      }

      walkDeepNodes(child, predicate, out, maxCount, offsetX, offsetY);
      if (out.length >= maxCount) return;
    }
  }

  function getScreenCenter(el) {
    const rect = el.getBoundingClientRect();
    const off = elementFrameOffsets.get(el) || { x: 0, y: 0 };
    return {
      cx: Math.round(off.x + rect.left + rect.width / 2),
      cy: Math.round(off.y + rect.top + rect.height / 2),
      localX: Math.round(rect.left + rect.width / 2),
      localY: Math.round(rect.top + rect.height / 2),
    };
  }

  const INTERACTIVE_SEL =
    'button, a, input, textarea, select, [role="button"], [role="link"], [role="menuitem"], [role="tab"], [role="option"], [role="combobox"], .slds-path__link, .slds-tabs_default__link, .slds-tabs_scoped__link, lightning-button, lightning-input, lightning-textarea, lightning-combobox';

  function collectDeepInteractive(rootNode, out) {
    walkDeepNodes(rootNode, (el) => el.matches && el.matches(INTERACTIVE_SEL), out, 2200, 0, 0);
  }

  function humanizeApiName(apiName) {
    return (apiName || "")
      .replace(/__c$/i, "")
      .replace(/__mdt$/i, "")
      .replace(/([a-z])([A-Z])/g, "$1 $2")
      .replace(/_/g, " ")
      .trim();
  }

  function cleanLabelString(s) {
    return (s || "")
      .replace(/^\*+|\*+$/g, "")
      .replace(/\s+/g, " ")
      .trim();
  }

  function getAssociatedLabelText(el) {
    try {
      const rootNode = (el.getRootNode && el.getRootNode()) || el.ownerDocument;
      if (el.id && rootNode && rootNode.querySelector) {
        const lbl = rootNode.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lbl && lbl.textContent) return cleanLabelString(lbl.textContent);
      }
      // Classic Salesforce Setup table layout: <td class="labelCol"><label>Label</label></td><td class="dataCol"><input></td>
      const td = el.closest && el.closest("td.dataCol, td.data2Col");
      if (td && td.previousElementSibling && td.previousElementSibling.matches("td.labelCol")) {
        const txt = cleanLabelString(td.previousElementSibling.textContent);
        if (txt) return txt;
      }
      // Lightning LWC parent host attributes / .slds-form-element__label
      let cur = el;
      for (let i = 0; i < 6 && cur; i++) {
        if (cur.getAttribute) {
          const fl = cur.getAttribute("field-label") || cur.getAttribute("label") || cur.getAttribute("data-label");
          if (fl) return cleanLabelString(fl);
        }
        if (cur.querySelector) {
          const sl = cur.querySelector(".slds-form-element__label, label");
          if (sl && sl.textContent) return cleanLabelString(sl.textContent);
        }
        cur = cur.parentElement || (cur.getRootNode && cur.getRootNode().host) || null;
      }
    } catch (_) {}
    return "";
  }

  function getElementLabel(el) {
    // Classic Salesforce Setup buttons: <input type="button" value="New Custom Metadata Type"> or <input type="submit" value=" Save ">
    if (isButtonLikeInput(el)) {
      return cleanLabelString(el.value || el.getAttribute("value") || el.getAttribute("title") || el.getAttribute("name") || "");
    }
    const type = (el.getAttribute("type") || "").toLowerCase();
    if (isFieldControl(el) || type === "radio" || type === "checkbox") {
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
      humanizeApiName(el.getAttribute("name") || el.id || "") ||
      "";
    return cleanLabelString(raw);
  }

  function normTokens(s) {
    return (s || "")
      .toLowerCase()
      .replace(/__(c|mdt)\b/g, " ")
      .replace(/([a-z])([A-Z])/g, "$1 $2")
      .replace(/\b(tab|button|stage|link|field|option|record)\b/g, " ")
      .replace(/[^a-z0-9]+/g, " ")
      .trim()
      .split(/\s+/)
      .filter(Boolean)
      .map((w) => (w.length > 4 && w.endsWith("s") ? w.slice(0, -1) : w));
  }

  function scoreMatch(labelRaw, needleRaw) {
    const lbl = cleanLabelString(labelRaw).toLowerCase();
    const ndl = cleanLabelString(needleRaw)
      .toLowerCase()
      .replace(/\b(tab|button|stage|link|field)\b$/g, "")
      .trim();
    if (!lbl || !ndl) return 0;
    if (lbl === ndl) return 140;
    if (lbl === cleanLabelString(needleRaw).toLowerCase()) return 140;

    const lToks = normTokens(lbl);
    const nToks = normTokens(ndl);
    if (lToks.length && nToks.length && lToks.join(" ") === nToks.join(" ")) {
      return 128;
    }
    // IMPORTANT: Do NOT give high score to "Plural Label" when searching for "Label"!
    if (lbl.startsWith(ndl)) return lToks.length === nToks.length ? 115 : 86;
    if (lbl.includes(ndl)) return lToks.length <= nToks.length + 1 ? 82 : 68;

    if (nToks.length > 0) {
      let hits = 0;
      for (const nt of nToks) {
        if (lToks.some((lt) => lt === nt || lt.startsWith(nt) || nt.startsWith(lt))) hits++;
      }
      const ratio = hits / nToks.length;
      if (ratio >= 1 && lToks.length <= nToks.length + 2) return 95;
      if (ratio >= 0.75) return 70;
    }
    return 0;
  }

  function listVisibleControlLabels(limit = 45) {
    const nodes = [];
    collectDeepInteractive(document.body || document.documentElement, nodes);
    const seen = new Set();
    const out = [];
    for (const el of nodes) {
      if (!isElementRendered(el)) continue;
      const lbl = getElementLabel(el).slice(0, 55);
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
      const isInput = isFieldControl(el);
      if (wantInput && !isInput) continue;
      if (!wantInput && isInput && (el.getAttribute("type") || "").toLowerCase() !== "radio" && (el.getAttribute("type") || "").toLowerCase() !== "checkbox") {
        // When looking for a button/link/tab, skip text/number inputs unless no button matches
        continue;
      }

      if (avtaraId && aid === avtaraId) return el;

      const lbl = getElementLabel(el);
      if (!lbl) continue;

      let score = scoreMatch(lbl, targetLabel);
      if (score <= 0) continue;

      const tag = el.tagName.toLowerCase();
      const role = (el.getAttribute("role") || "").toLowerCase();
      if (role === "tab" || role === "option" || el.classList?.contains("slds-path__link")) score += 8;
      if (tag === "button" || tag === "a" || isButtonLikeInput(el)) score += 6;

      const rect = el.getBoundingClientRect();
      const area = rect.width * rect.height;
      if (score > bestScore || (score === bestScore && area < bestArea)) {
        bestScore = score;
        bestArea = area;
        best = el;
      }
    }
    return bestScore >= 65 ? best : null;
  }

  function deepElementFromPointInDoc(doc, x, y) {
    let el = doc.elementFromPoint(x, y);
    let guard = 0;
    while (el && el.shadowRoot && typeof el.shadowRoot.elementFromPoint === "function" && guard++ < 15) {
      const inner = el.shadowRoot.elementFromPoint(x, y);
      if (!inner || inner === el) break;
      el = inner;
    }
    return el;
  }

  function dispatchRealisticClick(el) {
    const ownerDoc = el.ownerDocument || document;
    const ownerWin = ownerDoc.defaultView || window;
    const { localX, localY } = getScreenCenter(el);
    const hit = deepElementFromPointInDoc(ownerDoc, localX, localY) || el;

    const opts = {
      bubbles: true,
      cancelable: true,
      composed: true,
      clientX: localX,
      clientY: localY,
      screenX: localX,
      screenY: localY,
      button: 0,
      buttons: 1,
      view: ownerWin,
    };

    for (const target of hit !== el ? [hit, el] : [el]) {
      try {
        target.dispatchEvent(new ownerWin.PointerEvent("pointerover", opts));
        target.dispatchEvent(new ownerWin.MouseEvent("mouseover", opts));
        target.dispatchEvent(new ownerWin.PointerEvent("pointerdown", opts));
        target.dispatchEvent(new ownerWin.MouseEvent("mousedown", opts));
        if (typeof target.focus === "function") target.focus({ preventScroll: true });
        target.dispatchEvent(new ownerWin.PointerEvent("pointerup", opts));
        target.dispatchEvent(new ownerWin.MouseEvent("mouseup", opts));
        target.dispatchEvent(new ownerWin.MouseEvent("click", opts));
      } catch (_) {}
    }
    if (typeof el.click === "function") {
      try {
        el.click();
      } catch (_) {}
    }
  }

  async function centerAndClick(el) {
    try {
      el.scrollIntoView({ behavior: "smooth", block: "center" });
    } catch (_) {}
    await new Promise((r) => setTimeout(r, 240));
    clearHighlight();
    highlightedEl = el;
    try {
      el.classList.add("avtara-highlight-ring");
    } catch (_) {}
    const { cx, cy } = getScreenCenter(el);
    await glideCursorTo(cx, cy);
    dispatchRealisticClick(el);
  }

  // ── Smart Salesforce & Setup <iframe> Scroll ──

  function findBestScrollContainer() {
    // 1) Check if there is a visible Setup Aloha iframe with scrollable content
    const iframes = [];
    walkDeepNodes(document.body || document.documentElement, (el) => el.tagName === "IFRAME" && isElementRendered(el), iframes, 20);
    for (const ifr of iframes) {
      try {
        const sc = ifr.contentDocument?.scrollingElement || ifr.contentDocument?.documentElement;
        if (sc && sc.scrollHeight > sc.clientHeight + 25) return sc;
      } catch (_) {}
    }

    // 2) Walk ancestors from center-screen element
    let cur = deepElementFromPointInDoc(document, Math.round(window.innerWidth * 0.5), Math.round(window.innerHeight * 0.55));
    while (cur && cur !== document.body && cur !== document.documentElement) {
      if (cur.scrollHeight > cur.clientHeight + 25) {
        const cs = window.getComputedStyle(cur);
        if (cs.overflowY === "auto" || cs.overflowY === "scroll" || cs.overflowY === "overlay") {
          return cur;
        }
      }
      cur = cur.parentElement || (cur.getRootNode && cur.getRootNode().host) || null;
    }

    // 3) Known Salesforce Lightning scroll containers
    const sfSelectors = [
      ".slds-modal__content",
      ".oneWorkspace.active .scrollable",
      ".oneWorkspace.active",
      ".workspaceManager .scrollable",
      ".slds-template__container",
      ".uiScroller",
    ];
    for (const sel of sfSelectors) {
      for (const c of document.querySelectorAll(sel)) {
        if (isElementRendered(c) && c.scrollHeight > c.clientHeight + 25) {
          const cs = window.getComputedStyle(c);
          if (cs.overflowY === "auto" || cs.overflowY === "scroll" || cs.overflowY === "overlay") return c;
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
    const beforeEl = scroller ? scroller.scrollTop : window.scrollY;

    if (scroller && typeof scroller.scrollBy === "function") {
      scroller.scrollBy({ top: delta, behavior: "smooth" });
    } else {
      window.scrollBy({ top: delta, behavior: "smooth" });
    }
    await new Promise((r) => setTimeout(r, 420));

    const afterEl = scroller ? scroller.scrollTop : window.scrollY;
    const moved = Math.round(afterEl - beforeEl);
    const maxTop = scroller ? Math.max(0, scroller.scrollHeight - scroller.clientHeight) : 0;
    return {
      ok: true,
      direction: down ? "down" : "up",
      moved_px: moved,
      at_top: afterEl <= 4,
      at_bottom: maxTop > 0 && afterEl >= maxTop - 8,
    };
  }

  // ── Salesforce Architect Navigation Router ──

  function normalizeObjectApiName(raw) {
    const clean = (raw || "").trim();
    if (!clean) return "Opportunity";
    if (clean.endsWith("__c") || clean.endsWith("__mdt")) return clean;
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
    if (/^new\s+/i.test(rawTarget) && !/metadata/i.test(rawTarget)) {
      const obj = normalizeObjectApiName(rawTarget.replace(/^new\s+/i, ""));
      path = `/lightning/o/${obj}/new`;
    } else if (low === "objectmanager" || objName) {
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
    } else {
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
        metadata: "/lightning/setup/CustomMetadata/home",
        custommetadata: "/lightning/setup/CustomMetadata/home",
        custommetadatatypes: "/lightning/setup/CustomMetadata/home",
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

  // ── Salesforce LWC & Classic Aloha Field Setter (Iframe-Aware!) ──

  function writeFieldValueCrossFrame(inputEl, textVal) {
    const ownerDoc = inputEl.ownerDocument || document;
    const ownerWin = ownerDoc.defaultView || window;

    inputEl.focus();
    try {
      if (typeof inputEl.select === "function") inputEl.select();
      if (typeof inputEl.setSelectionRange === "function") {
        inputEl.setSelectionRange(0, (inputEl.value || "").length);
      }
    } catch (_) {}

    let inserted = false;
    try {
      inserted = ownerDoc.execCommand("insertText", false, textVal);
    } catch (_) {
      inserted = false;
    }

    if (!inserted || inputEl.value !== textVal) {
      const proto =
        inputEl.tagName.toLowerCase() === "textarea"
          ? ownerWin.HTMLTextAreaElement.prototype
          : ownerWin.HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
      if (setter) setter.call(inputEl, textVal);
      else inputEl.value = textVal;
    }

    inputEl.dispatchEvent(
      new ownerWin.InputEvent("input", { bubbles: true, cancelable: true, composed: true, inputType: "insertText", data: textVal })
    );
    inputEl.dispatchEvent(new ownerWin.Event("change", { bubbles: true, cancelable: true, composed: true }));
    inputEl.dispatchEvent(new ownerWin.FocusEvent("blur", { bubbles: true, composed: true }));
    inputEl.dispatchEvent(new ownerWin.FocusEvent("focusout", { bubbles: true, composed: true }));
  }

  function unwrapInnerFieldControl(candidate) {
    if (!candidate) return null;
    const off = elementFrameOffsets.get(candidate) || { x: 0, y: 0 };
    const tag = candidate.tagName.toLowerCase();
    if ((tag === "input" && !isButtonLikeInput(candidate)) || tag === "textarea" || tag === "select" || candidate.getAttribute("role") === "combobox") {
      return candidate;
    }
    if (candidate.shadowRoot) {
      const inner = candidate.shadowRoot.querySelector('input:not([type="hidden"]), textarea, select, button[role="combobox"], [role="combobox"]');
      if (inner) {
        elementFrameOffsets.set(inner, off);
        return inner;
      }
    }
    const lightInner = candidate.querySelector?.('input:not([type="hidden"]), textarea, select, button[role="combobox"], [role="combobox"]');
    if (lightInner) elementFrameOffsets.set(lightInner, off);
    return lightInner || candidate;
  }

  async function setSalesforceField(fieldLabel, rawValue, shouldSave) {
    const val = String(rawValue ?? "");

    // Step 1: Check if an editable input/select/combobox is ALREADY on screen (Lightning OR Setup iframe!)
    let fieldCtrl = unwrapInnerFieldControl(findBestElement("", fieldLabel, true));

    // Step 2: If on a read-only Lightning Record Detail page, click inline "Edit <fieldLabel>" pencil
    if (!fieldCtrl) {
      let editBtn = findBestElement("", `Edit ${fieldLabel}`, false);
      if (!editBtn) {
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
          const off = elementFrameOffsets.get(item) || { x: 0, y: 0 };
          walkDeepNodes(item.shadowRoot || item, (el) => el.matches && el.matches("button"), btns, 20, off.x, off.y);
          editBtn = btns.find((b) => /edit/i.test(getElementLabel(b)));
          if (editBtn) break;
        }
      }
      if (!editBtn) editBtn = findBestElement("", "Edit", false);

      if (!editBtn) {
        return {
          ok: false,
          error: `ACTION_FAILED: Field '${fieldLabel}' is not visible on this screen yet.`,
          available_controls: listVisibleControlLabels(40),
        };
      }

      await centerAndClick(editBtn);
      for (let attempt = 0; attempt < 8; attempt++) {
        await new Promise((r) => setTimeout(r, 250));
        fieldCtrl = unwrapInnerFieldControl(findBestElement("", fieldLabel, true));
        if (fieldCtrl) break;
      }
    }

    if (!fieldCtrl) {
      return {
        ok: false,
        error: `ACTION_FAILED: Could not locate input for '${fieldLabel}'.`,
        available_controls: listVisibleControlLabels(40),
      };
    }

    await centerAndClick(fieldCtrl);
    const tag = fieldCtrl.tagName.toLowerCase();
    const role = (fieldCtrl.getAttribute("role") || "").toLowerCase();
    const inputType = (fieldCtrl.getAttribute("type") || "").toLowerCase();
    let verifiedValue = "";

    // Native HTML <select> (Classic Salesforce Setup pages!)
    if (tag === "select") {
      const opts = Array.from(fieldCtrl.options || []);
      let bestOpt = null;
      let bestSc = -1;
      for (const o of opts) {
        const sc = scoreMatch(o.text || o.value || "", val);
        if (sc > bestSc) {
          bestSc = sc;
          bestOpt = o;
        }
      }
      if (!bestOpt || bestSc < 60) {
        return {
          ok: false,
          error: `ACTION_FAILED: Option '${val}' not found in '${fieldLabel}'.`,
          available_options: opts.slice(0, 20).map((o) => o.text.trim()),
        };
      }
      fieldCtrl.value = bestOpt.value;
      const win = fieldCtrl.ownerDocument?.defaultView || window;
      fieldCtrl.dispatchEvent(new win.Event("change", { bubbles: true, composed: true }));
      verifiedValue = bestOpt.text.trim();
    }
    // Lightning <lightning-combobox> Picklist
    else if (role === "combobox") {
      await new Promise((r) => setTimeout(r, 380));
      const options = [];
      walkDeepNodes(
        document.body || document.documentElement,
        (el) => el.matches && el.matches('lightning-base-combobox-item, [role="option"]') && isElementRendered(el),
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
          error: `ACTION_FAILED: Option '${val}' not found in '${fieldLabel}' picklist.`,
          available_options: options.slice(0, 20).map((o) => getElementLabel(o)),
        };
      }
      await centerAndClick(bestOpt);
      await new Promise((r) => setTimeout(r, 250));
      verifiedValue = getElementLabel(bestOpt) || val;
    }
    // Checkbox / Radio
    else if (inputType === "checkbox" || inputType === "radio") {
      const wantChecked = !/^(false|no|0|unchecked|off)$/i.test(val.trim());
      if (Boolean(fieldCtrl.checked) !== wantChecked) {
        dispatchRealisticClick(fieldCtrl);
      }
      verifiedValue = String(Boolean(fieldCtrl.checked));
    }
    // Text / Number / Currency / Date / Textarea
    else {
      writeFieldValueCrossFrame(fieldCtrl, val);
      await new Promise((r) => setTimeout(r, 180));
      verifiedValue = String(fieldCtrl.value ?? "");
      if (verifiedValue !== val) {
        return {
          ok: false,
          error: `ACTION_FAILED: Tried setting '${fieldLabel}' to '${val}', but read back '${verifiedValue}'.`,
        };
      }
    }

    // Step 4: Save if requested (supports BOTH Lightning SaveEdit AND Classic Setup input[name="save"]!)
    let saved = false;
    if (shouldSave) {
      await new Promise((r) => setTimeout(r, 250));
      const saveCandidates = [];
      walkDeepNodes(
        document.body || document.documentElement,
        (el) =>
          el.matches &&
          el.matches('button[name="SaveEdit"], input[name="save"], button, input[type="submit"], input[type="button"]') &&
          isElementRendered(el),
        saveCandidates,
        500
      );
      const saveBtn =
        saveCandidates.find((b) => b.getAttribute("name") === "SaveEdit") ||
        saveCandidates.find((b) => b.getAttribute("name") === "save" && getElementLabel(b).toLowerCase() === "save") ||
        saveCandidates.find((b) => getElementLabel(b).toLowerCase() === "save") ||
        findBestElement("", "Save", false);

      if (!saveBtn) {
        return {
          ok: false,
          field_set: true,
          actual_value: verifiedValue,
          error: `Set '${fieldLabel}' to '${verifiedValue}', but Save button was not found.`,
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
      if (!IS_TOP_FRAME) return { ok: false, skip_frame: true };
      const launcher = findBestElement("", "App Launcher", false);
      if (launcher) {
        const { cx, cy } = getScreenCenter(launcher);
        await glideCursorTo(cx, cy);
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
      if (!IS_TOP_FRAME) return { ok: false, skip_frame: true };
      return await smartScroll(args.direction);
    }

    if (tool === "copilot_click_element") {
      const el = findBestElement(args.avtara_id, args.label, false);
      if (!el) {
        return {
          ok: false,
          error: `ACTION_FAILED: Button/tab '${args.label || args.avtara_id}' was NOT found on this screen.`,
          available_controls: listVisibleControlLabels(40),
        };
      }
      await centerAndClick(el);
      await new Promise((r) => setTimeout(r, 450));
      return {
        ok: true,
        clicked: getElementLabel(el) || args.label,
        available_controls: listVisibleControlLabels(35),
      };
    }

    if (tool === "copilot_type_text") {
      const el = unwrapInnerFieldControl(findBestElement(args.avtara_id, args.label, true));
      if (!el) {
        return {
          ok: false,
          error: `ACTION_FAILED: Input '${args.label || args.avtara_id}' was NOT found on this screen.`,
          available_controls: listVisibleControlLabels(40),
        };
      }
      await centerAndClick(el);
      const val = String(args.text || "");
      writeFieldValueCrossFrame(el, val);
      if (args.press_enter) {
        const ownerWin = el.ownerDocument?.defaultView || window;
        const kOpts = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, composed: true };
        el.dispatchEvent(new ownerWin.KeyboardEvent("keydown", kOpts));
        el.dispatchEvent(new ownerWin.KeyboardEvent("keypress", kOpts));
        el.dispatchEvent(new ownerWin.KeyboardEvent("keyup", kOpts));
      }
      return { ok: true, typed: val, actual_value: el.value, into: args.label };
    }

    return { ok: false, error: `Unknown tool: ${tool}` };
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg?.type === "AVTARA_PING") {
      if (!IS_TOP_FRAME) return false;
      sendResponse({ ok: true });
      return false;
    }
    if (msg?.type === "AVTARA_SET_CURSOR_VISIBLE") {
      if (!IS_TOP_FRAME || !cursor || !banner) return false;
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
      if (msg.subframesOnly && IS_TOP_FRAME) return false;
      if (!msg.subframesOnly && !IS_TOP_FRAME) return false;
      execAction(msg.tool, msg.args || {})
        .then((res) => {
          if (msg.subframesOnly && !res?.ok) {
            // Delay negative responses in subframes so whichever iframe HAS the control replies ok:true first!
            setTimeout(() => sendResponse(res), 1200);
          } else {
            sendResponse(res);
          }
        })
        .catch((err) => sendResponse({ ok: false, error: String(err?.message || err) }));
      return true;
    }
  });
})();
