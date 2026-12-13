"""Bounded public reads. Redis holds quotas and disposable archive responses only."""

import asyncio
import hashlib
import ipaddress
import logging
import os
import random
import secrets
import socket
import sqlite3
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from .instruments import MODEL

LOG = logging.getLogger("uvicorn.error")
PREFIX = "digital:{queries}:"
WINDOW = 60
PER_PEER = 30
TOTAL = 600
MAX_READS = 4

# All instances share one clock. Rejected hits allocate no keys and do not
# prolong anyone's window. The request ID distinguishes simultaneous arrivals.
_ADMIT = """
local t = redis.call('TIME')
local now = t[1]*1000 + math.floor(t[2]/1000)
local window = tonumber(ARGV[1])*1000
local wait = 0
for i, key in ipairs(KEYS) do
    redis.call('ZREMRANGEBYSCORE', key, '-inf', now-window)
    if redis.call('ZCARD', key) >= tonumber(ARGV[i+1]) then
        local first = redis.call('ZRANGE',key,0,0,'WITHSCORES')
        wait = math.max(wait, tonumber(first[2]) + window - now)
    end
end
if wait > 0 then return math.ceil(wait/1000) end
for _,key in ipairs(KEYS) do
    redis.call('ZADD', key, now, ARGV[4])
    redis.call('PEXPIRE', key, window)
end
return 0
"""

# Take a short lease only on a miss or in the final five seconds of a positive
# entry. Other replicas can keep using the entry until its hard TTL.
_READ = """
local hit = redis.call('GET', KEYS[1])
if hit and (hit == '' or redis.call('PTTL', KEYS[1]) > 5000) then
    return {0,hit}
end
if redis.call('SET', KEYS[2], ARGV[1], 'NX', 'PX', 4000) then
    return {1,hit}
end
return {0,hit}
"""

# A delayed reader must never replace a newer fill or release its lease.
_STORE = """
if redis.call('GET',KEYS[2]) ~= ARGV[1] then return 0 end
redis.call('SET',KEYS[1],ARGV[2],'EX',ARGV[3])
redis.call('DEL',KEYS[2])
return 1
"""


class QueryBusy(Exception):
    """Admission or a bounded archive read is temporarily unavailable."""


class Gateway:
    """Only the named gateway on the isolated network can assert an address."""

    def __init__(self, host: str):
        self.host = host
        self.expires = 0.0
        self.lookup: asyncio.Task | None = None

    async def _resolve(self) -> set[str]:
        loop = asyncio.get_running_loop()
        try:
            rows = await asyncio.wait_for(
                loop.getaddrinfo(self.host, None, type=socket.SOCK_STREAM), 0.25
            )
        except (OSError, asyncio.TimeoutError):
            self.expires = time.monotonic() + random.uniform(1, 2)
            LOG.warning("Digital gateway address lookup unavailable")
            return set()
        return {row[4][0] for row in rows}

    async def peer(self, host: str, asserted: str | None) -> str:
        if self.host and asserted is not None:
            if time.monotonic() >= self.expires or self.lookup is None:
                self.lookup = asyncio.create_task(self._resolve())
                self.expires = time.monotonic() + 30
            addresses = await asyncio.shield(self.lookup)
            if not addresses:
                raise QueryBusy
            if host in addresses:
                host = asserted
        address = ipaddress.ip_address(host)
        if isinstance(address, ipaddress.IPv6Address):
            return str(
                address.ipv4_mapped
                or ipaddress.IPv6Network((address, 64), strict=False)
            )
        return str(address)


