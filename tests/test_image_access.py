"""P0 behavior and concurrency tests; temporary SQLite and a synchronous fake SDK only.

Run: python -m unittest tests.test_image_access -v
The benchmark reports burst-to-response latency (including dispatch waiting).
Probe latency starts at its intended dispatch time, so event-loop starvation
cannot disappear from the measurement when the test client shares that loop.
"""
import asyncio
import json
import logging
import math
import os
import statistics
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import anyio.to_thread
import httpx
from fastapi import Depends, FastAPI

with patch("dotenv.load_dotenv"):
    from backend import auth, database, main
from backend.image_storage import TosStorageClient, TosStorageConfig, TosStorageConfigError
from tests.test_generation_delete import ClosingConnection
import sqlite3


class MissingObject(Exception):
    status_code = 404
    code = "NoSuchKey"


class FakeSDK:
    def __init__(self):
        self.delay = 0
        self.objects = set()
        self.head_calls = []
        self.sign_calls = []
        self.active = 0
        self.peak = 0
        self.lock = threading.Lock()
        self.head_error = None
        self.sign_error = None

    def head_object(self, bucket, key):
        with self.lock:
            self.head_calls.append(key)
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            time.sleep(self.delay)
            if self.head_error:
                raise self.head_error
            if key not in self.objects:
                raise MissingObject()
        finally:
            with self.lock:
                self.active -= 1

    def pre_signed_url(self, method, *, bucket, key, expires):
        self.sign_calls.append((key, expires))
        if self.sign_error:
            raise self.sign_error
        return SimpleNamespace(signed_url="https://tos.invalid/" + key + "?mock-signature")

    def delete_object(self, bucket, key):
        self.objects.discard(key)


class ImageAccessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.gid = "a" * 32
        self.filename = self.gid + "_1.png"
        self.url = "/api/generated-images/" + self.filename
        def connect():
            c = sqlite3.connect(self.root / "isolated.db", factory=ClosingConnection)
            c.row_factory = sqlite3.Row
            return c
        for p in (
            patch.object(database, "get_connection", connect),
            patch.dict(os.environ, {"IMAGE_STORAGE_BACKEND": "tos", "RAILWAY_VOLUME_MOUNT_PATH": str(self.root), "APP_ENV": "development"}),
            patch.object(main, "GENERATION_TASKS", {}),
        ):
            p.start()
            self.addCleanup(p.stop)
        database.init_db()
        self.user = database.create_user(username="image-owner", password_hash="unused", remaining_credits=5)
        self.other = database.create_user(username="other", password_hash="unused", remaining_credits=2)
        self.keys = [f"generated_images/{self.user.id}/{self.gid}/image_{i}.png" for i in range(1, 5)]
        self.sdk = FakeSDK()
        self.sdk.objects.update(self.keys)
        def storage():
            client = TosStorageClient(TosStorageConfig("mock", "mock", "mock.invalid", "mock", "mock"))
            client._client = self.sdk
            return client
        p = patch.object(main, "TosStorageClient", side_effect=storage)
        p.start()
        self.addCleanup(p.stop)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test", follow_redirects=False)
        self.addAsyncCleanup(self.client.aclose)
        self.headers = {"Cookie": f"{auth.SESSION_COOKIE_NAME}={auth.create_session_token(self.user)}"}

    async def test_head_signing_redirect_and_auth_isolation(self):
        self.assertEqual((await self.client.get(self.url)).status_code, 401)
        self.assertEqual(len(self.sdk.head_calls), 0)
        for _ in range(2):
            response = await self.client.get(self.url, headers=self.headers)
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response.headers["location"].startswith("https://tos.invalid/"))
            self.assertNotIn("cache-control", response.headers)
        self.assertEqual(self.sdk.head_calls, [self.keys[0]] * 2)
        self.assertEqual(self.sdk.sign_calls, [(self.keys[0], 300)] * 2)
        other_headers = {"Cookie": f"{auth.SESSION_COOKIE_NAME}={auth.create_session_token(self.other)}"}
        self.assertEqual((await self.client.get(self.url, headers=other_headers)).status_code, 404)
        self.assertEqual(len(self.sdk.sign_calls), 2)
        self.assertTrue(self.sdk.head_calls[-1].startswith(f"generated_images/{self.other.id}/"))

    def local_image(self):
        path = self.root / "generated_images" / str(self.user.id) / self.filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"mock-image-bytes")
        return path

    async def test_missing_tos_falls_back_to_local_with_existing_headers(self):
        self.sdk.objects.clear()
        self.local_image()
        response = await self.client.get(self.url, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"mock-image-bytes")
        self.assertEqual(response.headers["cache-control"], "private, max-age=86400")
        self.assertEqual(self.sdk.head_calls, [self.keys[0]])
        self.assertEqual(self.sdk.sign_calls, [])

    async def test_config_failure_and_local_mode_fallback(self):
        self.local_image()
        with patch.object(main, "TosStorageClient", side_effect=TosStorageConfigError("mock")):
            self.assertEqual((await self.client.get(self.url, headers=self.headers)).status_code, 200)
        with patch.dict(os.environ, {"IMAGE_STORAGE_BACKEND": ""}):
            self.assertEqual((await self.client.get(self.url, headers=self.headers)).status_code, 200)
        self.assertEqual(self.sdk.head_calls, [])

    async def test_missing_and_invalid_image_return_404(self):
        self.sdk.objects.clear()
        self.assertEqual((await self.client.get(self.url, headers=self.headers)).status_code, 404)
        self.assertEqual((await self.client.get("/api/generated-images/invalid.png", headers=self.headers)).status_code, 404)
        self.assertEqual(len(self.sdk.head_calls), 1)

    async def test_sdk_network_and_signing_errors_remain_502(self):
        self.local_image()
        self.sdk.head_error = RuntimeError("simulated network failure")
        self.assertEqual((await self.client.get(self.url, headers=self.headers)).status_code, 502)
        self.sdk.head_error = None
        self.sdk.sign_error = RuntimeError("simulated signing failure")
        self.assertEqual((await self.client.get(self.url, headers=self.headers)).status_code, 502)

    async def test_access_after_successful_deletion(self):
        with database.get_connection() as c:
            c.execute("INSERT INTO generations (generation_id,user_id,created_at,image_1_key,image_2_key,image_3_key,image_4_key) VALUES (?,?,?,?,?,?,?)", (self.gid, self.user.id, database.utc_now_text(), *self.keys))
        self.local_image()
        self.assertEqual((await self.client.get(self.url, headers=self.headers)).status_code, 302)
        deleted = await self.client.delete("/api/generations/" + self.gid, headers=self.headers)
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual((await self.client.get(self.url, headers=self.headers)).status_code, 404)
        self.assertEqual(database.get_user_by_id(self.user.id).remaining_credits, 5)

    async def test_concurrency_before_after(self):
        self.sdk.delay = 0.4
        main.GENERATION_TASKS["mock-task"] = {"user_id": self.user.id, "status": "running"}
        # Same real endpoint body: the wrapper recreates the original async
        # dispatch without changing application source or invoking any provider.
        async def before(filename: str, current_user=Depends(main.require_current_user)):
            return main.generated_image(filename, current_user)
        results = []
        limiter = anyio.to_thread.current_default_thread_limiter()
        for label, endpoint in (("before", before), ("after", main.generated_image)):
            app = FastAPI()
            app.add_api_route("/api/generated-images/{filename}", endpoint, methods=["GET"])
            app.add_api_route("/api/generations", main.list_generation_history, methods=["GET"])
            app.add_api_route("/api/generate-task/{task_id}", main.get_generate_task, methods=["GET"])
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=self.headers) as client:
                for count in (1, 4, 10, 30, 60):
                    self.sdk.peak = 0
                    self.sdk.head_calls.clear()
                    start = time.perf_counter()
                    async def image_request():
                        response = await client.get(self.url)
                        return time.perf_counter() - start, response.status_code
                    async def probe(path):
                        due = start + 0.2
                        # Windows loop timers may wake early; wait until the
                        # perf_counter deadline before measuring dispatch lag.
                        while time.perf_counter() < due:
                            await asyncio.sleep(due - time.perf_counter())
                        entered = time.perf_counter()
                        borrowed = limiter.borrowed_tokens
                        response = await client.get(path)
                        return {"response_ms": round((time.perf_counter() - due) * 1000, 1), "dispatch_lag_ms": round((entered - due) * 1000, 1), "borrowed_tokens": borrowed, "status": response.status_code}
                    probes = [asyncio.create_task(probe(path)) for path in ("/api/generations", "/api/generate-task/mock-task")]
                    images = await asyncio.gather(*(image_request() for _ in range(count)))
                    controls = await asyncio.gather(*probes)
                    durations = sorted(t for t, _ in images)
                    row = {"mode": label, "requests": count, "median_ms": round(statistics.median(durations) * 1000, 1), "p95_ms": round(durations[math.ceil(.95 * count) - 1] * 1000, 1), "max_ms": round(max(durations) * 1000, 1), "failures": sum(code != 302 for _, code in images), "head_calls": len(self.sdk.head_calls), "peak_heads": self.sdk.peak, "thread_tokens": limiter.total_tokens, "history": controls[0], "task": controls[1]}
                    results.append(row)
                    print("P0_BENCH " + json.dumps(row), flush=True)
                    self.assertEqual(row["failures"], 0)
                    self.assertEqual(row["head_calls"], count)
                    self.assertTrue(all(p["status"] == 200 for p in controls))
                    if label == "before":
                        self.assertEqual(self.sdk.peak, 1)
                    elif count > 1:
                        self.assertGreater(self.sdk.peak, 1)
                        self.assertLessEqual(self.sdk.peak, limiter.total_tokens)
        old = results[4]
        new = results[-1]
        self.assertLess(new["max_ms"], old["max_ms"] * .5)
        self.assertLess(new["history"]["response_ms"], old["history"]["response_ms"] * .5)
        self.assertLess(new["task"]["response_ms"], old["task"]["response_ms"] * .5)


if __name__ == "__main__":
    logging.disable(logging.WARNING)
    unittest.main()
