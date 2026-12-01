#!/usr/bin/env bash
# Voice ops on the shared ai-platform cluster (projects 1 and 2 must be running).
#   ./deploy.sh              # terraform (APIs, IAM, SLO metric + alert) -> secrets + Keycloak -> db -> image -> app -> tunnel
#   ./deploy.sh terraform | secrets | db | images [TAG] | app | tunnel
set -euo pipefail
cd "$(dirname "$0")"
MODE="${1:-full}"
tfv() { grep -E "^$1" terraform/terraform.tfvars | cut -d'"' -f2; }
export PROJECT_ID="$(tfv project_id)" REGION="$(tfv region)" DOMAIN="$(tfv domain)"
export REGISTRY="${REGION}-docker.pkg.dev/${PROJECT_ID}/apps"
export IMAGE_TAG="$(cat .image_tag 2>/dev/null || echo v1)"
CTX="gke_${PROJECT_ID}_${REGION}_ai-platform"
P1="${P1_DIR:-../09-mcp-gateway}"
say() { printf '\n== %s\n' "$*"; }
k() { kubectl --context "$CTX" "$@"; }
secret() { printf '%s' "$SECRETS" | python3 -c "import json,sys; print(json.load(sys.stdin)['$1'])"; }

load_secrets() {
  local json new
  json="$(gcloud secrets versions access latest --secret platform-secrets --project "$PROJECT_ID")"
  new="$(printf '%s' "$json" | python3 -c '
import json, sys, secrets
d = json.load(sys.stdin)
for k in ("VOICE_CLIENT_SECRET", "VOICE_PROBE_SECRET", "VOICE_DB_PASSWORD", "VOICE_SESSION_SECRET"):
    d.setdefault(k, secrets.token_urlsafe(32))
print(json.dumps(d))')"
  [ "$new" != "$json" ] && printf '%s' "$new" | gcloud secrets versions add platform-secrets --project "$PROJECT_ID" --data-file=- >/dev/null && echo "platform-secrets: added voice keys"
  SECRETS="$new"
}

tf() {
  # needs application-default credentials (on this PC: run from Windows Git Bash; WSL has none)
  say "terraform: speech APIs, Workload Identity grants, TTFA metric + alert"
  terraform -chdir=terraform init -input=false >/dev/null
  terraform -chdir=terraform apply -input=false -auto-approve | tail -3
}

secrets() {
  say "secrets + Keycloak clients voice, voice-probe"
  [ -n "${SECRETS:-}" ] || load_secrets
  envsubst '${REGISTRY} ${IMAGE_TAG} ${DOMAIN} ${PROJECT_ID}' < k8s/voice.yaml | python3 -c "import sys; print(sys.stdin.read().split('---')[0])" | k apply -f - >/dev/null
  k -n voice create secret generic voice-secrets --dry-run=client -o yaml \
    --from-literal=CLIENT_SECRET="$(secret VOICE_CLIENT_SECRET)" --from-literal=SESSION_SECRET="$(secret VOICE_SESSION_SECRET)" --from-literal=PROBE_CLIENT_SECRET="$(secret VOICE_PROBE_SECRET)" \
    --from-literal=VOICE_DSN="postgresql://voice:$(secret VOICE_DB_PASSWORD)@postgres.mcp.svc.cluster.local:5432/voice" | k apply -f - >/dev/null
  VOICE_SECRET="$(secret VOICE_CLIENT_SECRET)" PROBE_SECRET="$(secret VOICE_PROBE_SECRET)" KC_ADMIN_PASSWORD="$(secret KC_ADMIN_PASSWORD)" \
    KCTX="$CTX" bash keycloak/clients.sh
}

db() {
  say "db voice"
  [ -n "${SECRETS:-}" ] || load_secrets
  k -n mcp exec -i postgres-0 -- env PGPASSWORD="$(secret POSTGRES_PASSWORD)" psql -U postgres -v ON_ERROR_STOP=1 -q -v pw="$(secret VOICE_DB_PASSWORD)" -f - < sql/voice.sql
  echo "db ready"
}

images() {
  local TAG="${1:-v$(date -u +%m%d%H%M)}"
  say "image $TAG"
  gcloud builds submit --project "$PROJECT_ID" --region "$REGION" --config cloudbuild.yaml --substitutions="_TAG=${TAG},_REGION=${REGION}" . --quiet | tail -1
  echo "$TAG" > .image_tag; export IMAGE_TAG="$TAG"
}

app() {
  say "voice (image $IMAGE_TAG)"
  envsubst '${REGISTRY} ${IMAGE_TAG} ${DOMAIN} ${PROJECT_ID}' < k8s/voice.yaml | k apply -f - >/dev/null
  k -n voice rollout restart deploy/voice >/dev/null 2>&1 || true
  k -n voice rollout status deploy/voice --timeout=5m
}

tunnel() { (cd "$P1" && ./deploy.sh tunnel); }

case "$MODE" in
  terraform) tf ;;
  secrets) secrets ;;
  db) db ;;
  images) images "${2:-}" ;;
  app) app ;;
  tunnel) tunnel ;;
  full) tf; load_secrets; secrets; db; images v1; app; tunnel ;;
  *) echo "unknown mode $MODE"; exit 2 ;;
esac
