#!/usr/bin/env python3
import csv
import pathlib
import sys
from collections import defaultdict, Counter
from gzip_input import gzip_input

d = pathlib.Path(sys.argv[1])


def rows(path):
    with path.open() as f:
        return list(csv.DictReader(f, delimiter="\t"))


targets = rows(d / "targets.tsv")
truth = {r["variant_id"]: r for r in rows(d / "truth.tsv")}
trans = bytes.maketrans(b"ACGT", b"TGCA")
lookup = defaultdict(list)
for r in targets:
    ident = r["variant_id"]
    for allele, ctx in enumerate((r["ref_context"], r["alt_context"])):
        full = ctx.encode()
        for motif in (full, full.translate(trans)[::-1]):
            lookup[motif[15:46]].append((ident, allele, motif))


def reads(path):
    with gzip_input(path, "rb") as f:
        while True:
            header = f.readline()
            if not header:
                return
            seq = f.readline().strip().upper()
            f.readline()
            qual = f.readline().strip()
            assert len(seq) == len(qual)
            yield seq, qual


def read_support(rec):
    seq, qual = rec
    hits = {}
    for i in range(len(seq) - 30):
        candidates = lookup.get(seq[i:i + 31])
        if not candidates:
            continue
        q31 = min(qual[i:i + 31]) >= 58
        lenient = qual[i + 15] >= 53
        for ident, allele, full in candidates:
            raw61 = i >= 15 and seq[i - 15:i + 46] == full
            q61 = raw61 and min(qual[i - 15:i + 46]) >= 58
            flags = int(q31) | (int(raw61) << 1) | (int(q61) << 2) | (int(lenient) << 3)
            if flags:
                key = (ident, allele)
                hits[key] = hits.get(key, 0) | flags
    return hits


strict_rows = []
lenient_rows = []
for role in ("tumor", "normal"):
    counts = defaultdict(Counter)
    n = 0
    for a, b in zip(reads(d / f"{role}_R1.fastq.gz"), reads(d / f"{role}_R2.fastq.gz"), strict=True):
        n += 1
        x, y = read_support(a), read_support(b)
        ids = {k[0] for k in x} | {k[0] for k in y}
        for ident in ids:
            c = counts[ident]
            r1, r2, a1, a2 = [z.get((ident, allele), 0) for allele in (0, 1) for z in (x, y)]
            for j, kind in enumerate(("q25", "raw61", "q25_61")):
                mask = 1 << j
                u, v, w, t = [bool(val & mask) for val in (r1, r2, a1, a2)]
                rc1, rc2, ac1, ac2 = u and not w, v and not t, w and not u, t and not v
                c[kind + "_ref_reads"] += int(rc1) + int(rc2)
                c[kind + "_alt_reads"] += int(ac1) + int(ac2)
                c[kind + "_ambiguous_reads"] += int(u and w) + int(v and t)
                ref, alt = rc1 or rc2, ac1 or ac2
                if ref and alt:
                    c[kind + "_ambiguous_pairs"] += 1
                elif ref:
                    c[kind + "_ref_pairs"] += 1
                elif alt:
                    c[kind + "_alt_pairs"] += 1
            u, v, w, t = [bool(val & 8) for val in (r1, r2, a1, a2)]
            ref, alt = u or v, w or t
            if ref and alt:
                c["ambiguous"] += 1
            elif ref:
                c["ref"] += 1
            elif alt:
                c["alt"] += 1
            c["ref_reads"] += int(u) + int(v)
            c["alt_reads"] += int(w) + int(t)
    assert n == 100000
    for target in targets:
        ident = target["variant_id"]
        c = counts[ident]
        label = int(truth[ident][role])
        depth = c["q25_ref_pairs"] + c["q25_alt_pairs"]
        row = dict(role=role, variant_id=ident, truth_label=label, q25_depth=depth, assessable=int(depth >= 10),
                   reason="eligible" if depth >= 10 else "insufficient_supporting_pairs")
        for kind in ("q25", "raw61", "q25_61"):
            for measure in ("ref_reads", "alt_reads", "ambiguous_reads", "ref_pairs", "alt_pairs", "ambiguous_pairs"):
                row[kind + "_" + measure] = c[kind + "_" + measure]
        strict_rows.append(row)
        dep = c["ref"] + c["alt"]
        reason = "eligible" if dep >= 10 and (label == 0 or c["alt"] >= 2) else (
            "insufficient_supporting_pairs" if dep < 10 else "truth_positive_but_prefix_alt_support_lt2")
        lenient_rows.append(
            dict(role=role, variant_id=ident, truth_label=label, exact_ref_pairs=c["ref"], exact_alt_pairs=c["alt"],
                 ambiguous_pairs=c["ambiguous"], exact_ref_reads=c["ref_reads"], exact_alt_reads=c["alt_reads"],
                 depth=dep, assessable=int(reason == "eligible"), reason=reason))
    print(role, n, "strict assessable", sum(x["assessable"] for x in strict_rows if x["role"] == role), flush=True)
for name, data in (("coverage_q25.tsv", strict_rows), ("coverage.tsv", lenient_rows)):
    with (d / name).open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(data[0]), delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(data)
