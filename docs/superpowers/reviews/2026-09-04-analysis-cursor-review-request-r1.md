# Code Review Request: Analysis Cursor (Round 1)

You are a senior code reviewer with expertise in software architecture, design
patterns, and best practices. Review this implementation independently.

**Do not trust the implementer's reports.** They may be incomplete, inaccurate,
or optimistic. Verify everything by reading the actual code.

## Project Background

ppchat is a local WeChat 4.x chat-log toolkit (macOS / Windows). It decrypts
WeChat DBs, stores a normalized copy in `~/.ppchat/ppchat.db`, and exposes a
dumb Access API (`store.get_messages`, etc.). A Cursor agent does the reasoning:
daily summaries and requirement extraction live in `ppchat/app.py` and `SKILL.md`.

This change adds a **per-group, per-kind message watermark** so a later
conversation can continue analysis from the last processed message instead of
re-scanning a whole day or the whole chat.

Tech stack: Python 3, stdlib `sqlite3` / `unittest`. No new dependencies.

## Requirements

Spec: `docs/superpowers/specs/2026-09-04-analysis-cursor-design.md`
Plan: `docs/superpowers/plans/2026-09-04-analysis-cursor.md`

Confirmed semantics:

- One row per `(chat_wxid, kind)`. `kind` is the exact first-write string.
- No code-side alias table / `resolve_kind`. The agent matches synonyms.
- No `reset_cursor`. Overwrite via `save_cursor`.
- First run (no cursor): agent asks where to start; never dump the whole chat.
- Advance to the last message actually processed in that run.
- "After" means `sort_seq` strictly greater than the cursor message.
- Access API must not grow cursor helpers. A generic `after_sort_seq` on
  `get_messages` is allowed.
- `export_day` must stay unchanged.
- Do not bump `SCHEMA_VERSION`; `CREATE TABLE IF NOT EXISTS` is enough.
- Tests are stdlib `unittest` only. Do not test LLM kind matching.

## Scope of Changes

- Repository: `/Users/yangsuwen/Projects/ppchat`
- Branch: `cursor/wechat-chatlog-decrypt-pipeline`
- Full range: `d2a2b9bc4bdd5dcd17ecdd006007511db415d023`..`9fe96f6e284a0546546e7c7e6f63b6d75d94a416`

Review package (optional): `.superpowers/sdd/review-d2a2b9b..9fe96f6.diff`

### Task Breakdown

#### Task 1: Cursor table + list/get/save
- Commits: `d2a2b9bc4bdd5dcd17ecdd006007511db415d023`..`4bc5e0ebcc27fb5206366316a9959cf92adbd904`
- Files: `ppchat/store.py`, `ppchat/app.py`, `tests/test_app_cursors.py`
- Requirements: table `analysis_cursors` PK `(chat_wxid, kind)`; `connect()` calls `init()`; `list_cursors` / `get_cursor` / `save_cursor` on `app.py` only; dict keys `chat_wxid`, `name`, `kind`, `kind_label`, `last_message_id`, `last_sort_seq`, `last_ts`, `updated_at`; `save_cursor` raises `ValueError` if message missing or wrong chat; `get_cursor` is `None` if missing or last message deleted; two kinds do not overwrite; same kind overwrites; no `SCHEMA_VERSION` bump; no store cursor helpers.
- Implementer's claims: DONE. 7/7 tests. TDD RED was `no such table: chats` during setUp because `connect()` did not init yet. No concerns. Verify; do not trust.

#### Task 2: Incremental export after a cursor
- Commits: `4bc5e0ebcc27fb5206366316a9959cf92adbd904`..`55a06014eaaa0109be50567552e0f4a8036cb0ec`
- Files: `ppchat/store.py`, `ppchat/app.py`, `tests/test_app_cursors.py`
- Requirements: `get_messages(..., after_sort_seq=None)` adds `AND m.sort_seq > ?`; `export_after(group, after_message_id=None, since=None, until=None)`; bundle matches `export_day` plus `after_message_id` / `since` / `until` / `_bundle_dir`; if `after_message_id` is set it wins the lower bound; `ValueError` if both bounds empty or after-id missing/wrong chat; empty export does not change cursor; writes `out/<group>/since-<id|YYYY-MM-DD>/messages.json`; `export_day` unchanged.
- Implementer's claims: DONE. 13/13 cursor tests, 41/41 regression. TDD RED `AttributeError: export_after`. No concerns. Verify; do not trust.

#### Task 3: Agent workflow in SKILL.md + app docstring
- Commits: `55a06014eaaa0109be50567552e0f4a8036cb0ec`..`9fe96f6e284a0546546e7c7e6f63b6d75d94a416`
- Files: `SKILL.md`, `ppchat/app.py`
- Requirements: extend `app.py` module docstring with cursor APIs (keep existing summary/requirements schemas); add SKILL.md §4 orchestration (list → match kind → export → save); 现状 bullet; no new Python functions; docstring-only change to `app.py` bodies.
- Implementer's claims: DONE. Sanity `hasattr` → True True. No function-body changes. No concerns. Verify; do not trust.

## Getting the Code

You have repository access. Use:

```bash
git -C /Users/yangsuwen/Projects/ppchat log --oneline d2a2b9bc4bdd5dcd17ecdd006007511db415d023..9fe96f6e284a0546546e7c7e6f63b6d75d94a416
git -C /Users/yangsuwen/Projects/ppchat diff --stat d2a2b9bc4bdd5dcd17ecdd006007511db415d023..9fe96f6e284a0546546e7c7e6f63b6d75d94a416
git -C /Users/yangsuwen/Projects/ppchat diff d2a2b9bc4bdd5dcd17ecdd006007511db415d023..9fe96f6e284a0546546e7c7e6f63b6d75d94a416
# Per-task diffs: use the commit ranges in the Task Breakdown above
```

## What to Review

1. **Spec compliance (per task):** Compare code to each task's requirements
   line by line. Missing requirements? Extra, unrequested work? Requirements
   interpreted differently than written?
2. **Code quality:** Separation of concerns, error handling, type safety,
   DRY without premature abstraction, edge cases.
3. **Architecture:** Sound design decisions, clean integration with
   surrounding code, one clear responsibility per file.
4. **Testing:** Tests verify real behavior (not mocks), edge cases covered,
   all tests passing.
5. **Cross-task consistency:** Naming, types, and signatures consistent
   across tasks. Per-task review cannot see this — you can.
6. **Production readiness:** Migration strategy for schema changes, backward
   compatibility, documentation, obvious bugs.

## Calibration

Categorize by actual severity — not everything is Critical. Be specific
(file:line). Acknowledge what was done well. If you find issues with the plan
itself rather than the implementation, say so. Give a clear verdict.

## Output Format (MANDATORY — results are parsed programmatically)

Respond in exactly this structure:

```markdown
## Verdict
READY | READY_WITH_FIXES | NOT_READY

## Findings

### F1
- Severity: Critical | Important | Minor
- Task: <task number, or "cross-cutting">
- Location: <file:line>
- Issue: <what is wrong>
- Why: <why it matters>
- Fix: <suggested fix, optional>

### F2
...

## Strengths
<what was done well — optional but valued>
```

One block per finding, sequential IDs. Severity meanings: Critical = bugs,
security issues, data loss, broken functionality (must fix). Important =
architecture problems, missing requirements, poor error handling, test gaps
(should fix). Minor = style, optimization, polish (nice to have).
