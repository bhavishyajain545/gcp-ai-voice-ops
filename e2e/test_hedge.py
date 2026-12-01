"""Hedged model requests, offline: a slow first call is raced by a second one; a fast call is never duplicated."""
import asyncio
import os
import sys

import httpx

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "voice"))
import agent  # noqa: E402

OK = {"choices": [{"message": {"content": "Two pods."}}], "usage": {"total_tokens": 10}, "model": "m"}


def turn(delays):
    calls = {"n": 0}

    async def handler(request):
        i = calls["n"]
        calls["n"] += 1
        await asyncio.sleep(delays[min(i, len(delays) - 1)])
        return httpx.Response(200, json={**OK, "model": f"call-{i}"})

    async def emit(e):
        pass

    t = agent.Turn("tok", {"name": "x", "roles": []}, emit)
    t.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return t, calls


def test_slow_call_is_hedged_and_the_hedge_wins():
    agent.HEDGE_AFTER_S = 0.2
    t, calls = turn([2.0, 0.05])
    d = asyncio.run(t.chat([{"role": "user", "content": "q"}], []))
    assert calls["n"] == 2 and d["model"] == "call-1" and t.hedged == "hedge won" and t.usage["hedges"] == 1


def test_fast_call_is_not_duplicated():
    agent.HEDGE_AFTER_S = 0.5
    t, calls = turn([0.05])
    asyncio.run(t.chat([{"role": "user", "content": "q"}], []))
    assert calls["n"] == 1 and t.hedged is None


def test_original_can_still_win():
    agent.HEDGE_AFTER_S = 0.2
    t, calls = turn([0.3, 2.0])
    d = asyncio.run(t.chat([{"role": "user", "content": "q"}], []))
    assert d["model"] == "call-0" and t.hedged == "original won"
