from __future__ import annotations

import json
import random
from typing import Any, Optional

from fastapi import HTTPException, status

from .auth import utc_now_iso
from .config import Settings
from .db import Database
from .models import BucketType

BUCKETS: tuple[BucketType, ...] = ("0-5", "6-10", "11+")

DEFAULT_ROSTERS: dict[str, dict[str, Any]] = {
    "Mumbai Mavericks": {
        "short": "MUM",
        "batters": [
            "Rohit Sen",
            "Yashasvi Nair",
            "Suryakumar Rao",
            "Tilak Verma",
            "Hardik Desai",
            "Rinku Patel",
            "Axar Iyer",
            "Shardul Kulkarni",
            "Kuldeep Joshi",
            "Jasprit Gill",
            "Mohammed Thakur",
        ],
        "bowlers": [
            "Jasprit Gill",
            "Mohammed Thakur",
            "Kuldeep Joshi",
            "Axar Iyer",
            "Hardik Desai",
        ],
    },
    "Bengaluru Blasters": {
        "short": "BLR",
        "batters": [
            "Virat Verma",
            "Devdutt Hegde",
            "Rajat Shetty",
            "Liam Menon",
            "Jitesh Bhat",
            "Krunal Gowda",
            "Washy Krishnan",
            "Harshal Kulkarni",
            "Yash Shastri",
            "Prasidh Kamath",
            "Arshdeep Sodhi",
        ],
        "bowlers": [
            "Arshdeep Sodhi",
            "Prasidh Kamath",
            "Harshal Kulkarni",
            "Yash Shastri",
            "Krunal Gowda",
        ],
    },
}

SHOWCASE_ROSTERS: dict[str, dict[str, Any]] = {
    "India A": {
        "short": "IND",
        "batters": [
            "Shubman Kapoor",
            "Abhishek Verma",
            "Sanju Menon",
            "Nitish Reddy",
            "Riyan Parag",
            "Dhruv Jurel",
            "Washington Sundar",
            "Ravi Bishnoi",
            "Mayank Yadav",
            "Mukesh Kumar",
            "Avesh Khan",
        ],
        "bowlers": ["Mayank Yadav", "Mukesh Kumar", "Ravi Bishnoi", "Avesh Khan", "Nitish Reddy"],
    },
    "Australia A": {
        "short": "AUS",
        "batters": [
            "Jake Fraser",
            "Matthew Short",
            "Josh Inglis",
            "Cooper Connolly",
            "Aaron Hardie",
            "Tim David",
            "Xavier Bartlett",
            "Sean Abbott",
            "Adam Zampa",
            "Spencer Johnson",
            "Nathan Ellis",
        ],
        "bowlers": ["Spencer Johnson", "Nathan Ellis", "Xavier Bartlett", "Adam Zampa", "Sean Abbott"],
    },
}


def bucket_for_runs(runs: int) -> BucketType:
    if runs <= 5:
        return "0-5"
    if runs <= 10:
        return "6-10"
    return "11+"


def score_prediction(predicted: BucketType, actual: BucketType) -> int:
    diff = abs(BUCKETS.index(predicted) - BUCKETS.index(actual))
    if diff == 0:
        return 10
    if diff == 1:
        return 3
    return 0


def initial_match_state() -> dict[str, Any]:
    return {
        "innings1": {
            "striker_idx": 0,
            "non_striker_idx": 1,
            "next_batter_idx": 2,
            "bowler_idx": 0,
            "current_over_bowled_by": None,
        },
        "innings2": {
            "striker_idx": 0,
            "non_striker_idx": 1,
            "next_batter_idx": 2,
            "bowler_idx": 0,
            "current_over_bowled_by": None,
        },
    }


def deterministic_ball_commentary(ball: dict[str, Any]) -> str:
    """One crisp grounded line generated solely from the single ball payload."""
    bowler = ball["bowler"]
    batsman = ball["batsman"]
    runs = int(ball["runs"])
    b_runs = int(ball["batsmanRuns"])
    extra_type = ball.get("extraType")
    wicket = bool(ball.get("wicket"))
    w_type = ball.get("wicketType") or "out"
    zone = ball.get("shotZone") or "mid-wicket"
    label = ball["ballLabel"]

    if wicket:
        return f"{label} {bowler} to {batsman}, OUT ({w_type})! Big breakthrough for {ball['bowlingTeam']}."
    if extra_type == "wide":
        return f"{label} {bowler} to {batsman}, wide down the leg side, {runs} extra run{'s' if runs != 1 else ''}."
    if extra_type == "noball":
        if b_runs >= 4:
            return f"{label} {bowler} oversteps! No-ball hammered through {zone} for {b_runs} ({runs} total)."
        return f"{label} {bowler} bowls a no-ball, {runs} run{'s' if runs != 1 else ''} added."
    if extra_type in ("bye", "legbye"):
        label_ex = "leg-bye" if extra_type == "legbye" else "bye"
        return f"{label} {bowler} to {batsman}, {runs} {label_ex}{'s' if runs != 1 else ''} stolen."
    if b_runs == 6:
        return f"{label} {bowler} to {batsman}, SIX! Launched cleanly over {zone}."
    if b_runs == 4:
        return f"{label} {bowler} to {batsman}, FOUR! Cracked away past {zone}."
    if b_runs == 0:
        return f"{label} {bowler} to {batsman}, dot ball, disciplined line and length."
    return f"{label} {bowler} to {batsman}, {b_runs} run{'s' if b_runs != 1 else ''} worked toward {zone}."


