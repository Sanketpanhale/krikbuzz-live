# Krikbuzz Live

Real-time cricket match centre with sub-second WebSocket fan-out, gap-free reconnect replay, over predictions & live leaderboard, rate-limited & AI-moderated fan chat, grounded "Ask the Match" Q&A, offline PWA scorecard caching, wicket alerts, and voice Q&A.

## Live Deployment

- **Live Match Centre (PWA)**: https://krikbuzz-live-7b0a.onrender.com/
- **Interactive API Docs (Swagger)**: https://krikbuzz-live-7b0a.onrender.com/docs
- **Health Endpoint**: https://krikbuzz-live-7b0a.onrender.com/api/health
- **Live WebSocket Feed**: `wss://krikbuzz-live-7b0a.onrender.com/ws?matchId=demo`

> **Note**: Deployed on Render using the included [Dockerfile](Dockerfile). Pushing new commits to `main` on GitHub automatically triggers a Render redeploy.

## Features Implemented

### Mandatory (M1–M7)
- **M1 Auth & Roles**: Signup (`/api/auth/signup`), Login (`/api/auth/login`), scrypt password hashing, JWT Bearer auth, server-side role enforcement (`fan` forced on public signup; `admin` required for `/simulate`).
- **M2 Live Feed & Scorecard**: Monotonically sequenced deliveries stored in SQLite WAL (`matches`, `balls`), exact cricket rules for legal balls, wides, no-balls, byes, leg-byes, overs (`legal_balls // 6 . legal_balls % 6`), run rate, batting/bowling cards, and fall of wickets.
- **M3 Realtime & Reconnect Replay**: WebSocket hub at `/ws?matchId=<id>&since=<seq>` fans out every delivery to all connected fans within milliseconds. Reconnecting clients pass `since=<last_seq>` and receive every missed ball in strict ascending order before live messages.
- **M4 Predictions & Leaderboard**: Fans predict `0-5`, `6-10`, or `11+` runs before an over starts; server locks predictions once the first ball of the over is bowled, enforces one prediction per fan per over via API + DB unique index, scores `10` (exact) / `3` (adjacent) / `0` points upon over completion, and pushes live leaderboard updates.
- **M5 Fan Chat**: Realtime chat per match with sliding-window rate limiting (`5` messages per `10s`, HTTP `429`) and AI/rule-based abuse moderation returning HTTP `422` without persisting or broadcasting blocked messages.
- **M6 Grounded AI**:
  - **One-line Ball Commentary**: Generated from the single ball payload only, executed asynchronously (`asyncio.create_task`) after live WebSocket broadcast so commentary never blocks the live feed.
  - **Ask the Match**: Answers questions strictly from stored match facts using Google Gemini (`google-genai` Interactions API) when `GEMINI_API_KEY` is set and a deterministic grounded engine otherwise, with numeric verification rejecting fabricated figures and refusing unrecorded stats.
- **M7 Product Quality**: Mobile-first responsive PWA UI with bottom tab nav on mobile, 2-column command centre on desktop, loading skeletons, empty/error states, `aria-live` regions, keyboard focus styles, and semantic tables.

### Good-to-Have & Bonus (G1–G2, Bonus)
- **G1 Multi-Instance Scaling**: Redis Pub/Sub relay (`REDIS_URL`) across 2 backend instances + `docker-compose.yml` (`redis` + `app1` + `app2` + `nginx`).
- **G2 AI Innings Summary**: 3 grounded highlights automatically generated and broadcast when an innings concludes.
- **Bonus**:
  1. **Wicket Push Notifications**: Browser Notification + Service Worker `showNotification` alerts when wickets fall.
  2. **Offline PWA Scorecard**: Service Worker (`sw.js`) + `localStorage` snapshot persistence so the scorecard and synced deliveries stay readable offline.
  3. **Voice "Ask the Match"**: Web Speech API microphone input + optional Text-to-Speech answer playback.

## Quickstart

```powershell
# 1. Create and activate venv
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt

# 2. Optional: configure Gemini API key or Redis in .env
copy .env.example .env

# 3. Run the server (starts always-live 'demo' match simulator automatically)
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000` in your browser.

### Seeded Accounts
- **Fan**: `fan@krikbuzz.live` / `FanPass123!`
- **Admin**: `admin@krikbuzz.live` / `AdminPass123!`

## Running Tests

```powershell
.\.venv\Scripts\pytest.exe -v
```

Includes:
- `tests/test_cricket_unit.py` — cricket scoring rules, legal balls/extras, prediction locking & scoring
- `tests/test_ai_grounding.py` — anti-hallucination numeric checks, out-of-scope refusals, non-blocking commentary, innings summaries, moderation `422`
- `tests/test_contract.py` — full API & WebSocket contract suite including **50 concurrent WebSocket fan-out (<1s)** and **gap-free reconnect replay**
- `tests/test_multi_instance.py` — **2 separate uvicorn processes** communicating via Redis Pub/Sub protocol

