#!/usr/bin/env bash
# Keycloak (realm mcp) for project 6, idempotent:
#   client voice        — sign-in for the voice UI (authorization code). The service keeps the person's token and calls
#                         the LLM door and the MCP gateway AS that person; it has no platform role of its own.
#   client voice-probe  — the synthetic caller (client credentials, role mcp-user) that measures the voice SLO.
# usage: VOICE_SECRET=… PROBE_SECRET=… KC_ADMIN_PASSWORD=… DOMAIN=… [KCTX=…] ./keycloak/clients.sh
set -euo pipefail
: "${VOICE_SECRET:?}" "${PROBE_SECRET:?}" "${KC_ADMIN_PASSWORD:?}" "${DOMAIN:?}"
KCTX="${KCTX:-$(kubectl config current-context)}"
POD="$(kubectl --context "$KCTX" -n mcp get pod -l app=keycloak -o jsonpath='{.items[0].metadata.name}')"
kc() { kubectl --context "$KCTX" -n mcp exec "$POD" -- /opt/keycloak/bin/kcadm.sh "$@"; }
kc config credentials --server http://localhost:8080 --realm master --user admin --password "$KC_ADMIN_PASSWORD" >/dev/null

client() {  # client <clientId> <secret> <serviceAccount> <standardFlow> <host or ""> <description>
  local cid="$1" sec="$2" sa="$3" std="$4" host="$5" desc="$6" id redir=()
  [ -n "$host" ] && redir=(-s "redirectUris=[\"https://${host}/*\"]" -s "webOrigins=[\"https://${host}\"]")
  id="$(kc get clients -r mcp -q clientId="$cid" --fields id --format csv --noquotes | tr -d '\r' | head -1)"
  if [ -z "$id" ]; then
    kc create clients -r mcp -s clientId="$cid" -s enabled=true -s publicClient=false -s "secret=$sec" -s serviceAccountsEnabled="$sa" \
      -s standardFlowEnabled="$std" -s directAccessGrantsEnabled=false -s fullScopeAllowed=true -s "description=$desc" "${redir[@]}" >/dev/null
    echo "client $cid created"
  else
    kc update "clients/$id" -r mcp -s "secret=$sec" "${redir[@]}" >/dev/null
    echo "client $cid exists (secret refreshed)"
  fi
}
client voice "$VOICE_SECRET" false true "voice.${DOMAIN}" "Voice ops UI sign-in; acts as the signed-in person"
client voice-probe "$PROBE_SECRET" true false "" "Synthetic voice caller (SLO probe)"
for r in default-roles-mcp mcp-user; do kc add-roles -r mcp --uusername service-account-voice-probe --rolename "$r" >/dev/null 2>&1 || true; done
echo "service-account-voice-probe: $(kc get-roles -r mcp --uusername service-account-voice-probe --effective --fields name --format csv --noquotes | tr -d '\r' | grep mcp- | tr '\n' ' ')"
