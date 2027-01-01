#!/usr/bin/env python3
import argparse
import csv
import json
import os
from pathlib import Path
import runpy
import statistics
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[3]
BASE = ROOT / "benchmark/oncology"
for path in (ROOT / "client", Path(__file__).resolve().parent):
    sys.path.insert(0, str(path))
import sequanom
import run_benchmark as synth
import run_real_validation as real
import run_real_mixed as mixed
import run_indel_panel as panel


def save(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project", required=True)
    p.add_argument("--replace-catalog", action="store_true", required=True,
                   help="authorize replacement in the fresh isolated test stack only")
    p.add_argument("--auth", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--synthetic", type=Path, required=True)
    p.add_argument("--mixed", type=Path, default=ROOT / "data/reproduced/indel-inputs-20261227")
    p.add_argument("--url", default="http://127.0.0.1:18080")
    p.add_argument("--repeats", type=int, default=2)
    p.add_argument("--phase", action="append", choices=("synthetic", "presence", "rep1", "rep2", "mixed", "panel"))
    a = p.parse_args()
    for key in ("SEQUANOM_ACCESS_TOKEN", "SEQUANOM_ACCESS_TOKEN_FILE", "SEQUANOM_CLIENT_CREDENTIALS_FILE"):
        os.environ.pop(key, None)
    if not a.project.startswith("sequanom-protected-bench-") or a.url != "http://127.0.0.1:18080":
        p.error("requires dedicated protected benchmark project and exact loopback Compose URL")
    if a.out.exists():
        p.error("output must be new")
    a.out.mkdir(parents=True, exist_ok=False)
    original = sequanom.request
    tokens = {}
    lock = threading.Lock()

    def request(url, route, paths, timeout=3600, token=None):
        role = "catalog-admin" if route.startswith("/api/v1/variants/index") else "researcher"
        with lock:
            if role not in tokens or time.monotonic() - tokens[role][1] > 180:
                tokens[role] = (sequanom.client_credentials(a.auth / f"{role}.json"), time.monotonic())
            token = tokens[role][0]
        return original(url, route, paths, timeout=timeout, token=token)

    sequanom.request = request
    synth.request = real.request = mixed.request = panel.request = request
    prefix = ["docker", "compose", "--env-file", str(a.auth / ".env"), "-p", a.project, "-f",
              str(ROOT / "compose.yaml")]

    def cmd(args):
        return subprocess.check_output(args, text=True, timeout=30, stderr=subprocess.DEVNULL).strip()

    app_id = cmd(prefix + ["ps", "-q", "app"])
    if not app_id or cmd(["docker", "inspect", app_id, "--format",
                          '{{index .Config.Labels "com.docker.compose.project"}}']) != a.project:
        p.error("dedicated app container does not match project")
    if cmd(prefix + ["port", "app", "8080"]) != "127.0.0.1:18080":
        p.error("dedicated app port does not match loopback benchmark URL")

    def resources(project):
        redis = cmd(prefix + ["exec", "-T", "redis-gene", "redis-cli", "--user", "sequanom-ops", "INFO", "memory"])
        fields = dict(line.split(":", 1) for line in redis.splitlines() if ":" in line)
        stats = cmd(
            ["docker", "stats", "--no-stream", "--format", "{{json .}}", *cmd(prefix + ["ps", "-q"]).splitlines()])
        return dict(redis={k: fields[k] for k in
                           ("used_memory", "used_memory_rss", "used_memory_peak", "maxmemory", "maxmemory_policy")},
                    dbsize=int(
                        cmd(prefix + ["exec", "-T", "redis-gene", "redis-cli", "--user", "sequanom-ops", "DBSIZE"])),
                    dockerStats=[json.loads(line) for line in stats.splitlines()],
                    note="Post-operation snapshots, not peak per-request.")

    synth.sample_resources = real.sample_resources = mixed.resources = resources
    phases = a.phase or ["synthetic", "presence", "rep1", "rep2", "mixed", "panel"]
    save(a.out / "configuration.json",
         dict(authEnabled=True, authMode="local", redisACL=True, transport="loopback HTTP", roleSeparation=True,
              tokenAcquisitionExcluded=True,
              appImage=cmd(["docker", "image", "inspect", "sequanom:local", "--format", "{{.Id}}"]),
              redisImage=cmd(["docker", "image", "inspect", "sequanom-redis:local", "--format", "{{.Id}}"]),
              keycloakImage=cmd(
                  ["docker", "image", "inspect", "quay.io/keycloak/keycloak:26.8.4", "--format", "{{.Id}}"]),
              phases=phases, repeats=a.repeats))
    cat = a.synthetic / "catalog_26.tsv"
    control = a.out / "auth_control.fastq"
    with (a.synthetic / "mixed.fastq").open("rb") as f:
        control.write_bytes(b"".join(f.readline() for _ in range(4)))
    for route, path, role, status in [("/api/v1/variants/index", cat, "researcher", 403),
                                      ("/api/v1/variants/screen", control, None, 401)]:
        try:
            token = sequanom.client_credentials(a.auth / f"{role}.json") if role else None
            original(a.url, route, [path], timeout=30, token=token)
        except RuntimeError as e:
            assert str(e) == f"HTTP {status}", str(e)
        else:
            raise AssertionError("authentication control unexpectedly succeeded")
    save(a.out / "auth_control.json", dict(researcherIndex=403, anonymousScan=401))
    for phase in phases:
        print("PHASE", phase, flush=True)
        target = a.out / phase
        if phase == "synthetic":
            sys.argv = ["run_benchmark.py", "--tool", "seq", "--inputs", str(a.synthetic), "--report",
                        str(target / "report"), "--raw", str(target / "raw"), "--repeats", str(a.repeats), "--url",
                        a.url, "--project", a.project]
            synth.main()
        elif phase == "presence":
            sys.argv = ["run_presence.py", "--inputs", str(ROOT / "data/prepared/replicate1"), "--out", str(target),
                        "--url", a.url]
            runpy.run_path(str(Path(__file__).resolve().parent / "run_presence.py"), run_name="__main__")
        elif phase in ("rep1", "rep2"):
            rep = ROOT / "data/prepared" / ("replicate1" if phase == "rep1" else "replicate2")
            target.mkdir(exist_ok=False)
            truth = {r["variant_id"]: r for r in real.tsv(rep / "truth.tsv")}
            paths = {26: rep / "targets.tsv"} if phase == "rep1" else {26: rep / "targets.tsv",
                                                                       **{size: rep / f"catalog_{size}.tsv" for size in
                                                                          (1000, 10000, 100000)}}
            oracle_paths = {size: rep / (
                "coverage_q25.tsv" if phase == "rep1" else "oracle_100000.tsv" if size == 100000 else "oracle_10000.tsv")
                            for size in paths}
            manifest = {str(path.relative_to(ROOT)): real.manifest(path) for path in
                        set(paths.values()) | set(oracle_paths.values()) | {rep / "truth.tsv", rep / "tumor.fastq",
                                                                            rep / "normal.fastq"}}
            save(target / "input_manifest.json", manifest)
            runs = []
            builds = []
            summary = []
            for size, cat in paths.items():
                b, w = request(a.url, "/api/v1/variants/index", [cat], timeout=360)
                builds.append(dict(size=size, wallSeconds=w, response=b, resources=resources(a.project)))
                save(target / "builds.json", builds)
                print(phase, "build", size, round(w, 3), flush=True)
                oracle = {(r["role"], r["variant_id"]): r for r in real.tsv(oracle_paths[size])}
                ids = {r["variant_id"] for r in real.tsv(cat)}
                combined = []
                for role in ("tumor", "normal"):
                    scans = []
                    records = real.read_count(rep / f"{role}.fastq")
                    for repn in range(1, a.repeats + 1):
                        r, w = request(a.url, "/api/v1/variants/screen", [rep / f"{role}.fastq"], timeout=300)
                        assert r["readsProcessed"] == records and r["indexedTargets"] == size and r[
                            "databaseGeneration"] == b["databaseGeneration"]
                        ev, per = real.evaluate(r, ids, role, truth, oracle)
                        assert ev["oracleTargets"] == ev["oracleCountMatches"] == size, (
                            phase, size, role, ev["mismatches"][:5])
                        if repn == 1:
                            combined += per
                        row = dict(size=size, role=role, repeat=repn, wallSeconds=w, records=records,
                                   serverScanMs=r["scanMs"], **ev)
                        save(target / f"raw_{size}_{role}_{repn}.json", r)
                        runs.append(row)
                        scans.append(row)
                        save(target / "runs.json", runs)
                        print(phase, size, role, repn, round(w, 3), ev["oracleCountMatches"], flush=True)
                    med = statistics.median(r["wallSeconds"] for r in scans)
                    summary.append(
                        dict(size=size, role=role, records=records, medianSeconds=med, readsPerSecond=records / med,
                             resources=resources(a.project), **{k: scans[0][k] for k in (
                                "tp", "fp", "fn", "tn", "recall", "precision", "f1", "oracleCountMatches")}))
                save(target / f"metrics_{size}.json", real.confusion(combined))
                save(target / "summary.json", summary)
        elif phase == "mixed":
            mixed.run(a.mixed, ROOT / "data", target, a.url, a.project, a.repeats)
        elif phase == "panel":
            panel.run(ROOT / "data", ROOT / "data/reproduced/indel-panel-20261227", target, a.url)


if __name__ == "__main__":
    main()