def _ball_row_to_dict(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "matchId": row["match_id"],
        "cycle": row["cycle"],
        "seq": row["seq"],
        "innings": row["innings"],
        "over": row["over_number"],
        "ballInOver": row["ball_in_over"],
        "ballLabel": row["ball_label"],
        "legalBall": bool(row["legal_ball"]),
        "runs": row["runs"],
        "batsmanRuns": row["batsman_runs"],
        "extras": row["extras"],
        "extraType": row["extra_type"],
        "wicket": bool(row["wicket"]),
        "wicketType": row["wicket_type"],
        "dismissedBatter": row["dismissed_batter"],
        "batsman": row["batsman"],
        "nonStriker": row["non_striker"],
        "bowler": row["bowler"],
        "battingTeam": row["batting_team"],
        "bowlingTeam": row["bowling_team"],
        "shotZone": row["shot_zone"],
        "totalRuns": row["total_runs"],
        "totalWickets": row["total_wickets"],
        "legalBalls": row["legal_balls_total"],
        "overs": row["overs_str"],
        "runRate": row["run_rate"],
        "commentary": row["commentary"],
        "commentaryProvider": row["commentary_provider"],
        "createdAt": row["created_at"],
    }


async def seed_matches(db: Database, settings: Settings) -> None:
    now = utc_now_iso()
    async with db.write_tx() as conn:
        cur = await conn.execute("SELECT id FROM matches WHERE id = 'demo'")
        if await cur.fetchone() is None:
            await conn.execute(
                """
                INSERT INTO matches (
                    id, title, team_a, team_b, team_a_short, team_b_short,
                    venue, format, max_overs, status, current_cycle, current_innings,
                    batting_team, bowling_team, target, result_text, latest_seq,
                    paused, rosters_json, state_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "demo",
                    "Krikbuzz Premier Blast · Live Demo",
                    "Mumbai Mavericks",
                    "Bengaluru Blasters",
                    "MUM",
                    "BLR",
                    "Wankhede Stadium, Mumbai",
                    f"T{settings.demo_overs_per_innings}",
                    settings.demo_overs_per_innings,
                    "live",
                    1,
                    1,
                    "Mumbai Mavericks",
                    "Bengaluru Blasters",
                    None,
                    None,
                    0,
                    0,
                    json.dumps(DEFAULT_ROSTERS),
                    json.dumps(initial_match_state()),
                    now,
                ),
            )

        cur2 = await conn.execute("SELECT id FROM matches WHERE id = 'ind-aus-t5'")
        if await cur2.fetchone() is None:
            await conn.execute(
                """
                INSERT INTO matches (
                    id, title, team_a, team_b, team_a_short, team_b_short,
                    venue, format, max_overs, status, current_cycle, current_innings,
                    batting_team, bowling_team, target, result_text, latest_seq,
                    paused, rosters_json, state_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "ind-aus-t5",
                    "India A vs Australia A · Emerging Series",
                    "India A",
                    "Australia A",
                    "IND",
                    "AUS",
                    "M. Chinnaswamy Stadium, Bengaluru",
                    "T5",
                    5,
                    "completed",
                    1,
                    2,
                    "Australia A",
                    "India A",
                    58,
                    "India A won by 6 runs",
                    0,
                    1,
                    json.dumps(SHOWCASE_ROSTERS),
                    json.dumps(initial_match_state()),
                    now,
                ),
            )

    # Seed a few historical balls for ind-aus-t5 showcase match if empty
    async with db.connect() as conn:
        c = await conn.execute("SELECT COUNT(*) AS cnt FROM balls WHERE match_id = 'ind-aus-t5'")
        row = await c.fetchone()
        need_seed = row["cnt"] == 0
    if need_seed:
        showcase_script = [
            # Innings 1 (India A: 57/2 in 5.0 overs -> target 58) - shortened to 1 over? No, full 5 overs!
            # Wait: let's keep ind-aus-t5 fast and realistic with 2 overs or mark max_overs=2
            {"batsmanRuns": 4, "shotZone": "covers"},
            {"batsmanRuns": 1, "shotZone": "mid-on"},
            {"batsmanRuns": 6, "shotZone": "deep mid-wicket"},
            {"batsmanRuns": 0, "wicket": True, "wicketType": "caught at slip", "shotZone": "slip"},
            {"batsmanRuns": 2, "shotZone": "square leg"},
            {"batsmanRuns": 4, "shotZone": "long-off"},
            {"batsmanRuns": 6, "shotZone": "straight"},
            {"batsmanRuns": 1, "shotZone": "third man"},
            {"batsmanRuns": 4, "shotZone": "fine leg"},
            {"batsmanRuns": 2, "shotZone": "deep point"},
            {"batsmanRuns": 1, "shotZone": "mid-off"},
            {"batsmanRuns": 4, "shotZone": "extra cover"},
            # Innings 2 (Australia A: 29/2 in 2.0 overs -> India A won by 6 runs)
            {"batsmanRuns": 4, "shotZone": "square leg"},
            {"batsmanRuns": 0, "wicket": True, "wicketType": "bowled", "shotZone": "stumps"},
            {"batsmanRuns": 6, "shotZone": "long-on"},
            {"batsmanRuns": 1, "shotZone": "mid-wicket"},
            {"batsmanRuns": 2, "shotZone": "covers"},
            {"batsmanRuns": 4, "shotZone": "mid-off"},
            {"batsmanRuns": 1, "shotZone": "fine leg"},
            {"batsmanRuns": 6, "shotZone": "deep square"},
            {"batsmanRuns": 0, "wicket": True, "wicketType": "caught at deep cover", "shotZone": "deep cover"},
            {"batsmanRuns": 1, "shotZone": "long-on"},
            {"batsmanRuns": 2, "shotZone": "mid-wicket"},
            {"batsmanRuns": 2, "shotZone": "deep extra cover"},
        ]
        async with db.write_tx() as conn:
            await conn.execute(
                "UPDATE matches SET max_overs = 2, status = 'live', current_innings = 1, batting_team = 'India A', bowling_team = 'Australia A', target = NULL, result_text = NULL WHERE id = 'ind-aus-t5'"
            )
        for spec in showcase_script:
            await record_delivery(db, "ind-aus-t5", spec)
        async with db.write_tx() as conn:
            await conn.execute(
                """
                INSERT OR IGNORE INTO innings_summaries (
                    match_id, cycle, innings, batting_team, score_str, headline, highlights_json, provider, created_at
                ) VALUES (?, 1, 1, 'India A', '35/1 (2.0 ov)', ?, ?, 'engine', ?)
                """,
                (
                    "ind-aus-t5",
                    "India A surge to 35/1 in a 2-over blitz",
                    json.dumps([
                        "Abhishek Verma and Shubman Kapoor launched three boundaries in the opening over.",
                        "Australia A struck back through Spencer Johnson's slip breakthrough.",
                        "A late burst of 18 runs in the final over pushed India A to 35/1.",
                    ]),
                    now,
                ),
            )
            await conn.execute(
                """
                INSERT OR IGNORE INTO innings_summaries (
                    match_id, cycle, innings, batting_team, score_str, headline, highlights_json, provider, created_at
                ) VALUES (?, 1, 2, 'Australia A', '29/2 (2.0 ov)', ?, ?, 'engine', ?)
                """,
                (
                    "ind-aus-t5",
                    "India A defend 35 in a 6-run thriller",
                    json.dumps([
                        "Mayank Yadav struck early with a clean bowled dismissal in over 1.",
                        "Josh Inglis and Jake Fraser kept the chase alive with two sixes.",
                        "India A squeezed the final three balls to seal a 6-run win.",
                    ]),
                    now,
                ),
            )


