"""Tiny JSON-based localization."""

from __future__ import annotations

import json
from pathlib import Path

from config import DEFAULT_LANGUAGE, LANGUAGES

LOCALES_DIR = Path(__file__).resolve().parent.parent / "locales"
_CACHE: dict[str, dict[str, str]] = {}

LANGUAGE_NAMES = {
    "ru": "русский",
    "en": "English",
    "uz": "oʻzbekcha",
    "es": "español",
    "de": "Deutsch",
    "fr": "français",
    "tr": "Türkçe",
    "ar": "العربية",
    "zh": "中文",
}


def _load(lang: str) -> dict[str, str]:
    if lang in _CACHE:
        return _CACHE[lang]
    path = LOCALES_DIR / f"{lang}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    _CACHE[lang] = data
    return data


def t(key: str, lang: str = DEFAULT_LANGUAGE, **kwargs) -> str:
    lang = lang if lang in LANGUAGES else DEFAULT_LANGUAGE
    value = _load(lang).get(key) or _load(DEFAULT_LANGUAGE).get(key) or key
    if kwargs:
        try:
            return value.format(**kwargs)
        except (KeyError, ValueError):
            return value
    return value


def language_name(code: str) -> str:
    return LANGUAGE_NAMES.get(code, LANGUAGE_NAMES[DEFAULT_LANGUAGE])
