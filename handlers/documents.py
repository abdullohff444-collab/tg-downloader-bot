"""Documents: PDF merge/split/compress, ZIP archive, document summarization."""

from __future__ import annotations

import logging
from pathlib import Path

from database import states
from handlers import common
from keyboards import main as kb
from services import ai, files, pdf
from utils.i18n import t

log = logging.getLogger("media-hub.documents")


async def _collect_document(message, outdir: Path) -> Path:
    document = getattr(message, "document", None)
    if document is None:
        raise files.NoFile("no document")
    name = document.file_name or "file.bin"
    return await files.download_media(document, outdir, name)


async def add_to_collection(update, tool: str, lang: str) -> None:
    message = update.effective_message
    uid = common.user_id(update)
    state = states.get(uid)
    data = state.get("data") or {}
    paths = list(data.get("paths") or [])
    outdir = Path(data.get("dir")) if data.get("dir") else files.temp_dir("mh-docs-")
    document = getattr(message, "document", None)
    if document is None:
        return
    if tool == "pdf_merge" and not (document.mime_type or "").endswith("pdf"):
        await common.send_text(message, t("e_bad_file", lang), lang)
        return
    if len(paths) >= 10:
        await common.send_text(message, t("e_bad_file", lang), lang)
        return
    try:
        path = await _collect_document(message, outdir)
    except files.FileTooBig:
        await common.send_text(message, t("e_too_big", lang), lang)
        return
    except files.NoFile:
        await common.send_text(message, t("e_bad_file", lang), lang)
        return
    paths.append(str(path))
    states.set(uid, tool, "collect", {"paths": paths, "dir": str(outdir)})
    await common.send_text(
        message,
        t("st_collecting", lang) + f" ({len(paths)})",
        lang,
        kb.done_menu(lang, "docs:done", "docs:clear", tool),
    )


async def docs_done(update, lang: str) -> None:
    query = update.callback_query
    uid = common.user_id(update)
    state = states.get(uid)
    tool = state.get("tool")
    data = state.get("data") or {}
    paths = [Path(p) for p in data.get("paths") or [] if Path(p).is_file()]
    outdir = Path(data.get("dir")) if data.get("dir") else None
    if not paths:
        await query.answer(t("e_empty", lang), show_alert=True)
        return

    if tool == "pdf_merge":
        if len(paths) < 2:
            await query.answer(t("e_empty", lang), show_alert=True)
            return
        out = (outdir or paths[0].parent) / "merged.pdf"
        try:
            await common.run_blocking(pdf.merge, paths, out)
        except pdf.PdfError:
            await common.edit(query.message, t("e_pdf", lang), kb.back_menu(lang, "c:docs"))
            states.clear(uid)
            files.cleanup(outdir)
            return
        caption = t("done", lang)
        await common.safe_delete(query.message)
        await common.finish_file(
            query.message, out, "pdf_merge", lang, caption=caption, kind="document"
        )
    elif tool == "zip":
        total = sum(p.stat().st_size for p in paths)
        if total > 40 * 1024 * 1024:
            await query.answer(t("e_too_big", lang), show_alert=True)
            return
        out = (outdir or paths[0].parent) / "archive.zip"
        try:
            await common.run_blocking(files.make_zip, paths, out)
        except Exception:  # noqa: BLE001
            await common.edit(query.message, t("e_zip", lang), kb.back_menu(lang, "c:docs"))
            states.clear(uid)
            files.cleanup(outdir)
            return
        await common.safe_delete(query.message)
        await common.finish_file(
            query.message, out, "zip", lang, caption=t("done", lang), kind="document"
        )
    else:
        await query.answer(t("e_no_state", lang), show_alert=True)
        return

    states.clear(uid)
    files.cleanup(outdir)


async def docs_clear(update, lang: str) -> None:
    query = update.callback_query
    uid = common.user_id(update)
    state = states.get(uid)
    data = state.get("data") or {}
    tool = state.get("tool") or "zip"
    files.cleanup(Path(data["dir"]) if data.get("dir") else None)
    states.set(uid, tool, "collect", {"paths": [], "dir": str(files.temp_dir("mh-docs-"))})
    await common.edit(
        query.message,
        t("r_state_cleared", lang),
        kb.done_menu(lang, "docs:done", "docs:clear", tool),
    )


