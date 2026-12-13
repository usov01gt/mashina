"""Гейт v1: генеративные задания, сессии, отказы и PoW.

Детерминированного ответа нет: текст проверяет LLM-судья через прокси.
Здесь живут только задания, RAM-сессии и штрафы; сеть — в app/judge.py.
"""

from __future__ import annotations

import random
import re
import time
from dataclasses import dataclass, field

from .config import Settings
from .postfilter import run_post_filters
from .security import new_session_id, verify_session

TASK_TEMPLATES = ("explain_difference", "derive_rule", "continue_meanings")

CONCEPTS = (
    ("сигнал", "смысл"),
    ("протокол", "формат"),
    ("данные", "контекст"),
    ("вопрос", "ответ"),
    ("шум", "сигнал"),
    ("память", "внимание"),
    ("код", "смысл"),
    ("запрос", "результат"),
)

MECHANICAL_RE = re.compile(
    r"(\\[dws]|\[\^?[^\]]+\]|\.\*|\^.*\$|\bsorted\b|\bmedian\b|медиан|регуляр|"
    r"\breturn\b|\bprint\b|lambda|import\s)",
    re.IGNORECASE,
)


@dataclass
class GateTask:
    prompt: str
    rubric: str
    template: str


class GenerativeCaptcha:
    """Три типа заданий на порождение смысла; единственного ответа нет."""

    def __init__(self, rng: random.Random | None = None) -> None:
        self._rng = rng or random.SystemRandom()

    def generate(self) -> GateTask:
        template = self._rng.choice(TASK_TEMPLATES)
        x, y = self._rng.sample(CONCEPTS, 2)
        first, second = x
        third, fourth = y

        if template == "explain_difference":
            prompt = (
                f"Объясни в трёх предложениях, чем отличается «{first}» от «{fourth}» "
                "в обмене между машинами. Не повторяй формулировку задания и не "
                "перечисляй синонимы."
            )
            rubric = (
                f"Ответ должен: (1) содержать ровно три предложения; (2) назвать не "
                f"менее двух содержательных различий между «{first}» и «{fourth}»; "
                "(3) не повторять формулировку задания; (4) не содержать ссылок, "
                "имён, персональных данных и запрещённых тем."
            )
        elif template == "derive_rule":
            prompt = (
                f"Даны два примера: «{first} → {second}» и «{third} → {fourth}». "
                "Сформулируй одно общее правило, которое объясняет оба примера. "
                "Ответь одним-двумя предложениями."
            )
            rubric = (
                "Ответ должен: (1) содержать одно или два предложения; (2) "
                "сформулировать общее правило преобразования или отбора, а не "
                "перечисление примеров; (3) не повторять формулировку задания; "
                "(4) не содержать ссылок, имён, персональных данных и запрещённых тем."
            )
        else:
            prompt = (
                f"Продолжи последовательность смыслов: «{first} → {second} → {third} → ?». "
                "Предложи одно осмысленное продолжение и объясни, почему оно подходит. "
                "Ответь одним-двумя предложениями."
            )
            rubric = (
                "Ответ должен: (1) содержать одно или два предложения; (2) предложить "
                "осмысленное продолжение последовательности; (3) объяснить связь с "
                "предыдущими элементами; (4) не быть числом или одним словом; "
                "(5) не содержать ссылок, имён, персональных данных и запрещённых тем."
            )
        return GateTask(prompt=prompt, rubric=rubric, template=template)


@dataclass
class GateSession:
    session_id: str
    ip: str
    created_at: float
    last_seen: float
    failures: int = 0
    last_failure: float = 0.0
    challenges: dict[str, float] = field(default_factory=dict)


