"""Link chat images to messages.

Two sources, tried in order:
1. WeChat's encrypted ``msg/attach/.../<dat_ref>[_h|_t].dat`` files, decrypted
   with the account's image key (see ``dat_images``).
2. Already readable local images whose content MD5 equals the message XML md5.

Integrity: files saved here are named by sha256 and verified against the
recorded ``sha256``. Rows without one (legacy) must still match the XML md5.
A thumbnail-only result is kept with ``error='thumbnail_only'`` and retried so
the full image replaces it once WeChat downloads it.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
from contextlib import closing
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageOps

from . import config, dat_images, store

FORMATS = {"JPEG": "jpg", "MPO": "jpg", "PNG": "png", "WEBP": "webp", "GIF": "gif", "BMP": "bmp"}
# MPO (multi-picture JPEG) is detected by the JPEG plugin, not opened by name.
OPEN_FORMATS = ["JPEG", "PNG", "WEBP", "GIF", "BMP"]
MAX_BYTES = 64 * 1024 * 1024
MAX_PIXELS = 40_000_000
THUMBNAIL_ONLY = "thumbnail_only"


def _open(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data), formats=OPEN_FORMATS)
    if image.format not in FORMATS:
        image.close()
        raise ValueError(f"unsupported image format {image.format}")
    if image.width * image.height > MAX_PIXELS:
        raise ValueError("image too large")
    return image


def preview(data: bytes) -> bytes:
    with _open(data) as image:
        image.thumbnail((480, 480))
        oriented = ImageOps.exif_transpose(image)
        buf = io.BytesIO()
        oriented.convert("RGBA").save(buf, "PNG")
        return buf.getvalue()


def _hevc_frame(stream: bytes) -> Image.Image:
    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-protocol_whitelist", "pipe", "-f", "hevc",
         "-max_pixels", str(MAX_PIXELS), "-threads", "1", "-i", "pipe:0",
         "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "pipe:1"],
        input=stream, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15,
        check=True,
    )
    if not proc.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("missing HEVC frame")
    return _open(proc.stdout)


_VPS = re.compile(b"\x00\x00\x00\x01\x40\x01")  # HEVC start code + VPS NAL header


def _wxgf_png(data: bytes) -> bytes:
    """Decode a local WXGF/HEVC image to PNG, if FFmpeg is installed.

    A wxgf file holds one HEVC stream, or a mask stream followed by the colour
    stream (the mask alone decodes to a blank grey/white frame). Decode the last
    stream and apply the mask as alpha when it is not fully opaque.
    """
    starts = [m.start() for m in _VPS.finditer(data)]
    if len(starts) < 2:
        image = _hevc_frame(data)
    else:
        image = _hevc_frame(data[starts[-1]:])
        try:
            mask = _hevc_frame(data[starts[0]:starts[1]])
        except (OSError, ValueError, subprocess.SubprocessError):
            mask = None
        if mask is not None and mask.mode != "L":
            mask = None  # a colour first stream is not an alpha mask
        if mask is not None and mask.size == image.size and mask.getextrema() != (255, 255):
            image = image.convert("RGBA")
            image.putalpha(mask)
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return buf.getvalue()


def _kind(data: bytes) -> str:
    """Validate image bytes; return the file extension to store them under."""
    if data.startswith(b"wxgf"):
        return "hevc"
    with _open(data) as image:
        ext = FORMATS[image.format]
        image.load()
    return ext


def _read(path: Path, ref: str, sha: str | None = None) -> tuple[bytes, str, str]:
    """Read a file that must match the recorded sha256, else the XML md5 ``ref``."""
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("missing or oversized image")
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if sha:
        if digest != sha:
            raise ValueError("attachment changed")
    elif not ref or hashlib.md5(data).hexdigest() != ref:
        raise ValueError("image content has changed")
    return data, _kind(data), digest


IMAGE_ERRORS = (OSError, ValueError, SyntaxError, Image.DecompressionBombError, subprocess.SubprocessError)


def read_attachment(row) -> tuple[bytes, str]:
    """Only serve verified, managed image files, including legacy imports."""
    if row["status"] != "extracted" or not row["local_path"]:
        raise ValueError("image unavailable")
    if not row["src_ref"] and not row["sha256"]:
        raise ValueError("image unavailable")
    path = Path(row["local_path"]).resolve(strict=True)
    root = (config.PPCHAT_HOME / "images").resolve()
    if not path.is_relative_to(root):
        raise ValueError("outside image directory")
    data, ext, _sha = _read(path, (row["src_ref"] or "").lower(), row["sha256"])
    if ext == "hevc":
        return _wxgf_png(data), "png"
    return data, ext


def _roots(account_dir, source):
    yield config.PPCHAT_HOME / "images"
    if source:
        yield source
    if account_dir is None:
        try:
            account_dir = config.default_account_dir()
        except OSError:
            return
    account_dir = Path(account_dir)
    yield account_dir / "temp"
    yield account_dir / "cache"


@lru_cache(maxsize=32768)
def _digest(path: Path, size: int, modified: int, changed: int, algorithm="md5") -> str:
    # Stat fields invalidate the watcher's in-process cache on file changes.
    with path.open("rb") as f:
        h = hashlib.new(algorithm)
        for block in iter(lambda: f.read(256 * 1024), b""):
            h.update(block)
        return h.hexdigest()


def _is_current(row, ref: str | None) -> bool:
    if row["status"] != "extracted" or not row["local_path"]:
        return False
    try:
        path = Path(row["local_path"]).resolve(strict=True)
        if not path.is_relative_to((config.PPCHAT_HOME / "images").resolve()):
            return False
        st = path.stat()
        if not path.is_file() or st.st_size > MAX_BYTES:
            return False
        identity = (path, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        if row["sha256"]:
            return _digest(*identity, "sha256") == row["sha256"]
        return bool(ref) and _digest(*identity) == ref
    except (OSError, RuntimeError, ValueError):
        return False


def _candidates(roots):
    for root in roots:
        if root.is_symlink():
            continue
        for folder, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d != "head_image"]
            for name in files:
                p = Path(folder) / name
                if p.suffix.lower() not in ("", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".hevc", ".wxgf"):
                    continue
                try:
                    if p.is_symlink() or not p.is_file():
                        continue
                    st = p.stat()
                    if 0 < st.st_size <= MAX_BYTES:
                        yield _digest(p, st.st_size, st.st_mtime_ns, st.st_ctime_ns), p
                except OSError:
                    continue  # WeChat can remove a temporary file at any time.


def _save(path, ref):
    data, ext, sha = _read(path, ref)
    if ext == "hevc":
        _wxgf_png(data)  # Ensure there is a displayable frame before linking.
    root = config.PPCHAT_HOME / "images"
    if path.is_relative_to(root):
        return str(path), sha
    return _store(data, ext, sha)


def _store(data: bytes, ext: str, sha: str) -> tuple[str, str]:
    """Atomically write ``data`` as ``images/<sha256>.<ext>``."""
    root = config.PPCHAT_HOME / "images"
    dest = root / f"{sha}.{ext}"
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=root, delete=False, suffix=".tmp") as tmp:
        name = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.close()
            name.replace(dest)
        finally:
            name.unlink(missing_ok=True)
    return str(dest), sha


class _DatSource:
    """Lazily resolves the account and image key; decrypts one image's .dat files."""

    def __init__(self, account_dir):
        self._account_dir = account_dir
        self._ready = False
        self.account_dir = None
        self.key = None
        self._indexes = {}

    def _dats(self, chat_wxid, dat_ref):
        if chat_wxid not in self._indexes:
            self._indexes[chat_wxid] = dat_images.index_chat(self.account_dir, chat_wxid)
        return self._indexes[chat_wxid].get(dat_ref or "", [])

    def _init(self):
        self._ready = True
        account_dir = self._account_dir
        if account_dir is None:
            try:
                account_dir = config.default_account_dir()
            except OSError:
                return
        self.account_dir = Path(account_dir)
        self.key = dat_images.resolve_image_key(self.account_dir)

    def has_full(self, chat_wxid, dat_ref) -> bool:
        """True once WeChat has downloaded a non-thumbnail variant."""
        if not self._ready:
            self._init()
        if self.account_dir is None:
            return False
        paths = self._dats(chat_wxid, dat_ref)
        return any(not dat_images.is_thumbnail(p) for p in paths)

    def fetch(self, chat_wxid, dat_ref, md5_ref):
        """``(path, sha, thumbnail)`` or ``(None, None, error)``."""
        if not self._ready:
            self._init()
        if self.account_dir is None:
            return None, None, "no_account_dir"
        paths = self._dats(chat_wxid, dat_ref)
        if not paths:
            return None, None, "no_matching_local_image"
        variants = dat_images.decode_variants(paths, self.key, md5_ref)
        if not variants:
            return None, None, "image_key_unavailable" if self.key is None else "dat_decode_failed"
        error = "dat_decode_failed"
        for data, _fmt, src in variants:
            try:
                ext = _kind(data)
                if ext == "hevc":
                    _wxgf_png(data)  # must have a displayable frame
                path, sha = _store(data, ext, hashlib.sha256(data).hexdigest())
            except FileNotFoundError as exc:
                error = "ffmpeg_required" if exc.filename == "ffmpeg" else "dat_decode_failed"
                continue
            except IMAGE_ERRORS as exc:
                error = f"invalid_or_unreadable_image ({type(exc).__name__})"
                continue
            return path, sha, dat_images.is_thumbnail(src)
        return None, None, error


