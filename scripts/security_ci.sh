#!/usr/bin/env bash
set -euo pipefail
umask 077
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"
mode="${1:?install|secrets|scan}"
bin="$(realpath -m "${2:?tool directory}")"
if [[ "$mode" == install ]]; then
  mkdir -p "$bin"
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  download() {
    local url="$1" digest="$2" name="$3"
    curl --proto '=https' --tlsv1.2 --fail --location --retry 3 --silent --show-error \
      "$url" -o "$tmp/$name"
    printf '%s  %s\n' "$digest" "$tmp/$name" | sha256sum --check --status
  }
  download https://github.com/aquasecurity/trivy/releases/download/v0.77.0/trivy_0.77.0_Linux-64bit.tar.gz \
    c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6 trivy.tgz
  download https://github.com/google/osv-scanner/releases/download/v2.8.1/osv-scanner_linux_amd64 \
    57f5f728d1d2e5fe74c38e9e900d3ce707316b206360cfc3a798eb997d183b1f osv-scanner
  download https://github.com/gitleaks/gitleaks/releases/download/v8.30.1/gitleaks_8.30.1_linux_x64.tar.gz \
    551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb gitleaks.tgz
  download https://github.com/rhysd/actionlint/releases/download/v1.7.12/actionlint_1.7.12_linux_amd64.tar.gz \
    8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8 actionlint.tgz
  tar -xzf "$tmp/trivy.tgz" -C "$bin" trivy
  tar -xzf "$tmp/gitleaks.tgz" -C "$bin" gitleaks
  tar -xzf "$tmp/actionlint.tgz" -C "$bin" actionlint
  install -m 0755 "$tmp/osv-scanner" "$bin/osv-scanner"
  "$bin/trivy" --version | head -n 1
  "$bin/osv-scanner" --version
  "$bin/gitleaks" version
  "$bin/actionlint" --version
  exit
fi
out="$(realpath -m "${3:?output directory}")"
mkdir -p "$out"
tmp="$(mktemp -d)"
container=""
cleanup() {
  if [[ -n "$container" ]]; then docker rm "$container" >/dev/null 2>&1 || true; fi
  rm -rf -- "$tmp"
}
trap cleanup EXIT
if [[ "$mode" == secrets ]]; then
  python3 scripts/security_ci.py snapshot "$tmp/source"
  history_exit=0
  current_exit=0
  "$bin/gitleaks" git --redact=100 --no-banner --log-opts='--all' \
    --exit-code 91 --report-format json --report-path "$tmp/history.json" "$root" \
    > "$tmp/history.log" 2>&1 || history_exit=$?
  "$bin/gitleaks" dir --redact=100 --no-banner \
    --exit-code 91 --report-format json --report-path "$tmp/current.json" "$tmp/source" \
    > "$tmp/current.log" 2>&1 || current_exit=$?
  python3 scripts/security_ci.py secrets "$out/secret-summary.json" \
    "$tmp/history.json" "$history_exit" "$tmp/current.json" "$current_exit" "$tmp/source"
  exit
