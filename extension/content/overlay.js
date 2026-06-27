// TransTube content script: renders synced translated subtitles over the YouTube player.
// Data-source agnostic — it just consumes Segment[] ({startMs, endMs, text}) from the background.

(() => {
  "use strict";

  console.log("%c[TransTube] content build 0.4.4 (hide subtitles during ads)", "color:#1558d6;font-weight:bold");

  let settings = null;
  let segments = [];
  let currentVideoId = null;
  let rafId = null;
  let overlayEl = null;
  let textEl = null;
  let lastText = "";
  let liveMode = false; // STT subtitles arrive late; hold the latest at the live edge
  const LIVE_HOLD_MS = 8000;
  let extractPort = null; // port to backend /extract relay (look-ahead path)
  let progressEl = null;
  let durationMs = 0;        // video duration from extraction meta (for progress %)
  let progressHideTimer = null;
  // Start-hold buffering (extract mode): pause until enough subtitle lead is ready.
  let coverageMs = 0;        // furthest subtitle end time received
  let extractionDone = false;
  let buffering = false;     // currently holding playback for buffer
  let pausedForBuffer = false;
  let holdTimer = null;
  const HOLD_TARGET_MS = 5000; // subtitle lead to accumulate before releasing
  const HOLD_TIMEOUT_MS = 20000;

  const log = (...a) => console.debug("[TransTube]", ...a);

  // ---- helpers ----
  function getVideoId() {
    const u = new URL(location.href);
    if (u.pathname === "/watch") return u.searchParams.get("v");
    const m = u.pathname.match(/^\/(?:shorts|embed)\/([^/?]+)/);
    return m ? m[1] : null;
  }

  function getVideoEl() {
    return document.querySelector(".html5-main-video, video.video-stream, video");
  }

  function getPlayerEl() {
    return document.querySelector("#movie_player, .html5-video-player");
  }

  // During ads YouTube reuses the same <video>, so currentTime points into the ad's
  // timeline — hide content subtitles until the ad finishes.
  function isAdShowing() {
    const p = getPlayerEl();
    return !!p && p.classList.contains("ad-showing");
  }

  function send(type, payload) {
    return new Promise((resolve) => {
      chrome.runtime.sendMessage({ type, ...payload }, (resp) => resolve(resp));
    });
  }

  function stopStt() {
    if (window.TransTubeSTT?.active) window.TransTubeSTT.stop();
  }

  // Merge incrementally-arriving segments: keep sorted by startMs, drop exact dups.
  function mergeSegments(incoming) {
    if (!incoming?.length) return;
    const seen = new Set(segments.map((s) => s.startMs + ":" + s.endMs));
    for (const s of incoming) {
      const key = s.startMs + ":" + s.endMs;
      if (!seen.has(key)) { segments.push(s); seen.add(key); }
    }
    segments.sort((a, b) => a.startMs - b.startMs);
  }

  // ---- overlay DOM ----
  function ensureOverlay() {
    const player = getPlayerEl();
    if (!player) return false;
    if (overlayEl && overlayEl.parentElement === player) return true;

    overlayEl = document.createElement("div");
    overlayEl.className = "transtube-overlay";
    textEl = document.createElement("span");
    textEl.className = "transtube-text";
    overlayEl.appendChild(textEl);
    player.appendChild(overlayEl);
    applyStyle();
    return true;
  }

  function applyStyle() {
    if (!overlayEl || !settings) return;
    overlayEl.style.setProperty("--tt-font-size", `${settings.fontSizePx}px`);
    overlayEl.style.setProperty("--tt-bg-opacity", String(settings.bgOpacity));
    overlayEl.dataset.position = settings.position;
    overlayEl.style.display = settings.enabled ? "" : "none";
  }

  function setText(text) {
    if (!textEl) return;
    if (text) {
      textEl.textContent = text;
      overlayEl.classList.add("transtube-visible");
    } else {
      overlayEl.classList.remove("transtube-visible");
    }
  }

  // ---- subtitle-generation progress badge (extraction mode) ----
  function setProgress(text) {
    if (progressHideTimer) { clearTimeout(progressHideTimer); progressHideTimer = null; }
    const player = getPlayerEl();
    if (!text || !player || !settings?.enabled || settings?.showProgress === false) {
      if (progressEl) progressEl.classList.remove("transtube-visible");
      return;
    }
    if (!progressEl || progressEl.parentElement !== player) {
      progressEl = document.createElement("div");
      progressEl.className = "transtube-progress";
      player.appendChild(progressEl);
    }
    progressEl.textContent = text;
    progressEl.classList.add("transtube-visible");
  }

  function updateProgress() {
    if (!durationMs) return;
    const pct = Math.min(99, Math.round((coverageMs / durationMs) * 100));
    setProgress(`자막 ${pct}%`);
  }

  function finishProgress() {
    setProgress("자막 완료");
    progressHideTimer = setTimeout(() => { if (progressEl) progressEl.classList.remove("transtube-visible"); }, 2000);
  }

  function hideProgress() {
    durationMs = 0;
    if (progressHideTimer) { clearTimeout(progressHideTimer); progressHideTimer = null; }
    if (progressEl) progressEl.classList.remove("transtube-visible");
  }

  // ---- sync loop ----
  // Binary search for the segment whose [start,end) contains tMs.
  function findSegment(tMs) {
    let lo = 0, hi = segments.length - 1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      const s = segments[mid];
      if (tMs < s.startMs) hi = mid - 1;
      else if (tMs >= s.endMs) lo = mid + 1;
      else return mid;
    }
    return -1;
  }

  // Timeline-based text for the current playhead, so seeking always re-shows
  // already-generated subtitles. In live mode the leading edge lags (the segment
  // containing "now" isn't ready yet), so fall back to the most recent segment.
  function pickText(tMs) {
    if (!segments.length) return "";
    const idx = findSegment(tMs);
    if (idx >= 0) return segments[idx].text;
    if (liveMode) {
      let lo = 0, hi = segments.length - 1, res = -1;
      while (lo <= hi) {
        const mid = (lo + hi) >> 1;
        if (segments[mid].startMs <= tMs) { res = mid; lo = mid + 1; } else hi = mid - 1;
      }
      if (res >= 0 && tMs - segments[res].startMs < LIVE_HOLD_MS) return segments[res].text;
    }
    return "";
  }

  function tick() {
    rafId = requestAnimationFrame(tick);
    if (!settings?.enabled) {
      if (lastText) { setText(""); lastText = ""; }
      return;
    }
    if (buffering) return; // showing the "buffering" indicator; don't overwrite
    if (isAdShowing()) { if (lastText) { setText(""); lastText = ""; } return; }
    const video = getVideoEl();
    if (!video) return;
    const txt = pickText(video.currentTime * 1000);
    if (txt !== lastText) { lastText = txt; setText(txt); }
  }

  function startLoop() {
    if (rafId == null) rafId = requestAnimationFrame(tick);
  }
  function stopLoop() {
    if (rafId != null) cancelAnimationFrame(rafId);
    rafId = null;
  }

  // ---- lifecycle ----
  async function loadForCurrentVideo() {
    const vid = getVideoId();
    currentVideoId = vid;
    segments = [];
    lastText = "";
    liveMode = false;
    stopStt();
    stopExtraction();
    setText("");
    if (!vid) return;

    if (!ensureOverlay()) {
      // Player not ready yet; retry shortly.
      setTimeout(loadForCurrentVideo, 500);
      return;
    }

    const resp = await send("GET_SEGMENTS", {
      payload: { videoId: vid, sourceLang: settings.sourceLang, targetLang: settings.targetLang },
    });
    // Ignore if the user navigated away while we were fetching.
    if (currentVideoId !== vid) return;

    if (resp?.source === "captions" && resp.segments?.length) {
      segments = resp.segments;
      log(`loaded ${segments.length} caption segments for ${vid}`);
    } else {
      log("captions unavailable", resp);
    }

    // Use STT when forced, or when no captions are available (auto).
    const wantStt =
      settings.forcePath === "stt" ||
      (settings.forcePath !== "captions" && (resp?.needsStt || !segments.length));
    if (wantStt) {
      if (settings.sttMode === "live") startLiveStt(vid);
      else startExtraction(vid); // look-ahead: exact sync
    }

    startLoop();
  }

  // Look-ahead path: backend downloads + processes the whole audio and streams
  // segments with absolute timestamps -> exact sync (not live mode).
  function startExtraction(vid) {
    liveMode = false;
    stopExtraction();
    coverageMs = 0;
    extractionDone = false;
    extractPort = chrome.runtime.connect({ name: "extract" });
    extractPort.onMessage.addListener((msg) => {
      if (currentVideoId !== vid) return;
      if (msg.type === "segments") {
        mergeSegments(msg.segments);
        for (const s of msg.segments) if (s.endMs > coverageMs) coverageMs = s.endMs;
        updateProgress();
      } else if (msg.type === "meta") {
        log(`extraction: ${msg.total} utterances, ${Math.round(msg.durationSec)}s`);
        durationMs = (msg.durationSec || 0) * 1000;
        updateProgress();
      } else if (msg.type === "done") {
        log("extraction done");
        extractionDone = true;
        releaseHold();
        finishProgress();
      } else if (msg.type === "error") {
        log("extraction failed -> live STT:", msg.message);
        releaseHold();
        hideProgress();
        stopExtraction();
        startLiveStt(vid);
      }
    });
    extractPort.onDisconnect.addListener(() => { extractPort = null; });
    extractPort.postMessage({
      type: "init", videoId: vid, sourceLang: settings.sourceLang, targetLang: settings.targetLang,
    });
    log("extraction started (look-ahead, exact sync)");
    if (settings.holdAtStart) beginHold(vid);
  }

  // Pause playback at the start until ~HOLD_TARGET_MS of subtitles are ready.
  function beginHold(vid) {
    const video = getVideoEl();
    if (!video) return;
    buffering = true;
    pausedForBuffer = true;
    try { video.pause(); } catch {}
    setText("⏳ 자막 준비 중…");
    const started = Date.now();
    clearInterval(holdTimer);
    holdTimer = setInterval(() => {
      if (currentVideoId !== vid) { clearInterval(holdTimer); return; }
      const enough = coverageMs >= HOLD_TARGET_MS || extractionDone || Date.now() - started > HOLD_TIMEOUT_MS;
      if (enough) releaseHold();
    }, 250);
  }

  function releaseHold() {
    if (holdTimer) { clearInterval(holdTimer); holdTimer = null; }
    if (!buffering) return;
    buffering = false;
    setText("");
    const video = getVideoEl();
    if (pausedForBuffer && video) { try { video.play(); } catch {} }
    pausedForBuffer = false;
  }

  function stopExtraction() {
    if (extractPort) { try { extractPort.disconnect(); } catch {} extractPort = null; }
    if (holdTimer) { clearInterval(holdTimer); holdTimer = null; }
    buffering = false;
    pausedForBuffer = false;
    hideProgress();
  }

  // Real-time capture fallback (live mode, ~few-sec lag).
  function startLiveStt(vid) {
    const video = getVideoEl();
    if (!video || !window.TransTubeSTT) return;
    window.TransTubeSTT.start({
      video,
      sourceLang: settings.sourceLang,
      targetLang: settings.targetLang,
      onSegments: (segs) => {
        if (currentVideoId !== vid) return;
        mergeSegments(segs);
      },
    }).then((ok) => { liveMode = ok; log(ok ? "live STT started" : "live STT unavailable"); });
  }

  function onNavigate() {
    const vid = getVideoId();
    if (vid !== currentVideoId) loadForCurrentVideo();
  }

  async function init() {
    settings = await send("GET_SETTINGS", {});
    log("settings", settings);

    // YouTube is an SPA — react to its soft navigations plus a URL poll fallback.
    window.addEventListener("yt-navigate-finish", onNavigate);
    let lastHref = location.href;
    setInterval(() => {
      if (location.href !== lastHref) {
        lastHref = location.href;
        onNavigate();
      }
    }, 800);

    chrome.runtime.onMessage.addListener((msg) => {
      if (msg?.type === "SETTINGS_CHANGED") {
        const prev = settings;
        settings = msg.settings;
        applyStyle();
        if (!settings.enabled) {
          stopStt();
          stopExtraction();
          return;
        }
        // Re-fetch if re-enabled or if language/path/mode changed.
        if ((!prev.enabled && settings.enabled) ||
            prev.sourceLang !== settings.sourceLang ||
            prev.targetLang !== settings.targetLang ||
            prev.forcePath !== settings.forcePath ||
            prev.sttMode !== settings.sttMode) {
          loadForCurrentVideo();
        }
      }
    });

    loadForCurrentVideo();
  }

  init();
})();
