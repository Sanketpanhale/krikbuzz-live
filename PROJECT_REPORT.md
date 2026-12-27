# Krikbuzz Live — Project Report

**Real-Time Cricket Match Centre with Sub-Second WebSockets, Predictions, Moderated Fan Chat & Grounded AI**

- **Live Deployment**: https://krikbuzz-live-7b0a.onrender.com/
- **API Documentation (Swagger)**: https://krikbuzz-live-7b0a.onrender.com/docs
- **Source Repository**: https://github.com/Sanketpanhale/krikbuzz-live
- **Author**: Sanket Panhale
- **Tech Stack**: Python 3.14, FastAPI, Uvicorn, WebSockets, SQLite (WAL), Redis Pub/Sub, Google Gemini (`google-genai`), HTML5 / CSS3 / Vanilla JS (PWA, Service Worker, Web Speech API), Docker, Nginx, Pytest, GitHub Actions

---

## 1. Executive Summary

Live cricket attracts huge concurrent bursts of mobile traffic where thousands or millions of fans open the same match screen simultaneously. Traditional HTTP polling introduces delays, wastes bandwidth, and risks out-of-order updates when mobile networks drop and reconnect.

**Krikbuzz Live** is a full-stack, mobile-first Progressive Web App (PWA) and real-time backend engineered to deliver:
1. **Sub-second WebSocket fan-out** (`< 1s` verified across 50 concurrent clients) with **gap-free, duplicate-free reconnect replay** via monotonic delivery sequence numbers (`seq`).
2. **Always-live cricket simulation** (`demo` match) driving accurate ball-by-ball scorecards, overs, run rates, batting/bowling figures, and infinite match-cycle looping.
3. **Interactive fan engagement** featuring over-by-over run predictions with automatic over-start locking and live leaderboards, plus rate-limited (`5 msgs / 10s`) and abuse-moderated (`HTTP 422`) fan chat.
4. **Strictly grounded AI capabilities**—non-blocking single-ball commentary, 3-highlight innings summaries, and *"Ask the Match"* Q&A protected by deterministic numeric verification so the AI never fabricates statistics.
5. **Offline-capable PWA & Bonus UX**—Service Worker + `localStorage` scorecard caching, browser wicket push notifications, and Voice *"Ask the Match"* input/playback.

---

## 2. Requirements & Feature Matrix

| ID | Requirement | Implementation | Status |
|---|---|---|---|
| **M1** | Auth & Roles (`fan` / `admin`) | Salted `scrypt` password hashing, HS256 JWT Bearer tokens, `role="fan"` enforced on signup, `require_admin` on `/simulate` | Complete |
| **M2** | Live Feed & Scorecard | Monotonic `seq` per ball, legal balls vs `wide`/`noball`/`bye`/`legbye`, accurate overs, RR, batting & bowling tables | Complete |
| **M3** | Realtime & Reconnect Replay | `/ws?matchId=<id>&since=<seq>` with subscribe-before-query queue, dedup, and gap backfill; `< 1s` fan-out verified for 50 clients | Complete |
| **M4** | Over Predictions & Leaderboard | Buckets `0-5`, `6-10`, `11+`; locked when over begins; SQLite `UNIQUE` constraint prevents duplicates; `10`/`3`/`0` scoring | Complete |
| **M5** | Fan Chat | Live WS broadcast, sliding-window rate limit (`5 msgs / 10s` -> `HTTP 429`), abuse moderation (`HTTP 422`) | Complete |
| **M6** | Grounded AI | Non-blocking async 1-line commentary from ball JSON only; *"Ask the Match"* grounded in `MatchFacts` with numeric verification & refusals | Complete |
| **M7** | Product Quality & Accessibility | Mobile bottom nav + 2-column desktop view, loading skeletons, error/empty states, `aria-live` regions, `:focus-visible`, semantic tables | Complete |
| **G1** | Multi-Instance Scaling | Redis Pub/Sub relay (`REDIS_URL`) across 2 backend instances + `docker-compose.yml` (`redis`, `app1`, `app2`, `nginx`) | Complete |
| **G2** | AI Innings Summary | Automatic headline + 3 grounded highlights broadcast when an innings concludes | Complete |
| **Bonus** | Push, Offline PWA, Voice | Wicket `Notification` alerts, Service Worker (`sw.js`) + `localStorage` offline scorecard, Web Speech API voice Q&A | Complete |

---

## 3. System Architecture

