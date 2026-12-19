# Analysis Cursor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Persist a per-group, per-kind message watermark so later analysis can export strictly after the last processed message.

**Architecture:** Add `analysis_cursors` to `~/.ppchat/ppchat.db`. `store.py` only creates the table. `app.py` owns `list_cursors` / `get_cursor` / `save_cursor` / `export_after`. Agent reads/writes those functions and matches kind names itself. Existing `export_day` stays as-is.

**Tech Stack:** Python 3 stdlib (`sqlite3`, `unittest`), existing `ppchat.store` / `ppchat.app` / `ppchat.config`. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-09-04-analysis-cursor-design.md`

## Global Constraints

- No `resolve_kind`, no alias table, no `reset_cursor`.
- `kind` is the exact first-write string; do not slug or normalize.
- `store.py` Access API must not grow `get_cursor` / `save_cursor`. A generic `after_sort_seq` filter on `get_messages` is allowed.
- Do not replace or change `export_day` behavior.
- `export_after` with both bounds empty must raise (never dump the whole chat).
- "After" means `sort_seq` strictly greater than the cursor message.
- Tests are stdlib `unittest` only. Do not test LLM kind matching.
- Do not bump `SCHEMA_VERSION`. `CREATE TABLE IF NOT EXISTS` is enough.
- All commands use `./.venv/bin/python`.

## File Structure

- Modify: `ppchat/store.py` — append `analysis_cursors` to `SCHEMA`; call `init()` from `connect()`; add `after_sort_seq` to `get_messages`.
- Modify: `ppchat/app.py` — add the four app-layer functions; extend the module docstring.
- Create: `tests/test_app_cursors.py` — stdlib tests against a temp `STORE_DB` / `OUT_DIR`.
- Modify: `SKILL.md` — agent workflow for list → match kind → export → save cursor.

---

### Task 1: Cursor table + list/get/save

**Files:**
- Modify: `ppchat/store.py` (`SCHEMA`, `connect`)
- Modify: `ppchat/app.py` (add `list_cursors`, `get_cursor`, `save_cursor`)
- Create: `tests/test_app_cursors.py`

**Interfaces:**
- Consumes: `store.connect`, `store.init`, `store.upsert_chat`, `store.insert_message`, `app.resolve_group`
- Produces:
  - `app.list_cursors(group: str | None = None) -> list[dict]`
  - `app.get_cursor(group: str, kind: str) -> dict | None`
  - `app.save_cursor(group: str, kind: str, last_message_id: int, kind_label: str | None = None) -> dict`
  - Each dict keys: `chat_wxid`, `name`, `kind`, `kind_label`, `last_message_id`, `last_sort_seq`, `last_ts`, `updated_at`
  - `save_cursor` raises `ValueError` if the message is missing or belongs to another chat

- [ ] **Step 1: Write the failing tests**

Create `tests/test_app_cursors.py`:

```python
"""Application-layer analysis cursors (per group + kind watermark)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ppchat import app, config, store


class CursorTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        home = Path(self.td.name)
        self._old = (config.PPCHAT_HOME, config.STORE_DB, config.OUT_DIR)
        config.PPCHAT_HOME = home
        config.STORE_DB = home / "ppchat.db"
        config.OUT_DIR = home / "out"
        con = store.connect()
        try:
            gid = store.upsert_chat(con, "434@chatroom", "group", "富德系统支持")
            oid = store.upsert_chat(con, "999@chatroom", "group", "其他群")
            cid = store.upsert_contact(con, "wxid_a", "Alice", None)
            self.msg_a1 = store.insert_message(
                con, chat_id=gid, src_local_id=1, svr_id="s1",
                sender_wxid="wxid_a", sender_id=cid, ts=1_724_000_000,
                sort_seq=10, type="text", local_type=1, text="one", raw=None,
            )
            self.msg_a2 = store.insert_message(
                con, chat_id=gid, src_local_id=2, svr_id="s2",
                sender_wxid="wxid_a", sender_id=cid, ts=1_724_000_100,
                sort_seq=20, type="text", local_type=1, text="two", raw=None,
            )
            self.msg_a3 = store.insert_message(
                con, chat_id=gid, src_local_id=3, svr_id="s3",
                sender_wxid="wxid_a", sender_id=cid, ts=1_724_000_200,
                sort_seq=30, type="text", local_type=1, text="three", raw=None,
            )
            self.msg_b1 = store.insert_message(
                con, chat_id=oid, src_local_id=1, svr_id="b1",
                sender_wxid="wxid_a", sender_id=cid, ts=1_724_000_300,
                sort_seq=10, type="text", local_type=1, text="other", raw=None,
            )
            con.commit()
        finally:
            con.close()

    def tearDown(self):
        config.PPCHAT_HOME, config.STORE_DB, config.OUT_DIR = self._old
        self.td.cleanup()

    def test_two_kinds_do_not_overwrite(self):
        app.save_cursor("富德系统支持", "需求分析", self.msg_a1)
        app.save_cursor("富德系统支持", "事件复盘", self.msg_a2)
        req = app.get_cursor("富德系统支持", "需求分析")
        ev = app.get_cursor("富德系统支持", "事件复盘")
        self.assertEqual(req["last_message_id"], self.msg_a1)
        self.assertEqual(ev["last_message_id"], self.msg_a2)
        kinds = {c["kind"] for c in app.list_cursors("富德系统支持")}
        self.assertEqual(kinds, {"需求分析", "事件复盘"})

    def test_save_cursor_overwrites_same_kind(self):
        app.save_cursor("富德系统支持", "需求分析", self.msg_a1, kind_label="需求汇集")
        saved = app.save_cursor("富德系统支持", "需求分析", self.msg_a3, kind_label="需求统计")
        self.assertEqual(saved["last_message_id"], self.msg_a3)
        self.assertEqual(saved["kind_label"], "需求统计")
        self.assertEqual(saved["last_sort_seq"], 30)
        rows = app.list_cursors("富德系统支持")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["last_message_id"], self.msg_a3)

    def test_save_cursor_rejects_missing_message(self):
        with self.assertRaises(ValueError):
            app.save_cursor("富德系统支持", "需求分析", 999999)

    def test_save_cursor_rejects_other_group_message(self):
        with self.assertRaises(ValueError):
            app.save_cursor("富德系统支持", "需求分析", self.msg_b1)
        self.assertIsNone(app.get_cursor("富德系统支持", "需求分析"))

    def test_get_cursor_none_when_missing(self):
        self.assertIsNone(app.get_cursor("富德系统支持", "需求分析"))

    def test_get_cursor_none_when_message_deleted(self):
        app.save_cursor("富德系统支持", "需求分析", self.msg_a2)
        con = store.connect()
        try:
            con.execute("DELETE FROM messages WHERE id=?", (self.msg_a2,))
            con.commit()
        finally:
            con.close()
        self.assertIsNone(app.get_cursor("富德系统支持", "需求分析"))

    def test_list_cursors_filters_by_group(self):
        app.save_cursor("富德系统支持", "需求分析", self.msg_a1)
        app.save_cursor("其他群", "需求分析", self.msg_b1)
        only = app.list_cursors("富德系统支持")
        self.assertEqual([c["chat_wxid"] for c in only], ["434@chatroom"])
        all_rows = app.list_cursors()
        self.assertEqual(len(all_rows), 2)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `./.venv/bin/python -m unittest tests.test_app_cursors -v`

Expected: FAIL with `AttributeError: module 'ppchat.app' has no attribute 'save_cursor'` (or `list_cursors` / `get_cursor`).

- [ ] **Step 3: Add the table and make `connect()` initialize schema**

In `ppchat/store.py`, append this table to `SCHEMA` immediately before `CREATE TABLE IF NOT EXISTS meta`:

```sql
CREATE TABLE IF NOT EXISTS analysis_cursors (
    chat_wxid       TEXT NOT NULL,
    kind            TEXT NOT NULL,
    kind_label      TEXT,
    last_message_id INTEGER NOT NULL,
    last_sort_seq   INTEGER,
    last_ts         INTEGER,
    updated_at      INTEGER,
    PRIMARY KEY (chat_wxid, kind)
);
```

Change `connect()` to initialize schema on every open (idempotent). Replace the body with:

```python
def connect() -> sqlite3.Connection:
    config.PPCHAT_HOME.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(config.STORE_DB)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    init(con)
    return con
```

Do not add any cursor helpers to `store.py`. Do not change `SCHEMA_VERSION`.

- [ ] **Step 4: Implement the three app functions**

In `ppchat/app.py`:

1. Add `import time` next to the existing imports.
2. Append the following after `save_requirements` (before `render_summary_md`):

```python
def _cursor_row(row, name: str) -> dict:
    return {
        "chat_wxid": row["chat_wxid"],
        "name": name,
        "kind": row["kind"],
        "kind_label": row["kind_label"],
        "last_message_id": row["last_message_id"],
        "last_sort_seq": row["last_sort_seq"],
        "last_ts": row["last_ts"],
        "updated_at": row["updated_at"],
    }


def list_cursors(group: str | None = None) -> list[dict]:
    con = store.connect()
    try:
        sql = (
            "SELECT ac.chat_wxid, ac.kind, ac.kind_label, ac.last_message_id, "
            "ac.last_sort_seq, ac.last_ts, ac.updated_at, ch.name "
            "FROM analysis_cursors ac JOIN chats ch ON ch.wxid=ac.chat_wxid"
        )
        args: list = []
        if group is not None:
            wxid, _ = resolve_group(con, group)
            sql += " WHERE ac.chat_wxid=?"
            args.append(wxid)
        sql += " ORDER BY ch.name, ac.kind"
        return [_cursor_row(r, r["name"]) for r in con.execute(sql, args)]
    finally:
        con.close()


def get_cursor(group: str, kind: str) -> dict | None:
    con = store.connect()
    try:
        wxid, name = resolve_group(con, group)
        row = con.execute(
            "SELECT chat_wxid, kind, kind_label, last_message_id, "
            "last_sort_seq, last_ts, updated_at "
            "FROM analysis_cursors WHERE chat_wxid=? AND kind=?",
            (wxid, kind),
        ).fetchone()
        if not row:
            return None
        ok = con.execute(
            "SELECT m.id FROM messages m JOIN chats c ON c.id=m.chat_id "
            "WHERE m.id=? AND c.wxid=?",
            (row["last_message_id"], wxid),
        ).fetchone()
        if not ok:
            return None
        return _cursor_row(row, name)
    finally:
        con.close()


def save_cursor(group: str, kind: str, last_message_id: int,
                kind_label: str | None = None) -> dict:
    con = store.connect()
    try:
        wxid, name = resolve_group(con, group)
        msg = con.execute(
            "SELECT m.id, m.sort_seq, m.ts, c.wxid FROM messages m "
            "JOIN chats c ON c.id=m.chat_id WHERE m.id=?",
            (last_message_id,),
        ).fetchone()
        if not msg:
            raise ValueError(f"message {last_message_id} not found")
        if msg["wxid"] != wxid:
            raise ValueError(f"message {last_message_id} is not in chat {wxid}")
        label = kind if kind_label is None else kind_label
        now = int(time.time())
        con.execute(
            "INSERT INTO analysis_cursors"
            "(chat_wxid,kind,kind_label,last_message_id,last_sort_seq,last_ts,updated_at)"
            " VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(chat_wxid,kind) DO UPDATE SET "
            "kind_label=excluded.kind_label,"
            "last_message_id=excluded.last_message_id,"
            "last_sort_seq=excluded.last_sort_seq,"
            "last_ts=excluded.last_ts,"
            "updated_at=excluded.updated_at",
            (wxid, kind, label, last_message_id, msg["sort_seq"], msg["ts"], now),
        )
        con.commit()
        return {
            "chat_wxid": wxid, "name": name, "kind": kind, "kind_label": label,
            "last_message_id": last_message_id, "last_sort_seq": msg["sort_seq"],
            "last_ts": msg["ts"], "updated_at": now,
        }
    finally:
        con.close()
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `./.venv/bin/python -m unittest tests.test_app_cursors -v`

Expected: all 7 tests PASS.

- [ ] **Step 6: Commit**

```bash
git add ppchat/store.py ppchat/app.py tests/test_app_cursors.py
git commit -m "$(cat <<'EOF'
feat: persist per-group analysis cursors

Save the last processed message per chat and kind so a later session
can resume from that watermark.
EOF
)"
```

---

### Task 2: Incremental export after a cursor

**Files:**
- Modify: `ppchat/store.py` (`get_messages`)
- Modify: `ppchat/app.py` (`export_after`)
- Modify: `tests/test_app_cursors.py` (add export tests to the existing class)

**Interfaces:**
- Consumes: `app.save_cursor`, `app.get_cursor`, `store.get_messages`, `app.bundle_dir`, `app.display_text`, `app._msg_raw`
- Produces:
  - `store.get_messages(..., after_sort_seq: int | None = None)` — when set, `AND m.sort_seq > after_sort_seq`
  - `app.export_after(group: str, after_message_id: int | None = None, since: int | None = None, until: int | None = None) -> dict`
  - Bundle matches `export_day` (`group`, `messages`, `message_count`, `participants`, `_bundle_dir`) plus `after_message_id`, `since`, `until`
  - Lower bound: if `after_message_id` is set, ignore `since` and take `sort_seq` strictly greater than that message
  - Raises `ValueError` if both `after_message_id` and `since` are `None`
  - Writes `out/<safe-group>/since-<id-or-YYYY-MM-DD>/messages.json`

- [ ] **Step 1: Write the failing tests**

Append these methods to `CursorTests` in `tests/test_app_cursors.py` (keep the existing `setUp` / cursor tests):

```python
    def test_export_after_excludes_cursor_message(self):
        bundle = app.export_after("富德系统支持", after_message_id=self.msg_a1)
        ids = [m["id"] for m in bundle["messages"]]
        self.assertEqual(ids, [self.msg_a2, self.msg_a3])
        self.assertEqual(bundle["after_message_id"], self.msg_a1)
        self.assertTrue(
            (config.OUT_DIR / "富德系统支持" / f"since-{self.msg_a1}" / "messages.json").is_file()
        )

    def test_export_after_after_id_wins_over_since(self):
        # since is before msg_a1; after_message_id is msg_a1 → must start at a2
        bundle = app.export_after(
            "富德系统支持", after_message_id=self.msg_a1, since=1_700_000_000
        )
        self.assertEqual([m["id"] for m in bundle["messages"]], [self.msg_a2, self.msg_a3])

    def test_export_after_since_and_until(self):
        bundle = app.export_after(
            "富德系统支持", since=1_724_000_100, until=1_724_000_200
        )
        self.assertEqual([m["id"] for m in bundle["messages"]], [self.msg_a2])
        day = __import__("datetime").datetime.fromtimestamp(1_724_000_100).strftime("%Y-%m-%d")
        self.assertTrue(
            (config.OUT_DIR / "富德系统支持" / f"since-{day}" / "messages.json").is_file()
        )

    def test_export_after_requires_bound(self):
        with self.assertRaises(ValueError):
            app.export_after("富德系统支持")

    def test_export_after_missing_after_id(self):
        with self.assertRaises(ValueError):
            app.export_after("富德系统支持", after_message_id=999999)

    def test_export_after_empty_does_not_change_cursor(self):
        app.save_cursor("富德系统支持", "需求分析", self.msg_a3)
        before = app.get_cursor("富德系统支持", "需求分析")
        bundle = app.export_after("富德系统支持", after_message_id=self.msg_a3)
        self.assertEqual(bundle["message_count"], 0)
        after = app.get_cursor("富德系统支持", "需求分析")
        self.assertEqual(before["last_message_id"], after["last_message_id"])
        self.assertEqual(before["updated_at"], after["updated_at"])
```

- [ ] **Step 2: Run the new tests to verify they fail**

Run: `./.venv/bin/python -m unittest tests.FAKESECRET_i2j3k4l5m6n7o8p9q0r1 tests.FAKESECRET_u2v3w4x5y6z7a8b9c0d1 -v`

Expected: FAIL with `AttributeError: module 'ppchat.app' has no attribute 'export_after'`.

- [ ] **Step 3: Add `after_sort_seq` to `get_messages`**

In `ppchat/store.py`, change `get_messages` to:

```python
def get_messages(con, chat_wxid: str, since: int | None = None, until: int | None = None,
                 limit: int = 500, offset: int = 0,
                 after_sort_seq: int | None = None) -> list[dict]:
    sql = (
        "SELECT m.id, m.ts, m.sort_seq, m.type, m.local_type, m.sender_wxid, "
        "COALESCE(c.remark, c.display_name, m.sender_wxid) AS sender_name, "
        "m.text, "
        "(SELECT COUNT(*) FROM attachments a WHERE a.message_id=m.id) AS n_attachments "
        "FROM messages m "
        "JOIN chats ch ON ch.id=m.chat_id "
        "LEFT JOIN contacts c ON c.id=m.sender_id "
        "WHERE ch.wxid=?"
    )
    args: list = [chat_wxid]
    if after_sort_seq is not None:
        sql += " AND m.sort_seq>?"; args.append(after_sort_seq)
    if since is not None:
        sql += " AND m.ts>=?"; args.append(since)
    if until is not None:
        sql += " AND m.ts<?"; args.append(until)
    sql += " ORDER BY m.sort_seq ASC, m.ts ASC LIMIT ? OFFSET ?"
    args += [limit, offset]
    return [dict(r) for r in con.execute(sql, args).fetchall()]
```

Existing callers stay valid (`after_sort_seq` defaults to `None`).

- [ ] **Step 4: Implement `export_after`**

In `ppchat/app.py`, add after `export_day` (keep `export_day` unchanged):

```python
def export_after(group_query: str, after_message_id: int | None = None,
                 since: int | None = None, until: int | None = None) -> dict:
    if after_message_id is None and since is None:
        raise ValueError("export_after requires after_message_id or since")
    con = store.connect()
    try:
        wxid, name = resolve_group(con, group_query)
        after_seq = None
        since_used = since
        if after_message_id is not None:
            msg = con.execute(
                "SELECT m.sort_seq, c.wxid FROM messages m "
                "JOIN chats c ON c.id=m.chat_id WHERE m.id=?",
                (after_message_id,),
            ).fetchone()
            if not msg or msg["wxid"] != wxid:
                raise ValueError(f"message {after_message_id} not found in {wxid}")
            after_seq = msg["sort_seq"]
            since_used = None  # after_message_id wins the lower bound
        rows = store.get_messages(
            con, wxid, since=since_used, until=until,
            after_sort_seq=after_seq, limit=100000,
        )
        messages = []
        pcount: dict[str, int] = {}
        for r in rows:
            imgs = store.get_images(con, r["id"]) if r["n_attachments"] else []
            messages.append({
                "id": r["id"],
                "ts": r["ts"],
                "time": _dt.datetime.fromtimestamp(r["ts"]).strftime("%H:%M"),
                "sender": r["sender_name"],
                "type": r["type"],
                "text": display_text(r["type"], r["text"], _msg_raw(con, r["id"])),
                "images": [{"message_id": r["id"], "src_ref": im["src_ref"],
                            "local_path": im["local_path"]} for im in imgs],
            })
            pcount[r["sender_name"]] = pcount.get(r["sender_name"], 0) + 1
        if after_message_id is not None:
            stamp = str(after_message_id)
        else:
            stamp = _dt.datetime.fromtimestamp(since).strftime("%Y-%m-%d")
        bundle = {
            "group": {"wxid": wxid, "name": name},
            "message_count": len(messages),
            "participants": [{"name": k, "message_count": v}
                             for k, v in sorted(pcount.items(), key=lambda x: -x[1])],
            "messages": messages,
            "after_message_id": after_message_id,
            "since": since,
            "until": until,
        }
        d = bundle_dir(name, f"since-{stamp}")
        d.mkdir(parents=True, exist_ok=True)
        (d / "messages.json").write_text(
            json.dumps(bundle, ensure_ascii=False, indent=2))
        bundle["_bundle_dir"] = str(d)
        return bundle
    finally:
        con.close()
```

- [ ] **Step 5: Run all cursor tests**

Run: `./.venv/bin/python -m unittest tests.test_app_cursors -v`

Expected: all tests PASS (Task 1 + Task 2).

Also run: `./.venv/bin/python -m unittest tests.test_images tests.test_provider tests.test_windows_provider -v`

Expected: PASS (no regressions). Skip `tests.test_wechat_app` if it is untracked / not part of this change.

- [ ] **Step 6: Commit**

```bash
git add ppchat/store.py ppchat/app.py tests/test_app_cursors.py
git commit -m "$(cat <<'EOF'
feat: export messages after an analysis cursor

Add export_after so agents can pull only messages beyond the last
processed watermark, never the whole chat by accident.
EOF
)"
```

---

### Task 3: Agent workflow in SKILL.md + app docstring

**Files:**
- Modify: `SKILL.md` (日常流程 section)
- Modify: `ppchat/app.py` (module docstring only)

**Interfaces:**
- Consumes: `list_cursors`, `get_cursor`, `save_cursor`, `export_after` as defined in Tasks 1–2
- Produces: documented agent steps; no new Python functions

- [ ] **Step 1: Extend the `app.py` module docstring**

Replace the opening paragraph (keep the existing summary/requirements schemas) so it also names the cursor APIs. The top of the file should read:

```python
"""Application layer (Approach A): assemble a group's messages into an
analysis-ready bundle, persist summary/requirements, and remember how far
each kind of analysis has read.

  - summary.json / summary.md   (daily summary: topics, participants, todos)
  - requirements.json           (needs extracted from the day, with linked images)
  - analysis_cursors            (per group + kind watermark in ppchat.db)

