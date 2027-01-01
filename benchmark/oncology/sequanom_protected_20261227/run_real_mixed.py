#!/usr/bin/env python3
import argparse
import collections
import csv
import gzip
import hashlib
import json
import pathlib
import sys
import subprocess
import statistics
import tarfile
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "client"))
from sequanom import request

SOURCE = "https://ftp-trace.ncbi.nlm.nih.gov/ReferenceSamples/seqc/Somatic_Mutation_WG/release/v1.2.1/high-confidence_sINDEL_in_HC_regions_v1.2.1.vcf.gz"
TRUTH_SHA = "db7dc8be2ec04bab830ff1411146c7d538c217ff684e874b85d98a3dbbda91cf"
CHROMS = ("chr17", "chr19", "chr22")
FIELDS = ("variant_id", "ref_context", "alt_context", "variant_offset")
TRANS = bytes.maketrans(b"ACGT", b"TGCA")
FLANK = 15


def rev(s):
    return s.translate(TRANS)[::-1]


def sha(p):
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_tsv(p):
    with p.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f, delimiter="\t"))


def write_tsv(p, fields, rows):
    with p.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore", delimiter="\t", lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def save(p, data):
    p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def variant_patterns(row):
    r, a = (row[k].encode() for k in ("ref_context", "alt_context"))
    offset = int(row["variant_offset"])
    suffix = 0
    for rb, ab in zip(r[offset:][::-1], a[offset:][::-1]):
        if rb != ab:
            break
        suffix += 1
    rl, al = len(r) - offset - suffix, len(a) - offset - suffix
    assert min(rl, al) >= 0
    if rl == al == 1:
        return r[offset - 15:offset + 16], a[offset - 15:offset + 16]
    assert (rl == 0 or al == 0 or rl == al) and 1 <= max(rl, al) <= 50
    result = []
    for allele, other, length in ((r, a, rl), (a, r, al)):
        if length:
            options = [allele[offset - 15:offset + length + 15]]
        else:
            options = [allele[offset - 15:offset + 16], allele[offset - 16:offset + 15]]
        motif = next((m for m in options if len(m) >= 31 and m not in other and rev(m) not in other), None)
        if motif is None:
            return None
        result.append(motif)
    return tuple(result)


def normalize(chrom, pos, ref, alt, seq):
    if not ref or not alt or set(ref + alt) - set("ACGT") or ref == alt:
        return None
    if seq[pos - 1:pos - 1 + len(ref)] != ref:
        return None
    prefix = 0
    for x, y in zip(ref, alt):
        if x != y:
            break
        prefix += 1
    start = pos - 1 + prefix
    r, a = ref[prefix:], alt[prefix:]
    while r and a and r[-1] == a[-1]:
        r, a = r[:-1], a[:-1]
    if bool(r) == bool(a) or max(len(r), len(a)) > 50:
        return None
    left, right = seq[start - 30:start], seq[start + len(r):start + len(r) + 30]
    if len(left) != 30 or len(right) != 30 or set(left + right) - set("ACGT"):
        return None
    row = dict(variant_id=f"{chrom}:{pos}:{ref}>{alt}", ref_context=left + r + right,
               alt_context=left + a + right, variant_offset=30, kind="DEL" if r else "INS")
    return row if variant_patterns(row) else None


def vcf_rows(p):
    with gzip.open(p, "rt", encoding="utf-8") as f:
        for line in f:
            if line.startswith("#"):
                continue
            c, pos, ident, r, a, _ = line.split("\t", 5)
            yield "chr" + c.removeprefix("chr"), int(pos), ident, r, a


