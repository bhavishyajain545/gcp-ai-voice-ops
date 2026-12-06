"""voice-ops: talk to the platform. Push to talk → streaming STT → the agent (as the speaker) → streaming TTS back.

GET  /login /auth/callback /logout   Keycloak sign-in (client `voice`); the access token stays server-side
WS   /ws                               the conversation. Client → {"type":"start"}, PCM16 16 kHz binary frames,
                                       {"type":"stop"}; {"type":"start"} while the assistant speaks = barge-in.
                                       Server → JSON events + PCM16 24 kHz binary frames of the reply.
                                       Machines (the synthetic probe) authenticate with ?token=<Keycloak JWT>.
GET  /api/turns · /api/turns/{id}/audio?which=user|reply · /api/slo · /api/session
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import secrets
import time
import wave
from typing import Any

import httpx
from authlib.integrations.starlette_client import OAuth
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

import agent
import db
import releases
import speech

ISSUER = os.environ["ISSUER"]
ISSUER_INTERNAL = os.environ.get("ISSUER_INTERNAL", "http://keycloak.mcp.svc.cluster.local:8080/realms/mcp")
CLIENT_ID = os.environ.get("CLIENT_ID", "voice")
CLIENT_SECRET = os.environ["CLIENT_SECRET"]
PUBLIC_URL = os.environ.get("PUBLIC_URL", "http://localhost:8080")
CONSOLE_URL = os.environ.get("CONSOLE_URL", "")
SLO_TARGET_MS = int(os.environ.get("SLO_TTFA_MS", "3000"))
SLO_GOAL = float(os.environ.get("SLO_GOAL", "0.9"))
SLO_WINDOW = int(os.environ.get("SLO_WINDOW", "50"))
MAX_UTTERANCE_S = 30
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

app = FastAPI(title="voice-ops")
app.add_middleware(SessionMiddleware, secret_key=os.environ["SESSION_SECRET"], https_only=PUBLIC_URL.startswith("https"), same_site="lax")
if os.path.isdir(os.path.join(STATIC, "assets")):
    app.mount("/assets", StaticFiles(directory=os.path.join(STATIC, "assets")), name="assets")
oauth = OAuth()
oauth.register("keycloak", client_id=CLIENT_ID, client_secret=CLIENT_SECRET, server_metadata_url=f"{ISSUER}/.well-known/openid-configuration",
               client_kwargs={"scope": "openid profile email"})
TOKENS: dict[str, dict] = {}  # session id → tokens (server-side; the cookie carries only the id). One replica.


@app.on_event("startup")
async def startup() -> None:
    await db.init()


def _claims(tok: str) -> dict:
    p = tok.split(".")[1]
    p += "=" * (-len(p) % 4)
    return json.loads(base64.urlsafe_b64decode(p))


def _who(claims: dict) -> dict:
    return {"name": claims.get("preferred_username") or claims.get("azp") or "?",
            "roles": sorted(r for r in claims.get("realm_access", {}).get("roles", []) if r.startswith("mcp-"))}


async def access_token(sid: str | None) -> tuple[str, dict] | None:
    t = TOKENS.get(sid or "")
    if not t:
        return None
    if time.time() > t["exp"] - 30:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post(f"{ISSUER_INTERNAL}/protocol/openid-connect/token",
                             data={"grant_type": "refresh_token", "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "refresh_token": t["refresh"]})
        if r.status_code != 200:
            TOKENS.pop(sid, None)
            return None
        j = r.json()
        t.update(access=j["access_token"], refresh=j.get("refresh_token", t["refresh"]), exp=time.time() + int(j.get("expires_in", 300)))
    return t["access"], t["who"]


def _verify_bearer(tok: str) -> dict:
    import jwt
    key = jwt.PyJWKClient(f"{ISSUER_INTERNAL}/protocol/openid-connect/certs").get_signing_key_from_jwt(tok).key
    return jwt.decode(tok, key, algorithms=["RS256"], audience="agentgateway", issuer=ISSUER)


# ---------------------------------------------------------------- auth + pages
@app.get("/login")
async def login(request: Request, switch: int = 0):
    extra = {"prompt": "login"} if switch else {}  # ?switch=1: sign in as someone else despite a Keycloak SSO session
    return await oauth.keycloak.authorize_redirect(request, f"{PUBLIC_URL}/auth/callback", **extra)


@app.get("/auth/callback")
async def callback(request: Request):
    tok = await oauth.keycloak.authorize_access_token(request)
    sid = secrets.token_urlsafe(24)
    who = _who(_claims(tok["access_token"]))
    TOKENS[sid] = {"access": tok["access_token"], "refresh": tok.get("refresh_token", ""), "exp": time.time() + int(tok.get("expires_in", 300)), "who": who}
    request.session.clear()
    request.session.update(sid=sid, user=who)
    return RedirectResponse("/", status_code=303)


@app.get("/logout")
def logout(request: Request):
    TOKENS.pop(request.session.get("sid", ""), None)
    request.session.clear()
    return RedirectResponse("/", status_code=303)


@app.get("/health")
def health():
    return {"ok": True, "sessions": len(TOKENS)}


@app.get("/api/session")
async def session(request: Request):
    ok = await access_token(request.session.get("sid"))
    return {"user": ok[1] if ok else None, "console": CONSOLE_URL, "slo": {"target_ms": SLO_TARGET_MS, "goal": SLO_GOAL, "window": SLO_WINDOW},
            "stt": {"model": speech.STT_MODEL, "location": speech.STT_LOCATION}, "tts": {"voice": speech.TTS_VOICE}, "llm": agent.MODEL}


def _require(request: Request) -> None:
    if not request.session.get("sid") or request.session.get("sid") not in TOKENS:
        raise HTTPException(401, "sign in")


@app.get("/api/turns")
async def turns(request: Request):
    _require(request)
    return {"turns": await db.recent(40)}


@app.get("/api/turns/{tid}/audio")
async def turn_audio(request: Request, tid: int, which: str = "reply"):
    _require(request)
    pcm = await db.audio(tid, which)
    if not pcm:
        raise HTTPException(404, "no audio")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(speech.STT_RATE if which == "user" else speech.TTS_RATE)
        w.writeframes(pcm)
    return Response(buf.getvalue(), media_type="audio/wav")


@app.get("/api/releases")
async def release_stats(request: Request, since_id: int = 0):
    """Per-release health for the gate's canary analysis. People with a session, or the gate (realm role llmops-gate)."""
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        try:
            roles = _verify_bearer(auth[7:]).get("realm_access", {}).get("roles", [])
        except Exception:
            raise HTTPException(401, "bad token")
        if "llmops-gate" not in roles:
            raise HTTPException(403, "llmops-gate only")
    else:
        _require(request)
    return {"current": releases.current(), "since_id": since_id, "max_id": await db.max_id(), "releases": await db.release_stats(since_id, SLO_TARGET_MS),
            "slo": {"target_ms": SLO_TARGET_MS, "goal": SLO_GOAL}}


