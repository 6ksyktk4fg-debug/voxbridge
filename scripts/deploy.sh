#!/usr/bin/env bash
# Déploiement local de VoxBridge AI (image Docker + conteneur unique).
# Prérequis : un fichier .env rempli (voir .env.example) à la racine du projet.
set -euo pipefail
SLUG=voxbridge
HOST_PORT=${HOST_PORT:-8089}                    # port hôte (127.0.0.1 uniquement)
DATA_ROOT=${DATA_ROOT:-./data}                  # données persistantes
ENV_FILE=${ENV_FILE:-.env}                      # secrets (jamais commités)
IMAGE=${SLUG}:latest
APP_UID=10001                                   # utilisateur non-root de l'image

if [[ ! -f "${ENV_FILE}" ]]; then
  echo "ERREUR : fichier d'environnement absent : ${ENV_FILE}" >&2
  echo "Créez-le (voir .env.example) avec les secrets, puis relancez ce script." >&2
  exit 1
fi

if ! docker image inspect "${IMAGE}" >/dev/null 2>&1; then
  echo "Image ${IMAGE} absente : construction depuis $(pwd)…"
  docker build -t "${IMAGE}" .
fi

# Hôtes supplémentaires à injecter en /etc/hosts du conteneur (optionnel), au
# format « hote:ip » séparés par des espaces — utile si un service joignable par
# l'application (ex. un homeserver auto-hébergé) n'est pas résolu par le DNS du
# conteneur. Exemple : EXTRA_HOSTS="matrix.example.com:192.0.2.10"
ADD_HOST_ARGS=()
for entry in ${EXTRA_HOSTS:-}; do
  ADD_HOST_ARGS+=(--add-host "${entry}")
done

mkdir -p "${DATA_ROOT}/audio"
chown -R "${APP_UID}:${APP_UID}" "${DATA_ROOT}" 2>/dev/null || true
docker rm -f "${SLUG}" 2>/dev/null || true
docker run -d --name "${SLUG}" \
  --restart unless-stopped \
  --memory 512m --cpus 1 \
  --env-file "${ENV_FILE}" \
  "${ADD_HOST_ARGS[@]}" \
  -e DATA_DIR=/data \
  -p 127.0.0.1:${HOST_PORT}:8080 \
  -v "${DATA_ROOT}:/data" \
  "${IMAGE}"
sleep 3
for i in 1 2 3 4 5; do
  if curl -fsS "http://127.0.0.1:${HOST_PORT}/health"; then
    echo " <- health OK"
    exit 0
  fi
  sleep 2
done
echo "ERREUR : /health ne répond pas. Logs :" >&2
docker logs --tail 50 "${SLUG}" >&2 || true
exit 1
