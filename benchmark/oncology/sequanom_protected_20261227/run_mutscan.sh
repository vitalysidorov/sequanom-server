#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../../.."
mutscan=$(realpath "${1:?existing MutScan 1.14.1 executable}")
synthetic=$(realpath "${2:?prepared synthetic fixture}")
out=$(realpath -m "${3:?fresh output directory}")
test ! -e "$out"; test -x "$mutscan"
if [ -n "$(docker ps --filter label=com.docker.compose.project --format '{{.Names}}')" ] || docker ps --format '{{.Names}}' | grep -q '^k3d-'; then
  echo "A service or cluster is running; obtain permission and stop only the isolated test stand first." >&2; exit 2
fi
mkdir -p "$out"
sha256sum "$mutscan" | cut -d ' ' -f1 > "$out/mutscan_binary_sha256.txt"
python3 -u benchmark/oncology/sequanom_protected_20261227/run_indel_panel.py mutscan --mutscan "$mutscan" --inputs data/reproduced/indel-panel-20261227 --mixed-inputs data/reproduced/indel-inputs-20261227 --out "$out/panel" | tee "$out/panel.log"
python3 -u benchmark/oncology/sequanom_protected_20261227/run_benchmark.py --tool mutscan --mutscan "$mutscan" --inputs "$synthetic" --report "$out/synthetic/report" --raw "$out/synthetic/raw" --repeats 1 --threads 4 | tee "$out/synthetic.log"
