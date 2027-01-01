#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
suffix=${1:?Usage: bash scripts/security_k8s_smoke.sh FRESH_TEST_SUFFIX AUTH_DIR OUTPUT_DIR}
case "$suffix" in *[!a-z0-9-]*|"") exit 2;; esac
cluster="sequanom-sec-test-$suffix"
ctx=k3d-$cluster
node=k3d-$cluster-server-0
testdir="$(realpath "${2:?generated private auth directory}")"
out="$(realpath -m "${3:?fresh output directory}")"
test ! -e "$out"
mkdir -p "$out"
k3d="${K3D:-$PWD/data/sources/tools/k3d-linux-amd64}"
compose=(docker compose --env-file "$testdir/.env" -p "sequanom-security-test-$suffix")
keycloak=$("${compose[@]}" ps -q keycloak)
test -n "$keycloak"
test -x "$k3d"
reuse=false
if "$k3d" cluster list | grep -q "^$cluster "; then
  if [[ "${SEQUANOM_REUSE_EMPTY_SECURITY_CLUSTER:-0}" != 1 ]]; then echo "Test cluster already exists"; exit 2; fi
  reuse=true
fi
"${compose[@]}" stop app redis-gene
cleanup(){
  status=$?
  trap - EXIT
  if [[ -n "${forward_pid:-}" ]]; then kill "$forward_pid" 2>/dev/null || true; fi
  if [[ -n "${management_pid:-}" ]]; then kill "$management_pid" 2>/dev/null || true; fi
  kubectl --context="$ctx" -n sequanom delete pod redis-acl-probe --ignore-not-found --wait=false >/dev/null 2>&1 || true
  docker network disconnect "k3d-$cluster" "$keycloak" 2>/dev/null || true
  "$k3d" cluster stop "$cluster" > "$out/k8s_stop.log" 2>&1 || true
  "${compose[@]}" stop keycloak >/dev/null 2>&1 || true
  exit "$status"
}
trap cleanup EXIT
if $reuse; then
  "$k3d" cluster start "$cluster" 2>&1 | tee "$out/k8s_create.log"
else
  "$k3d" cluster create "$cluster" --image mirror.gcr.io/rancher/k3s:v1.35.5-k3s1 --servers 1 --agents 0 --servers-memory 4g --api-port 127.0.0.1:16447 --no-lb --kubeconfig-update-default=false --kubeconfig-switch-context=false --timeout 150s 2>&1 | tee "$out/k8s_create.log"
fi
export KUBECONFIG="$testdir/isolated.kubeconfig"
"$k3d" kubeconfig get "$cluster" > "$KUBECONFIG"
test "$(kubectl config current-context)" = "$ctx"
if $reuse && kubectl get namespace sequanom >/dev/null 2>&1; then
  echo "Refusing to reuse a nonempty application namespace" >&2; exit 2
fi
docker network connect "k3d-$cluster" "$keycloak"
ip=$(docker inspect "$keycloak" --format '{{json .NetworkSettings.Networks}}' | python3 -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]]["IPAddress"])' "k3d-$cluster")
redis_image="sequanom-redis:local"
{
  docker image save --platform linux/amd64 sequanom:local | docker exec -i "$node" ctr --address /run/k3s/containerd/containerd.sock -n k8s.io images import --platform linux/amd64 -
  docker image save --platform linux/amd64 "$redis_image" | docker exec -i "$node" ctr --address /run/k3s/containerd/containerd.sock -n k8s.io images import --platform linux/amd64 -
} 2>&1 | tee "$out/k8s_images.log"
kubectl -n kube-system rollout status deploy/local-path-provisioner --timeout=150s
for i in {1..100}; do
  if kubectl -n kube-system get deploy traefik >/dev/null 2>&1; then break; fi
  sleep 2
