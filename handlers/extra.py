"""Extra tools: QR generator and link analyzer."""

from __future__ import annotations

import logging

from database import states
from handlers import common
from keyboards import main as kb
from services import files, net
from utils import navigation
from utils.i18n import t
from utils.validators import ValidationError, extract_url, validate_public_url

log = logging.getLogger("media-hub.extra")


async def make_qr(update, text: str, lang: str) -> None:
    message = update.effective_message
    uid = common.user_id(update)
    if not text.strip():
        await common.send_text(message, t("e_empty", lang), lang)
        return
    if len(text) > 1500:
        await common.send_text(message, t("e_bad_file", lang), lang)
        return
    outdir = files.temp_dir("mh-qr-")
    try:
        from qrcode import QRCode

        qr = QRCode(border=2, box_size=12)
        qr.add_data(text)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        out = outdir / "qr.png"
        img.save(out)
        await common.finish_file(
            message, out, "qr", lang, caption=t("r_qr", lang), kind="photo"
        )
        states.clear(uid)
    except Exception:  # noqa: BLE001
        log.exception("qr failed")
        await common.send_text(
            message, t("e_generic", lang), lang, navigation.error_nav(lang, "qr")
        )
    finally:
        files.cleanup(outdir)


async def analyze_link(update, text: str, lang: str) -> None:
    message = update.effective_message
    uid = common.user_id(update)
    url = extract_url(text) or text.strip()
    try:
        validate_public_url(url)
    except ValidationError as exc:
        await common.send_text(
            message, t("e_bad_url", lang, reason=str(exc)), lang, kb.cancel_menu(lang, "link")
        )
        return
    status = await message.reply_text(t("st_analyzing", lang))
    try:
        result = await common.run_blocking(net.analyze_link, url, timeout=60)
    except ValidationError as exc:
        await common.edit(status, t("e_bad_url", lang, reason=str(exc)), kb.back_menu(lang, "c:extra"))
        return
    except Exception:  # noqa: BLE001
        await common.edit(status, t("e_generic", lang), kb.back_menu(lang, "c:extra"))
        return

    status_code = result.get("status") or 0
    lines = [
        f"<b>{t('tool_link', lang)}</b>",
        "",
        f"{t('l_title', lang)}: {common.esc(result.get('title') or '—')}",
        f"HTTP: {status_code}",
        f"IP: {result.get('ip') or '—'}",
        f"{t('l_https', lang)}: {'✅' if result.get('https') else '❌'}",
        f"{t('l_server', lang)}: {common.esc(result.get('server') or '—')}",
    ]
    if result.get("tls"):
        lines.append(f"{t('l_cert', lang)}: {common.esc(result['tls'])}")
    if result.get("reasons"):
        lines.append("⚠️ " + ", ".join(common.esc(r) for r in result["reasons"]))
    if len(result.get("chain") or []) > 1:
        lines.append(f"{t('l_redirects', lang)}: {len(result['chain']) - 1}")
    safe = result.get("safe_browsing")
    if safe is None:
        lines.append(f"{t('l_reputation', lang)}: {t('link_na', lang)}")
    else:
        lines.append(f"{t('l_reputation', lang)}: {'✅' if safe else '⚠️'}")
    lines.append("")
    lines.append(common.esc(result.get("final") or url))

    await common.safe_delete(status)
    await common.finish_text(message, "\n".join(lines), "link", lang, input_text=url)
    states.clear(uid)
