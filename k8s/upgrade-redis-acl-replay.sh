#!/usr/bin/env bash
set -euo pipefail
umask 077

context=${1:?Usage: bash k8s/upgrade-redis-acl-replay.sh CONTEXT}
if [[ "$(kubectl config current-context)" != "$context" ]]; then
  echo "Current Kubernetes context does not match '$context'" >&2
  exit 1
fi
temp=$(mktemp -d)
trap 'rm -rf -- "$temp"' EXIT
kubectl --context="$context" -n sequanom get secret redis-acl -o json > "$temp/secret.json"
python3 - "$temp/secret.json" "$temp/patch.json" <<'PY'
import base64
import json
import re
import sys
from pathlib import Path

secret = json.loads(Path(sys.argv[1]).read_text())
metadata = secret.get("metadata", {})
data = secret.get("data", {})
if (metadata.get("namespace") != "sequanom" or metadata.get("name") != "redis-acl"
        or secret.get("type") != "Opaque" or set(data) != {"users.acl"}):
    raise SystemExit("Unexpected Redis ACL Secret structure; refusing to modify it")
old = base64.b64decode(data["users.acl"], validate=True).decode("ascii")
lines = old.splitlines(keepends=True)
expected_app = (
    r"user sequanom-app reset on #[0-9a-f]{64}"
    r" ~human-snv-sequanom-v1:\* ~db:human-snv-sequanom-v1:\*"
    r" \+ping \+hello \+auth \+select \+echo \+quit \+client\|setinfo"
    r" \+client\|setname \+client\|getname \+info \+get \+set"
    r" \+exists \+incr \+del \+pexpire \+hset \+hmset \+hmget"
    r" \+hget \+hexists \+hgetall \+sadd \+smembers \+scard \+scan"
    r" \+eval \+evalsha \+script\|load \+time \+zadd \+zrem \+zcard \+zremrangebyscore\n"
)
if len(lines) != 2 or lines[0] != "user default reset off\n" or re.fullmatch(expected_app, lines[1]) is None:
    raise SystemExit("ACL is not the expected old generated two-line file; refusing to modify it")
new = (
    "user default reset off ~human-snv-sequanom-v1:* ~db:human-snv-sequanom-v1:*"
    " +multi +exec +discard +select +set +hset +sadd +incr +del +pexpireat +zadd +zrem\n"
    + lines[1]
)
patch = [
    {"op": "test", "path": "/metadata/resourceVersion", "value": metadata["resourceVersion"]},
    {"op": "test", "path": "/data/users.acl", "value": data["users.acl"]},
    {"op": "replace", "path": "/data/users.acl", "value": base64.b64encode(new.encode("ascii")).decode("ascii")},
]
Path(sys.argv[2]).write_text(json.dumps(patch))
PY
kubectl --context="$context" -n sequanom patch secret redis-acl --type=json --patch-file "$temp/patch.json"
echo 'ACL Secret updated; arrange a controlled Redis restart and verify catalog restore before serving traffic.'
