"""Local speech-to-text via faster-whisper.

Loads the model once (lazily) and transcribes float32 PCM windows. Model size,
device, and compute type are configurable via env so weaker machines can drop to
"tiny"/"base". Pluggable: swap this module to call a hosted STT API instead.
"""

from __future__ import annotations

import os
from typing import List

import numpy as np

WHISPER_SR = 16000

_model = None


def _cuda_count() -> int:
    try:
        import ctranslate2

        return ctranslate2.get_cuda_device_count()
    except Exception:
        return 0


def device_info() -> dict:
    """Configured/effective STT device — surfaced via /health and the load log."""
    return {
        "model": os.getenv("WHISPER_MODEL", "base"),
        "device": os.getenv("WHISPER_DEVICE", "cpu"),
        "compute": os.getenv("WHISPER_COMPUTE", "int8"),
        "cudaDevices": _cuda_count(),
        "loaded": _model is not None,
    }


def _get_model():
    global _model
    if _model is None:
        from faster_whisper import WhisperModel

        size = os.getenv("WHISPER_MODEL", "base")
        device = os.getenv("WHISPER_DEVICE", "cpu")
        compute = os.getenv("WHISPER_COMPUTE", "int8")
        _model = WhisperModel(size, device=device, compute_type=compute)
        print(f"[stt] whisper loaded: model={size} device={device} compute={compute} "
              f"(CUDA devices available: {_cuda_count()})", flush=True)
    return _model


def resample(audio: np.ndarray, sr_in: int, sr_out: int = WHISPER_SR) -> np.ndarray:
    """Linear resample mono float32 audio. Fine for speech STT."""
    if sr_in == sr_out or audio.size == 0:
        return audio.astype(np.float32)
    duration = audio.shape[0] / sr_in
    n_out = max(1, int(duration * sr_out))
    x_old = np.linspace(0.0, duration, num=audio.shape[0], endpoint=False)
    x_new = np.linspace(0.0, duration, num=n_out, endpoint=False)
    return np.interp(x_new, x_old, audio).astype(np.float32)


def transcribe(
    pcm: np.ndarray, sample_rate: int, source_lang: str | None, vad_filter: bool = True
) -> List[dict]:
    """Transcribe one audio window. Returns [{startSec, endSec, text}] (chunk-relative).
    Pass vad_filter=False when the audio is already a VAD-segmented utterance."""
    audio = resample(pcm, sample_rate, WHISPER_SR)
    lang = None if not source_lang or source_lang.lower() == "auto" else source_lang.lower()
    model = _get_model()
    segments, _info = model.transcribe(
        audio,
        language=lang,
        beam_size=1,
        vad_filter=vad_filter,
        condition_on_previous_text=False,
    )
    out = []
    for s in segments:
        text = s.text.strip()
        if text:
            out.append({"startSec": float(s.start), "endSec": float(s.end), "text": text})
    return out
