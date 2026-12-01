# Rebuild

```bash
# 0. projects 1 and 2 running (cluster, Keycloak realm mcp with alice/bob, Postgres, tunnel, MCP gateway, LLM door).
#    This repo next to ../09-mcp-gateway. WSL: kubectl (gke-gcloud-auth-plugin on PATH), envsubst, python3, gcloud.
./deploy.sh terraform   # needs application-default credentials (on this PC: Windows Git Bash; WSL has none)
./deploy.sh             # secrets → Keycloak (voice, voice-probe) → db → image → app → tunnel
./smoke.sh              # 10 checks, including a spoken probe turn
```

## Gotchas

- **The model, not the speech, is the latency.** Measured from the cluster:
  - STT final 70–250 ms after release (`long` with phrase hints).
  - TTS first audio 100–200 ms (Chirp3-HD streaming).
  - One model round through the door: 1.4–2.5 s, with rare 6–12 s outliers.
  - A turn needs two rounds (pick a tool, then answer). The door runs four guard webhooks per call, and NeMo's two
    rails each make their own Flash-Lite judge call (about 0.6 s each).
- **Gemini 3.5 Flash thinks by default.** About 400 reasoning tokens and 2.5–4 s per round. Of the controls tried,
  only `reasoning_effort: "minimal"` removed the thinking through agentgateway: `none`, `low`, and
  `extra_body.google.thinking_config` all still produced reasoning tokens.
- **Flash-Lite is the steadier voice model.** Through the door, with tools: Flash p50 1.84 s / max 2.58 s,
  Flash-Lite p50 1.38 s / max 1.45 s. Its own preamble wording was unreliable ("Clothing the gap…"), so the spoken
  preamble is a fixed phrase for the tool it actually chose.
- **Hedge the tail.** One model call took 11.6 s while its neighbours took about 2 s. Rounds that haven't answered after
  2.6 s are sent again, and the first answer wins. `e2e/test_hedge.py` covers both "hedge won" and "original won".
- **chirp_3 vs long.** chirp_3 transcribed best without help but finalized about 1.5 s after the audio ended. `long` and
  `short` finalized in about 0.2 s but heard "demo apps" as "a demo app". Inline phrase hints (boost 15) fixed that. Push-to-talk
  marks the end of speech, so no silence timeout is needed.
- **Gemini 3.5 is only on the `global` Vertex endpoint.** `us-central1` answers 404 for the publisher model, so the
  region can't be used to cut latency.
- **The door budget is per identity.** It allows 50k tokens an hour, and a voice turn costs about 1.9k (two rounds, 8 tool
  schemas), so one person gets roughly 25 turns an hour. Benchmarks run as the probe drained its budget. 429s become
  spoken apologies and count as SLO misses.
- **Tool list per role, and say no fast.** The gateway already filters `tools/list` by role: mcp-user gets 8 tools and
  no restart or rollback. Without being told which tools it has, the model went looking at deployments and gave a
  non-answer, so the system prompt now names the available tools and tells it to refuse unavailable actions at once.
- **Switching users in one browser.** `prompt=login` with a live Keycloak SSO session only re-authenticates the same
  user (a password-only form). The demo gives bob his own browser context instead.
- **Microphone in a demo.** `getUserMedia` is replaced by an init script with a MediaStream that plays recorded
  questions (Text-to-Speech, one voice per person) while the button is held. The service receives real audio through
  the real pipeline. Both voices are mixed into the video at their recorded times; the reply comes from
  `/api/turns/{id}/audio`.
- **One replica.** Sign-in tokens and live conversations are held in memory. Scaling out needs sticky sessions and a shared
  token store.
- **Workload Identity without a GSA.** `roles/speech.client` and `roles/serviceusage.serviceUsageConsumer` are granted to
  `principal://…/subject/ns/voice/sa/voice`. Text-to-Speech needs no role beyond service usage.
