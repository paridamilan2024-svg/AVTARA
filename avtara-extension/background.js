const DEFAULT_API_BASE = "https://avtara-app-287548004965.asia-south1.run.app";

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg?.type === "AVTARA_ASSIST") {
    handleAssist(msg, sender)
      .then((res) => sendResponse(res))
      .catch((err) => sendResponse({ ok: false, reply: String(err?.message || err) }));
    return true; // keep channel open for async response
  }
});

async function handleAssist(msg, sender) {
  const cfg = await chrome.storage.local.get(["avtaraApiBase", "avtaraToken"]);
  const apiBase = (cfg.avtaraApiBase || DEFAULT_API_BASE).replace(/\/+$/, "");
  const token = (cfg.avtaraToken || "").trim();
  if (!token) {
    return {
      ok: false,
      reply: "Please sign in via the AVTARA extension popup (top-right Chrome toolbar) first.",
      action: { type: "none", requires_confirmation: false },
    };
  }

  let screenshotB64 = "";
  try {
    const winId = sender?.tab?.windowId ?? chrome.windows.WINDOW_ID_CURRENT;
    screenshotB64 = await chrome.tabs.captureVisibleTab(winId, { format: "jpeg", quality: 65 });
  } catch (e) {
    // Fallback without screenshot if tab capture is restricted
    screenshotB64 = "";
  }

  const resp = await fetch(`${apiBase}/api/copilot/assist`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({
      goal: msg.goal || "",
      mode: msg.mode || "talk",
      page_url: msg.page_url || "",
      page_title: msg.page_title || "",
      screenshot_b64: screenshotB64,
      elements: msg.elements || [],
      history: msg.history || [],
    }),
  });

  if (!resp.ok) {
    const txt = await resp.text();
    let detail = txt;
    try {
      detail = JSON.parse(txt).detail || txt;
    } catch (_) {}
    return {
      ok: false,
      reply: `AVTARA error (${resp.status}): ${detail}`,
      action: { type: "none", requires_confirmation: false },
    };
  }
  return await resp.json();
}
