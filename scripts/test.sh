#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"
docker info >/dev/null
bash mvnw -B -ntp -f backend/pom.xml clean verify
python3 scripts/check_test_reports.py
python3 -m unittest discover -s tests -v
node --test tests/ui.test.mjs
