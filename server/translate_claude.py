"""Claude translation backend (alternative to DeepL).

Why: DeepL can't be told to keep a consistent register for Korean (no formality
support), so tone flip-flops across separate calls. An LLM can be instructed to hold
one register (e.g. 존댓말) and to use the previous lines as continuity context — which
fixes the tone-consistency problem at the source.

Same interface as translate.translate_batch so it's a drop-in backend, selected via
TRANSLATOR=claude. Needs ANTHROPIC_API_KEY. Model via CLAUDE_MODEL (default Haiku).
"""

from __future__ import annotations

import json
import os
import time
from typing import List

_BATCH = 40  # items per Claude request
_RETRIES = 4
_RETRY_CODES = {429, 500, 502, 503, 504, 529}  # 529 = Anthropic overloaded
_client = None

_LANG = {
    "KO": "Korean", "EN": "English", "EN-US": "English", "EN-GB": "English",
    "JA": "Japanese", "ZH": "Chinese", "ES": "Spanish", "FR": "French", "DE": "German",
}


def _get_client():
    global _client
    if _client is None:
        import anthropic

        _client = anthropic.Anthropic()  # ANTHROPIC_API_KEY from env
    return _client


def _name(code: str | None) -> str:
    if not code or code.lower() == "auto":
        return "the source language (auto-detect)"
    return _LANG.get(code.upper(), code)


def _system_prompt(source_lang: str | None, target_lang: str) -> str:
    tone = os.getenv(
        "CLAUDE_TONE",
        "Use one consistent register across every line and every batch. For Korean, "
        "use polite 존댓말 (-요/-습니다) consistently — never mix in 반말.",
    )
    return (
        f"You are a professional subtitle translator. Translate each input string from "
        f"{_name(source_lang)} into {_name(target_lang)}.\n"
        f"- {tone}\n"
        "- Translate naturally and concisely for on-screen subtitles; do not add notes, "
        "romanization, or explanations.\n"
        "- Preserve any newline characters within an item exactly (they are line breaks).\n"
        "- Return exactly one translation per input item, in the same order."
    )


_SCHEMA = {
    "type": "object",
    "properties": {"translations": {"type": "array", "items": {"type": "string"}}},
    "required": ["translations"],
    "additionalProperties": False,
}


def _translate_chunk(client, model, system, items, context) -> List[str]:
    user = json.dumps({"context": context or "", "items": items}, ensure_ascii=False)
    resp = client.messages.create(
        model=model,
        max_tokens=8000,
        system=system,
        output_config={"format": {"type": "json_schema", "schema": _SCHEMA}},
        messages=[{
            "role": "user",
            "content": user + "\n\nTranslate the strings in \"items\". \"context\" is the "
            "preceding source text for continuity only — do not translate or output it.",
        }],
    )
    text = next((b.text for b in resp.content if b.type == "text"), "")
    out = json.loads(text)["translations"]
    if len(out) != len(items):  # guard against the model merging/splitting items
        out = (out + [""] * len(items))[: len(items)]
    return out


def _chunk_with_retry(client, model, system, items, context) -> List[str]:
    last = None
    for attempt in range(_RETRIES):
        try:
            return _translate_chunk(client, model, system, items, context)
        except Exception as e:  # overloaded / rate limited -> back off and retry
            last = e
            code = getattr(e, "status_code", None) or getattr(e, "code", None)
            if attempt < _RETRIES - 1 and (code in _RETRY_CODES or code is None):
                time.sleep(min(8, 1.5 ** attempt))
                continue
            break
    print(f"[claude] translate failed, showing source text: {last}", flush=True)
    return list(items)  # degrade to source text instead of crashing


def translate_batch(
    texts: List[str],
    target_lang: str,
    source_lang: str | None = None,
    context: str | None = None,
) -> List[str]:
    if not texts:
        return []
    client = _get_client()
    model = os.getenv("CLAUDE_MODEL", "claude-haiku-4-5")
    system = _system_prompt(source_lang, target_lang)
    out: List[str] = []
    for i in range(0, len(texts), _BATCH):
        out.extend(_chunk_with_retry(client, model, system, list(texts[i : i + _BATCH]), context))
    return out
