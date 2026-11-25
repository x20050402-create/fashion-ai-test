"""Isolated deletion tests: no project SQLite or real TOS access."""
import asyncio
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

with patch("dotenv.load_dotenv"):
    from backend import auth, database, main
from backend.image_storage import TosStorageClient, TosStorageConfig, TosStorageError


class ClosingConnection(sqlite3.Connection):
    fail_commit = False

    def __exit__(self, *args):
        if self.fail_commit and self.in_transaction:
            self.rollback()
            self.close()
            raise sqlite3.OperationalError("simulated commit failure")
        try:
            return super().__exit__(*args)
        finally:
            self.close()


class FakeTos:
    def __init__(self):
        self.objects = set()
        self.deleted = []
        self.fail_at = None

    def delete_object_if_exists(self, key):
        if self.fail_at == len(self.deleted) + 1:
            raise TosStorageError("simulated TOS failure")
        self.deleted.append(key)
        self.objects.discard(key)


class GenerationDeleteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.db_path = self.root / "isolated.db"
        self.env = patch.dict(os.environ, {
            "APP_DATABASE_PATH": str(self.db_path),
            "RAILWAY_VOLUME_MOUNT_PATH": str(self.root),
            "IMAGE_STORAGE_BACKEND": "tos",
            "APP_ENV": "development",
        })
        self.env.start()
        self.addCleanup(self.env.stop)

        def connect():
            connection = sqlite3.connect(self.db_path, factory=ClosingConnection, timeout=20)
            connection.row_factory = sqlite3.Row
            return connection

        self.db_patch = patch.object(database, "get_connection", connect)
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.tasks_patch = patch.object(main, "GENERATION_TASKS", {})
        self.tasks_patch.start()
        self.addCleanup(self.tasks_patch.stop)
        self.tos = FakeTos()
        self.tos_patch = patch.object(main, "TosStorageClient", return_value=self.tos)
        self.tos_patch.start()
        self.addCleanup(self.tos_patch.stop)

        database.init_db()
        self.owner = database.create_user(
            username="owner", password_hash="dummy", remaining_credits=7,
        )
        self.other = database.create_user(
            username="other", password_hash="dummy", remaining_credits=3,
        )
        self.admin = database.create_user(
            username="admin", password_hash="dummy", remaining_credits=9, is_admin=True,
        )
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    def cookie(self, user):
        return {auth.SESSION_COOKIE_NAME: auth.create_session_token(user)}

    def add_generation(self, user=None, generation_id=None):
        user = user or self.owner
        generation_id = generation_id or os.urandom(16).hex()
        keys = [f"generated_images/{user.id}/{generation_id}/image_{index}.png" for index in range(1, 5)]
        with database.get_connection() as connection:
            connection.execute(
                """INSERT INTO generations
                (generation_id,user_id,created_at,status,image_1_key,image_2_key,image_3_key,image_4_key,
                 xiaohongshu_titles,xiaohongshu_content,wechat_copy,marketing_json)
                 VALUES (?,?,?,'success',?,?,?,?,'[\"title\"]','body','wechat','{\"a\":1}')""",
                (generation_id, user.id, database.utc_now_text(), *keys),
            )
        self.tos.objects.update(keys)
        return generation_id, keys

    async def delete(self, generation_id, user=None):
        return await self.client.delete(
            f"/api/generations/{generation_id}", cookies=self.cookie(user or self.owner),
        )

    async def test_owner_deletes_four_images_marketing_and_history_without_refund(self):
        generation_id, keys = self.add_generation()
        untouched_id, untouched_keys = self.add_generation()
        main.GENERATION_TASKS["task-1"] = {
            "user_id": self.owner.id, "status": "success", "result": {"generation_id": generation_id},
        }
        before = database.get_user_by_id(self.owner.id).remaining_credits
        response = await self.delete(generation_id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"success": True, "generation_id": generation_id, "deleted_images": 4})
        self.assertEqual(self.tos.deleted, keys)
        self.assertFalse(set(keys) & self.tos.objects)
        self.assertTrue(set(untouched_keys) <= self.tos.objects)
        self.assertIsNone(database.get_generation_for_user(generation_id, self.owner.id))
        self.assertIsNotNone(database.get_generation_for_user(untouched_id, self.owner.id))
        self.assertNotIn("task-1", main.GENERATION_TASKS)
        self.assertEqual(database.get_user_by_id(self.owner.id).remaining_credits, before)
        listing = await self.client.get("/api/generations", cookies=self.cookie(self.owner))
        self.assertEqual([item["generation_id"] for item in listing.json()["generations"]], [untouched_id])
        self.assertEqual((await self.client.get(f"/api/generations/{generation_id}", cookies=self.cookie(self.owner))).status_code, 404)
        self.assertEqual((await self.delete(generation_id)).status_code, 404)

    async def test_unauthenticated_other_user_and_admin_cannot_delete(self):
        generation_id, keys = self.add_generation()
        self.assertEqual((await self.client.delete(f"/api/generations/{generation_id}")).status_code, 401)
        self.assertEqual((await self.delete(generation_id, self.other)).status_code, 404)
        self.assertEqual((await self.delete(generation_id, self.admin)).status_code, 404)
        self.assertEqual(self.tos.deleted, [])
        self.assertIsNotNone(database.get_generation_for_user(generation_id, self.owner.id))

    async def test_history_detail_is_limited_to_record_owner(self):
        generation_id, _ = self.add_generation()
        url = f"/api/generations/{generation_id}"
        self.assertEqual((await self.client.get(url)).status_code, 401)
        self.assertEqual((await self.client.get(url, cookies=self.cookie(self.other))).status_code, 404)
        self.assertEqual((await self.client.get(url, cookies=self.cookie(self.admin))).status_code, 404)
        response = await self.client.get(url, cookies=self.cookie(self.owner))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["generation"]["generation_id"], generation_id)

    async def test_login_and_history_view_still_work(self):
        generation_id, _ = self.add_generation()
        with patch.object(auth, "PASSWORD_ITERATIONS", 1000):
            login_user = database.create_user(
                username="login-test", password_hash=auth.hash_password("valid-password"),
                remaining_credits=2,
            )
        own_id, _ = self.add_generation(login_user)
        response = await self.client.post(
            "/api/login", json={"username": "login-test", "password": "valid-password"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(auth.SESSION_COOKIE_NAME, response.cookies)
        self.assertEqual((await self.client.get("/api/me")).json()["user"]["id"], login_user.id)
        listing = (await self.client.get("/api/generations")).json()["generations"]
        self.assertEqual([item["generation_id"] for item in listing], [own_id])
        self.assertNotIn(generation_id, [item["generation_id"] for item in listing])

    async def test_pending_and_running_tasks_are_rejected(self):
        for task_status in ("pending", "running"):
            task_id = os.urandom(16).hex()
            main.GENERATION_TASKS[task_id] = {
                "task_id": task_id, "user_id": self.owner.id, "status": task_status, "result": None,
            }
            self.assertEqual((await self.delete(task_id)).status_code, 409)
            self.assertEqual(self.tos.deleted, [])
        generation_id, _ = self.add_generation()
        main.GENERATION_TASKS["running-with-id"] = {
            "user_id": self.owner.id, "status": "running", "result": {"generation_id": generation_id},
        }
        self.assertEqual((await self.delete(generation_id)).status_code, 409)
        self.assertIsNotNone(database.get_generation_for_user(generation_id, self.owner.id))

    async def test_stale_success_cache_cannot_resurrect_deleted_history(self):
        generation_id, _ = self.add_generation()
        self.assertEqual((await self.delete(generation_id)).status_code, 200)
        main.GENERATION_TASKS["stale-task"] = {
            "user_id": self.owner.id, "status": "success", "result": {"generation_id": generation_id},
        }
        response = await self.client.get("/api/generate-task/stale-task", cookies=self.cookie(self.owner))
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("stale-task", main.GENERATION_TASKS)

    async def test_missing_tos_objects_are_idempotent(self):
        generation_id, keys = self.add_generation()
        self.tos.objects.clear()
        response = await self.delete(generation_id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.tos.deleted, keys)

    async def test_tos_partial_failure_preserves_record_and_retries(self):
        generation_id, keys = self.add_generation()
        self.tos.fail_at = 3
        response = await self.delete(generation_id)
        self.assertEqual(response.status_code, 502)
        self.assertTrue(response.json()["partial_deletion"])
        self.assertIsNotNone(database.get_generation_for_user(generation_id, self.owner.id))
        self.tos.fail_at = None
        self.assertEqual((await self.delete(generation_id)).status_code, 200)
        self.assertFalse(set(keys) & self.tos.objects)

    async def test_tos_first_failure_is_complete_failure(self):
        generation_id, _ = self.add_generation()
        self.tos.fail_at = 1
        response = await self.delete(generation_id)
        self.assertEqual(response.status_code, 502)
        self.assertFalse(response.json()["partial_deletion"])
        self.assertIsNotNone(database.get_generation_for_user(generation_id, self.owner.id))

    async def test_database_commit_failure_preserves_row_and_cache(self):
        generation_id, _ = self.add_generation()
        main.GENERATION_TASKS["task"] = {
            "user_id": self.owner.id, "status": "success", "result": {"generation_id": generation_id},
        }
        ClosingConnection.fail_commit = True
        try:
            response = await self.delete(generation_id)
        finally:
            ClosingConnection.fail_commit = False
        self.assertEqual(response.status_code, 500)
        self.assertTrue(response.json()["partial_deletion"])
        self.assertIsNotNone(database.get_generation_for_user(generation_id, self.owner.id))
        self.assertIn("task", main.GENERATION_TASKS)
        self.assertEqual((await self.delete(generation_id)).status_code, 200)

    async def test_concurrent_delete_serializes(self):
        generation_id, _ = self.add_generation()
        responses = await asyncio.gather(self.delete(generation_id), self.delete(generation_id))
        self.assertEqual(sorted(response.status_code for response in responses), [200, 404])
        self.assertIsNone(database.get_generation_for_user(generation_id, self.owner.id))

    async def test_local_legacy_files_deleted_without_touching_other_files(self):
        with patch.dict(os.environ, {"IMAGE_STORAGE_BACKEND": ""}):
            generation_id, _ = self.add_generation()
            user_dir = self.root / "generated_images" / str(self.owner.id)
            user_dir.mkdir(parents=True)
            images = [user_dir / f"{generation_id}_{index}.png" for index in range(1, 5)]
            for image in images:
                image.write_bytes(b"image")
            unrelated = user_dir / ("f" * 32 + "_1.png")
            unrelated.write_bytes(b"keep")
            self.assertEqual((await self.delete(generation_id)).status_code, 200)
            self.assertTrue(all(not image.exists() for image in images))
            self.assertTrue(unrelated.exists())
            served = await self.client.get(
                f"/api/generated-images/{generation_id}_1.png", cookies=self.cookie(self.owner),
            )
            self.assertEqual(served.status_code, 404)

    async def test_local_file_failure_preserves_record_for_retry(self):
        with patch.dict(os.environ, {"IMAGE_STORAGE_BACKEND": ""}):
            generation_id, _ = self.add_generation()
            user_dir = self.root / "generated_images" / str(self.owner.id)
            user_dir.mkdir(parents=True)
            for index in range(1, 5):
                (user_dir / f"{generation_id}_{index}.png").write_bytes(b"image")
            original_unlink = Path.unlink
            def fail_second(path, *args, **kwargs):
                if path.name == f"{generation_id}_2.png":
                    raise OSError("simulated local unlink error")
                return original_unlink(path, *args, **kwargs)
            with patch.object(Path, "unlink", fail_second):
                response = await self.delete(generation_id)
            self.assertEqual(response.status_code, 502)
            self.assertTrue(response.json()["partial_deletion"])
            self.assertIsNotNone(database.get_generation_for_user(generation_id, self.owner.id))
            self.assertEqual((await self.delete(generation_id)).status_code, 200)

    async def test_unsafe_legacy_directory_preserves_record_and_all_tos_objects(self):
        generation_id, keys = self.add_generation()
        outside = self.root / "outside"
        outside.mkdir()
        with patch.object(main, "_generated_images_user_dir", return_value=outside):
            response = await self.delete(generation_id)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.tos.deleted, [])
        self.assertTrue(set(keys) <= self.tos.objects)
        self.assertIsNotNone(database.get_generation_for_user(generation_id, self.owner.id))

    async def test_legacy_file_symlink_outside_user_directory_is_rejected(self):
        with patch.dict(os.environ, {"IMAGE_STORAGE_BACKEND": ""}):
            generation_id, _ = self.add_generation()
            user_dir = self.root / "generated_images" / str(self.owner.id)
            user_dir.mkdir(parents=True)
            outside = user_dir / "unrelated.png"
            outside.write_bytes(b"keep")
            link = user_dir / f"{generation_id}_1.png"
            try:
                link.symlink_to(outside)
            except (OSError, NotImplementedError):
                link.write_bytes(b"placeholder")
                real_is_symlink = Path.is_symlink
                with patch.object(Path, "is_symlink", lambda path: path == link or real_is_symlink(path)):
                    response = await self.delete(generation_id)
            else:
                response = await self.delete(generation_id)
            self.assertEqual(response.status_code, 409)
            self.assertTrue(outside.exists())
            self.assertIsNotNone(database.get_generation_for_user(generation_id, self.owner.id))

    async def test_empty_duplicate_and_cross_generation_keys_rejected(self):
        for bad_key in ("", "generated_images/999/" + "a" * 32 + "/image_1.png"):
            generation_id, _ = self.add_generation()
            with database.get_connection() as connection:
                connection.execute("UPDATE generations SET image_1_key=? WHERE generation_id=?", (bad_key, generation_id))
            self.assertEqual((await self.delete(generation_id)).status_code, 409)
            self.assertIsNotNone(database.get_generation_for_user(generation_id, self.owner.id))
        generation_id, keys = self.add_generation()
        with database.get_connection() as connection:
            connection.execute("UPDATE generations SET image_2_key=? WHERE generation_id=?", (keys[0], generation_id))
        self.assertEqual((await self.delete(generation_id)).status_code, 409)

    async def test_tos_sdk_only_swallows_explicit_missing_object(self):
        config = TosStorageConfig("x", "x", "x", "x", "bucket")
        client = TosStorageClient(config)
        class SDK:
            def __init__(self, exc): self.exc = exc
            def delete_object(self, bucket, key): raise self.exc
        missing = RuntimeError("missing")
        missing.code = "NoSuchKey"
        client._client = SDK(missing)
        client.delete_object_if_exists("key")
        ambiguous = RuntimeError("not found")
        ambiguous.status_code = 404
        client._client = SDK(ambiguous)
        with self.assertRaises(TosStorageError):
            client.delete_object_if_exists("key")


class FrontendDeletionTests(unittest.TestCase):
    def test_confirm_success_and_partial_failure_interaction(self):
        if not shutil.which("node"):
            self.skipTest("Node.js unavailable")
        source = Path(__file__).resolve().parents[1] / "frontend" / "app_auth.js"
        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
function element() {
  return {
    hidden: false, disabled: false, textContent: '', className: '',
    addEventListener() {}, setAttribute() {}, replaceChildren() {},
    appendChild() {}, remove() {}, querySelector() { return null; },
  };
}
const elements = {};
const document = {
  querySelector(selector) { return elements[selector] ||= element(); },
  createElement() { return element(); },
};
let requests = [];
let deletionResponse = {status: 200, ok: true, json: async () => ({success: true})};
const window = {confirm: () => false, location: {href: ''}, setTimeout};
const fetch = async (url, options = {}) => {
  requests.push([url, options.method || 'GET']);
  if (url === '/api/me') return {ok: true, json: async () => ({success: true, user: {}})};
  return deletionResponse;
};
const context = vm.createContext({document, window, fetch, console, URL, FormData, setTimeout});
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context);
const id = 'a'.repeat(32);
function card() {
  return {removed: false, feedback: null, querySelector() { return null; },
    appendChild(item) { this.feedback = item; }, remove() { this.removed = true; }};
}
(async () => {
  await Promise.resolve();
  requests = [];
  let item = card(), button = element();
  await context.deleteGenerationHistory(id, item, button);
  assert.equal(requests.length, 0);
  assert.equal(button.disabled, false);
  window.confirm = () => true;
  vm.runInContext(`activeResultGenerationId = '${id}'; selectedHistoryGenerationId = '${id}';`, context);
  await context.deleteGenerationHistory(id, item, button);
  assert.deepEqual(requests, [[`/api/generations/${id}`, 'DELETE']]);
  assert.equal(item.removed, true);
  assert.equal(elements['#history-detail'].hidden, true);
  assert.equal(elements['#result'].textContent, '该生成结果已删除。');
  requests = [];
  deletionResponse = {status: 502, ok: false, json: async () =>
    ({success: false, partial_deletion: true, detail: '请重试'})};
  item = card(); button = element();
  await context.deleteGenerationHistory(id, item, button);
  assert.equal(item.removed, false);
  assert.equal(button.disabled, false);
  assert.equal(button.textContent, '重试删除');
  assert.ok(item.feedback.textContent.includes('部分删除失败'));
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        result = subprocess.run(
            [shutil.which("node"), "-e", script, str(source)],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
