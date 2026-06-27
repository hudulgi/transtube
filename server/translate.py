"""DeepL text translation wrapper.

Falls back to a fake echo translator when no DEEPL_API_KEY is configured, so the
captions pipeline can be exercised end-to-end without a key during development.
"""

from __future__ import annotations

import os
from typing import List

_BATCH = 50  # DeepL allows up to 50 texts per request

# DeepL next-gen LLM model for higher-quality translation. Set DEEPL_MODEL="" to
# use the classic model. Falls back automatically if unsupported for the pair/plan.
_MODEL_TYPE = os.getenv("DEEPL_MODEL", "quality_optimized")
_DEEPL_FORMALITY = os.getenv("DEEPL_FORMALITY")  # e.g. "more" / "less" / "prefer_more"
_model_ok = True  # disabled after the first model_type rejection to avoid double cost


def _translator_name() -> str:
    return os.getenv("TRANSLATOR", "deepl").lower()


def _fake_enabled() -> bool:
    if os.getenv("TRANSTUBE_FAKE_TRANSLATE") == "1":
        return True
    t = _translator_name()
    if t == "claude":
        return not os.getenv("ANTHROPIC_API_KEY")
    if t == "gemini":
        return not (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
    return not os.getenv("DEEPL_API_KEY")


_translator = None


def _get_translator():
    global _translator
    if _translator is None:
        import deepl  # imported lazily so fake mode needs no dependency at runtime

        _translator = deepl.Translator(os.environ["DEEPL_API_KEY"])
    return _translator


def _src_for_deepl(source_lang: str | None) -> str | None:
    if not source_lang or source_lang.lower() == "auto":
        return None
    return source_lang.upper()


def translate_batch(
    texts: List[str],
    target_lang: str,
    source_lang: str | None = None,
    context: str | None = None,
) -> List[str]:
    """Translate a list of strings, preserving order. `context` is untranslated
    surrounding text that helps DeepL disambiguate. Empty inputs pass through."""
    global _model_ok
    if not texts:
        return []

    if _fake_enabled():
        return [f"[{target_lang}] {t}" for t in texts]

    t = _translator_name()
    if t == "claude":
        from translate_claude import translate_batch as claude_translate

        return claude_translate(texts, target_lang, source_lang, context)
    if t == "gemini":
        from translate_gemini import translate_batch as gemini_translate

        return gemini_translate(texts, target_lang, source_lang, context)

    translator = _get_translator()
    src = _src_for_deepl(source_lang)
    base_kwargs = {"target_lang": target_lang, "source_lang": src}
    if context:
        base_kwargs["context"] = context
    if _DEEPL_FORMALITY:
        base_kwargs["formality"] = _DEEPL_FORMALITY

    out: List[str] = []
    for i in range(0, len(texts), _BATCH):
        chunk = texts[i : i + _BATCH]
        results = None
        if _model_ok and _MODEL_TYPE:
            try:
                results = translator.translate_text(chunk, model_type=_MODEL_TYPE, **base_kwargs)
            except Exception as e:
                print(f"[translate] model_type={_MODEL_TYPE} unavailable, using classic: {e}", flush=True)
                _model_ok = False  # stop retrying to avoid paying twice each call
        if results is None:
            results = translator.translate_text(chunk, **base_kwargs)
        # translate_text returns a list when given a list.
        out.extend(r.text for r in results)
    return out