```mermaid
flowchart LR
    Client["Mobile / Desktop Browser PWA"] -->|HTTPS REST| API["FastAPI App (app/main.py)"]
    Client <-->|WSS /ws?matchId=demo&since=seq| Hub["WebSocket Hub (app/pubsub.py)"]
    API --> Auth["Auth & RBAC (app/auth.py)"]
    API --> Cricket["Cricket Engine (app/cricket.py)"]
    API --> Rate["Rate Limiter (app/ratelimit.py)"]
    API --> AI["Grounded AI Service (app/ai.py)"]
    Sim["Ball Simulator (app/simulator.py)"] --> Cricket
    Sim --> Hub
    Sim -. async non-blocking .-> AI
    Cricket --> DB[("SQLite WAL (app/db.py)")]
    AI --> DB
    AI -. optional API .-> Gemini["Google Gemini Interactions API"]
    Hub <-->|Pub/Sub| Redis[("Redis / Mini Broker")]
    Redis <-->|Sync| Node2["Secondary App Instance"]
```

### Key Architectural Decisions
- **Zero-Build Mobile-First Frontend**: Built with semantic HTML5, CSS3, and modular Vanilla JS served directly by FastAPI (`/`, `/static/*`, `/sw.js`, `/manifest.webmanifest`), eliminating build-pipeline complexity while supporting Service Worker caching and responsive breakpoints (`< 960px` bottom navigation, `>= 960px` dual-column command centre).
- **SQLite in WAL Mode with Write Lock**: Uses `PRAGMA journal_mode = WAL`, `PRAGMA busy_timeout = 5000`, and an application-level `asyncio.Lock` wrapping `BEGIN IMMEDIATE` transactions in [db.py](app/db.py) to ensure atomic `seq` increments and concurrent-safe reads.
- **Dual-Mode AI Architecture**: Uses the official `google-genai` Interactions API (`gemini-3.5-flash-lite` and `gemini-3.8-flash`) when `GEMINI_API_KEY` is provided, and seamlessly switches to a strictly grounded deterministic engine when running without an API key.

---

## 4. Database Schema

The persistence layer in [db.py](app/db.py) manages seven relational tables:

```mermaid
erDiagram
    users ||--o{ predictions : places
    users ||--o{ chat_messages : sends
    matches ||--o{ balls : records
    matches ||--o{ predictions : tracks
    matches ||--o{ chat_messages : hosts
    matches ||--o{ innings_summaries : summarizes

    users {
        int id PK
        string email UK
        string name
        string password_hash
        string role
    }
    matches {
        string id PK
        string title
        string status
        int current_cycle
        int current_innings
        int latest_seq
        int max_overs
    }
    balls {
        int id PK
        string match_id FK
        int cycle
        int seq
        int innings
        int over_number
        int legal_ball
        int runs
        int wicket
        string commentary
    }
    predictions {
        int id PK
        string match_id FK
        int cycle
        int user_id FK
        int innings
        int over_number
        string bucket
        int points
        string status
    }
    chat_messages {
        int id PK
        string match_id FK
        int user_id FK
        string text
        string created_at
    }
    innings_summaries {
        int id PK
        string match_id FK
        int cycle
        int innings
        string headline
        string highlights_json
    }
```

Additional indexes (`idx_balls_match_seq`, `idx_balls_match_cycle_inn_over`, `idx_predictions_match_cycle_over`, `idx_chat_match_id`) and unique constraints (`UNIQUE(match_id, seq)` on `balls` and `UNIQUE(match_id, cycle, user_id, innings, over_number)` on `predictions`) enforce data integrity at the storage level.

---

## 5. API & WebSocket Contract

