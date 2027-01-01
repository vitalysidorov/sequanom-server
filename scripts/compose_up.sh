#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
if [[ ! -f dist/local-auth/.env ]]; then
    python3 scripts/init_local_auth.py
else
    python3 scripts/init_local_auth.py --ensure-redis
fi
docker compose --env-file dist/local-auth/.env up -d --build --wait
