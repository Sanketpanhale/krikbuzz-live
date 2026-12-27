# AccioJob Project Submission Report — Krikbuzz Live

**Track**: Full Stack Developer (Build Challenge)  
**Project**: Krikbuzz Live — Real-Time Cricket Match Centre with Grounded AI  
**Candidate**: Sanket Panhale  

## Submission Links

- **Live Deployed App**: https://krikbuzz-live-7b0a.onrender.com/
- **GitHub Repository (Public)**: https://github.com/Sanketpanhale/krikbuzz-live
- **Interactive API Docs (Swagger)**: https://krikbuzz-live-7b0a.onrender.com/docs
- **Demo Credentials**:
  - **Fan**: `fan@krikbuzz.live` / `FanPass123!`
  - **Admin (Simulator Controls)**: `admin@krikbuzz.live` / `AdminPass123!`

---

## 1. Evaluation Checklist Coverage

| Evaluation Area | Weight | Implemented Proof in Repository |
|---|---|---|
| **Auth and Roles (M1)** | 10 pts | Salted `scrypt` password hashing + HS256 JWT Bearer auth in [auth.py](app/auth.py). Public `/api/auth/signup` forces `role="fan"` server-side; `/api/matches/:id/simulate` enforces `require_admin` (`401`/`403`). |
| **Live Feed & Data Model (M2)** | 12 pts | SQLite WAL schema in [db.py](app/db.py); monotonic `seq` per ball, legal vs extra ball handling (`wide`, `noball`, `bye`, `legbye`), accurate overs (`legal_balls // 6 . legal_balls % 6`), RR, batting/bowling tables, and infinite looping `"demo"` simulator in [cricket.py](app/cricket.py) & [simulator.py](app/simulator.py). |
| **Realtime & Replay (M3 + G1)** | 20 pts | WebSocket hub at `/ws?matchId=<id>&since=<seq>` in [pubsub.py](app/pubsub.py). **50 concurrent WebSocket fan-out in `< 1s`** and gap-free `?since=` replay verified in [test_contract.py](tests/test_contract.py). Multi-instance Redis Pub/Sub verified across 2 Uvicorn processes in [test_multi_instance.py](tests/test_multi_instance.py) + Docker Compose setup ([docker-compose.yml](docker-compose.yml), [nginx.conf](nginx.conf)). |
| **Predictions & Leaderboard (M4)** | 15 pts | `POST /api/matches/:id/predictions` (`0-5`, `6-10`, `11+`), locked once over starts (`409 Conflict`), single-prediction `UNIQUE` constraint, scored `10` (exact) / `3` (adjacent) / `0` after 6th legal ball, live leaderboard updates at `GET /api/matches/:id/leaderboard`. |
| **Fan Chat (M5)** | 10 pts | Real-time match chat broadcast over WS, sliding-window rate limiter (`5 msgs / 10s` -> `HTTP 429`) in [ratelimit.py](app/ratelimit.py), and abuse moderation (`HTTP 422`) in [ai.py](app/ai.py) without saving blocked messages. |
| **AI Features (M6 + G2)** | 18 pts | Non-blocking async 1-line ball commentary from single-ball JSON; grounded *"Ask the Match"* Q&A (`POST /api/matches/:id/ask`) with `verify_numeric_grounding` rejecting invented numbers and refusing unrecorded stats; automatic 3-highlight innings summaries on innings completion. |
| **Engineering (M7)** | 15 pts | 13 automated tests passing (`pytest`), GitHub Actions CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)), responsive mobile-first PWA UI (`aria-live`, keyboard focus, loading/empty/error states), atomic commits, and architecture docs ([README.md](README.md)). |
| **Bonus Features** | +30 pts | **1) Wicket Push Notifications** (`Notification` API + Service Worker `showNotification`), **2) Offline PWA Scorecard** (`sw.js` + `manifest.webmanifest` + `localStorage` snapshot), **3) Voice "Ask the Match"** (`SpeechRecognition` mic input + `speechSynthesis` reply toggle). |

---

## 2. Required Contract Verification

All required endpoints and WebSocket contracts are implemented in [main.py](app/main.py):

- `GET /api/health` → `{"status": "ok", ...}`
- `POST /api/auth/signup` `{email, password, name}` → `{"token", "user": {..., "role": "fan"}}`
- `POST /api/auth/login` `{email, password}` → `{"token", "user"}`
- `GET /api/matches` → `{"matches": [...]}` (`"demo"` always live first)
- `GET /api/matches/:id/balls?since=<seq>` → `{"balls": [...]}` (all balls with `seq > since`)
- `WebSocket /ws?matchId=<id>&since=<seq>` → JSON messages with `"type": "ball"` and strictly increasing integer `"seq"`
- `POST /api/matches/:id/predictions` `{innings, over, bucket}` (`0-5`, `6-10`, `11+`)
- `GET /api/matches/:id/leaderboard`
- `POST /api/matches/:id/chat` `{text}` (5/10s limit `429`, moderation `422`)
- `POST /api/matches/:id/ask` `{question}` → `{"answer": "..."}`
- `POST /api/matches/:id/simulate` (Admin only — `401` without token, `403` for fan)

---

## 3. Test & Live Deployment Evidence

- **Local Automated Suite (`.\.venv\Scripts\pytest.exe -v`)**: **13 passed in 17.48s** across unit, AI grounding, contract (50 concurrent WS clients `< 1s` + reconnect replay + continuous simulator), and 2-instance Redis Pub/Sub tests.
- **Live Render Verification (`https://krikbuzz-live-7b0a.onrender.com/`)**:
  - Public HTTP `200 OK` confirmed on `/`, `/api/health`, `/api/matches`, and public GitHub repo.
  - Verified live `/api/auth/signup`, `/api/auth/login`, fan RBAC `403` on `/simulate`, moderation `422` on `/chat`, grounded answer & unrecorded-stat refusal on `/ask`, and live `wss://` reconnect replay (`since=91` delivering ordered `seq [92, 93, 94]`).

---

## 4. Walkthrough Q&A Summary

1. **How does a reconnecting fan get missed balls without missing or duplicating any?**  
   `MatchPubSubHub.stream_match` registers the client's bounded `asyncio.Queue` **before** querying SQLite (`WHERE seq > since ORDER BY seq ASC`). It flushes historical rows while tracking `last_sent_seq`, then drains the live queue—skipping any ball with `seq <= last_sent_seq` (dedup) and backfilling from DB if `seq > last_sent_seq + 1` (gap prevention).
2. **How do you stop the AI from inventing stats?**  
   Single-ball commentary receives only that ball's JSON, and *"Ask the Match"* receives only a deterministic `MatchFacts` snapshot computed from SQLite. Before returning any LLM output, `verify_numeric_grounding` verifies every numeric token against numbers present in `MatchFacts`; any hallucinated number causes immediate fallback to the deterministic grounded answer or out-of-scope refusal.
3. **What breaks first at 100,000 concurrent fans?**  
   Single-process Python JSON serialization/fan-out and SQLite's single-writer lock + per-read cycle aggregation saturate CPU/I/O first. Production remediation: serialize each ball once to UTF-8 bytes, horizontally shard stateless WebSocket gateways behind L4/L7 load balancers over Redis/NATS Pub/Sub, migrate persistence to PostgreSQL with Redis read caches (`ZRANGEBYSCORE`), and apply jittered client reconnects.