| Protocol & Method | Endpoint | Auth | Description |
|---|---|---|---|
| `GET` | `/api/health` | Public | Returns `{ "status": "ok", "instance", "aiProvider", "redisPubSub", "wsClients" }` |
| `POST` | `/api/auth/signup` | Public | Registers a user (always `role: "fan"`) and returns `{ "token", "user" }` |
| `POST` | `/api/auth/login` | Public | Authenticates credentials and returns `{ "token", "user" }` |
| `GET` | `/api/auth/me` | Bearer | Returns the authenticated user profile |
| `GET` | `/api/matches` | Public | Lists matches ordered with `"demo"` first |
| `GET` | `/api/matches/:id` | Public | Full scorecard, active crease players, chase equation, over breakdown, and summaries |
| `GET` | `/api/matches/:id/balls?since=<seq>` | Public | Returns `{ "balls": [...] }` for all balls with `seq > since` in ascending order |
| `WS` | `/ws?matchId=<id>&since=<seq>` | Public | Replays missed balls (`seq > since`), then streams live `"type": "ball"` & match events |
| `POST` | `/api/matches/:id/predictions` | Bearer | Submits `{ innings, over, bucket }`; rejects started overs or duplicates (`HTTP 409`) |
| `GET` | `/api/matches/:id/predictions/mine` | Bearer | Returns the authenticated user's predictions for the active cycle |
| `GET` | `/api/matches/:id/leaderboard` | Public | Returns ranked prediction leaderboard for the active cycle |
| `GET` | `/api/matches/:id/chat?limit=50` | Public | Returns recent chat history |
| `POST` | `/api/matches/:id/chat` | Bearer | Broadcasts chat; enforces 5 msgs / 10s (`HTTP 429`) and moderation (`HTTP 422`) |
| `POST` | `/api/matches/:id/ask` | Optional | Answers match questions from stored data `{ "answer", "supported", "grounded" }` |
| `POST` | `/api/matches/:id/simulate` | Admin | Triggers `step` (with optional overrides), `over`, `pause`, `resume`, or `reset` |
| `POST` | `/api/push/subscribe` | Optional | Registers client notification preference / subscription |

---

## 6. Core Engineering Details

### 6.1 Gap-Free Reconnect Replay (`M3`)

A classic WebSocket race condition occurs if a server queries historical rows *before* subscribing to live broadcasts (balls committed during the DB read are missed) or subscribes *before* querying without deduplication (causing duplicates or out-of-order frames).

```mermaid
sequenceDiagram
    participant C as Reconnecting Client
    participant H as MatchPubSubHub
    participant D as SQLite WAL

    C->>H: Connect /ws?matchId=demo&since=42
    H->>H: Register bounded asyncio.Queue FIRST
    H->>D: SELECT * FROM balls WHERE seq > 42 ORDER BY seq ASC
    D-->>H: Balls 43, 44, 45
    H-->>C: Send ball seq 43, 44, 45 (last_sent_seq = 45)
    Note over H: Ball 46 arrived in queue during DB read
    H->>H: Drain queue: check seq 46 > last_sent_seq (45)
    H-->>C: Send ball seq 46 (zero gaps, zero duplicates)
```

If any unexpected sequence gap (`seq > last_sent_seq + 1`) occurs, `stream_match` queries and flushes the missing range from SQLite before forwarding the live event.

### 6.2 Cricket Rules & Prediction Engine (`M2`, `M4`)
- **Delivery accounting**: Only legal balls increment `legalBalls` and `overs`; `wide` and `noball` add extra runs while keeping `legalBall = false`.
- **Monotonic looping**: When `"demo"` completes 2 innings (default 5 overs per side), the simulator pauses 5 seconds so fans see the result and 3-highlight summary, increments `current_cycle`, resets the scorecard to `0/0 (0.0 ov)`, and continues incrementing `seq` monotonically so connected WebSocket clients never observe decreasing `seq`.
- **Over prediction lifecycle**:
  - Open until the first delivery row with `(match_id, cycle, innings, over_number)` exists in `balls`.
  - Enforced by both application logic and SQLite `UNIQUE(match_id, cycle, user_id, innings, over_number)`.
  - Scored immediately on the 6th legal ball: **10 points** for exact bucket (`0-5`, `6-10`, `11+`), **3 points** for an adjacent bucket, **0 points** otherwise.

### 6.3 Chat Rate Limiting & Moderation (`M5`)
- `SlidingWindowRateLimiter` ([ratelimit.py](app/ratelimit.py)) enforces a 10-second sliding window (`max_requests = 5`) per `(match_id, user_id)` in local memory or Redis sorted sets.
- `POST /api/matches/:id/chat` checks quota *without consuming a slot* (`consume=False`), runs moderation (`moderate_chat`), rejects abusive messages with **HTTP 422** without persisting or consuming a valid-chat slot, and consumes a quota slot only for accepted messages.

