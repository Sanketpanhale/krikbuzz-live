# Architecture — Krikbuzz Live

This document describes the system architecture, data flows, concurrency controls, AI grounding pipeline, and horizontal scaling design of **Krikbuzz Live**.

- **Live App**: https://krikbuzz-live-7b0a.onrender.com/
- **Repository**: https://github.com/Sanketpanhale/krikbuzz-live

---

## 1. System Topology

```mermaid
flowchart TB
    subgraph Clients["Client Layer (Mobile-First PWA)"]
        Browser["Browser / Installed PWA (static/index.html, app.js)"]
        SW["Service Worker + Cache Storage (static/sw.js)"]
        Browser <--> SW
    end

    subgraph Edge["Edge / Load Balancer (Multi-Instance G1)"]
        Nginx["Nginx Reverse Proxy & WS Upgrade (nginx.conf)"]
    end

    subgraph AppNodes["Stateless Application Instances (FastAPI + Uvicorn)"]
        API["REST API Router (app/main.py)"]
        Hub["MatchPubSubHub (app/pubsub.py)"]
        Auth["Auth & RBAC (app/auth.py)"]
        Rate["SlidingWindowRateLimiter (app/ratelimit.py)"]
        Cricket["Cricket Rules Engine (app/cricket.py)"]
        AI["Grounded AIService (app/ai.py)"]
        Sim["MatchSimulator Loop (app/simulator.py)"]
    end

    subgraph Storage["State, Messaging & External AI"]
        SQLite[("SQLite WAL Database (app/db.py)")]
        Redis[("Redis Pub/Sub & Rate-Limit Store")]
        Gemini["Google Gemini Interactions API (Optional)"]
    end

    Browser -->|HTTPS REST| Edge
    Browser <-->|WSS /ws?matchId=id&since=seq| Edge
    Edge --> API
    Edge --> Hub

    API --> Auth
    API --> Rate
    API --> Cricket
    API --> AI
    Sim --> Cricket
    Sim --> Hub
    Sim -. non-blocking async task .-> AI

    Cricket --> SQLite
    AI --> SQLite
    AI -. optional .-> Gemini
    Hub <-->|krikbuzz:match:*| Redis
    Rate <-->|ZSET sliding window| Redis
```

---

## 2. Module Responsibilities

| Module | File | Responsibility |
|---|---|---|
| **API & Lifecycle** | [app/main.py](app/main.py) | FastAPI app factory (`create_app`), lifespan bootstrap, REST endpoints, `/ws` endpoint, static & PWA routes (`/`, `/sw.js`, `/manifest.webmanifest`). |
| **Configuration** | [app/config.py](app/config.py) | Loads environment settings (`.env`), instance ID, DB path, `REDIS_URL`, `GEMINI_API_KEY`, simulator cadence, and seeded account config. |
| **Persistence** | [app/db.py](app/db.py) | Async SQLite (`aiosqlite`) configured with `WAL` mode, `foreign_keys = ON`, `busy_timeout = 5000`, and serialized `BEGIN IMMEDIATE` write transactions (`write_tx`). |
| **Authentication & RBAC** | [app/auth.py](app/auth.py) | Per-user salted `scrypt` password hashing, `hmac.compare_digest` verification, HS256 JWT Bearer tokens, `role="fan"` enforcement on signup, and `require_admin` guard. |
| **Cricket Engine** | [app/cricket.py](app/cricket.py) | Atomic ball recording (`record_delivery`), legal vs extra deliveries (`wide`, `noball`, `bye`, `legbye`), overs/run-rate math, scorecards, over prediction locking, and `10/3/0` scoring. |
| **Ball Simulator** | [app/simulator.py](app/simulator.py) | Background task emitting a realistic delivery every `~2.2s` for match `"demo"`, triggering innings transitions, 3-highlight summaries, and infinite match-cycle resets with monotonic `seq`. |
| **Realtime Hub** | [app/pubsub.py](app/pubsub.py) | Per-match subscriber `asyncio.Queue` registry, gap-free/deduped reconnect replay (`stream_match`), and Redis Pub/Sub relay (`_redis_listen_loop`) with `origin` loop suppression. |
| **Rate Limiter** | [app/ratelimit.py](app/ratelimit.py) | Sliding-window rate limiter (`5` requests / `10s`) supporting both Redis sorted-set pipelines and in-memory fallback (`consume=False` pre-check before moderation). |
| **Grounded AI** | [app/ai.py](app/ai.py) | Non-blocking single-ball commentary, *"Ask the Match"* Q&A, chat abuse moderation (`422`), and 3-highlight innings summaries with `verify_numeric_grounding` guardrails. |
| **PWA Client** | [static/app.js](static/app.js), [static/sw.js](static/sw.js) | State hydration, WS exponential backoff reconnect (`?since=`), offline scorecard snapshot (`localStorage` + Cache Storage), wicket notifications, and Web Speech voice Q&A. |

---

## 3. Core Data Flows

### 3.1 Live Ball Delivery & Non-Blocking AI Commentary

```mermaid
sequenceDiagram
    participant Sim as MatchSimulator
    participant DB as SQLite WAL
    participant Hub as MatchPubSubHub
    participant Clients as Connected Fans (WS)
    participant AI as Gemini / Grounded AI

    Sim->>DB: BEGIN IMMEDIATE: increment seq, insert ball, score over if 6th legal ball
    DB-->>Sim: Committed ball (seq = N)
    Sim->>Hub: publish("ball", ballPayload)
    Hub-->>Clients: Fan-out {"type": "ball", "seq": N, ...} (< 1s)
    Sim--)AI: asyncio.create_task(generate_ball_commentary(singleBallJSON))
    Note over Sim,Clients: Live feed never waits on LLM network latency
    AI-->>Sim: 1-line grounded commentary (verified against singleBallJSON)
    Sim->>DB: UPDATE balls SET commentary = ... WHERE seq = N
    Sim->>Hub: publish("commentary", {seq: N, commentary})
    Hub-->>Clients: Push live commentary update for seq N
```

