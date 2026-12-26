from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import (
    Body,
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .ai import AIService
from .auth import (
    create_access_token,
    get_current_user,
    get_optional_user,
    hash_password,
    require_admin,
    seed_default_users,
    utc_now_iso,
    verify_password,
)
from .config import BASE_DIR, Settings, get_settings
from .cricket import (
    fetch_balls_since,
    get_latest_seq,
    get_leaderboard,
    get_match_detail,
    get_user_predictions,
    list_matches,
    reset_match_cycle,
    seed_matches,
    set_match_paused,
    submit_prediction,
)
from .db import Database
from .models import (
    AskRequest,
    AuthResponse,
    ChatRequest,
    LoginRequest,
    PredictionRequest,
    PushSubscribeRequest,
    SignupRequest,
    SimulateRequest,
    UserOut,
)
from .pubsub import MatchPubSubHub
from .ratelimit import SlidingWindowRateLimiter
from .simulator import MatchSimulator

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

STATIC_DIR = Path(BASE_DIR) / "static"


def create_app(custom_settings: Optional[Settings] = None) -> FastAPI:
    settings = custom_settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(settings.database_path)
        await db.init()
        await seed_default_users(db, settings)
        await seed_matches(db, settings)

        hub = MatchPubSubHub(instance_id=settings.instance_id, redis_url=settings.redis_url)
        redis_client = await hub.start()

        limiter = SlidingWindowRateLimiter(
            max_requests=settings.chat_rate_limit_max,
            window_seconds=settings.chat_rate_limit_window_sec,
        )
        limiter.attach_redis(redis_client)

        ai = AIService(settings)
        simulator = MatchSimulator(db=db, hub=hub, ai=ai, settings=settings)

        app.state.settings = settings
        app.state.db = db
        app.state.hub = hub
        app.state.limiter = limiter
        app.state.ai = ai
        app.state.simulator = simulator

        simulator.start()
        try:
            yield
        finally:
            await simulator.stop()
            await hub.stop()

    app = FastAPI(
        title="Krikbuzz Live API",
        version="1.0.0",
        description="Real-time cricket match centre with WebSockets, predictions, moderated chat, and grounded AI.",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # ── PWA & Frontend Routes ─────────────────────────────────────────────
    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/manifest.webmanifest", include_in_schema=False)
    async def manifest() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "manifest.webmanifest",
            media_type="application/manifest+json",
        )

    @app.get("/sw.js", include_in_schema=False)
    async def service_worker() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "sw.js",
            media_type="application/javascript",
            headers={
                "Service-Worker-Allowed": "/",
                "Cache-Control": "no-cache",
            },
        )

    # ── Health ────────────────────────────────────────────────────────────
    @app.get("/api/health")
    async def health(request: Request) -> dict[str, Any]:
        hub: MatchPubSubHub = request.app.state.hub
        ai: AIService = request.app.state.ai
        return {
            "status": "ok",
            "instance": settings.instance_id,
            "aiProvider": ai.provider_name,
            "redisPubSub": hub.redis_connected,
            "wsClients": hub.subscriber_count(),
        }

    # ── Auth ──────────────────────────────────────────────────────────────
    @app.post("/api/auth/signup", response_model=AuthResponse)
    async def signup(payload: SignupRequest, request: Request) -> AuthResponse:
        db: Database = request.app.state.db
        now = utc_now_iso()
        async with db.write_tx() as conn:
            cur = await conn.execute("SELECT id FROM users WHERE email = ?", (payload.email,))
            if await cur.fetchone() is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="An account with this email already exists",
                )
            # Server enforces role='fan' unconditionally on public signup
            cur_ins = await conn.execute(
                "INSERT INTO users (email, name, password_hash, role, created_at) VALUES (?, ?, ?, 'fan', ?)",
                (payload.email, payload.name, hash_password(payload.password), now),
            )
            user_id = int(cur_ins.lastrowid)

        user = UserOut(id=user_id, email=payload.email, name=payload.name, role="fan")
        token = create_access_token(user, settings)
        return AuthResponse(token=token, user=user)

    @app.post("/api/auth/login", response_model=AuthResponse)
    async def login(payload: LoginRequest, request: Request) -> AuthResponse:
        db: Database = request.app.state.db
        async with db.connect() as conn:
            cur = await conn.execute(
                "SELECT id, email, name, password_hash, role FROM users WHERE email = ?",
                (payload.email,),
            )
            row = await cur.fetchone()
        if row is None or not verify_password(payload.password, row["password_hash"]):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password",
            )
        user = UserOut(
            id=int(row["id"]),
            email=row["email"],
            name=row["name"],
            role=row["role"],
        )
        token = create_access_token(user, settings)
        return AuthResponse(token=token, user=user)

    @app.get("/api/auth/me", response_model=UserOut)
    async def me(user: UserOut = Depends(get_current_user)) -> UserOut:
        return user

    # ── Matches & Live Feed ───────────────────────────────────────────────
    @app.get("/api/matches")
    async def get_matches(request: Request) -> dict[str, Any]:
        db: Database = request.app.state.db
        return {"matches": await list_matches(db)}

    @app.get("/api/matches/{match_id}")
    async def get_match(match_id: str, request: Request) -> dict[str, Any]:
        db: Database = request.app.state.db
        return await get_match_detail(db, match_id)

    @app.get("/api/matches/{match_id}/balls")
    async def get_balls(
        match_id: str,
        request: Request,
        since: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        db: Database = request.app.state.db
        balls = await fetch_balls_since(db, match_id, since)
        return {"balls": balls}

    # ── WebSocket Stream ──────────────────────────────────────────────────
    @app.websocket("/ws")
    async def ws_match_stream(
        websocket: WebSocket,
        matchId: str = Query(...),
        since: Optional[int] = Query(default=None, ge=0),
    ) -> None:
        db: Database = websocket.app.state.db
        hub: MatchPubSubHub = websocket.app.state.hub
        try:
            await get_latest_seq(db, matchId)
        except HTTPException:
            await websocket.close(code=4404, reason="Match not found")
            return

        await websocket.accept()
        await hub.stream_match(
            websocket=websocket,
            match_id=matchId,
            since=since,
            fetch_balls_since=lambda m_id, s: fetch_balls_since(db, m_id, s),
            get_latest_seq=lambda m_id: get_latest_seq(db, m_id),
        )

    # ── Predictions & Leaderboard ─────────────────────────────────────────
    @app.post("/api/matches/{match_id}/predictions")
    async def post_prediction(
        match_id: str,
        payload: PredictionRequest,
        request: Request,
        user: UserOut = Depends(get_current_user),
    ) -> dict[str, Any]:
        db: Database = request.app.state.db
        hub: MatchPubSubHub = request.app.state.hub
        pred = await submit_prediction(
            db=db,
            match_id=match_id,
            user_id=user.id,
            innings=payload.innings,
            over=payload.over,
            bucket=payload.bucket,
        )
        lb = await get_leaderboard(db, match_id)
        await hub.publish(
            match_id,
            {"type": "leaderboard", "matchId": match_id, "leaderboard": lb},
        )
        return {"prediction": pred}

    @app.get("/api/matches/{match_id}/predictions/mine")
    async def my_predictions(
        match_id: str,
        request: Request,
        user: UserOut = Depends(get_current_user),
    ) -> dict[str, Any]:
        db: Database = request.app.state.db
        return {"predictions": await get_user_predictions(db, match_id, user.id)}

    @app.get("/api/matches/{match_id}/leaderboard")
    async def leaderboard(match_id: str, request: Request) -> dict[str, Any]:
        db: Database = request.app.state.db
        return {"leaderboard": await get_leaderboard(db, match_id)}

    # ── Fan Chat (Rate Limit + AI Moderation) ─────────────────────────────
    @app.get("/api/matches/{match_id}/chat")
    async def get_chat(
        match_id: str,
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        db: Database = request.app.state.db
        await get_latest_seq(db, match_id)
        async with db.connect() as conn:
            cur = await conn.execute(
                """
                SELECT id, match_id, user_id, user_name, user_role, text, created_at
                FROM chat_messages
                WHERE match_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (match_id, limit),
            )
            rows = list(reversed(await cur.fetchall()))
        return {
            "messages": [
                {
                    "id": r["id"],
                    "matchId": r["match_id"],
                    "userId": r["user_id"],
                    "userName": r["user_name"],
                    "userRole": r["user_role"],
                    "text": r["text"],
                    "createdAt": r["created_at"],
                }
                for r in rows
            ]
        }

    @app.post("/api/matches/{match_id}/chat")
    async def post_chat(
        match_id: str,
        payload: ChatRequest,
        request: Request,
        response: Response,
        user: UserOut = Depends(get_current_user),
    ) -> dict[str, Any]:
        db: Database = request.app.state.db
        hub: MatchPubSubHub = request.app.state.hub
        limiter: SlidingWindowRateLimiter = request.app.state.limiter
        ai: AIService = request.app.state.ai

        await get_latest_seq(db, match_id)

        allowed, retry_after, _ = await limiter.check(f"chat:{match_id}:{user.id}", consume=False)
        if not allowed:
            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                headers={"Retry-After": str(max(1, int(round(retry_after))))},
                content={
                    "detail": f"Rate limit exceeded: max {settings.chat_rate_limit_max} messages per {int(settings.chat_rate_limit_window_sec)}s.",
                    "retryAfter": retry_after,
                },
            )

        mod_ok, mod_cat, mod_reason = await ai.moderate_chat(payload.text)
        if not mod_ok:
            raise HTTPException(
                status_code=422,
                detail=f"Message blocked by moderation ({mod_cat}): {mod_reason}",
            )

        allowed, retry_after, remaining = await limiter.check(f"chat:{match_id}:{user.id}", consume=True)
        if not allowed:
            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                headers={"Retry-After": str(max(1, int(round(retry_after))))},
                content={
                    "detail": f"Rate limit exceeded: max {settings.chat_rate_limit_max} messages per {int(settings.chat_rate_limit_window_sec)}s.",
                    "retryAfter": retry_after,
                },
            )

        now = utc_now_iso()
        async with db.write_tx() as conn:
            cur = await conn.execute(
                """
                INSERT INTO chat_messages (match_id, user_id, user_name, user_role, text, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (match_id, user.id, user.name, user.role, payload.text, now),
            )
            msg_id = int(cur.lastrowid)

        msg = {
            "id": msg_id,
            "matchId": match_id,
            "userId": user.id,
            "userName": user.name,
            "userRole": user.role,
            "text": payload.text,
            "createdAt": now,
        }
        await hub.publish(match_id, {"type": "chat", "matchId": match_id, "message": msg})
        response.headers["X-RateLimit-Remaining"] = str(remaining)
        return {"message": msg}

    # ── Ask the Match (Grounded AI Q&A) ───────────────────────────────────
    @app.post("/api/matches/{match_id}/ask")
    async def ask_match(
        match_id: str,
        payload: AskRequest,
        request: Request,
        user: Optional[UserOut] = Depends(get_optional_user),
    ) -> dict[str, Any]:
        del user
        db: Database = request.app.state.db
        ai: AIService = request.app.state.ai
        return await ai.answer_match_question(db, match_id, payload.question)

    # ── Admin Simulator Controls ──────────────────────────────────────────
    @app.post("/api/matches/{match_id}/simulate")
    async def simulate_match(
        match_id: str,
        request: Request,
        body: Optional[SimulateRequest] = Body(default=None),
        admin: UserOut = Depends(require_admin),
    ) -> dict[str, Any]:
        del admin
        db: Database = request.app.state.db
        hub: MatchPubSubHub = request.app.state.hub
        simulator: MatchSimulator = request.app.state.simulator
        req = body or SimulateRequest()

        if req.action == "pause":
            match = await set_match_paused(db, match_id, True)
            await hub.publish(match_id, {"type": "scorecard", "matchId": match_id, "match": match})
            return {"status": "paused", "match": match}
        if req.action == "resume":
            match = await set_match_paused(db, match_id, False)
            await hub.publish(match_id, {"type": "scorecard", "matchId": match_id, "match": match})
            return {"status": "resumed", "match": match}
        if req.action == "reset":
            reset_evt = await reset_match_cycle(db, match_id)
            await hub.publish(match_id, reset_evt)
            match = await get_match_detail(db, match_id)
            await hub.publish(match_id, {"type": "scorecard", "matchId": match_id, "match": match})
            return {"status": "reset", "match": match}
        if req.action == "over":
            emitted = []
            for _ in range(15):
                res = await simulator.emit_ball(match_id)
                emitted.append(res["ball"])
                if res["ball"]["legalBall"] and res["ball"]["legalBalls"] % 6 == 0:
                    break
                if res["match"]["status"] == "completed":
                    break
            return {"balls": emitted, "match": await get_match_detail(db, match_id)}

        spec = req.model_dump(exclude={"action"}, exclude_none=True)
        return await simulator.emit_ball(match_id, spec=spec)

    # ── Bonus: Push Subscription Registration ─────────────────────────────
    @app.post("/api/push/subscribe")
    async def push_subscribe(
        payload: PushSubscribeRequest,
        request: Request,
        user: Optional[UserOut] = Depends(get_optional_user),
    ) -> dict[str, Any]:
        db: Database = request.app.state.db
        endpoint = payload.endpoint or f"browser-local://{user.id if user else 'guest'}"
        now = utc_now_iso()
        async with db.write_tx() as conn:
            await conn.execute(
                """
                INSERT OR REPLACE INTO push_subscriptions (user_id, endpoint, payload_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (user.id if user else None, endpoint, payload.model_dump_json(), now),
            )
        return {"subscribed": True, "endpoint": endpoint}

    return app


app = create_app()
