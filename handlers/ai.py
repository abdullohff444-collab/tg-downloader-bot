"""AI tools: assistant chat, translation, text summarization."""

from __future__ import annotations

import logging

from database import states
from handlers import common
from keyboards import main as kb
from services import ai, files, net, pdf
from utils.i18n import t
from utils.validators import ValidationError, extract_url

log = logging.getLogger("media-hub.ai")

FILE_LIKE = (".srt", ".txt", ".md")


def config_ai() -> int:
    import config

    return config.AI_TIMEOUT


async def assistant_message(update, text: str, lang: str) -> None:
    message = update.effective_message
    uid = common.user_id(update)
    state = states.get(uid)
    data = state.get("data") or {}
    history = list(data.get("history") or [])
    status = await message.reply_text(t("st_generating", lang))
    try:
        answer = await common.run_blocking(
            ai.chat, history, text, lang, timeout=config_ai()
        )
    except Exception as exc:  # noqa: BLE001 - friendly quota/network errors
        await common.edit(status, common.ai_error_text(exc, lang), kb.assistant_menu(lang))
        return
    history.append({"role": "user", "text": text[:1500]})
    history.append({"role": "model", "text": answer[:1500]})
    states.set(uid, "assistant", "chat", {"history": history[-12:]})
    await common.safe_delete(status)
    await common.finish_text(
        message, common.esc(answer), "assistant", lang, input_text=text[:300]
    )


async def choose_translate_lang(update, lang: str, target: str) -> None:
    query = update.callback_query
    uid = common.user_id(update)
    states.set(uid, "translate", "wait_text", {"target": target})
    await common.edit(
        query.message,
        t("p_translate_text", lang) + f"\n\n→ {t(f'lang_{target}', lang)}",
        kb.cancel_menu(lang, "translate"),
    )


def _is_srt(text: str) -> bool:
    return "-->" in text and len(text) > 20


async def translate_text(update, text: str, lang: str) -> None:
    message = update.effective_message
    uid = common.user_id(update)
    state = states.get(uid)
    target = (state.get("data") or {}).get("target") or "en"
    if not ai.available():
        await common.send_text(message, t("e_no_key", lang), lang, kb.back_menu(lang, "c:ai"))
        return
    status = await message.reply_text(t("st_generating", lang))
    try:
        if _is_srt(text):
            result = await common.run_blocking(
                ai.translate_srt, text, target, timeout=max(config_ai(), 180)
            )
            outdir = files.temp_dir("mh-srt-")
            out = outdir / "translated.srt"
            out.write_text(result, encoding="utf-8")
            await common.safe_delete(status)
            await common.finish_file(
                message, out, "translate", lang, caption=t("r_translate", lang), kind="document"
            )
            files.cleanup(outdir)
        else:
            result = await common.run_blocking(
                ai.translate_text, text, target, timeout=config_ai()
            )
            await common.safe_delete(status)
            await common.finish_text(
                message,
                f"{t('r_translate', lang)}\n\n{common.esc(result)}",
                "translate",
                lang,
                input_text=text[:300],
            )
    except Exception as exc:  # noqa: BLE001
        await common.edit(status, common.ai_error_text(exc, lang), kb.back_menu(lang, "c:ai"))
    finally:
        states.clear(uid)


async def translate_document(update, lang: str) -> None:
    message = update.effective_message
    document = getattr(message, "document", None)
    if document is None:
        return
    uid = common.user_id(update)
    state = states.get(uid)
    target = (state.get("data") or {}).get("target") or "en"
    outdir = files.temp_dir("mh-trans-")
    status = await message.reply_text(t("st_generating", lang))
    try:
        path = await files.download_media(document, outdir)
        text = await common.run_blocking(pdf.extract_document_text, path)
        if not text:
            await common.edit(status, t("e_no_text", lang), kb.back_menu(lang, "c:ai"))
            return
        result = await common.run_blocking(
            ai.translate_text, text, target, timeout=max(config_ai(), 180)
        )
        await common.safe_delete(status)
        await common.finish_text(
            message,
            f"{t('r_translate', lang)}\n\n{common.esc(result)}",
            "translate",
            lang,
            input_text=path.name,
        )
    except files.FileTooBig:
        await common.edit(status, t("e_too_big", lang), kb.back_menu(lang, "c:ai"))
    except Exception as exc:  # noqa: BLE001
        await common.edit(status, common.ai_error_text(exc, lang), kb.back_menu(lang, "c:ai"))
    finally:
        states.clear(uid)
        files.cleanup(outdir)


async def summarize_text(update, text: str, lang: str) -> None:
    message = update.effective_message
    if not ai.available():
        await common.send_text(message, t("e_no_key", lang), lang, kb.back_menu(lang, "c:ai"))
        return
    status = await message.reply_text(t("st_analyzing", lang))
    source = text
    try:
        url = extract_url(text)
        if url:
            await common.edit(status, t("st_processing", lang))
            title, article = await common.run_blocking(
                net.fetch_article_text, url, timeout=60
            )
            if len(article) < 200:
                await common.edit(status, t("e_no_text", lang), kb.back_menu(lang, "c:ai"))
                return
            source = f"{title}\n\n{article}"
        summary = await common.run_blocking(
            ai.summarize, source, lang, timeout=config_ai()
        )
        await common.safe_delete(status)
        await common.finish_text(
            message,
            f"{t('r_summarize', lang)}\n\n{common.esc(summary)}",
            "summarize",
            lang,
            input_text=text[:300],
        )
    except ValidationError:
        await common.edit(status, t("e_bad_url", lang, reason=""), kb.back_menu(lang, "c:ai"))
    except net.NetError:
        await common.edit(status, t("e_generic", lang), kb.back_menu(lang, "c:ai"))
    except Exception as exc:  # noqa: BLE001
        await common.edit(status, common.ai_error_text(exc, lang), kb.back_menu(lang, "c:ai"))