def prepare(out, data):
    out.mkdir(parents=True, exist_ok=True)
    truthfile = out / "truth_indel.vcf.gz"
    if not truthfile.exists():
        with urllib.request.urlopen(SOURCE, timeout=60) as response:
            truthfile.write_bytes(response.read())
    assert sha(truthfile) == TRUTH_SHA, "SEQC2 indel VCF changed"
    source = data / "sources"
    rep = data / "prepared" / "replicate2"
    manifest = json.loads((data / "manifest.json").read_text())["files"]
    inputs = [source / f"{c}.fa.gz" for c in CHROMS] + [
        source / "clinvar_20261208.vcf.gz", source / "AmpliSeqValidation.tar.gz",
        rep / "catalog_100000.tsv", rep / "truth.tsv", rep / "tumor.fastq", rep / "normal.fastq",
        rep / "tumor_R1.fastq.gz", rep / "tumor_R2.fastq.gz", rep / "normal_R1.fastq.gz", rep / "normal_R2.fastq.gz"]
    checks = {}
    for p in inputs:
        name = str(p.relative_to(data)).replace("\\", "/")
        actual = dict(bytes=p.stat().st_size, sha256=sha(p))
        expected = manifest[name]
        assert actual["sha256"] == expected["sha256"] and actual["bytes"] == expected["bytes"], name
        checks[name] = actual
    checks["truth_indel.vcf.gz"] = dict(sha256=TRUTH_SHA, bytes=truthfile.stat().st_size, url=SOURCE)
    save(out / "inputs.json", checks)

    refs = {}
    for c in CHROMS:
        with gzip.open(source / f"{c}.fa.gz", "rt") as f:
            refs[c] = "".join(line.strip() for line in f if not line.startswith(">")).upper()
    indels = {"INS": [], "DEL": []}
    truth_keys = set()
    seen = set()
    selection = collections.Counter()
    indel_truth_labels = []
    for c, pos, source_id, r, a in vcf_rows(truthfile):
        if c not in refs:
            continue
        selection["SEQC2_total_three_chromosomes"] += 1
        row = normalize(c, pos, r, a, refs[c])
        if row is None:
            selection["SEQC2_not_indexable"] += 1
            continue
        vid = row["variant_id"]
        if vid in seen:
            continue
        seen.add(vid)
        truth_keys.add((c, pos, r, a))
        indels[row["kind"]].append(dict(row, source="SEQC2 high-confidence somatic indel", source_id=source_id))
        indel_truth_labels.append(dict(variant_id=vid, tumor=1, normal=0, kind=row["kind"], source="SEQC2 v1.2.1"))
        selection["SEQC2_indexable_" + row["kind"]] += 1

    with tarfile.open(source / "AmpliSeqValidation.tar.gz", "r:gz") as archive:
        raw = archive.extractfile("AmpliSeq.INDEL.ValidationAnnotation.tsv").read().decode()
    orthogonal = []
    for row in csv.DictReader(raw.splitlines(), delimiter="\t"):
        key = (row["CHROM"], int(row["POS"]), row["REF"], row["ALT"])
        if key in truth_keys and row["VALIDATED"].startswith("YES"):
            orthogonal.append(dict(variant_id=f"{key[0]}:{key[1]}:{key[2]}>{key[3]}",
                                   validation=row["VALIDATED"], tumorAlt=row["TumorVDP"],
                                   tumorDepth=row["TumorDP"], normalAlt=row["NormalVDP"], normalDepth=row["NormalDP"]))
    save(out / "orthogonal_indels.json", orthogonal)

    pool = {"INS": [], "DEL": []}
    for c, pos, source_id, r, a in vcf_rows(source / "clinvar_20261208.vcf.gz"):
        if c not in refs or len(r) == len(a) or "," in a:
            continue
        selection["ClinVar_candidate"] += 1
        row = normalize(c, pos, r, a, refs[c])
        if row is None:
            selection["ClinVar_not_indexable"] += 1
            continue
        if row["variant_id"] in seen:
            continue
        seen.add(row["variant_id"])
        pool[row["kind"]].append(dict(row, source="ClinVar archived 2026-12-08", source_id=source_id))
        selection["ClinVar_indexable_" + row["kind"]] += 1
    for kind in indels:
        indels[kind].sort(key=lambda row: row["variant_id"])
        pool[kind].sort(key=lambda row: hashlib.sha256(("sequanom-indels-v1:" + row["variant_id"]).encode()).digest())
        indels[kind].extend(pool[kind])
        assert len(indels[kind]) >= 2500, (kind, len(indels[kind]))

    snvs = read_tsv(rep / "catalog_100000.tsv")
    snvlabels = [dict(variant_id=r["variant_id"], tumor=r["tumor"], normal=r["normal"],
                      kind="SNV", source="SEQC2 orthogonal SNV panel") for r in read_tsv(rep / "truth.tsv")]
    for r in snvs:
        r.update(kind="SNV", source="Existing pinned nested SNV catalog", source_id=r["variant_id"])
    for size, sn, each in ((1000, 500, 250), (10000, 5000, 2500), (100000, 95000, 2500)):
        rows = snvs[:sn] + indels["INS"][:each] + indels["DEL"][:each]
        assert len(rows) == size and len({r["variant_id"] for r in rows}) == size
        write_tsv(out / f"catalog_{size}.tsv", FIELDS, rows)
        write_tsv(out / f"provenance_{size}.tsv", ("variant_id", "kind", "source", "source_id"), rows)
    write_tsv(out / "labels.tsv", ("variant_id", "tumor", "normal", "kind", "source"), snvlabels + indel_truth_labels)
    save(out / "catalog_selection.json", dict(selection=selection, orthogonal=orthogonal,
                                              counts={"1000": {"SNV": 500, "INS": 250, "DEL": 250},
                                                      "10000": {"SNV": 5000, "INS": 2500, "DEL": 2500},
                                                      "100000": {"SNV": 95000, "INS": 2500, "DEL": 2500}},
                                              hashes={p.name: sha(p) for p in out.glob("*.tsv")}))
    print("Selected labeled indels:", len(indel_truth_labels), "orthogonally validated:", len(orthogonal), flush=True)


