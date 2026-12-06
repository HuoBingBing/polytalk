#!/usr/bin/env bash
# PolyTalk factory MVP one-command Docker deployment (interactive first-run bootstrap).
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
command -v docker >/dev/null || { echo "Docker required"; exit 1; }
docker compose version >/dev/null || { echo "Docker Compose v2 required"; exit 1; }
command -v python3 >/dev/null || { echo "python3 required for secret generation"; exit 1; }

if [[ ! -f .env ]]; then cp .env.example .env; fi
if [[ ! -f config/config.yaml ]]; then cp config/config.yaml.example config/config.yaml; fi
if ! grep -q '^FACTORY_ADMIN_TOKEN=.' .env; then
  printf '\nFACTORY_ADMIN_TOKEN=%s\n' "$(python3 -c 'import secrets;print(secrets.token_urlsafe(40))')" >> .env
fi
if ! grep -q '^FACTORY_SESSION_SECRET=.' .env; then
  printf 'FACTORY_SESSION_SECRET=%s\n' "$(python3 -c 'import secrets;print(secrets.token_urlsafe(48))')" >> .env
fi
if ! grep -q '^MODEL_SECRET_KEY=.' .env; then
  printf 'MODEL_SECRET_KEY=%s\n' "$(python3 -c 'import os,base64;print(base64.urlsafe_b64encode(os.urandom(32)).decode())')" >> .env
fi
chmod 600 .env
mkdir -p media/output
if grep -q 'mock_mode: true' config/config.yaml; then
  echo "NOTICE: mock_mode is enabled in config/config.yaml. This is a test UI, not production speech translation."
  echo "For real model use, set whisper/translation/tts mock_mode to false after verifying local ASR/TTS and MT providers."
fi
docker compose config --quiet
docker compose build
# Fetch initial default Piper voices online before detached service start.
if [[ -x ./tts/setup-voices.sh ]]; then
  ./tts/setup-voices.sh
else
  echo "NOTICE: tts/setup-voices.sh is not executable; install required voice files separately."
fi
docker compose up -d
docker compose ps
echo ""
echo "Deployment started at http://localhost:9000 (use HTTPS for non-local browser microphone access)."
echo "Model manager: http://localhost:9000/static/model-admin.html"
echo "Admin token exists only in .env on this server; do not share it."
echo "This is NOT yet certified for offline operation: pin/cache all STT, MT, TTS model files and test with WAN disconnected."