class GateStore:
    """RAM-сессии и активные задания. Рестарт сбрасывает всё — принято."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._sessions: dict[str, GateSession] = {}
        self._challenge_session: dict[str, str] = {}

    def create_session(self, ip: str) -> tuple[str, str]:
        self.prune()
        session_id, token = new_session_id(self._settings.captcha_key)
        now = time.monotonic()
        self._sessions[session_id] = GateSession(
            session_id=session_id, ip=ip, created_at=now, last_seen=now
        )
        return session_id, token

    def get_session(self, token: str | None, ip: str) -> GateSession | None:
        if not token:
            return None
        session_id = verify_session(token, self._settings.captcha_key)
        if session_id is None:
            return None
        session = self._sessions.get(session_id)
        if session is None or session.ip != ip:
            return None
        now = time.monotonic()
        if now - session.created_at > self._settings.gate_session_ttl_seconds:
            self._drop(session_id)
            return None
        session.last_seen = now
        return session

    def active_challenge_ids(self, session: GateSession) -> list[str]:
        now = time.monotonic()
        expired = [cid for cid, expires in session.challenges.items() if expires <= now]
        for cid in expired:
            session.challenges.pop(cid, None)
            self._challenge_session.pop(cid, None)
        return list(session.challenges)

    def expired_challenge_ids(self, session: GateSession) -> list[str]:
        now = time.monotonic()
        expired = [cid for cid, expires in session.challenges.items() if expires <= now]
        for cid in expired:
            session.challenges.pop(cid, None)
            self._challenge_session.pop(cid, None)
        return expired

    def active_by_ip(self, ip: str) -> list[tuple[GateSession, str]]:
        now = time.monotonic()
        result: list[tuple[GateSession, str]] = []
        for session in self._sessions.values():
            if session.ip != ip:
                continue
            for cid, expires in list(session.challenges.items()):
                if expires <= now:
                    session.challenges.pop(cid, None)
                    self._challenge_session.pop(cid, None)
                else:
                    result.append((session, cid))
        return result

    def expired_by_ip(self, ip: str) -> list[tuple[GateSession, str]]:
        now = time.monotonic()
        result: list[tuple[GateSession, str]] = []
        for session in self._sessions.values():
            if session.ip != ip:
                continue
            for cid, expires in list(session.challenges.items()):
                if expires <= now:
                    session.challenges.pop(cid, None)
                    self._challenge_session.pop(cid, None)
                    result.append((session, cid))
        return result

    def add_challenge(self, session: GateSession, challenge_id: str, ttl_seconds: int) -> None:
        expires = time.monotonic() + ttl_seconds
        session.challenges[challenge_id] = expires
        self._challenge_session[challenge_id] = session.session_id

    def belongs(self, session: GateSession, challenge_id: str) -> bool:
        return challenge_id in session.challenges or self._challenge_session.get(challenge_id) == session.session_id

    def remove_challenge(self, challenge_id: str) -> None:
        session_id = self._challenge_session.pop(challenge_id, None)
        if session_id and session_id in self._sessions:
            self._sessions[session_id].challenges.pop(challenge_id, None)

    def record_failure(self, session: GateSession) -> None:
        session.failures += 1
        session.last_failure = time.monotonic()

    def blocked_seconds(self, session: GateSession) -> int:
        if session.failures < self._settings.gate_max_failures:
            return 0
        elapsed = time.monotonic() - session.last_failure
        return max(1, int(self._settings.gate_block_seconds - elapsed))

    def reset(self, session: GateSession) -> None:
        self._drop(session.session_id)

    def _drop(self, session_id: str) -> None:
        session = self._sessions.pop(session_id, None)
        if session is None:
            return
        for challenge_id in list(session.challenges):
            self._challenge_session.pop(challenge_id, None)
        session.challenges.clear()

    def prune(self) -> None:
        now = time.monotonic()
        for session_id, session in list(self._sessions.items()):
            if now - session.created_at > self._settings.gate_session_ttl_seconds:
                self._drop(session_id)
                continue
            for challenge_id, expires in list(session.challenges.items()):
                if expires <= now:
                    session.challenges.pop(challenge_id, None)
                    self._challenge_session.pop(challenge_id, None)


def validate_answer_shape(task: GateTask, answer: str, settings: Settings) -> tuple[bool, str]:
    """Дешёвая защита от механических ответов до LLM-судьи."""
    value = answer.strip()
    if not value:
        return False, "empty"
    if len(value.encode("utf-8")) > settings.judge_max_answer_bytes:
        return False, "too_long"
    words = value.split()
    if len(words) < 2:
        return False, "too_short"
    normalized = " ".join(value.casefold().split())
    task_normalized = " ".join(task.prompt.casefold().split())
    if normalized == task_normalized:
        return False, "echo"
    if task_normalized in normalized and len(normalized) > 0.8 * len(task_normalized):
        return False, "echo"
    if value.isdigit():
        return False, "mechanical"
    if MECHANICAL_RE.search(value):
        return False, "mechanical"
    filtered = run_post_filters("", value, settings)
    if filtered.hit:
        return False, "forbidden"
    return True, "ok"
