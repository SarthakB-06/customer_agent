"""Request/response models for the HTTP API. Pydantic validates these before any
handler code runs, so bad input (empty message, wrong types) never reaches the agent."""
from pydantic import BaseModel, Field, field_validator


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=200)


class LoginResponse(BaseModel):
    token: str
    name: str
    email: str


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=1000)

    @field_validator("message")
    @classmethod
    def not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("message must not be blank")
        return v


class ChatResponse(BaseModel):
    reply: str
    escalated: bool
    tickets: list[str] = []
    tools: list[str] = []
    guardrails: list[str] = []


class HealthResponse(BaseModel):
    status: str
    db: bool
    kb: bool