from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict
from typing import Any, Awaitable, Callable, Optional

import redis.asyncio as aioredis
from fastapi import WebSocket, WebSocketDisconnect

logger = logging.getLogger("krikbuzz.pubsub")


class MatchPubSubHub:
    """In-process WebSocket fan-out hub with optional Redis Pub/Sub cross-instance relay."""

    def __init__(self, instance_id: str, redis_url: str = "") -> None:
        self.instance_id = instance_id
        self.redis_url = redis_url
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)
        self._redis: Optional[aioredis.Redis] = None
        self._pubsub: Optional[aioredis.client.PubSub] = None
        self._listener_task: Optional[asyncio.Task[None]] = None
        self.redis_connected: bool = False

    async def start(self) -> Optional[aioredis.Redis]:
        if not self.redis_url:
            return None
        try:
            self._redis = aioredis.from_url(
                self.redis_url,
                decode_responses=True,
                socket_connect_timeout=3.0,
            )
            await self._redis.ping()
            self._pubsub = self._redis.pubsub()
            await self._pubsub.psubscribe("krikbuzz:match:*")
            self._listener_task = asyncio.create_task(self._redis_listen_loop())
            self.redis_connected = True
            logger.info("Redis Pub/Sub connected at %s (instance=%s)", self.redis_url, self.instance_id)
            return self._redis
        except Exception as exc:
            logger.warning("Redis unavailable (%s); running single-instance local hub: %s", self.redis_url, exc)
            self._redis = None
            self._pubsub = None
            self.redis_connected = False
            return None

    async def stop(self) -> None:
        if self._listener_task is not None:
            self._listener_task.cancel()
            try:
                await self._listener_task
            except asyncio.CancelledError:
                pass
        if self._pubsub is not None:
            try:
                await self._pubsub.aclose()
            except Exception:
                pass
        if self._redis is not None:
            try:
                await self._redis.aclose()
            except Exception:
                pass
        self.redis_connected = False

    def subscribe(self, match_id: str) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=2048)
        self._subscribers[match_id].add(queue)
        return queue

    def unsubscribe(self, match_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        subs = self._subscribers.get(match_id)
        if not subs:
            return
        subs.discard(queue)
        if not subs:
            self._subscribers.pop(match_id, None)

    def subscriber_count(self, match_id: Optional[str] = None) -> int:
        if match_id is not None:
            return len(self._subscribers.get(match_id, ()))
        return sum(len(s) for s in self._subscribers.values())

    def _local_dispatch(self, match_id: str, payload: dict[str, Any]) -> None:
        subs = list(self._subscribers.get(match_id, ()))
        for queue in subs:
            if queue.full():
                try:
                    # Drop oldest non-critical item or signal overflow so slow client never stalls hub
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:
                pass

    async def publish(self, match_id: str, payload: dict[str, Any]) -> None:
        # Dispatch locally immediately for sub-millisecond delivery on origin instance
        self._local_dispatch(match_id, payload)

        if self._redis is not None:
            envelope = {
                "origin": self.instance_id,
                "matchId": match_id,
                "payload": payload,
            }
            try:
                await self._redis.publish(f"krikbuzz:match:{match_id}", json.dumps(envelope))
            except Exception as exc:
                logger.warning("Redis publish failed: %s", exc)

    async def _redis_listen_loop(self) -> None:
        assert self._pubsub is not None
        while True:
            try:
                message = await self._pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if not message:
                    await asyncio.sleep(0.01)
                    continue
                raw = message.get("data")
                if not isinstance(raw, str):
                    continue
                envelope = json.loads(raw)
                if envelope.get("origin") == self.instance_id:
                    continue
                match_id = envelope.get("matchId")
                payload = envelope.get("payload")
                if isinstance(match_id, str) and isinstance(payload, dict):
                    self._local_dispatch(match_id, payload)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Redis listener error: %s", exc)
                await asyncio.sleep(0.25)

    async def stream_match(
        self,
        websocket: WebSocket,
        match_id: str,
        since: Optional[int],
        fetch_balls_since: Callable[[str, int], Awaitable[list[dict[str, Any]]]],
        get_latest_seq: Callable[[str], Awaitable[int]],
    ) -> None:
        """
        Gap-free, duplicate-free, strictly ordered replay + live WebSocket stream.
        1. Register subscriber queue FIRST so no live event is missed during DB query.
        2. Query DB for balls with seq > since (if since is provided) and send in ascending seq order.
        3. Drain queue: skip any ball with seq <= last_sent_seq (dedup), and backfill from DB if seq > last_sent_seq + 1.
        """
        queue = self.subscribe(match_id)
        try:
            if since is not None:
                last_sent_seq = max(0, since)
                replay = await fetch_balls_since(match_id, last_sent_seq)
                for ball in replay:
                    msg = {"type": "ball", **ball}
                    await websocket.send_json(msg)
                    last_sent_seq = int(ball["seq"])
            else:
                last_sent_seq = await get_latest_seq(match_id)

            async def sender_loop() -> None:
                nonlocal last_sent_seq
                while True:
                    event = await queue.get()
                    etype = event.get("type")
                    if etype == "ball":
                        seq = int(event["seq"])
                        if seq <= last_sent_seq:
                            continue
                        if seq > last_sent_seq + 1:
                            gap_balls = await fetch_balls_since(match_id, last_sent_seq)
                            for gb in gap_balls:
                                gseq = int(gb["seq"])
                                if last_sent_seq < gseq < seq:
                                    await websocket.send_json({"type": "ball", **gb})
                                    last_sent_seq = gseq
                        await websocket.send_json(event)
                        last_sent_seq = seq
                    else:
                        if etype == "match_reset" and isinstance(event.get("seq"), int):
                            last_sent_seq = max(last_sent_seq, int(event["seq"]))
                        await websocket.send_json(event)

            async def receiver_loop() -> None:
                while True:
                    raw = await websocket.receive_text()
                    # Allow client heartbeat ping or manual catch-up request
                    try:
                        data = json.loads(raw)
                    except Exception:
                        continue
                    if isinstance(data, dict) and data.get("type") == "ping":
                        await websocket.send_json({"type": "pong"})

            sender_task = asyncio.create_task(sender_loop())
            receiver_task = asyncio.create_task(receiver_loop())
            done, pending = await asyncio.wait(
                {sender_task, receiver_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            for task in done:
                exc = task.exception()
                if exc and not isinstance(exc, (WebSocketDisconnect, asyncio.CancelledError)):
                    raise exc
        except WebSocketDisconnect:
            pass
        finally:
            self.unsubscribe(match_id, queue)
