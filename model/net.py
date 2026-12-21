"""HTTPS-запросы кассы (Telegram, GitHub) с надёжной проверкой сертификатов.

По умолчанию Python на Windows берёт корневые сертификаты только из хранилища Windows,
а оно на «свежем» ноутбуке бывает неполным (Windows догружает корни по мере надобности) —
тогда запрос падает с CERTIFICATE_VERIFY_FAILED. Поэтому доверяем и хранилищу Windows
(в нём же сертификат антивируса, если он проверяет HTTPS), и набору certifi — тому же,
что использует бот (aiogram).
"""
import logging
import ssl
import urllib.request
from functools import lru_cache

log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()  # хранилище Windows
    try:
        import certifi
        ctx.load_verify_locations(cafile=certifi.where())
    except Exception as ex:  # certifi нет — останется только хранилище Windows
        log.warning("Не удалось загрузить сертификаты certifi: %s", ex)
    return ctx


def urlopen(request, data=None, timeout=30):
    return urllib.request.urlopen(request, data=data, timeout=timeout, context=ssl_context())


def build_opener(*handlers):
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl_context()), *handlers)