fi
[[ "$mode" == scan ]] || { echo "Unknown mode"; exit 2; }
command -v docker >/dev/null
command -v kubectl >/dev/null
docker image inspect sequanom:ci --format '{{.Id}}' >/dev/null
container="$(docker create sequanom:ci)"
docker cp "$container:/app/app.jar" "$tmp/app.jar"
docker rm "$container" >/dev/null
container=""
kubectl kustomize k8s/server > "$tmp/server.yaml"
docker compose -f compose.yaml config --no-interpolate --no-env-resolution --images > "$tmp/compose-images"
python3 scripts/security_ci.py images "$tmp/compose-images" "$tmp/server.yaml" "$out/images.json"
mapfile -t image_refs < <(python3 scripts/security_ci.py image-refs "$out/images.json")
[[ "${#image_refs[@]}" -ge 2 ]] || { echo "Missing deployment image inventory"; exit 1; }
for i in "${!image_refs[@]}"; do
  ref="${image_refs[$i]}"
  label="$(printf 'image-%02d' "$i")"
  [[ "$i" != 0 ]] || label=app
  if [[ "$ref" != sequanom:ci && "$ref" != sequanom-redis:ci ]]; then
    docker pull "$ref"
  fi
  docker image inspect "$ref" --format '{{.Id}} {{json .RepoDigests}}' > "$out/$label-identity.txt"
  "$bin/trivy" image --timeout 15m --image-src docker --scanners vuln --pkg-types os,library \
    --list-all-pkgs --no-progress --exit-code 0 --format json \
    --output "$out/$label.trivy.json" "$ref"
  "$bin/trivy" convert --format cyclonedx --output "$out/$label.cdx.json" "$out/$label.trivy.json"
  keycloak_ref='quay.io/keycloak/keycloak:26.8.4@sha256:d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165'
  if [[ "$ref" == "$keycloak_ref" ]]; then
    if docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
        --entrypoint /bin/bash "$ref" -ec '
          export LC_ALL=C
          java_home="$(dirname "$(dirname "$(readlink -f "$(command -v java)")")")"
          [[ -L "$java_home/lib/security/cacerts" && -L /etc/pki/java/cacerts ]]
          [[ "$(readlink -f "$java_home/lib/security/cacerts")" == /etc/pki/ca-trust/extracted/java/cacerts ]]
          [[ "$(readlink -f /etc/pki/java/cacerts)" == /etc/pki/ca-trust/extracted/java/cacerts ]]
          store="$(keytool -list -v -cacerts -storepass changeit 2>/dev/null)"
          count="$(printf "%s\n" "$store" | grep -c "Entry type: trustedCertEntry")"
          [[ "$count" -gt 0 ]]
          owners="$(printf "%s\n" "$store" | grep -c "^Owner:")"
          [[ "$owners" == "$count" ]]
          match_status=0
          printf "%s\n" "$store" | grep -Eiq "^Owner:.*(AAA Certificate Services|emSign ECC Root CA - G3)" || match_status=$?
          [[ "$match_status" == 1 ]]
          printf "%s\n" "$count"
        ' > "$tmp/keycloak-trust-count" 2> "$tmp/keycloak-trust.log"; then
      python3 scripts/security_ci.py keycloak-proof "$out/$label-keycloak-vex.json" "$ref" \
        "$out/$label-identity.txt" "$tmp/keycloak-trust-count"
    else
      echo 'Keycloak trust-store check did not establish the contextual exception; gate remains strict.'
    fi
  fi
done
bash mvnw -B -ntp -f backend/pom.xml dependency:list -DincludeScope=runtime -DoutputFile="$tmp/maven-resolved.txt"
python3 scripts/security_ci.py maven "$out/app.cdx.json" "$tmp/app.jar" \
  "$out/maven-runtime.cdx.json" "$out/maven-coverage.json" "$tmp/maven-resolved.txt"
osv_exit=0
"$bin/osv-scanner" scan source --no-ignore --format cyclonedx-1 --all-packages \
  -L "$out/maven-runtime.cdx.json" > "$out/osv-runtime.cdx.json" || osv_exit=$?
printf '%s\n' "$osv_exit" > "$out/osv-exit.txt"
if [[ "$osv_exit" != 0 && "$osv_exit" != 1 ]]; then
  echo "OSV scan failed (exit $osv_exit)"
  exit 1
fi
"$bin/trivy" config --timeout 10m --include-non-failures --exit-code 0 --format json \
  --output "$out/k8s-config.trivy.json" "$tmp/server.yaml"
"$bin/trivy" config --timeout 10m --include-non-failures --exit-code 0 --format json \
  --output "$out/dockerfile-config.trivy.json" Dockerfile
"$bin/trivy" config --timeout 10m --include-non-failures --exit-code 0 --format json \
  --output "$out/redis-dockerfile-config.trivy.json" docker/redis/Dockerfile
gate_exit=0
python3 scripts/security_ci.py gate "$out" || gate_exit=$?
(
  cd "$out"
  find . -maxdepth 1 -type f ! -name SHA256SUMS.txt -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS.txt
)
exit "$gate_exit"

