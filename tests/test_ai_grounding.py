from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.ai import AIService, verify_numeric_grounding
from app.auth import seed_default_users
from app.cricket import get_match_detail, record_delivery, seed_matches
from app.db import Database
from app.pubsub import MatchPubSubHub
from app.simulator import MatchSimulator
from tests.conftest import make_test_settings


def test_numeric_grounding_rejects_invented_stats() -> None:
    facts = {
        "score": {"runs": 24, "wickets": 1, "overs": "2.0"},
        "allBatters": [{"player": "Rohit Sen", "runs": 16, "balls": 8, "strikeRate": 200.0}],
    }
    assert verify_numeric_grounding("Rohit Sen leads with 16 runs off 8 balls (SR 200.0).", facts) is True
    # Hallucinated speed 146.5 km/h or wrong runs 85 must be rejected!
    assert verify_numeric_grounding("Rohit Sen blasted 85 runs at 146.5 km/h!", facts) is False


@pytest.mark.asyncio
async def test_ask_the_match_grounding_and_refusals(tmp_path: Path) -> None:
    settings = make_test_settings(tmp_path, demo_overs_per_innings=2)
    db = Database(settings.database_path)
    await db.init()
    await seed_default_users(db, settings)
    await seed_matches(db, settings)

    # Record deterministic deliveries
    await record_delivery(db, "demo", {"batsmanRuns": 6})
    await record_delivery(db, "demo", {"batsmanRuns": 4})
    await record_delivery(db, "demo", {"batsmanRuns": 0, "wicket": True, "wicketType": "bowled"})

    ai = AIService(settings)

    # Top scorer question must accurately reflect stored balls (Rohit Sen = 10)
    ans = await ai.answer_match_question(db, "demo", "Who is the top scorer?")
    assert ans["supported"] is True
    assert "Rohit Sen" in ans["answer"]
    assert "10" in ans["answer"]

    # Out-of-scope questions must be refused cleanly without inventing stats
    for bad_q in [
        "What is Rohit Sen's IPL career batting average?",
        "What was the ball speed in km/h on the wicket ball?",
        "What is the weather forecast for tomorrow?",
    ]:
        refusal = await ai.answer_match_question(db, "demo", bad_q)
        assert refusal["supported"] is False
        assert "not" in refusal["answer"].lower() or "can't" in refusal["answer"].lower()


@pytest.mark.asyncio
async def test_mocked_gemini_hallucination_triggers_grounded_fallback(tmp_path: Path) -> None:
    settings = make_test_settings(tmp_path)
    db = Database(settings.database_path)
    await db.init()
    await seed_default_users(db, settings)
    await seed_matches(db, settings)
    await record_delivery(db, "demo", {"batsmanRuns": 4})

    ai = AIService(settings)

    class FakeInteractions:
        async def create(self, **kwargs):
            # Simulate LLM hallucinating ungrounded career average 58.4
            return SimpleNamespace(
                output_text='{"supported": true, "answer": "Rohit Sen has 4 runs and a career average of 58.4."}'
            )

    ai._client = SimpleNamespace(aio=SimpleNamespace(interactions=FakeInteractions()))
    ai.has_key = True

    res = await ai.answer_match_question(db, "demo", "Who is the top scorer?")
    # Guardrail catches 58.4 and replaces with grounded fallback!
    assert "58.4" not in res["answer"]
    assert "Rohit Sen" in res["answer"]
    assert "4" in res["answer"]


@pytest.mark.asyncio
async def test_ball_commentary_never_blocks_live_feed(tmp_path: Path) -> None:
    settings = make_test_settings(tmp_path)
    db = Database(settings.database_path)
    await db.init()
    await seed_default_users(db, settings)
    await seed_matches(db, settings)

    hub = MatchPubSubHub(instance_id="test")
    ai = AIService(settings)

    async def slow_commentary(ball):
        await asyncio.sleep(1.5)
        return "Delayed AI line for " + ball["batsman"], "gemini"

    ai.has_key = True
    ai.generate_ball_commentary = slow_commentary  # type: ignore[method-assign]

    sim = MatchSimulator(db=db, hub=hub, ai=ai, settings=settings)
    q = hub.subscribe("demo")
    try:
        t0 = time.monotonic()
        await sim.emit_ball("demo", {"batsmanRuns": 6})
        elapsed = time.monotonic() - t0
        # Live emit_ball returns immediately without waiting 1.5s for AI commentary!
        assert elapsed < 0.35

        first_evt = await asyncio.wait_for(q.get(), timeout=0.5)
        assert first_evt["type"] == "ball"
        assert first_evt["runs"] == 6

        # Later, async commentary event arrives for the same seq
        got_commentary = False
        for _ in range(4):
            evt = await asyncio.wait_for(q.get(), timeout=2.2)
            if evt.get("type") == "commentary":
                assert evt["seq"] == first_evt["seq"]
                assert evt["provider"] == "gemini"
                got_commentary = True
                break
        assert got_commentary is True
    finally:
        await sim.stop()
        hub.unsubscribe("demo", q)


@pytest.mark.asyncio
async def test_moderation_and_innings_three_highlights(tmp_path: Path) -> None:
    settings = make_test_settings(tmp_path, demo_overs_per_innings=1)
    db = Database(settings.database_path)
    await db.init()
    await seed_default_users(db, settings)
    await seed_matches(db, settings)

    ai = AIService(settings)
    ok_clean, _, _ = await ai.moderate_chat("What a glorious cover drive by Rohit!")
    assert ok_clean is True

    ok_abuse, cat, _ = await ai.moderate_chat("You are a fucking idiot!")
    assert ok_abuse is False
    assert cat == "abuse"

    # Generate G2 Innings Summary with 3 highlights
    for _ in range(6):
        await record_delivery(db, "demo", {"batsmanRuns": 2})

    summary = await ai.generate_and_store_innings_summary(
        db=db,
        match_id="demo",
        cycle=1,
        innings=1,
        batting_team="Mumbai Mavericks",
        score_str="12/0 (1.0 ov)",
    )
    assert len(summary["highlights"]) == 3
    detail = await get_match_detail(db, "demo")
    assert len(detail["inningsSummaries"]) == 1
    assert len(detail["inningsSummaries"][0]["highlights"]) == 3
