"""
Lightweight pure-Python RESP2 Pub/Sub & Sorted-Set broker for local multi-instance
testing on machines without Docker or redis-server installed.
Compatible with redis.asyncio PubSub (`PSUBSCRIBE`, `PUBLISH`, `PING`, `HELLO`, `CLIENT`).
"""
from __future__ import annotations

import asyncio
import fnmatch
import time
from collections import defaultdict
from typing import Any


def encode_resp(val: Any) -> bytes:
    if val is None:
        return b"$-1\r\n"
    if isinstance(val, int):
        return f":{val}\r\n".encode("utf-8")
    if isinstance(val, bytes):
        return f"${len(val)}\r\n".encode("utf-8") + val + b"\r\n"
    if isinstance(val, str):
        raw = val.encode("utf-8")
        return f"${len(raw)}\r\n".encode("utf-8") + raw + b"\r\n"
    if isinstance(val, tuple) and len(val) == 2 and val[0] == "simple":
        return f"+{val[1]}\r\n".encode("utf-8")
    if isinstance(val, tuple) and len(val) == 2 and val[0] == "error":
        return f"-{val[1]}\r\n".encode("utf-8")
    if isinstance(val, list):
        parts = [f"*{len(val)}\r\n".encode("utf-8")]
        for item in val:
            parts.append(encode_resp(item))
        return b"".join(parts)
    if isinstance(val, dict):
        # RESP2 map as flat array
        flat: list[Any] = []
        for k, v in val.items():
            flat.extend([k, v])
        return encode_resp(flat)
    return encode_resp(str(val))


async def read_resp_command(reader: asyncio.StreamReader) -> list[str] | None:
    line = await reader.readline()
    if not line:
        return None
    if line.startswith(b"*"):
        count = int(line[1:].strip())
        items: list[str] = []
        for _ in range(count):
            hdr = await reader.readline()
            if not hdr:
                return None
            if hdr.startswith(b"$"):
                length = int(hdr[1:].strip())
                data = await reader.readexactly(length)
                await reader.readexactly(2)  # \r\n
                items.append(data.decode("utf-8", errors="replace"))
            else:
                items.append(hdr.decode("utf-8", errors="replace").strip())
        return items
    return line.decode("utf-8", errors="replace").strip().split()


