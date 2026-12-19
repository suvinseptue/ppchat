"""Find and decrypt WeChat 4.x chat-image ``.dat`` files.

Approach ported from mcncarl/yichen-skills ``yichen-wechat-local-vault``
(``scripts/group_image_media.py``), verified on macOS WeChat 4.x (2026-12):

* **File**: an image message's ``packed_info_data`` holds a 32-hex hash. The
  files live at ``<account>/msg/attach/<md5(chat wxid)>/<YYYY-MM>/Img/<hash>[_t|_h].dat``.
  The XML ``md5`` attribute is *not* the file name.
* **Key**: WeChat leaves ``kvcomm/key_<code>_*`` files on disk. The V2 image key
  is ``aes = md5(f"{code}{wxid}")[:16]``, ``xor = code & 0xff``, where wxid is
  the account folder name without its ``_xxxx`` suffix. No process-memory scan
  is needed. A candidate key counts only if it decrypts a sample ``.dat`` to a
  known image format.
* **Variant**: ``_h`` (high-res), plain, ``_t`` (thumbnail). Prefer the one
  whose plaintext md5 equals the XML md5, then ``_h`` > plain > ``_t``.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

from . import config
from .images import AES_V2_MAGIC, decode_dat

IMAGE_KEY_JSON = "image_key.json"
_HASH_RE = re.compile(rb"(?i)(?:^|[^0-9a-f])([0-9a-f]{32})(?:$|[^0-9a-f])")
_KV_RE = re.compile(r"key_(\d+)(?:_.*)?")
_MAX_DAT_BYTES = 64 * 1024 * 1024


def packed_hash(packed) -> str | None:
    """Attachment file hash from a message row's ``packed_info_data``."""
    if not packed:
        return None
    blob = packed if isinstance(packed, (bytes, bytearray)) else str(packed).encode()
    m = _HASH_RE.search(bytes(blob))
    return m.group(1).decode("ascii").lower() if m else None


# ---- image key -------------------------------------------------------------

def _account_names(account_dir: Path) -> list[str]:
    raw = account_dir.name.strip()
    names: list[str] = []
    stripped = re.sub(r"_[0-9a-fA-F]{4}$", "", raw)
    if stripped and stripped != raw:
        names.append(stripped)
    if raw.startswith("wxid_") and raw.count("_") > 1:
        base = "_".join(raw.split("_", 2)[:2])
        if base not in names:
            names.append(base)
    if raw and raw not in names:
        names.append(raw)
    return names


def _child_kvcomms(root: Path) -> list[Path]:
    out = []
    for base in (root, root / "radium" / "ilink"):
        try:
            if base.is_symlink() or not base.is_dir():
                continue
            out += [c / "kvcomm" for c in sorted(base.iterdir())
                    if not c.is_symlink() and c.is_dir()]
        except OSError:
            continue
    return out


def kvcomm_dirs(account_dir: Path) -> list[Path]:
    """Candidate kvcomm dirs, derived from the account path (never the real home)."""
    container = account_dir.parent  # .../xwechat_files
    docs = container.parent         # macOS: .../Data/Documents
    dirs = [docs / "app_data/net/kvcomm", docs / "xwechat/net/kvcomm"]
    dirs += _child_kvcomms(docs / "xwechat") + _child_kvcomms(docs / "app_data")
    if sys.platform.startswith("win"):
        # REAL-MACHINE-VERIFY: Windows layout from the reference project only.
        for env in ("APPDATA", "LOCALAPPDATA"):
            if os.environ.get(env):
                dirs += _child_kvcomms(Path(os.environ[env]) / "Tencent" / "xwechat")
    seen, out = set(), []
    for d in dirs:
        try:
            if d.is_symlink() or not d.is_dir():
                continue
            k = os.path.normcase(str(d.resolve()))
        except OSError:
            continue
        if k not in seen:
            seen.add(k)
            out.append(d)
    return out


def key_candidates(account_dir: Path) -> list[tuple[bytes, int, int, str]]:
    """``(aes_key, xor_key, code, wxid)`` derived from kvcomm file names."""
    codes: set[int] = set()
    for d in kvcomm_dirs(account_dir):
        try:
            for entry in d.iterdir():
                m = _KV_RE.fullmatch(entry.name)
                if m:
                    codes.add(int(m.group(1)))
        except OSError:
            continue
    out, seen = [], set()
    for code in sorted(codes, key=lambda c: (c == 0, c)):  # key_0 is a generic counter
        for name in _account_names(account_dir):
            aes = hashlib.md5(f"{code}{name}".encode()).hexdigest()[:16].encode()
            if (aes, code & 0xFF) not in seen:
                seen.add((aes, code & 0xFF))
                out.append((aes, code & 0xFF, code, name))
    return out


