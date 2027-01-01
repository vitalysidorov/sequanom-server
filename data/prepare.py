#!/usr/bin/env python3
from gzip_input import gzip_input
import argparse
import csv
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

from synthetic import generate
from mutscan_csv import target_csv

ROOT = Path(__file__).resolve().parent
MANIFEST = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
FILES = MANIFEST["files"]
SOURCES = ROOT / "sources"
PREPARED = ROOT / "prepared"


def digest(path, algorithm="sha256"):
    h = hashlib.new(algorithm)
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def verify(path, key):
    m = FILES[key]
    if not path.is_file() or path.stat().st_size != m["bytes"] or digest(path) != m["sha256"]:
        raise ValueError(
            f"Missing or different bytes: {key}; expected {m['bytes']} bytes and SHA256 {m['sha256']}. Existing files are never overwritten.")


def promote(path, key):
    verify(path, key)
    dst = ROOT / key
    if dst.exists():
        verify(dst, key)
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dst.parent, suffix=".part", delete=False) as f:
        tmp = Path(f.name)
    try:
        shutil.copyfile(path, tmp)
        verify(tmp, key)
        if dst.exists():
            verify(dst, key)
        else:
            tmp.replace(dst)
    finally:
        if tmp.exists():
            tmp.unlink()
    print("Prepared", key, flush=True)


def fetch(url, dest):
    with urllib.request.urlopen(url, timeout=90) as remote, dest.open("wb") as f:
        shutil.copyfileobj(remote, f, length=1 << 20)


def source(key, work):
    dest = ROOT / key
    if dest.exists():
        verify(dest, key)
        return
    meta = FILES[key]
    tmp = work / dest.name
    fetch(meta["url"], tmp)
    promote(tmp, key)


def prefix_records(inp, destination, n, level, expected_decoded=None):
    h = hashlib.sha256()
    with destination.open("wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0,
                                                      compresslevel=level) as out:
        for i in range(n):
            record = [inp.readline() for _ in range(4)]
            if not (record[0].startswith(b"@") and record[2].startswith(b"+") and all(
                    x.endswith(b"\n") for x in record) and record[3] and len(record[1].strip()) == len(
                    record[3].strip())):
                raise ValueError(f"Bad/truncated FASTQ record {i + 1}")
            out.writelines(record)
            for line in record:
                h.update(line)
    if expected_decoded and h.hexdigest() != expected_decoded:
        raise ValueError("Decoded FASTQ does not match pinned sequence/quality bytes")
    return h.hexdigest()


def fetch_prefix(key, work):
    dest = ROOT / key
    if dest.exists():
        verify(dest, key)
        return
    meta = FILES[key]
    tmp = work / dest.name
    with urllib.request.urlopen(meta["url"], timeout=90) as remote, gzip.GzipFile(fileobj=remote) as inp:
        prefix_records(inp, tmp, meta["pairs"], meta["gzip_level"], meta["decoded_sha256"])
    promote(tmp, key)


def keys_missing(keys):
    return any(not (ROOT / k).exists() for k in keys)


def check_existing(include_tools=False):
    for key, meta in FILES.items():
        path = ROOT / key
        if path.exists():
            verify(path, key)
        elif key.startswith("fixtures/") or (
                meta.get("optional") and include_tools and key.startswith("sources/tools/")):
            if key.startswith("fixtures/"):
                raise FileNotFoundError(f"Tracked reproducibility metadata missing: {key}")


def run_helper(script, *args):
    subprocess.run([sys.executable, str(ROOT / script), *(str(x) for x in args)], check=True)


def group_keys(folder, names):
    return ["prepared/" + folder + "/" + n for n in names]


def local_copy(src, dest):
    if dest.exists():
        if digest(src) != digest(dest):
            raise ValueError(f"Temporary collision {dest}")
    else:
        shutil.copyfile(src, dest)