class MiniRedisBroker:
    def __init__(self) -> None:
        self.channels: dict[str, set[asyncio.StreamWriter]] = defaultdict(set)
        self.patterns: dict[str, set[asyncio.StreamWriter]] = defaultdict(set)
        self.zsets: dict[str, dict[str, float]] = defaultdict(dict)
        self.expires: dict[str, float] = {}

    async def handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        subscribed_channels: set[str] = set()
        subscribed_patterns: set[str] = set()
        in_tx = False
        tx_queue: list[list[str]] = []

        try:
            while True:
                cmd_parts = await read_resp_command(reader)
                if not cmd_parts:
                    break
                cmd = cmd_parts[0].upper()

                if cmd == "MULTI":
                    in_tx = True
                    tx_queue.clear()
                    writer.write(encode_resp(("simple", "OK")))
                    await writer.drain()
                    continue
                if cmd == "EXEC":
                    in_tx = False
                    results = [await self._exec_single(q, writer, subscribed_channels, subscribed_patterns) for q in tx_queue]
                    tx_queue.clear()
                    writer.write(encode_resp(results))
                    await writer.drain()
                    continue
                if in_tx:
                    tx_queue.append(cmd_parts)
                    writer.write(encode_resp(("simple", "QUEUED")))
                    await writer.drain()
                    continue

                if cmd in ("SUBSCRIBE", "PSUBSCRIBE"):
                    is_pat = cmd == "PSUBSCRIBE"
                    targets = cmd_parts[1:]
                    for tgt in targets:
                        if is_pat:
                            self.patterns[tgt].add(writer)
                            subscribed_patterns.add(tgt)
                            total = len(subscribed_channels) + len(subscribed_patterns)
                            writer.write(encode_resp(["psubscribe", tgt, total]))
                        else:
                            self.channels[tgt].add(writer)
                            subscribed_channels.add(tgt)
                            total = len(subscribed_channels) + len(subscribed_patterns)
                            writer.write(encode_resp(["subscribe", tgt, total]))
                    await writer.drain()
                    continue

                resp = await self._exec_single(cmd_parts, writer, subscribed_channels, subscribed_patterns)
                if resp == "__QUIT__":
                    writer.write(encode_resp(("simple", "OK")))
                    await writer.drain()
                    break
                writer.write(encode_resp(resp))
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            for ch in subscribed_channels:
                self.channels[ch].discard(writer)
            for pat in subscribed_patterns:
                self.patterns[pat].discard(writer)
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    def _cleanup_zset(self, key: str) -> None:
        exp = self.expires.get(key)
        if exp is not None and time.time() > exp:
            self.zsets.pop(key, None)
            self.expires.pop(key, None)

    async def _exec_single(
        self,
        parts: list[str],
        writer: asyncio.StreamWriter,
        sub_ch: set[str],
        sub_pat: set[str],
    ) -> Any:
        cmd = parts[0].upper()
        if cmd == "PING":
            return ("simple", parts[1] if len(parts) > 1 else "PONG")
        if cmd == "QUIT":
            return "__QUIT__"
        if cmd in ("CLIENT", "AUTH", "SELECT"):
            return ("simple", "OK")
        if cmd == "HELLO":
            return ("error", "ERR unknown command 'HELLO'")
        if cmd == "PUBLISH" and len(parts) >= 3:
            channel, msg = parts[1], parts[2]
            delivered = 0
            for w in list(self.channels.get(channel, ())):
                try:
                    w.write(encode_resp(["message", channel, msg]))
                    await w.drain()
                    delivered += 1
                except Exception:
                    self.channels[channel].discard(w)
            for pat, writers in list(self.patterns.items()):
                if fnmatch.fnmatch(channel, pat):
                    for w in list(writers):
                        try:
                            w.write(encode_resp(["pmessage", pat, channel, msg]))
                            await w.drain()
                            delivered += 1
                        except Exception:
                            writers.discard(w)
            return delivered
        if cmd == "ZREMRANGEBYSCORE" and len(parts) >= 4:
            key, smin, smax = parts[1], parts[2], parts[3]
            self._cleanup_zset(key)
            lo = float("-inf") if smin == "-inf" else float(smin)
            hi = float("inf") if smax == "+inf" else float(smax)
            zs = self.zsets[key]
            to_del = [m for m, sc in zs.items() if lo <= sc <= hi]
            for m in to_del:
                del zs[m]
            return len(to_del)
        if cmd == "ZCARD" and len(parts) >= 2:
            key = parts[1]
            self._cleanup_zset(key)
            return len(self.zsets[key])
        if cmd == "ZRANGE" and len(parts) >= 4:
            key = parts[1]
            self._cleanup_zset(key)
            start, stop = int(parts[2]), int(parts[3])
            withscores = len(parts) > 4 and parts[4].upper() == "WITHSCORES"
            items = sorted(self.zsets[key].items(), key=lambda kv: kv[1])
            if stop == -1:
                sliced = items[start:]
            else:
                sliced = items[start : stop + 1]
            if not withscores:
                return [k for k, _ in sliced]
            out: list[str] = []
            for k, sc in sliced:
                out.extend([k, str(sc)])
            return out
        if cmd == "ZADD" and len(parts) >= 4:
            key = parts[1]
            self._cleanup_zset(key)
            score = float(parts[2])
            member = parts[3]
            added = 0 if member in self.zsets[key] else 1
            self.zsets[key][member] = score
            return added
        if cmd == "EXPIRE" and len(parts) >= 3:
            key = parts[1]
            self.expires[key] = time.time() + float(parts[2])
            return 1
        return ("simple", "OK")


async def run_broker(host: str = "127.0.0.1", port: int = 16379) -> asyncio.Server:
    broker = MiniRedisBroker()
    return await asyncio.start_server(broker.handle_client, host, port)


async def main() -> None:
    import sys

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 16379
    server = await run_broker("127.0.0.1", port)
    print(f"Mini Redis Pub/Sub broker listening on 127.0.0.1:{port}", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
