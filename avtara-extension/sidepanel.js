const DEFAULT_API_BASE = "https://avtara-app-287548004965.asia-south1.run.app";

const loginView = document.getElementById("loginView");
const mainView = document.getElementById("mainView");
const logoutBtn = document.getElementById("logoutBtn");
const apiBaseInput = document.getElementById("apiBaseInput");
const emailInput = document.getElementById("emailInput");
const passwordInput = document.getElementById("passwordInput");
const loginBtn = document.getElementById("loginBtn");
const loginStatus = document.getElementById("loginStatus");

const liveDot = document.getElementById("liveDot");
const orb = document.getElementById("orb");
const statusText = document.getElementById("statusText");
const toggleLiveBtn = document.getElementById("toggleLiveBtn");
const controlToggle = document.getElementById("controlToggle");
const chatLog = document.getElementById("chatLog");
const textInput = document.getElementById("textInput");
const sendTextBtn = document.getElementById("sendTextBtn");

const confirmCard = document.getElementById("confirmCard");
const confirmLabel = document.getElementById("confirmLabel");
const confirmApproveBtn = document.getElementById("confirmApproveBtn");
const confirmCancelBtn = document.getElementById("confirmCancelBtn");

let ws = null;
let isLive = false;
let micStream = null;
let micCtx = null;
let micProcessor = null;
let playCtx = null;
let nextPlayTime = 0;
let activeSources = [];
let visionTimer = null;
let pendingConfirm = null;

// Current streaming transcript bubbles
let currentYouBubble = null;
let currentAlexBubble = null;

function showView(loggedIn) {
  if (loggedIn) {
    loginView.classList.add("hidden");
    mainView.classList.remove("hidden");
    logoutBtn.classList.remove("hidden");
  } else {
    loginView.classList.remove("hidden");
    mainView.classList.add("hidden");
    logoutBtn.classList.add("hidden");
  }
}

chrome.storage.local.get(["avtaraApiBase", "avtaraToken", "avtaraEmail", "avtaraControl"], (res) => {
  apiBaseInput.value = res.avtaraApiBase || DEFAULT_API_BASE;
  if (res.avtaraEmail) emailInput.value = res.avtaraEmail;
  controlToggle.checked = res.avtaraControl !== false;
  showView(Boolean(res.avtaraToken));
});

