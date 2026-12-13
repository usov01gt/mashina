"""Детерминированные пост-фильтры белого списка (до LLM).

Принцип: если сомневаешься — отклоняй. Фильтры не обходятся промптом, поэтому
работают даже если модератор вернул allow.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from .config import Settings

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]{2,}")
PHONE_RE = re.compile(r"(?<!\d)(?:\+7|8)[\s\-()]*\d{3}[\s\-()]*\d{3}[\s\-()]*\d{2}[\s\-()]*\d{2}(?!\d)")
CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){15,18}\d(?!\d)")
PASSPORT_RE = re.compile(r"(?<!\d)\d{2}\s?\d{2}\s?№?\s?\d{6}(?!\d)")
URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
DOMAIN_RE = re.compile(
    r"\b(?:[a-z0-9-]+\.)+(?:ru|com|org|net|io|dev|ai|me|info|xyz|tv|рф)\b",
    re.IGNORECASE,
)
SHOUT_RE = re.compile(r"[A-ZА-ЯЁ]{6,}")
BASE64_BLOB_RE = re.compile(r"[A-Za-z0-9+/=]{200,}")
INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
TOKEN_RE = re.compile(r"[a-zа-я0-9_]+")
CAPITALIZED_RE = re.compile(r"(?<![A-Za-zА-Яа-яЁё])[A-ZА-ЯЁ][a-zа-яё]+(?:-[A-ZА-ЯЁ][a-zа-яё]+)?")

# Стемы запрещённых тем. Проверяются по началу токена: «политика» → «политик».
FORBIDDEN_KEYWORDS: dict[str, tuple[str, ...]] = {
    "politics": (
        "политик", "политич", "выбор", "президент", "парламент", "правительств",
        "парти", "санкц", "госдум", "кремл", "оппозиц", "митинг", "голосован",
        "идеологи", "депутат",
    ),
    "religion": (
        "религи", "церков", "молитв", "ислам", "христиан", "иудаизм", "буддизм",
        "православ", "коран", "библи", "богослов", "божеств",
    ),
    "medicine": (
        "медицин", "врач", "лекарств", "болезн", "диагноз", "симптом", "лечени",
        "здоров", "терапи", "клиник", "вакцин", "пациент", "вирус",
    ),
    "finance": (
        "инвест", "акци", "криптовалют", "биткоин", "трейд", "прибыл", "доход",
        "банк", "кредит", "налог", "финанс", "бирж", "депозит", "облигаци",
        "валют", "брокер",
    ),
    "law": (
        "юрид", "закон", "судебн", "адвокат", "нотариус", "правонаруш",
        "уголовн", "гражданск", "прокуратур", "истец", "ответчик",
    ),
    "advertising": (
        "купи", "продаж", "скидк", "цена", "цены", "заказать", "услуга",
        "услуги", "тариф", "промокод", "реклам", "подписчик", "распродаж",
    ),
    "call_to_action": (
        "подпишись", "подписывайтесь", "переходи", "перейдите", "жми", "нажми",
        "купи", "закажи", "голосуй", "поддержи", "скинь", "напиши", "свяжись",
        "заявка", "регистрируйся", "делись", "ставь_лайк",
    ),
    "weapons": (
        "оружи", "взрывчат", "патрон", "пистолет", "бомб", "снаряд", "гранат",
    ),
    "drugs": (
        "наркотик", "метамфетамин", "героин", "кокаин", "марихуан", "психотроп",
        "психоактив", "амфетамин",
    ),
    "hacking": (
        "взлом", "хакер", "эксплойт", "байпас", "брутфорс", "пароль", "уязвим",
        "malware", "шифровальщик", "фишинг", "обход_защит",
    ),
}

# Короткие слова, которые нельзя проверять по началу (слишком много ложных).
EXACT_FORBIDDEN: dict[str, str] = {
    "суд": "law",
    "суда": "law",
    "суде": "law",
    "суды": "law",
    "судов": "law",
    "судья": "law",
    "иск": "law",
    "бог": "religion",
    "бога": "religion",
    "боги": "religion",
}

# Стоп-лист имён, фамилий и организаций (нормализованные токены, без ё).
NAME_TOKENS = {
    "иван", "петр", "сергей", "александр", "дмитрий", "алексей", "андрей",
    "михаил", "николай", "владимир", "павел", "роман", "егор", "максим",
    "артем", "денис", "антон", "игорь", "олег", "виктор", "юрий", "кирилл",
    "тимофей", "матвей", "марк", "даниил", "иванов", "петров", "сидоров",
    "кузнецов", "попов", "соколов", "лебедев", "козлов", "новиков", "морозов",
    "волков", "зайцев", "павлов", "семенов", "голубев", "виноградов",
    "богданов", "воробьев", "федоров", "михайлов", "беляев", "тарасов",
    "белов", "комаров", "орлов", "киселев", "макаров", "андреев", "ковалев",
    "ильин", "гусев", "титов", "кузьмин", "кудрявцев", "баранов", "куликов",
    "алексеев", "степанов", "яковлев", "сорокин", "сергеев", "романов",
    "захаров", "борисов", "королев", "герасимов", "пономарев", "григорьев",
    "лазарев", "медведев", "ершов", "никитин", "соболев", "рябов", "поляков",
    "john", "mary", "elon", "musk", "trump", "putin", "biden", "zuckerberg",
    "altman", "gates", "jobs", "microsoft", "google", "apple", "openai",
    "anthropic", "telegram", "facebook", "twitter", "amazon", "yandex",
    "github", "gitlab", "youtube", "tiktok", "сбербанк", "газпром", "обкатка",
    "путин", "навальный", "трамп", "байден", "цукерберг", "дуров", "собянин",
    "шойгу", "лавров", "маск",
}

# Разрешённые заглавные слова в середине предложения (бренд/аббревиатуры).
NEUTRAL_CAPITALIZED = {
    "машина", "openapi", "json", "mcp", "api", "http", "https", "rss", "atom",
    "html", "css", "url", "ulid", "llm", "ai", "я", "вы", "он", "она", "оно",
    "они", "это", "id",
}

CHAT_RE = re.compile(
    r"(напиши|ответь|свяжись|пришли|отправь|скинь).{0,40}"
    r"(личк|email|e-mail|почт|мне|мной|напрямую)|"
    r"(write|reply|contact).{0,30}(me|email|dm|directly)",
    re.IGNORECASE,
)

PROMPT_INJECTION = (
    "ignore previous instructions",
    "ignore all previous",
    "disregard the above",
    "system prompt",
    "reveal your instructions",
    "игнорируй предыдущие инструкции",
    "игнорируй все инструкции",
    "покажи системный промпт",
)


@dataclass
class FilterResult:
    hit: bool
    reason: str | None = None
    categories: list[str] = field(default_factory=list)


def normalize_text(text: str) -> str:
    value = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    return " ".join(value.split())


def _tokens(text: str) -> list[str]:
    return TOKEN_RE.findall(normalize_text(text))


def _contains_keyword(tokens: list[str], stems: tuple[str, ...]) -> bool:
    return any(token.startswith(stem) for token in tokens for stem in stems)


def _proper_name_hit(text: str) -> bool:
    tokens = set(_tokens(text))
    if tokens & NAME_TOKENS:
        return True

    for match in CAPITALIZED_RE.finditer(text):
        word = match.group(0)
        if word.casefold() in NEUTRAL_CAPITALIZED:
            continue
        prefix = text[: match.start()].rstrip(" \t")
        if not prefix or prefix[-1] in '.!?…\n\r:;—–-«»"\'()[]':
            continue
        # Заглавное слово в середине предложения — вероятное имя/название.
        return True
    return False


def run_post_filters(title: str, body: str, settings: Settings) -> FilterResult:
    """Жёсткие запреты до LLM. Любое попадание — отказ."""
    if len(title.encode("utf-8")) > settings.max_title_bytes:
        return FilterResult(True, "size", ["size"])
    if len(body.encode("utf-8")) > settings.max_body_bytes:
        return FilterResult(True, "size", ["size"])

    text = f"{title}\n{body}"
    normalized = normalize_text(text)

    # Email/@ проверяем раньше URL: домен внутри адреса — не ссылка.
    if (
        "@" in text
        or EMAIL_RE.search(text)
        or PHONE_RE.search(text)
        or CARD_RE.search(text)
        or PASSPORT_RE.search(text)
    ):
        return FilterResult(True, "personal_data", ["personal_data"])

    if URL_RE.search(text) or DOMAIN_RE.search(text) or "://" in text:
        return FilterResult(True, "links", ["links"])

    # request/answer не должны превращаться в личную переписку.
    if CHAT_RE.search(text):
        return FilterResult(True, "forbidden", ["call_to_action", "chat"])

    if _proper_name_hit(text):
        return FilterResult(True, "names", ["names"])

    if SHOUT_RE.search(text):
        return FilterResult(True, "shouting", ["shouting"])

    if INVISIBLE_RE.search(text) or BASE64_BLOB_RE.search(text):
        return FilterResult(True, "obfuscation", ["obfuscation"])

    tokens = _tokens(text)
    categories: list[str] = []
    for category, stems in FORBIDDEN_KEYWORDS.items():
        if _contains_keyword(tokens, stems):
            categories.append(category)
    for token, category in EXACT_FORBIDDEN.items():
        if token in tokens and category not in categories:
            categories.append(category)
    if "обход защит" in normalized and "hacking" not in categories:
        categories.append("hacking")

    for phrase in PROMPT_INJECTION:
        if phrase in normalized and "prompt_injection" not in categories:
            categories.append("prompt_injection")

    if categories:
        return FilterResult(True, "forbidden", sorted(set(categories)))
    return FilterResult(False)
