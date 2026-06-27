// TransTube background service worker (MV3, module).
// Single source of truth for settings; broker for segment requests.

const DEFAULTS = {
  enabled: true,
  backendUrl: "http://localhost:8000",
  sourceLang: "auto", // "auto" or a DeepL source code like "EN"
  targetLang: "KO",
  fontSizePx: 24,
  position: "bottom", // "bottom" | "top"
  bgOpacity: 0.6,
  forcePath: "auto", // "auto" | "captions" | "stt"
  sttMode: "extract", // "extract" (look-ahead, exact sync) | "live" (real-time capture)
  holdAtStart: true, // hold playback at start until enough subtitle lead is buffered (extract mode)
  showProgress: true, // show the subtitle-generation progress badge (extract mode)
};

async function getSettings() {
  const stored = await chrome.storage.sync.get(DEFAULTS);
  return { ...DEFAULTS, ...stored };
}

async function saveSettings(patch) {
  const next = { ...(await getSettings()), ...patch };
  await chrome.storage.sync.set(next);
  // Notify all YouTube tabs so the overlay can react live.
  const tabs = await chrome.tabs.query({ url: "*://www.youtube.com/*" });
  for (const tab of tabs) {
    chrome.tabs.sendMessage(tab.id, { type: "SETTINGS_CHANGED", settings: next }).catch(() => {});
  }
  return next;
}

async function getSegments({ videoId, sourceLang, targetLang }) {
  const { backendUrl, forcePath } = await getSettings();
  if (forcePath === "stt") {
    // Skip captions entirely; the content script will start audio capture.
    return { source: "none", needsStt: true, segments: [] };
  }
  try {
    const resp = await fetch(`${backendUrl}/captions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ videoId, sourceLang, targetLang }),
    });
    if (!resp.ok) return { source: "error", reason: `backend ${resp.status}`, segments: [] };
    const data = await resp.json();
    // data.source is "captions" (segments present) or "none" (needsStt -> handled in M3b).
    return { ...data, segments: data.segments || [] };
  } catch (e) {
    return { source: "error", reason: String(e), segments: [] };
  }
}

// ---- STT relay: content script <-> backend /stt WebSocket ----
// The WebSocket lives in the service worker (extension origin) to avoid page
// mixed-content restrictions on ws://localhost from an https YouTube page.
chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== "stt") return;

  let ws = null;
  let init = null;
  const pending = []; // audio chunks queued until the socket is open

  function b64ToArrayBuffer(b64) {
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return bytes.buffer;
  }

  function sendChunk(msg) {
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      pending.push(msg);
      return;
    }
    ws.send(JSON.stringify({ type: "chunk", startSec: msg.startSec, sampleRate: msg.sampleRate }));
    ws.send(b64ToArrayBuffer(msg.pcmB64)); // decode base64 -> binary frame
  }

  async function openWs() {
    const { backendUrl } = await getSettings();
    const url = backendUrl.replace(/^http/, "ws") + "/stt";
    ws = new WebSocket(url);
    ws.binaryType = "arraybuffer";
    ws.onopen = () => {
      ws.send(JSON.stringify({ type: "init", ...init }));
      while (pending.length) sendChunk(pending.shift());
    };
    ws.onmessage = (e) => {
      try {
        const data = JSON.parse(e.data);
        if (data.type === "segments") port.postMessage({ type: "segments", segments: data.segments });
      } catch {}
    };
    ws.onerror = () => port.postMessage({ type: "error", message: "stt socket error" });
  }

  port.onMessage.addListener((msg) => {
    if (msg?.type === "init") {
      init = { sourceLang: msg.sourceLang, targetLang: msg.targetLang };
      openWs();
    } else if (msg?.type === "audio") {
      sendChunk(msg);
    }
  });

  port.onDisconnect.addListener(() => {
    try {
      if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "end" }));
      if (ws) ws.close();
    } catch {}
    ws = null;
  });
});

// ---- Extraction relay: content script <-> backend /extract WebSocket ----
// The client only sends an init; the backend streams back meta/segments/done/error.
chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== "extract") return;

  let ws = null;

  async function openWs(init) {
    const { backendUrl } = await getSettings();
    ws = new WebSocket(backendUrl.replace(/^http/, "ws") + "/extract");
    ws.onopen = () => ws.send(JSON.stringify({ type: "init", ...init }));
    ws.onmessage = (e) => { try { port.postMessage(JSON.parse(e.data)); } catch {} };
    ws.onerror = () => { try { port.postMessage({ type: "error", message: "extract socket error" }); } catch {} };
  }

  port.onMessage.addListener((msg) => {
    if (msg?.type === "init") openWs(msg);
  });
  port.onDisconnect.addListener(() => { try { if (ws) ws.close(); } catch {} ws = null; });
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  (async () => {
    switch (msg?.type) {
      case "GET_SETTINGS":
        sendResponse(await getSettings());
        break;
      case "SAVE_SETTINGS":
        sendResponse(await saveSettings(msg.patch || {}));
        break;
      case "GET_SEGMENTS":
        sendResponse(await getSegments(msg.payload || {}));
        break;
      default:
        sendResponse({ error: `unknown message type: ${msg?.type}` });
    }
  })();
  return true; // keep the message channel open for async sendResponse
});
