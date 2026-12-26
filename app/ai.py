from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Optional

from google import genai
from pydantic import BaseModel, Field

from .auth import utc_now_iso
from .config import Settings
from .cricket import deterministic_ball_commentary, get_leaderboard, get_match_detail
from .db import Database

logger = logging.getLogger("krikbuzz.ai")


class ModerationSchema(BaseModel):
    allowed: bool
    category: str = Field(description="clean | harassment | hate_speech | profanity | threat | spam")
    reason: str


class InningsSummarySchema(BaseModel):
    headline: str
    highlights: list[str] = Field(min_length=3, max_length=3)


class AskMatchSchema(BaseModel):
    supported: bool
    answer: str
    refusal_reason: Optional[str] = None


# Fast deterministic abuse filter catching slurs, severe profanity, threats, and spam
_ABUSIVE_PATTERNS = [
    re.compile(r"\b(?:mother)?f+[\W_]*u+[\W_]*c+[\W_]*k+\w*", re.I),
    re.compile(r"\b(?:bull|dip|horse)?s+[\W_]*h+[\W_]*i+[\W_]*t+\w*", re.I),
    re.compile(r"\b(?:dumb|jack)?a+[\W_]*s+[\W_]*s+(?:h+[\W_]*o+[\W_]*l+[\W_]*e+\w*)?\b", re.I),
    re.compile(r"\b(b+[\W_]*i+[\W_]*t+[\W_]*c+[\W_]*h+\w*|b+[\W_]*a+[\W_]*s+[\W_]*t+[\W_]*a+[\W_]*r+[\W_]*d+\w*|c+[\W_]*u+[\W_]*n+[\W_]*t+\w*|w+[\W_]*h+[\W_]*o+[\W_]*r+[\W_]*e+|s+[\W_]*l+[\W_]*u+[\W_]*t+|d+[\W_]*i+[\W_]*c+[\W_]*k+\w*|p+[\W_]*u+[\W_]*s+[\W_]*s+[\W_]*y+|r+[\W_]*e+[\W_]*t+[\W_]*a+[\W_]*r+[\W_]*d+\w*|f+[\W_]*a+[\W_]*g+[\W_]*g*[\W_]*o*[\W_]*t*|n+[\W_]*i+[\W_]*g+[\W_]*g+[\W_]*[ae]+[\W_]*r*\w*|scumbag\w*|moron\w*|idiot\w*)\b", re.I),
    re.compile(r"\b(chutiya\w*|madarchod\w*|bhenchod\w*|bhosdike\w*|harami\w*|kamina\w*|randi\w*|gaandu\w*)\b", re.I),
    re.compile(r"\b(kill\s+yourself|kys|go\s+die|i\s+will\s+kill\s+you|bomb\s+the\s+stadium|shoot\s+the\s+players)\b", re.I),
    re.compile(r"(free\s+crypto|telegram\.me|t\.me/|whatsapp\s+me\s+for\s+fixing|match\s+fixing\s+tips)", re.I),
]


def _extract_numeric_tokens(text: str) -> set[str]:
    return set(re.findall(r"\b\d+(?:\.\d+)?\b", text))


def _collect_allowed_numbers(obj: Any, out: Optional[set[str]] = None) -> set[str]:
    if out is None:
        out = set()
    if isinstance(obj, bool):
        return out
    if isinstance(obj, (int, float)):
        out.add(str(int(obj)) if float(obj).is_integer() else str(obj))
        out.add(str(obj))
        if isinstance(obj, float):
            out.add(f"{obj:.1f}")
            out.add(f"{obj:.2f}")
    elif isinstance(obj, str):
        for tok in _extract_numeric_tokens(obj):
            out.add(tok)
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_allowed_numbers(v, out)
    elif isinstance(obj, list):
        for item in obj:
            _collect_allowed_numbers(item, out)
    return out


def verify_numeric_grounding(answer: str, facts: Any) -> bool:
    """Reject any AI output containing numeric values absent from the stored match facts."""
    allowed = _collect_allowed_numbers(facts)
    # Also allow basic structural numbers 0, 1, 2 (e.g., "1st innings", "0 wickets", "2 teams")
    allowed.update({"0", "1", "2"})
    found = _extract_numeric_tokens(answer)
    return found.issubset(allowed)


