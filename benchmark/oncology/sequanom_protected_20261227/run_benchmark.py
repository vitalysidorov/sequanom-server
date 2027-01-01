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

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "client"))
from sequanom import request
from run_real_validation import sample_resources
from run_comparison import load_mutscan_json
from generate import sha, rc


def save(path, doc):
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def rows(path):
    with path.open(newline="", encoding="ascii") as handle:
        return list(csv.DictReader(handle, delimiter="\t"))


def confusion(truth, calls):
    tp = sum(int(t["positive"]) and k in calls for k, t in truth.items())
    fp = sum(not int(t["positive"]) and k in calls for k, t in truth.items())
    fn = sum(int(t["positive"]) and k not in calls for k, t in truth.items())
    tn = sum(not int(t["positive"]) and k not in calls for k, t in truth.items())
    return dict(tp=tp, fp=fp, fn=fn, tn=tn,
                recall=tp / (tp + fn) if tp + fn else None,
                precision=tp / (tp + fp) if tp + fp else None,
                f1=2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None)


def evaluate(truth, calls):
    assert calls <= set(truth), "unexpected target IDs returned"
    return dict(**confusion(truth, calls),
                byType={kind: confusion({k: t for k, t in truth.items() if t["kind"] == kind}, calls)
                        for kind in ("SNV", "INS", "DEL")},
                fixedPanel=confusion(dict(list(truth.items())[:26]), calls))


def seq_scan(a, catalog, truth, size, rep, generation, manifest):
    result, elapsed = request(a.url, "/api/v1/variants/screen",
                              [a.inputs / "mixed.fastq"], timeout=a.timeout)
    raw = a.raw / f"sequanom_{size}_r{rep}.json"
    save(raw, result)
    assert result["databaseGeneration"] == generation
    assert result["indexedTargets"] == size
    assert result["readsProcessed"] == manifest["reads"]
    assert result["minBasePhred"] == 25 and result["minAltReads"] == 3
    assert result["bucketPrecheckEnabled"]
    obs = {x["variantId"]: x for x in result["evidence"]}
    assert len(obs) == len(result["evidence"])
    assert set(obs) <= set(truth)
    calls = {k for k, v in obs.items() if v["status"] == "ALT_EVIDENCE"}
    mismatches = []
    actual = [0, 0, 0]
    expected = [0, 0, 0]
    for k, t in truth.items():
        e = tuple(int(t[col]) for col in ("ref_reads", "alt_reads", "ambiguous_reads"))
        v = tuple(obs.get(k, {}).get(col, 0) for col in ("refReads", "altReads", "ambiguousReads"))
        if e != v:
            mismatches.append(dict(variantId=k, expected=e, observed=v))
        for i in range(3):
            expected[i] += e[i]
            actual[i] += v[i]
    counts = dict(oracleTargets=size, oracleCountMatches=size - len(mismatches),
                  oracleRef=expected[0], oracleAlt=expected[1], oracleAmbiguous=expected[2],
                  observedRef=actual[0], observedAlt=actual[1], observedAmbiguous=actual[2],
                  mismatches=mismatches)
    digest = hashlib.sha256(json.dumps(result["evidence"], sort_keys=True).encode()).hexdigest()
    return dict(tool="SequAnom", catalog=size, repeat=rep, ok=True, wallSeconds=elapsed,
                serverScanMs=result["scanMs"], readsProcessed=result["readsProcessed"],
                recordsPerSecond=result["readsProcessed"] / elapsed, evidenceHash=digest,
                rawJsonSha256=sha(raw), rawJsonBytes=raw.stat().st_size,
                generation=generation, scanParallelism=result["scanParallelism"],
                scanBatchSize=result["scanBatchSize"], redisBucketLookups=result["redisBucketLookups"],
                candidatePairs=result["candidatePairs"], **evaluate(truth, calls), **counts)


def contains_q25(read, pattern):
    seq, qual = read["seq"].upper(), read["qual"]
    for s in (pattern, rc(pattern)):
        pos = seq.find(s)
        while pos >= 0:
            if all(ord(c) - 33 >= 25 for c in qual[pos:pos + len(s)]) and len(seq) == len(qual):
                return True
            pos = seq.find(s, pos + 1)
    return False


