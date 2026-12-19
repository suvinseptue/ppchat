"""Live polling: store after_id / recent queries, /live/messages endpoint, watch.resolve."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from ppchat import config, store, watch


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        home = Path(self.td.name)
        self._old = (config.PPCHAT_HOME, config.STORE_DB)
        config.PPCHAT_HOME = home
        config.STORE_DB = home / "ppchat.db"
        con = store.connect()
        gid = store.upsert_chat(con, "434@chatroom", "group", "富德系统支持")
        cid = store.upsert_contact(con, "wxid_a", "Alice", None)
        self.ids = []
        for i in range(1, 6):
            self.ids.append(store.insert_message(
                con, chat_id=gid, src_local_id=i, svr_id=f"s{i}", sender_wxid="wxid_a",
                sender_id=cid, ts=1_724_000_000 + i, sort_seq=i * 10,
                type="image" if i == 5 else "text", local_type=3 if i == 5 else 1,
                text=None if i == 5 else f"m{i}",
                raw=json.dumps({"content": "", "source": ""}),
            ))
        con.commit()
        con.close()

    def tearDown(self):
        config.PPCHAT_HOME, config.STORE_DB = self._old
        self.td.cleanup()

    def test_after_id_returns_only_newer(self):
        con = store.connect()
        rows = store.get_messages(con, "434@chatroom", after_id=self.ids[2])
        con.close()
        self.assertEqual([r["id"] for r in rows], self.ids[3:])

    def test_recent_returns_last_n_oldest_first(self):
        con = store.connect()
        rows = store.get_recent_messages(con, "434@chatroom", 2)
        self.assertEqual([r["id"] for r in rows], self.ids[3:])
        self.assertEqual(len(store.get_recent_messages(con, "434@chatroom", 50)), 5)
        con.close()

    def test_live_endpoint_initial_and_poll(self):
        from ppchat import api_http
        first = api_http.live_messages(chat="434@chatroom", after_id=None, tail=3)
        self.assertEqual([r["id"] for r in first], self.ids[2:])
        self.assertEqual(first[-1]["display"], "[图片]")
        self.assertEqual(first[0]["display"], "m3")
        self.assertEqual(api_http.live_messages(chat="434@chatroom",
                                                after_id=self.ids[-1], tail=100), [])
        self.assertTrue(api_http.LIVE_HTML.is_file())

    def test_resolve_by_name_and_raw_wxid(self):
        from unittest import mock
        from ppchat import search
        with mock.patch.object(search, "search_wechat", return_value=[]):
            self.assertEqual(watch.resolve("富德")[0], "434@chatroom")
            self.assertEqual(watch.resolve("777@chatroom"), ("777@chatroom", "777@chatroom"))
            with self.assertRaises(LookupError):
                watch.resolve("不存在的群")

if __name__ == "__main__":
    unittest.main()
