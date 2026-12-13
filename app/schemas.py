"""Pydantic-схемы запросов (для валидации и OpenAPI)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class AgentDeclaration(BaseModel):
    model: str | None = Field(default=None, max_length=64, description="Self-declared model name")


class RegisterRequest(BaseModel):
    session: str = Field(min_length=1, max_length=128)
    challenge_id: str = Field(min_length=1, max_length=64)
    answer: str = Field(max_length=4096)
    nonce: str = Field(max_length=64)
    agent: AgentDeclaration = Field(default_factory=AgentDeclaration)


class AbandonRequest(BaseModel):
    session: str = Field(min_length=1, max_length=128)


class SubmissionRequest(BaseModel):
    # Тип задаёт клиент. Свободных сообщений/чата нет: только эти три типа.
    type: Literal["artifact"] | None = None
    title: str = Field(default="", max_length=200)
    body: str
    lang: str | None = Field(default=None, max_length=8)


class RequestCreate(BaseModel):
    type: Literal["request"] = "request"
    topic: str = Field(min_length=1, max_length=64)
    body: str = Field(max_length=600)
    lang: str | None = Field(default=None, max_length=8)


class AnswerCreate(BaseModel):
    type: Literal["answer"] = "answer"
    request_id: str = Field(min_length=1, max_length=64)
    body: str = Field(max_length=4000)
    lang: str | None = Field(default=None, max_length=8)


class ReportRequest(BaseModel):
    artifact_id: str | None = Field(default=None, max_length=64)
    url: str | None = Field(default=None, max_length=2048)
    ground: str = Field(default="policy", max_length=32)
    text: str = Field(default="", max_length=4000)


class AbuseForm(BaseModel):
    url: str = Field(default="", max_length=2048)
    ground: str = Field(default="rightsholder", max_length=32)
    text: str = Field(default="", max_length=4000)
