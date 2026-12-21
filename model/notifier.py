"""Уведомления подписчикам в Telegram из кассы — в фоновом потоке, окно не подвисает.
Всё, что мешает отправке (нет токена, нет подписчиков, ошибка Telegram), пишется в logs/app.log."""
import json
import logging
import threading
import urllib.parse

import config
from model import net, services

log = logging.getLogger(__name__)
_warned_no_token = False


def database_label() -> str:
    """База без пароля — чтобы в логе было видно, к какой базе подключена касса."""
    try:
        from sqlalchemy.engine import make_url
        return make_url(config.DATABASE_URL).render_as_string(hide_password=True)
    except Exception:
        return "?"


LIMIT = 4000  # Telegram принимает до 4096 символов в сообщении


def split_text(text: str, limit: int = LIMIT) -> list:
    """Длинный текст — на несколько сообщений, по границам строк."""
    parts, chunk = [], ""
    for line in text.split(chr(10)):
        while len(line) > limit:  # очень длинная строка — режем как есть
            if chunk:
                parts.append(chunk)
                chunk = ""
            parts.append(line[:limit])
            line = line[limit:]
        candidate = f"{chunk}{chr(10)}{line}" if chunk else line
        if len(candidate) > limit:
            parts.append(chunk)
            chunk = line
        else:
            chunk = candidate
    if chunk:
        parts.append(chunk)
    return parts or [""]


def _send(*texts: str) -> None:
    try:
        chat_ids = services.subscriber_chat_ids()
    except Exception:
        log.exception("Не удалось получить подписчиков")
        return
    if not chat_ids:
        log.warning("Telegram: нет подписчиков в базе %s — уведомление никому не отправлено. "
                    "Подписаться: кнопка «🔔 Хабарламалар» в боте (бот должен работать с этой же базой).",
                    database_label())
        return
    url = f"https://api.telegram.org/bot{config.BOT_TOKEN}/sendMessage"
    messages = [part for text in texts for part in split_text(text) if part.strip()]
    sent = 0
    for chat_id in chat_ids:
        ok = True
        for message in messages:
            data = urllib.parse.urlencode({"chat_id": chat_id, "text": message}).encode()
            try:
                with net.urlopen(url, data=data, timeout=10) as resp:
                    json.load(resp)
            except Exception as ex:
                ok = False
                log.warning("Telegram: не отправлено в %s: %s", chat_id, ex)
                break
        sent += ok
    log.info("Telegram: уведомление (%s сообщ.) отправлено %s из %s подписчикам",
             len(messages), sent, len(chat_ids))


def notify(*texts: str):
    """Отправить сообщения всем подписчикам (по порядку, длинные делятся на части).
    Возвращает поток (можно дождаться через join)."""
    global _warned_no_token
    if not config.BOT_TOKEN:
        if not _warned_no_token:
            _warned_no_token = True
            log.warning("Telegram: BOT_TOKEN не задан в %s — уведомления не отправляются",
                        config.APP_DIR / ".env")
        return None
    thread = threading.Thread(target=_send, args=texts, daemon=True)
    thread.start()
    return thread
