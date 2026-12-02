# Voice ops: talk to the platform

> **Live environment: offline.** The cluster behind this project has been cleaned up; the narrated demo and the docs show it running, and [REBUILD.md](REBUILD.md) recreates it on your own domain.

Project 6 of the AI-platform series on one shared GKE Autopilot cluster. An on-call engineer **holds a button and
asks**. Cloud Speech-to-Text transcribes while they speak. The assistant reads the cluster through the platform's MCP
gateway and thinks through the LLM door, and Text-to-Speech answers out loud.

The voice service has **no platform role of its own**. Every model and tool call carries the **speaker's** Keycloak
token, so whatever the speaker's role cannot do, the voice cannot do either:

- **alice** (mcp-admin) asks for a restart, and it waits at the approval gate.
- **bob** (mcp-user) asks for the same restart and is told his role does not allow it.

Voice is a latency product, so it runs on an SLO: **time to first audio**.

- Voice: `voice.<your-domain>` (Keycloak sign-in; push-to-talk or the space bar)
- Docs: https://bhavishyajain545.github.io/gcp-ai-voice-ops/

```
browser ── PCM16 16 kHz frames over a WebSocket ──▶ voice service (FastAPI, namespace voice)
   ▲                                                  │ Speech-to-Text v2 streaming · model long + phrase hints
   │                                                  │ agent: LLM door (gemini-3.5-flash-lite, reasoning minimal,
   │                                                  │        hedged) + MCP gateway tools — with the SPEAKER's token
   └── PCM16 24 kHz (preamble, then the answer) ◀─────┘ Text-to-Speech streaming · Chirp3-HD
                                                      └ turn record: stage timings, both audio tracks, a log line
                                                        → Cloud Monitoring distribution voice/ttfa_ms → p95 alert
CronJob */30: the synthetic caller speaks a recorded question as service-account-voice-probe
```

## What it shows

| | |
|---|---|
| **Acting as the speaker** | The service keeps each person's tokens server-side and calls the LLM door and the MCP gateway with them. The gateway filters the tool list by role, and the approval gate holds destructive calls. |
| **A latency budget, measured** | Every turn records STT final, tools/list, each model round, each tool and each TTS first-audio. The UI draws a waterfall per turn and the SLO card shows p50, p95 and the error budget. |
| **Engineering the tail** | Thinking is off (`reasoning_effort: minimal`, about 400 reasoning tokens saved per round). The model is Flash-Lite (p90 1.44 s vs 2.37 s through the door). Slow rounds are hedged after 2.6 s. A preamble ("Checking the pods.") is spoken while the tool runs. |
| **Barge-in** | Talking while the assistant speaks drops the queued audio and cancels the turn. Interrupted turns are kept, but left out of the SLO. |
| **SLO + synthetic traffic** | A CronJob speaks a question every 30 minutes. Each turn writes one JSON log line, which becomes a log-based distribution metric with a p95 alert (Terraform). |
| **No keys** | Workload Identity, with the IAM roles granted directly to the Kubernetes service account's principal. There is no Google service account and no key file. |

## Measured (see the docs page for the recorded run)

| change | first audio | answer audio |
|---|---|---|
| first deploy: gemini-3.5-flash, thinking on, no preamble | p50 8.4 s, max 22.5 s | same |
| `reasoning_effort: minimal`, tools/list cached, spoken preamble | p50 2.2 s | p50 5.2 s |
| Flash-Lite + hedged rounds | ~1.7–2.8 s | ~4.2–4.8 s |

The speech stages themselves are fast. From the cluster, STT finalizes 70–250 ms after release and TTS returns first audio in 100–200 ms. The time goes to the model: two rounds per turn through the door, each with four guard webhooks, two of which make their own LLM call.

## Layout

```
voice/       app.py (WebSocket + API + sign-in), speech.py (STT/TTS streams), agent.py (as-the-speaker loop, hedging),
             db.py (turns, SLO query), probe.py (synthetic caller)
web/         React 19 + TypeScript + Tailwind 4: push-to-talk, AudioWorklet capture, gapless playback, waterfall, SLO
terraform/   speech APIs, Workload Identity grants, log-based TTFA metric, p95 alert
k8s/         namespace, KSA, Deployment, Service, probe CronJob
keycloak/    clients voice (sign-in) and voice-probe (service account, mcp-user)
e2e/         offline: text shaping, hedging · live: UI, API and socket behind sign-in
```

## Run

```bash
./deploy.sh terraform     # from a shell with application-default credentials
./deploy.sh               # secrets → Keycloak → db → image → app → tunnel (project 1)
./smoke.sh
kubectl -n voice exec deploy/voice -- python probe.py --repeat 3
./teardown.sh             # project 6 only
```
