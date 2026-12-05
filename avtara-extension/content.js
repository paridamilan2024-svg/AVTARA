(() => {
  if (window.__AVTARA_COPILOT_LOADED__) return;
  window.__AVTARA_COPILOT_LOADED__ = true;

  let mode = "talk"; // "talk" | "control"
  let history = [];
  let controlActive = false;
  let stopRequested = false;
  let pendingConfirmResolver = null;
  let highlightedEl = null;

  // Create root container
  const root = document.createElement("div");
  root.id = "avtara-copilot-root";
  root.innerHTML = `
    <div id="avtara-control-banner">
      <span>AVTARA Control Active (Active Tab Only)</span>
      <button id="avtara-stop-btn" type="button">Stop Control (ESC)</button>
    </div>
    <div id="avtara-panel">
      <div class="avtara-head">
        <div class="avtara-title"><span class="avtara-dot"></span> AVTARA Copilot (Alex)</div>
        <button id="avtara-close-btn" class="avtara-close" type="button" title="Close">&times;</button>
      </div>
      <div class="avtara-tabs">
        <button id="avtara-tab-talk" class="avtara-tab active" type="button">Talk to Alex</button>
        <button id="avtara-tab-control" class="avtara-tab" type="button">Give Control</button>
      </div>
      <div class="avtara-body">
        <div id="avtara-log" class="avtara-log">
          <div class="avtara-msg-alex">Hi! I can see this tab. Ask me anything or switch to <b>Give Control</b> for guided click &amp; type automation.</div>
        </div>
        <div id="avtara-confirm-box" class="avtara-confirm-box">
          <div id="avtara-confirm-text"></div>
          <div style="display:flex;gap:8px;justify-content:flex-end;">
            <button id="avtara-confirm-cancel" class="avtara-btn secondary" type="button">Cancel</button>
            <button id="avtara-confirm-ok" class="avtara-btn" type="button">Approve Action</button>
          </div>
        </div>
        <div class="avtara-input-row">
          <input id="avtara-input" class="avtara-input" type="text" placeholder="Ask Alex about this screen..." />
          <button id="avtara-mic-btn" class="avtara-btn secondary" type="button" title="Speak">Mic</button>
          <button id="avtara-send-btn" class="avtara-btn" type="button">Go</button>
        </div>
      </div>
    </div>
    <button id="avtara-fab" type="button" title="Open AVTARA Copilot">AV</button>
  `;
  document.documentElement.appendChild(root);

  const fab = root.querySelector("#avtara-fab");
  const panel = root.querySelector("#avtara-panel");
  const closeBtn = root.querySelector("#avtara-close-btn");
  const tabTalk = root.querySelector("#avtara-tab-talk");
  const tabControl = root.querySelector("#avtara-tab-control");
  const logEl = root.querySelector("#avtara-log");
  const inputEl = root.querySelector("#avtara-input");
  const sendBtn = root.querySelector("#avtara-send-btn");
  const micBtn = root.querySelector("#avtara-mic-btn");
  const banner = root.querySelector("#avtara-control-banner");
  const stopBtn = root.querySelector("#avtara-stop-btn");
  const confirmBox = root.querySelector("#avtara-confirm-box");
  const confirmText = root.querySelector("#avtara-confirm-text");
  const confirmOk = root.querySelector("#avtara-confirm-ok");
  const confirmCancel = root.querySelector("#avtara-confirm-cancel");

  // Respect user visibility toggle
  chrome.storage.local.get(["avtaraEnabled"], (res) => {
    if (res.avtaraEnabled === false) {
      root.style.display = "none";
    }
  });
  chrome.storage.onChanged.addListener((changes) => {
    if (changes.avtaraEnabled) {
      root.style.display = changes.avtaraEnabled.newValue === false ? "none" : "block";
    }
  });

  fab.addEventListener("click", () => panel.classList.toggle("open"));
  closeBtn.addEventListener("click", () => panel.classList.remove("open"));

  tabTalk.addEventListener("click", () => {
    mode = "talk";
    tabTalk.classList.add("active");
    tabControl.classList.remove("active");
    inputEl.placeholder = "Ask Alex about this screen...";
  });

  tabControl.addEventListener("click", () => {
    mode = "control";
    tabControl.classList.add("active");
    tabTalk.classList.remove("active");
    inputEl.placeholder = "Tell Alex what to click or fill on this tab...";
  });

  function stopControl() {
    stopRequested = true;
    controlActive = false;
    banner.classList.remove("open");
    clearHighlight();
    if (pendingConfirmResolver) {
      pendingConfirmResolver(false);
      pendingConfirmResolver = null;
      confirmBox.classList.remove("open");
    }
  }

  stopBtn.addEventListener("click", () => {
    stopControl();
    appendMsg("alex", "Control stopped immediately.");
  });

  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && controlActive) {
      stopControl();
      appendMsg("alex", "Control stopped via ESC key.");
    }
  });

  function appendMsg(role, text) {
    const div = document.createElement("div");
    div.className = role === "user" ? "avtara-msg-user" : "avtara-msg-alex";
    div.textContent = text;
    logEl.appendChild(div);
    logEl.scrollTop = logEl.scrollHeight;
  }

  let audioCtx = null;
  let currentSource = null;

  async function speakText(text, audioB64, audioMime) {
    try {
      if (currentSource) {
        try {
          currentSource.stop();
        } catch (_) {}
        currentSource = null;
      }
      if (audioB64) {
        const Ctx = window.AudioContext || window.webkitAudioContext;
        if (Ctx) {
          if (!audioCtx) audioCtx = new Ctx();
          if (audioCtx.state === "suspended") await audioCtx.resume();
          const binStr = atob(audioB64);
          const bytes = new Uint8Array(binStr.length);
          for (let i = 0; i < binStr.length; i++) bytes[i] = binStr.charCodeAt(i);
          const buf = await audioCtx.decodeAudioData(bytes.buffer.slice(0));
          const src = audioCtx.createBufferSource();
          src.buffer = buf;
          src.connect(audioCtx.destination);
          currentSource = src;
          src.start(0);
          return;
        }
      }
      if (!window.speechSynthesis || !text) return;
      window.speechSynthesis.cancel();
      const u = new SpeechSynthesisUtterance(text);
      u.rate = 1.04;
      window.speechSynthesis.speak(u);
    } catch (_) {
      if (window.speechSynthesis && text) {
        try {
          window.speechSynthesis.cancel();
          window.speechSynthesis.speak(new SpeechSynthesisUtterance(text));
        } catch (__) {}
      }
    }
  }

  function clearHighlight() {
    if (highlightedEl) {
      highlightedEl.classList.remove("avtara-highlight-ring");
      highlightedEl = null;
    }
  }

  // Track elements by avtara_id directly (works across Salesforce Lightning Shadow DOM!)
  const elementMap = new Map();

  function collectDeepInteractive(node, out) {
    if (!node || out.length >= 90) return;
    const selector = 'button, a, input, textarea, select, [role="button"], [role="link"], [role="menuitem"], [role="tab"]';
    if (node.querySelectorAll) {
      for (const el of node.querySelectorAll(selector)) {
        if (root.contains(el)) continue;
        out.push(el);
        if (out.length >= 90) return;
      }
      for (const el of node.querySelectorAll("*")) {
        if (el.shadowRoot && !root.contains(el)) {
          collectDeepInteractive(el.shadowRoot, out);
          if (out.length >= 90) return;
        }
      }
    }
  }

  function scanInteractiveElements() {
    elementMap.clear();
    const rawNodes = [];
    collectDeepInteractive(document, rawNodes);
    const seen = new Set();
    const items = [];
    let idx = 0;
    for (const el of rawNodes) {
      if (seen.has(el)) continue;
      seen.add(el);
      const rect = el.getBoundingClientRect();
      if (rect.width < 6 || rect.height < 6) continue;
      if (rect.bottom < 0 || rect.top > window.innerHeight) continue;
      const aid = `av-${idx++}`;
      elementMap.set(aid, el);
      const label = (
        el.innerText ||
        el.getAttribute("aria-label") ||
        el.getAttribute("title") ||
        el.getAttribute("placeholder") ||
        el.getAttribute("name") ||
        ""
      )
        .replace(/\s+/g, " ")
        .trim()
        .slice(0, 70);
      if (!label && el.tagName.toLowerCase() !== "input" && el.tagName.toLowerCase() !== "textarea") continue;
      items.push({
        avtara_id: aid,
        tag: el.tagName.toLowerCase(),
        type: el.getAttribute("type") || "",
        text: label,
        aria: (el.getAttribute("aria-label") || "").slice(0, 60),
      });
      if (items.length >= 75) break;
    }
    return items;
  }

  function askUserConfirmation(label, actType) {
    return new Promise((resolve) => {
      pendingConfirmResolver = resolve;
      confirmText.textContent = `Approval required before ${actType.toUpperCase()}: "${label || "this action"}". Proceed?`;
      confirmBox.classList.add("open");
    });
  }

  confirmOk.addEventListener("click", () => {
    confirmBox.classList.remove("open");
    if (pendingConfirmResolver) {
      const r = pendingConfirmResolver;
      pendingConfirmResolver = null;
      r(true);
    }
  });

  confirmCancel.addEventListener("click", () => {
    confirmBox.classList.remove("open");
    if (pendingConfirmResolver) {
      const r = pendingConfirmResolver;
      pendingConfirmResolver = null;
      r(false);
    }
  });

  function callBackend(goal, currentMode, elements) {
    return new Promise((resolve) => {
      try {
        if (!chrome?.runtime?.id) {
          resolve({ ok: false, reply: "Extension was reloaded — please refresh this browser tab (F5)." });
          return;
        }
        chrome.runtime.sendMessage(
          {
            type: "AVTARA_ASSIST",
            goal,
            mode: currentMode,
            page_url: window.location.href,
            page_title: document.title,
            elements,
            history,
          },
          (resp) => {
            if (chrome.runtime.lastError) {
              resolve({ ok: false, reply: "Extension refreshed — please reload this tab (F5) and try again." });
              return;
            }
            resolve(resp || { ok: false, reply: "No response from extension background." });
          }
        );
      } catch (_) {
        resolve({ ok: false, reply: "Extension was reloaded — please refresh this browser tab (F5)." });
      }
    });
  }

  async function executeGoal(goal) {
    const clean = (goal || "").trim();
    if (!clean) return;
    appendMsg("user", clean);
    history.push({ role: "user", text: clean });
    sendBtn.disabled = true;

    try {
      if (mode === "talk") {
        const res = await callBackend(clean, "talk", []);
        const reply = res.reply || "Done.";
        appendMsg("alex", reply);
        history.push({ role: "alex", text: reply });
        speakText(reply, res.audio_b64, res.audio_mime);
      } else {
        controlActive = true;
        stopRequested = false;
        banner.classList.add("open");

        for (let step = 0; step < 6; step++) {
          if (stopRequested) break;
          const elements = scanInteractiveElements();
          const res = await callBackend(clean, "control", elements);
          const reply = res.reply || "Step analyzed.";
          appendMsg("alex", reply);
          history.push({ role: "alex", text: reply });
          speakText(reply, res.audio_b64, res.audio_mime);

          const act = res.action || {};
          if (!res.ok || !act.type || act.type === "done" || act.type === "none") {
            break;
          }

          if (act.type === "scroll") {
            window.scrollBy({ top: 420, behavior: "smooth" });
            await new Promise((r) => setTimeout(r, 700));
            continue;
          }

          const target = act.avtara_id ? elementMap.get(act.avtara_id) || null : null;
          if (!target) {
            appendMsg("alex", `Could not locate "${act.label || act.avtara_id}" on this tab.`);
            break;
          }

          clearHighlight();
          highlightedEl = target;
          target.classList.add("avtara-highlight-ring");
          target.scrollIntoView({ behavior: "smooth", block: "center" });

          if (act.requires_confirmation) {
            const approved = await askUserConfirmation(act.label || act.avtara_id, act.type);
            if (!approved || stopRequested) {
              appendMsg("alex", "Action cancelled by user.");
              break;
            }
          }

          if (act.type === "click") {
            target.click();
          } else if (act.type === "type") {
            target.focus();
            const val = act.text || "";
            if ("value" in target) {
              const proto = Object.getPrototypeOf(target);
              const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
              if (setter) setter.call(target, val);
              else target.value = val;
              target.dispatchEvent(new Event("input", { bubbles: true }));
              target.dispatchEvent(new Event("change", { bubbles: true }));
            }
          }
          await new Promise((r) => setTimeout(r, 900));
        }
        stopControl();
      }
    } finally {
      sendBtn.disabled = false;
    }
  }

  sendBtn.addEventListener("click", () => {
    const v = inputEl.value;
    inputEl.value = "";
    executeGoal(v);
  });

  inputEl.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      const v = inputEl.value;
      inputEl.value = "";
      executeGoal(v);
    }
  });

  // Web Speech API voice input for Talk to Alex & Give Control
  micBtn.addEventListener("click", () => {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      appendMsg("alex", "Voice recognition is not supported in this browser tab. Please type your request.");
      return;
    }
    const rec = new SR();
    rec.lang = "en-IN";
    rec.interimResults = false;
    micBtn.textContent = "...";
    rec.onresult = (ev) => {
      const transcript = ev.results?.[0]?.[0]?.transcript || "";
      micBtn.textContent = "Mic";
      if (transcript) executeGoal(transcript);
    };
    rec.onerror = () => {
      micBtn.textContent = "Mic";
    };
    rec.onend = () => {
      micBtn.textContent = "Mic";
    };
    rec.start();
  });
})();
