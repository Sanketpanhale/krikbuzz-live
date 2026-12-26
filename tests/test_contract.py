from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest
import websockets

from tests.conftest import LiveServer, make_test_settings


async def _recv_until_ball(ws, timeout: float = 3.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Timed out waiting for ball WebSocket message")
        raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
        msg = json.loads(raw)
        if msg.get("type") == "ball":
            return msg


async def _recv_until_chat(ws, text: str, timeout: float = 3.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Timed out waiting for chat WebSocket message")
        raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
        msg = json.loads(raw)
        if msg.get("type") == "chat" and msg.get("message", {}).get("text") == text:
            return msg


@pytest.mark.asyncio
async def test_full_api_contract_and_roles(live_server: LiveServer) -> None:
    async with httpx.AsyncClient(base_url=live_server.base_url, timeout=10.0) as client:
        # 1. Health
        h = await client.get("/api/health")
        assert h.status_code == 200
        assert h.json()["status"] == "ok"

        # 2. Signup enforces role='fan' even if client injects role='admin'
        signup = await client.post(
            "/api/auth/signup",
            json={"email": "newfan@example.com", "password": "Password123!", "name": "Priya", "role": "admin"},
        )
        assert signup.status_code == 200
        fan_data = signup.json()
        assert fan_data["user"]["role"] == "fan"
        fan_token = fan_data["token"]

        # 3. Admin login
        login = await client.post(
            "/api/auth/login",
            json={"email": live_server.settings.admin_email, "password": live_server.settings.admin_password},
        )
        assert login.status_code == 200
        assert login.json()["user"]["role"] == "admin"
        admin_token = login.json()["token"]

        # 4. Simulate is admin-only
        assert (await client.post("/api/matches/demo/simulate", json={})).status_code == 401
        assert (
            await client.post(
                "/api/matches/demo/simulate",
                json={},
                headers={"Authorization": f"Bearer {fan_token}"},
            )
        ).status_code == 403

        # 5. Fan places prediction on Over 1 before ball 1, admin simulates entire Over 1
        pred = await client.post(
            "/api/matches/demo/predictions",
            json={"innings": 1, "over": 1, "bucket": "6-10"},
            headers={"Authorization": f"Bearer {fan_token}"},
        )
        assert pred.status_code == 200

        # Duplicate prediction blocked
        dup = await client.post(
            "/api/matches/demo/predictions",
            json={"innings": 1, "over": 1, "bucket": "0-5"},
            headers={"Authorization": f"Bearer {fan_token}"},
        )
        assert dup.status_code == 409

        # Admin bowls 6 balls of 1 run -> Over 1 = 6 runs ("6-10") -> 10 points!
        for _ in range(6):
            sim = await client.post(
                "/api/matches/demo/simulate",
                json={"batsmanRuns": 1},
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            assert sim.status_code == 200

        # Over 1 is locked now
        locked = await client.post(
            "/api/matches/demo/predictions",
            json={"innings": 1, "over": 1, "bucket": "6-10"},
            headers={"Authorization": f"Bearer {fan_token}"},
        )
        assert locked.status_code == 409

        # Leaderboard reflects 10 points
        lb = await client.get("/api/matches/demo/leaderboard")
        assert lb.status_code == 200
        assert lb.json()["leaderboard"][0]["name"] == "Priya"
        assert lb.json()["leaderboard"][0]["points"] == 10

        # 6. Matches & Balls since=seq
        matches = await client.get("/api/matches")
        assert matches.status_code == 200
        assert any(m["id"] == "demo" for m in matches.json()["matches"])

        balls_since_3 = await client.get("/api/matches/demo/balls?since=3")
        assert balls_since_3.status_code == 200
        seqs = [b["seq"] for b in balls_since_3.json()["balls"]]
        assert seqs == [4, 5, 6]

        # 7. Chat moderation (422) & rate limit (5 per 10s -> 6th returns 429)
        bad_chat = await client.post(
            "/api/matches/demo/chat",
            json={"text": "You are bullshit!"},
            headers={"Authorization": f"Bearer {fan_token}"},
        )
        assert bad_chat.status_code == 422

        for i in range(5):
            ok_chat = await client.post(
                "/api/matches/demo/chat",
                json={"text": f"Go Mumbai! Cheer #{i+1}"},
                headers={"Authorization": f"Bearer {fan_token}"},
            )
            assert ok_chat.status_code == 200

        rate_limited = await client.post(
            "/api/matches/demo/chat",
            json={"text": "6th rapid message"},
            headers={"Authorization": f"Bearer {fan_token}"},
        )
        assert rate_limited.status_code == 429

        # 8. Ask the match
        ask_ok = await client.post("/api/matches/demo/ask", json={"question": "Who is the top scorer?"})
        assert ask_ok.status_code == 200
        assert "answer" in ask_ok.json()
        assert "3" in ask_ok.json()["answer"]

        ask_refuse = await client.post(
            "/api/matches/demo/ask",
            json={"question": "What was the speed of the last delivery in km/h?"},
        )
        assert ask_refuse.status_code == 200
        assert ask_refuse.json()["supported"] is False


@pytest.mark.asyncio
async def test_50_ws_clients_fanout_under_1s_and_reconnect_replay(live_server: LiveServer) -> None:
    async with httpx.AsyncClient(base_url=live_server.base_url, timeout=10.0) as client:
        login = await client.post(
            "/api/auth/login",
            json={"email": live_server.settings.admin_email, "password": live_server.settings.admin_password},
        )
        admin_token = login.json()["token"]
        headers = {"Authorization": f"Bearer {admin_token}"}

        # Bowl 1 initial ball so seq == 1
        r1 = await client.post("/api/matches/demo/simulate", json={"batsmanRuns": 4}, headers=headers)
        assert r1.status_code == 200
        assert r1.json()["ball"]["seq"] == 1

        # Connect 50 concurrent WebSocket clients
        sockets = await asyncio.gather(
            *[
                websockets.connect(f"{live_server.ws_url}?matchId=demo")
                for _ in range(50)
            ]
        )
        try:
            # Trigger live ball seq=2 and measure fan-out to ALL 50 clients
            t0 = time.monotonic()
            recv_tasks = [asyncio.create_task(_recv_until_ball(ws, timeout=2.0)) for ws in sockets]
            r2 = await client.post("/api/matches/demo/simulate", json={"batsmanRuns": 6}, headers=headers)
            assert r2.status_code == 200
            msgs = await asyncio.gather(*recv_tasks)
            elapsed = time.monotonic() - t0

            assert elapsed < 1.0, f"50-client fan-out took {elapsed:.3f}s (>= 1.0s)"
            assert all(m["type"] == "ball" and m["seq"] == 2 and m["runs"] == 6 for m in msgs)
        finally:
            await asyncio.gather(*(ws.close() for ws in sockets), return_exceptions=True)

        # Reconnect replay test: fan saw up to seq=2, disconnects, balls 3..5 happen offline
        for runs in (1, 2, 4):
            await client.post("/api/matches/demo/simulate", json={"batsmanRuns": runs}, headers=headers)

        async with websockets.connect(f"{live_server.ws_url}?matchId=demo&since=2") as reconnecting_ws:
            replayed = [
                await _recv_until_ball(reconnecting_ws, timeout=2.0),
                await _recv_until_ball(reconnecting_ws, timeout=2.0),
                await _recv_until_ball(reconnecting_ws, timeout=2.0),
            ]
            assert [b["seq"] for b in replayed] == [3, 4, 5]

            # Then live ball seq=6 arrives right after in strict order
            await client.post("/api/matches/demo/simulate", json={"batsmanRuns": 0}, headers=headers)
            live_msg = await _recv_until_ball(reconnecting_ws, timeout=2.0)
            assert live_msg["seq"] == 6


@pytest.mark.asyncio
async def test_always_live_demo_simulator_auto_emits_and_loops(tmp_path) -> None:
    """Verify the automatic background demo simulator runs continuously and keeps seq strictly increasing."""
    settings = make_test_settings(
        tmp_path,
        enable_simulator=True,
        simulator_interval_seconds=0.15,
        demo_overs_per_innings=1,
    )
    srv = LiveServer(settings)
    srv.start()
    try:
        async with websockets.connect(f"{srv.ws_url}?matchId=demo&since=0") as ws:
            seqs = []
            for _ in range(5):
                msg = await _recv_until_ball(ws, timeout=2.5)
                seqs.append(msg["seq"])
            assert seqs == sorted(seqs)
            assert len(set(seqs)) == 5
    finally:
        srv.stop()


@pytest.mark.asyncio
async def test_pwa_and_frontend_assets(live_server: LiveServer) -> None:
    async with httpx.AsyncClient(base_url=live_server.base_url, timeout=10.0) as client:
        html = await client.get("/")
        assert html.status_code == 200
        assert "Krikbuzz Live" in html.text
        assert 'aria-live="polite"' in html.text
        assert 'role="tablist"' in html.text

        manifest = await client.get("/manifest.webmanifest")
        assert manifest.status_code == 200
        assert "application/manifest+json" in manifest.headers["content-type"]
        m_json = manifest.json()
        assert m_json["display"] == "standalone"

        sw = await client.get("/sw.js")
        assert sw.status_code == 200
        assert "krikbuzz-shell" in sw.text
        assert sw.headers.get("service-worker-allowed") == "/"

        for path in ("/static/styles.css", "/static/app.js", "/static/icon.svg"):
            r = await client.get(path)
            assert r.status_code == 200
