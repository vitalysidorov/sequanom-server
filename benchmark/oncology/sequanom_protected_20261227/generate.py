#!/usr/bin/env python3
import argparse
import csv
import hashlib
import json
from pathlib import Path
import random

BASES = "ACGT"
SEED = 20261227
FLANK = 30
READ_LENGTH = 150
REF_SUPPORT = 3
ALT_SUPPORT = 4
SIZES = (26, 1000, 10000)


def dna(rng, n):
    return "".join(BASES[rng.getrandbits(2)] for _ in range(n))


def rc(seq):
    return seq.translate(str.maketrans("ACGT", "TGCA"))[::-1]


def contains(seq, motif):
    return motif in seq or rc(motif) in seq


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def target_specs(n):
    specs = [("SNV", 1, pair == 0) for _ in range(3) for pair in range(2)]
    for kind in ("INS", "DEL"):
        specs.extend((kind, length, pair == 0)
                     for length in (1, 2, 5, 20, 50)
                     for pair in range(2))
    for j in range(len(specs), n):
        kind = ("SNV", "INS", "DEL")[(j - 26) % 3]
        length = 1 if kind == "SNV" else (1, 2, 5, 20, 50)[(j - 26) // 3 % 5]
        specs.append((kind, length, False))
    return specs[:n]


def target(rng, i, kind, length, positive):
    while True:
        left, right = dna(rng, FLANK), dna(rng, FLANK)
        if kind == "SNV":
            ref_allele = dna(rng, 1)
            alt_allele = rng.choice([b for b in BASES if b != ref_allele])
        else:
            long_allele = dna(rng, length)
            if long_allele[0] == right[0] or long_allele[-1] == left[-1]:
                continue
            ref_allele, alt_allele = (("", long_allele) if kind == "INS"
                                      else (long_allele, ""))
        ref, alt = left + ref_allele + right, left + alt_allele + right

        def motifs(allele):
            if allele:
                return [left[-15:] + allele + right[:15]]
            return [left[-15:] + right[:16], left[-16:] + right[:15]]

        if any(contains(alt, m) for m in motifs(ref_allele)):
            continue
        if any(contains(ref, m) for m in motifs(alt_allele)):
            continue
        return dict(variant_id=f"syn{i:06d}_{kind}_{length}", ref_context=ref,
                    alt_context=alt, variant_offset=FLANK, kind=kind,
                    edit_length=length, positive=int(positive),
                    ref_reads=REF_SUPPORT, alt_reads=ALT_SUPPORT if positive else 0,
                    ambiguous_reads=0, left=left, right=right,
                    alt_allele=alt_allele)


def make_read(rng, context, reverse):
    n = READ_LENGTH - len(context)
    left_pad = rng.randrange(n + 1)
    seq = dna(rng, left_pad) + context + dna(rng, n - left_pad)
    return rc(seq) if reverse else seq


def write_tsv(path, rows, fields):
    with path.open("w", newline="", encoding="ascii") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, delimiter="\t",
                                lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def generate(out, sizes, reads, seed=SEED):
    out.mkdir(parents=True, exist_ok=False)
    sizes = sorted(set(sizes))
    if not sizes or sizes[0] < 26:
        raise ValueError("all catalog sizes must retain at least the 26-target panel")
    n = sizes[-1]
    if reads < REF_SUPPORT * n + 13 * ALT_SUPPORT:
        raise ValueError("insufficient reads for guaranteed REF evidence and fixed ALT positives")
    rng = random.Random(seed)
    targets = [target(rng, i + 1, *spec) for i, spec in enumerate(target_specs(n))]
    fields = ("variant_id", "ref_context", "alt_context", "variant_offset")
    truth_fields = ("variant_id", "kind", "edit_length", "positive", "ref_reads",
                    "alt_reads", "ambiguous_reads")
    write_tsv(out / "truth.tsv", targets, truth_fields)
    files = [out / "truth.tsv"]
    for size in sizes:
        cat, mut = out / f"catalog_{size}.tsv", out / f"mutscan_{size}.csv"
        write_tsv(cat, targets[:size], fields)
        with mut.open("w", newline="", encoding="ascii") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(("#name", "left_seq", "mutation_seq", "right_seq", "chromosome"))
            for t in targets[:size]:
                writer.writerow((t["variant_id"], t["left"], t["alt_allele"],
                                 t["right"], "synthetic"))
        files.extend((cat, mut))

    plans = []
    for i, t in enumerate(targets):
        plans.extend((i, "ref_context", j % 2 == 1) for j in range(t["ref_reads"]))
        plans.extend((i, "alt_context", j % 2 == 1) for j in range(t["alt_reads"]))
    n_background = reads - len(plans)
    plans += [None] * n_background
    rng.shuffle(plans)
    path = out / "mixed.fastq"
    with path.open("w", newline="\n", encoding="ascii", buffering=1 << 20) as handle:
        q = "I" * READ_LENGTH
        for i, plan in enumerate(plans):
            if plan is None:
                seq, label = dna(rng, READ_LENGTH), "background"
            else:
                index, allele, reverse = plan
                row = targets[index]
                seq = make_read(rng, row[allele], reverse)
                label = f"{row['variant_id']}_{allele}_{'rc' if reverse else 'fw'}"
            handle.write(f"@r{i:07d}_{label}\n{seq}\n+\n{q}\n")
    files.append(path)
    doc = dict(seed=seed, catalogSizes=sizes, maximumTargets=n, reads=reads,
               readLength=READ_LENGTH, flankLength=FLANK, phred=40,
               fixedPositivePanel=13, fixedNegativePanel=13,
               backgroundReads=n_background, guaranteedRefReads=REF_SUPPORT,
               altReadsPerPositive=ALT_SUPPORT,
               files={f.name: dict(bytes=f.stat().st_size, sha256=sha(f)) for f in files})
    (out / "manifest.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="ascii")
    print(json.dumps(doc, indent=2), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--size", type=int, action="append", default=None)
    parser.add_argument("--reads", type=int, default=100000)
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    generate(args.out, args.size or SIZES, args.reads, args.seed)


if __name__ == "__main__":
    main()