loginBtn.addEventListener("click", async () => {
  const base = (apiBaseInput.value || DEFAULT_API_BASE).trim().replace(/\/+$/, "");
  const email = emailInput.value.trim();
  const password = passwordInput.value;
  if (!email || !password) {
    loginStatus.textContent = "Please enter email and password.";
    return;
  }
  loginStatus.textContent = "Signing in...";
  try {
    const resp = await fetch(`${base}/api/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password }),
    });
    const data = await resp.json();
    if (!resp.ok || !data.token) {
      loginStatus.textContent = data.detail || "Sign-in failed.";
      return;
    }
    await chrome.storage.local.set({
      avtaraApiBase: base,
      avtaraToken: data.token,
      avtaraEmail: email,
    });
    passwordInput.value = "";
    loginStatus.textContent = "";
    showView(true);
  } catch (err) {
    loginStatus.textContent = `Error: ${err.message}`;
  }
});

logoutBtn.addEventListener("click", async () => {
  stopLiveSession();
  await chrome.storage.local.remove(["avtaraToken"]);
  showView(false);
});

controlToggle.addEventListener("change", () => {
  const enabled = controlToggle.checked;
  chrome.storage.local.set({ avtaraControl: enabled });
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: "set_control", enabled }));
  }
  sendToActiveTab({ type: "AVTARA_SET_CURSOR_VISIBLE", visible: isLive && enabled });
});

function appendBubble(cls, text) {
  const div = document.createElement("div");
  div.className = cls;
  div.textContent = text;
  chatLog.appendChild(div);
  chatLog.scrollTop = chatLog.scrollHeight;
  return div;
}

// Gapless 24kHz Int16 PCM playback for Gemini 3.8 Live
function playPcm24k(arrayBuffer) {
  if (!playCtx) {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    playCtx = new Ctx({ sampleRate: 24000 });
    nextPlayTime = 0;
  }
  if (playCtx.state === "suspended") {
    playCtx.resume().catch(() => {});
  }
  const int16 = new Int16Array(arrayBuffer);
  if (!int16.length) return;
  const float32 = new Float32Array(int16.length);
  for (let i = 0; i < int16.length; i++) {
    float32[i] = int16[i] / 32768.0;
  }
  const buf = playCtx.createBuffer(1, float32.length, 24000);
  buf.getChannelData(0).set(float32);
  const src = playCtx.createBufferSource();
  src.buffer = buf;
  src.connect(playCtx.destination);

  const now = playCtx.currentTime;
  if (nextPlayTime < now) nextPlayTime = now + 0.015;
  src.start(nextPlayTime);
  nextPlayTime += buf.duration;
  activeSources.push(src);
  src.onended = () => {
    const idx = activeSources.indexOf(src);
    if (idx !== -1) activeSources.splice(idx, 1);
  };
}

function flushPlaybackQueue() {
  for (const s of activeSources) {
    try {
      s.stop();
    } catch (_) {}
  }
  activeSources = [];
  if (playCtx) nextPlayTime = playCtx.currentTime;
}

async function getActiveTab() {
  const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
  return tabs[0] || null;
}

async function ensureContentScript(tabId, allFrames = false) {
  try {
    if (!allFrames) {
      await chrome.tabs.sendMessage(tabId, { type: "AVTARA_PING" }, { frameId: 0 });
      return true;
    }
  } catch (_) {}
  try {
    await chrome.scripting.insertCSS({ target: { tabId, allFrames }, files: ["content.css"] });
    await chrome.scripting.executeScript({ target: { tabId, allFrames }, files: ["content.js"] });
    return true;
  } catch (__) {
    return false;
  }
}

async function sendToActiveTab(payload) {
  const tab = await getActiveTab();
  if (!tab?.id || !tab.url || tab.url.startsWith("chrome://")) return null;
  await ensureContentScript(tab.id, false);
  try {
    const topRes = await chrome.tabs.sendMessage(tab.id, payload, { frameId: 0 });
    // If top frame couldn't find an element inside a cross-origin Setup/Visualforce iframe, run across all subframes!
    if (
      payload?.type === "AVTARA_EXEC_ACTION" &&
      topRes &&
      topRes.ok === false &&
      (payload.tool === "copilot_click_element" || payload.tool === "copilot_set_salesforce_field" || payload.tool === "copilot_type_text")
    ) {
      try {
        await ensureContentScript(tab.id, true);
        const subRes = await chrome.tabs.sendMessage(tab.id, { ...payload, subframesOnly: true });
        if (subRes && subRes.ok) return subRes;
      } catch (_) {}
    }
    return topRes;
  } catch (_) {
    return null;
  }
}

async function pushTabSnapshot() {
  if (!ws || ws.readyState !== WebSocket.OPEN) return;
  const tab = await getActiveTab();
  if (!tab?.id || !tab.url || tab.url.startsWith("chrome://")) return;

  let shot = "";
  try {
    shot = await chrome.tabs.captureVisibleTab(tab.windowId, { format: "jpeg", quality: 58 });
  } catch (_) {}

  if (shot && ws && ws.readyState === WebSocket.OPEN) {
    ws.send(
      JSON.stringify({
        type: "tab_state",
        url: tab.url || "",
        title: tab.title || "",
        screenshot_b64: shot,
      })
    );
  }
}

function askConfirmation(desc) {
  return new Promise((resolve) => {
    pendingConfirm = resolve;
    confirmLabel.textContent = `Approve Alex to click "${desc}"?`;
    confirmCard.classList.remove("hidden");
  });
}

confirmApproveBtn.addEventListener("click", () => {
  confirmCard.classList.add("hidden");
  if (pendingConfirm) {
    const r = pendingConfirm;
    pendingConfirm = null;
    r(true);
  }
});

confirmCancelBtn.addEventListener("click", () => {
  confirmCard.classList.add("hidden");
  if (pendingConfirm) {
    const r = pendingConfirm;
    pendingConfirm = null;
    r(false);
  }
});

async function handleBrowserAction(msg) {
  const { call_id, tool, args, requires_confirmation } = msg;
  const label = args?.label || args?.target || tool;

  if (requires_confirmation) {
    const ok = await askConfirmation(label);
    if (!ok) {
      appendBubble("msg-action", `Cancelled: ${label}`);
      if (ws?.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "browser_action_result", call_id, result: { ok: false, cancelled_by_user: true } }));
      }
      return;
    }
  }

  let actionDesc = `${tool.replace("copilot_", "")}: ${label}`;
  if (tool === "copilot_set_salesforce_field") {
    actionDesc = `set_field: ${args?.field_label} = "${args?.value}"${args?.save ? " + Save" : ""}`;
  } else if (tool === "copilot_scroll_page") {
    actionDesc = `scroll_page: ${args?.direction || "down"}`;
  } else if (tool === "copilot_open_salesforce_page") {
    actionDesc = `open_salesforce: ${args?.target}${args?.object_name ? ` (${args.object_name})` : ""}`;
  }
  appendBubble("msg-action", `Cursor -> ${actionDesc}`);
  const res = await sendToActiveTab({
    type: "AVTARA_EXEC_ACTION",
    tool,
    args: args || {},
  });

  // Wait briefly for navigation or Salesforce Lightning modal render, then send fresh vision frame
  await new Promise((r) => setTimeout(r, 1300));
  await pushTabSnapshot();

  // Re-show cursor on newly loaded page if navigation occurred
  if (isLive && controlToggle.checked) {
    sendToActiveTab({ type: "AVTARA_SET_CURSOR_VISIBLE", visible: true });
  }

  const activeTab = await getActiveTab();
  const finalResult = {
    ...(res || { ok: true, note: "Navigation/action dispatched." }),
    current_url: activeTab?.url || "",
    current_title: activeTab?.title || "",
  };

  if (ws?.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: "browser_action_result", call_id, result: finalResult }));
  }
}

async function startLiveSession() {
  const cfg = await chrome.storage.local.get(["avtaraApiBase", "avtaraToken"]);
  const base = (cfg.avtaraApiBase || DEFAULT_API_BASE).replace(/\/+$/, "");
  const token = (cfg.avtaraToken || "").trim();
  if (!token) {
    showView(false);
    return;
  }

  // Request microphone (auto-opens 1-time permission helper tab if Chrome Side Panel hasn't been granted mic yet)
  try {
    micStream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        sampleRate: 16000,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
  } catch (err) {
    statusText.textContent = "Please click Allow Microphone in the opened tab, then click Start again.";
    chrome.tabs.create({ url: chrome.runtime.getURL("permissions.html") });
    return;
  }

  const wsBase = base.replace(/^https:\/\//i, "wss://").replace(/^http:\/\//i, "ws://");
  const wsUrl = `${wsBase}/ws/copilot-live?token=${encodeURIComponent(token)}&voice=Aoede`;

  statusText.textContent = "Connecting to Alex (Gemini Live)...";
  ws = new WebSocket(wsUrl);
  ws.binaryType = "arraybuffer";

  ws.onopen = () => {
    isLive = true;
    liveDot.classList.add("live");
    orb.classList.add("live");
    statusText.textContent = "Live — speak anytime (audio stays on across pages)";
    toggleLiveBtn.textContent = "End Live Session";
    toggleLiveBtn.classList.remove("btn-primary");
    toggleLiveBtn.classList.add("btn-danger");

    ws.send(JSON.stringify({ type: "set_control", enabled: controlToggle.checked }));
    sendToActiveTab({ type: "AVTARA_SET_CURSOR_VISIBLE", visible: controlToggle.checked });

    // Start 16kHz PCM mic streaming
    const Ctx = window.AudioContext || window.webkitAudioContext;
    micCtx = new Ctx({ sampleRate: 16000 });
    const source = micCtx.createMediaStreamSource(micStream);
    micProcessor = micCtx.createScriptProcessor(4096, 1, 1);
    micProcessor.onaudioprocess = (ev) => {
      if (!ws || ws.readyState !== WebSocket.OPEN) return;
      const input = ev.inputBuffer.getChannelData(0);
      const pcm16 = new Int16Array(input.length);
      for (let i = 0; i < input.length; i++) {
        const s = Math.max(-1, Math.min(1, input[i]));
        pcm16[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
      }
      ws.send(pcm16.buffer);
    };
    source.connect(micProcessor);
    micProcessor.connect(micCtx.destination);

    // Stream active tab vision every 2.5s
    pushTabSnapshot();
    visionTimer = setInterval(pushTabSnapshot, 2600);
  };

  ws.onmessage = (ev) => {
    if (ev.data instanceof ArrayBuffer) {
      playPcm24k(ev.data);
      return;
    }
    try {
      const data = JSON.parse(ev.data);
      if (data.type === "interrupted") {
        flushPlaybackQueue();
        currentAlexBubble = null;
      } else if (data.type === "you" && data.text) {
        currentAlexBubble = null;
        if (!currentYouBubble) currentYouBubble = appendBubble("msg-you", "");
        currentYouBubble.textContent += data.text;
        chatLog.scrollTop = chatLog.scrollHeight;
      } else if (data.type === "alex" && data.text) {
        currentYouBubble = null;
        if (!currentAlexBubble) currentAlexBubble = appendBubble("msg-alex", "");
        currentAlexBubble.textContent += data.text;
        chatLog.scrollTop = chatLog.scrollHeight;
      } else if (data.type === "turn_complete") {
        currentYouBubble = null;
        currentAlexBubble = null;
      } else if (data.type === "browser_action") {
        handleBrowserAction(data);
      } else if (data.type === "error" && data.text) {
        appendBubble("msg-alex", `Error: ${data.text}`);
      }
    } catch (_) {}
  };

  ws.onerror = () => {
    if (!isLive) {
      stopLiveSession();
      statusText.textContent = "Connection hiccup — click Start again.";
    }
  };

  ws.onclose = (ev) => {
    const wasLive = isLive;
    stopLiveSession();
    if (!wasLive) {
      statusText.textContent = ev?.code === 4401
        ? "Session expired — click Sign out (top right) and sign in again."
        : "Disconnected before start — click Start again.";
    }
  };
}

function stopLiveSession() {
  isLive = false;
  if (visionTimer) {
    clearInterval(visionTimer);
    visionTimer = null;
  }
  if (micProcessor) {
    try {
      micProcessor.disconnect();
    } catch (_) {}
    micProcessor = null;
  }
  if (micCtx) {
    try {
      micCtx.close();
    } catch (_) {}
    micCtx = null;
  }
  if (micStream) {
    micStream.getTracks().forEach((t) => t.stop());
    micStream = null;
  }
  flushPlaybackQueue();
  if (ws) {
    try {
      ws.close();
    } catch (_) {}
    ws = null;
  }
  liveDot.classList.remove("live");
  orb.classList.remove("live");
  statusText.textContent = "Session ended — click below to reconnect";
  toggleLiveBtn.textContent = "Start Continuous Live Session";
  toggleLiveBtn.classList.remove("btn-danger");
  toggleLiveBtn.classList.add("btn-primary");
  sendToActiveTab({ type: "AVTARA_SET_CURSOR_VISIBLE", visible: false });
}

toggleLiveBtn.addEventListener("click", () => {
  if (isLive) stopLiveSession();
  else startLiveSession();
});

function sendTypedText() {
  const txt = textInput.value.trim();
  if (!txt) return;
  textInput.value = "";
  appendBubble("msg-you", txt);
  if (ws && ws.readyState === WebSocket.OPEN) {
    pushTabSnapshot();
    ws.send(JSON.stringify({ type: "text", text: txt }));
  } else {
    appendBubble("msg-alex", "Click 'Start Continuous Live Session' above first so I'm connected!");
  }
}

sendTextBtn.addEventListener("click", sendTypedText);
textInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    sendTypedText();
  }
});

// Listen for ESC stop from content script
chrome.runtime.onMessage.addListener((msg) => {
  if (msg?.type === "AVTARA_ESC_STOP" && controlToggle.checked) {
    controlToggle.checked = false;
    chrome.storage.local.set({ avtaraControl: false });
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "set_control", enabled: false }));
    }
    appendBubble("msg-action", "Mouse control paused via ESC (voice stays live)");
  }
});
