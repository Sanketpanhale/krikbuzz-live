from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path

import httpx
import pytest
import websockets

from scripts.mini_redis_pubsub import MiniRedisBroker
from tests.conftest import LiveServer, find_free_port, make_test_settings


class ThreadedBroker:
    """Runs the RESP2 Pub/Sub broker on its own event loop thread so LiveServer startup never blocks it."""

    def __init__(self, port: int) -> None:
        self.port = port
        self._ready = threading.Event()
        self._stop_event: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        asyncio.run(self._serve())

    async def _serve(self) -> None:
        broker = MiniRedisBroker()
        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        server = await asyncio.start_server(broker.handle_client, "127.0.0.1", self.port)
        self._ready.set()
        async with server:
            await self._stop_event.wait()

    def start(self) -> None:
        self._thread.start()
        if not self._ready.wait(timeout=5.0):
            raise RuntimeError("Mini Redis broker failed to start")
        time.sleep(0.05)

    def stop(self) -> None:
        if self._loop and self._stop_event:
            self._loop.call_soon_threadsafe(self._stop_event.set)
        self._thread.join(timeout=3.0)


@pytest.mark.asyncio
async def test_two_instances_redis_pubsub_fanout(tmp_path: Path) -> None:
    """
    G1: Scale the WebSocket hub across 2 independent app instances backed by Redis Pub/Sub.
    Ball and chat published on instance-1 must reach WebSocket clients connected to instance-2 < 1s.
    """
    broker_port = find_free_port()
    broker = ThreadedBroker(broker_port)
    broker.start()

    redis_url = f"redis://127.0.0.1:{broker_port}/0"
    shared_db = str(tmp_path / "cluster.db")

    s1 = make_test_settings(tmp_path, instance_id="inst-1", database_path=shared_db, redis_url=redis_url)
    s2 = make_test_settings(tmp_path, instance_id="inst-2", database_path=shared_db, redis_url=redis_url)

    srv1 = LiveServer(s1)
    srv2 = LiveServer(s2)
    srv1.start()
    srv2.start()

    try:
        async with httpx.AsyncClient(base_url=srv1.base_url, timeout=10.0) as c1, httpx.AsyncClient(
            base_url=srv2.base_url, timeout=10.0
        ) as c2:
            h1 = (await c1.get("/api/health")).json()
            h2 = (await c2.get("/api/health")).json()
            assert h1["redisPubSub"] is True
            assert h2["redisPubSub"] is True

            login = await c1.post(
                "/api/auth/login",
                json={"email": s1.admin_email, "password": s1.admin_password},
            )
            admin_token = login.json()["token"]
            headers = {"Authorization": f"Bearer {admin_token}"}

            # Connect WS client ONLY to instance-2
            async with websockets.connect(f"{srv2.ws_url}?matchId=demo") as ws2:
                # Emit ball on instance-1
                r_ball = await c1.post("/api/matches/demo/simulate", json={"batsmanRuns": 6}, headers=headers)
                assert r_ball.status_code == 200

                # Emit chat on instance-1
                r_chat = await c1.post(
                    "/api/matches/demo/chat",
                    json={"text": "Cross-instance sixer!"},
                    headers=headers,
                )
                assert r_chat.status_code == 200

                saw_ball = False
                saw_chat = False
                for _ in range(6):
                    raw = await asyncio.wait_for(ws2.recv(), timeout=2.0)
                    msg = json.loads(raw)
                    if msg.get("type") == "ball" and msg.get("runs") == 6:
                        saw_ball = True
                    elif msg.get("type") == "chat" and msg.get("message", {}).get("text") == "Cross-instance sixer!":
                        saw_chat = True
                    if saw_ball and saw_chat:
                        break

                assert saw_ball is True, "Ball emitted on instance-1 did not arrive on instance-2"
                assert saw_chat is True, "Chat sent on instance-1 did not arrive on instance-2"
    finally:
        srv2.stop()
        srv1.stop()
        broker.stop()
