"""Streaming utterance segmentation using the Silero VAD bundled in faster-whisper
(onnxruntime, no torch). Audio frames are pushed continuously; complete utterances
(speech bounded by silence) are returned with their absolute video start time, so
Whisper transcribes whole sentences instead of arbitrary fixed-length cuts.
"""

from __future__ import annotations

import os
from typing import List, Tuple

import numpy as np
from faster_whisper.vad import VadOptions, get_speech_timestamps

SR = 16000


def vad_options() -> VadOptions:
    """Silero VAD parameters, tunable via env. Lower VAD_THRESHOLD (e.g. 0.35) to catch
    quieter/under-music speech that's otherwise missed (at the cost of more false
    positives)."""
    return VadOptions(
        threshold=float(os.getenv("VAD_THRESHOLD", "0.5")),
        min_silence_duration_ms=int(os.getenv("VAD_MIN_SILENCE_MS", "400")),
        max_speech_duration_s=float(os.getenv("VAD_MAX_SPEECH_S", "15")),
        speech_pad_ms=int(os.getenv("VAD_SPEECH_PAD_MS", "120")),
        min_speech_duration_ms=int(os.getenv("VAD_MIN_SPEECH_MS", "0")),
    )


def segment_full(audio16k: np.ndarray) -> List[Tuple[float, np.ndarray]]:
    """Segment a whole audio array into utterances (videoStartSec, audio16k)."""
    ts = get_speech_timestamps(audio16k, vad_options(), sampling_rate=SR)
    return [(int(s["start"]) / SR, audio16k[int(s["start"]):int(s["end"])]) for s in ts]


class StreamSegmenter:
    def __init__(self):
        self.buf = np.zeros(0, dtype=np.float32)
        self.buf_t0 = 0.0          # video time (sec) of buf[0]
        self.expected_t = None     # predicted next frame time, for seek detection
        self.opts = vad_options()
        self.min_trailing = int(0.4 * SR)  # trailing silence needed to finalize a segment

    def push(self, audio16k: np.ndarray, frame_video_time: float) -> List[Tuple[float, np.ndarray]]:
        """Append a frame; return finalized utterances as (videoStartSec, audio16k)."""
        # Seek/discontinuity: if the frame time jumps, drop the buffer and re-anchor.
        if self.expected_t is not None and abs(frame_video_time - self.expected_t) > 0.5:
            self.buf = np.zeros(0, dtype=np.float32)
        if self.buf.size == 0:
            self.buf_t0 = frame_video_time
        self.buf = np.concatenate([self.buf, audio16k])
        self.expected_t = frame_video_time + len(audio16k) / SR

        out: List[Tuple[float, np.ndarray]] = []
        if self.buf.size < int(0.3 * SR):
            return out

        ts = get_speech_timestamps(self.buf, self.opts, sampling_rate=SR)
        if not ts:
            # All silence — keep only a short tail so memory stays bounded.
            if self.buf.size > 2 * SR:
                drop = self.buf.size - int(0.5 * SR)
                self.buf = self.buf[drop:]
                self.buf_t0 += drop / SR
            return out

        buf_len = self.buf.size
        last_end = 0
        for seg in ts:
            s, e = int(seg["start"]), int(seg["end"])
            if buf_len - e >= self.min_trailing:  # enough trailing silence -> finalized
                out.append((self.buf_t0 + s / SR, self.buf[s:e].copy()))
                last_end = e
            else:
                break  # this segment (and later ones) are still in progress
        if last_end > 0:
            self.buf = self.buf[last_end:]
            self.buf_t0 += last_end / SR
        return out
