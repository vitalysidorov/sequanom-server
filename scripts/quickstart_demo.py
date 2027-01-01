#!/usr/bin/env python3
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "client"))
from sequanom import request
import csv
import random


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
            s = s[start:start + 150]
            quality = ["I"] * len(s)
            if 16 <= i < 20 and use_alt:
                quality[100 - start] = "!"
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


def score(result, truth):
    found = {v["variantId"] for v in result["evidence"] if v["status"] == "ALT_EVIDENCE"}
    tp = sum(i in found for i, val in truth.items() if val == 1)
    fn = sum(i not in found for i, val in truth.items() if val == 1)
    fp = sum(i in found for i, val in truth.items() if val == 0)
    tn = sum(i not in found for i, val in truth.items() if val == 0)
    unknown = sorted(i for i, val in truth.items() if val is None)
    unexpected_unknown = sorted(found.intersection(unknown))
    return dict(tp=tp, fp=fp, fn=fn, tn=tn,
                precision=tp / (tp + fp) if tp + fp else None,
                recall=tp / (tp + fn) if tp + fn else None,
                f1=2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
                unobservedControls=len(unknown), unobservedAltEvidence=unexpected_unknown)


def run(args, out):
    catalog, fastq, truth = generate(out, 2000)
    build, build_wall = request(args.url, "/api/v1/variants/index", [catalog])
    result, wall = request(args.url, "/api/v1/variants/screen", [fastq])
    metrics = score(result, truth)
    report = {"build": build, "buildWallSeconds": build_wall, "scan": result,
              "clientWallSeconds": wall, "metrics": metrics}
    print(json.dumps(report, indent=2))
    if args.out:
        (out / "demo.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if (result["readsProcessed"] != 2000 or
            [metrics[k] for k in ("tp", "tn", "fp", "fn")] != [8, 12, 0, 0] or
            metrics["unobservedAltEvidence"]):
        raise SystemExit("Synthetic smoke evidence mismatch")


def main():
    p = argparse.ArgumentParser(description='Generate deterministic synthetic FASTQ, publish a catalog, and check evidence.')
    p.add_argument("--url", default="http://127.0.0.1:18080")
    p.add_argument("--out", type=Path, help="new folder; omit to use and remove temporary data")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--generate-only", action="store_true",
                      help="write synthetic TSV, FASTQ and truth only; no network requests")
    mode.add_argument("--replace-catalog", action="store_true",
                      help="replaces the active catalog; use an isolated server")
    args = p.parse_args()
    if args.generate_only:
        if not args.out:
            p.error("--generate-only requires a new --out directory")
        args.out.mkdir(parents=True, exist_ok=False)
        catalog, fastq, truth = generate(args.out, 2000)
        truth_path = args.out / "synthetic_truth.json"
        truth_path.write_text(json.dumps(truth, indent=2) + "\n", encoding="utf-8")
        print(f"Generated {catalog}, {fastq}, {truth_path}; 32 targets, 2000 reads.")
        return
    if args.out:
        args.out.mkdir(parents=True, exist_ok=False)
        run(args, args.out)
    else:
        with TemporaryDirectory(prefix="sequanom-demo-") as tmp:
            run(args, Path(tmp))


if __name__ == "__main__":
    main()
