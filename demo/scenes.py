"""Narrated demo of voice ops (python -u demo/scenes.py -> demo/demo.mp4).

Needs: Chrome with --remote-debugging-port=9222 on the DemoProfile, gcloud (secrets + TTS), Git Bash + Windows kubectl
(probe output), DEMO_EXTRA_PATH with ffmpeg, optional DEMO_CI_URL.

The microphone is simulated honestly: the voice tab's getUserMedia is replaced by a stream that plays a recorded
question (Text-to-Speech, a different voice per person) while the push-to-talk button is held down, so the service
receives real audio through the real pipeline. Both sides of each exchange are mixed into the video: the question as it
was "spoken", and the assistant's reply as the service stored it (/api/turns/{id}/audio), at the moment it started.
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import os
import subprocess
import sys
import time
from pathlib import Path

from recorder import Demo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PROJECT = "bj-ai-platform"
DOMAIN = "jainosoft.com"
VOICE = f"https://voice.{DOMAIN}"
CONSOLE = f"https://console.{DOMAIN}"
CDP_URL = os.environ.get("DEMO_CDP_URL", "http://127.0.0.1:9222")
CI_URL = os.environ.get("DEMO_CI_URL", "")
GIT_BASH = "C:/Program Files/Git/bin/bash.exe"
CLIPS = HERE / "clips"

for p in os.environ.get("DEMO_EXTRA_PATH", "").split(os.pathsep):
    if p:
        os.environ["PATH"] = p + os.pathsep + os.environ["PATH"]
os.chdir(ROOT)
ENV = {**os.environ, "PY": "python", "KCTX": "gke_bj-ai-platform_us-central1_ai-platform", "PYTHONIOENCODING": "utf-8"}

FAKE_MIC = """
(() => {
  let ctx, dest;
  const ensure = () => { if (!ctx) { ctx = new AudioContext({sampleRate: 48000}); dest = ctx.createMediaStreamDestination(); } };
  window.__demoSay = async (b64) => {
    ensure(); await ctx.resume();
    const bin = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
    const buf = await ctx.decodeAudioData(bin.buffer);
    const s = ctx.createBufferSource(); s.buffer = buf; s.connect(dest); s.start();
    return buf.duration;
  };
  navigator.mediaDevices.getUserMedia = async () => { ensure(); return dest.stream; };
})();
"""

SPEAKERS = {"alice": "en-US-Chirp3-HD-Leda", "bob": "en-US-Chirp3-HD-Puck"}
QUESTIONS = {
    "pods": ("alice", "How many pods are running in demo apps, and is anything restarting?"),
    "long": ("alice", "Tell me about every deployment in the refunds namespace."),
    "barge": ("alice", "Stop. Just tell me how many there are."),
    "restart_alice": ("alice", "Restart shop web in demo apps."),
    "restart_bob": ("bob", "Restart shop web in demo apps."),
}

NARRATION = {
    "arch": (
        "Project six of the series: voice ops. An on-call engineer talks to the platform. The browser streams the microphone over a "
        "web socket; Cloud Speech-to-Text transcribes while they speak; the assistant reads the cluster through the MCP gateway and "
        "thinks through the LLM door; and Text-to-Speech streams the answer back. The point is identity: the voice service has no "
        "platform role of its own. Every tool call carries the speaker's Keycloak token, so the gateway's rules and the approval "
        "gate apply to whoever is talking. And it has an SLO: time to first audio, under three seconds for nine turns out of ten."
    ),
    "ask": (
        "Alice, an admin, holds the button and asks. Her words appear as she speaks. When she lets go, the final transcript arrives "
        "in about two hundred milliseconds, the assistant lists the pods as Alice, and answers out loud. Under the answer, the "
        "waterfall shows where the time went: speech, the model, the tool, and the first audio."
    ),
    "barge": (
        "Answers are short on purpose, but people still interrupt. Alice asks something long, and talks over the answer. The "
        "browser drops the queued audio, the service cancels the turn, and the new question is answered instead. Interrupted turns "
        "are kept, and left out of the SLO."
    ),
    "approve": (
        "Now an action. Alice asks to restart shop web. Even an admin cannot restart by voice: the gateway's approval gate answers "
        "approval required, and the assistant says so, with the request id. The request waits in the console like any other."
    ),
    "bob": (
        "Bob signs in. He is an MCP user, without the remediation role. He asks the same thing. The gateway never even lists the "
        "restart tool for his token, so the assistant tells him his role does not allow it. Same service, same words, different person, "
        "different answer."
    ),
    "probe": (
        "Nobody talks to an on-call assistant at three in the morning, so a synthetic caller does: a Kubernetes cron job speaks a "
        "recorded question every thirty minutes as its own service account. Every turn also writes a log line that Cloud Monitoring "
        "turns into a latency distribution, with an alert on the ninety-fifth percentile."
    ),
    "wrap": (
        "In the repository: the speech pipeline, the agent that acts as the speaker, the React push-to-talk client with barge-in, "
        "the probe, the Terraform for the APIs, Workload Identity and the SLO alert, and the lessons, like trading a newer speech "
        "model for phrase hints to win back more than a second. Next in the series: an LLMOps quality gate. Thanks for watching."
    ),
}


def gbash(cmd: str, timeout: int = 600) -> str:
    try:
        r = subprocess.run([GIT_BASH, "-c", cmd], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, cwd=ROOT, env=ENV)
        return (r.stdout + r.stderr).strip()
    except subprocess.TimeoutExpired:
        return "(timed out)"


def secrets() -> dict:
    out = subprocess.run(f"gcloud secrets versions access latest --secret platform-secrets --project {PROJECT}", shell=True, capture_output=True, text=True).stdout
    return json.loads(out[out.index("{"):])


def question_wav(key: str) -> Path:
    who, text = QUESTIONS[key]
    CLIPS.mkdir(exist_ok=True)
    p = CLIPS / f"q-{key}.wav"
    if not p.exists():
        from google.cloud import texttospeech as tts
        r = tts.TextToSpeechClient().synthesize_speech(
            input=tts.SynthesisInput(text=text), voice=tts.VoiceSelectionParams(name=SPEAKERS[who], language_code="en-US"),
            audio_config=tts.AudioConfig(audio_encoding=tts.AudioEncoding.LINEAR16, sample_rate_hertz=24000))
        p.write_bytes(r.audio_content)
    return p


def cdp_available() -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(CDP_URL + "/json/version", timeout=2):
            return True
    except Exception:
        return False


async def type_cmd(page, cmd: str, type_delay: int = 7, chunk: int = 4) -> None:
    await page.evaluate("(c) => window.__prompt(c)", "")
    for i in range(0, len(cmd), chunk):
        await page.evaluate("(c) => window.__type(c)", cmd[i:i + chunk])
        await asyncio.sleep(type_delay * chunk / 1000)


async def replay(page, steps, spread: float, hold: float = 2.0) -> None:
    pause = max(0.4, min(3.0, spread / max(len(steps), 1) / 2))
    for cmd, out in steps:
        await type_cmd(page, cmd)
        await asyncio.sleep(pause)
        await page.evaluate("(o) => window.__output(o)", out)
        await asyncio.sleep(pause)
    await asyncio.sleep(hold)


NUDGE = ("() => { let d = document.getElementById('demo-nudge'); if (!d) { d = document.createElement('div'); d.id = 'demo-nudge';"
         " d.style.cssText = 'position:fixed;left:0;top:0;width:2px;height:2px;z-index:9999;background:#070b16;'; document.body.appendChild(d); }"
         " d.style.background = d.style.background === 'rgb(7, 11, 22)' ? 'rgb(7, 11, 23)' : 'rgb(7, 11, 22)'; return d.style.background; }")


async def signin(tab, who: str, password: str, switch: bool) -> None:
    await tab.goto(f"{VOICE}/login" + ("?switch=1" if switch else ""), wait_until="load", timeout=90000)
    try:
        await tab.locator("#password").or_(tab.locator("#ptt")).first.wait_for(timeout=90000)
        if await tab.locator("#password").count():  # full form, or Keycloak's "re-authenticate" (password only)
            u = tab.locator("#username")
            if await u.count() and await u.is_editable():
                await u.fill(who)
            await tab.fill("#password", password)
            await tab.click("#kc-login")
        await tab.wait_for_selector("#ptt", timeout=60000)
        await tab.wait_for_selector("text=connected", timeout=30000)
    except Exception as exc:
        print("  ! sign-in", who, type(exc).__name__)


async def last_turn(tab) -> dict:
    d = await tab.evaluate("async () => (await (await fetch('/api/turns', {cache: 'no-store'})).json())")
    return d["turns"][0] if d["turns"] else {}


async def say(demo: Demo, tab, key: str, wait_answer: bool = True, release_early: float | None = None) -> dict:
    """Hold the button, 'speak' the question into the fake mic, release, wait for the answer; mix both voices."""
    wav = question_wav(key)
    b64 = base64.b64encode(wav.read_bytes()).decode()
    before = (await last_turn(tab)).get("id", 0)
    box = await tab.locator("#ptt").bounding_box()
    await tab.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    await tab.mouse.down()
    await asyncio.sleep(0.35)
    t_say = demo.now()
    dur = await tab.evaluate("(b) => window.__demoSay(b)", b64)
    demo.clip(wav, t_say)
    await asyncio.sleep((release_early if release_early is not None else dur) + 0.35)
    t_release = demo.now()
    await tab.mouse.up()
    if not wait_answer:
        return {"t_release": t_release}
    turn: dict = {}
    for _ in range(120):
        await asyncio.sleep(0.5)
        t = await last_turn(tab)
        if t.get("id", 0) > before:
            turn = t
            break
    if turn.get("id") and turn.get("ttfa_ms"):
        r = await tab.evaluate("async (i) => { const r = await fetch('/api/turns/' + i + '/audio?which=reply'); return r.ok ? Array.from(new Uint8Array(await r.arrayBuffer())) : null; }", turn["id"])
        if r:
            p = CLIPS / f"a-{turn['id']}.wav"
            p.write_bytes(bytes(r))
            # the browser starts playing ~ttfa after release (+ its 30 ms scheduling margin); barge-ins are cut short below
            demo.clip(p, t_release + 0.25 + turn["ttfa_ms"] / 1000)
    turn["t_release"] = t_release
    return turn


async def main() -> None:
    if not cdp_available():
        sys.exit("needs Chrome with --remote-debugging-port=9222 (DemoProfile)")
    demo = Demo(out_dir=HERE, cdp_url=CDP_URL, max_silence=5.0, tail=4.0)
    await demo.prepare(*NARRATION.values())
    alen = {k: (await demo._tts(v))[1] for k, v in NARRATION.items()}
    for k in QUESTIONS:
        question_wav(k)
    sec = secrets()
    measured: dict = {}

    probe_out = gbash("kubectl --context $KCTX -n voice exec deploy/voice -- sh -c 'VOICE_WS=ws://localhost:8080/ws "
                      "TOKEN_URL=http://keycloak.mcp.svc.cluster.local:8080/realms/mcp/protocol/openid-connect/token "
                      "PROBE_CLIENT_SECRET=$PROBE_CLIENT_SECRET python probe.py' 2>&1 | grep -v Warning")
    metric = gbash("gcloud logging metrics describe voice/ttfa_ms --project bj-ai-platform --format='value(name,filter)' 2>&1; "
                   "gcloud alpha monitoring policies list --project bj-ai-platform --filter='displayName~voice-ops' --format='value(displayName)' 2>&1 | head -2")
    print(probe_out[-600:])

    page = await demo.start()
    voice = await demo.new_tab(f"{VOICE}/")
    await voice.add_init_script(FAKE_MIC)
    await signin(voice, "alice", sec["ALICE_PASSWORD"], switch=True)
    console = await demo.new_tab(f"{CONSOLE}/")
    ci_tab = await demo.new_tab(CI_URL) if CI_URL else None
    if ci_tab is not None:
        await ci_tab.emulate_media(color_scheme="dark")
        await ci_tab.reload(wait_until="load")
    await demo.capture(page)

    async def show_arch() -> None:
        await demo.capture(page)
        await page.goto((ROOT / "docs" / "architecture.html").as_uri(), wait_until="commit")
        await page.wait_for_selector(".wrap", timeout=15000)
        if measured:
            order = ["stt", "ttfa", "barge", "identity", "slo"]
            await page.evaluate("(m) => m.forEach((t,i) => { const el = document.getElementById('m'+(i+1)); if (el && t) el.textContent = t; })", [measured.get(k, "") for k in order])
        await page.evaluate("() => { document.body.style.zoom = '1.27'; }")
        for _ in range(4):
            await page.evaluate(NUDGE)
            await asyncio.sleep(0.6)

    # ---- 1 architecture ----
    await show_arch()

    async def s1():
        for _ in range(int(alen["arch"] / 2) + 1):
            await asyncio.sleep(2.0)
            await page.evaluate(NUDGE)
    await demo.scene("Architecture", NARRATION["arch"], s1)

    # ---- 2 alice asks ----
    async def s2():
        await demo.capture(voice)
        await asyncio.sleep(alen["ask"] + 0.4)
        t = await say(demo, voice, "pods")
        measured["stt"] = f"speech: final transcript {t.get('stt_ms')} ms after release (long + phrase hints)"
        measured["ttfa"] = f"first audio {t.get('ttfa_ms')} ms after release · {len(t.get('tools') or [])} tool call as alice"
        await asyncio.sleep(9.0)
    await demo.scene("Ask out loud", NARRATION["ask"], s2, no_cut=True)

    # ---- 3 barge-in ----
    async def s3():
        await demo.capture(voice)
        await asyncio.sleep(alen["barge"] + 0.4)
        t1 = await say(demo, voice, "long", wait_answer=False)
        for _ in range(60):  # wait until the answer is audible, then talk over it
            await asyncio.sleep(0.3)
            if await voice.locator("text=Speaking (talk to interrupt)").count():
                break
        await asyncio.sleep(1.6)
        t_barge = demo.now()
        t2 = await say(demo, voice, "barge")
        # the first answer was cut off at t_barge: replace its full clip with the part that was actually heard
        d = await voice.evaluate("async () => (await (await fetch('/api/turns', {cache: 'no-store'})).json()).turns.slice(0, 3)")
        cut = next((x for x in d if x.get("barged")), None)
        if cut:
            r = await voice.evaluate("async (i) => { const r = await fetch('/api/turns/' + i + '/audio?which=reply'); return r.ok ? Array.from(new Uint8Array(await r.arrayBuffer())) : null; }", cut["id"])
            if r and cut.get("ttfa_ms"):
                import wave
                start = t1["t_release"] + 0.25 + cut["ttfa_ms"] / 1000
                keep = max(0.0, t_barge - start + 0.35)
                src = CLIPS / f"a-{cut['id']}-full.wav"
                src.write_bytes(bytes(r))
                with wave.open(str(src)) as w:
                    frames = w.readframes(int(w.getframerate() * keep))
                    params = w.getparams()
                dst = CLIPS / f"a-{cut['id']}.wav"
                with wave.open(str(dst), "wb") as w:
                    w.setparams(params)
                    w.writeframes(frames)
                demo.clip(dst, start)
                measured["barge"] = f"barge-in: answer stopped, the next question answered with first audio in {t2.get('ttfa_ms')} ms"
        await asyncio.sleep(8.0)
    await demo.scene("Interrupt", NARRATION["barge"], s3, no_cut=True)

    # ---- 4 alice asks for a restart: approval required ----
    async def s4():
        await demo.capture(voice)
        await asyncio.sleep(alen["approve"] + 0.4)
        t = await say(demo, voice, "restart_alice")
        await asyncio.sleep(8.5)
        m = re.search(r"/approvals/(A-[0-9a-f]+)", json.dumps(t)) or re.search(r"(A-[0-9a-f]{6})", t.get("answer") or "")
        if m:
            await console.goto(f"{CONSOLE}/approvals/{m.group(1)}", wait_until="load")
            await demo.capture(console)
            await asyncio.sleep(4.0)
        measured["identity"] = f"alice (mcp-admin): restart → APPROVAL REQUIRED; bob (mcp-user): no restart tool at all"
        print("  restart answer:", (t.get("answer") or "")[:200])
    await demo.scene("Ask for an action", NARRATION["approve"], s4, no_cut=True)

    # ---- 5 bob ----
    # bob gets his own browser context: his own cookies, no shared Keycloak session with alice
    bob_ctx = await demo._ctx.browser.new_context(viewport={"width": demo.size[0], "height": demo.size[1]}, color_scheme="dark")
    bob = await bob_ctx.new_page()
    await bob.add_init_script(FAKE_MIC)
    await signin(bob, "bob", sec["BOB_PASSWORD"], switch=False)

    async def s5():
        await demo.capture(bob)
        await asyncio.sleep(alen["bob"] + 0.4)
        t = await say(demo, bob, "restart_bob")
        print("  bob answer:", (t.get("answer") or "")[:200])
        await asyncio.sleep(9.0)
    await demo.scene("Another person", NARRATION["bob"], s5, no_cut=True)

    # ---- 6 probe + SLO ----
    await demo.capture(page)
    await demo.terminal("The synthetic caller and the SLO", [])
    await asyncio.sleep(0.5)

    async def s6():
        await replay(page, [("kubectl -n voice exec deploy/voice -- python probe.py   # what the CronJob runs", probe_out[-1400:]),
                            ("gcloud logging metrics describe voice/ttfa_ms; gcloud monitoring policies list", metric)],
                     spread=alen["probe"] * 0.6, hold=2.0)
    await demo.scene("Synthetic caller + SLO", NARRATION["probe"], s6, hold=0.6)

    slo = await voice.evaluate("async () => (await (await fetch('/api/slo', {cache: 'no-store'})).json())")
    if slo.get("turns"):
        measured["slo"] = f"SLO: {slo['good']}/{slo['turns']} turns first audio ≤ {slo['target_ms']} ms · p50 {round(slo['p50'] or 0)} ms · p95 {round(slo['p95'] or 0)} ms"

    # ---- 7 wrap ----
    await show_arch()

    async def s7():
        if ci_tab is not None:
            await demo.capture(ci_tab)
            await asyncio.sleep(alen["wrap"] * 0.35)
            await demo.capture(page)
        for _ in range(int(alen["wrap"] * 0.6 / 2) + 1):
            await asyncio.sleep(2.0)
            await page.evaluate(NUDGE)
    await demo.scene("Wrap-up", NARRATION["wrap"], s7, hold=1.5)

    (HERE / "measured.json").write_text(json.dumps(measured, indent=1, ensure_ascii=False), encoding="utf-8")
    print("measured:", json.dumps(measured, indent=1, ensure_ascii=False))
    await demo.finish("demo")


if __name__ == "__main__":
    asyncio.run(main())
