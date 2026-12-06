#!/usr/bin/env bash
# Local release gate; run before production approval.
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -m compileall -q app tests
python3 -m pytest tests/ -q
docker compose config --quiet
echo "Python compile, pytest suite and Docker Compose syntax validation passed."
echo "Next: run real multilingual end-to-end + WAN-offline checks on an actual server."
