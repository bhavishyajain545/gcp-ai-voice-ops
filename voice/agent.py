"""One spoken turn: transcript → tools through the MCP gateway → a short spoken answer, AS THE SPEAKER.

The voice service holds no platform role of its own. Every model call goes to the LLM door and every tool call to the
MCP gateway with the signed-in person's Keycloak access token, so the gateway's CEL rules, project 1's approval gate,
the door's guards, budget and ledger all apply to that person: bob (mcp-user) cannot restart anything; alice
(mcp-admin) can only REQUEST it, and the request waits in the console like any other.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from typing import Any, Awaitable, Callable

import httpx

LLM_URL = os.environ.get("LLM_URL", "http://llm-gateway.llm.svc.cluster.local:4000/v1")
MCP_URL = os.environ.get("MCP_URL", "http://agentgateway.mcp.svc.cluster.local:3000/mcp")
MODEL = os.environ.get("VOICE_MODEL", "gemini-3.5-flash-lite")
MAX_ROUNDS = int(os.environ.get("VOICE_MAX_ROUNDS", "5"))
# Gemini 3.5 Flash thinks by default (~400 reasoning tokens, 2.5-4 s a round). "minimal" removed the thinking and cut a
# round to ~0.8 s at Vertex, ~1.5-2 s through the door with its guards. Short spoken answers do not need it.
REASONING = os.environ.get("VOICE_REASONING", "minimal")
# Hedged requests ("The Tail at Scale"): if a model round has not answered after HEDGE_AFTER_S, send the same request
# again and keep whichever answers first. Rounds are ~1.4-2.5 s; the tail (one call took 11.6 s) is what breaks the SLO.
HEDGE_AFTER_S = float(os.environ.get("VOICE_HEDGE_AFTER_S", "2.6"))
TOOL_PHRASES = {"ops-k8s_list_pods": "Checking the pods.", "ops-k8s_list_deployments": "Looking at the deployments.",
                "ops-k8s_recent_events": "Checking recent events.", "ops-k8s_pod_logs": "Reading the logs.",
                "ops-k8s_rollout_history": "Checking what changed.", "ops-k8s_restart_deployment": "Asking for a restart.",
                "ops-k8s_rollback_deployment": "Asking for a rollback.", "ops-cloud_recent_error_logs": "Checking the error logs.",
                "ops-db_query_readonly": "Querying the database.", "hub_open_support_tickets": "Checking the support tickets."}
TOOLS = [t for t in os.environ.get("VOICE_TOOLS", "ops-k8s_list_pods,ops-k8s_list_deployments,ops-k8s_recent_events,ops-k8s_pod_logs,"
                                                  "ops-k8s_rollout_history,ops-k8s_restart_deployment,ops-k8s_rollback_deployment,"
                                                  "ops-cloud_recent_error_logs,ops-db_query_readonly,hub_open_support_tickets").split(",") if t]

DEFAULT_SYSTEM = """You are the platform's voice assistant for on-call engineers. You are speaking, not writing:
- answer in one to three short sentences, plain words, no markdown, no lists, no code, no URLs read out loud;
- say numbers as words a person would say ("three pods", "two minutes ago");
- use the tools to answer from facts; call exactly ONE tool per step and wait for its result; at most four tool calls;
- when a tool says APPROVAL REQUIRED, tell the person their request is waiting for an admin's approval in the console and
  give only the short request id (like A dash three f nine); do not retry it;
- your tools are EXACTLY these, chosen by the platform for this person's roles: {tools}. If they ask you to DO something
  (restart, roll back, scale, change) and none of those tools does it, answer right away, without looking anything up,
  that their role does not allow that action and an admin can do it; never pretend to be checking;
