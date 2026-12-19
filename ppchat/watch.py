"""Poll one WeChat group: decrypt -> ingest into ~/.ppchat/ppchat.db every N seconds.

Run:
    ./.venv/bin/python -m ppchat.watch 富德系统支持            # every 60 s
    ./.venv/bin/python -m ppchat.watch 43421369381@chatroom --interval 30

The group argument is a wxid (xxx@chatroom) or a (partial) name / pinyin; it is
resolved via ppchat.search (store first, then WeChat contact.db) and must match
exactly one chat. Each tick calls parse.ingest(chat_wxid), which is idempotent
(INSERT OR IGNORE on (chat_id, src_local_id)), so only new messages are added.
Errors in a tick (e.g. a torn page while WeChat is checkpointing) are logged and
retried on the next tick. Ctrl-C to stop.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import sys
import time

from . import parse, search


def _now() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def resolve(query: str) -> tuple[str, str]:
    return search.resolve_one(query)


def tick(wxid: str) -> int:
    return parse.ingest(chat_wxid=wxid)["messages_inserted"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Poll one WeChat group into ppchat.db")
    ap.add_argument("group", help="group wxid (xxx@chatroom), (partial) name or pinyin")
    ap.add_argument("--interval", type=int, default=60, help="seconds between pulls (default 60)")
    ap.add_argument("--once", action="store_true", help="pull once and exit")
    args = ap.parse_args(argv)

    try:
        wxid, name = resolve(args.group)
    except (LookupError, RuntimeError) as e:
        print(e, file=sys.stderr)
        return 2

    print(f"[{_now()}] watching {name} ({wxid}) every {args.interval}s — Ctrl-C to stop",
          flush=True)
    try:
        while True:
            t0 = time.monotonic()
            try:
                n = tick(wxid)
                print(f"[{_now()}] +{n} new ({time.monotonic() - t0:.1f}s)", flush=True)
            except Exception as e:  # transient: torn page during checkpoint, db locked, ...
                print(f"[{_now()}] tick failed: {type(e).__name__}: {e}", file=sys.stderr,
                      flush=True)
            if args.once:
                return 0
            time.sleep(max(args.interval - (time.monotonic() - t0), 1))
    except KeyboardInterrupt:
        print(f"\n[{_now()}] stopped", flush=True)
        return 0


if __name__ == "__main__":
    sys.exit(main())
