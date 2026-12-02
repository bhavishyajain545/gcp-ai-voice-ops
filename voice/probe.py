"""Synthetic caller: speaks recorded questions into the real WebSocket, as `service-account-voice-probe` (mcp-user),
and measures what a person would hear: time from releasing the button to the first audio byte.

  python probe.py                         # three questions, once, against wss://voice.<domain>/ws
  python probe.py --repeat 5 --json       # more samples, machine-readable
  python probe.py --barge                 # interrupt the answer mid-sentence (barge-in) and check it stops
In the cluster the same file runs as a CronJob (VOICE_WS=ws://voice.voice.svc.cluster.local:8080/ws), so the SLO has
fresh samples even when nobody talks to it.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import time

import httpx
import websockets

DOMAIN = os.environ.get("DOMAIN", "jainosoft.com")
WS = os.environ.get("VOICE_WS", f"wss://voice.{DOMAIN}/ws")
TOKEN_URL = os.environ.get("TOKEN_URL", f"https://auth.{DOMAIN}/realms/mcp/protocol/openid-connect/token")
CLIENT_ID = os.environ.get("PROBE_CLIENT_ID", "voice-probe")
CLIENT_SECRET = os.environ.get("PROBE_CLIENT_SECRET", "")
QUESTIONS = ["How many pods are running in demo apps?", "Are there any warning events in demo apps?", "Which deployments are in the refunds namespace?"]
_cache: dict[str, bytes] = {}


def question_pcm(text: str, voice: str = "en-US-Chirp3-HD-Charon") -> bytes:
    """16 kHz PCM16 of the question (Text-to-Speech, a different voice from the assistant's)."""
    if text not in _cache:
        from google.cloud import texttospeech as tts
        r = tts.TextToSpeechClient().synthesize_speech(
            input=tts.SynthesisInput(text=text), voice=tts.VoiceSelectionParams(name=voice, language_code="en-US"),
            audio_config=tts.AudioConfig(audio_encoding=tts.AudioEncoding.LINEAR16, sample_rate_hertz=16000))
        a = r.audio_content
        _cache[text] = a[44:] if a[:4] == b"RIFF" else a
    return _cache[text]


async def token() -> str:
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(TOKEN_URL, data={"grant_type": "client_credentials", "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET})
        r.raise_for_status()
        return r.json()["access_token"]


async def ask(ws, text: str, barge_after_s: float | None = None) -> dict:
    pcm = question_pcm(text)
    await ws.send(json.dumps({"type": "start"}))
    for i in range(0, len(pcm), 3200):  # real time, 100 ms frames
        await ws.send(pcm[i:i + 3200])
        await asyncio.sleep(0.1)
    await ws.send(b"\0" * 3200 * 2)  # 200 ms of trailing silence, like a person releasing the button
    t_release = time.perf_counter()
    await ws.send(json.dumps({"type": "stop"}))
    out: dict = {"question": text, "audio_bytes": 0, "tools": []}
    first_audio = None
    while True:
        m = await asyncio.wait_for(ws.recv(), timeout=60)
        if isinstance(m, bytes):
            if first_audio is None:
                first_audio = time.perf_counter()
                out["client_ttfa_ms"] = round((first_audio - t_release) * 1000)
                if barge_after_s is not None:
                    await asyncio.sleep(barge_after_s)
                    t_b = time.perf_counter()
                    await ws.send(json.dumps({"type": "start"}))  # talk over the answer
                    out["barge_sent"] = True
                    out["t_barge"] = t_b
            out["audio_bytes"] += len(m)
            continue
        ev = json.loads(m)
        if ev["type"] == "transcript":
            out["transcript"], out["stt_ms"] = ev["text"], ev.get("stt_ms")
        elif ev["type"] == "tool_call":
            out["tools"].append(ev["name"])
        elif ev["type"] == "answer":
            out["answer"] = ev["text"]
        elif ev["type"] == "preamble":
            out["preamble"] = ev["text"]
        elif ev["type"] == "answer_audio":
            out["answer_audio_ms"] = ev["ms"]
        elif ev["type"] == "barged":
            out["barged_ack_ms"] = round((time.perf_counter() - out.get("t_barge", time.perf_counter())) * 1000)
        elif ev["type"] == "error":
            out["error"] = ev["error"]
        elif ev["type"] == "saved":
            out.update(release=ev.get("release"), turn_id=ev["id"], ttfa_ms=ev.get("ttfa_ms"), timings=ev.get("timings"), barged=ev.get("barged"))
            if out.get("barge_sent"):
                await ws.send(json.dumps({"type": "stop"}))  # end the interrupting (silent) utterance
            return out


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--barge", action="store_true")
    ap.add_argument("--question", action="append")
    ap.add_argument("--release", choices=["stable", "canary"], help="force a release lane (the gate's canary analysis)")
    a = ap.parse_args()
    qs = a.question or QUESTIONS
    results = []
    lane = f"&release={a.release}" if a.release else ""
    async with websockets.connect(f"{WS}?token={await token()}{lane}", max_size=2**24, open_timeout=30) as ws:
        hello = json.loads(await ws.recv())
        if not a.json:
            print(f"connected as {hello['who']['name']} {hello['who']['roles']}")
        for _ in range(a.repeat):
            for q in qs:
                r = await ask(ws, q, barge_after_s=1.0 if a.barge else None)
                results.append(r)
                if not a.json:
                    print(f"- {q}\n  heard: {r.get('transcript')!r} (stt {r.get('stt_ms')} ms)  tools: {', '.join(r['tools']) or '-'}\n"
                          f"  answer: {r.get('answer')!r}\n  first audio {r.get('ttfa_ms')} ms (client {r.get('client_ttfa_ms')} ms) · preamble {r.get('preamble')!r} · answer audio {r.get('answer_audio_ms')} ms"
                          + (f"  · barged={r.get('barged')} ack {r.get('barged_ack_ms')} ms" if a.barge else "") + (f"  ERROR {r['error']}" if r.get("error") else ""))
                await asyncio.sleep(0.5)
    ok = [r["ttfa_ms"] for r in results if r.get("ttfa_ms")]
    summary = {"turns": len(results), "errors": sum(1 for r in results if r.get("error")),
               "ttfa_p50": round(statistics.median(ok)) if ok else None, "ttfa_max": max(ok) if ok else None,
               "answer_p50": round(statistics.median([r["answer_audio_ms"] for r in results if r.get("answer_audio_ms")] or [0]))}
    print(json.dumps({"summary": summary, "results": results} if a.json else summary, default=str))


if __name__ == "__main__":
    asyncio.run(main())
