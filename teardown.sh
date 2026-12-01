#!/usr/bin/env bash
# Remove project 6 from the shared cluster: namespace voice, Keycloak clients voice + voice-probe, database voice, and
# the Terraform resources (IAM grants, TTFA metric + alert; the speech APIs stay enabled). Projects 1-5 stay.
set -euo pipefail
cd "$(dirname "$0")"
tfv() { grep -E "^$1" terraform/terraform.tfvars | cut -d'"' -f2; }
PROJECT_ID="$(tfv project_id)"; REGION="$(tfv region)"
CTX="gke_${PROJECT_ID}_${REGION}_ai-platform"
k() { kubectl --context "$CTX" "$@"; }
read -r -p "Delete namespace voice, the Keycloak clients, the voice database and the Terraform resources? [y/N] " a
[ "$a" = "y" ] || exit 0
SECRETS="$(gcloud secrets versions access latest --secret platform-secrets --project "$PROJECT_ID")"
secret() { printf '%s' "$SECRETS" | python3 -c "import json,sys; print(json.load(sys.stdin)['$1'])"; }
k delete namespace voice --ignore-not-found --wait=true
POD="$(k -n mcp get pod -l app=keycloak -o jsonpath='{.items[0].metadata.name}')"
kc() { k -n mcp exec "$POD" -- /opt/keycloak/bin/kcadm.sh "$@"; }
kc config credentials --server http://localhost:8080 --realm master --user admin --password "$(secret KC_ADMIN_PASSWORD)" >/dev/null
for c in voice voice-probe; do
  id="$(kc get clients -r mcp -q clientId="$c" --fields id --format csv --noquotes | tr -d '\r' | head -1)"
  [ -n "$id" ] && kc delete "clients/$id" -r mcp && echo "client $c deleted"
done
k -n mcp exec postgres-0 -- env PGPASSWORD="$(secret POSTGRES_PASSWORD)" psql -U postgres -qc "DROP DATABASE IF EXISTS voice WITH (FORCE)"
k -n mcp exec postgres-0 -- env PGPASSWORD="$(secret POSTGRES_PASSWORD)" psql -U postgres -qc "DROP ROLE IF EXISTS voice"
terraform -chdir=terraform destroy -input=false -auto-approve | tail -1
echo "project 6 removed"
