async function requestMic() {
  const msg = document.getElementById("msg");
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    stream.getTracks().forEach((t) => t.stop());
    await chrome.storage.local.set({ avtaraMicGranted: true });
    msg.textContent = "Microphone enabled! Returning to your tab...";
    setTimeout(() => window.close(), 500);
  } catch (err) {
    msg.textContent = "Please click the camera/mic icon in the address bar and allow microphone access.";
  }
}

document.getElementById("grantBtn").addEventListener("click", requestMic);
requestMic();
