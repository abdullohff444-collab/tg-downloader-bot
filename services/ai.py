"""Gemini free-tier client: text, vision and audio."""

from __future__ import annotations

import base64
import json
import re
from typing import Iterable

import httpx

import config
from utils.i18n import language_name

API_ROOT = "https://generativelanguage.googleapis.com/v1beta/models"


class AIError(RuntimeError):
    pass


class AINotConfigured(AIError):
    pass


class AIQuota(AIError):
    pass


class AITemporary(AIError):
    pass


def available() -> bool:
    return bool(config.GEMINI_API_KEY)


def _url() -> str:
    return f"{API_ROOT}/{config.GEMINI_MODEL}:generateContent"


def _post(
    parts: list[dict],
    temperature: float = 0.3,
    max_tokens: int = 1500,
    force_thinking: bool = False,
) -> str:
    if not config.GEMINI_API_KEY:
        raise AINotConfigured("GEMINI_API_KEY is not set")
    generation_config: dict = {
        "temperature": temperature,
        "maxOutputTokens": max_tokens,
    }
    if not force_thinking:
        # Gemini 3 Flash spends output tokens on hidden "thoughts" by default;
        # for short Telegram answers that can produce an empty candidate.
        generation_config["thinkingConfig"] = {"thinkingBudget": 0}
    payload = {"contents": [{"parts": parts}], "generationConfig": generation_config}
    try:
        with httpx.Client(timeout=httpx.Timeout(config.AI_TIMEOUT, connect=15)) as client:
            response = client.post(
                _url(), params={"key": config.GEMINI_API_KEY}, json=payload
            )
    except httpx.HTTPError as exc:
        raise AITemporary("network error") from exc

    if response.status_code == 429:
        raise AIQuota("quota exceeded")
    if response.status_code in {401, 403}:
        raise AINotConfigured("invalid API key")
    if response.status_code >= 500:
        raise AITemporary(f"gemini {response.status_code}")
    if response.status_code != 200:
        text = response.text[:300]
        if "API key" in text or "api key" in text.lower():
            raise AINotConfigured("invalid API key")
        raise AIError(f"gemini {response.status_code}: {text}")

    data = response.json()
    feedback = (data.get("promptFeedback") or {}).get("blockReason")
    if feedback:
        raise AIError(f"blocked: {feedback}")
    try:
        parts_out = data["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError) as exc:
        if not force_thinking:
            # The model may have spent the whole budget on hidden thoughts.
            # Retry once with the default thinking behaviour.
            return _post(parts, temperature, max_tokens, force_thinking=True)
        raise AIError("empty response") from exc
    return "".join(p.get("text", "") for p in parts_out).strip()


def _text_part(text: str) -> dict:
    return {"text": text}


def _inline_part(data: bytes, mime: str) -> dict:
    return {
        "inline_data": {
            "mime_type": mime,
            "data": base64.b64encode(data).decode("ascii"),
        }
    }


def _strip_code_fence(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def ask(prompt: str, lang: str = "ru", temperature: float = 0.4, max_tokens: int = 1500) -> str:
    prompt = f"{prompt}\n\nAnswer in {language_name(lang)}."
    return _post([_text_part(prompt)], temperature=temperature, max_tokens=max_tokens)


def vision(
    image: bytes,
    mime: str,
    prompt: str,
    lang: str = "ru",
    temperature: float = 0.2,
    max_tokens: int = 1500,
) -> str:
    prompt = f"{prompt}\n\nAnswer in {language_name(lang)}."
    return _post(
        [_text_part(prompt), _inline_part(image, mime)],
        temperature=temperature,
        max_tokens=max_tokens,
    )


def ocr(image: bytes, mime: str, lang: str = "ru") -> str:
    return vision(
        image,
        mime,
        "Extract all text from this image. Preserve line order and punctuation. "
        "If there is no text, say that there is no text.",
        lang=lang,
        temperature=0.0,
        max_tokens=2000,
    )


def describe_image(image: bytes, mime: str, lang: str = "ru") -> str:
    return vision(
        image,
        mime,
        "Describe this image: main objects, people, setting, any visible text, "
        "and the overall mood. Be concise but specific. Do not invent details.",
        lang=lang,
        temperature=0.3,
        max_tokens=1200,
    )


def transcribe_audio(audio: bytes, mime: str, lang: str = "ru") -> str:
    prompt = (
        "Transcribe the speech in this audio. Return only the plain text, "
        "without timestamps or comments. Keep the original language. "
        "If there is no speech, return the word EMPTY."
    )
    text = _post(
        [_text_part(prompt), _inline_part(audio, mime)],
        temperature=0.0,
        max_tokens=3000,
    )
    return "" if text.strip().upper() == "EMPTY" else text


def make_subtitles(audio: bytes, mime: str, lang: str = "ru") -> str:
    prompt = (
        "Transcribe the speech in this audio and return ONLY a valid SRT file. "
        "Use sequential indices, timestamps in HH:MM:SS,mmm --> HH:MM:SS,mmm, "
        "and short subtitle lines (max 42 characters per line). "
        "Timings may be approximate but must be ordered. "
        "Keep the original language. If there is no speech, return exactly EMPTY. "
        "Do not add explanations or markdown fences."
    )
    raw = _strip_code_fence(
        _post(
            [_text_part(prompt), _inline_part(audio, mime)],
            temperature=0.1,
            max_tokens=4000,
        )
    )
    if not raw or raw.strip().upper() == "EMPTY" or "-->" not in raw:
        return ""
    return raw + ("\n" if not raw.endswith("\n") else "")


def translate_text(text: str, target_lang: str) -> str:
    return ask(
        "Translate the following text into "
        f"{language_name(target_lang)}. Keep the meaning, tone and formatting. "
        "Return only the translation.\n\n" + text[:12000],
        lang=target_lang,
        temperature=0.2,
        max_tokens=3000,
    )


def _parse_srt_blocks(srt: str) -> list[dict]:
    blocks: list[dict] = []
    for raw in re.split(r"\r?\n\s*\r?\n", srt.strip()):
        lines = raw.splitlines()
        if len(lines) < 2:
            continue
        time_idx = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if time_idx is None:
            continue
        blocks.append(
            {
                "index": lines[0].strip(),
                "time": lines[time_idx].strip(),
                "text": "\n".join(lines[time_idx + 1 :]).strip(),
            }
        )
    return blocks


def translate_srt(srt: str, target_lang: str) -> str:
    blocks = _parse_srt_blocks(srt)
    if not blocks:
        raise AIError("invalid srt")
    texts = [b["text"] for b in blocks]
    translated: list[str] = []
    batch_size = 60
    for start in range(0, len(texts), batch_size):
        batch = texts[start : start + batch_size]
        prompt = (
            "Translate each string in this JSON array into "
            f"{language_name(target_lang)}. Keep the same order and length. "
            "Return ONLY a JSON array of strings, no explanations.\n"
            + json.dumps(batch, ensure_ascii=False)
        )
        raw = _strip_code_fence(
            _post([_text_part(prompt)], temperature=0.1, max_tokens=4000)
        )
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = []
        if not isinstance(parsed, list) or len(parsed) != len(batch):
            parsed = [translate_text(line, target_lang) for line in batch]
        translated.extend(str(x) for x in parsed)
    out: list[str] = []
    for i, block in enumerate(blocks, start=1):
        out.append(f"{i}\n{block['time']}\n{translated[i - 1]}\n")
    return "\n".join(out)


def summarize(text: str, lang: str = "ru") -> str:
    text = text[:15000]
    return ask(
        "Make a concise summary of the text below in 5–8 bullet points. "
        "Add one short sentence with the main conclusion. Do not invent facts.\n\n"
        + text,
        lang=lang,
        temperature=0.2,
        max_tokens=1200,
    )


def chat(history: Iterable[dict], message: str, lang: str = "ru") -> str:
    """history: [{'role': 'user'|'model', 'text': str}]"""
    transcript = []
    for item in history:
        role = "User" if item.get("role") == "user" else "Assistant"
        transcript.append(f"{role}: {item.get('text', '')[:1500]}")
    prompt = (
        "You are a helpful, concise assistant inside a Telegram bot. "
        "Answer in the user's language. If the question needs current facts you "
        "do not know, say so honestly.\n\nConversation:\n"
        + "\n".join(transcript[-8:])
        + f"\n\nUser: {message[:2000]}\nAssistant:"
    )
    return ask(prompt, lang=lang, temperature=0.5, max_tokens=1200)
