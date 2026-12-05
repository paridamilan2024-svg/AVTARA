chrome.runtime.onInstalled.addListener(() => {
  if (chrome.sidePanel?.setPanelBehavior) {
    chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});
  }
});

if (chrome.sidePanel?.setPanelBehavior) {
  chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg?.type === "AVTARA_OPEN_SIDEPANEL") {
    const winId = sender?.tab?.windowId;
    if (winId && chrome.sidePanel?.open) {
      chrome.sidePanel
        .open({ windowId: winId })
        .then(() => sendResponse({ ok: true }))
        .catch((e) => sendResponse({ ok: false, error: String(e) }));
      return true;
    }
    sendResponse({ ok: false, error: "Click the AVTARA icon in your Chrome toolbar to open the Side Panel." });
    return false;
  }

  if (msg?.type === "AVTARA_CAPTURE_TAB") {
    chrome.tabs
      .captureVisibleTab(chrome.windows.WINDOW_ID_CURRENT, { format: "jpeg", quality: 62 })
      .then((dataUrl) => sendResponse({ ok: true, screenshot_b64: dataUrl || "" }))
      .catch(() => sendResponse({ ok: false, screenshot_b64: "" }));
    return true;
  }
});
