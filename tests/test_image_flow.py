"""Exercise attachment association, exports and local previews without WeChat."""
import datetime as dt
import hashlib
import io
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from PIL import Image

from ppchat import api_http, app, config, image_sync, parse, store


class ImageFlow(unittest.TestCase):
    chat = "demo@chatroom"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        paths = patch.multiple(config, PPCHAT_HOME=self.home, STORE_DB=self.home / "store.db",
                               CONTAINER=self.home / "accounts", OUT_DIR=self.home / "out")
        paths.start()
        self.addCleanup(paths.stop)
        self.account = config.CONTAINER / "demo"
        (self.account / "db_storage").mkdir(parents=True)
        self.folder = self.account / "temp/RWTemp/2026-09"
        self.folder.mkdir(parents=True)
        self.img = self.folder / "a.png"
        Image.new("RGB", (960, 480), "green").save(self.img)
        self.data = self.img.read_bytes()
        self.ref = hashlib.md5(self.data).hexdigest()
        self.ts = int(dt.datetime(2026, 9, 10, 12).timestamp())
        self.db = store.connect()
        self.addCleanup(self.db.close)
        self.gid = store.upsert_chat(self.db, self.chat, "group", "示例")
        self.db.commit()

    def add(self, ref):
        mid = store.insert_message(self.db, chat_id=self.gid, src_local_id=None, svr_id=None,
                                   sender_wxid=None, sender_id=None, ts=self.ts, sort_seq=10,
                                   type="image", local_type=3, text=None, raw=None)
        store.add_attachment(self.db, mid, "image", ref)
        self.db.commit()
        return mid

    def test_export_retries_and_keeps_a_portable_copy(self):
        mid = self.add(self.ref.upper())
        self.img.write_bytes(b'x' * len(self.data))
        first = app.export_day(self.chat, "2026-09-10")["messages"][0]["images"][0]
        self.assertIsNone(first["local_path"])
        self.assertEqual(first.get("status"), "pending")
        self.img.write_bytes(self.data)
        bundle = app.export_after(self.chat, since=self.ts)
        image = bundle["messages"][0]["images"][0]
        self.img.unlink()
        self.assertEqual(Path(image["local_path"]).read_bytes(), self.data)
        self.assertTrue(image["bundle_path"].startswith("images/"))
        self.assertEqual((Path(bundle["_bundle_dir"]) / image["bundle_path"]).read_bytes(), self.data)
        self.assertEqual(store.get_images(self.db, mid)[0]["status"], "extracted")
        self.assertEqual(app.export_day(self.chat, "2026-09-10")["messages"][0]["images"][0]
                         ["status"], "extracted")

    def test_ingest_retries_previous_image_without_new_message(self):
        paths = {n: self.home / n for n in ("contact.db", "message_0.db")}
        with closing(sqlite3.connect(paths["contact.db"])) as c, c:
            c.execute("CREATE TABLE contact(username,nick_name,remark)")
        table = "Msg_" + hashlib.md5(self.chat.encode()).hexdigest()
        with closing(sqlite3.connect(paths["message_0.db"])) as m, m:
            m.execute("CREATE TABLE Name2Id(user_name)")
            m.execute(f"CREATE TABLE {table}(local_id,server_id,local_type,sort_seq,"
                      "real_sender_id,create_time,message_content,source)")
            m.execute(f"INSERT INTO {table} VALUES(1,2,3,10,0,?,?,NULL)",
                      (self.ts, f'<img md5="{self.ref}"/>'))
        self.img.unlink()
        with patch.object(parse, "load_key_map", return_value=paths), patch.object(
                parse, "_decrypt_to_temp", side_effect=lambda n, *_: paths[n]):
            self.assertEqual(parse.ingest(self.chat)["messages_inserted"], 1)
            self.img.write_bytes(self.data)
            self.assertEqual(parse.ingest(self.chat)["messages_inserted"], 0)
        rows = store.get_images(self.db, 1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "extracted")
        self.assertEqual(rows[0]["sha256"], hashlib.sha256(self.data).hexdigest())

    def test_live_preview_and_original(self):
        mid = self.add(self.ref)
        local = self.home / "images/legacy.png"
        local.parent.mkdir()
        local.write_bytes(self.data)
        self.db.execute("UPDATE attachments SET status='extracted',local_path=?", (str(local),))
        self.db.commit()
        row = api_http.live_messages(self.chat, None, 1)[0]
        self.assertIn("images", row)
        im = row["images"][0]
        self.assertNotIn("local_path", im)
        self.assertEqual(im["url"], f'/images/{im["id"]}')
        self.assertEqual(api_http.image_file(im["id"]).body, self.data)
        preview = api_http.image_file(im["id"], thumb=True)
        self.assertEqual(Image.open(io.BytesIO(preview.body)).size, (480, 240))
        self.assertEqual(api_http.live_images([mid])[mid], row["images"])
        local.unlink()
        with self.assertRaises(HTTPException) as err:
            api_http.image_file(im["id"])
        self.assertEqual(err.exception.status_code, 404)

    def test_untrusted_paths_and_invalid_files_are_not_served(self):
        self.add(self.ref)
        root = self.home / "images"
        root.mkdir()
        link = root / "link.png"
        link.symlink_to(self.img)
        fake = root / "bad.png"
        fake.write_bytes(b"<html>test</html>")
        other = root / "other.png"
        Image.new("RGB", (20, 20)).save(other)
        for path in (link, self.img, fake, other):
            self.db.execute("UPDATE attachments SET status='extracted',local_path=?", (str(path),))
            self.db.commit()
            with self.assertRaises(HTTPException) as err:
                api_http.image_file(1)
            self.assertEqual(err.exception.status_code, 404)

    def test_local_hevc_exports_a_viewable_png(self):
        import shutil
        import subprocess
        if not shutil.which("ffmpeg"):
            self.skipTest("FFmpeg optional")
        encoded = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(self.img), "-frames:v", "1", "-c:v",
             "libx265", "-f", "hevc", "pipe:1"], capture_output=True)
        if encoded.returncode:
            self.skipTest("HEVC encoder not installed")
        data = b"wxgf" + encoded.stdout
        (self.folder / "sample.hevc").write_bytes(data)
        self.add(hashlib.md5(data).hexdigest())
        bundle = app.export_day(self.chat, "2026-09-10")
        im = bundle["messages"][0]["images"][0]
        self.assertEqual(im["status"], "extracted")
        self.assertEqual(Path(im["local_path"]).read_bytes(), data)
        with Image.open(Path(bundle["_bundle_dir"]) / im["bundle_path"]) as png:
            self.assertEqual(png.format, "PNG")
            self.assertEqual(png.size, (960, 480))

    def test_missing_reference_and_corrupt_image_are_reported(self):
        bad = b"not an image"
        self.img.write_bytes(bad)
        self.add(hashlib.md5(bad).hexdigest())
        self.add(None)
        rows = app.export_day(self.chat, "2026-09-10")["messages"]
        for row in rows:
            im = row["images"][0]
            self.assertEqual(im["status"], "failed")
            self.assertTrue(im["error"])
            self.assertIsNone(im["bundle_path"])

    def test_existing_link_is_repaired_after_deletion(self):
        mid = self.add(self.ref)
        saved = self.home / "images/old.png"
        saved.parent.mkdir()
        self.db.execute("UPDATE attachments SET status='extracted',local_path=?", (str(saved),))
        self.db.commit()
        app.export_day(self.chat, "2026-09-10")
        row = store.get_images(self.db, mid)[0]
        self.assertEqual(Path(row["local_path"]).read_bytes(), self.data)

    def test_source_matches_duplicate_references_only_in_selected_chat(self):
        self.img.unlink()
        source = self.home / "originals"
        source.mkdir()
        (source / "renamed.jpeg").write_bytes(self.data)
        first = self.add(self.ref)
        second = self.add(self.ref)
        self.gid = store.upsert_chat(self.db, "other", "group", "other")
        other = self.add(self.ref)
        result = image_sync.sync(self.db, chat_wxid=self.chat, source=source)
        self.assertEqual(result["linked"], 2)
        a, b, c = [store.get_images(self.db, mid)[0] for mid in (first, second, other)]
        self.assertEqual(a["local_path"], b["local_path"])
        self.assertEqual(c["status"], "pending")
        self.assertEqual(image_sync.sync(self.db, chat_wxid=self.chat)["linked"], 0)

    def test_corrupt_stored_digest_cannot_leave_broken_preview(self):
        mid = self.add(self.ref)
        image_sync.sync(self.db)
        self.db.execute("UPDATE attachments SET sha256='invalid'")
        self.db.commit()
        image_sync.sync(self.db)
        im = store.get_images(self.db, mid)[0]
        self.assertEqual(im["sha256"], hashlib.sha256(self.data).hexdigest())

    def test_history_is_scoped_and_not_limited_by_recent_chat_tail(self):
        mid = self.add(self.ref)
        self.add("0" * 32)
        self.gid = store.upsert_chat(self.db, "other", "group", "other")
        self.add(self.ref)
        image_sync.sync(self.db)
        for i in range(110):
            self.db.execute("INSERT INTO messages(chat_id, sort_seq, type) VALUES(1, ?, 'text')",
                            (100 + i,))
        self.db.commit()
        self.assertFalse(any(r["type"] == "image" for r in api_http.live_messages(self.chat, None, 100)))
        rows = api_http.photo_history(self.chat)
        self.assertEqual([r["message_id"] for r in rows], [mid])
        self.assertNotIn("local_path", rows[0])
        self.assertEqual(rows[0]["url"], "/images/1")