class Queries:
    def __init__(self):
        self.redis = Redis.from_url(
            os.environ["DIGITAL_REDIS_URL"],
            socket_connect_timeout=0.15,
            socket_timeout=0.2,
            max_connections=128,
            retry=Retry(NoBackoff(), 0),
        )
        self.gateway = Gateway(os.environ.get("DIGITAL_GATEWAY_HOST", ""))
        # The collector and the timed publisher use the loop's default executor.
        self.readers = ThreadPoolExecutor(
            max_workers=MAX_READS, thread_name_prefix="archive"
        )
        self.paused_until = 0.0
        self.probe: asyncio.Event | None = None
        self.pending: dict[str, asyncio.Task[bytes]] = {}
        self.refreshing: set[asyncio.Task[bytes]] = set()

    async def close(self) -> None:
        tasks = [*self.pending.values(), *self.refreshing]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.readers.shutdown(wait=False, cancel_futures=True)
        await self.redis.aclose()

    async def _command(self, *args):
        if time.monotonic() < self.paused_until:
            raise QueryBusy
        # Share one bounded recovery attempt. After it succeeds, each request
        # must still run its own command (especially quota admission).
        probe = None
        if self.probe is not None:
            await self.probe.wait()
            if self.paused_until:
                raise QueryBusy
        elif self.paused_until:
            self.probe = probe = asyncio.Event()
        try:
            result = await asyncio.wait_for(self.redis.execute_command(*args), 0.35)
            if probe:
                self.paused_until = 0
            return result
        except (RedisError, OSError, asyncio.TimeoutError) as error:
            if not self.paused_until or probe:
                LOG.warning("Digital Redis unavailable (%s)", type(error).__name__)
            self.paused_until = time.monotonic() + random.uniform(1, 2)
            raise QueryBusy from error
        finally:
            if probe:
                self.probe = None
                probe.set()

    async def retry_after(self, peer: str) -> int:
        key = hashlib.blake2s(peer.encode(), digest_size=12).hexdigest()
        return await self._command(
            "EVAL",
            _ADMIT,
            2,
            PREFIX + "total",
            PREFIX + "peer:" + key,
            WINDOW,
            TOTAL,
            PER_PEER,
            secrets.token_hex(12),
        )

    async def cached(self, path: str, load: Callable[[], bytes]) -> bytes:
        key = PREFIX + MODEL + ":" + path
        task = self.pending.get(key)
        if task is None:
            if len(self.pending) + len(self.refreshing) >= MAX_READS:
                # Never queue behind unrelated misses. Existing hits can still return.
                hit = await self._command("GET", key)
                if hit is None:
                    raise QueryBusy
                return hit
            task = asyncio.create_task(self._read(key, load))
            self.pending[key] = task
            task.add_done_callback(lambda done: self._finished(done, key))
        try:
            # Client cancellation cannot free a slot while its SQLite read is running.
            return await asyncio.wait_for(asyncio.shield(task), 2.75)
        except asyncio.TimeoutError as error:
            raise QueryBusy from error

    def _finished(self, task: asyncio.Task, key: str | None = None) -> None:
        if key is not None:
            del self.pending[key]
        else:
            self.refreshing.discard(task)
        if not task.cancelled():
            error = task.exception()
            if error and not isinstance(error, QueryBusy):
                LOG.error("Digital archive cache failed", exc_info=error)

    async def _read(self, key: str, load: Callable[[], bytes]) -> bytes:
        lock = key + ":fill"
        token = secrets.token_hex(16)
        owner, body = await self._command("EVAL", _READ, 2, key, lock, token)
        if body is not None:
            if owner:
                task = asyncio.create_task(self._fill(key, lock, token, load))
                self.refreshing.add(task)
                task.add_done_callback(self._finished)
            return body
        if not owner:
            # One waiter per replica, never a polling loop per HTTP request.
            for delay in (0.04, 0.08, 0.16):
                await asyncio.sleep(random.uniform(delay / 2, delay))
                body = await self._command("GET", key)
                if body is not None:
                    return body
            raise QueryBusy
        return await self._fill(key, lock, token, load)

    async def _fill(
        self, key: str, lock: str, token: str, load: Callable[[], bytes]
    ) -> bytes:
        try:
            body = await asyncio.get_running_loop().run_in_executor(self.readers, load)
        except sqlite3.Error as error:
            # Keep the expiring lease as a cooldown on failed reads.
            LOG.warning("Digital archive read failed (%s)", type(error).__name__)
            raise QueryBusy from error
        ttl = random.randint(20, 40) if body else random.randint(3, 6)
        if not await self._command("EVAL", _STORE, 2, key, lock, token, body, ttl):
            raise QueryBusy
        return body
