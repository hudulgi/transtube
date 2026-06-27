"""Incremental speaker tracking via sherpa-onnx speaker embeddings (onnx, no torch).

Instead of slow whole-audio offline diarization (which would block the look-ahead start
on long videos), we embed each utterance as it's transcribed and compare it to running
speaker centroids — cheap (~tens of ms/utterance) and streaming-friendly. Used only to
detect speaker CHANGES so different speakers aren't merged into one translation batch.

Set DIARIZE=0 to disable. First use downloads a ~40MB embedding model (cached).
"""

from __future__ import annotations

import os
import shutil
import ssl
import urllib.request

import numpy as np

SR = 16000
MODELS_DIR = os.path.join(os.path.dirname(__file__), "models")
_EMB_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/"
            "speaker-recongition-models/nemo_en_titanet_small.onnx")  # note: upstream tag typo
_EMB_PATH = os.path.join(MODELS_DIR, "nemo_en_titanet_small.onnx")
_MIN_EMB_SEC = 1.0  # embeddings from shorter audio are unreliable -> inherit last speaker


def enabled() -> bool:
    return os.getenv("DIARIZE", "1") == "1"


def _ssl_ctx():
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _ensure_model():
    if os.path.exists(_EMB_PATH):
        return
    os.makedirs(MODELS_DIR, exist_ok=True)
    print(f"[diarize] downloading {os.path.basename(_EMB_PATH)} (one-time, ~40MB) ...", flush=True)
    tmp = _EMB_PATH + ".tmp"
    req = urllib.request.Request(_EMB_URL, headers={"User-Agent": "transtube"})
    with urllib.request.urlopen(req, context=_ssl_ctx()) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f)
    os.replace(tmp, _EMB_PATH)


class SpeakerTracker:
    """Assigns a speaker id to each utterance incrementally (online clustering)."""

    def __init__(self):
        self.ok = enabled()
        self.extractor = None
        self.centroids = []  # normalized mean embeddings
        self.counts = []
        self.last = 0
        # similarity to count as the SAME speaker. Higher -> splits more (more speakers).
        self.threshold = float(os.getenv("DIARIZE_SIM_THRESHOLD", "0.45"))

    def _ensure(self):
        if self.extractor is None:
            import sherpa_onnx

            _ensure_model()
            self.extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
                sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=_EMB_PATH)
            )

    def speaker_of(self, audio16k: np.ndarray) -> int:
        if not self.ok:
            return 0
        if audio16k.shape[0] < int(_MIN_EMB_SEC * SR):
            return self.last  # too short to embed reliably
        try:
            self._ensure()
            stream = self.extractor.create_stream()
            stream.accept_waveform(SR, audio16k)
            stream.input_finished()
            emb = np.asarray(self.extractor.compute(stream), dtype=np.float32)
            emb /= (np.linalg.norm(emb) or 1.0)

            if not self.centroids:
                self.centroids.append(emb)
                self.counts.append(1)
                self.last = 0
                return 0
            sims = [float(np.dot(emb, c)) for c in self.centroids]
            i = int(np.argmax(sims))
            if sims[i] >= self.threshold:
                c = self.centroids[i] * self.counts[i] + emb
                self.counts[i] += 1
                self.centroids[i] = c / (np.linalg.norm(c) or 1.0)
                self.last = i
            else:
                self.centroids.append(emb)
                self.counts.append(1)
                self.last = len(self.centroids) - 1
            return self.last
        except Exception as e:
            self.ok = False
            print(f"[diarize] disabled (embedding failed): {e}", flush=True)
            return 0
