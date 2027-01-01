#!/usr/bin/env python3
from gzip_input import gzip_input
import csv, gzip, pathlib, collections, json, time, sys

d = pathlib.Path(sys.argv[1])


def rows(name):
    with (d / name).open() as f:
        return list(csv.DictReader(f, delimiter='\t'))


targets = rows('catalog_100000.tsv')
truth = {r['variant_id']: r for r in rows('truth.tsv')}
trans = bytes.maketrans(b'ACGT', b'TGCA')
lookup = collections.defaultdict(set)
for t in targets:
    for a, bit in [('ref', 1), ('alt', 2)]:
        s = t[a + '_context'].encode()
        idx = int(t['variant_offset'])
        m = s[idx - 15:idx + 16]
        assert len(m) == 31
        for pattern in (m, m.translate(trans)[::-1]):
            lookup[pattern].add((t['variant_id'], bit))


def reads(path):
    with gzip_input(path, 'rb') as f:
        while True:
            h = f.readline()
            if not h:
                break
            seq = f.readline().strip().upper()
            f.readline()
            qual = f.readline().strip()
            assert len(seq) == len(qual)
            yield seq, qual


def match(rec):
    s, q = rec
    hits = {}

    for i in range(len(s) - 30):
        candidates = lookup.get(s[i:i + 31])
        if candidates and min(q[i:i + 31]) >= 58:
            for ident, allele in candidates:
                hits[ident] = hits.get(ident, 0) | allele
    return hits


out = []
coverage = []
for role in ('tumor', 'normal'):
    counts = collections.defaultdict(collections.Counter)
    start = time.monotonic()
    n = 0
    for a, b in zip(reads(d / f'{role}_R1.fastq.gz'), reads(d / f'{role}_R2.fastq.gz')):
        n += 1
        a, b = match(a), match(b)
        for ident in a.keys() | b.keys():
            c = counts[ident]
            x = a.get(ident, 0)
            y = b.get(ident, 0)
            for hit in (x, y):
                if hit:
                    c[{1: 'ref_reads', 2: 'alt_reads', 3: 'ambiguous_reads'}[hit]] += 1

            z = (x if x != 3 else 0) | (y if y != 3 else 0)
            if z:
                c[{1: 'ref_pairs', 2: 'alt_pairs', 3: 'ambiguous_pairs'}[z]] += 1
        if n % 100000 == 0:
            print(role, n, 'seconds', round(time.monotonic() - start, 2), flush=True)
    assert n == 250000
    for t in targets:
        ident = t['variant_id']
        c = counts[ident]
        dep = c['ref_pairs'] + c['alt_pairs']
        row = dict(role=role, variant_id=ident, truth_label=truth[ident][role] if ident in truth else '', q25_depth=dep,
                   assessable=int(dep >= 10), reason='eligible' if dep >= 10 else 'insufficient_supporting_pairs')
        for field in ('ref_reads', 'alt_reads', 'ambiguous_reads', 'ref_pairs', 'alt_pairs', 'ambiguous_pairs'):
            row[
            'q25_' + field] = c[field]
        out.append(row)
        if ident in truth:
            coverage.append(row)
    print(role, n, 'elapsed', round(time.monotonic() - start, 2), 'assessable',
          sum(r['assessable'] for r in coverage if r['role'] == role), flush=True)
for name, r in [('oracle_100000.tsv', out), ('coverage_q25_100000.tsv', coverage)]:
    with (d / name).open('w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(r[0]), delimiter='\t', lineterminator='\n')
        w.writeheader()
        w.writerows(r)
summary = {role: {str(label): {'total': sum(r['role'] == role and r['truth_label'] == str(label) for r in coverage),
                               'assessable': sum(
                                   r['role'] == role and r['truth_label'] == str(label) and r['assessable'] for r in
                                   coverage)} for label in (0, 1)} for role in ('tumor', 'normal')}
(d / 'coverage_summary_100000.json').write_text(json.dumps(summary, indent=2) + '\n')
print(summary, flush=True)
keep = {x['variant_id'] for x in rows('catalog_10000.tsv')}
selected = [x for x in out if x['variant_id'] in keep]
assert len(selected) == 20000
with (d / 'oracle_10000.tsv').open('w', newline='') as f:
    w = csv.DictWriter(f, fieldnames=list(selected[0]), delimiter='\t', lineterminator='\n')
    w.writeheader()
    w.writerows(selected)
(d / 'coverage_q25.tsv').write_bytes((d / 'coverage_q25_100000.tsv').read_bytes())
(d / 'coverage_summary.json').write_bytes((d / 'coverage_summary_100000.json').read_bytes())
