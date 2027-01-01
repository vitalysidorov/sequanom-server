#!/usr/bin/env python3
import csv


def target_csv(source, dest):
    n = 0
    with source.open(newline="", encoding="utf-8") as f, dest.open("w", newline="", encoding="ascii") as g:
        reader = csv.DictReader(f, delimiter="\t")
        w = csv.writer(g, lineterminator="\n")
        w.writerow(["#name", "left_seq", "mutation_seq", "right_seq", "chromosome"])
        seen = set()
        for row in reader:
            name, ref, alt, o = row["variant_id"], row["ref_context"], row["alt_context"], int(row["variant_offset"])
            assert name not in seen and "," not in name and '"' not in name
            seen.add(name)
            assert len(ref) == len(alt) and ref[:o] == alt[:o] and ref[o + 1:] == alt[o + 1:] and ref[o] != alt[o]
            assert o >= 15 and len(ref) - o - 1 >= 15 and len(ref) >= 40
            assert set(ref + alt) <= set("ACGT")
            chr = name.split(":")[0] if name.startswith("chr") else "unspecified"
            w.writerow([name, alt[:o], alt[o], alt[o + 1:], chr])
            n += 1
    return n