def compose_stream(mates, dest, expected_records):
    count = 0
    with dest.open("wb") as out:
        for path in mates:
            with gzip_input(path, "rb") as source:
                end = b""
                for block in iter(lambda: source.read(4 << 20), b""):
                    out.write(block)
                    count += block.count(b"\n")
                    end = block[-1:]
                assert end == b"\n"
    assert count == expected_records * 4, (dest, count)


def mate_ids(path, n):
    with gzip_input(path, "rb") as f:
        for i in range(n):
            head = f.readline().split()[0]
            for _ in range(3):
                if not f.readline():
                    raise ValueError(f"Truncated mate at {i + 1}")
            yield head.removesuffix(b"/1").removesuffix(b"/2")
        assert not f.readline()


def verify_pairs(folder, pairs):
    for role in ("tumor", "normal"):
        a, b = [folder / f"{role}_R{i}.fastq.gz" for i in (1, 2)]
        for i, (x, y) in enumerate(zip(mate_ids(a, pairs), mate_ids(b, pairs))):
            if x != y:
                raise ValueError(f"Mate ID mismatch: {role}, {i + 1}")


def prepare(include_tools):
    required = [k for k, m in FILES.items() if
                not m.get("optional") or (include_tools and k.startswith("sources/tools/"))]
    if all((ROOT / key).is_file() for key in required):
        verify_all(include_tools)
        return
    check_existing(include_tools)
    ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sequanom-data-") as td:
        work = Path(td)
        for folder in ("replicate1", "replicate2", "infra", "seed"):
            (work / folder).mkdir()
        for key, meta in FILES.items():
            if key.startswith("sources/") and meta.get("url") and (not meta.get("optional") or include_tools):
                source(key, work)
        clinvar = SOURCES / "clinvar_20261208.vcf.gz"
        if digest(clinvar, "md5") != "9ffe0ba7ba1cfcd6081e6c8afebdc994":
            raise ValueError("Official pinned ClinVar MD5 mismatch")
        key = "sources/orthogonal_SNV.tsv"
        if not (ROOT / key).exists():
            with tarfile.open(SOURCES / "AmpliSeqValidation.tar.gz", "r:gz") as archive:
                member = archive.getmember(FILES[key]["archive_member"])
                if not member.isfile():
                    raise ValueError("Expected regular file in orthogonal archive")
                inp = archive.extractfile(member)
                with inp, (work / "orthogonal_SNV.tsv").open("wb") as dst:
                    shutil.copyfileobj(inp, dst)
            promote(work / "orthogonal_SNV.tsv", key)
        downloaded = set()
        for key, meta in FILES.items():
            if key.startswith("prepared/replicate") and meta.get("run"):
                if not (ROOT / key).exists():
                    downloaded.add(key.split("/")[1])
                fetch_prefix(key, work / key.split("/")[1])
        for folder, n in (("replicate1", 100000), ("replicate2", 250000)):
            if folder in downloaded:
                verify_pairs(PREPARED / folder, n)
        panel_names = ["targets.tsv", "truth.tsv"]
        pk = group_keys("replicate1", panel_names) + group_keys("replicate2", panel_names)
        if keys_missing(pk):
            run_helper("derive_panel.py", SOURCES, work / "replicate1")
            for folder in ("replicate1", "replicate2"):
                for name in panel_names:
                    promote(work / "replicate1" / name, f"prepared/{folder}/{name}")
        w1, w2 = work / "replicate1", work / "replicate2"
        p1, p2 = PREPARED / "replicate1", PREPARED / "replicate2"
        synth_names = ["synthetic_targets.tsv", "synthetic_2000.fastq", "synthetic_10000.fastq", "synthetic_truth.json",
                       "mutscan_synthetic.csv"]
        if keys_missing(group_keys("replicate1", synth_names)):
            for n in (2000, 10000):
                _, _, truth = generate(w1, n)
            (w1 / "synthetic_truth.json").write_text(json.dumps(truth, indent=2), encoding="utf-8", newline="\n")
            target_csv(w1 / "synthetic_targets.tsv", w1 / "mutscan_synthetic.csv")
            for name in synth_names:
                promote(w1 / name, "prepared/replicate1/" + name)
        for folder, w, p, pairs in (("replicate1", w1, p1, 100000), ("replicate2", w2, p2, 250000)):
            for role in ("tumor", "normal"):
                name = role + ".fastq"
                key = f"prepared/{folder}/{name}"
                if not (ROOT / key).exists():
                    compose_stream([p / f"{role}_R{i}.fastq.gz" for i in (1, 2)], w / name, pairs * 2)
                    promote(w / name, key)
        for folder, w, p, csv_name in (
        ("replicate1", w1, p1, "mutscan_real.csv"), ("replicate2", w2, p2, "mutscan_26.csv")):
            key = f"prepared/{folder}/{csv_name}"
            if not (ROOT / key).exists():
                target_csv(p / "targets.tsv", w / csv_name)
                promote(w / csv_name, key)
        catalog_sizes = (1000, 10000, 100000)
        catalog_names = [f"catalog_{n}{suffix}.tsv" for n in catalog_sizes for suffix in ("", "_provenance")]
        catalog_names += ["catalog_selection.json", "catalog_selection_100000.json", "clinvar_header.txt"]
        if keys_missing(group_keys("replicate2", catalog_names)):
            local_copy(p2 / "targets.tsv", w2 / "targets.tsv")
            run_helper("derive_catalogs.py", SOURCES, w2)
            for name in catalog_names:
                promote(w2 / name, "prepared/replicate2/" + name)
        for n in catalog_sizes:
            name = f"mutscan_{n}.csv"
            key = "prepared/replicate2/" + name
            if not (ROOT / key).exists():
                target_csv(p2 / f"catalog_{n}.tsv", w2 / name)
                promote(w2 / name, key)
        for folder, w, p, names, script in (
                ("replicate1", w1, p1, ["coverage_q25.tsv", "coverage.tsv"], "oracle_rep1.py"),
                ("replicate2", w2, p2,
                 ["oracle_10000.tsv", "oracle_100000.tsv", "coverage_q25.tsv", "coverage_q25_100000.tsv",
                  "coverage_summary.json", "coverage_summary_100000.json"], "oracle_rep2.py")
        ):
            if keys_missing(group_keys(folder, names)):
                needed = ["targets.tsv", "truth.tsv"] + [f"{role}_R{i}.fastq.gz" for role in ("tumor", "normal") for i
                                                         in (1, 2)]
                if folder == "replicate2":
                    needed += ["catalog_10000.tsv", "catalog_100000.tsv"]
                for name in needed:
                    local_copy(p / name, w / name)
                run_helper(script, w)
                for name in names:
                    promote(w / name, f"prepared/{folder}/{name}")
        promote(ROOT / "fixtures/replicate1_manifest.json", "prepared/replicate1/manifest.json")
        promote(ROOT / "fixtures/comparison_input_manifest.json", "prepared/replicate2/comparison_input_manifest.json")
        wi, ws = work / "infra", work / "seed"
        pi, ps = PREPARED / "infra", PREPARED / "seed"
        for name in ("synthetic_targets.tsv", "synthetic_10000.fastq"):
            promote(p1 / name, "prepared/infra/" + name)
        if not (pi / "mixed_catalog.tsv").exists():
            mixed = (p1 / "synthetic_targets.tsv").read_bytes() + b"".join(
                (p1 / "targets.tsv").read_bytes().splitlines(keepends=True)[1:])
            (wi / "mixed_catalog.tsv").write_bytes(mixed)
            promote(wi / "mixed_catalog.tsv", "prepared/infra/mixed_catalog.tsv")
        for n in (1000, 10000):
            for mate in (1, 2):
                name = f"tumor{n // 1000}k_R{mate}.fastq.gz"
                if not (pi / name).exists():
                    with gzip_input(p1 / f"tumor_R{mate}.fastq.gz", "rb") as inp:
                        prefix_records(inp, wi / name, n, 9)
                    promote(wi / name, "prepared/infra/" + name)
        seed_names = ["synthetic_targets.tsv", "synthetic_200.fastq"]
        if keys_missing(group_keys("seed", seed_names)):
            generate(ws, 200, n=1000)
            for name in seed_names:
                promote(ws / name, "prepared/seed/" + name)
        name = "k8s_expanded_catalog.tsv"
        if not (pi / name).exists():
            existing = (pi / "mixed_catalog.tsv").read_bytes().splitlines()
            ids = {line.split(b"\t")[0] for line in existing[1:]}
            extras = [line for line in (ps / "synthetic_targets.tsv").read_bytes().splitlines()[1:] if
                      line.split(b"\t")[0] not in ids]
            assert len(extras) == 968
            (wi / name).write_bytes(b"\n".join(existing + extras) + b"\n")
            promote(wi / name, "prepared/infra/" + name)
    verify_all(include_tools)


