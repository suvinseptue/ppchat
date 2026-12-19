"""Chat search by name / wxid (store + WeChat contact.db fallback)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ppchat import config, search, store


def _wechat_row(wxid, name):
    return {"wxid": wxid, "name": name, "type": search._type_of(wxid),
            "message_count": None, "in_store": False}


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        home = Path(self.td.name)
        self._old = (config.PPCHAT_HOME, config.STORE_DB)
        config.PPCHAT_HOME = home
        config.STORE_DB = home / "ppchat.db"
        con = store.connect()
        g1 = store.upsert_chat(con, "434@chatroom", "group", "富德系统支持")
        store.upsert_chat(con, "435@chatroom", "group", "富德财务")
        store.upsert_chat(con, "500@chatroom", "group", "集装箱-张总")
        store.upsert_chat(con, "wxid_zhang", "private", "张总")
        store.upsert_chat(con, "600@chatroom", "group", "100%_test")
        store.insert_message(con, chat_id=g1, src_local_id=1, svr_id=None, sender_wxid=None,
                             sender_id=None, ts=1, sort_seq=1, type="text", local_type=1,
                             text="x", raw=None)
        con.commit()
        con.close()
        # never decrypt the real WeChat db from tests
        self.wechat = mock.patch.object(search, "search_wechat", return_value=[]).start()

    def tearDown(self):
        mock.patch.stopall()
        config.PPCHAT_HOME, config.STORE_DB = self._old
        self.td.cleanup()

    def test_store_by_name_and_wxid(self):
        con = store.connect()
        names = [r["name"] for r in search.search_store(con, "富德")]
        self.assertEqual(sorted(names), ["富德系统支持", "富德财务"])
        self.assertEqual(names[0], "富德系统支持")          # more messages ranks first
        self.assertEqual([r["wxid"] for r in search.search_store(con, "435@")], ["435@chatroom"])
        con.close()

    def test_exact_name_ranks_first_and_groups_filter(self):
        con = store.connect()
        rows = search.search_store(con, "张总")
        self.assertEqual(rows[0]["wxid"], "wxid_zhang")
        self.assertEqual([r["wxid"] for r in search.search_store(con, "张总", groups_only=True)],
                         ["500@chatroom"])
        con.close()

    def test_like_wildcards_are_literal(self):
        con = store.connect()
        self.assertEqual([r["wxid"] for r in search.search_store(con, "%_")], ["600@chatroom"])
        self.assertEqual(sorted(r["wxid"] for r in search.search_store(con, "_")),
                         ["600@chatroom", "wxid_zhang"])       # literal "_", not "any char"
        con.close()

    def test_search_chats_merges_wechat_without_duplicates(self):
        self.wechat.return_value = [_wechat_row("434@chatroom", "富德系统支持"),
                                    _wechat_row("777@chatroom", "富德新群")]
        rows = search.search_chats("富德")
        self.assertEqual([r["wxid"] for r in rows],
                         ["434@chatroom", "435@chatroom", "777@chatroom"])
        self.assertFalse(rows[-1]["in_store"])
        self.assertEqual(search.search_chats("   "), [])

    def test_wechat_only_match_of_stored_chat_reports_store_info(self):
        # e.g. pinyin "fdjt" matches only in contact.db, but the chat is ingested
        self.wechat.return_value = [_wechat_row("434@chatroom", "富德系统支持")]
        rows = search.search_chats("fdjt")
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["in_store"])
        self.assertEqual(rows[0]["message_count"], 1)

    def test_resolve_one(self):
        self.assertEqual(search.resolve_one("富德系统"), ("434@chatroom", "富德系统支持"))
        self.assertEqual(search.resolve_one("张总")[0], "wxid_zhang")      # exact beats partial
        with self.assertRaises(LookupError) as cm:
            search.resolve_one("富德")                                   # ambiguous
        self.assertIn("435@chatroom", str(cm.exception))
        self.assertEqual(search.resolve_one("999@chatroom"), ("999@chatroom", "999@chatroom"))

    def test_resolve_one_falls_back_to_wechat(self):
        self.wechat.return_value = [_wechat_row("888@chatroom", "新项目群")]
        self.assertEqual(search.resolve_one("新项目"), ("888@chatroom", "新项目群"))
        self.wechat.return_value = []
        with self.assertRaises(LookupError):
            search.resolve_one("不存在")

    def test_api_endpoint(self):
        from ppchat import api_http
        rows = api_http.chats_search(q="集装箱", wechat=False, groups_only=False, limit=50)
        self.assertEqual([r["wxid"] for r in rows], ["500@chatroom"])
        self.wechat.assert_not_called()


if __name__ == "__main__":
    unittest.main()
