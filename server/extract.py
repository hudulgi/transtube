"""Download a YouTube video's audio (yt-dlp) and decode it to 16 kHz mono PCM with
PyAV (bundled ffmpeg, no system ffmpeg needed). Used by the look-ahead path: the whole
audio is fetched and processed faster than real-time so subtitles are ready ahead of
the playhead and can be displayed in exact sync.

NOTE: downloading YouTube media violates YouTube's ToS and is fragile to their changes.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

import av
import numpy as np

SR = 16000


def _download_audio(video_id: str) -> tuple[str, str]:
    """Download bestaudio to a temp dir (no ffmpeg postprocessing). Returns (file, dir)."""
    d = tempfile.mkdtemp(prefix="transtube_")
    url = f"https://www.youtube.com/watch?v={video_id}"
    subprocess.run(
        [sys.executable, "-m", "yt_dlp", "-q", "--no-playlist",
         # Solve YouTube's JS 'n' challenge (needs deno + EJS solver script) so
         # formats aren't missing and downloads aren't throttled.
         "--remote-components", "ejs:github",
         "-f", "bestaudio/best", "-o", os.path.join(d, "a.%(ext)s"), url],
        check=True,
    )
    files = [os.path.join(d, f) for f in os.listdir(d)]
    if not files:
        shutil.rmtree(d, ignore_errors=True)
        raise RuntimeError("yt-dlp produced no audio file")
    return files[0], d


def extract_audio_16k(video_id: str) -> np.ndarray:
    """Return the full audio as mono float32 @ 16 kHz."""
    path, d = _download_audio(video_id)
    try:
        container = av.open(path)
        resampler = av.audio.resampler.AudioResampler(format="flt", layout="mono", rate=SR)
        chunks: list[np.ndarray] = []

        def take(frames):
            if frames is None:
                return
            if not isinstance(frames, list):
                frames = [frames]
            for f in frames:
                chunks.append(f.to_ndarray().reshape(-1))

        for frame in container.decode(audio=0):
            take(resampler.resample(frame))
        take(resampler.resample(None))  # flush
        container.close()
        return np.concatenate(chunks).astype(np.float32) if chunks else np.zeros(0, dtype=np.float32)
    finally:
        shutil.rmtree(d, ignore_errors=True)