async def handle_pdf(update, tool: str, lang: str) -> None:
    message = update.effective_message
    uid = common.user_id(update)
    document = getattr(message, "document", None)
    if document is None:
        return
    outdir = files.temp_dir("mh-pdf-")
    try:
        path = await _collect_document(message, outdir)
    except files.FileTooBig:
        files.cleanup(outdir)
        await common.send_text(message, t("e_too_big", lang), lang)
        return
    except files.NoFile:
        files.cleanup(outdir)
        await common.send_text(message, t("e_bad_file", lang), lang)
        return

    if tool == "pdf_split":
        try:
            from pypdf import PdfReader

            pages = len(PdfReader(str(path)).pages)
        except Exception:  # noqa: BLE001
            files.cleanup(outdir)
            await common.send_text(message, t("e_pdf", lang), lang)
            return
        states.set(
            uid, "pdf_split", "pages", {"path": str(path), "dir": str(outdir), "pages": pages}
        )
        await common.send_text(
            message, t("p_pdf_split", lang), lang, kb.cancel_menu(lang, "pdf_split")
        )
        return

    if tool == "pdf_compress":
        status = await message.reply_text(t("st_processing", lang))
        out = outdir / "compressed.pdf"
        try:
            await common.run_blocking(pdf.compress, path, out)
        except pdf.PdfError:
            await common.edit(status, t("e_pdf", lang), kb.back_menu(lang, "c:docs"))
            files.cleanup(outdir)
            return
        await common.safe_delete(status)
        await common.finish_file(
            message, out, "pdf_compress", lang, caption=t("done", lang), kind="document"
        )
        states.clear(uid)
        files.cleanup(outdir)
        return


async def split_pages(update, text: str, lang: str) -> None:
    message = update.effective_message
    uid = common.user_id(update)
    state = states.get(uid)
    data = state.get("data") or {}
    path = Path(data.get("path") or "")
    outdir = Path(data.get("dir") or (path.parent if path.name else ""))
    if not path.is_file():
        states.clear(uid)
        await common.send_text(message, t("e_no_state", lang), lang, kb.main_menu(lang))
        return
    try:
        pages = pdf.parse_page_ranges(text, int(data.get("pages") or 0))
    except (ValueError, pdf.PdfError):
        await common.send_text(message, t("pdf_split_bad", lang), lang, kb.cancel_menu(lang, "pdf_split"))
        return
    try:
        outputs = await common.run_blocking(pdf.split, path, pages, outdir)
    except pdf.PdfError:
        await common.send_text(message, t("e_pdf", lang), lang, kb.back_menu(lang, "c:docs"))
        states.clear(uid)
        files.cleanup(outdir)
        return
    for out in outputs:
        await common.finish_file(
            message, out, "pdf_split", lang, caption=out.name, kind="document"
        )
    states.clear(uid)
    files.cleanup(outdir)


async def summarize_document(update, lang: str) -> None:
    message = update.effective_message
    outdir = files.temp_dir("mh-sum-")
    status = await message.reply_text(t("st_analyzing", lang))
    try:
        path = await _collect_document(message, outdir)
        text = await common.run_blocking(pdf.extract_document_text, path)
        if len(text) < 40:
            await common.edit(
                status, t("e_no_text", lang), kb.back_menu(lang, "c:ai")
            )
            return
        await common.edit(status, t("st_generating", lang))
        summary = await common.run_blocking(
            ai.summarize, text, lang, timeout=config_ai()
        )
        await common.safe_delete(status)
        await common.finish_text(
            message,
            f"{t('r_summarize', lang)}\n\n{common.esc(summary)}",
            "summarize",
            lang,
            input_text=path.name,
        )
    except files.FileTooBig:
        await common.edit(status, t("e_too_big", lang), kb.back_menu(lang, "c:ai"))
    except pdf.PdfError:
        await common.edit(status, t("e_pdf", lang), kb.back_menu(lang, "c:ai"))
    except Exception as exc:  # noqa: BLE001
        await common.edit(status, common.ai_error_text(exc, lang), kb.back_menu(lang, "c:ai"))
    finally:
        files.cleanup(outdir)


def config_ai() -> int:
    import config

    return config.AI_TIMEOUT