def oracle(out, data):
    rep = data / "prepared" / "replicate2"
    targets = read_tsv(out / "catalog_100000.tsv")
    lookup = collections.defaultdict(list)
    for row in targets:
        patterns = variant_patterns(row)
        assert patterns is not None, row["variant_id"]
        for bit, m in enumerate(patterns, 1):
            for motif in {m, rev(m)}:
                lookup[motif[:31]].append((row["variant_id"], bit, motif))

    def records(path):
        with gzip.open(path, "rb") as f:
            while f.readline():
                s = f.readline().strip().upper()
                f.readline()
                q = f.readline().strip()
                assert len(s) == len(q)
                yield s, q

    def match(rec):
        s, q = rec
        hits = {}
        for i in range(len(s) - 30):
            for vid, bit, motif in lookup.get(s[i:i + 31], ()):
                if s.startswith(motif, i) and min(q[i:i + len(motif)]) >= 58:
                    hits[vid] = hits.get(vid, 0) | bit
        return hits

    rows = []
    for role in ("tumor", "normal"):
        counts = collections.defaultdict(collections.Counter)
        n = 0
        start = time.monotonic()
        for a, b in zip(records(rep / f"{role}_R1.fastq.gz"), records(rep / f"{role}_R2.fastq.gz")):
            n += 1
            a, b = match(a), match(b)
            for vid in a.keys() | b.keys():
                c = counts[vid]
                x, y = a.get(vid, 0), b.get(vid, 0)
                for hit in (x, y):
                    if hit:
                        c[hit] += 1
                pair = (x if x != 3 else 0) | (y if y != 3 else 0)
                if pair in (1, 2):
                    c[4] += 1
            if n % 100000 == 0:
                print(role, n, round(time.monotonic() - start, 1), flush=True)
        assert n == 250000
        for row in targets:
            vid = row["variant_id"]
            c = counts[vid]
            rows.append(dict(role=role, variant_id=vid, ref=c[1], alt=c[2], ambiguous=c[3], depth_pairs=c[4]))
    write_tsv(out / "oracle.tsv", ("role", "variant_id", "ref", "alt", "ambiguous", "depth_pairs"), rows)


def metrics(rows):
    a = [r for r in rows if r["assessable"]]
    tp = sum(r["label"] == 1 and r["call"] for r in a)
    fp = sum(r["label"] == 0 and r["call"] for r in a)
    fn = sum(r["label"] == 1 and not r["call"] for r in a)
    tn = sum(r["label"] == 0 and not r["call"] for r in a)
    return dict(TP=tp, FP=fp, FN=fn, TN=tn, unassessed=len(rows) - len(a),
                recall=tp / (tp + fn) if tp + fn else None, precision=tp / (tp + fp) if tp + fp else None,
                f1=2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None)


def resources(project):
    if not project:
        return None
    compose = ["docker", "compose", "-p", project, "-f", str(ROOT / "compose.yaml"), "-f",
               str(ROOT / "compose.benchmark.yaml")]

    def cmd(args):
        return subprocess.check_output(args, text=True, timeout=30).strip()

    info = cmd(compose + ["exec", "-T", "redis-gene", "redis-cli", "INFO", "memory"])
    parsed = dict(line.split(":", 1) for line in info.splitlines() if ":" in line)
    stats = cmd(["docker", "stats", "--no-stream", "--format", "{{json .}}", *cmd(compose + ["ps", "-q"]).splitlines()])
    return dict(redis={k: parsed[k] for k in
                       ("used_memory", "used_memory_rss", "used_memory_peak", "maxmemory", "maxmemory_policy")},
                dbsize=int(cmd(compose + ["exec", "-T", "redis-gene", "redis-cli", "DBSIZE"])),
                dockerStats=[json.loads(line) for line in stats.splitlines()],
                note="Point-in-time snapshots; lifetime Redis peak, not per-request peak.")


