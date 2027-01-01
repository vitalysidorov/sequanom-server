#!/usr/bin/env python3
import argparse
import csv
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "client"))
from sequanom import request

EXPECTED = None


def tsv(path):
    with Path(path).open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f, delimiter="\t"))


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def manifest(path, count=None):
    p = Path(path)
    return dict(name=p.name, bytes=p.stat().st_size, sha256=sha(p), records=count)


def read_count(path):
    n = 0
    last = b""
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(4 << 20), b""):
            n += block.count(b"\n")
            last = block[-1:]
    assert n % 4 == 0 and last == b"\n", path
    return n // 4


def confusion(rows):
    assessed = [r for r in rows if r["assessable"]]
    tp = sum(r["truth"] == 1 and r["call"] for r in assessed)
    fp = sum(r["truth"] == 0 and r["call"] for r in assessed)
    fn = sum(r["truth"] == 1 and not r["call"] for r in assessed)
    tn = sum(r["truth"] == 0 and not r["call"] for r in assessed)
    return dict(tp=tp, fp=fp, fn=fn, tn=tn, assessed=len(assessed),
                unassessed=len(rows) - len(assessed), precision=tp / (tp + fp) if tp + fp else None,
                recall=tp / (tp + fn) if tp + fn else None,
                f1=2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None)


def evaluate(result, catalog, role, truth, oracle):
    evidence = {x["variantId"]: x for x in result["evidence"]}
    assert set(evidence) <= catalog
    per = []
    for vid in sorted(catalog.intersection(truth)):
        o = oracle.get((role, vid), {})
        v = evidence.get(vid, {})
        d = int(o["q25_depth"]) if "q25_depth" in o and o["q25_depth"] != "" else None
        per.append(dict(variantId=vid, truth=int(truth[vid][role]), coverageProxyPairs=d,
                        assessable=d is not None and d >= 10, call=v.get("status") == "ALT_EVIDENCE",
                        refReads=v.get("refReads", 0), altReads=v.get("altReads", 0),
                        ambiguousReads=v.get("ambiguousReads", 0), status=v.get("status", "UNOBSERVED")))
    comparisons = []
    for vid in sorted(catalog):
        o = oracle.get((role, vid))
        if o is None:
            continue
        v = evidence.get(vid, {})
        expected = tuple(int(o[k]) for k in ("q25_ref_reads", "q25_alt_reads", "q25_ambiguous_reads"))
        observed = tuple(v.get(k, 0) for k in ("refReads", "altReads", "ambiguousReads"))
        comparisons.append((vid, expected, observed))
    alg = dict(oracleTargets=len(comparisons), oracleCountMatches=sum(x[1] == x[2] for x in comparisons),
               oracleRef=sum(x[1][0] for x in comparisons), oracleAlt=sum(x[1][1] for x in comparisons),
               oracleAmbiguous=sum(x[1][2] for x in comparisons),
               observedRef=sum(x[2][0] for x in comparisons), observedAlt=sum(x[2][1] for x in comparisons),
               observedAmbiguous=sum(x[2][2] for x in comparisons),
               mismatches=[dict(variantId=x[0], expected=x[1], observed=x[2]) for x in comparisons if x[1] != x[2]])
    calls = {i for i, v in evidence.items() if v["status"] == "ALT_EVIDENCE"}
    return dict(**confusion(per), labeledTargets=len(per), unlabeledTargets=len(catalog - set(truth)),
                unlabeledAltEvidence=len(calls - set(truth)), totalAltEvidence=len(calls),
                observedTargets=len(evidence), **alg), per


def command(cmd):
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=25)
    if p.returncode:
        return dict(error=p.stderr[-1000:], command=cmd)
    return p.stdout.strip()


def sample_resources(project):
    prefix = ["docker", "compose", "-p", project, "-f", str(ROOT / "compose.yaml"), "-f",
              str(ROOT / "compose.benchmark.yaml")]
    redis = command(prefix + ["exec", "-T", "redis-gene", "redis-cli", "INFO", "memory"])
    dbsize = command(prefix + ["exec", "-T", "redis-gene", "redis-cli", "DBSIZE"])
    fields = {}
    if isinstance(redis, str):
        fields = dict(line.split(":", 1) for line in redis.splitlines() if ":" in line)
        fields = {k: fields.get(k) for k in (
        "used_memory", "used_memory_rss", "used_memory_peak", "maxmemory", "mem_fragmentation_ratio",
        "maxmemory_policy")}
    ids = command(prefix + ["ps", "-q"])
    stats = command(["docker", "stats", "--no-stream", "--format", "{{json .}}", *ids.splitlines()]) if isinstance(ids,
                                                                                                                   str) and ids else None
    return dict(redisMemory=fields or redis, redisDBSize=dbsize, dockerStats=stats,
                note="Point-in-time snapshots after operation; Redis used_memory_peak is process-lifetime peak, not per-request.")


def save(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