def mutscan_run(a, catalog, truth, size, rep, manifest):
    work = a.raw / f"mutscan_{size}_r{rep}"
    work.mkdir()
    raw = work / "result.json"
    timing = work / "time.tsv"
    command = [str(a.mutscan), "-m", str(a.inputs / f"mutscan_{size}.csv"),
               "-1", str(a.inputs / "mixed.fastq"), "--json=" + str(raw),
               "--html=", "--simplified=off", "-t", str(a.threads), "-S", "3"]
    start = time.perf_counter()
    launcher = ["bash", "-c", 'ulimit -v "$1"; shift; exec "$@"', "mutscan-limit",
                str(a.limit_kib), "timeout", "--kill-after=5s", str(a.timeout) + "s",
                "/usr/bin/time", "-f", "%M\\t%U\\t%S", "-o", str(timing)]
    row = dict(tool="MutScan", catalog=size, repeat=rep, requestedThreads=a.threads,
               command=[a.mutscan.name, "-m", f"mutscan_{size}.csv", "-1", "mixed.fastq", "--json=result.json",
                        *command[6:]], virtualMemoryLimitKiB=a.limit_kib,
               timeoutSeconds=a.timeout)
    with (work / "stdout.txt").open("wb") as out, (work / "stderr.txt").open("wb") as err:
        proc = subprocess.run([*launcher, *command], cwd=work, stdout=out, stderr=err)
    elapsed = time.perf_counter() - start
    row.update(ok=False, wallSeconds=elapsed, exitCode=proc.returncode)
    if timing.exists():
        lines = timing.read_text(errors="replace").strip().splitlines()
        fields = lines[-1].split() if lines else []
        if len(fields) == 3:
            try:
                row.update(maxRSSKiB=int(fields[0]), userCPUSeconds=float(fields[1]),
                           systemCPUSeconds=float(fields[2]))
            except ValueError:
                pass
    if proc.returncode:
        row.update(censoredTimeout=proc.returncode in (124, 137),
                   error=(work / "stderr.txt").read_text(errors="replace")[-2000:]
                   .replace(str(a.inputs), "$INPUTS").replace(str(work), "$RAW"))
        return row
    doc, repaired = load_mutscan_json(raw)
    assert doc["version"] == "1.14.1", "unexpected MutScan version"
    hits = doc["mutations"]
    assert set(hits) <= set(catalog)
    strict_counts = {}
    counts = {}
    for k, v in hits.items():
        t = catalog[k]
        assert "".join(v["ref"]) == t["alt_context"], f"catalog read error for {k}"
        rds = v["reads"]
        counts[k] = len(rds)
        assert counts[k] >= 3
        strict_counts[k] = sum(contains_q25(r, t["alt_context"]) and
                               not contains_q25(r, t["ref_context"]) for r in rds)
    native = set(counts)
    strict = {k for k, n in strict_counts.items() if n >= 3}
    save(a.report / f"mutscan_counts_{size}_r{rep}.json", dict(native=counts, strictFullContextQ25=strict_counts))
    row.update(ok=True, version=doc["version"], rawJsonSha256=sha(raw),
               rawJsonBytes=raw.stat().st_size, rawJsonEscapingRepaired=repaired,
               records=manifest["reads"], recordsPerSecond=manifest["reads"] / elapsed,
               nativeAt3=evaluate(truth, native), strictFullContextQ25At3=evaluate(truth, strict),
               returnedStrictAltTotal=sum(strict_counts.values()))
    return row


