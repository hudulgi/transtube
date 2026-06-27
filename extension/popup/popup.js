// Popup — quick toggle + target language. Persists via the background.

function send(type, extra) {
  return new Promise((resolve) => chrome.runtime.sendMessage({ type, ...extra }, resolve));
}

async function init() {
  const s = await send("GET_SETTINGS");
  const enabled = document.getElementById("enabled");
  const target = document.getElementById("targetLang");
  enabled.checked = s.enabled;
  target.value = s.targetLang;

  enabled.addEventListener("change", () => send("SAVE_SETTINGS", { patch: { enabled: enabled.checked } }));
  target.addEventListener("change", () => send("SAVE_SETTINGS", { patch: { targetLang: target.value } }));
  document.getElementById("openOptions").addEventListener("click", () => chrome.runtime.openOptionsPage());
}

init();