async def get_latest_seq(db: Database, match_id: str) -> int:
    async with db.connect() as conn:
        cur = await conn.execute("SELECT latest_seq FROM matches WHERE id = ?", (match_id,))
        row = await cur.fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found")
    return int(row["latest_seq"])


async def fetch_balls_since(db: Database, match_id: str, since: int) -> list[dict[str, Any]]:
    async with db.connect() as conn:
        cur = await conn.execute("SELECT id FROM matches WHERE id = ?", (match_id,))
        if await cur.fetchone() is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found")
        cur = await conn.execute(
            """
            SELECT * FROM balls
            WHERE match_id = ? AND seq > ?
            ORDER BY seq ASC
            """,
            (match_id, since),
        )
        rows = await cur.fetchall()
    return [_ball_row_to_dict(r) for r in rows]


async def update_ball_commentary(
    db: Database, match_id: str, seq: int, commentary: str, provider: str
) -> None:
    async with db.write_tx() as conn:
        await conn.execute(
            "UPDATE balls SET commentary = ?, commentary_provider = ? WHERE match_id = ? AND seq = ?",
            (commentary, provider, match_id, seq),
        )


async def reset_match_cycle(db: Database, match_id: str) -> dict[str, Any]:
    now = utc_now_iso()
    async with db.write_tx() as conn:
        cur = await conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,))
        match = await cur.fetchone()
        if match is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found")
        new_cycle = int(match["current_cycle"]) + 1
        # Alternate who bats first on each cycle for variety
        if new_cycle % 2 == 1:
            bat, bowl = match["team_a"], match["team_b"]
        else:
            bat, bowl = match["team_b"], match["team_a"]
        await conn.execute(
            """
            UPDATE matches
            SET status = 'live',
                current_cycle = ?,
                current_innings = 1,
                batting_team = ?,
                bowling_team = ?,
                target = NULL,
                result_text = NULL,
                state_json = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (new_cycle, bat, bowl, json.dumps(initial_match_state()), now, match_id),
        )
        latest_seq = int(match["latest_seq"])
        if new_cycle > 5:
            await conn.execute(
                "DELETE FROM balls WHERE match_id = ? AND cycle < ?",
                (match_id, new_cycle - 3),
            )
    return {
        "type": "match_reset",
        "matchId": match_id,
        "cycle": new_cycle,
        "seq": latest_seq,
        "battingTeam": bat,
        "bowlingTeam": bowl,
    }


async def set_match_paused(db: Database, match_id: str, paused: bool) -> dict[str, Any]:
    async with db.write_tx() as conn:
        cur = await conn.execute("SELECT id FROM matches WHERE id = ?", (match_id,))
        if await cur.fetchone() is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found")
        await conn.execute(
            "UPDATE matches SET paused = ?, updated_at = ? WHERE id = ?",
            (1 if paused else 0, utc_now_iso(), match_id),
        )
    return await get_match_detail(db, match_id)


async def record_delivery(
    db: Database,
    match_id: str,
    spec: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """
    Atomically record one cricket delivery, update scoreboard, score finished overs,
    handle innings/match transitions, and return event payloads for WS fan-out.
    """
    spec = spec or {}
    now = utc_now_iso()

    async with db.write_tx() as conn:
        cur = await conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,))
        match = await cur.fetchone()
        if match is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found")

        cycle = int(match["current_cycle"])
        if match["status"] == "completed":
            cycle += 1
            bat, bowl = (
                (match["team_a"], match["team_b"])
                if cycle % 2 == 1
                else (match["team_b"], match["team_a"])
            )
            state = initial_match_state()
            innings = 1
            batting_team = bat
            bowling_team = bowl
            target = None
            await conn.execute(
                """
                UPDATE matches
                SET status = 'live', current_cycle = ?, current_innings = 1,
                    batting_team = ?, bowling_team = ?, target = NULL, result_text = NULL,
                    state_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (cycle, batting_team, bowling_team, json.dumps(state), now, match_id),
            )
        else:
            innings = int(match["current_innings"])
            batting_team = match["batting_team"]
            bowling_team = match["bowling_team"]
            target = match["target"]
            state = json.loads(match["state_json"])

        rosters = json.loads(match["rosters_json"])
        max_overs = int(match["max_overs"])

        cur_stats = await conn.execute(
            """
            SELECT COALESCE(SUM(runs), 0) AS total_runs,
                   COALESCE(SUM(wicket), 0) AS total_wickets,
                   COALESCE(SUM(legal_ball), 0) AS legal_balls
            FROM balls
            WHERE match_id = ? AND cycle = ? AND innings = ?
            """,
            (match_id, cycle, innings),
        )
        stats_row = await cur_stats.fetchone()
        runs_before = int(stats_row["total_runs"])
        wickets_before = int(stats_row["total_wickets"])
        legal_before = int(stats_row["legal_balls"])

        inn_key = f"innings{innings}"
        inn_state = state[inn_key]
        batters = rosters[batting_team]["batters"]
        bowlers = rosters[bowling_team]["bowlers"]

        striker_idx = int(inn_state["striker_idx"])
        non_striker_idx = int(inn_state["non_striker_idx"])
        next_batter_idx = int(inn_state["next_batter_idx"])
        bowler_idx = int(inn_state["bowler_idx"])

        batsman = batters[min(striker_idx, len(batters) - 1)]
        non_striker = batters[min(non_striker_idx, len(batters) - 1)]
        bowler = bowlers[bowler_idx % len(bowlers)]

        # Resolve delivery outcome from spec or realistic cricket RNG
        extra_type = spec.get("extraType")
        wicket = bool(spec.get("wicket", False))
        wicket_type = spec.get("wicketType")
        shot_zone = spec.get("shotZone")

        has_override = any(
            spec.get(k) is not None for k in ("batsmanRuns", "runs", "extraType", "extras", "wicket")
        )
        if has_override:
            if "batsmanRuns" in spec and spec["batsmanRuns"] is not None:
                batsman_runs = int(spec["batsmanRuns"])
                extras = int(spec.get("extras") or (1 if extra_type in ("wide", "noball", "bye", "legbye") else 0))
                if extra_type in ("wide", "bye", "legbye"):
                    if extras == 0:
                        extras = max(1, batsman_runs)
                    batsman_runs = 0
            elif "runs" in spec and spec["runs"] is not None:
                req_runs = int(spec["runs"])
                if extra_type in ("wide", "bye", "legbye"):
                    batsman_runs = 0
                    extras = max(1, req_runs)
                elif extra_type == "noball":
                    extras = 1
                    batsman_runs = max(0, req_runs - 1)
                else:
                    batsman_runs = req_runs
                    extras = 0
            elif extra_type in ("wide", "noball", "bye", "legbye"):
                batsman_runs = 0
                extras = int(spec.get("extras") if spec.get("extras") is not None else 1)
            else:
                batsman_runs = 0
                extras = int(spec.get("extras") or 0)
        else:
            # Realistic delivery generation when no overrides specified
            roll = random.random()
            if roll < 0.055 and wickets_before < 9:
                extra_type = None
                batsman_runs = 0
                extras = 0
                wicket = True
                wicket_type = random.choice(
                    ["caught at mid-off", "bowled", "LBW", "caught behind", "caught at deep mid-wicket"]
                )
            elif roll < 0.095:
                extra_type = random.choice(["wide", "wide", "noball", "legbye"])
                wicket = False
                if extra_type == "wide":
                    batsman_runs = 0
                    extras = 1
                elif extra_type == "noball":
                    extras = 1
                    batsman_runs = random.choice([0, 1, 4])
                else:
                    batsman_runs = 0
                    extras = 1
            else:
                extra_type = None
                wicket = False
                batsman_runs = random.choices([0, 1, 2, 3, 4, 6], weights=[30, 32, 11, 2, 16, 9], k=1)[0]
                extras = 0

        if wicket and extra_type in ("wide",):
            # Keep normal wickets cleanly as legal deliveries unless specified
            extra_type = None
            extras = 0
        if wicket and not wicket_type:
            wicket_type = random.choice(["caught", "bowled", "LBW", "caught behind"])
        if not shot_zone:
            shot_zone = random.choice(
                ["cover", "mid-off", "mid-on", "mid-wicket", "square leg", "fine leg", "long-on", "long-off"]
            )

        legal_ball = 0 if extra_type in ("wide", "noball") else 1
        runs = batsman_runs + extras
        over_number = (legal_before // 6) + 1
        ball_in_over = (legal_before % 6) + 1

        suffix = ""
        if extra_type == "wide":
            suffix = "wd"
        elif extra_type == "noball":
            suffix = "nb"
        elif extra_type == "bye":
            suffix = "b"
        elif extra_type == "legbye":
            suffix = "lb"

        ball_label = f"{over_number - 1}.{ball_in_over}{suffix}"
        legal_after = legal_before + legal_ball
        total_runs = runs_before + runs
        total_wickets = wickets_before + (1 if wicket else 0)
        overs_str = f"{legal_after // 6}.{legal_after % 6}"
        run_rate = round((total_runs / legal_after) * 6, 2) if legal_after > 0 else 0.0
        seq = int(match["latest_seq"]) + 1
        dismissed_batter = batsman if wicket else None

        ball_payload: dict[str, Any] = {
            "matchId": match_id,
            "cycle": cycle,
            "seq": seq,
            "innings": innings,
            "over": over_number,
            "ballInOver": ball_in_over,
            "ballLabel": ball_label,
            "legalBall": bool(legal_ball),
            "runs": runs,
            "batsmanRuns": batsman_runs,
            "extras": extras,
            "extraType": extra_type,
            "wicket": wicket,
            "wicketType": wicket_type if wicket else None,
            "dismissedBatter": dismissed_batter,
            "batsman": batsman,
            "nonStriker": non_striker,
            "bowler": bowler,
            "battingTeam": batting_team,
            "bowlingTeam": bowling_team,
            "shotZone": shot_zone,
            "totalRuns": total_runs,
            "totalWickets": total_wickets,
            "legalBalls": legal_after,
            "overs": overs_str,
            "runRate": run_rate,
            "createdAt": now,
        }
        commentary = deterministic_ball_commentary(ball_payload)
        ball_payload["commentary"] = commentary
        ball_payload["commentaryProvider"] = "engine"

        cur_ins = await conn.execute(
            """
            INSERT INTO balls (
                match_id, cycle, seq, innings, over_number, ball_in_over, ball_label,
                legal_ball, runs, batsman_runs, extras, extra_type, wicket, wicket_type,
                dismissed_batter, batsman, non_striker, bowler, batting_team, bowling_team,
                shot_zone, total_runs, total_wickets, legal_balls_total, overs_str, run_rate,
                commentary, commentary_provider, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                match_id,
                cycle,
                seq,
                innings,
                over_number,
                ball_in_over,
                ball_label,
                legal_ball,
                runs,
                batsman_runs,
                extras,
                extra_type,
                1 if wicket else 0,
                wicket_type if wicket else None,
                dismissed_batter,
                batsman,
                non_striker,
                bowler,
                batting_team,
                bowling_team,
                shot_zone,
                total_runs,
                total_wickets,
                legal_after,
                overs_str,
                run_rate,
                commentary,
                "engine",
                now,
            ),
        )
        ball_payload["id"] = cur_ins.lastrowid

        # Rotate batters and bowlers in state_json
        if wicket and total_wickets < 10 and next_batter_idx < len(batters):
            striker_idx = next_batter_idx
            next_batter_idx += 1

        running_runs = batsman_runs + (extras if extra_type in ("bye", "legbye") else 0)
        if running_runs % 2 == 1:
            striker_idx, non_striker_idx = non_striker_idx, striker_idx

        over_completed = bool(legal_ball == 1 and legal_after % 6 == 0)
        if over_completed:
            striker_idx, non_striker_idx = non_striker_idx, striker_idx
            bowler_idx = (bowler_idx + 1) % len(bowlers)

        inn_state["striker_idx"] = striker_idx
        inn_state["non_striker_idx"] = non_striker_idx
        inn_state["next_batter_idx"] = next_batter_idx
        inn_state["bowler_idx"] = bowler_idx

        # Score predictions if over just completed
        scored_over_info: Optional[dict[str, Any]] = None
        if over_completed:
            cur_over = await conn.execute(
                """
                SELECT COALESCE(SUM(runs), 0) AS over_runs
                FROM balls
                WHERE match_id = ? AND cycle = ? AND innings = ? AND over_number = ?
                """,
                (match_id, cycle, innings, over_number),
            )
            over_runs = int((await cur_over.fetchone())["over_runs"])
            actual_bucket = bucket_for_runs(over_runs)
            cur_preds = await conn.execute(
                """
                SELECT id, user_id, bucket
                FROM predictions
                WHERE match_id = ? AND cycle = ? AND innings = ? AND over_number = ? AND status = 'pending'
                """,
                (match_id, cycle, innings, over_number),
            )
            pending_preds = await cur_preds.fetchall()
            for pred in pending_preds:
                pts = score_prediction(pred["bucket"], actual_bucket)
                await conn.execute(
                    """
                    UPDATE predictions
                    SET actual_runs = ?, actual_bucket = ?, points = ?, status = 'scored', scored_at = ?
                    WHERE id = ?
                    """,
                    (over_runs, actual_bucket, pts, now, pred["id"]),
                )
            scored_over_info = {
                "innings": innings,
                "over": over_number,
                "actualRuns": over_runs,
                "actualBucket": actual_bucket,
                "scoredCount": len(pending_preds),
            }

        # Check innings / match completion
        innings_ended = (
            total_wickets >= 10
            or legal_after >= max_overs * 6
            or (innings == 2 and target is not None and total_runs >= int(target))
        )

        ended_innings: Optional[int] = None
        match_completed = False
        new_status = "live"
        new_innings = innings
        new_batting_team = batting_team
        new_bowling_team = bowling_team
        new_target = target
        result_text = match["result_text"]

        if innings_ended:
            ended_innings = innings
            if innings == 1:
                new_target = total_runs + 1
                new_innings = 2
                new_batting_team = bowling_team
                new_bowling_team = batting_team
            else:
                new_status = "completed"
                match_completed = True
                target_val = int(target) if target is not None else total_runs + 1
                if total_runs >= target_val:
                    result_text = f"{batting_team} won by {10 - total_wickets} wickets"
                elif total_runs == target_val - 1:
                    result_text = "Match tied!"
                else:
                    result_text = f"{bowling_team} won by {(target_val - 1) - total_runs} runs"

        await conn.execute(
            """
            UPDATE matches
            SET status = ?, current_innings = ?, batting_team = ?, bowling_team = ?,
                target = ?, result_text = ?, latest_seq = ?, state_json = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                new_status,
                new_innings,
                new_batting_team,
                new_bowling_team,
                new_target,
                result_text,
                seq,
                json.dumps(state),
                now,
                match_id,
            ),
        )

    return {
        "ball": ball_payload,
        "overCompleted": over_completed,
        "scoredOver": scored_over_info,
        "endedInnings": ended_innings,
        "endedInningsCycle": cycle,
        "endedInningsTeam": batting_team,
        "endedInningsScore": f"{total_runs}/{total_wickets} ({overs_str} ov)",
        "matchCompleted": match_completed,
        "resultText": result_text,
    }