def summarize(bench_rows, sizes, tool):
    summary = []
    for size in sizes:
        measured = [r for r in bench_rows if r["catalog"] == size]
        g = [r for r in measured if r["ok"]]
        if not g:
            summary.append(dict(tool=tool, catalog=size, repeats=0,
                                attempts=len(measured), errors=[r.get("error") for r in measured]))
            continue
        r = g[0]
        if tool == "SequAnom":
            assert len({x["evidenceHash"] for x in g}) == 1, "nonreproducible evidence"
            quality = {k: r[k] for k in ("tp", "fp", "fn", "tn", "recall", "precision",
                                         "f1", "byType", "fixedPanel", "oracleTargets", "oracleCountMatches",
                                         "oracleRef", "oracleAlt", "oracleAmbiguous", "observedRef",
                                         "observedAlt", "observedAmbiguous")}
        else:
            assert all(x["nativeAt3"] == r["nativeAt3"] for x in g), "nonreproducible accuracy"
            quality = dict(**r["nativeAt3"], strictFullContextQ25At3=r["strictFullContextQ25At3"],
                           maxRSSKiB=max((x.get("maxRSSKiB", 0) for x in g), default=None))
        median = statistics.median(x["wallSeconds"] for x in g)
        records = r.get("readsProcessed", r.get("records"))
        summary.append(dict(tool=tool, catalog=size, repeats=len(g), attempts=len(measured),
                            records=records, medianWallSeconds=median,
                            wallSecondsAll=[x["wallSeconds"] for x in g],
                            recordsPerSecond=records / median, **quality))
    return summary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tool", choices=("seq", "mutscan"), required=True)
    p.add_argument("--inputs", type=Path, required=True)
    p.add_argument("--report", type=Path, required=True)
    p.add_argument("--raw", type=Path, required=True)
    p.add_argument("--size", type=int, action="append")
    p.add_argument("--repeats", type=int, default=2)
    p.add_argument("--url", default="http://127.0.0.1:18084")
    p.add_argument("--project", default="sequanom-bench-indels-20261227")
    p.add_argument("--mutscan", type=Path)
    p.add_argument("--threads", type=int, default=4)
    p.add_argument("--timeout", type=int, default=120)
    p.add_argument("--limit-kib", type=int, default=3500000)
    a = p.parse_args()
    a.inputs = a.inputs.resolve()
    a.report = a.report.resolve()
    a.raw = a.raw.resolve()
    if a.mutscan is not None:
        a.mutscan = a.mutscan.resolve()
    if a.tool == "mutscan" and not a.mutscan:
        p.error("--mutscan is required with --tool mutscan")
    if a.repeats < 1:
        p.error("--repeats must be positive")
    a.report.mkdir(parents=True, exist_ok=True)
    a.raw.mkdir(parents=True, exist_ok=False)
    m = json.loads((a.inputs / "manifest.json").read_text())
    for name, info in m["files"].items():
        path = a.inputs / name
        assert path.stat().st_size == info["bytes"] and sha(path) == info["sha256"], name
    sizes = a.size or m["catalogSizes"]
    assert set(sizes) <= set(m["catalogSizes"])
    save(a.report / "input_manifest.json", m)
    truth_all = {t["variant_id"]: t for t in rows(a.inputs / "truth.tsv")}
    scans, builds = [], []
    tool = "SequAnom" if a.tool == "seq" else "MutScan"
    if a.tool == "seq":
        save(a.report / "initial_resources.json", sample_resources(a.project))
    else:
        save(a.report / "mutscan_identity.json", dict(binarySha256=sha(a.mutscan),
                                                      expectedVersion="1.14.1", threads=a.threads,
                                                      virtualMemoryLimitKiB=a.limit_kib, timeoutSeconds=a.timeout))

    def persist():
        save(a.report / f"{a.tool}_runs.json", scans)
        save(a.report / f"{a.tool}_summary.json", summarize(scans, sizes, tool))

    for size in sizes:
        cat_file = a.inputs / f"catalog_{size}.tsv"
        catalog = {t["variant_id"]: t for t in rows(cat_file)}
        truth = {k: truth_all[k] for k in catalog}
        assert len(truth) == size and sum(int(t["positive"]) for t in truth.values()) == 13
        if a.tool == "seq":
            b, wall = request(a.url, "/api/v1/variants/index", [cat_file], timeout=a.timeout)
            assert b["targets"] == size and b["k"] == 31
            b.update(catalog=size, clientWallSeconds=wall, resourcesAfterBuild=sample_resources(a.project))
            builds.append(b)
            save(a.report / "builds.json", builds)
            print("BUILD", size, round(wall, 3), flush=True)
            gen = b["databaseGeneration"]
            warm = seq_scan(a, catalog, truth, size, 0, gen, m)
            save(a.report / f"warmup_{size}.json", warm)
        for rep in range(1, a.repeats + 1):
            if a.tool == "seq":
                row = seq_scan(a, catalog, truth, size, rep, gen, m)
                row["resourcesAfterScan"] = sample_resources(a.project)
            else:
                row = mutscan_run(a, catalog, truth, size, rep, m)
            scans.append(row)
            persist()
            metric = row.get("nativeAt3", row)
            print("SCAN", tool, size, rep, row["ok"], round(row["wallSeconds"], 3),
                  *(metric.get(k) for k in ("tp", "fp", "fn", "tn", "f1")),
                  row.get("oracleCountMatches", ""), flush=True)
            if not row["ok"]:
                break
    persist()


if __name__ == "__main__":
    main()
