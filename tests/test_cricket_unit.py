from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException

from app.auth import seed_default_users
from app.cricket import (
    bucket_for_runs,
    get_leaderboard,
    get_match_detail,
    record_delivery,
    score_prediction,
    seed_matches,
    submit_prediction,
)
from app.db import Database
from tests.conftest import make_test_settings


@pytest.mark.asyncio
async def test_cricket_scoring_legal_balls_and_extras(tmp_path: Path) -> None:
    settings = make_test_settings(tmp_path, demo_overs_per_innings=2)
    db = Database(settings.database_path)
    await db.init()
    await seed_default_users(db, settings)
    await seed_matches(db, settings)

    # 1. Legal 4
    r1 = await record_delivery(db, "demo", {"batsmanRuns": 4})
    assert r1["ball"]["seq"] == 1
    assert r1["ball"]["overs"] == "0.1"
    assert r1["ball"]["legalBalls"] == 1
    assert r1["ball"]["totalRuns"] == 4

    # 2. Wide (does NOT increment legalBalls or overs)
    r2 = await record_delivery(db, "demo", {"extraType": "wide", "extras": 1})
    assert r2["ball"]["seq"] == 2
    assert r2["ball"]["legalBall"] is False
    assert r2["ball"]["overs"] == "0.1"
    assert r2["ball"]["totalRuns"] == 5

    # 3. No-ball + 6 (7 total runs, legalBalls still 1)
    r3 = await record_delivery(db, "demo", {"extraType": "noball", "batsmanRuns": 6, "extras": 1})
    assert r3["ball"]["seq"] == 3
    assert r3["ball"]["legalBall"] is False
    assert r3["ball"]["runs"] == 7
    assert r3["ball"]["totalRuns"] == 12
    assert r3["ball"]["overs"] == "0.1"

    # 4..8. Complete remaining 5 legal balls of Over 1
    for _ in range(5):
        last = await record_delivery(db, "demo", {"batsmanRuns": 1})

    assert last["ball"]["overs"] == "1.0"
    assert last["ball"]["legalBalls"] == 6
    assert last["ball"]["totalRuns"] == 17
    # Run rate = 17 / 6 * 6 = 17.0
    assert last["ball"]["runRate"] == 17.0
    assert last["overCompleted"] is True


@pytest.mark.asyncio
async def test_prediction_bucket_scoring_and_locking(tmp_path: Path) -> None:
    assert bucket_for_runs(0) == "0-5"
    assert bucket_for_runs(5) == "0-5"
    assert bucket_for_runs(6) == "6-10"
    assert bucket_for_runs(10) == "6-10"
    assert bucket_for_runs(11) == "11+"

    assert score_prediction("6-10", "6-10") == 10
    assert score_prediction("0-5", "6-10") == 3
    assert score_prediction("11+", "6-10") == 3
    assert score_prediction("0-5", "11+") == 0

    settings = make_test_settings(tmp_path, demo_overs_per_innings=3)
    db = Database(settings.database_path)
    await db.init()
    await seed_default_users(db, settings)
    await seed_matches(db, settings)

    # Create 2 fans
    async with db.connect() as conn:
        fan_row = await (await conn.execute("SELECT id FROM users WHERE email = ?", (settings.demo_fan_email,))).fetchone()
        admin_row = await (await conn.execute("SELECT id FROM users WHERE email = ?", (settings.admin_email,))).fetchone()
    fan_id = int(fan_row["id"])
    admin_id = int(admin_row["id"])

    # Submit Over 1 predictions before ball 1
    await submit_prediction(db, "demo", fan_id, 1, 1, "6-10")
    await submit_prediction(db, "demo", admin_id, 1, 1, "11+")

    # Double prediction by same fan for same over must fail (409)
    with pytest.raises(HTTPException) as dup_exc:
        await submit_prediction(db, "demo", fan_id, 1, 1, "0-5")
    assert dup_exc.value.status_code == 409

    # Start Over 1 with 1 ball -> Over 1 is now LOCKED
    await record_delivery(db, "demo", {"batsmanRuns": 1})
    with pytest.raises(HTTPException) as lock_exc:
        await submit_prediction(db, "demo", fan_id, 1, 1, "6-10")
    assert lock_exc.value.status_code == 409

    # Over 2 is still open!
    await submit_prediction(db, "demo", fan_id, 1, 2, "0-5")

    # Finish Over 1 with 5 more balls of 1 run -> Over 1 total = 6 runs ("6-10")
    for _ in range(5):
        await record_delivery(db, "demo", {"batsmanRuns": 1})

    lb = await get_leaderboard(db, "demo")
    scores_by_uid = {row["userId"]: row["points"] for row in lb}
    assert scores_by_uid[fan_id] == 10  # Exact match 6-10
    assert scores_by_uid[admin_id] == 3  # Adjacent match 11+ vs 6-10


@pytest.mark.asyncio
async def test_innings_transition_and_match_completion(tmp_path: Path) -> None:
    settings = make_test_settings(tmp_path, demo_overs_per_innings=1)
    db = Database(settings.database_path)
    await db.init()
    await seed_default_users(db, settings)
    await seed_matches(db, settings)

    # Complete 1-over innings 1 with 12 runs -> target 13
    for _ in range(6):
        res = await record_delivery(db, "demo", {"batsmanRuns": 2})
    assert res["endedInnings"] == 1

    detail = await get_match_detail(db, "demo")
    assert detail["currentInnings"] == 2
    assert detail["target"] == 13

    # Chase down 13 in 3 balls (6 + 6 + 1)
    await record_delivery(db, "demo", {"batsmanRuns": 6})
    await record_delivery(db, "demo", {"batsmanRuns": 6})
    fin = await record_delivery(db, "demo", {"batsmanRuns": 1})
    assert fin["endedInnings"] == 2
    assert fin["matchCompleted"] is True
    assert "won by 10 wickets" in (fin["resultText"] or "")