def run(out, data, result, url, project, repeats):
    result.mkdir(parents=True, exist_ok=False)
    rep = data / "prepared" / "replicate2"
    labels = {r["variant_id"]: r for r in read_tsv(out / "labels.tsv")}
    expected = {(r["role"], r["variant_id"]): tuple(int(r[k]) for k in ("ref", "alt", "ambiguous", "depth_pairs"))
                for r in read_tsv(out / "oracle.tsv")}
    summaries = []
    timing = []
    for size in (1000, 10000, 100000):
        catalog = out / f"catalog_{size}.tsv"
        kinds = {r["variant_id"]: r["kind"] for r in read_tsv(out / f"provenance_{size}.tsv")}
        built, wall = request(url, "/api/v1/variants/index", [catalog], timeout=300)
        resource_build = resources(project)
        save(result / f"build_{size}.json", dict(built, clientWallSeconds=wall, resources=resource_build))
        assert built["targets"] == size
        by_kind = collections.defaultdict(list)
        counts_by_kind = collections.defaultdict(lambda: [0, 0, 0, 0, 0])
        for role in ("tumor", "normal"):
            times = []
            for repeat in range(1, repeats + 1):
                r, wall = request(url, "/api/v1/variants/screen", [rep / f"{role}.fastq"], timeout=300)
                times.append(wall)
                save(result / f"raw_{size}_{role}_{repeat}.json", dict(r, clientWallSeconds=wall))
                assert r["readsProcessed"] == 500000 and r["indexedTargets"] == size and r["databaseGeneration"] == \
                       built["databaseGeneration"]
                observed = {v["variantId"]: tuple(v[k] for k in ("refReads", "altReads", "ambiguousReads")) for v in
                            r["evidence"]}
                assert set(observed) <= kinds.keys()
                mismatches = []
                for vid, kind in kinds.items():
                    ref, alt, amb, depth = expected[(role, vid)]
                    actual = observed.get(vid, (0, 0, 0))
                    row = counts_by_kind[(role, kind)]
                    if repeat == 1:
                        row[0] += 1
                        row[1] += int(actual == (ref, alt, amb))
                        for i, x in enumerate(actual, 2):
                            row[i] += x
                    if actual != (ref, alt, amb):
                        mismatches.append(dict(id=vid, expected=(ref, alt, amb), observed=actual))
                    if repeat == 1 and vid in labels:
                        by_kind[kind].append(dict(id=vid, role=role, label=int(labels[vid][role]),
                                                  assessable=depth >= 10, depth_pairs=depth, call=actual[1] >= 3))
                save(result / f"oracle_{size}_{role}_{repeat}.json",
                     dict(targets=size, matches=size - len(mismatches), mismatches=mismatches))
                assert not mismatches, mismatches[:10]
                print(size, role, "repeat", repeat, "seconds", round(wall, 3), "oracle", size, flush=True)
            timing.append(dict(size=size, role=role, scanSeconds=times, medianSeconds=statistics.median(times),
                               medianReadsPerSecond=500000 / statistics.median(times), resources=resources(project)))
        for (role, kind), c in counts_by_kind.items():
            summaries.append(dict(size=size, role=role, kind=kind, targets=c[0], oracleMatches=c[1],
                                  ref=c[2], alt=c[3], ambiguous=c[4]))
        all_rows = [r for vals in by_kind.values() for r in vals]
        save(result / f"metrics_{size}.json",
             dict(all=metrics(all_rows), classes={k: metrics(v) for k, v in by_kind.items()},
                  controls=by_kind))
    save(result / "oracle_summary.json", summaries)
    save(result / "timings.json", timing)
    save(result / "selection.json", json.loads((out / "catalog_selection.json").read_text()))
    save(result / "input_manifest.json", json.loads((out / "inputs.json").read_text()))
    save(result / "oracle_sha256.json", dict(sha256=sha(out / "oracle.tsv"), bytes=(out / "oracle.tsv").stat().st_size))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=("prepare", "oracle", "run"))
    p.add_argument("--data", type=pathlib.Path, default=ROOT / "data")
    p.add_argument("--inputs", type=pathlib.Path, required=True)
    p.add_argument("--out", type=pathlib.Path)
    p.add_argument("--url", default="http://127.0.0.1:18080")
    p.add_argument("--project")
    p.add_argument("--repeats", type=int, default=2)
    a = p.parse_args()
    if a.action == "prepare":
        prepare(a.inputs, a.data)
    elif a.action == "oracle":
        oracle(a.inputs, a.data)
    else:
        if a.out is None:
            p.error("--out is required with run")
        run(a.inputs, a.data, a.out, a.url, a.project, a.repeats)


if __name__ == "__main__":
    main()