### 6.4 Grounded AI Guardrails (`M6`, `G2`)
1. **Non-blocking single-ball commentary**: `MatchSimulator.emit_ball` immediately persists the ball and broadcasts `"type": "ball"` to all subscribers. When `GEMINI_API_KEY` is present, an `asyncio.create_task` call enriches the ball with Gemini commentary generated strictly from that single delivery's JSON and broadcasts `"type": "commentary"`.
2. **Numeric Grounding Verifier (`verify_numeric_grounding`)**: Extracts every numeric token (`\b\d+(?:\.\d+)?\b`) from any Gemini response and verifies that it is a subset of numbers actually present in `MatchFacts` (or the single ball payload). Any response containing ungrounded numbers (e.g., an invented bowling speed or career batting average) is automatically rejected and replaced by the deterministic grounded answer or an explicit refusal.
3. **Out-of-Scope Refusals**: Explicitly refuses questions asking for unrecorded telemetry (radar speeds, weather, pitch moisture), historical career/IPL stats, or future predictions.

### 6.5 Horizontal Scaling (`G1`)
- `MatchPubSubHub` attaches `instance_id` to every published Redis envelope (`krikbuzz:match:<id>`), dispatches locally immediately for sub-millisecond origin latency, and relays cross-instance events to remote WebSocket hubs while ignoring self-originated envelopes.
- Production container topology is defined in [Dockerfile](Dockerfile), [docker-compose.yml](docker-compose.yml), and [nginx.conf](nginx.conf).

---

## 7. Verification & Testing Results

Automated tests are executed via `pytest -v` (and automatically on every push via [ci.yml](.github/workflows/ci.yml)). **All 13 tests passed in 17.48s** after final code edits:

| Test Suite | Scope Verified | Result |
|---|---|---|
| [test_cricket_unit.py](tests/test_cricket_unit.py) (3 tests) | Legal balls vs wides/no-balls, overs (`0.6 -> 1.0`), RR, prediction locking & `10/3/0` scoring, innings & chase completion | Passed |
| [test_ai_grounding.py](tests/test_ai_grounding.py) (5 tests) | Numeric hallucination rejection, out-of-scope refusals, mocked Gemini fallback, non-blocking commentary latency (`< 0.35s` with `1.5s` slow AI), moderation `422`, 3-highlight innings summaries | Passed |
| [test_contract.py](tests/test_contract.py) (4 tests) | Full REST/auth/RBAC contract, **50 concurrent WebSocket fan-out in `< 1.0s`**, gap-free reconnect replay (`since=2`), continuous auto-simulator, PWA & HTML/accessibility routes | Passed |
| [test_multi_instance.py](tests/test_multi_instance.py) (1 test) | 2 independent Uvicorn servers communicating across TCP Redis Pub/Sub protocol (`ball` + `chat` published on `inst-1` received on `inst-2`) | Passed |

Live cloud deployment at `https://krikbuzz-live-7b0a.onrender.com/` was also verified live across `/api/health` (`200 OK`), `/api/matches`, `/api/matches/demo/ask`, and `wss://krikbuzz-live-7b0a.onrender.com/ws?matchId=demo`.

---

## 8. Scalability Bottlenecks at 100,000 Fans

| Bottleneck at 100k Concurrent Fans | Why It Breaks First | Production Remediation |
|---|---|---|
| **Single-Process WebSocket Fan-Out** | Repeatedly serializing JSON and awaiting 100k individual socket writes saturates a single Python event loop and RAM, driving delivery latency above 1s. | Pre-serialize each ball payload once to UTF-8 bytes; distribute connections across 20–50 stateless WS gateway pods behind L4/L7 load balancers (`Nginx`/Envoy) over Redis/NATS Pub/Sub; bound queues to drop slow consumers. |
| **SQLite Write Lock & Full-Cycle Aggregation** | SQLite allows one writer at a time, and `get_match_detail` aggregates all cycle balls on read. | Migrate persistence to **PostgreSQL**, cache precomputed scorecard JSON and a recent-ball ring buffer (`ZRANGEBYSCORE`) in **Redis**, and place short-TTL caching on `GET /api/matches` and `/leaderboard`. |
| **Reconnect Thundering Herd** | If a cellular tower drops and 30,000 clients reconnect simultaneously, `?since=` queries spike DB CPU. | Client exponential backoff with random jitter (implemented in `app.js`), Redis-backed replay caching, and paginated replay cursors. |

---

## 9. Conclusion

Krikbuzz Live demonstrates a production-oriented real-time architecture combining low-latency WebSocket streaming, deterministic cricket state management, strict anti-hallucination AI guardrails, multi-instance Redis Pub/Sub scaling, and offline-resilient PWA capabilities—verified end-to-end through automated contract, concurrency, and cloud deployment checks.
