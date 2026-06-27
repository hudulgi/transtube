// LOOK-AHEAD SPIKE (M4): hidden same-origin youtube.com/embed iframe played ahead,
// audio tapped via captureStream(). Avoids injecting the IFrame API script (blocked by
// YouTube Trusted Types); starts playback via enablejsapi postMessage + inner DOM.
// Run __ttLeadSpike() in the console on a /watch page; cleanup __ttSpikeStop().

(() => {
  "use strict";
  const log = (...a) => console.log("%c[TT-LeadSpike]", "color:#c026d3;font-weight:bold", ...a);
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const curVid = () => new URL(location.href).searchParams.get("v");

  async function run(videoId) {
    videoId = videoId || curVid();
    if (!videoId) return log("no video id");
    log("starting (direct embed) for", videoId);

    const iframe = document.createElement("iframe");
    iframe.src =
      `https://www.youtube.com/embed/${videoId}` +
      `?enablejsapi=1&autoplay=1&mute=1&controls=0&playsinline=1&origin=${encodeURIComponent(location.origin)}`;
    iframe.allow = "autoplay";
    // VISIBLE in the viewport on purpose: testing whether off-screen/hidden iframes
    // are what blocks autoplay. A small player appears top-right during the spike.
    Object.assign(iframe.style, {
      position: "fixed", top: "8px", right: "8px", width: "320px", height: "180px",
      opacity: "1", zIndex: "2147483647", border: "2px solid magenta",
    });
    document.body.appendChild(iframe);
    window.__ttSpikeIframe = iframe;
    log("a small player should appear top-right — that's the lead spike");

    const cmd = (func, args = []) => {
      try { iframe.contentWindow.postMessage(JSON.stringify({ event: "command", func, args }), "*"); } catch {}
    };

    await new Promise((r) => { iframe.addEventListener("load", r, { once: true }); setTimeout(r, 8000); });
    cmd("mute"); cmd("setPlaybackRate", [2]); cmd("playVideo");

    let doc = null;
    try { doc = iframe.contentDocument; } catch (e) { log("inner doc blocked:", e.message); }
    log("inner doc accessible:", !!doc);
    if (!doc) return log("RESULT: cannot reach inner embed DOM");

    // Nudge playback over ~18s: postMessage + inner <video>.play() + play-button click.
    let video = null;
    for (let i = 0; i < 60; i++) {
      video = doc.querySelector("video");
      if (video) {
        try { video.muted = true; video.playbackRate = 2; video.play().catch(() => {}); } catch {}
        if (video.paused) {
          const btn = doc.querySelector(".ytp-large-play-button, .ytp-play-button");
          if (btn) try { btn.click(); } catch {}
        }
      }
      if (video && video.readyState > 0 && video.currentTime > 0) break;
      cmd("playVideo");
      await sleep(300);
    }
    if (!video || video.readyState === 0 || video.currentTime === 0) {
      return log("RESULT: embed never started — readyState", video && video.readyState, "t", video && video.currentTime, "(embedding/autoplay blocked?)");
    }
    log("video playing: readyState", video.readyState, "t", video.currentTime.toFixed(2), "rate", video.playbackRate, "paused", video.paused);

    let stream;
    try { stream = video.captureStream ? video.captureStream() : video.mozCaptureStream(); }
    catch (e) { return log("RESULT: captureStream threw:", e.message); }
    const tracks = stream.getAudioTracks();
    log("audio tracks:", tracks.length);
    if (!tracks.length) return log("RESULT: no audio track from embed captureStream");

    const ctx = new AudioContext();
    await ctx.resume().catch(() => {});
    const srcNode = ctx.createMediaStreamSource(stream);
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 2048;
    srcNode.connect(analyser);
    const buf = new Float32Array(analyser.fftSize);

    let ticks = 0;
    log("measuring RMS... ticks 1-6 MUTED, 7-12 UNMUTED (you may briefly hear audio)");
    const iv = setInterval(() => {
      ticks++;
      if (ticks === 7) { cmd("unMute"); video.muted = false; log(">>> unmuting to compare"); }
      analyser.getFloatTimeDomainData(buf);
      let s = 0; for (let i = 0; i < buf.length; i++) s += buf[i] * buf[i];
      const rms = Math.sqrt(s / buf.length);
      log(`t=${video.currentTime.toFixed(1)}s muted=${video.muted} rms=${rms.toFixed(4)} ${rms > 1e-3 ? "<-- AUDIO ✓" : "(silent)"}`);
      if (ticks >= 12) { clearInterval(iv); cmd("mute"); video.muted = true; log("RESULT: done. Cleanup with __ttSpikeStop()"); }
    }, 1000);

    window.__ttSpikeStop = () => { clearInterval(iv); try { ctx.close(); } catch {} iframe.remove(); log("stopped & cleaned up"); };
  }

  window.__ttLeadSpike = run;
  log("loaded — run  __ttLeadSpike()  on a /watch page");
})();
