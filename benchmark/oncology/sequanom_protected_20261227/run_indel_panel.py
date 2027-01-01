#!/usr/bin/env python3
import argparse
import collections
import csv
import gzip
import hashlib
import json
import pathlib
import subprocess
import sys
import tarfile
import time
import urllib.request

from run_real_mixed import (ROOT, FIELDS, TRUTH_SHA, normalize, variant_patterns, vcf_rows,
                            write_tsv, read_tsv, sha, save, rev, request, metrics)
from run_comparison import load_mutscan_json


def prepare(data, mixed_inputs, out):
    out.mkdir(parents=True, exist_ok=True)
    truthfile = mixed_inputs / "truth_indel.vcf.gz"
    assert sha(truthfile) == TRUTH_SHA
    truth_keys = {(c, pos, r, a) for c, pos, _, r, a in vcf_rows(truthfile)}
    with tarfile.open(data / "sources" / "AmpliSeqValidation.tar.gz") as arc:
        records = list(
            csv.DictReader(arc.extractfile("AmpliSeq.INDEL.ValidationAnnotation.tsv").read().decode().splitlines(),
                           delimiter="\t"))
    catalog = []
    labels = []
    provenance = []
    rejected = []
    for row in records:
        c, pos, r, a = row["CHROM"], int(row["POS"]), row["REF"], row["ALT"]
        vid = f"{c}:{pos}:{r}>{a}"
        if "YES" not in row["VALIDATED"].split(",") or (c, pos, r, a) not in truth_keys:
            rejected.append(dict(id=vid, reason="not independently validated and high-confidence"))
            continue
        tdp, ndp = int(row["TumorDP"]), int(row["NormalDP"])
        tv, nv = int(row["TumorVDP"]), int(row["NormalVDP"])
        if min(tdp, ndp) < 100 or tv / tdp < .1 or nv / ndp > .005:
            rejected.append(dict(id=vid, reason="predefined validation depth/VAF criteria"))
            continue
        start = pos - 31
        end = pos - 1 + len(r) + 30
        url = f"https://api.genome.ucsc.edu/getData/sequence?genome=hg38;chrom={c};start={start};end={end}"
        fn = out / f"{c}_{pos}.json"
        if not fn.exists():
            for n in range(3):
                try:
                    with urllib.request.urlopen(url, timeout=30) as f:
                        fn.write_bytes(f.read())
                    break
                except OSError:
                    if n == 2:
                        raise
                    time.sleep(2 ** n)
        raw = json.loads(fn.read_text())
        seq = raw["dna"].upper()
        assert len(seq) == end - start and raw["genome"] == "hg38" and raw["chrom"] == c
        target = normalize(c, 31, r, a, seq)
        if target is None:
            rejected.append(dict(id=vid, reason="no distinguishable validated context"))
            continue
        target["variant_id"] = vid
        catalog.append(target)
        labels.append(dict(variant_id=vid, kind=target["kind"], tumor=1, normal=0, validation=row["VALIDATED"],
                           tumorAlt=tv, tumorDepth=tdp, normalAlt=nv, normalDepth=ndp))
        provenance.append(dict(id=vid, url=url, assembly="GRCh38/hg38", start=start, end=end,
                               responseSha256=sha(fn), sequenceSha256=hashlib.sha256(seq.encode()).hexdigest()))
        print("validated reference", vid, flush=True)
    assert catalog
    write_tsv(out / "panel.tsv", FIELDS, catalog)
    write_tsv(out / "panel_labels.tsv", tuple(labels[0]), labels)
    save(out / "panel_manifest.json", dict(rejected=rejected, provenance=provenance,
                                           truthVcfSha256=TRUTH_SHA, catalogSha256=sha(out / "panel.tsv"),
                                           labelsSha256=sha(out / "panel_labels.tsv"),
                                           method="Only AmpliSeq YES and SEQC2 high-confidence keys, tumor VAF>=0.1 normal<=0.005, both depth>=100."))
    print("panel", len(catalog), "targets", flush=True)