@app.get("/api/slo")
async def slo(request: Request):
    _require(request)
    s = await db.slo(SLO_WINDOW, SLO_TARGET_MS)
    n, good = int(s["turns"] or 0), int(s["good"] or 0)
    ratio = good / n if n else None
    budget = None if ratio is None else max(0.0, 1 - (1 - ratio) / (1 - SLO_GOAL))  # error budget left in this window
    return {"turns": n, "good": good, "ratio": ratio, "p50": s["p50"], "p95": s["p95"], "answer_p50": s["answer_p50"], "target_ms": SLO_TARGET_MS, "goal": SLO_GOAL,
            "budget_left": budget}


# ---------------------------------------------------------------- the conversation
class Conversation:
    def __init__(self, ws: WebSocket, token: str, who: dict, source: str, force_release: str | None = None):
        self.ws, self.token, self.who, self.source = ws, token, who, source
        self.history: list[dict] = []
        self.tr: speech.Transcriber | None = None
        self.turn_task: asyncio.Task | None = None
        self.t_start = 0.0
        self.lock = asyncio.Lock()
        self.tool_cache: dict = {}
        self.force_release = force_release

    async def send(self, ev: dict) -> None:
        try:
            await self.ws.send_text(json.dumps(ev, default=str))
        except Exception:
            pass

    async def start_listening(self) -> None:
        if self.turn_task and not self.turn_task.done():  # barge-in: the person talks over the assistant
            self.turn_task.cancel()
            await self.send({"type": "barged"})
        self.tr = speech.Transcriber(loop=asyncio.get_running_loop())
        self.tr.start()
        self.t_start = time.perf_counter()
        await self.send({"type": "listening"})
        asyncio.create_task(self._relay_interim(self.tr))

    async def _relay_interim(self, tr: speech.Transcriber) -> None:
        while True:
            ev = await tr.events.get()
            if ev["type"] in ("interim", "final_part"):
                await self.send({"type": "interim", "text": ev["text"]})
            else:
                await tr.events.put(ev)  # leave final/error for the turn
                return

    def audio(self, chunk: bytes) -> None:
        if self.tr and self.tr.audio_bytes < MAX_UTTERANCE_S * speech.STT_RATE * 2:
            self.tr.push(chunk)

    async def stop_listening(self) -> None:
        tr, self.tr = self.tr, None
        if not tr:
            return
        tr.finish()
        self.turn_task = asyncio.create_task(self.turn(tr))

    async def turn(self, tr: speech.Transcriber) -> None:
        t_release = tr.t_finish
        rec: dict[str, Any] = {"who": self.who["name"], "roles": self.who["roles"], "source": self.source,
                               "audio_ms": round(tr.audio_bytes / (speech.STT_RATE * 2) * 1000), "timings": [], "tools": [], "usage": {},
                               "user_pcm": bytes(tr.pcm)}
        reply = bytearray()
        barged = False
        try:
            while True:
                ev = await asyncio.wait_for(tr.events.get(), timeout=20)
                if ev["type"] in ("final", "error"):
                    break
            if ev["type"] == "error":
                raise RuntimeError(ev["error"])
            text = ev["text"]
            rec["transcript"] = text
            rec["stt_ms"] = round((time.perf_counter() - t_release) * 1000)
            rec["timings"].append({"stage": "stt final", "ms": rec["stt_ms"], "detail": f"{speech.STT_MODEL} + phrase hints"})
            await self.send({"type": "transcript", "text": text, "stt_ms": rec["stt_ms"]})
            if not text:  # nothing said (or the silent tail of a barge-in): not a turn
                rec["skip"] = True
                await self.send({"type": "done", "empty": True})
                return

            async def on_event(e: dict) -> None:
                if e["type"] == "tool_call":
                    rec["tools"].append({"name": e["name"], "args": e["args"]})
                elif e["type"] == "tool_result" and rec["tools"]:
                    rec["tools"][-1].update(ms=e["ms"], result=e["text"][:300])
                await self.send(e)

            # The speaker plays segments in order as they become ready: the preamble ("Checking the pods.") the moment
            # the model picks a tool, then the answer. Each segment is its own TTS stream (an idle stream would time out).
            segments: asyncio.Queue = asyncio.Queue()
            lane, rel = releases.pick(self.force_release)
            rec["release"], rec["lane"] = rel["id"], lane
            await self.send({"type": "release", "id": rel["id"], "lane": lane})
            ag = agent.Turn(self.token, self.who, on_event, tool_cache=self.tool_cache, release=rel)

            async def speaker() -> None:
                await self.send({"type": "audio_start", "rate": speech.TTS_RATE})
                while True:
                    seg = await segments.get()
                    if seg is None:
                        break
                    kind, text_ = seg
                    t_tts = time.perf_counter()
                    first = True
                    async for pcm in speech.speak(agent.sentences(text_)):
                        if first:
                            first = False
                            tts_ms = round((time.perf_counter() - t_tts) * 1000)
                            since = round((time.perf_counter() - t_release) * 1000)
                            ag.timings.append({"stage": "tts first audio", "ms": tts_ms, "detail": kind})
                            if "ttfa_ms" not in rec:
                                rec["ttfa_ms"], rec["tts_first_ms"] = since, tts_ms
                                await self.send({"type": "first_audio", "ttfa_ms": since, "kind": kind})
                            if kind == "answer":
                                rec["answer_audio_ms"] = since
                                await self.send({"type": "answer_audio", "ms": since})
                        reply.extend(pcm)
                        await self.ws.send_bytes(pcm)

            async def on_preamble(t: str) -> None:
                await self.send({"type": "preamble", "text": t})
                rec["preamble"] = t
                await segments.put(("preamble", t))

            ag.preamble = on_preamble
            spk = asyncio.create_task(speaker())
            t_think = time.perf_counter()
            try:
                try:
                    answer = await ag.run(text, self.history)
                finally:
                    await ag.close()
                rec["think_ms"] = round((time.perf_counter() - t_think) * 1000)
                rec["answer"] = answer
                await self.send({"type": "answer", "text": answer, "think_ms": rec["think_ms"]})
                self.history += [{"role": "user", "content": text}, {"role": "assistant", "content": answer}]
                await segments.put(("answer", answer))
                await segments.put(None)
                await spk
            finally:
                if not spk.done():
                    spk.cancel()
                rec["timings"] += ag.timings
                rec["usage"] = ag.usage
            await self.send({"type": "audio_end"})
        except asyncio.CancelledError:
            barged = True
            raise
        except Exception as exc:
            rec["error"] = str(exc)[:500]
            await self.send({"type": "error", "error": rec["error"]})
            # a silent failure is the worst voice experience: say what happened, briefly
            sorry = ("Sorry, your hourly model budget on the platform is used up. Try again later." if "429" in rec["error"]
                     else "Sorry, I couldn't hear that clearly." if rec["error"].startswith("STT")
                     else "Sorry, something went wrong on the platform. Please try again.")
            try:
                async for pcm in speech.speak([sorry]):
                    reply.extend(pcm)
                    await self.ws.send_bytes(pcm)
                await self.send({"type": "audio_end"})
            except Exception:
                pass
        finally:
            if rec.pop("skip", False):
                return
            rec["barged"] = barged
            rec["total_ms"] = round((time.perf_counter() - t_release) * 1000)
            rec["reply_pcm"] = bytes(reply)
            print(json.dumps({"event": "voice_turn", "who": rec["who"], "source": rec["source"], "ttfa_ms": rec.get("ttfa_ms"),
                              "answer_audio_ms": rec.get("answer_audio_ms"), "release": rec.get("release"), "lane": rec.get("lane"), "stt_ms": rec.get("stt_ms"), "think_ms": rec.get("think_ms"), "tts_first_ms": rec.get("tts_first_ms"),
                              "tools": len(rec["tools"]), "barged": barged, "error": rec.get("error")}), flush=True)
            try:
                tid = await asyncio.shield(db.save(rec))
                await self.send({"type": "saved", "id": tid, "release": rec.get("release"), "ttfa_ms": rec.get("ttfa_ms"), "timings": rec["timings"], "barged": barged})
            except Exception as exc:
                print("save failed", exc, flush=True)


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket, token: str = "", release: str = ""):
    if token:
        try:
            claims = _verify_bearer(token)
        except Exception:
            await ws.accept()  # accept, then close with an application code: clients see 4401, not a bare 403
            await ws.close(code=4401, reason="invalid token")
            return
        tok, who, source = token, _who(claims), "probe"
    else:
        ok = await access_token(ws.session.get("sid"))
        if not ok:
            await ws.accept()
            await ws.close(code=4401, reason="sign in")
            return
        (tok, who), source = ok, "mic"
    await ws.accept()
    conv = Conversation(ws, tok, who, source, force_release=release if source == "probe" and release in ("stable", "canary") else None)
    await conv.send({"type": "hello", "who": who})
    try:
        while True:
            m = await ws.receive()
            if m["type"] == "websocket.disconnect":
                break
            if m.get("bytes") is not None:
                conv.audio(m["bytes"])
                continue
            msg = json.loads(m.get("text") or "{}")
            if msg.get("type") == "start":
                if source == "mic":  # refresh the person's token at each turn
                    ok = await access_token(ws.session.get("sid"))
                    if not ok:
                        await conv.send({"type": "error", "error": "session expired, sign in again"})
                        break
                    conv.token = ok[0]
                await conv.start_listening()
            elif msg.get("type") == "stop":
                await conv.stop_listening()
            elif msg.get("type") == "cancel" and conv.turn_task and not conv.turn_task.done():
                conv.turn_task.cancel()
    except WebSocketDisconnect:
        pass
    finally:
        if conv.turn_task and not conv.turn_task.done():
            try:
                await asyncio.wait_for(asyncio.shield(conv.turn_task), timeout=60)
            except Exception:
                pass


@app.get("/{path:path}")
def spa(path: str):
    f = os.path.normpath(os.path.join(STATIC, path))
    if path and f.startswith(STATIC) and os.path.isfile(f):  # public files (the audio worklet)
        return FileResponse(f)
    return FileResponse(os.path.join(STATIC, "index.html"))
