#!/usr/bin/env bash
set -euo pipefail
umask 077

context=${1:?Usage: bash k8s/bootstrap-local-tls.sh CONTEXT HOST /path/to/ingress-ca.crt}
host=${2:?Supply the ingress DNS hostname}
ca_output=${3:?Supply the output path for the public ingress CA}
if [[ "$(kubectl config current-context)" != "$context" ]]; then
  echo "Current Kubernetes context does not match '$context'" >&2
  exit 1
fi
kubectl() { command kubectl --context="$context" "$@"; }
if [[ ! "$host" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]*$ ]]; then
  echo "Invalid DNS hostname" >&2
  exit 1
fi

kubectl get namespace sequanom >/dev/null 2>&1 || kubectl create namespace sequanom
for name in redis-server-tls redis-client-tls app-tls-secret; do
  if kubectl -n sequanom get secret "$name" >/dev/null 2>&1; then
    echo "Secret $name already exists; refusing to replace it" >&2
    exit 1
  fi
done
if [[ -e "$ca_output" ]]; then
  echo "CA output already exists: $ca_output" >&2
  exit 1
fi

temp=$(mktemp -d)
trap 'rm -rf -- "$temp"' EXIT
cd "$temp"

make_ca() {
  local name=$1
  openssl req -new -x509 -newkey rsa:3072 -nodes -days 90 \
    -subj "/CN=$name" -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" -keyout "$name.key" -out "$name.crt"
}

issue() {
  local name=$1 ca=$2 usage=$3 san=$4
  openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$name.key"
  openssl req -new -key "$name.key" -subj "/CN=$name" -out "$name.csr"
  printf 'basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=%s
%s
' \
    "$usage" "$san" > "$name.ext"
  openssl x509 -req -in "$name.csr" -CA "$ca.crt" -CAkey "$ca.key" \
    -CAcreateserial -days 30 -sha256 -extfile "$name.ext" -out "$name.crt"
}

make_ca redis-ca
make_ca ingress-ca
issue redis-server redis-ca serverAuth 'subjectAltName=DNS:redis-gene,DNS:redis-gene.sequanom,DNS:redis-gene.sequanom.svc,DNS:redis-gene.sequanom.svc.cluster.local'
issue redis-client redis-ca clientAuth ''
issue "$host" ingress-ca serverAuth "subjectAltName=DNS:$host"

for name in redis-server redis-client; do
  openssl verify -CAfile redis-ca.crt "$name.crt"
  kubectl -n sequanom create secret generic "$name-tls" \
    --type=kubernetes.io/tls --from-file=ca.crt=redis-ca.crt \
    --from-file=tls.crt="$name.crt" --from-file=tls.key="$name.key"
done
kubectl -n sequanom create secret tls app-tls-secret --cert="$host.crt" --key="$host.key"
cd - >/dev/null
cp "$temp/ingress-ca.crt" "$ca_output"
printf 'Ingress CA certificate: %s
' "$ca_output"
