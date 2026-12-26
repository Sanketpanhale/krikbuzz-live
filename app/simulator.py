from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from .ai import AIService
from .config import Settings
from .cricket import (
    get_leaderboard,
    get_match_detail,
    record_delivery,
    reset_match_cycle,
    update_ball_commentary,
)
from .db import Database
from .pubsub import MatchPubSubHub

logger = logging.getLogger("krikbuzz.simulator")


class MatchSimulator:
    """Drives the always-live demo match and admin simulation triggers without blocking live delivery."""

    def __init__(
        self,
        db: Database,
        hub: MatchPubSubHub,
        ai: AIService,
        settings: Settings,
    ) -> None:
        self.db = db
        self.hub = hub
        self.ai = ai
        self.settings = settings
        self._task: Optional[asyncio.Task[None]] = None
        self._bg_tasks: set[asyncio.Task[None]] = set()
        self._step_lock = asyncio.Lock()

    def start(self) -> None:
        if not self.settings.enable_simulator:
            logger.info("Background simulator disabled on instance=%s", self.settings.instance_id)
            return
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="demo-ball-simulator")
            logger.info(
                "Started always-live demo simulator (interval=%.2fs, instance=%s)",
                self.settings.simulator_interval_seconds,
                self.settings.instance_id,
            )

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        for t in list(self._bg_tasks):
            t.cancel()
        self._bg_tasks.clear()

    def _spawn_bg(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def emit_ball(self, match_id: str, spec: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """Record one delivery, immediately broadcast 'ball', and asynchronously enrich with AI commentary."""
        async with self._step_lock:
            outcome = await record_delivery(self.db, match_id, spec)

        ball = outcome["ball"]
        # 1. Immediate non-blocking ball fan-out (<10ms)
        await self.hub.publish(match_id, {"type": "ball", **ball})

        # 2. Non-blocking AI commentary enrichment (only if Gemini is active)
        if self.ai.has_key:
            self._spawn_bg(self._enrich_commentary(match_id, ball))

        # 3. Broadcast prediction scoring & live leaderboard if over finished
        if outcome["scoredOver"] is not None:
            lb = await get_leaderboard(self.db, match_id)
            await self.hub.publish(
                match_id,
                {
                    "type": "leaderboard",
                    "matchId": match_id,
                    "scoredOver": outcome["scoredOver"],
                    "leaderboard": lb,
                },
            )

        # 4. Trigger G2 Innings Summary (3 highlights) if innings just ended
        if outcome["endedInnings"] is not None:
            self._spawn_bg(
                self._emit_innings_summary(
                    match_id=match_id,
                    cycle=outcome["endedInningsCycle"],
                    innings=outcome["endedInnings"],
                    batting_team=outcome["endedInningsTeam"],
                    score_str=outcome["endedInningsScore"],
                )
            )

        match_detail = await get_match_detail(self.db, match_id)
        await self.hub.publish(match_id, {"type": "scorecard", "matchId": match_id, "match": match_detail})
        return {"ball": ball, "match": match_detail}

    async def _enrich_commentary(self, match_id: str, ball: dict[str, Any]) -> None:
        try:
            line, provider = await self.ai.generate_ball_commentary(ball)
            if provider == "gemini" and line != ball["commentary"]:
                await update_ball_commentary(self.db, match_id, int(ball["seq"]), line, provider)
                await self.hub.publish(
                    match_id,
                    {
                        "type": "commentary",
                        "matchId": match_id,
                        "seq": ball["seq"],
                        "commentary": line,
                        "provider": provider,
                    },
                )
        except Exception as exc:
            logger.debug("Async commentary enrichment failed cleanly: %s", exc)

    async def _emit_innings_summary(
        self,
        match_id: str,
        cycle: int,
        innings: int,
        batting_team: str,
        score_str: str,
    ) -> None:
        try:
            summary = await self.ai.generate_and_store_innings_summary(
                self.db, match_id, cycle, innings, batting_team, score_str
            )
            await self.hub.publish(
                match_id,
                {
                    "type": "innings_summary",
                    "matchId": match_id,
                    "innings": innings,
                    "summary": summary,
                },
            )
        except Exception as exc:
            logger.warning("Innings summary generation failed: %s", exc)

    async def _loop(self) -> None:
        # Emit an initial ball quickly if demo match has zero balls so first visitors see live action right away
        try:
            detail = await get_match_detail(self.db, "demo")
            if detail["latestSeq"] == 0 and not detail["paused"]:
                await self.emit_ball("demo")
        except Exception as exc:
            logger.warning("Initial demo ball error: %s", exc)

        while True:
            try:
                await asyncio.sleep(self.settings.simulator_interval_seconds)
                detail = await get_match_detail(self.db, "demo")
                if detail["paused"]:
                    continue
                if detail["status"] == "completed":
                    # Pause briefly so fans can read the match result & 3 highlights, then loop cleanly forever
                    await asyncio.sleep(5.0)
                    reset_evt = await reset_match_cycle(self.db, "demo")
                    await self.hub.publish("demo", reset_evt)
                    await self.emit_ball("demo")
                    continue
                await self.emit_ball("demo")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Demo simulator loop error: %s", exc)
                await asyncio.sleep(1.0)
