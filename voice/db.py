"""Turns: what was said, what was answered, how long each stage took, and both audio tracks (for replay)."""
from __future__ import annotations

import json
import os
from typing import Any

import psycopg
from psycopg.rows import dict_row

DSN = os.environ.get("VOICE_DSN", "")

SCHEMA = """
CREATE TABLE IF NOT EXISTS turns (
  id bigserial PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), who text NOT NULL, roles text[] NOT NULL DEFAULT '{}',
  source text NOT NULL DEFAULT 'mic', transcript text, answer text, error text, barged boolean NOT NULL DEFAULT false,
  audio_ms int, stt_ms int, think_ms int, tts_first_ms int, ttfa_ms int, total_ms int,
  timings jsonb NOT NULL DEFAULT '[]', tools jsonb NOT NULL DEFAULT '[]', usage jsonb NOT NULL DEFAULT '{}',
  user_pcm bytea, reply_pcm bytea);
CREATE INDEX IF NOT EXISTS turns_at ON turns (at DESC);
ALTER TABLE turns ADD COLUMN IF NOT EXISTS preamble text;
ALTER TABLE turns ADD COLUMN IF NOT EXISTS answer_audio_ms int;
ALTER TABLE turns ADD COLUMN IF NOT EXISTS release text;
ALTER TABLE turns ADD COLUMN IF NOT EXISTS lane text;
"""

LIST_COLS = "id, at, who, roles, source, release, lane, transcript, preamble, answer, answer_audio_ms, error, barged, audio_ms, stt_ms, think_ms, tts_first_ms, ttfa_ms, total_ms, timings, tools, usage"


async def init() -> None:
    async with await psycopg.AsyncConnection.connect(DSN, autocommit=True) as c:
        await c.execute(SCHEMA)


async def save(t: dict[str, Any]) -> int:
    cols = [k for k in t if k != "id"]
    vals = [json.dumps(t[k]) if k in ("timings", "tools", "usage") else t[k] for k in cols]
    async with await psycopg.AsyncConnection.connect(DSN, autocommit=True) as c:
        row = await (await c.execute(f"INSERT INTO turns ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING id", vals)).fetchone()
        return int(row[0])


async def recent(limit: int = 30) -> list[dict]:
    async with await psycopg.AsyncConnection.connect(DSN, row_factory=dict_row) as c:
        return await (await c.execute(f"SELECT {LIST_COLS} FROM turns ORDER BY id DESC LIMIT %s", (limit,))).fetchall()


async def audio(tid: int, which: str) -> bytes | None:
    col = "user_pcm" if which == "user" else "reply_pcm"
    async with await psycopg.AsyncConnection.connect(DSN) as c:
        row = await (await c.execute(f"SELECT {col} FROM turns WHERE id=%s", (tid,))).fetchone()
        return bytes(row[0]) if row and row[0] else None


async def slo(window: int, target_ms: int) -> dict:
    """Time to first audio over the last `window` completed turns (errors count as misses, barge-ins are excluded)."""
    async with await psycopg.AsyncConnection.connect(DSN, row_factory=dict_row) as c:
        return await (await c.execute("""
          WITH w AS (SELECT ttfa_ms, answer_audio_ms, error FROM turns WHERE NOT barged AND coalesce(transcript, '') <> '' ORDER BY id DESC LIMIT %s)
          SELECT count(*) AS turns, percentile_cont(0.5) WITHIN GROUP (ORDER BY answer_audio_ms) FILTER (WHERE error IS NULL) AS answer_p50,
                 count(*) FILTER (WHERE error IS NULL AND ttfa_ms <= %s) AS good,
                 percentile_cont(0.5) WITHIN GROUP (ORDER BY ttfa_ms) FILTER (WHERE error IS NULL) AS p50,
                 percentile_cont(0.95) WITHIN GROUP (ORDER BY ttfa_ms) FILTER (WHERE error IS NULL) AS p95
          FROM w""", (window, target_ms))).fetchone()


async def release_stats(since_id: int = 0, target_ms: int = 3000) -> list[dict]:
    """Health per release since a turn id: the canary analysis compares these. `slow` = turns over the SLO target."""
    async with await psycopg.AsyncConnection.connect(DSN, row_factory=dict_row) as c:
        return await (await c.execute("""
          SELECT release, lane, count(*) AS turns, count(*) FILTER (WHERE error IS NOT NULL) AS errors,
                 count(*) FILTER (WHERE error IS NULL AND ttfa_ms > %s) AS slow,
                 percentile_cont(0.5) WITHIN GROUP (ORDER BY ttfa_ms) FILTER (WHERE error IS NULL) AS ttfa_p50,
                 percentile_cont(0.95) WITHIN GROUP (ORDER BY ttfa_ms) FILTER (WHERE error IS NULL) AS ttfa_p95,
                 percentile_cont(0.5) WITHIN GROUP (ORDER BY answer_audio_ms) FILTER (WHERE error IS NULL) AS answer_p50,
                 avg((usage->>'tokens')::int) AS tokens_avg,
                 avg(length(answer) - length(replace(answer, ' ', '')) + 1) FILTER (WHERE error IS NULL) AS words_avg
          FROM turns WHERE id > %s AND NOT barged AND coalesce(transcript, '') <> '' AND release IS NOT NULL
          GROUP BY release, lane ORDER BY release""", (target_ms, since_id))).fetchall()


async def max_id() -> int:
    async with await psycopg.AsyncConnection.connect(DSN) as c:
        row = await (await c.execute("SELECT coalesce(max(id), 0) FROM turns")).fetchone()
        return int(row[0])