def _sample_v2_dats(account_dir: Path, limit: int = 8) -> list[bytes]:
    out = []
    attach = account_dir / "msg" / "attach"
    if not attach.is_dir():
        return out
    for folder, dirs, files in os.walk(attach):
        dirs.sort(reverse=True)  # newest months first
        for name in files:
            if not name.endswith(".dat"):
                continue
            try:
                with open(Path(folder) / name, "rb") as f:
                    head = f.read(_MAX_DAT_BYTES)
            except OSError:
                continue
            if head.startswith(AES_V2_MAGIC):
                out.append(head)
                if len(out) >= limit:
                    return out
    return out


def _key_works(aes: bytes, xor: int, samples: list[bytes]) -> bool:
    """One sample decrypting to a known image format is proof enough.

    PKCS7 + image magic rarely passes by chance; requiring every sample would let
    one truncated / half-downloaded file reject a good key forever.
    """
    for data in samples:
        try:
            _plain, fmt = decode_dat(data, aes_key=aes, xor_key=xor)
        except ValueError:
            continue
        if fmt != "bin":
            return True
    return False


def resolve_image_key(account_dir: Path | None = None, *, refresh: bool = False
                      ) -> tuple[bytes, int] | None:
    """Cached ``(aes_key, xor_key)`` for this account, deriving it from kvcomm if needed.

    ``~/.ppchat/image_key.json`` is the cache and also a manual override (e.g. a
    key found with ``tools/find_image_key_macos``). Returns None if no key works.
    """
    if account_dir is None:
        try:
            account_dir = config.default_account_dir()
        except OSError:
            return None
    account_dir = Path(account_dir)
    path = config.PPCHAT_HOME / IMAGE_KEY_JSON
    samples = _sample_v2_dats(account_dir)
    cached = None
    if not refresh and path.is_file():
        try:
            data = json.loads(path.read_text())
            cached = (str(data["aes_key"]).encode()[:16], int(data["xor_key"]) & 0xFF)
        except (OSError, ValueError, KeyError, TypeError):
            cached = None
        if cached and (not samples or _key_works(*cached, samples)):
            return cached
    if not samples:
        return cached  # nothing to verify against yet (no V2 files)
    for aes, xor, code, wxid in key_candidates(account_dir):
        if _key_works(aes, xor, samples):
            config.PPCHAT_HOME.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({
                "aes_key": aes.decode(), "xor_key": xor, "code": code, "wxid": wxid,
                "account": account_dir.name, "source": "kvcomm",
                "algo": "aes=md5(str(code)+wxid)[:16]; xor=code&0xff",
            }, indent=2) + "\n")
            return aes, xor
    return None


# ---- file lookup + decode -------------------------------------------------

def _rank(path: Path) -> int:
    stem = path.name[:-4]
    return 0 if stem.endswith("_h") else (2 if stem.endswith("_t") else 1)


_DAT_NAME = re.compile(r"([0-9a-f]{32})(?:_[ht])?\.dat")


def index_chat(account_dir: Path, chat_wxid: str) -> dict[str, list[Path]]:
    """``{hash: [.dat variants, best first]}`` for one chat, from a single listing."""
    root = Path(account_dir) / "msg" / "attach" / hashlib.md5(chat_wxid.encode()).hexdigest()
    index: dict[str, list[Path]] = {}
    try:
        if root.is_symlink() or not root.is_dir():
            return index
        months = [m for m in root.iterdir() if not m.is_symlink() and m.is_dir()]
    except OSError:
        return index
    for month in months:
        img = month / "Img"
        try:
            if img.is_symlink() or not img.is_dir():
                continue
            entries = list(os.scandir(img))
        except OSError:
            continue
        for e in entries:
            m = _DAT_NAME.fullmatch(e.name)
            if m and e.is_file(follow_symlinks=False):
                index.setdefault(m.group(1), []).append(Path(e.path))
    for paths in index.values():
        paths.sort(key=lambda p: (_rank(p), p.name))
    return index


def find_dats(account_dir: Path, chat_wxid: str, file_hash: str) -> list[Path]:
    """``.dat`` variants for one image, best quality first."""
    if not re.fullmatch(r"[0-9a-f]{32}", file_hash or ""):
        return []
    return index_chat(account_dir, chat_wxid).get(file_hash, [])


def decode_variants(paths: list[Path], key: tuple[bytes, int] | None, md5_ref: str | None
                    ) -> list[tuple[bytes, str, Path]]:
    """Decoded ``(plain, fmt, source)`` per variant, best first.

    A variant whose plaintext md5 equals the message's XML md5 is the original
    and wins; the rest keep the ``_h`` > plain > ``_t`` order of ``paths``.
    """
    md5_ref = (md5_ref or "").lower()
    out = []
    for p in paths:
        try:
            if p.stat().st_size > _MAX_DAT_BYTES:
                continue
            plain, fmt = decode_dat(p.read_bytes(),
                                    aes_key=key[0] if key else None,
                                    xor_key=key[1] if key else None)
        except (OSError, ValueError):
            continue
        if fmt != "bin":
            out.append((plain, fmt, p))
    out.sort(key=lambda t: not (md5_ref and hashlib.md5(t[0]).hexdigest() == md5_ref))
    return out


def is_thumbnail(path: Path) -> bool:
    return path.name.endswith("_t.dat")
