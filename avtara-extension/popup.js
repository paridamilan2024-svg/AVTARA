const DEFAULT_API_BASE = "https://avtara-app-287548004965.asia-south1.run.app";

const apiBaseEl = document.getElementById("apiBase");
const emailEl = document.getElementById("email");
const passwordEl = document.getElementById("password");
const enabledEl = document.getElementById("enabledToggle");
const statusEl = document.getElementById("status");

chrome.storage.local.get(["avtaraApiBase", "avtaraToken", "avtaraEmail", "avtaraEnabled"], (res) => {
  apiBaseEl.value = res.avtaraApiBase || DEFAULT_API_BASE;
  if (res.avtaraEmail) emailEl.value = res.avtaraEmail;
  enabledEl.checked = res.avtaraEnabled !== false;
  if (res.avtaraToken) {
    statusEl.textContent = `Connected as ${res.avtaraEmail || "AVTARA user"}`;
  }
});

enabledEl.addEventListener("change", () => {
  chrome.storage.local.set({ avtaraEnabled: enabledEl.checked });
});

document.getElementById("loginBtn").addEventListener("click", async () => {
  const base = (apiBaseEl.value || DEFAULT_API_BASE).trim().replace(/\/+$/, "");
  const email = emailEl.value.trim();
  const password = passwordEl.value;
  if (!email || !password) {
    statusEl.textContent = "Enter email and password.";
    return;
  }
  statusEl.textContent = "Signing in...";
  try {
    const resp = await fetch(`${base}/api/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password }),
    });
    const data = await resp.json();
    if (!resp.ok || !data.token) {
      statusEl.textContent = data.detail || "Login failed.";
      return;
    }
    await chrome.storage.local.set({
      avtaraApiBase: base,
      avtaraToken: data.token,
      avtaraEmail: email,
      avtaraEnabled: enabledEl.checked,
    });
    passwordEl.value = "";
    statusEl.textContent = `Connected as ${email}! Refresh your Salesforce tab.`;
  } catch (err) {
    statusEl.textContent = `Error: ${err.message}`;
  }
});

document.getElementById("logoutBtn").addEventListener("click", async () => {
  await chrome.storage.local.remove(["avtaraToken"]);
  statusEl.textContent = "Signed out.";
});
