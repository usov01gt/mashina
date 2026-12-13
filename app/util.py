"""Мелкие утилиты: ULID, время, нормализация текста, экранирование."""

from __future__ import annotations

import base64
import hashlib
import html
import secrets
import string
import unicodedata
from datetime import datetime, timezone

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def ulid() -> str:
    """ULID: 48 бит времени + 80 бит случайности, Crockford base32."""
    millis = int(datetime.now(timezone.utc).timestamp() * 1000)
    time_part = "".join(_CROCKFORD[(millis >> shift) & 31] for shift in range(45, -1, -5))
    random_part = "".join(secrets.choice(_CROCKFORD) for _ in range(16))
    return time_part + random_part


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def normalize_answer(value: str) -> str:
    """Нормализация ответа §9: lowercase, trim, схлопывание пробелов.

    Пробелы удаляются полностью, чтобы «4, 9» и «4,9» были одним ответом.
    """
    text = unicodedata.normalize("NFKC", value or "").casefold().strip()
    return "".join(text.split())


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def b64url_encode(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def b64url_decode(value: str) -> str:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding).decode("utf-8")


def escape(value: str) -> str:
    return html.escape(value, quote=True)


def count_links(text: str) -> int:
    import re

    return len(re.findall(r"https?://[^\s<>\"']+", text))


def clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def safe_lang(value: str | None) -> str:
    import re

    if not value:
        return "ru"
    if re.fullmatch(r"[a-z]{2}(-[A-Z]{2})?", value):
        return value
    return "ru"