def sync(con, *, chat_wxid=None, account_dir=None, source=None, message_ids=None):
    """Retry missing files even if a poll inserted no new messages."""
    sql = ("SELECT a.*, c.wxid AS chat_wxid FROM attachments a "
           "JOIN messages m ON m.id=a.message_id "
           "JOIN chats c ON c.id=m.chat_id WHERE a.kind='image'")
    args = []
    if chat_wxid:
        sql += " AND c.wxid=?"
        args.append(chat_wxid)
    counts = dict(linked=0, decrypted=0, existing=0, pending=0, failed=0)
    dat = _DatSource(account_dir)
    wanted = set()
    waiting = []
    for row in con.execute(sql, args):
        if message_ids is not None and row["message_id"] not in message_ids:
            continue
        ref = (row["src_ref"] or "").lower()
        if not re.fullmatch("[a-f0-9]{32}", ref):
            ref = None
        if _is_current(row, ref) and not (
                row["error"] == THUMBNAIL_ONLY and row["dat_ref"]
                and dat.has_full(row["chat_wxid"], row["dat_ref"])):
            counts["existing"] += 1  # incl. thumbnails until the full image exists
            continue
        result = None
        if row["dat_ref"]:
            result = dat.fetch(row["chat_wxid"], row["dat_ref"], ref)
        thumb = bool(result and result[0] and result[2] is True)
        if ref and (not result or not result[0] or thumb):
            wanted.add(ref)  # a readable original also beats a thumbnail
        waiting.append((row, ref, result))

    found, failures = {}, {}
    if wanted:
        for ref, path in _candidates(_roots(account_dir, source)):
            if ref not in wanted:
                continue
            try:
                found[ref] = _save(path, ref)
            except FileNotFoundError as exc:
                failures[ref] = "ffmpeg_required" if exc.filename == "ffmpeg" else "file_disappeared"
                continue
            except IMAGE_ERRORS as exc:
                failures[ref] = f"invalid_or_unreadable_image ({type(exc).__name__})"
                continue
            wanted.remove(ref)
            if not wanted:
                break

    updates = []
    for row, ref, result in waiting:
        path, sha = found.get(ref, (None, None))
        dat_path, dat_sha, dat_info = result or (None, None, None)
        if path:
            status, error, outcome = "extracted", None, "linked"
        elif dat_path:
            path, sha = dat_path, dat_sha
            status = "extracted"
            error, outcome = (THUMBNAIL_ONLY if dat_info is True else None), "decrypted"
        elif ref in failures:
            status, error, outcome = "failed", failures[ref], "failed"
        elif not ref and not row["dat_ref"]:
            status, error, outcome = "failed", "missing_image_ref", "failed"
        else:
            status, outcome = "pending", "pending"
            error = dat_info if isinstance(dat_info, str) else "no_matching_local_image"
        if (status, path, sha, error) == tuple(row[k] for k in ("status", "local_path", "sha256", "error")):
            counts["existing" if status == "extracted" else outcome] += 1
            continue  # e.g. still thumbnail-only
        counts[outcome] += 1
        updates.append((status, path, sha, error, row["id"], row["status"], row["local_path"]))
    # Don't undo a concurrent successful import while scanning files.
    if updates:
        with con:
            con.executemany(
                "UPDATE attachments SET status=?,local_path=?,sha256=?,error=? "
                "WHERE id=? AND status IS ? AND local_path IS ?", updates)
    return counts


def main():
    ap = argparse.ArgumentParser(description="Decrypt / link local images for existing ppchat messages")
    ap.add_argument("--chat", help="limit to a chat wxid")
    ap.add_argument("--source", type=Path, help="also search this folder for saved originals")
    ap.add_argument("--no-backfill", action="store_true",
                    help="skip reading message_0.db for .dat hashes of older messages")
    args = ap.parse_args()
    source = args.source.expanduser().resolve() if args.source else None
    if source and not source.is_dir():
        ap.error("--source must be a directory")
    with closing(store.connect()) as con:
        if not args.no_backfill:
            from . import parse  # parse imports this module
            try:
                print(json.dumps({"dat_refs_filled": parse.backfill_dat_refs(con, args.chat)}))
            except (RuntimeError, OSError, StopIteration) as exc:
                print(json.dumps({"dat_refs_filled": 0, "warning": str(exc) or type(exc).__name__}))
        print(json.dumps(sync(con, chat_wxid=args.chat, source=source)))


if __name__ == "__main__":
    main()
