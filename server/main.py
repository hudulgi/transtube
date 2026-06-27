"""TransTube proxy backend (FastAPI).

- POST /captions : fetch YouTube caption track + DeepL-translate -> Segment[]
- WS   /stt      : (M3b) receive audio chunks -> faster-whisper -> DeepL -> Segment[]

Keeps the DeepL key server-side; the extension never sees it.
"""

from __future__ import annotations

import asyncio
import json
import os
import time

import numpy as np
from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from captions import NoCaptionsError, fetch_captions
from translate import translate_batch

load_dotenv()

app = FastAPI(title="TransTube backend")

# The extension calls this from its service worker (host_permissions cover it),
# but permissive CORS also allows direct browser/devtools testing.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def _preload_whisper():
    """Warm the faster-whisper model at boot so the first STT chunk isn't a slow
    cold start. Set WHISPER_PRELOAD=0 to skip (e.g. if you only use captions)."""
    if os.getenv("WHISPER_PRELOAD", "1") != "1":
        return
    from stt import transcribe

    async def _warm():
        try:
            t0 = time.time()
            await asyncio.get_event_loop().run_in_executor(
                None, transcribe, np.zeros(16000, dtype=np.float32), 16000, None
            )
            print(f"[TransTube] whisper model preloaded in {time.time()-t0:.1f}s", flush=True)
        except Exception as e:
            print("[TransTube] whisper preload failed:", e, flush=True)

    asyncio.create_task(_warm())


class CaptionsRequest(BaseModel):
    videoId: str
    sourceLang: str | None = "auto"
    targetLang: str = "KO"


@app.get("/health")
def health():
    from stt import device_info
    from translate import _fake_enabled, _translator_name

    translator = _translator_name()
    model = {
        "claude": os.getenv("CLAUDE_MODEL", "claude-haiku-4-5"),
        "gemini": os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
    }.get(translator, os.getenv("DEEPL_MODEL", "quality_optimized"))
    return {
        "ok": True,
        "translator": translator,
        "model": model,
        "fakeTranslate": _fake_enabled(),
        "whisper": device_info(),
    }


@app.post("/captions")
def captions(req: CaptionsRequest):
    """Path A. Returns translated, timestamped segments, or signals STT is needed."""
    try:
        raw_segments, detected = fetch_captions(req.videoId, req.sourceLang)
    except NoCaptionsError as e:
        return {"source": "none", "needsStt": True, "reason": str(e)}

    texts = [s["text"] for s in raw_segments]
    translated = translate_batch(texts, target_lang=req.targetLang, source_lang=req.sourceLang)
    segments = [
        {"startMs": s["startMs"], "endMs": s["endMs"], "text": t}
        for s, t in zip(raw_segments, translated)
    ]
    return {
        "source": "captions",
        "videoId": req.videoId,
        "detectedLang": detected,
        "targetLang": req.targetLang,
        "segments": segments,
    }


@app.websocket("/stt")
async def stt(ws: WebSocket):
    """Path B. Protocol:

    1. client -> {"type":"init","sourceLang","targetLang"}
    2. repeat: client -> {"type":"chunk","startSec","sampleRate"} then a binary
       Float32 PCM frame; server -> {"type":"segments","segments":[...]}
    3. client -> {"type":"end"} or disconnect.
    """
    from stt import resample, transcribe  # lazy: only import faster-whisper when used
    from vad import StreamSegmenter

    await ws.accept()
    source_lang, target_lang = "auto", "KO"
    meta = None
    prev_src = ""  # previous utterance's source text, passed to DeepL as context
    segmenter = StreamSegmenter()
    loop = asyncio.get_event_loop()

    async def emit(video_start: float, audio16k):
        nonlocal prev_src
        t0 = time.time()
        raw = await loop.run_in_executor(None, transcribe, audio16k, 16000, source_lang, False)
        dur = len(audio16k) / 16000
        print(
            f"[stt] utterance@{video_start:6.1f}s dur={dur:4.1f}s "
            f"whisper={time.time()-t0:5.2f}s segs={len(raw)}",
            flush=True,
        )
        if not raw:
            return
        src_texts = [r["text"] for r in raw]
        translated = translate_batch(
            src_texts, target_lang=target_lang, source_lang=source_lang, context=prev_src or None
        )
        prev_src = " ".join(src_texts)[-400:]
        segments = [
            {
                "startMs": int((video_start + r["startSec"]) * 1000),
                "endMs": int((video_start + r["endSec"]) * 1000),
                "text": t,
            }
            for r, t in zip(raw, translated)
        ]
        await ws.send_json({"type": "segments", "segments": segments})

    try:
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            text = msg.get("text")
            data_bytes = msg.get("bytes")

            if text is not None:
                text = text.strip()
                if not text:
                    continue  # ignore empty/keepalive text frames
                try:
                    data = json.loads(text)
                except json.JSONDecodeError:
                    print(f"[stt] ignoring non-JSON text frame: {text[:80]!r}", flush=True)
                    continue
                kind = data.get("type")
                if kind == "init":
                    source_lang = data.get("sourceLang", "auto")
                    target_lang = data.get("targetLang", "KO")
                elif kind == "chunk":
                    meta = data
                elif kind == "end":
                    break
                continue

            if data_bytes is None or meta is None:
                continue

            pcm = np.frombuffer(data_bytes, dtype=np.float32)
            frame_vt = float(meta.get("startSec", 0.0))
            sample_rate = int(meta.get("sampleRate", 48000))
            meta = None

            # Silero VAD segments the continuous stream into whole utterances.
            audio16k = resample(pcm, sample_rate, 16000)
            for video_start, audio in segmenter.push(audio16k, frame_vt):
                await emit(video_start, audio)
    except WebSocketDisconnect:
        pass