async def submit_prediction(
    db: Database,
    match_id: str,
    user_id: int,
    innings: int,
    over: int,
    bucket: BucketType,
) -> dict[str, Any]:
    now = utc_now_iso()
    async with db.write_tx() as conn:
        cur = await conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,))
        match = await cur.fetchone()
        if match is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found")

        max_overs = int(match["max_overs"])
        if over < 1 or over > max_overs:
            raise HTTPException(
                status_code=422,
                detail=f"Over must be between 1 and {max_overs}",
            )

        if match["status"] == "completed":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Match has already completed; predictions are locked",
            )

        current_innings = int(match["current_innings"])
        cycle = int(match["current_cycle"])

        if innings < current_innings:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Innings {innings} has already ended; predictions are locked",
            )

        if innings == current_innings:
            started_cur = await conn.execute(
                """
                SELECT 1 FROM balls
                WHERE match_id = ? AND cycle = ? AND innings = ? AND over_number = ?
                LIMIT 1
                """,
                (match_id, cycle, innings, over),
            )
            if await started_cur.fetchone() is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Over {over} has already started; predictions are locked",
                )

        dup_cur = await conn.execute(
            """
            SELECT id FROM predictions
            WHERE match_id = ? AND cycle = ? AND user_id = ? AND innings = ? AND over_number = ?
            """,
            (match_id, cycle, user_id, innings, over),
        )
        if await dup_cur.fetchone() is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="You have already submitted a prediction for this over",
            )

        cur_ins = await conn.execute(
            """
            INSERT INTO predictions (
                match_id, cycle, user_id, innings, over_number, bucket, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (match_id, cycle, user_id, innings, over, bucket, now),
        )
        return {
            "id": cur_ins.lastrowid,
            "matchId": match_id,
            "cycle": cycle,
            "userId": user_id,
            "innings": innings,
            "over": over,
            "bucket": bucket,
            "status": "pending",
            "points": None,
            "createdAt": now,
        }


async def get_user_predictions(db: Database, match_id: str, user_id: int) -> list[dict[str, Any]]:
    async with db.connect() as conn:
        cur = await conn.execute("SELECT current_cycle FROM matches WHERE id = ?", (match_id,))
        match = await cur.fetchone()
        if match is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found")
        cur = await conn.execute(
            """
            SELECT id, innings, over_number, bucket, actual_runs, actual_bucket, points, status, created_at, scored_at
            FROM predictions
            WHERE match_id = ? AND cycle = ? AND user_id = ?
            ORDER BY innings DESC, over_number DESC
            """,
            (match_id, match["current_cycle"], user_id),
        )
        rows = await cur.fetchall()
    return [
        {
            "id": r["id"],
            "innings": r["innings"],
            "over": r["over_number"],
            "bucket": r["bucket"],
            "actualRuns": r["actual_runs"],
            "actualBucket": r["actual_bucket"],
            "points": r["points"],
            "status": r["status"],
            "createdAt": r["created_at"],
            "scoredAt": r["scored_at"],
        }
        for r in rows
    ]


async def get_leaderboard(db: Database, match_id: str) -> list[dict[str, Any]]:
    async with db.connect() as conn:
        cur = await conn.execute("SELECT current_cycle FROM matches WHERE id = ?", (match_id,))
        match = await cur.fetchone()
        if match is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found")
        cur = await conn.execute(
            """
            SELECT
                u.id AS user_id,
                u.name AS name,
                COALESCE(SUM(CASE WHEN p.status = 'scored' THEN p.points ELSE 0 END), 0) AS points,
                COUNT(p.id) AS predictions_count,
                COALESCE(SUM(CASE WHEN p.status = 'scored' AND p.points = 10 THEN 1 ELSE 0 END), 0) AS exact_hits,
                COALESCE(SUM(CASE WHEN p.status = 'scored' AND p.points = 3 THEN 1 ELSE 0 END), 0) AS close_hits
            FROM predictions p
            JOIN users u ON u.id = p.user_id
            WHERE p.match_id = ? AND p.cycle = ?
            GROUP BY u.id, u.name
            ORDER BY points DESC, exact_hits DESC, predictions_count ASC, u.id ASC
            LIMIT 50
            """,
            (match_id, match["current_cycle"]),
        )
        rows = await cur.fetchall()
    return [
        {
            "rank": idx + 1,
            "userId": r["user_id"],
            "name": r["name"],
            "points": int(r["points"]),
            "predictionsCount": int(r["predictions_count"]),
            "exactHits": int(r["exact_hits"]),
            "closeHits": int(r["close_hits"]),
        }
        for idx, r in enumerate(rows)
    ]


def _compute_innings_card(balls: list[Any], batting_team: str, bowling_team: str) -> dict[str, Any]:
    bat_order: list[str] = []
    bat_stats: dict[str, dict[str, Any]] = {}
    bowl_order: list[str] = []
    bowl_stats: dict[str, dict[str, Any]] = {}
    over_map: dict[int, dict[str, Any]] = {}
    fow: list[dict[str, Any]] = []
    extras = {"total": 0, "wide": 0, "noball": 0, "bye": 0, "legbye": 0}

    total_runs = 0
    total_wickets = 0
    legal_balls = 0

    for b in balls:
        batter = b["batsman"]
        non_striker = b["non_striker"]
        bowler = b["bowler"]
        for name in (batter, non_striker):
            if name not in bat_stats:
                bat_order.append(name)
                bat_stats[name] = {
                    "player": name,
                    "team": batting_team,
                    "runs": 0,
                    "balls": 0,
                    "fours": 0,
                    "sixes": 0,
                    "out": False,
                    "dismissal": "not out",
                    "strikeRate": 0.0,
                }
        if bowler not in bowl_stats:
            bowl_order.append(bowler)
            bowl_stats[bowler] = {
                "player": bowler,
                "team": bowling_team,
                "legalBalls": 0,
                "overs": "0.0",
                "runsConceded": 0,
                "wickets": 0,
                "wides": 0,
                "noballs": 0,
                "economy": 0.0,
            }

        runs = int(b["runs"])
        b_runs = int(b["batsman_runs"])
        ex = int(b["extras"])
        ex_type = b["extra_type"]
        legal = bool(b["legal_ball"])
        wicket = bool(b["wicket"])

        total_runs += runs
        if legal:
            legal_balls += 1

        bs = bat_stats[batter]
        bs["runs"] += b_runs
        if legal or ex_type == "noball":
            bs["balls"] += 1
        if b_runs == 4:
            bs["fours"] += 1
        elif b_runs == 6:
            bs["sixes"] += 1

        bw = bowl_stats[bowler]
        if legal:
            bw["legalBalls"] += 1
        if ex_type not in ("bye", "legbye"):
            bw["runsConceded"] += runs
        if ex_type == "wide":
            bw["wides"] += 1
        elif ex_type == "noball":
            bw["noballs"] += 1

        if ex > 0:
            extras["total"] += ex
            if ex_type in extras:
                extras[ex_type] += ex

        if wicket:
            total_wickets += 1
            bw["wickets"] += 1
            dismissed_name = b["dismissed_batter"] or batter
            if dismissed_name in bat_stats:
                bat_stats[dismissed_name]["out"] = True
                bat_stats[dismissed_name]["dismissal"] = f"{b['wicket_type'] or 'out'} b {bowler}"
            fow.append(
                {
                    "wicket": total_wickets,
                    "runs": total_runs,
                    "overs": b["overs_str"],
                    "batter": dismissed_name,
                    "bowler": bowler,
                }
            )

        ov = int(b["over_number"])
        if ov not in over_map:
            over_map[ov] = {"over": ov, "runs": 0, "wickets": 0, "legalBalls": 0}
        over_map[ov]["runs"] += runs
        if wicket:
            over_map[ov]["wickets"] += 1
        if legal:
            over_map[ov]["legalBalls"] += 1

    bat_list = []
    for name in bat_order:
        st = bat_stats[name]
        st["strikeRate"] = round((st["runs"] / st["balls"]) * 100, 1) if st["balls"] > 0 else 0.0
        bat_list.append(st)

    bowl_list = []
    for name in bowl_order:
        st = bowl_stats[name]
        lb = st["legalBalls"]
        st["overs"] = f"{lb // 6}.{lb % 6}"
        st["economy"] = round((st["runsConceded"] / lb) * 6, 2) if lb > 0 else 0.0
        bowl_list.append(st)

    overs_str = f"{legal_balls // 6}.{legal_balls % 6}"
    run_rate = round((total_runs / legal_balls) * 6, 2) if legal_balls > 0 else 0.0

    return {
        "battingTeam": batting_team,
        "bowlingTeam": bowling_team,
        "runs": total_runs,
        "wickets": total_wickets,
        "legalBalls": legal_balls,
        "overs": overs_str,
        "runRate": run_rate,
        "extras": extras,
        "batting": bat_list,
        "bowling": bowl_list,
        "oversBreakdown": [over_map[k] for k in sorted(over_map)],
        "fallOfWickets": fow,
    }


async def list_matches(db: Database) -> list[dict[str, Any]]:
    async with db.connect() as conn:
        cur = await conn.execute(
            """
            SELECT * FROM matches
            ORDER BY CASE WHEN id = 'demo' THEN 0 ELSE 1 END, id ASC
            """
        )
        matches = await cur.fetchall()

    results = []
    for m in matches:
        detail = await get_match_summary_row(db, m)
        results.append(detail)
    return results


async def get_match_summary_row(db: Database, m: Any) -> dict[str, Any]:
    async with db.connect() as conn:
        cur = await conn.execute(
            """
            SELECT innings,
                   COALESCE(SUM(runs), 0) AS runs,
                   COALESCE(SUM(wicket), 0) AS wickets,
                   COALESCE(SUM(legal_ball), 0) AS legal_balls
            FROM balls
            WHERE match_id = ? AND cycle = ?
            GROUP BY innings
            """,
            (m["id"], m["current_cycle"]),
        )
        inn_rows = {int(r["innings"]): r for r in await cur.fetchall()}

    curr_inn = int(m["current_innings"])
    curr = inn_rows.get(curr_inn)
    runs = int(curr["runs"]) if curr else 0
    wickets = int(curr["wickets"]) if curr else 0
    legal_balls = int(curr["legal_balls"]) if curr else 0
    overs = f"{legal_balls // 6}.{legal_balls % 6}"
    rr = round((runs / legal_balls) * 6, 2) if legal_balls > 0 else 0.0

    # Determine started & next open over
    async with db.connect() as conn:
        cur_ov = await conn.execute(
            """
            SELECT COALESCE(MAX(over_number), 0) AS max_started_over
            FROM balls
            WHERE match_id = ? AND cycle = ? AND innings = ?
            """,
            (m["id"], m["current_cycle"], curr_inn),
        )
        max_started_over = int((await cur_ov.fetchone())["max_started_over"])
    completed_overs = legal_balls // 6
    # Over currently open for prediction: if max_started_over == completed_overs, next over hasn't bowled a ball yet
    next_open_over = max_started_over + 1
    if next_open_over > int(m["max_overs"]):
        next_open_over = None

    inn1 = inn_rows.get(1)
    inn2 = inn_rows.get(2)
    return {
        "id": m["id"],
        "title": m["title"],
        "teamA": m["team_a"],
        "teamB": m["team_b"],
        "teamAShort": m["team_a_short"],
        "teamBShort": m["team_b_short"],
        "venue": m["venue"],
        "format": m["format"],
        "maxOvers": int(m["max_overs"]),
        "status": m["status"],
        "paused": bool(m["paused"]),
        "cycle": int(m["current_cycle"]),
        "currentInnings": curr_inn,
        "battingTeam": m["batting_team"],
        "bowlingTeam": m["bowling_team"],
        "target": m["target"],
        "resultText": m["result_text"],
        "latestSeq": int(m["latest_seq"]),
        "score": {
            "runs": runs,
            "wickets": wickets,
            "overs": overs,
            "legalBalls": legal_balls,
            "runRate": rr,
            "completedOvers": completed_overs,
            "startedOver": max_started_over,
            "nextOpenOver": next_open_over,
        },
        "innings1Score": (
            f"{inn1['runs']}/{inn1['wickets']} ({inn1['legal_balls'] // 6}.{inn1['legal_balls'] % 6})"
            if inn1
            else None
        ),
        "innings2Score": (
            f"{inn2['runs']}/{inn2['wickets']} ({inn2['legal_balls'] // 6}.{inn2['legal_balls'] % 6})"
            if inn2
            else None
        ),
        "updatedAt": m["updated_at"],
    }


async def get_match_detail(db: Database, match_id: str) -> dict[str, Any]:
    async with db.connect() as conn:
        cur = await conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,))
        m = await cur.fetchone()
        if m is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found")

        summary = await get_match_summary_row(db, m)
        cur_balls = await conn.execute(
            """
            SELECT * FROM balls
            WHERE match_id = ? AND cycle = ?
            ORDER BY seq ASC
            """,
            (match_id, m["current_cycle"]),
        )
        all_balls = await cur_balls.fetchall()

        cur_sums = await conn.execute(
            """
            SELECT innings, batting_team, score_str, headline, highlights_json, provider, created_at
            FROM innings_summaries
            WHERE match_id = ? AND cycle = ?
            ORDER BY innings ASC
            """,
            (match_id, m["current_cycle"]),
        )
        summaries = [
            {
                "innings": r["innings"],
                "battingTeam": r["batting_team"],
                "score": r["score_str"],
                "headline": r["headline"],
                "highlights": json.loads(r["highlights_json"]),
                "provider": r["provider"],
                "createdAt": r["created_at"],
            }
            for r in await cur_sums.fetchall()
        ]

    state = json.loads(m["state_json"])
    rosters = json.loads(m["rosters_json"])

    # Determine teams for innings 1 and innings 2 cleanly
    if int(m["current_innings"]) == 1:
        inn1_bat, inn1_bowl = m["batting_team"], m["bowling_team"]
        inn2_bat, inn2_bowl = m["bowling_team"], m["batting_team"]
    else:
        inn2_bat, inn2_bowl = m["batting_team"], m["bowling_team"]
        inn1_bat, inn1_bowl = m["bowling_team"], m["batting_team"]

    inn1_balls = [b for b in all_balls if b["innings"] == 1]
    inn2_balls = [b for b in all_balls if b["innings"] == 2]

    innings_cards = [
        {"innings": 1, **_compute_innings_card(inn1_balls, inn1_bat, inn1_bowl)},
    ]
    if int(m["current_innings"]) == 2 or inn2_balls:
        innings_cards.append({"innings": 2, **_compute_innings_card(inn2_balls, inn2_bat, inn2_bowl)})

    # Active batters & bowler from current state
    curr_key = f"innings{m['current_innings']}"
    curr_state = state[curr_key]
    bat_roster = rosters[m["batting_team"]]["batters"]
    bowl_roster = rosters[m["bowling_team"]]["bowlers"]
    striker_name = bat_roster[min(curr_state["striker_idx"], len(bat_roster) - 1)]
    non_striker_name = bat_roster[min(curr_state["non_striker_idx"], len(bat_roster) - 1)]
    bowler_name = bowl_roster[curr_state["bowler_idx"] % len(bowl_roster)]

    # Chase info
    chase = None
    if int(m["current_innings"]) == 2 and m["target"] is not None:
        target_val = int(m["target"])
        sc = summary["score"]
        runs_needed = max(0, target_val - sc["runs"])
        balls_remaining = max(0, int(m["max_overs"]) * 6 - sc["legalBalls"])
        req_rr = round((runs_needed / balls_remaining) * 6, 2) if balls_remaining > 0 else (0.0 if runs_needed == 0 else 99.9)
        chase = {
            "target": target_val,
            "runsNeeded": runs_needed,
            "ballsRemaining": balls_remaining,
            "requiredRunRate": req_rr,
        }

    summary["activePlayers"] = {
        "striker": striker_name,
        "nonStriker": non_striker_name,
        "bowler": bowler_name,
    }
    summary["chase"] = chase
    summary["inningsCards"] = innings_cards
    summary["inningsSummaries"] = summaries
    summary["recentBalls"] = [_ball_row_to_dict(b) for b in all_balls[-18:]]
    return summary
