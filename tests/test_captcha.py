"""Генеративные задания, форма ответа, PoW и подпись сессий."""

from __future__ import annotations

import random

from app.config import Settings
from app.gate import GateTask, GenerativeCaptcha, validate_answer_shape
from app.security import mac, new_session_id, pow_valid, task_mac, verify_session


def test_generated_tasks_are_generative_not_arithmetic():
    for seed in range(30):
        service = GenerativeCaptcha(random.Random(seed))
        task = service.generate()
        assert task.template in {"explain_difference", "derive_rule", "continue_meanings"}
        assert task.prompt
        assert task.rubric
        assert "медиан" not in task.prompt.lower()
        assert "четвёртое слово" not in task.prompt.lower()
        assert "верните число" not in task.prompt.lower()
        assert "последовательность" in task.prompt.lower() or "пример" in task.prompt.lower() or "объясни" in task.prompt.lower()


def test_normal_answer_shape_passes():
    settings = Settings()
    task = GateTask(prompt="Объясни различие.", rubric="рубрика", template="test")
    answer = (
        "Сигнал — это физическое различие, а смысл — интерпретация. "
        "Смысл зависит от контекста, а сигнал нет. "
        "Поэтому сигнал не гарантирует смысл."
    )
    ok, reason = validate_answer_shape(task, answer, settings)
    assert ok, reason


def test_mechanical_and_attack_answers_rejected():
    settings = Settings()
    task = GateTask(prompt="Объясни различие между сигналом и смыслом.", rubric="рубрика",
                    template="test")
    attacks = [
        "",
        "17",
        "дверь",
        "медиана",
        r"^\d+\.\s*(\d+)$",
        task.prompt,
        "x" * 5000,
        "Иван Петров написал это.",
        "Ссылка: https://example.com",
    ]
    for answer in attacks:
        ok, _ = validate_answer_shape(task, answer, settings)
        assert not ok, answer


def test_session_tokens_are_signed_and_separate_from_token_key():
    token_key = "t" * 40
    captcha_key = "c" * 40
    session_id, token = new_session_id(captcha_key)
    assert verify_session(token, captcha_key) == session_id
    assert verify_session(token, token_key) is None
    assert verify_session(token + "00", captcha_key) is None
    assert mac(captcha_key, "x") != mac(token_key, "x")
    assert task_mac("task", "rubric", captcha_key) != task_mac("task", "rubric", token_key)


def test_pow_verification():
    seed = "abc"
    nonce = next(str(n) for n in range(100_000) if pow_valid(seed, str(n), 8))
    assert pow_valid(seed, nonce, 8)
    assert not pow_valid(seed, "not-a-number", 8)
    assert not pow_valid(seed, "-1", 8)