done
kubectl -n kube-system rollout status deploy/traefik --timeout=180s
kubectl apply -f k8s/base/namespace.yaml
bash k8s/bootstrap-local-tls.sh "$ctx" sequanom.local "$testdir/ingress-ca.crt" > "$out/k8s_cert_setup.log" 2>&1
bash k8s/bootstrap-redis-acl.sh "$ctx" > "$out/k8s_acl_setup.log" 2>&1
bash k8s/configure-issuer-egress.sh "$ctx" 8080 "$ip/32" > "$out/k8s_issuer_egress.log" 2>&1
kubectl -n sequanom create configmap sequanom-auth --from-literal=issuer-uri=https://idp.example.invalid/realms/sequanom
kubectl apply --dry-run=server -k k8s/server > "$out/k8s_server_dryrun.log"
kubectl -n sequanom create configmap sequanom-auth --dry-run=client -o yaml --from-literal=issuer-uri=http://127.0.0.1:18090/realms/sequanom --from-literal="jwk-set-uri=http://$ip:8080/realms/sequanom/protocol/openid-connect/certs" | kubectl apply -f -
kubectl apply -k k8s/local | tee "$out/k8s_deploy.log"
kubectl -n sequanom rollout status sts/redis-gene --timeout=180s
kubectl -n sequanom rollout status deploy/sequanom-app --timeout=180s
kubectl -n kube-system port-forward svc/traefik 18443:443 --address 127.0.0.1 > "$out/k8s_forward.log" 2>&1 &
forward_pid=$!
for i in {1..30}; do
  if [[ $(curl --noproxy '*' --connect-timeout 2 -sS -o /dev/null -w '%{http_code}' --cacert "$testdir/ingress-ca.crt" --resolve sequanom.local:18443:127.0.0.1 https://sequanom.local:18443/actuator/health 2>/dev/null) == 404 ]]; then break; fi
  sleep 2
done
python3 scripts/security_smoke.py --replace-catalog --url https://sequanom.local:18443 --connect-host 127.0.0.1 --tls-ca "$testdir/ingress-ca.crt" --credentials-dir "$testdir" --out "$out/k8s_checks.json" | tee "$out/k8s_checks.log"
kubectl -n sequanom port-forward deploy/sequanom-app 18082:8081 --address 127.0.0.1 > "$out/k8s_management_forward.log" 2>&1 &
management_pid=$!
{
  code=0
  curl --noproxy '*' -sS --resolve sequanom.local:18443:127.0.0.1 https://sequanom.local:18443/actuator/health >/dev/null 2>&1 || code=$?
  test "$code" -eq 60
  echo 'PASS untrusted certificate rejected (curl exit 60)'
  if timeout 8 kubectl -n sequanom exec redis-gene-0 -- redis-cli PING >/dev/null 2>&1; then echo 'FAIL plaintext Redis'; exit 1; else echo 'PASS plaintext Redis rejected'; fi
  if timeout 8 kubectl -n sequanom exec redis-gene-0 -- redis-cli --tls --cacert /etc/redis-tls/ca.crt PING >/dev/null 2>&1; then echo 'FAIL missing client certificate'; exit 1; else echo 'PASS missing client certificate rejected'; fi
  for i in {1..20}; do
    if curl --noproxy '*' --connect-timeout 2 -fsS http://127.0.0.1:18082/actuator/health/readiness > "$out/k8s_readiness.json" 2>/dev/null; then break; fi
    sleep 1
  done
  python3 -c 'import json,sys; assert json.load(open(sys.argv[1]))["status"]=="UP"' "$out/k8s_readiness.json"
  curl --noproxy '*' --connect-timeout 2 -fsS http://127.0.0.1:18082/actuator/prometheus > "$out/k8s_prometheus.txt"
  test -s "$out/k8s_prometheus.txt"
  echo 'PASS isolated management readiness and metrics'
  code=$(curl --noproxy '*' --connect-timeout 2 -sS -o /dev/null -w '%{http_code}' --cacert "$testdir/ingress-ca.crt" --resolve sequanom.local:18443:127.0.0.1 https://sequanom.local:18443/actuator/prometheus)
  test "$code" = 404
  echo 'PASS public ingress excludes management metrics'

  kubectl -n sequanom apply -f - <<EOF
apiVersion: v1
kind: Pod
metadata:
  name: redis-acl-probe
  labels:
    app: sequanom
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  securityContext:
    runAsNonRoot: true
    runAsUser: 999
    runAsGroup: 1000
    fsGroup: 1000
    seccompProfile:
      type: RuntimeDefault
  containers:
    - name: probe
      image: $redis_image
      imagePullPolicy: IfNotPresent
      command: ["sh", "-ec", "sleep 600"]
      readinessProbe:
        exec:
          command: ["false"]
      env:
        - name: REDISCLI_AUTH
          valueFrom:
            secretKeyRef:
              name: redis-app-auth
              key: password
      securityContext:
        readOnlyRootFilesystem: true
        allowPrivilegeEscalation: false
        capabilities:
          drop: ["ALL"]
      volumeMounts:
        - name: tls
          mountPath: /etc/redis-tls
          readOnly: true
  volumes:
    - name: tls
      secret:
        secretName: redis-client-tls
        defaultMode: 0440
EOF
  kubectl -n sequanom wait --for=jsonpath='{.status.phase}'=Running pod/redis-acl-probe --timeout=90s
  redis_cli=(kubectl -n sequanom exec redis-acl-probe -- redis-cli -e -h redis-gene.sequanom.svc.cluster.local --tls --cacert /etc/redis-tls/ca.crt --cert /etc/redis-tls/tls.crt --key /etc/redis-tls/tls.key)
  test "$("${redis_cli[@]}" --user sequanom-app PING)" = PONG
  echo 'PASS valid mTLS and named ACL credentials'
  noauth_output=$(kubectl -n sequanom exec redis-acl-probe -- env -u REDISCLI_AUTH redis-cli -e -h redis-gene.sequanom.svc.cluster.local --tls --cacert /etc/redis-tls/ca.crt --cert /etc/redis-tls/tls.crt --key /etc/redis-tls/tls.key PING 2>&1 || true)
  [[ "$noauth_output" == *NOAUTH* ]]
  echo 'PASS mTLS without ACL credentials rejected'
  for command in 'CONFIG GET maxmemory' 'ACL WHOAMI' 'GET unrelated-key'; do
    read -r -a args <<< "$command"
    denied_output=$("${redis_cli[@]}" --user sequanom-app "${args[@]}" 2>&1 || true)
    [[ "$denied_output" == *NOPERM* ]]
    echo "PASS ACL denied $command"
  done
  kubectl -n sequanom delete pod redis-acl-probe --wait=true

  kubectl -n sequanom get hpa
  kubectl -n sequanom patch hpa sequanom-hpa --type merge -p '{"spec":{"maxReplicas":3}}'
  test "$(kubectl -n sequanom get hpa sequanom-hpa -o jsonpath='{.spec.maxReplicas}')" = 3
  kubectl -n sequanom patch hpa sequanom-hpa --type merge -p '{"spec":{"maxReplicas":2}}'
  echo 'PASS HPA maxReplicas configurable and restored'
  kubectl -n sequanom get pods,svc,pvc,hpa -o wide
} | tee "$out/k8s_transport.log"
