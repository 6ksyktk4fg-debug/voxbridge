#!/usr/bin/env bash
# Test bout-en-bout sans secret : santé, statut, langues, refus sans jeton, PWA.
# Usage : scripts/smoke_test.sh [BASE_URL]   (défaut http://127.0.0.1:8089)
set -euo pipefail
BASE=${1:-http://127.0.0.1:8089}
fail() { echo "ÉCHEC : $*" >&2; exit 1; }

echo "== GET /health";            curl -fsS "${BASE}/health" | tee /dev/stderr | grep -q '"status":"ok"' || fail health
echo; echo "== GET /api/config/status"; curl -fsS "${BASE}/api/config/status" | tee /dev/stderr | grep -q '"providers"' || fail status
echo; echo "== GET /api/languages";     curl -fsS "${BASE}/api/languages" | grep -q '"es"' || fail languages
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST -F text=bonjour -F target_lang=es "${BASE}/api/translate")
echo "== POST /api/translate sans jeton -> ${code}"
[[ "${code}" == "401" || "${code}" == "503" ]] || fail "translate sans jeton (${code})"
code=$(curl -s -o /dev/null -w '%{http_code}' "${BASE}/admin/voices")
echo "== GET /admin/voices sans jeton -> ${code}"
[[ "${code}" == "401" || "${code}" == "503" ]] || fail "admin sans jeton (${code})"
curl -fsS "${BASE}/" | grep -q "VoxBridge" || fail "PWA index"
curl -fsS -D - -o /dev/null "${BASE}/sw.js" | grep -qi "service-worker-allowed" || fail "sw.js header"
curl -fsS -o /dev/null "${BASE}/manifest.webmanifest" || fail manifest
echo "Smoke test OK"
