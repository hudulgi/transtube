"""Gemini translation backend (alternative to DeepL / Claude).

Same interface as translate.translate_batch, selected via TRANSLATOR=gemini. Like the
Claude backend, a system instruction pins one consistent register (e.g. Korean 존댓말),
fixing tone flip-flopping. JSON structured output guarantees 1:1 input↔output mapping.

Needs GEMINI_API_KEY (or GOOGLE_API_KEY). Model via GEMINI_MODEL (default 2.5-flash).
"""

from __future__ import annotations

import json
import os
import time
from typing import List

from pydantic import BaseModel

_BATCH = 40
_RETRIES = 4          # transient 429/500/503 are common on the free tier
_RETRY_CODES = {429, 500, 502, 503, 504}
_client = None

_LANG = {
    "KO": "Korean", "EN": "English", "EN-US": "English", "EN-GB": "English",
    "JA": "Japanese", "ZH": "Chinese", "ES": "Spanish", "FR": "French", "DE": "German",
}


class _Out(BaseModel):
    translations: List[str]


def _get_client():
    global _client
    if _client is None:
        from google import genai

        api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        _client = genai.Client(api_key=api_key)
    return _client


def _name(code: str | None) -> str:
    if not code or code.lower() == "auto":
        return "the source language (auto-detect)"
    return _LANG.get(code.upper(), code)


def _system_prompt(source_lang: str | None, target_lang: str) -> str:
    tone = os.getenv(
        "CLAUDE_TONE",  # shared tone override across LLM backends
        "Use one consistent register across every line and every batch. For Korean, "
        "use polite 존댓말 (-요/-습니다) consistently — never mix in 반말.",
    )
    return (
        f"You are a professional subtitle translator. Translate each input string from "
        f"{_name(source_lang)} into {_name(target_lang)}.\n"
        f"- {tone}\n"
        "- Translate naturally and concisely for on-screen subtitles; no notes or romanization.\n"
        "- Preserve any newline characters within an item exactly (they are line breaks).\n"
        "- Return exactly one translation per input item, in the same order."
    )


def _translate_chunk(client, model, system, items, context) -> List[str]:
    from google.genai import types

    user = json.dumps({"context": context or "", "items": items}, ensure_ascii=False)
    resp = client.models.generate_content(
        model=model,
        contents=user + '\n\nTranslate the strings in "items". "context" is preceding '
        "source text for continuity only — do not translate or output it.",
        config=types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_schema=_Out,
            temperature=0,
            thinking_config=types.ThinkingConfig(thinking_budget=0),  # off: cheaper/faster
        ),
    )
    parsed = resp.parsed
    out = parsed.translations if parsed else json.loads(resp.text)["translations"]
    if len(out) != len(items):
        out = (out + [""] * len(items))[: len(items)]
    return out


def _chunk_with_retry(client, model, system, items, context) -> List[str]:
    last = None
    for attempt in range(_RETRIES):
        try:
            return _translate_chunk(client, model, system, items, context)
        except Exception as e:  # transient overload / rate limit -> back off and retry
            last = e
            code = getattr(e, "code", None) or getattr(e, "status_code", None)
            if attempt < _RETRIES - 1 and (code in _RETRY_CODES or code is None):
                time.sleep(min(8, 1.5 ** attempt))
                continue
            break
    # Persistent failure (overload, bad model, etc.): degrade to source text so the
    # subtitle pipeline keeps running instead of crashing the connection.
    print(f"[gemini] translate failed, showing source text: {last}", flush=True)
    return list(items)


def translate_batch(
    texts: List[str],
    target_lang: str,
    source_lang: str | None = None,
    context: str | None = None,
) -> List[str]:
    if not texts:
        return []
    client = _get_client()
    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    system = _system_prompt(source_lang, target_lang)
    out: List[str] = []
    for i in range(0, len(texts), _BATCH):
        out.extend(_chunk_with_retry(client, model, system, list(texts[i : i + _BATCH]), context))
    return out