def oracle(data, inputs):
    catalog = read_tsv(inputs / "panel.tsv")
    patterns = {}
    for row in catalog:
        patterns[row["variant_id"]] = [(m, rev(m)) for m in variant_patterns(row)]

    def records(path):
        with gzip.open(path, "rb") as f:
            while f.readline():
                s = f.readline().strip().upper()
                f.readline()
                q = f.readline().strip()
                yield s, q

    def qmatch(s, q, pat):
        for motif in set(pat):
            i = s.find(motif)
            while i >= 0:
                if min(q[i:i + len(motif)]) >= 58:
                    return True
                i = s.find(motif, i + 1)
        return False

    rows = []
    for rep in ("replicate1", "replicate2"):
        for role in ("tumor", "normal"):
            counts = collections.defaultdict(collections.Counter)
            d = data / "prepared" / rep
            n = 0
            for a, b in zip(records(d / f"{role}_R1.fastq.gz"), records(d / f"{role}_R2.fastq.gz")):
                n += 1
                for vid, pats in patterns.items():
                    x = sum(bit for bit, p in enumerate(pats, 1) if qmatch(*a, p))
                    y = sum(bit for bit, p in enumerate(pats, 1) if qmatch(*b, p))
                    for hit in (x, y):
                        if hit:
                            counts[vid][hit] += 1
                    pair = (x if x != 3 else 0) | (y if y != 3 else 0)
                    if pair in (1, 2):
                        counts[vid][4] += 1
            assert n == (100000 if rep == "replicate1" else 250000)
            for vid, c in ((vid, counts[vid]) for vid in patterns):
                rows.append(
                    dict(rep=rep, role=role, variant_id=vid, ref=c[1], alt=c[2], ambiguous=c[3], depth_pairs=c[4]))
            print(rep, role, n, "pairs", flush=True)
    write_tsv(inputs / "panel_oracle.tsv", tuple(rows[0]), rows)


def run(data, inputs, out, url):
    out.mkdir(parents=True, exist_ok=False)
    labels = {r["variant_id"]: r for r in read_tsv(inputs / "panel_labels.tsv")}
    expected = {
        (r["rep"], r["role"], r["variant_id"]): tuple(int(r[k]) for k in ("ref", "alt", "ambiguous", "depth_pairs"))
        for r in read_tsv(inputs / "panel_oracle.tsv")}
    built, wall = request(url, "/api/v1/variants/index", [inputs / "panel.tsv"])
    save(out / "build.json", dict(built, clientWallSeconds=wall))
    all_rows = []
    for rep in ("replicate1", "replicate2"):
        for role in ("tumor", "normal"):
            response, wall = request(url, "/api/v1/variants/screen", [data / "prepared" / rep / f"{role}.fastq"])
            save(out / f"{rep}_{role}.json", dict(response, clientWallSeconds=wall))
            assert response["databaseGeneration"] == built["databaseGeneration"]
            assert response["readsProcessed"] == (200000 if rep == "replicate1" else 500000)
            actual = {r["variantId"]: tuple(r[k] for k in ("refReads", "altReads", "ambiguousReads")) for r in
                      response["evidence"]}
            assert set(actual) <= labels.keys()
            for vid, label in labels.items():
                ref, alt, amb, depth = expected[(rep, role, vid)]
                actual_counts = actual.get(vid, (0, 0, 0))
                assert (ref, alt, amb) == actual_counts, (rep, role, vid, actual_counts, (ref, alt, amb))
                all_rows.append(dict(rep=rep, role=role, id=vid, kind=label["kind"], label=int(label[role]),
                                     assessable=depth >= 10, depth_pairs=depth, call=alt >= 3, ref=ref, alt=alt,
                                     ambiguous=amb))
    report = dict(countTuples=len(all_rows), allOracleEqual=True,
                  selection=json.loads((inputs / "panel_manifest.json").read_text()), rows=all_rows,
                  summary={rep: dict(total=metrics([r for r in all_rows if r["rep"] == rep]),
                                     byType={
                                         kind: metrics([r for r in all_rows if r["rep"] == rep and r["kind"] == kind])
                                         for kind in ("INS", "DEL")}) for rep in ("replicate1", "replicate2")},
                  oracleSha256=sha(inputs / "panel_oracle.tsv"))
    save(out / "panel_summary.json", report)