- when a tool or the platform refuses (forbidden, not permitted, unknown tool), say plainly that their role does not allow it;
- never invent cluster state. If you don't know, say what you would check.
The person speaking is {name} with roles {roles}. Namespaces of interest: demo-apps (the shop), refunds, incident, n8n."""

# The built-in release (what v1 in the LLMOps gate repo describes). A mounted release (releases.py) overrides it.
DEFAULT_RELEASE = {"id": "builtin", "model": MODEL, "reasoning": REASONING, "temperature": 0.2, "max_rounds": MAX_ROUNDS,
                   "hedge_after_s": HEDGE_AFTER_S, "system_prompt": DEFAULT_SYSTEM, "tool_phrases": TOOL_PHRASES}


class Turn:
    def __init__(self, access_token: str, who: dict, on_event: Callable[[dict], Awaitable[None]],
                 tool_cache: dict | None = None, on_preamble: Callable[[str], Awaitable[None]] | None = None,
                 release: dict | None = None):
        self.tok = access_token
        self.who = who
        self.emit = on_event
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(90, connect=10))
        self.sid: str | None = None
        self._id = 0
        self.timings: list[dict] = []
        self.usage = {"model_calls": 0, "tool_calls": 0, "tokens": 0}
        self.hedged: str | None = None
        self.rel = {**DEFAULT_RELEASE, **(release or {})}
        self.cache = tool_cache if tool_cache is not None else {}
        self.preamble = on_preamble

    async def close(self) -> None:
        await self.http.aclose()

    async def _rpc(self, method: str, params: dict | None = None, notify: bool = False) -> Any:
        h = {"authorization": f"Bearer {self.tok}", "accept": "application/json, text/event-stream",
             "content-type": "application/json", "mcp-protocol-version": "2025-06-18"}
        if self.sid:
            h["mcp-session-id"] = self.sid
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            self._id += 1
            payload["id"] = self._id
        r = await self.http.post(MCP_URL, json=payload, headers=h)
        if r.status_code >= 400:
            raise RuntimeError(f"MCP {method}: HTTP {r.status_code} {r.text[:200]}")
        self.sid = r.headers.get("mcp-session-id", self.sid)
        if notify or not r.content:
            return None
        msg = None
        if r.headers.get("content-type", "").startswith("text/event-stream"):
            for line in r.text.splitlines():
                if line.startswith("data:"):
                    m = json.loads(line[5:])
                    if m.get("id") == payload.get("id"):
                        msg = m
        else:
            msg = r.json()
        if msg is None:
            raise RuntimeError(f"MCP {method}: no response")
        if "error" in msg:
            raise RuntimeError(f"MCP {method}: {json.dumps(msg['error'])[:300]}")
        return msg["result"]

    async def tools(self) -> list[dict]:
        """The speaker's tool list, cached per conversation for 5 minutes (tools/list cost ~0.6 s a turn)."""
        if self.cache.get("tools") is not None and time.time() - self.cache.get("at", 0) < 300 and self.cache.get("tok") == self.tok[-16:]:
            return self.cache["tools"]
        out = await self._list_tools()
        self.cache.update(tools=out, at=time.time(), tok=self.tok[-16:])
        return out

    async def _list_tools(self) -> list[dict]:
        self.sid = None
        await self._rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "voice-ops", "version": "1"}})
        await self._rpc("notifications/initialized", notify=True)
        listed = (await self._rpc("tools/list"))["tools"]  # already filtered by the gateway for THIS person's roles
        out = []
        for t in listed:
            if t["name"] in TOOLS:
                schema = dict(t.get("inputSchema") or {"type": "object", "properties": {}})
                schema.pop("$schema", None)
                out.append({"type": "function", "function": {"name": t["name"], "description": (t.get("description") or "")[:160], "parameters": schema}})
        return out

    async def chat(self, messages: list[dict], tools: list[dict]) -> dict:
        body: dict[str, Any] = {"model": self.rel["model"], "messages": messages, "temperature": float(self.rel["temperature"])}
        if self.rel.get("reasoning"):
            body["reasoning_effort"] = self.rel["reasoning"]
        if tools:
            body["tools"], body["tool_choice"] = tools, "auto"
        async def once() -> httpx.Response:
            return await self.http.post(f"{LLM_URL}/chat/completions", json=body, headers={"authorization": f"Bearer {self.tok}"})

        first = asyncio.create_task(once())
        hedge = float(self.rel.get("hedge_after_s") or 0)
        done, _ = await asyncio.wait({first}, timeout=hedge if hedge > 0 else None)
        self.hedged = None
        if done:
            r = first.result()
        else:  # the first call is in the slow tail: race a second, identical one
            second = asyncio.create_task(once())
            done, pending = await asyncio.wait({first, second}, return_when=asyncio.FIRST_COMPLETED)
            winner = done.pop()
            for t in pending:
                t.cancel()
            self.hedged = "hedge won" if winner is second else "original won"
            self.usage["hedges"] = self.usage.get("hedges", 0) + 1
            r = winner.result()
        if r.status_code != 200:
            raise RuntimeError(f"LLM door HTTP {r.status_code}: {r.text[:200]}")
        d = r.json()
        self.usage["model_calls"] += 1
        self.usage["tokens"] += int((d.get("usage") or {}).get("total_tokens") or 0)
        return d

    async def run(self, text: str, history: list[dict]) -> str:
        t0 = time.perf_counter()
        try:
            tools = await self.tools()
        except Exception as exc:
            tools = []
            await self.emit({"type": "note", "text": f"tools unavailable: {str(exc)[:120]}"})
        self.timings.append({"stage": "mcp tools/list", "ms": round((time.perf_counter() - t0) * 1000), "detail": f"{len(tools)} tools for this identity"})
        spoke_preamble = False
        await self.emit({"type": "tools", "names": [t["function"]["name"] for t in tools]})
        names = ", ".join(t["function"]["name"] for t in tools) or "none"
        msgs = [{"role": "system", "content": self.rel["system_prompt"].format(name=self.who.get("name", "?"), roles=", ".join(self.who.get("roles", [])) or "none", tools=names)}]
        msgs += history[-6:]
        msgs.append({"role": "user", "content": text})
        for _ in range(int(self.rel["max_rounds"])):
            t1 = time.perf_counter()
            d = await self.chat(msgs, tools)
            m = (d.get("choices") or [{}])[0].get("message") or {}
            calls = (m.get("tool_calls") or [])[:1]  # Gemini signs only the first parallel call; one per step
            self.timings.append({"stage": "llm", "ms": round((time.perf_counter() - t1) * 1000),
                                 "detail": d.get("model", self.rel["model"]) + (" → tool" if calls else " → answer") + (f" ({self.hedged})" if self.hedged else "")})
            if not calls:
                return speakable(m.get("content") or "")
            if not spoke_preamble and self.preamble:  # say what we are checking while the tool runs
                spoke_preamble = True
                name = (calls[0].get("function") or {}).get("name", "")
                pre = (self.rel.get("tool_phrases") or TOOL_PHRASES).get(name, "One moment.")  # fixed, honest phrase for the action actually chosen
                await self.preamble(pre)
            msgs.append({"role": "assistant", "content": m.get("content"), "tool_calls": calls})
            for c in calls:
                fn = c.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    args = {}
                await self.emit({"type": "tool_call", "name": fn.get("name"), "args": args})
                t2 = time.perf_counter()
                try:
                    self.usage["tool_calls"] += 1
                    if not self.sid:  # tool list came from the cache: open an MCP session for the call
                        await self._rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "voice-ops", "version": "1"}})
                        await self._rpc("notifications/initialized", notify=True)
                    res = await self._rpc("tools/call", {"name": fn.get("name", ""), "arguments": args})
                    out = "\n".join(x.get("text", "") for x in res.get("content", []) if isinstance(x, dict))
                except Exception as exc:
                    out = f"tool error: {exc}"
                ms = round((time.perf_counter() - t2) * 1000)
                self.timings.append({"stage": "tool", "ms": ms, "detail": fn.get("name", "")})
                await self.emit({"type": "tool_result", "name": fn.get("name"), "ms": ms, "text": out[:600]})
                msgs.append({"role": "tool", "tool_call_id": c.get("id"), "content": out[:5000]})
        return "I looked, but it took too many steps. Try asking something narrower."


def speakable(text: str) -> str:
    t = re.sub(r"```.*?```", "", text, flags=re.S)
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"[*_`#>|]", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t or "I don't have an answer for that."


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p for p in parts if p]