def verify_all(include_tools=False):
    count = 0
    for key, meta in FILES.items():
        if meta.get("optional") and not (ROOT / key).exists() and not (
                include_tools and key.startswith("sources/tools/")):
            continue
        verify(ROOT / key, key)
        count += 1
    print(f"Verified {count}/{len(FILES)} present or required pinned files (SHA256 and bytes).", flush=True)


def smoke():
    with tempfile.TemporaryDirectory(prefix="sequanom-smoke-") as td:
        work = Path(td)
        for key in ("sources/AmpliSeqValidation.tar.gz", "sources/clinvar_20261208.vcf.gz.md5"):
            tmp = work / Path(key).name
            fetch(FILES[key]["url"], tmp)
            verify(tmp, key)
            print("Download SHA256 verified:", key, flush=True)
        with tarfile.open(work / "AmpliSeqValidation.tar.gz", "r:gz") as archive:
            inp = archive.extractfile(FILES["sources/orthogonal_SNV.tsv"]["archive_member"])
            with inp, (work / "orthogonal_SNV.tsv").open("wb") as out:
                shutil.copyfileobj(inp, out)
        verify(work / "orthogonal_SNV.tsv", "sources/orthogonal_SNV.tsv")
        for folder in ("replicate1", "replicate2"):
            key = f"prepared/{folder}/tumor_R1.fastq.gz"
            m = FILES[key]
            with urllib.request.urlopen(m["url"], timeout=90) as remote, gzip.GzipFile(fileobj=remote) as inp:
                prefix_records(inp, work / f"{folder}.gz", 10, m["gzip_level"], m["first10_decoded_sha256"])
            print("First ten ENA records verified:", m["run"], flush=True)
        for n in (2000, 10000):
            c, f, truth = generate(work, n)
            verify(c, "prepared/replicate1/synthetic_targets.tsv")
            verify(f, f"prepared/replicate1/synthetic_{n}.fastq")
        generate(work, 200, n=1000)
        verify(work / "synthetic_targets.tsv", "prepared/seed/synthetic_targets.tsv")
        verify(work / "synthetic_200.fastq", "prepared/seed/synthetic_200.fastq")
        print("Synthetic clean generation, official small archive, MD5 and ENA prefix smoke passed.", flush=True)


def main():
    p = argparse.ArgumentParser()
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--verify-only", action="store_true")
    mode.add_argument("--smoke", action="store_true")
    p.add_argument("--tools", action="store_true", help="Also download/require pinned k3d Linux amd64 binary")
    args = p.parse_args()
    if args.smoke:
        smoke()
    elif args.verify_only:
        verify_all(args.tools)
    else:
        prepare(args.tools)


if __name__ == "__main__":
    main()
