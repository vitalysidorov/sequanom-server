#!/usr/bin/env python3
import csv, random

def rc(s):
    return s.translate(str.maketrans("ACGT", "TGCA"))[::-1]

def generate(out, count, n=32):
    rng = random.Random(20261226)
    catalog = out / "synthetic_targets.tsv"
    entries = []
    with catalog.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, delimiter="\t", lineterminator="\n")
        writer.writerow(["variant_id", "ref_context", "alt_context", "variant_offset"])
        for i in range(n):
            ref = "".join(rng.choices("ACGT", k=201))
            alt = ref[:100] + rng.choice([b for b in "ACGT" if b != ref[100]]) + ref[101:]
            vid = f"synthetic_{i:03}"
            writer.writerow([vid, ref[60:141], alt[60:141], 40])
            entries.append((vid, ref, alt))
    reads = []
    truth = {}


    for i, (vid, ref, alt) in enumerate(entries):
        if i >= 20:
            truth[vid] = None
            continue
        truth[vid] = 1 if i < 8 else 0
        for j in range(10):
            use_alt = i < 8 and j < 5 or 16 <= i < 20 and j < 5
            s = alt if use_alt else ref
            start = rng.randrange(0, 52)
            s = s[start:start+150]
            quality = ["I"] * len(s)
            if 16 <= i < 20 and use_alt:
                quality[100-start] = "!"
            if j % 2:
                s, quality = rc(s), quality[::-1]
            reads.append((s, "".join(quality)))
    while len(reads) < count:
        reads.append(("".join(rng.choices("ACGT", k=150)), "I" * 150))
    rng.shuffle(reads)
    out_file = out / f"synthetic_{count}.fastq"
    with out_file.open("w", newline="\n", encoding="ascii") as f:
        for i, (s, q) in enumerate(reads):
            f.write(f"@read{i}\n{s}\n+\n{q}\n")
    return catalog, out_file, truth

