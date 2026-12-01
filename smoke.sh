#!/usr/bin/env bash
# Smoke checks for project 6 (run after ./deploy.sh). Each line prints PASS/FAIL; exit code = number of failures.
set -uo pipefail
PY="${PY:-$(command -v python3 || command -v python)}"
cd "$(dirname "$0")"
DOMAIN="${DOMAIN:-jainosoft.com}"
KCTX="${KCTX:-gke_bj-ai-platform_us-central1_ai-platform}"
k() { kubectl --context "$KCTX" "$@"; }
FAIL=0
check() { if eval "$2" >/dev/null 2>&1 || { sleep 3; eval "$2" >/dev/null 2>&1; }; then echo "PASS  $1"; else echo "FAIL  $1"; FAIL=$((FAIL+1)); fi; }
inpod() { k -n voice exec deploy/voice -- python -c "$1"; }

check "voice: pod ready" "k -n voice rollout status deploy/voice --timeout=20s"
check "voice: https://voice.$DOMAIN answers (signed out)" "curl -sf https://voice.$DOMAIN/api/session | grep -q '\"user\":null'"
check "voice: /login goes to Keycloak (client voice)" "curl -s -o /dev/null -w '%{redirect_url}' https://voice.$DOMAIN/login | grep -q 'client_id=voice'"
check "voice: the API needs a sign-in (401)" "[ \$(curl -s -o /dev/null -w '%{http_code}' https://voice.$DOMAIN/api/turns) = 401 ]"
check "speech: Speech-to-Text recognizes with Workload Identity"   "inpod \"import speech
from google.cloud.speech_v2.types import cloud_speech as cs
rc = cs.RecognitionConfig(explicit_decoding_config=cs.ExplicitDecodingConfig(encoding=cs.ExplicitDecodingConfig.AudioEncoding.LINEAR16, sample_rate_hertz=16000, audio_channel_count=1), language_codes=['en-US'], model='long')
speech.stt_client().recognize(recognizer='projects/bj-ai-platform/locations/global/recognizers/_', config=rc, content=bytes(16000))\""
check "speech: Text-to-Speech streams audio with Workload Identity" \
  "inpod \"import asyncio, speech
async def m():
    n = 0
    async for a in speech.speak(['Smoke test.']): n += len(a)
    assert n > 10000, n
asyncio.run(m())\""
check "ws: a socket without a session or token is refused" \
  "inpod \"import asyncio, websockets
async def m():
    try:
        async with websockets.connect('ws://localhost:8080/ws') as w: await w.recv()
    except Exception as e: assert '4401' in str(e) or '403' in str(e), e; return
    raise SystemExit(1)
asyncio.run(m())\""
check "probe: a spoken question gets a spoken answer (synthetic caller)" \
  "k -n voice exec deploy/voice -- sh -c 'VOICE_WS=ws://localhost:8080/ws TOKEN_URL=http://keycloak.mcp.svc.cluster.local:8080/realms/mcp/protocol/openid-connect/token PROBE_CLIENT_SECRET=\$PROBE_CLIENT_SECRET python probe.py --question \"How many pods are running in demo apps?\"' | tail -1 | grep -q '\"errors\": 0'"
check "monitoring: TTFA log-based metric exists" "gcloud logging metrics describe voice/ttfa_ms --project bj-ai-platform"
echo "failures: $FAIL"
exit $FAIL
