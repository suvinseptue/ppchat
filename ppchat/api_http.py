"""Local HTTP API exposing the generic Access API primitives.

Deliberately generic and read-only: single-message / single-chat data access, no
business logic (no summary/requirements endpoints here — those are app-layer
artifacts). Bound to 127.0.0.1 only.

Run:
    ./.venv/bin/python -m ppchat.api_http           # serves 127.0.0.1:5030
                                                    # live page: http://127.0.0.1:5030/
    ./.venv/bin/uvicorn ppchat.api_http:app --host 127.0.0.1 --port 5030
"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response

from . import app as ppapp
from . import search as ppsearch
from . import image_sync, store

LIVE_HTML = Path(__file__).parent / "static" / "live.html"

app = FastAPI(title="ppchat local API", version="1.0", docs_url="/docs")


def _con():
    return store.connect()


@app.get("/health")
def health():
    con = _con()
    try:
        n = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        g = con.execute("SELECT COUNT(*) FROM chats").fetchone()[0]
        return {"ok": True, "chats": g, "messages": n}
    finally:
        con.close()


@app.get("/groups")
def groups():
    con = _con()
    try:
        return store.get_groups(con)
    finally:
        con.close()


@app.get("/chats/search")
def chats_search(
    q: str = Query(..., min_length=1, description="name, wxid, remark or pinyin fragment"),
    wechat: bool = Query(False, description="also search WeChat contact.db (chats not yet ingested)"),
    groups_only: bool = Query(False),
    limit: int = Query(50, ge=1, le=500),
):
    try:
        return ppsearch.search_chats(q, include_wechat=wechat, groups_only=groups_only,
                                     limit=limit)
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))


@app.get("/contacts")
def contacts():
    con = _con()
    try:
        return store.get_contacts(con)
    finally:
        con.close()


@app.get("/messages")
def messages(
    chat: str = Query(..., description="chat wxid, e.g. 43421369381@chatroom"),
    since: int | None = Query(None, description="unix seconds inclusive"),
    until: int | None = Query(None, description="unix seconds exclusive"),
    limit: int = Query(500, ge=1, le=100000),
    offset: int = Query(0, ge=0),
    after_id: int | None = Query(None, description="only messages with id > after_id"),
):
    con = _con()
    try:
        return store.get_messages(con, chat, since=since, until=until,
                                  limit=limit, offset=offset, after_id=after_id)
    finally:
        con.close()


@app.get("/", include_in_schema=False)
def live_page():
    return FileResponse(LIVE_HTML)


@app.get("/live/messages")
def live_messages(
    chat: str = Query(..., description="chat wxid"),
    after_id: int | None = Query(None, description="poll cursor: messages with id > after_id"),
    tail: int = Query(100, ge=1, le=2000, description="initial load size when after_id is unset"),
):
    """Display-ready rows for the live page (non-text rendered as [图片]/[引用] ...)."""
    con = _con()
    try:
        if after_id is None:
            rows = store.get_recent_messages(con, chat, tail)
        else:
            rows = store.get_messages(con, chat, after_id=after_id, limit=2000)
        for r in rows:
            raw = None if r["type"] == "text" else ppapp._msg_raw(con, r["id"])
            r["display"] = ppapp.display_text(r["type"], r["text"], raw)
            if r["type"] == "image":
                r["images"] = _previews(con, r["id"])
        return rows
    finally:
        con.close()


@app.get("/messages/{message_id}")
def message(message_id: int):
    con = _con()
    try:
        m = store.get_message(con, message_id)
        if not m:
            raise HTTPException(status_code=404, detail="message not found")
        return m
    finally:
        con.close()


@app.get("/messages/{message_id}/images")
def message_images(message_id: int):
    con = _con()
    try:
        return store.get_images(con, message_id)
    finally:
        con.close()


def _previews(con, message_id):
    return [
        {"id": im["id"], "status": im["status"],
         "url": f"/images/{im['id']}" if im["status"] == "extracted" else None}
        for im in store.get_images(con, message_id)
    ]


@app.get("/live/images")
def live_images(ids: list[int] = Query(..., min_length=1, max_length=100)):
    """Refresh pending thumbnails independently of the message cursor."""
    con = _con()
    try:
        return {mid: _previews(con, mid) for mid in ids}
    finally:
        con.close()


@app.get("/live/photos")
def photo_history(chat: str):
    """All linked images in this chat, independent of the live message cursor."""
    con = _con()
    try:
        rows = con.execute(
            "SELECT a.id, a.message_id, m.ts, "
            "COALESCE(c.remark, c.display_name, m.sender_wxid) AS sender_name "
            "FROM messages m JOIN chats ch ON ch.id=m.chat_id "
            "JOIN attachments a ON a.message_id=m.id "
            "LEFT JOIN contacts c ON c.id=m.sender_id "
            "WHERE ch.wxid=? AND a.kind='image' AND a.status='extracted' "
            "ORDER BY m.sort_seq DESC, m.id DESC", (chat,))
        return [dict(r, url=f"/images/{r['id']}") for r in rows]
    finally:
        con.close()


@app.get("/images/{attachment_id}")
def image_file(attachment_id: int, thumb: bool = False):
    con = _con()
    try:
        row = con.execute("SELECT * FROM attachments WHERE id=? AND kind='image'",
                          (attachment_id,)).fetchone()
    finally:
        con.close()
    if row is None:
        raise HTTPException(404, "image unavailable")
    try:
        data, ext = image_sync.read_attachment(row)
        if thumb:
            data, ext = image_sync.preview(data), "png"
    except image_sync.IMAGE_ERRORS:
        raise HTTPException(404, "image unavailable") from None
    mime = "image/jpeg" if ext == "jpg" else f"image/{ext}"
    return Response(data, media_type=mime, headers={
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Cross-Origin-Resource-Policy": "same-origin",
    })


def main():
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=5030, log_level="info")


if __name__ == "__main__":
    main()
