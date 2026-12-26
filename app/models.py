from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field, field_validator


BucketType = Literal["0-5", "6-10", "11+"]
ExtraType = Literal["wide", "noball", "bye", "legbye"]


class SignupRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=6, max_length=128)
    name: str = Field(..., min_length=1, max_length=80)

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if "@" not in cleaned or "." not in cleaned.split("@")[-1]:
            raise ValueError("Invalid email address")
        return cleaned

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Name cannot be blank")
        return cleaned


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        return v.strip().lower()


class UserOut(BaseModel):
    id: int
    email: str
    name: str
    role: Literal["fan", "admin"]


class AuthResponse(BaseModel):
    token: str
    user: UserOut


class PredictionRequest(BaseModel):
    innings: int = Field(..., ge=1, le=2)
    over: int = Field(..., ge=1, le=50)
    bucket: BucketType


class ChatRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=500)

    @field_validator("text")
    @classmethod
    def strip_text(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Message cannot be empty")
        return cleaned


class AskRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=400)

    @field_validator("question")
    @classmethod
    def strip_question(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Question cannot be empty")
        return cleaned


class SimulateRequest(BaseModel):
    action: Literal["step", "over", "pause", "resume", "reset"] = "step"
    batsmanRuns: Optional[int] = Field(default=None, ge=0, le=6)
    runs: Optional[int] = Field(default=None, ge=0, le=7)
    extraType: Optional[ExtraType] = None
    extras: Optional[int] = Field(default=None, ge=0, le=5)
    wicket: Optional[bool] = None
    wicketType: Optional[str] = Field(default=None, max_length=40)
    shotZone: Optional[str] = Field(default=None, max_length=40)


class PushSubscribeRequest(BaseModel):
    endpoint: Optional[str] = None
    keys: Optional[dict[str, Any]] = None
    enabled: bool = True
