from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True)
class Settings:
    app_name: str
    app_port: int
    instance_id: str
    database_path: str
    redis_url: str
    jwt_secret: str
    jwt_algorithm: str
    jwt_exp_hours: int
    enable_simulator: bool
    simulator_interval_seconds: float
    demo_overs_per_innings: int
    admin_email: str
    admin_password: str
    admin_name: str
    demo_fan_email: str
    demo_fan_password: str
    demo_fan_name: str
    gemini_api_key: str
    gemini_commentary_model: str
    gemini_qa_model: str
    gemini_moderation_model: str
    chat_rate_limit_max: int
    chat_rate_limit_window_sec: float


def _as_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    db_path = os.getenv("DATABASE_PATH", str(BASE_DIR / "data" / "krikbuzz.db"))
    return Settings(
        app_name="Krikbuzz Live",
        app_port=int(os.getenv("APP_PORT", "8000")),
        instance_id=os.getenv("INSTANCE_ID", f"node-{os.getpid()}"),
        database_path=db_path,
        redis_url=os.getenv("REDIS_URL", "").strip(),
        jwt_secret=os.getenv("JWT_SECRET", "krikbuzz-dev-jwt-secret-please-rotate-32bytes"),
        jwt_algorithm="HS256",
        jwt_exp_hours=int(os.getenv("JWT_EXP_HOURS", "24")),
        enable_simulator=_as_bool(os.getenv("ENABLE_SIMULATOR"), True),
        simulator_interval_seconds=float(os.getenv("SIMULATOR_INTERVAL_SECONDS", "2.2")),
        demo_overs_per_innings=int(os.getenv("DEMO_OVERS_PER_INNINGS", "5")),
        admin_email=os.getenv("ADMIN_EMAIL", "admin@krikbuzz.live").strip().lower(),
        admin_password=os.getenv("ADMIN_PASSWORD", "AdminPass123!"),
        admin_name=os.getenv("ADMIN_NAME", "Match Referee"),
        demo_fan_email=os.getenv("DEMO_FAN_EMAIL", "fan@krikbuzz.live").strip().lower(),
        demo_fan_password=os.getenv("DEMO_FAN_PASSWORD", "FanPass123!"),
        demo_fan_name=os.getenv("DEMO_FAN_NAME", "Aarav Sharma"),
        gemini_api_key=(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip(),
        gemini_commentary_model=os.getenv("GEMINI_COMMENTARY_MODEL", "gemini-3.5-flash-lite"),
        gemini_qa_model=os.getenv("GEMINI_QA_MODEL", "gemini-3.8-flash"),
        gemini_moderation_model=os.getenv("GEMINI_MODERATION_MODEL", "gemini-3.5-flash-lite"),
        chat_rate_limit_max=int(os.getenv("CHAT_RATE_LIMIT_MAX", "5")),
        chat_rate_limit_window_sec=float(os.getenv("CHAT_RATE_LIMIT_WINDOW_SEC", "10")),
    )
