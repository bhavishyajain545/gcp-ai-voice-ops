"""Speech in and out, both streaming, both Google Cloud (Workload Identity in the cluster, ADC locally).

STT: Speech-to-Text v2 streaming, model `long` with inline phrase hints (platform names like "demo apps", "shop web").
     chirp_3 transcribed better without hints but finalized ~1.5 s after the speaker stopped; `long` + hints was as
     accurate on our phrases and finalized in ~0.2 s. Push-to-talk ends the utterance, so no silence timeout is needed.
TTS: Text-to-Speech streaming synthesis, Chirp3-HD voice, raw PCM 24 kHz, fed sentence by sentence.
The Google clients are synchronous gRPC streams; each runs in a worker thread and talks to asyncio through queues.
"""
from __future__ import annotations

import asyncio
import os
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import AsyncIterator

from google.api_core.client_options import ClientOptions
from google.cloud import texttospeech as tts
from google.cloud.speech_v2 import SpeechClient
from google.cloud.speech_v2.types import cloud_speech as cs

PROJECT = os.environ.get("GCP_PROJECT", "bj-ai-platform")
STT_LOCATION = os.environ.get("STT_LOCATION", "global")
STT_MODEL = os.environ.get("STT_MODEL", "long")
TTS_VOICE = os.environ.get("TTS_VOICE", "en-US-Chirp3-HD-Aoede")
TTS_RATE = 24000
STT_RATE = 16000
PHRASES = [p.strip() for p in os.environ.get(
    "STT_PHRASES", "demo apps,in demo apps,shop web,shop-web,pods,restarting,deployment,deployments,rollback,roll back,restart,"
                   "namespace,refunds,incident,approval,support tickets,error logs,events,replicas").split(",") if p.strip()]

_stt: SpeechClient | None = None
_tts: tts.TextToSpeechClient | None = None


def stt_client() -> SpeechClient:
    global _stt
    if _stt is None:
        ep = None if STT_LOCATION == "global" else f"{STT_LOCATION}-speech.googleapis.com"
        _stt = SpeechClient(client_options=ClientOptions(api_endpoint=ep) if ep else None)
    return _stt


def tts_client() -> tts.TextToSpeechClient:
    global _tts
    if _tts is None:
        _tts = tts.TextToSpeechClient()
    return _tts


@dataclass
class Transcriber:
    """One utterance: push PCM16 mono 16 kHz chunks, then `finish()`; read interim/final text from `events`."""
    loop: asyncio.AbstractEventLoop
    events: asyncio.Queue = field(default_factory=asyncio.Queue)
    _audio: queue.Queue = field(default_factory=queue.Queue)
    audio_bytes: int = 0
    pcm: bytearray = field(default_factory=bytearray)
    t_finish: float = 0.0

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def push(self, chunk: bytes) -> None:
        self.audio_bytes += len(chunk)
        self.pcm.extend(chunk)
        self._audio.put(chunk)

    def finish(self) -> None:
        self.t_finish = time.perf_counter()
        self._audio.put(None)

    def _emit(self, ev: dict) -> None:
        self.loop.call_soon_threadsafe(self.events.put_nowait, ev)

    def _run(self) -> None:
        rc = cs.RecognitionConfig(
            explicit_decoding_config=cs.ExplicitDecodingConfig(encoding=cs.ExplicitDecodingConfig.AudioEncoding.LINEAR16,
                                                               sample_rate_hertz=STT_RATE, audio_channel_count=1),
            language_codes=["en-US"], model=STT_MODEL, features=cs.RecognitionFeatures(enable_automatic_punctuation=True),
            adaptation=cs.SpeechAdaptation(phrase_sets=[cs.SpeechAdaptation.AdaptationPhraseSet(
                inline_phrase_set=cs.PhraseSet(phrases=[cs.PhraseSet.Phrase(value=p, boost=15) for p in PHRASES]))]))
        sconf = cs.StreamingRecognitionConfig(config=rc, streaming_features=cs.StreamingRecognitionFeatures(interim_results=True))

        def reqs():
            yield cs.StreamingRecognizeRequest(recognizer=f"projects/{PROJECT}/locations/{STT_LOCATION}/recognizers/_", streaming_config=sconf)
            while True:
                c = self._audio.get()
                if c is None:
                    return
                yield cs.StreamingRecognizeRequest(audio=c)

        finals: list[str] = []
        try:
            for r in stt_client().streaming_recognize(requests=reqs()):
                for res in r.results:
                    if not res.alternatives:
                        continue
                    text = res.alternatives[0].transcript.strip()
                    if res.is_final:
                        finals.append(text)
                        self._emit({"type": "final_part", "text": text})
                    else:
                        self._emit({"type": "interim", "text": " ".join(finals + [text])})
            self._emit({"type": "final", "text": " ".join(f for f in finals if f).strip(),
                        "ms_after_release": round((time.perf_counter() - self.t_finish) * 1000) if self.t_finish else None})
        except Exception as exc:  # surfaced to the turn as an error, never a crash
            self._emit({"type": "error", "error": f"STT {type(exc).__name__}: {str(exc)[:200]}"})


async def speak(sentences: AsyncIterator[str] | list[str], voice: str = TTS_VOICE) -> AsyncIterator[bytes]:
    """Stream PCM16 24 kHz for the given sentences (an async iterator lets synthesis start before the text is complete)."""
    loop = asyncio.get_running_loop()
    text_q: queue.Queue = queue.Queue()
    out: asyncio.Queue = asyncio.Queue()
    cfg = tts.StreamingSynthesizeConfig(voice=tts.VoiceSelectionParams(name=voice, language_code=voice[:5]),
                                        streaming_audio_config=tts.StreamingAudioConfig(audio_encoding=tts.AudioEncoding.PCM, sample_rate_hertz=TTS_RATE))

    def run() -> None:
        def reqs():
            yield tts.StreamingSynthesizeRequest(streaming_config=cfg)
            while True:
                s = text_q.get()
                if s is None:
                    return
                yield tts.StreamingSynthesizeRequest(input=tts.StreamingSynthesisInput(text=s))
        try:
            first = True
            for r in tts_client().streaming_synthesize(reqs()):
                a = r.audio_content
                if first and a[:4] == b"RIFF":
                    a = a[44:]
                first = False
                if a:
                    loop.call_soon_threadsafe(out.put_nowait, a)
        except Exception as exc:
            loop.call_soon_threadsafe(out.put_nowait, exc)
        loop.call_soon_threadsafe(out.put_nowait, None)

    threading.Thread(target=run, daemon=True).start()

    async def feed() -> None:
        if isinstance(sentences, list):
            for s in sentences:
                text_q.put(s)
        else:
            async for s in sentences:
                text_q.put(s)
        text_q.put(None)

    feeder = asyncio.create_task(feed())
    try:
        while True:
            a = await out.get()
            if a is None:
                break
            if isinstance(a, Exception):
                raise RuntimeError(f"TTS {type(a).__name__}: {str(a)[:200]}")
            yield a
    finally:
        feeder.cancel()
        text_q.put(None)
