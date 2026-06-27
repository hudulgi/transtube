// Options page — reads/writes settings via the background (single source of truth).

const FIELDS = {
  enabled: { el: "enabled", prop: "checked" },
  backendUrl: { el: "backendUrl", prop: "value" },
  sourceLang: { el: "sourceLang", prop: "value" },
  targetLang: { el: "targetLang", prop: "value" },
  forcePath: { el: "forcePath", prop: "value" },
  sttMode: { el: "sttMode", prop: "value" },
  holdAtStart: { el: "holdAtStart", prop: "checked" },
  showProgress: { el: "showProgress", prop: "checked" },
  fontSizePx: { el: "fontSizePx", prop: "value", num: true },
  position: { el: "position", prop: "value" },
  bgOpacity: { el: "bgOpacity", prop: "value", num: true },
};

function send(type, extra) {
  return new Promise((resolve) => chrome.runtime.sendMessage({ type, ...extra }, resolve));
}

function reflectRanges() {
  document.getElementById("fontSizeVal").textContent = document.getElementById("fontSizePx").value;
  document.getElementById("bgOpacityVal").textContent = document.getElementById("bgOpacity").value;
}

async function load() {
  const s = await send("GET_SETTINGS");
  for (const [key, f] of Object.entries(FIELDS)) {
    document.getElementById(f.el)[f.prop] = s[key];
  }
  reflectRanges();
}

async function save() {
  const patch = {};
  for (const [key, f] of Object.entries(FIELDS)) {
    let v = document.getElementById(f.el)[f.prop];
    if (f.num) v = Number(v);
    patch[key] = v;
  }
  await send("SAVE_SETTINGS", { patch });
  const status = document.getElementById("status");
  status.textContent = "저장됨 ✓";
  setTimeout(() => (status.textContent = ""), 1500);
}

document.getElementById("fontSizePx").addEventListener("input", reflectRanges);
document.getElementById("bgOpacity").addEventListener("input", reflectRanges);
document.getElementById("save").addEventListener("click", save);
load();