def compare_mutscan(data, inputs, out, mutscan):
    out.mkdir(parents=True, exist_ok=False)
    catalog = read_tsv(inputs / "panel.tsv")
    labels = {r["variant_id"]: r for r in read_tsv(inputs / "panel_labels.tsv")}
    expected = {
        (r["rep"], r["role"], r["variant_id"]): tuple(int(r[k]) for k in ("ref", "alt", "ambiguous", "depth_pairs"))
        for r in read_tsv(inputs / "panel_oracle.tsv")}
    csvpath = out / "panel_mutscan.csv"
    with csvpath.open("w", newline="", encoding="ascii") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(("#name", "left_seq", "mutation_seq", "right_seq", "chromosome"))
        for row in catalog:
            ref, alt, offset = row["ref_context"], row["alt_context"], int(row["variant_offset"])
            suffix = 0
            for r, a in zip(ref[offset:][::-1], alt[offset:][::-1]):
                if r != a:
                    break
                suffix += 1
            right = alt[len(alt) - suffix:]
            writer.writerow((row["variant_id"], alt[:offset], alt[offset:len(alt) - suffix], right,
                             row["variant_id"].split(":")[0]))
    runs = []
    for rep in ("replicate1", "replicate2"):
        for role in ("tumor", "normal"):
            dest = out / (rep + "_" + role)
            dest.mkdir()
            result = dest / "results.json"
            timing = dest / "time.tsv"
            sample = data / "prepared" / rep / f"{role}.fastq"
            command = ["bash", "-c", 'ulimit -v "$1"; shift; exec "$@"', "mutscan-limit", "3500000",
                       "timeout", "--kill-after=5s", "120s", "/usr/bin/time", "-f", "%M\t%U\t%S", "-o", str(timing),
                       str(mutscan), "-m", str(csvpath), "-1", str(sample), "--json=" + str(result),
                       "--html=", "--simplified=off", "-t", "4", "-S", "3"]
            started = time.monotonic()
            with (dest / "stdout.txt").open("wb") as o, (dest / "stderr.txt").open("wb") as e:
                proc = subprocess.run(command, stdout=o, stderr=e)
            row = dict(rep=rep, role=role, wallSeconds=time.monotonic() - started, exitCode=proc.returncode)
            if timing.exists():
                row["timeRecord"] = timing.read_text().strip()
            if proc.returncode == 0:
                doc, repaired = load_mutscan_json(result)
                assert doc["version"] == "1.14.1"
                hits = doc["mutations"]
                assert set(hits) <= labels.keys()
                native = {k: len(v["reads"]) for k, v in hits.items()}
                row["version"] = doc["version"]
                row["rawJsonSha256"] = sha(result)
                row["nativeCounts"] = native
                row["nativeMetricsRows"] = [dict(id=vid, rep=rep, role=role, kind=label["kind"],
                                                 label=int(label[role]), assessable=expected[(rep, role, vid)][3] >= 10,
                                                 call=native.get(vid, 0) >= 3)
                                            for vid, label in labels.items()]
            runs.append(row)
            save(out / "runs.json", runs)
            print(rep, role, row["exitCode"], round(row["wallSeconds"], 3), flush=True)
    stats = {}
    for rep in ("replicate1", "replicate2"):
        a = [r for r in runs if r["rep"] == rep]
        if all(r["exitCode"] == 0 for r in a):
            rows = [v for r in a for v in r["nativeMetricsRows"]]
            stats[rep] = dict(total=metrics(rows), byType={kind: metrics([r for r in rows if r["kind"] == kind])
                                                           for kind in ("INS", "DEL")})
    save(out / "summary.json", dict(runs=runs, metrics=stats,
                                    scope="One fresh native CLI run per sample, Q25 depth proxy from independent exact oracle. Native MutScan and strict SequAnom matching differ."))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=("prepare", "oracle", "run", "mutscan"))
    p.add_argument("--data", type=pathlib.Path, default=ROOT / "data")
    p.add_argument("--mixed-inputs", type=pathlib.Path, required=True)
    p.add_argument("--inputs", type=pathlib.Path, required=True)
    p.add_argument("--out", type=pathlib.Path)
    p.add_argument("--mutscan", type=pathlib.Path)
    p.add_argument("--url", default="http://127.0.0.1:18080")
    a = p.parse_args()
    if a.action == "prepare":
        prepare(a.data, a.mixed_inputs, a.inputs)
    elif a.action == "oracle":
        oracle(a.data, a.inputs)
    elif a.action == "run":
        run(a.data, a.inputs, a.out, a.url)
    else:
        compare_mutscan(a.data, a.inputs, a.out, a.mutscan.resolve())


if __name__ == "__main__":
    main()
