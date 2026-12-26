from __future__ import annotations

import socket
import threading
import time
from pathlib import Path
from typing import Iterator

import pytest
import uvicorn

from app.config import Settings
from app.main import create_app


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def make_test_settings(tmp_path: Path, **overrides: object) -> Settings:
    defaults = dict(
        app_name="Krikbuzz Live Test",
        app_port=0,
        instance_id="test-node-1",
        database_path=str(tmp_path / "test.db"),
        redis_url="",
        jwt_secret="test-jwt-secret-key-krikbuzz-32bytes",
        jwt_algorithm="HS256",
        jwt_exp_hours=24,
        enable_simulator=False,
        simulator_interval_seconds=0.3,
        demo_overs_per_innings=3,
        admin_email="admin@krikbuzz.live",
        admin_password="AdminPass123!",
        admin_name="Match Referee",
        demo_fan_email="fan@krikbuzz.live",
        demo_fan_password="FanPass123!",
        demo_fan_name="Aarav Sharma",
        gemini_api_key="",
        gemini_commentary_model="gemini-3.5-flash-lite",
        gemini_qa_model="gemini-3.8-flash",
        gemini_moderation_model="gemini-3.5-flash-lite",
        chat_rate_limit_max=5,
        chat_rate_limit_window_sec=10.0,
    )
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


class LiveServer:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.port = find_free_port()
        self.app = create_app(settings)
        self.config = uvicorn.Config(
            self.app,
            host="127.0.0.1",
            port=self.port,
            log_level="warning",
            ws="websockets-sansio",
        )
        self.server = uvicorn.Server(self.config)
        self._thread = threading.Thread(target=self.server.run, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def ws_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/ws"

    def start(self) -> None:
        self._thread.start()
        deadline = time.monotonic() + 10.0
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("Live test server failed to start")
            time.sleep(0.03)

    def stop(self) -> None:
        self.server.should_exit = True
        self._thread.join(timeout=5.0)


@pytest.fixture()
def live_server(tmp_path: Path) -> Iterator[LiveServer]:
    settings = make_test_settings(tmp_path)
    srv = LiveServer(settings)
    srv.start()
    try:
        yield srv
    finally:
        srv.stop()