_LINE_CHARS = int(os.getenv("DISPLAY_LINE_CHARS", "42"))   # max chars per line
_DISPLAY_LINES = int(os.getenv("DISPLAY_LINES", "2"))       # lines shown per subtitle block


def _wrap(text: str):
    lines, cur = [], ""
    for w in text.split(" "):
        if cur and len(cur) + 1 + len(w) > _LINE_CHARS:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    if cur:
        lines.append(cur)
    return lines


def _split_for_display(text: str, start: float, end: float):
    """Wrap a coherently-translated sentence into ~2-line blocks (newline-separated),
    distributing the sentence's time span across blocks proportionally. Keeps full
    translation context while showing a readable couple of lines at a time."""
    text = text.strip()
    lines = _wrap(text) or [text]
    blocks = ["\n".join(lines[i:i + _DISPLAY_LINES]) for i in range(0, len(lines), _DISPLAY_LINES)]
    if len(blocks) <= 1:
        return [(start, end, blocks[0])]
    weight = lambda b: max(1, len(b.replace("\n", "")))
    total = sum(weight(b) for b in blocks)
    out, t, dur = [], start, end - start
    for b in blocks:
        d = dur * (weight(b) / total)
        out.append((t, t + d, b))
        t += d
    return out


@app.websocket("/extract")
async def extract_ws(ws: WebSocket):
    """Look-ahead path. Downloads the video's audio, segments it with Silero VAD, and
    streams transcribed+translated segments (with absolute video timestamps) faster than
    real-time, so the extension can display them in exact sync.

    client -> {"type":"init","videoId","sourceLang","targetLang"}
    server -> {"type":"meta","total","durationSec"} then repeated {"type":"segments",...}
              then {"type":"done"}, or {"type":"error","message"}.
    """
    from diarize import SpeakerTracker
    from extract import extract_audio_16k
    from stt import transcribe
    from vad import segment_full

    await ws.accept()
    loop = asyncio.get_event_loop()
    try:
        init = await ws.receive_json()
    except Exception:
        await ws.close()
        return
    video_id = init.get("videoId")
    source_lang = init.get("sourceLang", "auto")
    target_lang = init.get("targetLang", "KO")
    if not video_id:
        await ws.send_json({"type": "error", "message": "no videoId"})
        await ws.close()
        return

    try:
        print(f"[extract] downloading {video_id} ...", flush=True)
        t0 = time.time()
        audio = await loop.run_in_executor(None, extract_audio_16k, video_id)
        utterances = await loop.run_in_executor(None, segment_full, audio)
        tracker = SpeakerTracker()  # incremental per-utterance speaker id (no upfront cost)
        dur = len(audio) / 16000
        print(f"[extract] {video_id}: {dur:.0f}s audio, {len(utterances)} utterances "
              f"(fetch+VAD {time.time()-t0:.1f}s)", flush=True)
        await ws.send_json({"type": "meta", "total": len(utterances), "durationSec": dur})

        # Assemble sentences, then translate them a BATCH at a time joined by newlines.
        # DeepL keeps a consistent register (e.g. Korean 존/반말) within one text but not
        # across separate calls — so batching avoids tone flip-flopping between sentences,
        # while line-by-line output preserves per-sentence timing. A carried-over tail
        # line anchors tone across batches.
        empty = 0
        pend = None       # current sentence being assembled
        batch = []        # sentences awaiting batched translation
        batch_spk = None  # speaker of the current batch (flush on speaker change)
        last_spk = None   # speaker of the previously emitted batch (for the "- " marker)
        prev_tail = ""    # last source sentence of the previous batch (tone anchor)
        # Sentences per translation call. Bigger = far fewer API requests = fewer 429s
        # (at the cost of slightly larger/less granular subtitle chunks). Tune via env.
        BATCH_N = int(os.getenv("TRANSLATE_BATCH_SENTENCES", "10"))
        BATCH_MAX_SEC = float(os.getenv("TRANSLATE_BATCH_MAX_SEC", "45"))

        def ends_sentence(t: str) -> bool:
            return t.rstrip().endswith((".", "?", "!", "。", "？", "！", "…"))

        async def flush_batch(force=False):
            nonlocal batch, batch_spk, last_spk, prev_tail
            if not batch:
                return
            span = batch[-1]["end"] - batch[0]["start"]
            if not force and len(batch) < BATCH_N and span < BATCH_MAX_SEC:
                return
            srcs = [b["text"] for b in batch]
            ctx = [prev_tail] if prev_tail else []
            joined = "\n".join(ctx + srcs)
            res = await loop.run_in_executor(None, translate_batch, [joined], target_lang, source_lang, None)
            out = (res[0] if res else "").split("\n")
            if ctx and len(out) == len(ctx) + len(srcs):
                out = out[len(ctx):]  # drop the context line's translation
            if len(out) != len(srcs):
                # line count drifted -> safe per-sentence fallback (tone may vary here)
                out = await loop.run_in_executor(None, translate_batch, srcs, target_lang, source_lang, None)
            prev_tail = srcs[-1][-200:]
            spk = batch_spk
            cur, batch, batch_spk = batch, [], None
            segments = []
            for b, txt in zip(cur, out):
                for (s, e, c) in _split_for_display(txt, b["start"], b["end"]):
                    segments.append({"startMs": int(s * 1000), "endMs": int(e * 1000), "text": c})
            # Mark a speaker change with a leading "- " (subtitle dialogue convention).
            if segments and last_spk is not None and spk != last_spk:
                segments[0]["text"] = "- " + segments[0]["text"]
            last_spk = spk
            await ws.send_json({"type": "segments", "segments": segments})

        async def add_sentence(s, spk):
            nonlocal batch_spk
            if batch and spk != batch_spk:
                await flush_batch(force=True)  # don't mix speakers in one translation
            batch.append(s)
            batch_spk = spk
            await flush_batch()

        async def finalize(spk):
            nonlocal pend
            if pend and pend["text"].strip():
                await add_sentence(pend, spk)
            pend = None

        speakers_seen = set()
        prev_utt_spk = None
        for video_start, aud in utterances:
            raw = await loop.run_in_executor(None, transcribe, aud, 16000, source_lang, False)
            if not raw:
                empty += 1  # VAD found speech but Whisper produced no text
                continue
            utt_spk = await loop.run_in_executor(None, tracker.speaker_of, aud)
            speakers_seen.add(utt_spk)
            if prev_utt_spk is not None and utt_spk != prev_utt_spk:
                print(f"[diarize] speaker change @{video_start:6.0f}s: {prev_utt_spk} -> {utt_spk}", flush=True)
            prev_utt_spk = utt_spk
            for r in raw:
                tx = r["text"].strip()
                if not tx:
                    continue
                st = video_start + r["startSec"]
                en = video_start + r["endSec"]
                if pend is None:
                    pend = {"start": st, "end": en, "text": tx}
                else:
                    pend["end"] = en
                    pend["text"] = (pend["text"] + " " + tx).strip()
                if ends_sentence(tx) or (pend["end"] - pend["start"]) >= 8 or len(pend["text"]) >= 200:
                    await finalize(utt_spk)
            await finalize(utt_spk)  # utterance (silence) boundary = natural sentence break
        await finalize(0)
        await flush_batch(force=True)
        print(f"[diarize] {video_id}: {len(speakers_seen)} speaker(s) detected "
              f"({'on' if tracker.ok else 'DISABLED'})", flush=True)
        if empty:
            print(f"[extract] {video_id}: {empty}/{len(utterances)} utterances had no "
                  f"transcription (quiet/music/non-speech)", flush=True)
        await ws.send_json({"type": "done"})
    except WebSocketDisconnect:
        pass
    except Exception as e:
        print(f"[extract] failed for {video_id}: {e}", flush=True)
        try:
            await ws.send_json({"type": "error", "message": str(e)})
        except Exception:
            pass
    finally:
        try:
            await ws.close()
        except Exception:
            pass


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
