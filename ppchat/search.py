"""Search chats by name or wxid.

Two sources:
  - store  : chats already in ~/.ppchat/ppchat.db (fast; has message counts)
  - wechat : every contact/group in WeChat's contact.db (decrypted to a temp dir per
             call; also matches alias, remark and pinyin, e.g. "jzxzz" -> 集装箱-张总)

Ranking: exact wxid/name > name prefix > substring; ties by message count.

CLI:
    ./.venv/bin/python -m ppchat.search 富德
    ./.venv/bin/python -m ppchat.search jzxzz              # pinyin initials of a remark
    ./.venv/bin/python -m ppchat.search 张总 --store-only
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import tempfile
from pathlib import Path

from . import store

_WECHAT_FIELDS = ("username", "alias", "nick_name", "remark", "quan_pin",
                  "pin_yin_initial", "remark_quan_pin", "remark_pin_yin_initial")


def _type_of(wxid: str) -> str:
    return "group" if wxid.endswith("@chatroom") else "private"


def _rank(q: str, wxid: str, name: str | None) -> int:
    ql, n = q.lower(), (name or "").lower()
    if ql == wxid.lower() or ql == n:
        return 0
    if n.startswith(ql) or wxid.lower().startswith(ql):
        return 1
    return 2


def _like(q: str) -> str:
    esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{esc}%"


def search_store(con, q: str, groups_only: bool = False, limit: int = 50) -> list[dict]:
    sql = (
        "SELECT wxid, name, type, "
        "(SELECT COUNT(*) FROM messages WHERE chat_id=chats.id) AS message_count "
        "FROM chats WHERE (wxid LIKE ? ESCAPE '\\' OR name LIKE ? ESCAPE '\\')"
    )
    if groups_only:
        sql += " AND type='group'"
    pat = _like(q)
    rows = [dict(r) | {"in_store": True} for r in con.execute(sql, (pat, pat)).fetchall()]
    rows.sort(key=lambda r: (_rank(q, r["wxid"], r["name"]), -r["message_count"]))
    return rows[:limit]


def search_wechat(q: str, groups_only: bool = False, limit: int = 50) -> list[dict]:
    """Search WeChat's own contact.db (needs the key map, like ingest)."""
    from .keys import load_key_map
    from .parse import _decrypt_to_temp

    key_map = load_key_map()
    if not key_map:
        raise RuntimeError("no key map; run tools/build_keymap.py first")
    pat = _like(q)
    where = " OR ".join(f"{f} LIKE ? ESCAPE '\\'" for f in _WECHAT_FIELDS)
    sql = f"SELECT username, nick_name, remark FROM contact WHERE ({where})"
    if groups_only:
        sql += " AND username LIKE '%@chatroom'"
    with tempfile.TemporaryDirectory(prefix="ppchat_") as td:
        db = _decrypt_to_temp("contact.db", key_map, Path(td))
        cdb = sqlite3.connect(db)
        try:
            found = cdb.execute(sql, (pat,) * len(_WECHAT_FIELDS)).fetchall()
        finally:
            cdb.close()
    rows = [{"wxid": u, "name": rk or nk or u, "type": _type_of(u),
             "message_count": None, "in_store": False} for u, nk, rk in found]
    rows.sort(key=lambda r: (_rank(q, r["wxid"], r["name"]), r["type"] != "group"))
    return rows[:limit]


def search_chats(q: str, include_wechat: bool = True, groups_only: bool = False,
                 limit: int = 50) -> list[dict]:
    """Store hits first, then extra WeChat contact.db hits (alias/remark/pinyin).

    WeChat hits that are already in the store (matched only via pinyin/alias) are
    reported with their store name and message count, not as "not ingested".
    """
    q = q.strip()
    if not q:
        return []
    con = store.connect()
    try:
        rows = search_store(con, q, groups_only, limit)
        if include_wechat:
            seen = {r["wxid"] for r in rows}
            extra = [r for r in search_wechat(q, groups_only, limit) if r["wxid"] not in seen]
            _mark_in_store(con, extra)
            rows += sorted(extra, key=lambda r: not r["in_store"])
    finally:
        con.close()
    return rows[:limit]


def _mark_in_store(con, rows: list[dict]) -> None:
    for r in rows:
        hit = con.execute(
            "SELECT name, (SELECT COUNT(*) FROM messages WHERE chat_id=chats.id) "
            "FROM chats WHERE wxid=?", (r["wxid"],),
        ).fetchone()
        if hit:
            r.update(name=hit[0] or r["name"], message_count=hit[1], in_store=True)


def _pick(q: str, rows: list[dict]) -> dict | None:
    exact = [r for r in rows if _rank(q, r["wxid"], r["name"]) == 0]
    if len(exact) == 1:
        return exact[0]
    if len(rows) == 1:
        return rows[0]
    if rows:
        lines = "\n".join(f"  {r['wxid']}  {r['name']}" for r in rows[:20])
        raise LookupError(f"{q!r} matches {len(rows)} chats, be more specific or pass the wxid:\n{lines}")
    return None


def resolve_one(q: str) -> tuple[str, str]:
    """Resolve to exactly one chat: store first, then WeChat contact.db.

    Raises LookupError when nothing or more than one chat matches.
    """
    q = q.strip()
    con = store.connect()
    try:
        hit = _pick(q, search_store(con, q, limit=1000))
    finally:
        con.close()
    if hit is None and q.endswith("@chatroom"):
        return q, q
    if hit is None:
        hit = _pick(q, search_wechat(q, limit=1000))
    if hit is None:
        raise LookupError(f"no chat matching {q!r}")
    return hit["wxid"], hit["name"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Search chats by name or wxid")
    ap.add_argument("query")
    ap.add_argument("--groups", action="store_true", help="groups only")
    ap.add_argument("--store-only", action="store_true",
                    help="only chats already in ppchat.db (skip WeChat contact.db)")
    ap.add_argument("--limit", type=int, default=30)
    args = ap.parse_args(argv)

    rows = search_chats(args.query, include_wechat=not args.store_only,
                        groups_only=args.groups, limit=args.limit)
    if not rows:
        print("no match", file=sys.stderr)
        return 1
    for r in rows:
        where = f"{r['message_count']} msgs" if r["in_store"] else "not ingested"
        print(f"{r['type']:<7}  {r['wxid']:<32}  {r['name']}  ({where})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