The *reasoning* (writing the summary/requirements, matching kind names) is
done by the Cursor agent. This module owns data assembly + output contracts
+ cursor persistence; it has no LLM dependency and no kind-alias table.

Cursors
-------
list_cursors(group=None) -> list[dict]
get_cursor(group, kind) -> dict | None
    None if missing, or if last_message_id was deleted / wrong chat.
save_cursor(group, kind, last_message_id, kind_label=None) -> dict
    ValueError if the message is missing or not in that group.
export_after(group, after_message_id=None, since=None, until=None) -> dict
    Requires after_message_id or since. after_message_id wins the lower bound
    (sort_seq strictly greater). Writes out/<group>/since-<id|date>/messages.json.

Output schemas
--------------
```

Leave the existing `summary.json` / `requirements.json` schema blocks unchanged after that header.

- [ ] **Step 2: Add the agent workflow to `SKILL.md`**

Insert this section after `### 3. 汇总 + 需求提取（agent 推理，Approach A）` and before `## 本地 HTTP API`:

```markdown
### 4. 事件分析位点（跨对话续跑）

位点按「群 + 种类」记在 `~/.ppchat/ppchat.db` 的 `analysis_cursors`。种类名由你（agent）对照已有列表识别，代码不对词、没有别名表。

```bash
./.venv/bin/python -c "from ppchat import app; print(app.list_cursors('富德系统支持'))"
./.venv/bin/python -c "from ppchat import app; print(app.get_cursor('富德系统支持','需求分析'))"
./.venv/bin/python -c "from ppchat import app; b=app.export_after('富德系统支持', after_message_id=123); print(b['_bundle_dir'], b['message_count'])"
./.venv/bin/python -c "from ppchat import app; print(app.save_cursor('富德系统支持','需求分析', 456, kind_label='需求统计'))"
```

编排：

1. `parse.ingest` 目标群（与现在相同）。
2. 从用户话里解析群；对不上或多个匹配则先问，不写位点。
3. `list_cursors(group)`，判断此次分析对应哪个已有 `kind`，或应新开。
   - 对不上 / 多个都像：问用户。
   - 续跑：用**已有行的** `kind` 调 `get_cursor`（不要因为用户说了近义词就另写一行）。
   - 新开：用用户这句话里的说法当 `kind`。
4. 无位点（`get_cursor` 为 `None`，含消息已删导致的失效）：问从哪天或哪条开始。不要 `export_after` 全量，也不要默认「今天」。
5. 有位点：`export_after(group, after_message_id=cursor['last_message_id'])`。
6. 用户指定了日期区间：`export_after(group, since=..., until=...)`（unix 秒；`until` 不含）。
7. `message_count == 0`：告诉用户没有新消息，**不要** `save_cursor`。
8. 读 bundle 做分析，按现有方式写产物（`save_requirements` / `save_summary`）。
9. 用 bundle **最后一条**的 `id` 调 `save_cursor`。结束时用一句话说清：种类、推到哪条消息、时间。

说法对照：

- 「根据最近聊天做需求汇集」→ 有位点从其后开始；没有则先问起点。
- 「从上一次需求分析之后再统计」→ 对照已有种类续跑，复用该行 `kind`。
- 「从 8 月 20 日开始做事件复盘」→ 新种类 `事件复盘`，`since` 为那天 0 点。
```