## Multi-Instance Docker Stack (G1)

```bash
docker compose up --build
```

## API Contract Summary

| Method / Proto | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/api/health` | Public | Health check `{ "status": "ok" }` |
| `POST` | `/api/auth/signup` | Public | Create fan account (`role: "fan"`) |
| `POST` | `/api/auth/login` | Public | Authenticate and issue Bearer JWT |
| `GET` | `/api/matches` | Public | List matches (`demo` always live) |
| `GET` | `/api/matches/:id/balls?since=<seq>` | Public | Fetch all balls with `seq > since` |
| `WS` | `/ws?matchId=<id>&since=<seq>` | Public | Replay missed balls then stream live `"type": "ball"` |
| `POST` | `/api/matches/:id/predictions` | Fan/Admin | Submit `{innings, over, bucket}` (`0-5`, `6-10`, `11+`) |
| `GET` | `/api/matches/:id/leaderboard` | Public | Live prediction leaderboard |
| `POST` | `/api/matches/:id/chat` | Fan/Admin | Rate-limited (5/10s), AI-moderated (`422`) fan chat |
| `POST` | `/api/matches/:id/ask` | Public/Auth | Grounded "Ask the Match" `{ "answer": "..." }` |
| `POST` | `/api/matches/:id/simulate` | Admin | Step/over/pause/resume/reset simulator |

## Architecture & Walkthrough Notes

### 1. How a reconnecting fan gets missed balls (no gaps, no duplicates, strict order)
Naive `query DB -> subscribe` has a race window where a ball committed during the DB read is missed; naive `subscribe -> query DB` risks duplicate or out-of-order delivery.  
In `app/pubsub.py` (`MatchPubSubHub.stream_match`):
1. Register the client's `asyncio.Queue` on the match hub **first** so all subsequent live publishes are buffered.
2. Query SQLite `WHERE match_id = ? AND seq > since ORDER BY seq ASC` and flush replay messages while tracking `last_sent_seq`.
3. Drain the live queue: discard any ball with `seq <= last_sent_seq` (dedup), and if `seq > last_sent_seq + 1`, query and send the missing range from DB before forwarding the live event.

### 2. How we stop the AI from inventing stats
In `app/ai.py`:
1. **Strict Grounded Context**: `build_match_facts` aggregates exact ground truth from SQLite (`balls`, `predictions`, `innings_summaries`), and ball commentary receives **only** the single delivery JSON (no match history or career stats).
2. **Structured Schema + Prompt Guardrails**: Gemini (`google-genai` Interactions API) is instructed to refuse anything outside `MATCH_FACTS` and return `{supported, answer}`.
3. **Deterministic Numeric Verification (`verify_numeric_grounding`)**: Before returning an AI response, we extract every numeric token in the text and verify it is a subset of numbers actually present in `MATCH_FACTS`. Any response containing an ungrounded number (e.g., an invented speed or career average) is rejected and replaced by the deterministic grounded answer or explicit refusal.

### 3. What breaks first at 100,000 fans (and how to scale it)
1. **Single-process WebSocket fan-out & JSON serialization**: Serializing JSON and awaiting 100,000 individual `ws.send_json` calls in one Python event loop will saturate CPU and memory (~2-4 GB RAM for sockets + queues), causing >1s tail latency. **Fix**: Pre-serialize each ball payload to UTF-8 bytes *once* per instance, shard fans across 20–50 stateless WebSocket gateway nodes behind L4/L7 load balancers (`nginx`/Envoy) using Redis Pub/Sub or NATS/Kafka fan-out, and enforce bounded per-client send queues so slow clients disconnect rather than backpressuring the hub.
2. **SQLite write lock & per-ball scorecard recomputation**: Currently `record_delivery` holds a single SQLite file lock and `get_match_detail` aggregates all cycle balls on read. At 100k concurrent reconnects (`GET /api/matches/:id` + `?since=`), repeated full-table scans saturate I/O. **Fix**: Move primary storage to **PostgreSQL**, cache the serialized scorecard snapshot and recent ball ring-buffer in **Redis** (`GET /balls?since=...` served from Redis sorted set `ZRANGEBYSCORE` for recent balls), and put a CDN/short-TTL micro-cache (`1s`) in front of `GET /api/matches` and `/leaderboard`.
3. **Reconnect thundering herd**: If a stadium cell tower drops and 30,000 fans reconnect at the same millisecond, simultaneous `?since=` DB queries will spike CPU. **Fix**: Client exponential backoff with random jitter (`app.js`), edge-cached snapshots, and cursor-capped replay batches.