### 3.2 Gap-Free, Duplicate-Free Reconnect Replay

```mermaid
sequenceDiagram
    participant Fan as Reconnecting Fan
    participant Hub as MatchPubSubHub
    participant DB as SQLite WAL

    Fan->>Hub: WS /ws?matchId=demo&since=42
    Hub->>Hub: Register bounded asyncio.Queue FIRST
    Hub->>DB: SELECT * FROM balls WHERE seq > 42 ORDER BY seq ASC
    DB-->>Hub: Historical balls [43, 44, 45]
    Hub-->>Fan: Send ball 43, 44, 45 (last_sent_seq = 45)
    Note over Hub: Ball 46 arrived in queue during DB query
    Hub->>Hub: Drain queue: skip if seq <= last_sent_seq
    alt seq > last_sent_seq + 1
        Hub->>DB: Backfill missing seq range from DB
        Hub-->>Fan: Send missing balls in ascending order
    end
    Hub-->>Fan: Send live ball 46 (last_sent_seq = 46)
```

---

## 4. Database Schema & Concurrency

```mermaid
erDiagram
    users ||--o{ predictions : places
    users ||--o{ chat_messages : writes
    matches ||--o{ balls : contains
    matches ||--o{ predictions : scopes
    matches ||--o{ chat_messages : scopes
    matches ||--o{ innings_summaries : produces

    users {
        int id PK
        string email UK
        string name
        string password_hash
        string role
    }
    matches {
        string id PK
        string status
        int current_cycle
        int current_innings
        int latest_seq
        int max_overs
        int paused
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
    push_subscriptions {
        int id PK
        int user_id
        string endpoint UK
        string payload_json
    }
```

### Integrity Guarantees
- **Sequence Monotonicity**: `matches.latest_seq` increments strictly inside `write_tx()` (`BEGIN IMMEDIATE`), protected by `UNIQUE(match_id, seq)` on `balls`. When `"demo"` loops into a new `current_cycle`, `seq` continues incrementing forever so reconnecting clients never see resetting sequence numbers.
- **No Double Predictions**: Enforced both by application validation and `UNIQUE(match_id, cycle, user_id, innings, over_number)` on `predictions`. Over lock checks query whether any delivery row exists for `(match_id, cycle, innings, over_number)` before accepting a pick.

---

## 5. Grounded AI & Moderation Pipeline

1. **Single-Ball Commentary (`M6a`)**: Prompts receive **only** that single ball's JSON (`ballLabel`, `batsman`, `bowler`, `runs`, `extraType`, `wicketType`, `shotZone`)—never player career records or match totals.
2. **Ask the Match (`M6b`)**:
   - `build_match_facts` aggregates exact ground-truth figures directly from SQLite (`balls`, `predictions`, `innings_summaries`).
   - Out-of-scope queries (career averages, IPL history, ball speeds km/h, weather, future outcomes) are explicitly refused.
   - `verify_numeric_grounding` extracts every numeric token (`\b\d+(?:\.\d+)?\b`) from any Gemini output and verifies it is a subset of numbers present in `MatchFacts`. Any fabricated number triggers immediate rejection and replacement with the deterministic grounded answer or explicit refusal.
3. **Chat Moderation & Rate Limiting (`M5`)**:
   - `SlidingWindowRateLimiter` performs a `consume=False` pre-check (`5 msgs / 10s` -> `429`), then `moderate_chat` screens abuse (`422`), and only accepted messages consume quota (`consume=True`) and persist/broadcast.

---

## 6. Multi-Instance Scaling & 100k-Fan Bottlenecks

### Current Multi-Instance Design (`G1`)
- [docker-compose.yml](docker-compose.yml) runs `redis:7-alpine`, `app1` (`ENABLE_SIMULATOR=true`), `app2` (`ENABLE_SIMULATOR=false`), and `nginx` ([nginx.conf](nginx.conf)) with HTTP/WebSocket upgrades.
- `MatchPubSubHub.publish` dispatches locally immediately for `< 1ms` local delivery and publishes an envelope stamped with `origin = instance_id` to Redis (`krikbuzz:match:*`). Remote nodes receive and dispatch it locally while skipping self-originated messages.

### What Breaks First at 100,000 Concurrent Fans
1. **Single-Process JSON Serialization & WS Event Loop**: Calling `ws.send_json` 100,000 times per ball serializes JSON repeatedly and saturates a single Python event loop.
   - *Fix*: Pre-serialize each ball event once to UTF-8 bytes per node, shard connections horizontally across 20–50 stateless WS gateway pods behind L4/L7 load balancers using Redis/NATS Pub/Sub, and drop slow consumers via bounded queues.
2. **SQLite Write Serialization & Full-Cycle Read Aggregation**: SQLite permits one writer at a time, and `get_match_detail` aggregates cycle balls on read.
   - *Fix*: Migrate primary storage to **PostgreSQL**, cache precomputed scorecard JSON and a recent-ball ring buffer (`ZRANGEBYSCORE`) in **Redis**, and place short-TTL micro-caching in front of `GET /api/matches` and `/leaderboard`.
3. **Reconnect Thundering Herd**: Simultaneous reconnects after a mobile network blip spike `?since=` database reads.
   - *Fix*: Jittered exponential backoff on clients (implemented in [static/app.js](static/app.js)), Redis-backed replay caching, and bounded replay page sizes.
