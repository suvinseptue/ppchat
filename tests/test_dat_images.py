"""Encrypted .dat image lookup, kvcomm key derivation and sync (synthetic files)."""
import hashlib
import io
import json
import shutil
import sqlite3
import subprocess
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from Crypto.Cipher import AES
from PIL import Image

from ppchat import config, dat_images, image_sync, store
from ppchat.images import AES_V2_MAGIC

CODE = 1234567890
WXID = "demo_user"
AES_KEY = hashlib.md5(f"{CODE}{WXID}".encode()).hexdigest()[:16].encode()
XOR_KEY = CODE & 0xFF
CHAT = "demo@chatroom"
FILE_HASH = "0123456789abcdef0123456789abcdef"


def v2_dat(plain: bytes, aes_key: bytes = AES_KEY, xor_key: int = XOR_KEY) -> bytes:
    """V2 layout: header, AES-ECB(PKCS7) head, raw middle, XOR tail."""
    n = min(1024, len(plain) // 2)
    head, mid, tail = plain[:n], plain[n:-32], plain[-32:]
    pad = 16 - len(head) % 16
    ct = AES.new(aes_key, AES.MODE_ECB).encrypt(head + bytes([pad]) * pad)
    header = AES_V2_MAGIC + struct.pack("<II", len(head), len(tail)) + b"\x00"
    return header + ct + mid + bytes(b ^ xor_key for b in tail)


def png(size, color) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.home = root / "home"
        container = root / "Documents" / "xwechat_files"
        paths = patch.multiple(config, PPCHAT_HOME=self.home, STORE_DB=self.home / "store.db",
                               CONTAINER=container)
        paths.start()
        self.addCleanup(paths.stop)
        self.account = container / f"{WXID}_a1b2"
        (self.account / "db_storage").mkdir(parents=True)
        kv = root / "Documents" / "app_data" / "net" / "kvcomm"
        kv.mkdir(parents=True)
        (kv / f"key_{CODE}_99_1_input.statistic").write_bytes(b"")
        (kv / "key_0_1_input.statistic").write_bytes(b"")
        self.img_dir = (self.account / "msg" / "attach" /
                        hashlib.md5(CHAT.encode()).hexdigest() / "2026-09" / "Img")
        self.img_dir.mkdir(parents=True)

    def put(self, suffix: str, plain: bytes) -> Path:
        p = self.img_dir / f"{FILE_HASH}{suffix}.dat"
        p.write_bytes(v2_dat(plain))
        return p


class KeyTests(Base):
    def test_packed_hash(self):
        blob = b"\x08\x01\x12\x20" + FILE_HASH.upper().encode() + b"\x18\x02"
        self.assertEqual(dat_images.packed_hash(blob), FILE_HASH)
        self.assertIsNone(dat_images.packed_hash(b"\x00" * 10))

    def test_derives_and_caches_key_from_kvcomm(self):
        self.put("_t", png((40, 40), "red"))
        self.assertEqual(dat_images.resolve_image_key(self.account), (AES_KEY, XOR_KEY))
        saved = json.loads((self.home / "image_key.json").read_text())
        self.assertEqual((saved["aes_key"], saved["xor_key"], saved["wxid"]),
                         (AES_KEY.decode(), XOR_KEY, WXID))

    def test_replaces_stale_cached_key(self):
        self.put("_t", png((40, 40), "red"))
        self.home.mkdir(parents=True)
        (self.home / "image_key.json").write_text(json.dumps({"aes_key": "0" * 16, "xor_key": 1}))
        self.assertEqual(dat_images.resolve_image_key(self.account), (AES_KEY, XOR_KEY))

    def test_one_broken_sample_does_not_reject_the_key(self):
        (self.img_dir / ("f" * 32 + ".dat")).write_bytes(v2_dat(png((40, 40), "red"))[:40])
        self.put("_t", png((40, 40), "red"))
        self.assertEqual(dat_images.resolve_image_key(self.account), (AES_KEY, XOR_KEY))

    def test_no_key_when_nothing_decrypts(self):
        p = self.img_dir / f"{FILE_HASH}.dat"
        p.write_bytes(v2_dat(png((40, 40), "red"), aes_key=b"x" * 16))
        self.assertIsNone(dat_images.resolve_image_key(self.account))

    def test_variants_prefer_md5_match_then_high_res(self):
        full, high, thumb = png((300, 200), "blue"), png((200, 100), "green"), png((20, 20), "red")
        self.put("", full), self.put("_h", high), self.put("_t", thumb)
        paths = dat_images.find_dats(self.account, CHAT, FILE_HASH)
        self.assertEqual([p.name[32:] for p in paths], ["_h.dat", ".dat", "_t.dat"])
        key = (AES_KEY, XOR_KEY)
        self.assertEqual(dat_images.decode_variants(paths, key, None)[0][0], high)
        md5 = hashlib.md5(full).hexdigest()
        self.assertEqual(dat_images.decode_variants(paths, key, md5)[0][0], full)


class SyncTests(Base):
    def setUp(self):
        super().setUp()
        self.db = store.connect()
        self.addCleanup(self.db.close)
        gid = store.upsert_chat(self.db, CHAT, "group", "示例")
        mid = store.insert_message(self.db, chat_id=gid, src_local_id=1, svr_id=None,
                                   sender_wxid=None, sender_id=None, ts=1, sort_seq=1,
                                   type="image", local_type=3, text=None, raw=None)
        self.full = png((300, 200), "blue")
        store.add_attachment(self.db, mid, "image", hashlib.md5(self.full).hexdigest(), FILE_HASH)
        self.db.commit()

    def row(self):
        return self.db.execute("SELECT * FROM attachments").fetchone()

    def sync(self):
        return image_sync.sync(self.db, account_dir=self.account)

    def test_decrypts_thumbnail_then_upgrades(self):
        thumb = png((20, 20), "red")
        self.put("_t", thumb)
        self.assertEqual(self.sync()["decrypted"], 1)
        row = self.row()
        self.assertEqual((row["status"], row["error"]), ("extracted", image_sync.THUMBNAIL_ONLY))
        self.assertEqual(image_sync.read_attachment(row), (thumb, "png"))
        self.assertEqual(self.sync()["existing"], 1)  # unchanged thumbnail, no rewrite

        self.put("", self.full)
        self.assertEqual(self.sync()["decrypted"], 1)
        row = self.row()
        self.assertEqual((row["status"], row["error"]), ("extracted", None))
        self.assertEqual(image_sync.read_attachment(row), (self.full, "png"))
        self.assertEqual(self.sync()["existing"], 1)

    def test_recompressed_image_without_md5_match_is_served(self):
        other = png((120, 80), "purple")  # WeChat's .dat often differs from the XML md5
        self.put("", other)
        self.sync()
        row = self.row()
        self.assertIsNone(row["error"])
        self.assertEqual(image_sync.read_attachment(row), (other, "png"))
        Path(row["local_path"]).write_bytes(png((10, 10), "black"))
        with self.assertRaises(ValueError):
            image_sync.read_attachment(self.row())

    def test_missing_dat_stays_pending(self):
        self.assertEqual(self.sync()["pending"], 1)
        self.assertEqual(self.row()["error"], "no_matching_local_image")

    def test_without_key_reports_it(self):
        (self.img_dir / f"{FILE_HASH}.dat").write_bytes(v2_dat(self.full, aes_key=b"y" * 16))
        self.sync()
        self.assertEqual((self.row()["status"], self.row()["error"]),
                         ("pending", "image_key_unavailable"))


def _hevc(color: str, pix_fmt: str) -> bytes:
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=c={color}:s=64x48",
         "-frames:v", "1", "-pix_fmt", pix_fmt, "-c:v", "libx265",
         "-x265-params", "log-level=none", "-f", "hevc", "pipe:1"],
        capture_output=True, check=True).stdout


