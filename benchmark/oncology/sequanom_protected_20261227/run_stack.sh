#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/../../.."
root=$PWD
suffix=${1:?fresh test suffix}
case "$suffix" in *[!a-z0-9-]*|"") exit 2;; esac
synthetic=$(realpath "${2:?prepared synthetic fixture}")
out=$(realpath -m "${3:?fresh output under dist}")
case "$out" in "$root/dist/"*) ;; *) echo "Output must be under dist" >&2; exit 2;; esac
project="sequanom-protected-bench-$suffix"
test ! -e "$out"
if [ -n "$(docker ps -aq --filter "label=com.docker.compose.project=$project")" ] || docker volume inspect "${project}_gene-data" >/dev/null 2>&1 || docker volume inspect "${project}_keycloak-data" >/dev/null 2>&1; then
  echo "Existing project or volumes: choose a fresh suffix" >&2; exit 2
fi
mkdir -p "$out"
python3 - "$out/private-auth" <<'PY'
import sys
from pathlib import Path
from scripts.init_local_auth import generate
generate(Path(sys.argv[1]),include_catalog_admin=True)
PY
compose=(docker compose --env-file "$out/private-auth/.env" -p "$project")
cleanup(){ "${compose[@]}" stop > "$out/compose-stop.log" 2>&1 || true; }
trap cleanup EXIT
"${compose[@]}" up -d --no-build --wait --wait-timeout 240 > "$out/compose-start.log" 2>&1
lscpu > "$out/cpu.txt"; free -m > "$out/host-memory.txt"
python3 -u benchmark/oncology/sequanom_protected_20261227/run.py --replace-catalog --project "$project" --auth "$out/private-auth" --out "$out/measured" --synthetic "$synthetic" | tee "$out/benchmark.log"
