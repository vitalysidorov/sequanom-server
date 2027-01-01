#!/usr/bin/env bash
set -euo pipefail

context=${1:?Usage: bash k8s/configure-issuer-egress.sh CONTEXT PORT CIDR [CIDR...]}
port=${2:?Supply the issuer or JWKS port (443 in production)}
shift 2
if [[ "$(kubectl config current-context)" != "$context" ]]; then
  echo "Current Kubernetes context does not match '$context'" >&2
  exit 1
fi
if (( $# == 0 )); then
  echo 'Supply at least one exact issuer/JWKS IP or CIDR' >&2
  exit 1
fi
python3 - "$port" "$@" <<'PY' | kubectl --context="$context" apply -f -
import ipaddress
import json
import sys
port = int(sys.argv[1])
if not 1 <= port <= 65535:
    raise SystemExit("Port out of range")
cidrs = []
for value in sys.argv[2:]:
    network = ipaddress.ip_network(value, strict=True)
    if network.prefixlen == 0:
        raise SystemExit("Unrestricted issuer egress is not supported")
    cidrs.append({"ipBlock": {"cidr": str(network)}})
print(json.dumps({
    "apiVersion": "networking.k8s.io/v1",
    "kind": "NetworkPolicy",
    "metadata": {"name": f"sequanom-issuer-egress-{port}", "namespace": "sequanom"},
    "spec": {
        "podSelector": {"matchLabels": {"app": "sequanom"}},
        "policyTypes": ["Egress"],
        "egress": [{"to": cidrs, "ports": [{"protocol": "TCP", "port": port}]}]
    }
}))
PY