def _has_x265() -> bool:
    if not shutil.which("ffmpeg"):
        return False
    out = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True)
    return "libx265" in out.stdout


@unittest.skipUnless(_has_x265(), "needs ffmpeg with libx265")
class WxgfTests(unittest.TestCase):
    header = b"wxgf\x12\x00\x02\x07" + b"\x00" * 10

    def decode(self, data):
        return Image.open(io.BytesIO(image_sync._wxgf_png(data)))

    def test_single_stream(self):
        im = self.decode(self.header + _hevc("blue", "yuv420p"))
        r, g, b = im.convert("RGB").getpixel((32, 24))
        self.assertTrue(b > 200 and r < 60, (r, g, b))

    def test_mask_then_colour_uses_colour_stream(self):
        data = self.header + _hevc("white", "gray") + _hevc("blue", "yuv420p")
        im = self.decode(data)
        self.assertEqual(im.mode, "RGB")  # fully opaque mask is dropped
        r, g, b = im.getpixel((32, 24))
        self.assertTrue(b > 200 and r < 60, (r, g, b))

    def test_partial_mask_becomes_alpha(self):
        data = self.header + _hevc("gray", "gray") + _hevc("blue", "yuv420p")
        im = self.decode(data)
        self.assertEqual(im.mode, "RGBA")
        self.assertLess(im.getpixel((32, 24))[3], 255)


class MigrationTests(unittest.TestCase):
    def test_adds_dat_ref_to_old_store(self):
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE attachments (id INTEGER PRIMARY KEY, message_id INTEGER, "
                    "kind TEXT, src_ref TEXT, local_path TEXT, sha256 TEXT, status TEXT, error TEXT)")
        store.init(con)
        cols = {r[1] for r in con.execute("PRAGMA table_info(attachments)")}
        self.assertIn("dat_ref", cols)
        store.init(con)  # idempotent


if __name__ == "__main__":
    unittest.main()
