import asyncio
import os
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from ai_digital_service.api import create_app
from ai_digital_service.archive import Archive
from ai_digital_service.queries import Queries, QueryBusy
from service_tests.redis_case import RedisCase


class QueryProtectionTests(RedisCase):
    path = "/v1/history/gold/day"

    def setUp(self):
        super().setUp()
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.archive = Archive(Path(folder) / "archive.db")

    def open(self, peer="127.0.0.1"):
        return self.http(create_app({}, archive=self.archive), peer)

    def test_two_instances_share_one_rolling_budget_even_for_cached_reads(self):
        clients = [self.open(), self.open("::ffff:127.0.0.1")]
        with ThreadPoolExecutor(max_workers=12) as pool:
            replies = list(pool.map(lambda i: clients[i % 2].get(self.path), range(40)))
        self.assertEqual(sum(r.status_code == 200 for r in replies), 30)
        limited = [r for r in replies if r.status_code == 429]
        self.assertEqual(len(limited), 10)
        self.assertTrue(all(1 <= int(r.headers["retry-after"]) <= 60 for r in limited))
        self.assertEqual(clients[0].get("/healthz").status_code, 200)

    def test_only_trusted_gateway_can_supply_client_and_ipv6_uses_64(self):
        os.environ["DIGITAL_GATEWAY_HOST"] = "127.0.0.1"
        gateway = self.open()
        other = self.open("192.0.2.55")
        for i in range(31):
            headers = {
                "X-Digital-Client": f"2001:db8:1::{i + 1}",
                "X-Forwarded-For": f"192.0.2.{i}",
            }
            self.assertEqual(
                gateway.get(self.path, headers=headers).status_code,
                200 if i < 30 else 429,
            )
            headers["X-Digital-Client"] = f"192.0.2.{i}"
            self.assertEqual(
                other.get(self.path, headers=headers).status_code,
                200 if i < 30 else 429,
            )
        self.assertEqual(
            gateway.get(
                self.path, headers={"X-Digital-Client": "2001:db8:2::1"}
            ).status_code,
            200,
        )

    def test_cold_reads_coalesce_across_instances_and_empty_reads_expire(self):
        clients = [self.open(), self.open("127.0.0.2")]
        start = threading.Barrier(16)

        def read(index):
            start.wait(timeout=4)
            return clients[index % 2].get(self.path)

        def slow(*_):
            time.sleep(0.06)
            return []

        with patch.object(self.archive, "forecasts", side_effect=slow) as fetch:
            with ThreadPoolExecutor(max_workers=16) as pool:
                batch = list(pool.map(read, range(16)))
            self.assertTrue(
                all(r.status_code == 200 and r.json() == {"items": []} for r in batch)
            )
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(self.open().get(self.path).json(), {"items": []})
            self.assertEqual(fetch.call_count, 1)
            keys = [
                key for key in self.db.scan_iter() if self.db.type(key) == b"string"
            ]
            self.assertEqual(len(keys), 1)
            self.assertTrue(0 < self.db.ttl(keys[0]) <= 6)
            self.db.delete(keys[0])
            self.assertEqual(clients[0].get(self.path).status_code, 200)
            self.assertEqual(fetch.call_count, 2)

    def test_redis_unavailable_does_not_flood_archive_or_block_health(self):
        os.environ["DIGITAL_REDIS_URL"] = self.url + ".missing"
        client = self.open()
        with (
            patch.object(
                self.archive, "forecasts", wraps=self.archive.forecasts
            ) as fetch,
            self.assertLogs("uvicorn.error", level="WARNING") as logs,
        ):
            for _ in range(5):
                r = client.get(self.path)
                self.assertEqual(r.status_code, 503)
                self.assertGreater(int(r.headers["retry-after"]), 0)
                self.assertNotIn(self.url, r.text)
            fetch.assert_not_called()
        self.assertEqual(len(logs.records), 1)
        self.assertNotIn(self.url, logs.output[0])
        self.assertEqual(client.get("/healthz").json(), {"status": "ok"})
        self.assertEqual(client.post("/healthz").status_code, 405)

    def test_redis_memory_limit_does_not_trigger_a_database_fallback(self):
        client = self.open()
        # Only this test class's private redis-server is affected.
        self.db.config_set("maxmemory", 1)
        try:
            with (
                patch.object(self.archive, "forecasts") as read,
                self.assertLogs("uvicorn.error", level="WARNING") as logs,
            ):
                r = client.get(self.path)
                self.assertEqual(r.status_code, 503)
                self.assertIn("retry-after", r.headers)
                self.assertIn("OutOfMemoryError", logs.output[0])
                read.assert_not_called()
            self.assertEqual(client.get("/healthz").status_code, 200)
        finally:
            self.db.config_set("maxmemory", 0)

    def test_only_successful_queries_are_cached_and_lease_is_fenced(self):
        a, b = self.open(), self.open()
        active, release = threading.Event(), threading.Event()

        def slow(*_):
            active.set()
            release.wait(timeout=3)
            return [{"value": "old"}]

        with ThreadPoolExecutor(max_workers=1) as pool:
            with patch.object(self.archive, "forecasts", side_effect=slow):
                old = pool.submit(a.get, self.path)
                self.assertTrue(active.wait(timeout=1))
            try:
                # Simulate a lease expiring while this reader is stalled.
                (lease,) = self.db.scan_iter(match="*:fill")
                self.assertGreater(self.db.pttl(lease), 2000)
                self.db.delete(lease)
                with patch.object(
                    self.archive, "forecasts", return_value=[{"value": "new"}]
                ):
                    self.assertEqual(
                        b.get(self.path).json(), {"items": [{"value": "new"}]}
                    )
            finally:
                release.set()
            self.assertEqual(old.result(timeout=2).status_code, 503)
        self.assertEqual(a.get(self.path).json(), {"items": [{"value": "new"}]})
        (key,) = [k for k in self.db.scan_iter() if self.db.type(k) == b"string"]
        self.assertTrue(18 <= self.db.ttl(key) <= 40)

    def test_refresh_serves_existing_archive_only_until_hard_expiry(self):
        a, b = self.open(), self.open()
        with patch.object(self.archive, "forecasts", return_value=[{"value": "warm"}]):
            expected = a.get(self.path).json()
        (key,) = [k for k in self.db.scan_iter() if self.db.type(k) == b"string"]
        self.db.expire(key, 4)
        start, release = threading.Event(), threading.Event()

        def changing(*_):
            start.set()
            release.wait(timeout=1.5)
            return [{"value": "new"}]

        with patch.object(self.archive, "forecasts", side_effect=changing) as read:
            try:
                self.assertEqual(a.get(self.path).json(), expected)
                self.assertTrue(start.wait(timeout=1))
                self.assertEqual(a.get(self.path).json(), expected)
                self.assertEqual(b.get(self.path).json(), expected)
                self.db.delete(key)
                self.assertEqual(b.get(self.path).status_code, 503)
            finally:
                release.set()
            for _ in range(50):
                if self.db.exists(key):
                    break
                time.sleep(0.01)
            self.assertEqual(a.get(self.path).json(), {"items": [{"value": "new"}]})
            read.assert_called_once()

    def test_cold_keys_are_bounded_and_do_not_starve_warm_hits(self):
        client = self.open()

        def small_machine():
            asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(4))

        client.portal.call(small_machine)
        self.assertEqual(client.get(self.path).status_code, 200)
        started = threading.Barrier(5)
        release = threading.Event()

        def blocked(*_):
            started.wait(timeout=2)
            release.wait(timeout=2)
            return [{"result": None}]

        with patch.object(self.archive, "forecasts", side_effect=blocked) as read:
            with ThreadPoolExecutor(max_workers=4) as pool:
                waiting = [
                    pool.submit(client.get, f"/v1/history/{name}/day")
                    for name in ("ndx", "sse", "silver", "star50")
                ]
                try:
                    started.wait(timeout=2)
                    self.assertEqual(
                        client.get("/v1/history/chinext/day").status_code, 503
                    )
                    self.assertEqual(client.get(self.path).status_code, 200)
                    self.assertEqual(client.get("/healthz").status_code, 200)
                    # The collector publishes with asyncio.to_thread even when all
                    # public read slots are in use.
                    published = threading.Event()
                    client.portal.start_task_soon(asyncio.to_thread, published.set)
                    self.assertTrue(published.wait(timeout=0.5))
                finally:
                    release.set()
            self.assertEqual(read.call_count, 4)
            self.assertTrue(all(w.result().status_code == 200 for w in waiting))

    def test_archive_failure_is_not_an_empty_success_or_an_immediate_retry(self):
        import sqlite3

        client = self.open()
        with patch.object(
            self.archive, "forecasts", side_effect=sqlite3.OperationalError("locked")
        ) as read:
            with self.assertLogs("uvicorn.error", level="WARNING"):
                response = client.get(self.path)
            self.assertEqual(response.status_code, 503)
            self.assertIn("retry-after", response.headers)
            self.assertEqual(client.get(self.path).status_code, 503)
            read.assert_called_once()

    def test_redis_stall_has_a_deadline_and_recovers_without_restart(self):
        client = self.open()
        self.db.client_pause(900)
        start = time.monotonic()
        with self.assertLogs("uvicorn.error", level="WARNING") as logs:
            for _ in range(4):
                response = client.get(self.path)
                self.assertEqual(response.status_code, 503)
                self.assertIn("retry-after", response.headers)
        self.assertEqual(len(logs.records), 1)
        self.assertEqual(client.get("/healthz").status_code, 200)
        self.assertLess(time.monotonic() - start, 0.8)
        time.sleep(2.05)
        self.assertEqual(client.get(self.path).status_code, 200)

    def test_recovery_shares_only_the_probe_not_the_quota(self):
        async def batch(queries):
            queries.paused_until = time.monotonic() - 1
            return await asyncio.gather(
                *(queries.retry_after("192.0.2.1") for _ in range(40)),
                return_exceptions=True,
            )

        async def exercise():
            queries = Queries()
            try:
                with (
                    patch.object(
                        queries.redis, "execute_command", side_effect=OSError
                    ) as send,
                    self.assertLogs("uvicorn.error", level="WARNING"),
                ):
                    failures = await batch(queries)
                    self.assertTrue(all(isinstance(e, QueryBusy) for e in failures))
                    send.assert_awaited_once()
                recovered = await batch(queries)
                self.assertEqual(recovered.count(0), 30)
                self.assertEqual(
                    sum(isinstance(x, int) and x > 0 for x in recovered), 10
                )
            finally:
                await queries.close()

        asyncio.run(exercise())
