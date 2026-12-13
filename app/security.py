"""Токены участия, подпись сессий гейта и PoW."""

from __future__ import annotations

import hashlib
import hmac
import secrets


def new_token() -> str:
    """32 случайных байта, URL-safe представление."""
    return secrets.token_urlsafe(32)


def token_hash(token: str, key: str) -> str:
    """В БД лежит только хэш; key — отдельный pepper токенов."""
    return hashlib.sha256((key + token).encode("utf-8")).hexdigest()


def token_prefix(token: str) -> str:
    """Не хранить в БД первые символы живого секрета (L-1)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:8]


def mac(key: str, value: str) -> str:
    """HMAC-SHA256 для сессий/заданий гейта (key separation от токенов)."""
    return hmac.new(key.encode("utf-8"), value.encode("utf-8"), hashlib.sha256).hexdigest()


def new_session_id(captcha_key: str) -> tuple[str, str]:
    """Возвращает (session_id, подписанный токен для клиента)."""
    session_id = secrets.token_hex(16)
    signature = mac(captcha_key, "session:" + session_id)[:32]
    return session_id, f"{session_id}.{signature}"


def verify_session(token: str, captcha_key: str) -> str | None:
    if not token or "." not in token:
        return None
    session_id, signature = token.rsplit(".", 1)
    expected = mac(captcha_key, "session:" + session_id)[:32]
    if not hmac.compare_digest(signature, expected):
        return None
    return session_id


def task_mac(task: str, rubric: str, captcha_key: str) -> str:
    """MAC задания: целостность рубрики/текста, не хэш ответа."""
    return mac(captcha_key, "task:" + task + "\n" + rubric)


def pow_valid(seed: str, nonce: str, bits: int) -> bool:
    """PoW: у sha256(seed || nonce) не меньше `bits` ведущих нулевых бит.

    Спека §9 записывает это как `sha256(...) < 2^bits`, что для 256-битного хэша
    даёт вероятность 2^(bits-256) и нереализуемо при bits=20. Используем
    стандартное прочтение: hash < 2^(256-bits). См. docs/DECISIONS.md.
    """
    try:
        nonce_int = int(str(nonce), 0) if str(nonce).lower().startswith("0x") else int(str(nonce))
    except (TypeError, ValueError):
        return False
    if nonce_int < 0:
        return False
    bits = max(0, min(bits, 256))
    digest = hashlib.sha256(f"{seed}{nonce_int}".encode("utf-8")).digest()
    value = int.from_bytes(digest, "big")
    return value < (1 << (256 - bits))
