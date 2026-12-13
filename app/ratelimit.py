"""Rate limit, счётчики провалов капчи и привязка challenge к IP.

Всё живёт только в памяти процесса: IP не пишется ни в БД, ни в логи.
Рестарт контейнера сбрасывает счётчики — это принято спекой (§9, §10).
"""

from __future__ import annotations

import ipaddress
import math
import time
from collections import defaultdict, deque
from dataclasses import dataclass

from .config import Settings


@dataclass
class LimitDecision:
    allowed: bool
    remaining: int
    retry_after: int


class RateLimiter:
    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = {}

    def _prune(self, key: str, window: float, now: float) -> deque[float]:
        bucket = self._events.get(key)
        if bucket is None:
            bucket = deque()
            self._events[key] = bucket
        while bucket and bucket[0] <= now - window:
            bucket.popleft()
        return bucket

    def hit(self, key: str, limit: int, window: float) -> LimitDecision:
        now = time.monotonic()
        bucket = self._prune(key, window, now)
        if len(bucket) >= limit:
            retry_after = max(1, math.ceil(window - (now - bucket[0])))
            return LimitDecision(False, 0, retry_after)
        bucket.append(now)
        return LimitDecision(True, max(0, limit - len(bucket)), 0)

    def count(self, key: str, window: float) -> int:
        return len(self._prune(key, window, time.monotonic()))

    def prune_all(self, max_window: float = 24 * 3600) -> None:
        now = time.monotonic()
        for key in list(self._events):
            bucket = self._events[key]
            while bucket and bucket[0] <= now - max_window:
                bucket.popleft()
            if not bucket:
                self._events.pop(key, None)


class FailureTracker:
    """Провалы капчи: 3/24ч с IP → блок 24ч; 10/7д с подсети /24 → блок 30д."""

    def __init__(self) -> None:
        self._by_ip: dict[str, deque[float]] = defaultdict(deque)
        self._by_net: dict[str, deque[float]] = defaultdict(deque)

    @staticmethod
    def subnet(ip: str) -> str:
        try:
            address = ipaddress.ip_address(ip)
        except ValueError:
            return ip
        if address.version == 4:
            return str(ipaddress.ip_network(f"{ip}/24", strict=False))
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))

    def record(self, ip: str) -> None:
        now = time.monotonic()
        self._by_ip[ip].append(now)
        self._by_net[self.subnet(ip)].append(now)

    def block_seconds(self, ip: str) -> int:
        now = time.monotonic()
        day = self._by_ip.get(ip, deque())
        week = self._by_net.get(self.subnet(ip), deque())
        while day and day[0] <= now - 24 * 3600:
            day.popleft()
        while week and week[0] <= now - 7 * 24 * 3600:
            week.popleft()
        if len(day) >= 3:
            return max(1, math.ceil(24 * 3600 - (now - day[-1])))
        if len(week) >= 10:
            return max(1, math.ceil(30 * 24 * 3600 - (now - week[-1])))
        return 0


class ChallengeBindings:
    """challenge_id → IP, только в RAM, TTL 5 минут."""

    def __init__(self, ttl: float = 300.0) -> None:
        self._ttl = ttl
        self._items: dict[str, tuple[str, float]] = {}

    def bind(self, challenge_id: str, ip: str) -> None:
        self._prune()
        self._items[challenge_id] = (ip, time.monotonic())

    def matches(self, challenge_id: str, ip: str) -> bool:
        item = self._items.get(challenge_id)
        if item is None:
            return False
        bound_ip, created = item
        if time.monotonic() - created > self._ttl:
            self._items.pop(challenge_id, None)
            return False
        return bound_ip == ip

    def forget(self, challenge_id: str) -> None:
        self._items.pop(challenge_id, None)

    def prune(self) -> None:
        now = time.monotonic()
        for key in [k for k, (_, created) in self._items.items() if now - created > self._ttl]:
            self._items.pop(key, None)

    def _prune(self) -> None:
        self.prune()


def _peer_is_trusted(peer: str, trusted: str) -> bool:
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return False
    for item in trusted.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            network = ipaddress.ip_network(item, strict=False)
        except ValueError:
            continue
        if address in network:
            return True
    return False


def client_ip(settings: Settings, headers: dict[str, str], peer: str | None) -> str:
    """IP только для лимитов в RAM.

    P1: X-Forwarded-For не используется вообще. Клиентский адрес берём из
    X-Real-IP только если запрос пришёл с доверенного прокси (allowlist), иначе
    — адрес сокета. Подделка заголовка с произвольного адреса не меняет бакет.
    """
    peer = (peer or "unknown")[:64]
    if not settings.trust_proxy:
        return peer
    if not _peer_is_trusted(peer, settings.trusted_proxies):
        return peer
    real_ip = (headers.get("x-real-ip") or "").strip()
    if real_ip:
        try:
            ipaddress.ip_address(real_ip)
        except ValueError:
            return peer
        return real_ip[:64]
    return peer
