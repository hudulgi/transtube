"""Fetch YouTube caption tracks (with timestamps) via youtube-transcript-api.

Supports both the 1.x instance API and the 0.6.x classmethod API so it works
across library versions. Returns segments shaped as {startMs, endMs, text} with
the still-untranslated original text.
"""

from __future__ import annotations

from typing import List, Optional, Tuple


class NoCaptionsError(Exception):
    """Raised when the video has no usable caption track."""


def _normalize(fetched) -> List[dict]:
    out = []
    for s in fetched:
        if isinstance(s, dict):
            text, start, dur = s.get("text", ""), s.get("start", 0.0), s.get("duration", 0.0)
        else:  # 1.x FetchedTranscriptSnippet objects
            text, start, dur = getattr(s, "text", ""), getattr(s, "start", 0.0), getattr(s, "duration", 0.0)
        out.append({"text": text, "start": float(start), "duration": float(dur)})
    return out


def _choose(transcript_list, langs: Optional[List[str]]):
    if langs:
        for finder in ("find_manually_created_transcript", "find_transcript"):
            try:
                return getattr(transcript_list, finder)(langs)
            except Exception:
                continue
    manual, generated = [], []
    for t in transcript_list:
        (generated if getattr(t, "is_generated", False) else manual).append(t)
    pool = manual or generated
    if not pool:
        raise NoCaptionsError("no caption tracks")
    return pool[0]


def _list_transcripts(video_id: str):
    from youtube_transcript_api import YouTubeTranscriptApi

    # 1.x instance API
    try:
        api = YouTubeTranscriptApi()
        if hasattr(api, "list"):
            return api.list(video_id)
    except Exception:
        pass
    # 0.6.x classmethod API
    return YouTubeTranscriptApi.list_transcripts(video_id)


def fetch_captions(video_id: str, source_lang: Optional[str]) -> Tuple[List[dict], str]:
    """Return (segments, detected_language_code). Raises NoCaptionsError if none."""
    langs = None if not source_lang or source_lang.lower() == "auto" else [source_lang.lower()]
    try:
        transcript_list = _list_transcripts(video_id)
        transcript = _choose(transcript_list, langs)
        fetched = transcript.fetch()
        lang_code = getattr(transcript, "language_code", source_lang or "auto")
    except NoCaptionsError:
        raise
    except Exception as e:  # TranscriptsDisabled, NoTranscriptFound, network, etc.
        raise NoCaptionsError(str(e)) from e

    segments = []
    for s in _normalize(fetched):
        text = " ".join(s["text"].split())
        if not text:
            continue
        start_ms = int(s["start"] * 1000)
        end_ms = int((s["start"] + s["duration"]) * 1000)
        segments.append({"startMs": start_ms, "endMs": end_ms, "text": text})
    if not segments:
        raise NoCaptionsError("empty caption track")
    return segments, lang_code
