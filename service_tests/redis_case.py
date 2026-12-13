"""A private, disposable Redis. No TCP listener and no developer database."""

import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import redis
from starlette.testclient import TestClient


class RedisCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = tempfile.TemporaryDirectory()
        cls.addClassCleanup(root.cleanup)
        socket = Path(root.name) / "redis.sock"
        cls.url = f"unix://{socket}"
        server = subprocess.Popen(
            [
                "redis-server",
                "--dir",
                root.name,
                "--port",
                "0",
                "--unixsocket",
                str(socket),
                "--unixsocketperm",
                "700",
                "--save",
                "",
                "--appendonly",
                "no",
                "--loglevel",
                "warning",
            ],
            stdout=subprocess.DEVNULL,
        )

        def stop():
            server.terminate()
            try:
                server.wait(timeout=3)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()

        cls.addClassCleanup(stop)
        cls.db = redis.Redis.from_url(cls.url, socket_timeout=2)
        cls.addClassCleanup(cls.db.close)
        for _ in range(200):
            if socket.exists() and cls.db.ping():
                return
            if server.poll() is not None:
                break
            time.sleep(0.01)
        raise RuntimeError("isolated redis-server did not start")

    def setUp(self):
        self.db.flushdb()
        self.enterContext(
            patch.dict(os.environ, DIGITAL_REDIS_URL=self.url, DIGITAL_GATEWAY_HOST="")
        )

    def http(self, app, host="127.0.0.1"):
        return self.enterContext(TestClient(app, client=(host, 4000)))