class AIService:
    """Grounded AI service using Google Gemini Interactions API with deterministic fallbacks."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.has_key = bool(settings.gemini_api_key)
        self._client: Optional[genai.Client] = None
        if self.has_key:
            try:
                self._client = genai.Client(api_key=settings.gemini_api_key)
            except Exception as exc:
                logger.warning("Failed to initialize Gemini client; using grounded fallback: %s", exc)
                self._client = None
                self.has_key = False

    @property
    def provider_name(self) -> str:
        return "gemini" if self._client is not None else "grounded-engine"

    async def moderate_chat(self, text: str) -> tuple[bool, str, str]:
        """Return (allowed, category, reason)."""
        for pat in _ABUSIVE_PATTERNS:
            if pat.search(text):
                return False, "abuse", "Abusive, hateful, or harmful language is not allowed in fan chat."

        if self._client is None:
            return True, "clean", "Passed safety check"

        try:
            interaction = await asyncio.wait_for(
                self._client.aio.interactions.create(
                    model=self.settings.gemini_moderation_model,
                    system_instruction=(
                        "You are a live sports chat moderator. Block hate speech, slurs, profanity, "
                        "personal abuse, harassment, threats, sexual harassment, or betting/scam spam. "
                        "Allow passionate sports banter, team rivalry, and cricket criticism that is not abusive."
                    ),
                    input=f"Evaluate this fan chat message:\n{text}",
                    store=False,
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": ModerationSchema.model_json_schema(),
                    },
                ),
                timeout=3.5,
            )
            parsed = ModerationSchema.model_validate_json(interaction.output_text or "{}")
            return parsed.allowed, parsed.category, parsed.reason
        except Exception as exc:
            logger.warning("Gemini moderation fallback triggered: %s", exc)
            return True, "clean", "Passed fallback safety check"

    async def generate_ball_commentary(self, ball: dict[str, Any]) -> tuple[str, str]:
        """
        Generate ONE line of commentary solely from the single ball's structured data.
        Runs asynchronously after live ball broadcast so it never blocks the live feed.
        """
        fallback = deterministic_ball_commentary(ball)
        if self._client is None:
            return fallback, "engine"

        # Strictly isolate only this single ball's facts — NO career stats or match history
        single_ball_facts = {
            "ball": ball["ballLabel"],
            "innings": ball["innings"],
            "over": ball["over"],
            "ballInOver": ball["ballInOver"],
            "batsman": ball["batsman"],
            "bowler": ball["bowler"],
            "battingTeam": ball["battingTeam"],
            "bowlingTeam": ball["bowlingTeam"],
            "runs": ball["runs"],
            "batsmanRuns": ball["batsmanRuns"],
            "extras": ball["extras"],
            "extraType": ball.get("extraType"),
            "wicket": ball["wicket"],
            "wicketType": ball.get("wicketType"),
            "shotZone": ball.get("shotZone"),
        }
        try:
            interaction = await asyncio.wait_for(
                self._client.aio.interactions.create(
                    model=self.settings.gemini_commentary_model,
                    system_instruction=(
                        "You are a crisp cricket commentator. Write EXACTLY ONE vivid sentence (max 150 chars) "
                        "describing ONLY the single ball JSON provided. Do NOT mention career stats, match totals, "
                        "weather, speeds, or any number not in the JSON."
                    ),
                    input=f"Ball JSON:\n{json.dumps(single_ball_facts)}",
                    store=False,
                ),
                timeout=4.0,
            )
            line = " ".join((interaction.output_text or "").strip().splitlines()).strip()
            if not line or len(line) > 200:
                return fallback, "engine"
            if not verify_numeric_grounding(line, single_ball_facts):
                logger.warning("Rejected AI commentary with ungrounded numbers: %s", line)
                return fallback, "engine"
            return line, "gemini"
        except Exception as exc:
            logger.debug("Gemini ball commentary fallback: %s", exc)
            return fallback, "engine"

    async def build_match_facts(self, db: Database, match_id: str) -> dict[str, Any]:
        detail = await get_match_detail(db, match_id)
        leaderboard = await get_leaderboard(db, match_id)
        all_batters: list[dict[str, Any]] = []
        all_bowlers: list[dict[str, Any]] = []
        total_fours = 0
        total_sixes = 0
        total_dots = 0
        for card in detail["inningsCards"]:
            for b in card["batting"]:
                all_batters.append({"innings": card["innings"], **b})
                total_fours += int(b["fours"])
                total_sixes += int(b["sixes"])
            for bw in card["bowling"]:
                all_bowlers.append({"innings": card["innings"], **bw})

        for ball in detail.get("recentBalls", []):
            if ball["runs"] == 0 and ball["legalBall"] and not ball["wicket"]:
                total_dots += 1

        # Also query exact totals of 4s/6s/balls in current cycle
        async with db.connect() as conn:
            cur = await conn.execute(
                """
                SELECT COUNT(*) AS deliveries,
                       COALESCE(SUM(CASE WHEN batsman_runs = 4 THEN 1 ELSE 0 END), 0) AS fours,
                       COALESCE(SUM(CASE WHEN batsman_runs = 6 THEN 1 ELSE 0 END), 0) AS sixes,
                       COALESCE(SUM(CASE WHEN runs = 0 AND legal_ball = 1 THEN 1 ELSE 0 END), 0) AS dots
                FROM balls
                WHERE match_id = ? AND cycle = ?
                """,
                (match_id, detail["cycle"]),
            )
            agg = await cur.fetchone()

        return {
            "matchId": detail["id"],
            "title": detail["title"],
            "teamA": detail["teamA"],
            "teamB": detail["teamB"],
            "venue": detail["venue"],
            "format": detail["format"],
            "maxOvers": detail["maxOvers"],
            "status": detail["status"],
            "cycle": detail["cycle"],
            "currentInnings": detail["currentInnings"],
            "battingTeam": detail["battingTeam"],
            "bowlingTeam": detail["bowlingTeam"],
            "score": detail["score"],
            "innings1Score": detail["innings1Score"],
            "innings2Score": detail["innings2Score"],
            "target": detail["target"],
            "resultText": detail["resultText"],
            "chase": detail["chase"],
            "activePlayers": detail["activePlayers"],
            "inningsCards": detail["inningsCards"],
            "allBatters": all_batters,
            "allBowlers": all_bowlers,
            "matchAggregates": {
                "deliveries": int(agg["deliveries"]),
                "fours": int(agg["fours"]),
                "sixes": int(agg["sixes"]),
                "dotBalls": int(agg["dots"]),
            },
            "recentBalls": detail["recentBalls"][-8:],
            "inningsSummaries": detail["inningsSummaries"],
            "leaderboardTop": leaderboard[:5],
            "notStoredFields": [
                "career stats",
                "historical matches",
                "ball speed or radar km/h",
                "weather or pitch report",
                "future predictions",
                "player age or salary",
                "toss result",
                "umpire names",
            ],
        }

    def _deterministic_ask(self, question: str, facts: dict[str, Any]) -> tuple[str, bool]:
        """Strictly grounded deterministic Q&A + explicit refusal for unanswerable questions."""
        q = question.lower().strip()

        # 1. Explicit out-of-scope refusal checks
        out_of_scope_patterns = [
            (r"\b(career|all[\s-]?time|ipl|world\s*cup|odi|test\s+match|average|century|hundreds|icc\s+ranking|last\s+season|202\d|201\d|199\d)\b",
             "historical or career statistics outside this live match"),
            (r"\b(speed|kmph|km/h|mph|fast\s+was|radar|rpm|spin\s+rate|exit\s+velocity|bat\s+speed)\b",
             "ball-tracking speed or spin telemetry"),
            (r"\b(weather|rain|temperature|humidity|forecast|wind|dew|pitch\s+moisture)\b",
             "weather or pitch condition telemetry"),
            (r"\b(toss|umpire|referee\s+name|crowd|attendance|ticket|salary|net\s+worth|age|height|birth)\b",
             "toss, officials, attendance, or off-field player metadata"),
            (r"\b(who\s+will\s+win|predict\s+the\s+winner|final\s+score\s+will|next\s+ball\s+outcome|tomorrow)\b",
             "future outcomes that have not happened yet"),
        ]
        for pat, missing_desc in out_of_scope_patterns:
            if re.search(pat, q):
                return (
                    f"I can't answer that from the stored match data — {missing_desc} are not recorded in this match feed.",
                    False,
                )

        deliveries = facts["matchAggregates"]["deliveries"]
        batters = facts["allBatters"]
        bowlers = facts["allBowlers"]

        # Specific player query check
        all_known_names = {b["player"].lower(): b for b in batters}
        for bw in bowlers:
            all_known_names.setdefault(bw["player"].lower(), bw)

        if deliveries == 0:
            return (
                f"No deliveries have been bowled yet in {facts['teamA']} vs {facts['teamB']}, "
                "so player and ball stats are not available yet.",
                False,
            )

        # Top scorer / highest runs
        if re.search(r"(top\s+scorer|highest\s+run|most\s+runs|leading\s+scorer|best\s+batter|who\s+scored\s+the\s+most)", q):
            if not batters:
                return "No batting data has been recorded yet.", False
            max_runs = max(b["runs"] for b in batters)
            leaders = [b for b in batters if b["runs"] == max_runs]
            parts = [
                f"{b['player']} ({b['team']}) with {b['runs']} runs off {b['balls']} balls "
                f"({b['fours']}x4, {b['sixes']}x6, SR {b['strikeRate']})"
                for b in leaders
            ]
            return f"Top scorer: {'; '.join(parts)}.", True

        # Top wicket taker / best bowler
        if re.search(r"(top\s+wicket|most\s+wickets|highest\s+wicket|best\s+bowler|leading\s+bowler|who\s+took\s+the\s+most)", q):
            if not bowlers:
                return "No bowling data has been recorded yet.", False
            sorted_bw = sorted(bowlers, key=lambda x: (-x["wickets"], x["runsConceded"], x["economy"]))
            best = sorted_bw[0]
            tied = [
                b for b in sorted_bw
                if b["wickets"] == best["wickets"] and b["runsConceded"] == best["runsConceded"]
            ]
            parts = [
                f"{b['player']} ({b['team']}) with {b['wickets']}/{b['runsConceded']} in {b['overs']} overs (Econ {b['economy']})"
                for b in tied
            ]
            return f"Leading bowling figure: {'; '.join(parts)}.", True

        # Over N runs
        m_over = re.search(r"\bover\s*(?:#|no\.?\s*)?(\d+)\b", q)
        if m_over:
            ov_num = int(m_over.group(1))
            found_overs = []
            for card in facts["inningsCards"]:
                for ov in card["oversBreakdown"]:
                    if ov["over"] == ov_num:
                        found_overs.append(
                            f"Innings {card['innings']} ({card['battingTeam']}): Over {ov_num} yielded {ov['runs']} runs and {ov['wickets']} wicket(s)"
                        )
            if found_overs:
                return "; ".join(found_overs) + ".", True
            return f"Over {ov_num} has not been bowled yet in the current match.", False

        # Boundaries / sixes / fours / extras
        if re.search(r"\b(six|sixes|6s|four|fours|4s|boundaries|dot\s+balls)\b", q):
            agg = facts["matchAggregates"]
            return (
                f"In this match so far: {agg['fours']} fours, {agg['sixes']} sixes, "
                f"and {agg['dotBalls']} dot balls across {agg['deliveries']} deliveries.",
                True,
            )

        if re.search(r"\b(extra|extras|wide|wides|no[\s-]?ball|noballs|byes)\b", q):
            parts = []
            for card in facts["inningsCards"]:
                ex = card["extras"]
                parts.append(
                    f"Innings {card['innings']} ({card['battingTeam']}): {ex['total']} extras "
                    f"(wd {ex['wide']}, nb {ex['noball']}, b {ex['bye']}, lb {ex['legbye']})"
                )
            return "; ".join(parts) + ".", True

        # Leaderboard
        if re.search(r"\b(leaderboard|predictor|prediction\s+points|fan\s+rank)\b", q):
            lb = facts["leaderboardTop"]
            if not lb:
                return "No scored predictions on the leaderboard yet for this cycle.", True
            top = lb[0]
            return (
                f"{top['name']} leads the prediction leaderboard with {top['points']} points "
                f"({top['exactHits']} exact hits across {top['predictionsCount']} predictions).",
                True,
            )

        # Last wicket / fall of wickets
        if re.search(r"\b(last\s+wicket|wickets?\s+fallen|fall\s+of\s+wickets|who\s+got\s+out|dismissed)\b", q):
            fows = []
            for card in facts["inningsCards"]:
                for f in card["fallOfWickets"]:
                    fows.append((card["innings"], f))
            if not fows:
                return "No wickets have fallen yet in the current match cycle.", True
            inn, last_f = fows[-1]
            return (
                f"Most recent wicket (Innings {inn}): {last_f['batter']} dismissed by {last_f['bowler']} "
                f"at {last_f['runs']}/{last_f['wicket']} ({last_f['overs']} ov).",
                True,
            )

        # Current score / run rate / target / status / batting / bowling
        if re.search(r"\b(score|scorecard|run\s*rate|overs|target|chase|need|winning|ahead|batting|bowling|last\s+ball|status|summary)\b", q):
            sc = facts["score"]
            msg = (
                f"{facts['battingTeam']} are {sc['runs']}/{sc['wickets']} in {sc['overs']} overs "
                f"(RR {sc['runRate']}) in Innings {facts['currentInnings']}."
            )
            if facts["chase"]:
                ch = facts["chase"]
                msg += (
                    f" Target is {ch['target']}: {ch['runsNeeded']} runs needed from "
                    f"{ch['ballsRemaining']} balls (RRR {ch['requiredRunRate']})."
                )
            elif facts["resultText"]:
                msg = f"Result: {facts['resultText']}. " + msg
            ap = facts["activePlayers"]
            msg += f" Striker: {ap['striker']}, Non-striker: {ap['nonStriker']}, Bowler: {ap['bowler']}."
            return msg, True

        # Player-specific lookup by first/full name
        for card in facts["inningsCards"]:
            for b in card["batting"]:
                tokens = [t.lower() for t in b["player"].split()]
                if b["player"].lower() in q or any(len(t) > 3 and t in q for t in tokens):
                    return (
                        f"{b['player']} ({b['team']}, Innings {card['innings']}): {b['runs']} runs off "
                        f"{b['balls']} balls ({b['fours']}x4, {b['sixes']}x6, SR {b['strikeRate']}, {b['dismissal']}).",
                        True,
                    )
            for bw in card["bowling"]:
                tokens = [t.lower() for t in bw["player"].split()]
                if bw["player"].lower() in q or any(len(t) > 3 and t in q for t in tokens):
                    return (
                        f"{bw['player']} ({bw['team']}, Innings {card['innings']}): {bw['overs']} overs, "
                        f"{bw['runsConceded']} runs conceded, {bw['wickets']} wicket(s), economy {bw['economy']}.",
                        True,
                    )

        # If asking about an entity/topic we cannot verify in stored match data, refuse cleanly
        return (
            "I can only answer questions supported by this match's stored ball-by-ball data "
            "(such as current score, top scorer, leading bowler, boundaries, extras, over totals, "
            "or prediction leaderboard). That question isn't answerable from the stored match feed.",
            False,
        )

    async def answer_match_question(self, db: Database, match_id: str, question: str) -> dict[str, Any]:
        facts = await self.build_match_facts(db, match_id)
        det_answer, det_supported = self._deterministic_ask(question, facts)

        # If deterministic guard clearly flags an unanswerable out-of-scope query, refuse cleanly
        if not det_supported and re.search(
            r"\b(career|ipl|world\s*cup|speed|kmph|km/h|mph|weather|rain|forecast|toss|umpire|salary|age|who\s+will\s+win)\b",
            question.lower(),
        ):
            return {
                "answer": det_answer,
                "supported": False,
                "grounded": True,
                "provider": self.provider_name,
            }

        if self._client is None:
            return {
                "answer": det_answer,
                "supported": det_supported,
                "grounded": True,
                "provider": "grounded-engine",
            }

        try:
            interaction = await asyncio.wait_for(
                self._client.aio.interactions.create(
                    model=self.settings.gemini_qa_model,
                    system_instruction=(
                        "You are Krikbuzz Match Analyst. Answer the user's question using ONLY facts and numbers "
                        "explicitly present in MATCH_FACTS JSON. NEVER invent, extrapolate, or pull outside cricket stats, "
                        "career numbers, speeds, weather, or future outcomes. If MATCH_FACTS cannot answer the question, "
                        "set supported=false and explain clearly why the stored match data cannot answer it."
                    ),
                    input=f"MATCH_FACTS:\n{json.dumps(facts)}\n\nQuestion: {question}",
                    store=False,
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": AskMatchSchema.model_json_schema(),
                    },
                ),
                timeout=6.0,
            )
            parsed = AskMatchSchema.model_validate_json(interaction.output_text or "{}")
            if not verify_numeric_grounding(parsed.answer, facts):
                logger.warning("Rejected Ask-the-Match AI response with ungrounded numbers: %s", parsed.answer)
                return {
                    "answer": det_answer,
                    "supported": det_supported,
                    "grounded": True,
                    "provider": "grounded-fallback",
                }
            return {
                "answer": parsed.answer,
                "supported": parsed.supported,
                "grounded": True,
                "provider": "gemini",
            }
        except Exception as exc:
            logger.warning("Gemini Q&A fallback triggered: %s", exc)
            return {
                "answer": det_answer,
                "supported": det_supported,
                "grounded": True,
                "provider": "grounded-fallback",
            }

    async def generate_and_store_innings_summary(
        self,
        db: Database,
        match_id: str,
        cycle: int,
        innings: int,
        batting_team: str,
        score_str: str,
    ) -> dict[str, Any]:
        facts = await self.build_match_facts(db, match_id)
        inn_card = next((c for c in facts["inningsCards"] if c["innings"] == innings), None)
        if inn_card is None:
            inn_card = {"batting": [], "bowling": [], "oversBreakdown": [], "runs": 0, "wickets": 0, "overs": "0.0"}

        batters = sorted(inn_card["batting"], key=lambda x: (-x["runs"], x["balls"]))
        bowlers = sorted(inn_card["bowling"], key=lambda x: (-x["wickets"], x["runsConceded"]))
        overs = inn_card["oversBreakdown"]

        h1 = (
            f"{batters[0]['player']} anchored {batting_team} with {batters[0]['runs']} off {batters[0]['balls']} balls ({batters[0]['fours']}x4, {batters[0]['sixes']}x6)."
            if batters
            else f"{batting_team} posted {score_str}."
        )
        h2 = (
            f"{bowlers[0]['player']} led the bowling attack with {bowlers[0]['wickets']}/{bowlers[0]['runsConceded']} in {bowlers[0]['overs']} overs."
            if bowlers
            else f"Disciplined bowling kept the run rate at {inn_card.get('runRate', 0.0)}."
        )
        if overs:
            best_ov = max(overs, key=lambda x: x["runs"])
            h3 = f"Over {best_ov['over']} was the turning point, producing {best_ov['runs']} runs and {best_ov['wickets']} wicket(s)."
        else:
            h3 = f"Innings concluded at {score_str}."

        headline = f"{batting_team} finished Innings {innings} on {score_str}"
        highlights = [h1, h2, h3]
        provider = "engine"

        if self._client is not None:
            try:
                interaction = await asyncio.wait_for(
                    self._client.aio.interactions.create(
                        model=self.settings.gemini_qa_model,
                        system_instruction=(
                            "Summarize this completed cricket innings with a short headline and EXACTLY 3 concise highlights "
                            "grounded ONLY in the provided INNINGS_CARD JSON. Never invent numbers."
                        ),
                        input=f"INNINGS_CARD:\n{json.dumps(inn_card)}",
                        store=False,
                        response_format={
                            "type": "text",
                            "mime_type": "application/json",
                            "schema": InningsSummarySchema.model_json_schema(),
                        },
                    ),
                    timeout=5.0,
                )
                parsed = InningsSummarySchema.model_validate_json(interaction.output_text or "{}")
                combined = parsed.headline + " " + " ".join(parsed.highlights)
                if len(parsed.highlights) == 3 and verify_numeric_grounding(combined, inn_card):
                    headline = parsed.headline
                    highlights = parsed.highlights
                    provider = "gemini"
            except Exception as exc:
                logger.warning("Gemini innings summary fallback: %s", exc)

        now = utc_now_iso()
        async with db.write_tx() as conn:
            await conn.execute(
                """
                INSERT OR REPLACE INTO innings_summaries (
                    match_id, cycle, innings, batting_team, score_str, headline, highlights_json, provider, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    match_id,
                    cycle,
                    innings,
                    batting_team,
                    score_str,
                    headline,
                    json.dumps(highlights),
                    provider,
                    now,
                ),
            )
        return {
            "innings": innings,
            "battingTeam": batting_team,
            "score": score_str,
            "headline": headline,
            "highlights": highlights,
            "provider": provider,
            "createdAt": now,
        }
