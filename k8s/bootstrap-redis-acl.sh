#!/usr/bin/env bash
set -euo pipefail
umask 077

context=${1:?Usage: bash k8s/bootstrap-redis-acl.sh CONTEXT}
if [[ "$(kubectl config current-context)" != "$context" ]]; then
  echo "Current Kubernetes context does not match '$context'" >&2
  exit 1
fi
kubectl() { command kubectl --context="$context" "$@"; }
kubectl get namespace sequanom >/dev/null 2>&1 || kubectl create namespace sequanom
for name in redis-app-auth redis-acl; do
  if kubectl -n sequanom get secret "$name" >/dev/null 2>&1; then
    echo "Secret $name already exists; refusing to replace it" >&2
    exit 1
  fi
done

temp=$(mktemp -d)
trap 'rm -rf -- "$temp"' EXIT
openssl rand -hex 32 | tr -d '\n' > "$temp/password"
hash=$(openssl dgst -sha256 -r "$temp/password" | cut -d ' ' -f1)
cat > "$temp/users.acl" <<EOF
user default reset off ~human-snv-sequanom-v1:* ~db:human-snv-sequanom-v1:* +multi +exec +discard +select +set +hset +sadd +incr +del +pexpireat +zadd +zrem
user sequanom-app reset on #$hash ~human-snv-sequanom-v1:* ~db:human-snv-sequanom-v1:* +ping +hello +auth +select +echo +quit +client|setinfo +client|setname +client|getname +info +get +set +exists +incr +del +pexpire +hset +hmset +hmget +hget +hexists +hgetall +sadd +smembers +scard +scan +eval +evalsha +script|load +time +zadd +zrem +zcard +zremrangebyscore
EOF
kubectl -n sequanom create secret generic redis-app-auth --from-file=password="$temp/password"
kubectl -n sequanom create secret generic redis-acl --from-file=users.acl="$temp/users.acl"