Also add one line under `## 现状 / 未做`:

```markdown
- 分析位点已落地（`app.list_cursors` / `get_cursor` / `save_cursor` / `export_after`）。种类语义匹配由 agent 做，不在代码里。
```

- [ ] **Step 3: Sanity-check the skill commands parse**

Run:

```bash
./.venv/bin/python -c "from ppchat import app; print(hasattr(app,'list_cursors'), hasattr(app,'export_after'))"
```

Expected: `True True`

- [ ] **Step 4: Commit**

```bash
git add SKILL.md ppchat/app.py
git commit -m "$(cat <<'EOF'
docs: document analysis-cursor agent workflow

Tell the skill to list existing kinds, resume from the watermark, and
record the last processed message after each analysis.
EOF
)"
```

---

## Self-review (plan vs spec)

| Spec requirement | Task |
|---|---|
| Table `analysis_cursors`, PK `(chat_wxid, kind)` | Task 1 |
| `list_cursors` / `get_cursor` / `save_cursor` | Task 1 |
| Stale `last_message_id` → `get_cursor` is `None` | Task 1 |
| Two kinds do not overwrite; same kind overwrites | Task 1 |
| `save_cursor` rejects missing / wrong-chat message | Task 1 |
| No helpers on Access API | Task 1 (only schema + `connect`/`get_messages` filter) |
| `export_after`, exclusive `sort_seq`, after-id wins | Task 2 |
| Both bounds empty → error | Task 2 |
| Empty export does not change cursor | Task 2 |
| Bundle written under `out/<group>/since-...` | Task 2 |
| Agent kind matching, ask on first run / ambiguity | Task 3 (`SKILL.md`) |
| `export_day` unchanged | Task 2 constraint |
| No `resolve_kind` / `reset_cursor` / alias table | Global constraint |

No placeholders left. Signatures are consistent across tasks (`kind_label`, `after_message_id`, `last_sort_seq`).
